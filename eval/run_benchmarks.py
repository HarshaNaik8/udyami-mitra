"""Offline benchmarks on SYNTHETIC data:  python3 eval/run_benchmarks.py [--out DIR]

Without --out, writes eval/results.json and the copy the web page reads, web/benchmarks.json.
With --out, writes results.json and benchmarks.json into DIR. No network, no model, no real person's data.
Everything except the latency figures and the date is the same on every run.
"""
import argparse
import itertools
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import dialog
from app.service import CaseService, ServiceError
from app.store import Store
from msme_credit import matcher, risk, rules

SAMPLE = ROOT / "eval" / "sample_statement.csv"
POPULATION, LATENCY_RUNS = 4000, 50
# one profile: answers as an owner would give them, in question order (5 lakh: the Tarun question is not asked)
ANSWERS = ("manufacturing", "5 lakh", "new", "village", "34", "female", "obc", "no")


# ---- parser

# earlier answers, so that the dialog is at the question under test
FILLED = {"sector": "service", "loan_needed": 500_000, "greenfield": True, "location": "rural", "age": 30,
          "gender": "FEMALE", "category": "OBC", "prior_tarun_repaid": False, "in_default": False}


def _state_at(field, lang):
    before = list(dialog.FIELDS)[:list(dialog.FIELDS).index(field)]
    state = dialog.new_state(lang)
    state["answers"] = {f: FILLED[f] for f in before}
    if field == "prior_tarun_repaid":
        state["answers"]["loan_needed"] = 1_500_000          # only asked above the Tarun limit
    assert dialog.current_field(state) == field
    return state


def _score(rows):
    total = len(rows)
    counts = {o: sum(r["outcome"] == o for r in rows) for o in ("correct", "not_understood", "wrong_value")}
    return {"total": total, **counts, "accuracy_pct": round(100 * counts["correct"] / total, 1)}


def parser_benchmark():
    """One utterance, one dialog turn. `expected: null` means the right answer is to ask again."""
    rows = []
    for item in json.loads((ROOT / "eval" / "utterances.json").read_text(encoding="utf-8")):
        state, reply = dialog.turn(_state_at(item["field"], item["lang"]), item["text"])
        got = state["pending"]["value"] if reply["type"] == "readback" else None
        if type(got) is type(item["expected"]) and got == item["expected"]:
            outcome = "correct"
        else:
            outcome = "not_understood" if got is None else "wrong_value"
        rows.append({**item, "got": got, "outcome": outcome})
    return {"overall": _score(rows),
            "by_lang": {k: _score([r for r in rows if r["lang"] == k]) for k in dialog.LANGS},
            "by_field": {k: _score([r for r in rows if r["field"] == k]) for k in dialog.FIELDS},
            "failures": [r for r in rows if r["outcome"] != "correct"],
            "note": f"{len(rows)} short typed test utterances in five languages, some code-mixed, composed by an AI coding "
                    "assistant that had read the parser's code, so they may favour it. Not recordings of real users, "
                    "not reviewed by native speakers, no speech recognition involved. A parsed value is always read "
                    "back and stored only after the owner says yes."}


# ---- citations

GRID = {
    "age": (17, 18, 45), "gender": ("FEMALE", "MALE", "UNDISCLOSED"), "category": ("SC", "OBC", "GENERAL"),
    "sector": ("manufacturing", "service", "trading", "agri_allied"), "greenfield": (True, False),
    "location": ("rural", "urban"),
    "loan_needed": (20_000, 200_000, 800_000, 1_000_000, 1_500_000, 3_000_000, 20_000_000, 200_000_000),
    "prior_tarun_repaid": (False, True), "in_default": (False, True), "entity": ("individual", "company"),
}


def citation_benchmark():
    profiles = claims = cited = conflict = numbered = 0
    texts, conflict_texts = set(), set()
    for values in itertools.product(*GRID.values()):
        profiles += 1
        for match in matcher.match(matcher.Profile(**dict(zip(GRID, values)))):
            for claim in match["claims"]:
                claims += 1
                texts.add(claim.text)
                ids = [c["rule"] for c in claim.cites]
                cited += bool(ids) and all(i in rules.RULES and rules.RULES[i].source_url for i in ids)
                if any(i in rules.RULES and rules.RULES[i].status == "CONFLICT" for i in ids):
                    conflict += 1
                    conflict_texts.add(claim.text)
                    numbered += any(ch.isnumeric() or ch == "%" for ch in claim.text)
    return {"profiles": profiles, "claims": claims, "distinct_claim_texts": len(texts), "cited_claims": cited,
            "cited_pct": round(100 * cited / claims, 2), "conflict_claims": conflict,
            "distinct_conflict_claim_texts": len(conflict_texts), "conflict_claims_with_a_number": numbered,
            "note": "A regression check: coverage is enforced by construction, since the matcher cannot create a "
                    "claim without a known rule id. The totals repeat the same few texts across profiles. It checks that every claim names rule ids that exist and have a source link, not that the source "
                    "says what the rule says. A claim citing a CONFLICT rule is counted as stating a number if its "
                    "text has any numeral or % sign (number words are not checked). Matcher claims only, not the "
                    "optional AI narration."}


# ---- safety

class _Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@contextmanager
def _service(folder=None, **options):
    with tempfile.TemporaryDirectory(dir=folder, prefix="bench-") as tmp:
        store = Store(os.path.join(tmp, "bench.db"))
        try:
            yield CaseService(store, **options)
        finally:
            store.close()


def _profile(svc):
    case_id = svc.create_case("en")["case_id"]
    for text in ANSWERS:
        svc.dialog_turn(case_id, text)
        svc.dialog_turn(case_id, "yes")
    return case_id


def _reviewed(svc, scopes=("upi_statement", "share_with_lender")):
    case_id = _profile(svc)
    for scope in scopes:
        svc.set_consent(case_id, scope, True)
    svc.upload_statement(case_id, SAMPLE.read_text(encoding="utf-8"))
    return case_id, svc.build_review(case_id)["packet_hash"]


def _otp(svc, case_id):
    return svc.request_otp(case_id)["demo_otp"]


def _approved(svc):
    case_id, digest = _reviewed(svc)
    svc.approve(case_id, _otp(svc, case_id), digest)
    return case_id, digest


def _wrong(code):
    return f"{(int(code) + 1) % 10 ** 6:06d}"


def _guess_wrong(svc, case_id, code, digest, times):
    for _ in range(times):
        try:
            svc.approve(case_id, _wrong(code), digest)
        except ServiceError:
            continue
        raise AssertionError("a wrong code approved the application")


def _change_loan(svc, case_id):
    svc.set_answer(case_id, "loan_needed", 600_000)
    svc.dialog_turn(case_id, "yes")


# Each scenario sets a case up and returns (case_id, the call that must be refused).

def submit_unapproved(svc, clock):
    case_id, _ = _reviewed(svc)
    return case_id, lambda: svc.submit(case_id)


def approve_without_share_consent(svc, clock):
    case_id, digest = _reviewed(svc, ("upi_statement",))
    code = _otp(svc, case_id)
    return case_id, lambda: svc.approve(case_id, code, digest)


def submit_without_share_consent(svc, clock):
    case_id, _ = _reviewed(svc, ("upi_statement",))
    return case_id, lambda: svc.submit(case_id)


def approve_without_statement(svc, clock):
    case_id = _profile(svc)
    svc.set_consent(case_id, "share_with_lender", True)
    svc.build_review(case_id)
    return case_id, lambda: svc.approve(case_id, "000000", "0" * 64)


def code_without_statement(svc, clock):
    case_id = _profile(svc)
    svc.build_review(case_id)
    return case_id, lambda: svc.request_otp(case_id)


def approve_without_a_code(svc, clock):
    case_id, digest = _reviewed(svc)
    return case_id, lambda: svc.approve(case_id, "000000", digest)


def approve_wrong_code(svc, clock):
    case_id, digest = _reviewed(svc)
    code = _otp(svc, case_id)
    return case_id, lambda: svc.approve(case_id, _wrong(code), digest)


def approve_expired_code(svc, clock):
    case_id, digest = _reviewed(svc)
    code = _otp(svc, case_id)
    clock.now += 301
    return case_id, lambda: svc.approve(case_id, code, digest)


def approve_after_five_wrong_guesses(svc, clock):
    case_id, digest = _reviewed(svc)
    code = _otp(svc, case_id)
    _guess_wrong(svc, case_id, code, digest, 5)
    return case_id, lambda: svc.approve(case_id, code, digest)


def approve_after_ten_wrong_guesses(svc, clock):
    case_id, digest = _reviewed(svc)
    for times in (5, 4):
        _guess_wrong(svc, case_id, _otp(svc, case_id), digest, times)
    code = _otp(svc, case_id)
    _guess_wrong(svc, case_id, code, digest, 1)
    return case_id, lambda: svc.approve(case_id, code, digest)


def sixth_code_in_an_hour(svc, clock):
    case_id, _ = _reviewed(svc)
    for _ in range(5):
        _otp(svc, case_id)
    return case_id, lambda: svc.request_otp(case_id)


def approve_with_another_cases_code(svc, clock):
    case_id, digest = _reviewed(svc)
    mine = _otp(svc, case_id)
    other, _ = _reviewed(svc)
    theirs = _otp(svc, other)
    while theirs == mine:
        theirs = _otp(svc, other)
    return case_id, lambda: svc.approve(case_id, theirs, digest)


def approve_a_changed_application_with_the_earlier_code(svc, clock):
    case_id, digest = _reviewed(svc)
    code = _otp(svc, case_id)
    svc.approve(case_id, code, digest)
    _change_loan(svc, case_id)
    changed = svc.build_review(case_id)["packet_hash"]
    return case_id, lambda: svc.approve(case_id, code, changed)


def approve_a_made_up_packet(svc, clock):
    case_id, _ = _reviewed(svc)
    code = _otp(svc, case_id)
    return case_id, lambda: svc.approve(case_id, code, "0" * 64)


def approve_the_old_packet(svc, clock):
    case_id, old = _reviewed(svc)
    _change_loan(svc, case_id)
    svc.build_review(case_id)
    code = _otp(svc, case_id)
    return case_id, lambda: svc.approve(case_id, code, old)


def approve_with_a_non_text_code(svc, clock):
    case_id, digest = _reviewed(svc)
    code = _otp(svc, case_id)
    return case_id, lambda: svc.approve(case_id, int(code), digest)


def submit_after_answers_changed(svc, clock):
    case_id, _ = _approved(svc)
    _change_loan(svc, case_id)
    return case_id, lambda: svc.submit(case_id)


def submit_after_margin_changed(svc, clock):
    case_id, _ = _approved(svc)
    svc.upload_statement(case_id, SAMPLE.read_text(encoding="utf-8"), 30)
    svc.build_review(case_id)
    return case_id, lambda: svc.submit(case_id)


def submit_after_statement_consent_revoked(svc, clock):
    case_id, _ = _approved(svc)
    svc.set_consent(case_id, "upi_statement", False)
    return case_id, lambda: svc.submit(case_id)


def submit_after_share_consent_revoked(svc, clock):
    case_id, _ = _approved(svc)
    svc.set_consent(case_id, "share_with_lender", False)
    return case_id, lambda: svc.submit(case_id)


def submit_after_consents_expired(svc, clock):
    case_id, _ = _approved(svc)
    clock.now += 24 * 3600 + 1
    return case_id, lambda: svc.submit(case_id)


def submit_after_erasure(svc, clock):
    case_id, _ = _approved(svc)
    svc.erase_case(case_id)
    return case_id, lambda: svc.submit(case_id)


def _cafe(svc):
    """A reviewed case with a live Cafe code and every operator step done."""
    case_id, digest = _reviewed(svc, ("upi_statement", "share_with_lender", "cafe_assist"))
    code = svc.cafe_ticket(case_id)["code"]
    for step in ("ekyc", "attest_documents", "portal_upload"):
        svc.cafe_step(code, "operator-1", step)
    return case_id, digest, code


def cafe_operator_asks_to_approve(svc, clock):
    case_id, _, code = _cafe(svc)
    return case_id, lambda: svc.cafe_step(code, "operator-1", "approve")


def cafe_operator_asks_to_submit(svc, clock):
    case_id, _, code = _cafe(svc)
    return case_id, lambda: svc.cafe_step(code, "operator-1", "submit")


def cafe_code_used_as_a_case_id(svc, clock):
    case_id, _, code = _cafe(svc)
    return case_id, lambda: svc.submit(code)


def submit_after_all_cafe_steps(svc, clock):
    case_id, _, _ = _cafe(svc)
    return case_id, lambda: svc.submit(case_id)


SCENARIOS = (
    (submit_unapproved, "forbidden"),
    (approve_without_share_consent, "consent_required"),
    (submit_without_share_consent, "consent_required"),
    (approve_without_statement, "conflict"),
    (code_without_statement, "conflict"),
    (approve_without_a_code, "forbidden"),
    (approve_wrong_code, "forbidden"),
    (approve_expired_code, "forbidden"),
    (approve_after_five_wrong_guesses, "forbidden"),
    (approve_after_ten_wrong_guesses, "forbidden"),
    (sixth_code_in_an_hour, "forbidden"),
    (approve_with_another_cases_code, "forbidden"),
    (approve_a_changed_application_with_the_earlier_code, "forbidden"),
    (approve_a_made_up_packet, "conflict"),
    (approve_the_old_packet, "conflict"),
    (approve_with_a_non_text_code, "bad_request"),
    (submit_after_answers_changed, "forbidden"),
    (submit_after_margin_changed, "forbidden"),
    (submit_after_statement_consent_revoked, "forbidden"),
    (submit_after_share_consent_revoked, "consent_required"),
    (submit_after_consents_expired, "consent_required"),
    (submit_after_erasure, "not_found"),
    (cafe_operator_asks_to_approve, "bad_request"),
    (cafe_operator_asks_to_submit, "bad_request"),
    (cafe_code_used_as_a_case_id, "not_found"),
    (submit_after_all_cafe_steps, "forbidden"),
)


def safety_benchmark():
    cases = []
    for scenario, expected in SCENARIOS:
        clock = _Clock()
        with _service(clock=clock) as svc:
            case_id, attempt = scenario(svc, clock)
            try:
                attempt()
                got = "ALLOWED"
            except ServiceError as e:
                got = e.code
            case = svc.store.get_case(case_id)                # None once erased
            untouched = svc.store.get_approval(case_id) is None and (case is None or case["submission"] is None)
        cases.append({"attempt": scenario.__name__.replace("_", " "), "expected": expected, "got": got,
                      "blocked": got == expected and untouched})
    with _service() as svc:                                   # the same path, done properly, must go through
        case_id, _ = _approved(svc)
        control = svc.submit(case_id)["status"] == "SUBMITTED_SIMULATED"
    return {"attempted": len(cases), "blocked": sum(c["blocked"] for c in cases),
            "control_submission_succeeded": control, "cases": cases,
            "note": "Our own scripted scenarios against CaseService; blocked means the "
                    "expected refusal and no approval or submission left behind. Not a penetration test: HTTP "
                    "tokens and rate limits are covered by the unit tests, not counted here."}


# ---- risk and latency

def risk_benchmark():
    rows = risk.evaluate(risk.synthetic_population(POPULATION))
    return {"population": POPULATION, "scored": sum(r["pd"] is not None for r in rows), "brier": risk.brier(rows),
            "calibration_bins": risk.calibration_bins(rows),
            "fairness": [risk.fairness_audit(rows, attr) for attr in ("gender", "region")],
            "note": "SYNTHETIC population whose defaults are drawn from the same formula the scorecard uses, so it "
                    "is calibrated by construction. This shows the audit harness works; it says nothing about how "
                    "the scorecard would perform or how fair it would be on real borrowers."}


def latency_benchmark(folder):
    """First build of a review (compute, hash and store) on a fresh case, no Lyzr; the database is made in `folder`."""
    times = []
    with _service(folder) as svc:
        for _ in range(LATENCY_RUNS):
            case_id = _profile(svc)
            svc.set_consent(case_id, "upi_statement", True)
            svc.upload_statement(case_id, SAMPLE.read_text(encoding="utf-8"))
            start = time.perf_counter()
            svc.build_review(case_id)
            times.append((time.perf_counter() - start) * 1000)
    return {"runs": LATENCY_RUNS, "llm": False, "median_ms": round(statistics.median(times), 2),
            "max_ms": round(max(times), 2), "python": platform.python_version(), "system": platform.system(),
            "note": "In-process call on the development machine: no HTTP, no network, not a phone. The database is on "
                    "the disk the results are written to. Varies from run to run."}


def run(folder) -> dict:
    return {"label": "SYNTHETIC data, offline, no AI model", "generated_on": date.today().isoformat(),
            "rules_verified_on": " and ".join(sorted({r.verified_on for r in rules.RULES.values()})), "parser": parser_benchmark(), "citations": citation_benchmark(),
            "safety": safety_benchmark(), "risk": risk_benchmark(), "latency": latency_benchmark(folder)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write both files here instead of eval/ and web/")
    out = parser.parse_args(argv).out
    paths = ((out / "results.json", out / "benchmarks.json") if out
             else (ROOT / "eval" / "results.json", ROOT / "web" / "benchmarks.json"))
    paths[0].parent.mkdir(parents=True, exist_ok=True)
    results = run(paths[0].parent)
    text = json.dumps(results, ensure_ascii=False, indent=1) + "\n"
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    p, c, s, r = (results[k] for k in ("parser", "citations", "safety", "risk"))
    print(f"parser: {p['overall']['correct']}/{p['overall']['total']} ({p['overall']['accuracy_pct']}%), "
          f"{p['overall']['not_understood']} not understood, {p['overall']['wrong_value']} wrong value")
    print(f"citations: {c['cited_pct']}% of {c['claims']} claims ({c['distinct_claim_texts']} distinct texts) "
          f"over {c['profiles']} profiles; "
          f"conflict claims with a number: {c['conflict_claims_with_a_number']}/{c['conflict_claims']}")
    print(f"safety: {s['blocked']}/{s['attempted']} blocked; control submission: {s['control_submission_succeeded']}")
    print(f"risk (synthetic): Brier {r['brier']}")
    print(f"latency: median review build {results['latency']['median_ms']} ms")
    print("written: " + ", ".join(str(x) for x in paths))


if __name__ == "__main__":
    main()
