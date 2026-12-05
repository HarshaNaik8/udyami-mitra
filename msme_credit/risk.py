"""Transparent, explainable risk scorecard + calibration harness + fairness audit.

Design rules (from PS 3.2): calibrated, explainable, fair across gender and region.
 * Gender, caste, religion, region, pincode are NOT model inputs.
 * The tool never auto-rejects: worst outcome is REFER_WITH_NOTES to a human credit officer.
 * Thin files are routed to 'more data needed', not penalised as 'risky' (a common bias source).
 * Calibration/fairness numbers computed here on SYNTHETIC data are harness demos, not evidence of real-world performance.
"""
import math, random

def pd_from_points(pts):
    return 1 / (1 + math.exp((pts - 40) / 12))



def score(dscr, inflow_cv, months):
    pts, reasons = 50, []
    if months < 3:
        return {"score": None, "band": "NEEDS_MORE_DATA", "pd": None,
                "reasons": [f"Only {months} month(s) of verified inflow: need at least 3. Not scored; no negative mark."]}
    if dscr is None: dscr = 0
    if dscr >= 1.5: pts += 25; reasons.append(f"+25: debt-service cover {dscr} >= 1.5")
    elif dscr >= 1.25: pts += 15; reasons.append(f"+15: debt-service cover {dscr} >= 1.25")
    elif dscr >= 1.0: pts += 5; reasons.append(f"+5: debt-service cover {dscr} >= 1.0")
    else: pts -= 20; reasons.append(f"-20: debt-service cover {dscr} < 1.0")
    if inflow_cv <= 0.25: pts += 15; reasons.append(f"+15: stable inflow (variation {inflow_cv})")
    elif inflow_cv <= 0.5: pts += 5; reasons.append(f"+5: moderate seasonality ({inflow_cv})")
    else: pts -= 10; reasons.append(f"-10: highly variable inflow ({inflow_cv}); seasonal businesses should ask for seasonal repayment")
    if months >= 12: pts += 10; reasons.append("+10: 12+ months history")
    elif months >= 6: pts += 5; reasons.append("+5: 6+ months history")
    pd = pd_from_points(pts)                       # placeholder mapping; refit on partner data in production
    band = "LOW" if pts >= 75 else "MEDIUM" if pts >= 50 else "HIGH_REFER"
    return {"score": pts, "band": band, "pd": round(pd, 3), "reasons": reasons}


def synthetic_population(n=2000, seed=7):
    """Synthetic MSMEs. Default depends ONLY on business features. Women get thinner files
    (fewer months) to mimic a real bias channel so the audit has something to catch."""
    rnd = random.Random(seed); out = []
    for _ in range(n):
        gender = rnd.choice(["F", "M"]); region = rnd.choice(["rural", "urban"])
        months = max(1, int(rnd.gauss(8 if gender == "F" else 10, 3)))
        cv = max(0.05, rnd.gauss(0.4, 0.2)); d = max(0.2, rnd.gauss(1.4, 0.5))
        pts = 50 + (25 if d >= 1.5 else 15 if d >= 1.25 else 5 if d >= 1 else -20) \
                 + (15 if cv <= .25 else 5 if cv <= .5 else -10) + (10 if months >= 12 else 5 if months >= 6 else 0)
        true_pd = pd_from_points(pts)   # synthetic ground truth uses the same features: calibrated by construction
        out.append({"gender": gender, "region": region, "months": months, "cv": round(cv, 2), "dscr": round(d, 2),
                    "defaulted": rnd.random() < true_pd})
    return out


def evaluate(pop, treat_thin_as_refer=True):
    rows = []
    for r in pop:
        s = score(r["dscr"], r["cv"], r["months"])
        if s["band"] == "NEEDS_MORE_DATA":
            approved = None if treat_thin_as_refer else False   # None = collect more data, not a rejection
        else:
            approved = s["band"] != "HIGH_REFER"
        rows.append({**r, "pd": s["pd"], "approved": approved})
    return rows


def brier(rows):
    sc = [(r["pd"], r["defaulted"]) for r in rows if r["pd"] is not None]
    return round(sum((p - y) ** 2 for p, y in sc) / len(sc), 4)


def calibration_bins(rows, bins=5):
    sc = sorted([(r["pd"], r["defaulted"]) for r in rows if r["pd"] is not None], key=lambda x: x[0])
    k = len(sc) // bins; out = []
    for i in range(bins):
        chunk = sc[i * k:(i + 1) * k] if i < bins - 1 else sc[i * k:]
        out.append({"mean_pd": round(sum(p for p, _ in chunk) / len(chunk), 3),
                    "observed": round(sum(y for _, y in chunk) / len(chunk), 3), "n": len(chunk)})
    return out


def fairness_audit(rows, attr, min_ratio=0.8):
    """Approval-rate parity (four-fifths rule) and per-group calibration gap, among SCORED applicants,
    plus the share routed to 'need more data' (thin-file burden)."""
    groups = {}
    for r in rows:
        g = groups.setdefault(r[attr], {"scored": 0, "approved": 0, "thin": 0, "pd": 0.0, "def": 0})
        if r["approved"] is None: g["thin"] += 1; continue
        g["scored"] += 1; g["approved"] += r["approved"]; g["pd"] += r["pd"]; g["def"] += r["defaulted"]
    rates = {k: v["approved"] / v["scored"] for k, v in groups.items() if v["scored"]}
    ratio = min(rates.values()) / max(rates.values())
    return {"attribute": attr,
            "approval_rate": {k: round(v, 3) for k, v in rates.items()},
            "parity_ratio": round(ratio, 3), "passes_four_fifths": ratio >= min_ratio,
            "calibration_gap": {k: round(v["pd"] / v["scored"] - v["def"] / v["scored"], 3) for k, v in groups.items() if v["scored"]},
            "thin_file_share": {k: round(v["thin"] / (v["thin"] + v["scored"]), 3) for k, v in groups.items()},
            "note": "SYNTHETIC data. Audit harness only."}
