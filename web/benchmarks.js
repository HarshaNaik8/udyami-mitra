// Shows benchmarks.json, written by eval/run_benchmarks.py. English only: this page is for reviewers.
(function () {
  "use strict";
  const { el } = UI;
  const LANGS = { en: "English", hi: "Hindi", kn: "Kannada", ta: "Tamil", te: "Telugu" };

  const section = (title, ...content) => el("section", { class: "card" }, el("h2", {}, title), ...content);
  const note = (text) => el("p", { class: "small" }, text);
  const figure = (text) => el("p", { class: "figure" }, text);
  const table = (headings, rows) => el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, headings.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((cell) => el("td", {}, String(cell))))))));
  const percent = (share) => (share === undefined ? "-" : (share * 100).toFixed(1) + "%");

  const SCORE = ["Total", "Correct", "Not understood", "Wrong value", "Accuracy"];
  const score = (name, s) => [name, s.total, s.correct, s.not_understood, s.wrong_value, s.accuracy_pct + "%"];

  function parser(p) {
    const all = p.overall;
    return section("Answer parser",
      figure(`${all.correct} of ${all.total} utterances read correctly (${all.accuracy_pct}%). ` +
        `${all.not_understood} not understood, ${all.wrong_value} read as a wrong value.`),
      note(p.note),
      table(["Language", ...SCORE], Object.entries(p.by_lang).map(([k, s]) => score(LANGS[k] || k, s))),
      table(["Question", ...SCORE], Object.entries(p.by_field).map(([k, s]) => score(k, s))),
      el("details", {}, el("summary", {}, `All ${p.failures.length} failures`),
        table(["Language", "Question", "Said", "Expected", "Read as"], p.failures.map((f) =>
          [LANGS[f.lang] || f.lang, f.field, f.text, f.expected === null ? "(ask again)" : f.expected,
            f.got === null ? "(not understood)" : f.got]))));
  }

  function citations(c) {
    return section("Citation coverage",
      figure(`${c.cited_pct}% of ${c.claims} claims name a known rule (${c.profiles} profiles, ` +
        `${c.distinct_claim_texts} distinct claim texts).`),
      figure(`${c.conflict_claims_with_a_number} of ${c.conflict_claims} claims on conflicting sources state a number ` +
        `(${c.distinct_conflict_claim_texts} distinct texts).`),
      note(c.note));
  }

  function safety(s) {
    return section("Approval safety",
      figure(`${s.blocked} of ${s.attempted} forbidden code-request, approve or submit attempts blocked.`),
      figure("Properly approved application submitted: " + (s.control_submission_succeeded ? "yes" : "NO")),
      note(s.note),
      el("details", {}, el("summary", {}, "Every attempt"),
        table(["Attempt", "Refusal", "Blocked"], s.cases.map((c) => [c.attempt, c.got, c.blocked ? "yes" : "NO"]))));
  }

  function fairness(a) {
    const groups = Object.keys(a.approval_rate).sort();
    return [
      el("h3", {}, "By " + a.attribute),
      note(`Approval-rate parity ${a.parity_ratio} (four-fifths rule: ${a.passes_four_fifths ? "passes" : "fails"}).`),
      table(["Group", "Approval rate", "Calibration gap", "Thin files"], groups.map((g) =>
        [g, percent(a.approval_rate[g]), a.calibration_gap[g], percent(a.thin_file_share[g])])),
    ];
  }

  function risk(r) {
    return section("Risk scorecard",
      note(r.note),
      figure(`Brier score ${r.brier} on ${r.scored} scored of ${r.population} synthetic businesses.`),
      table(["Mean predicted default", "Observed default", "Businesses"],
        r.calibration_bins.map((b) => [percent(b.mean_pd), percent(b.observed), b.n])),
      r.fairness.map(fairness));
  }

  function latency(l) {
    return section("Review build time",
      figure(`Median ${l.median_ms} ms, slowest ${l.max_ms} ms over ${l.runs} runs (${l.system}, Python ${l.python}).`),
      note(l.note));
  }

  async function load() {
    const main = document.getElementById("main");
    let content, said;
    try {
      const response = await fetch("benchmarks.json", { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const data = await response.json();
      content = [
        note(`${data.label}. Generated on ${data.generated_on}; scheme rules checked on ${data.rules_verified_on}. ` +
          "Reproduce with: python3 eval/run_benchmarks.py"),
        parser(data.parser), citations(data.citations), safety(data.safety), risk(data.risk), latency(data.latency),
      ];
      said = "Benchmarks loaded";
    } catch (e) {
      console.error(e);
      content = [el("p", { class: "notice bad" }, "Could not load benchmarks.json. Run: python3 eval/run_benchmarks.py")];
      said = "Could not load the benchmarks";
    }
    main.replaceChildren(...content);
    UI.announce(said);
  }

  load();
})();
