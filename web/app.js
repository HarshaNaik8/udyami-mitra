// The owner app. The server decides everything; this only shows it. The owner token and case id live in
// sessionStorage; statement contents and one-time codes are never written to browser storage.
(function () {
  "use strict";
  const { el, svg, icon, button, money, api, errorBox } = UI;

  const FIELDS = ["sector", "loan_needed", "greenfield", "location", "age", "gender", "category", "prior_tarun_repaid", "in_default"];
  const CHOICE_ICONS = {
    sector: { manufacturing: "factory", service: "tools", trading: "shop", agri_allied: "leaf" },
    greenfield: { true: "sprout", false: "clock" },
    location: { rural: "village", urban: "city" },
  };
  const SCOPES = ["upi_statement", "ai_processing", "share_with_lender", "cafe_assist"];
  const STEPS = [["talk", "talk"], ["consent", "shield"], ["statement", "rupee"], ["review", "list"], ["send", "send"]];
  const VERDICTS = { ELIGIBLE: ["good", "check"], CHECK_WITH_BANK: ["warn", "question"], NOT_ELIGIBLE: ["off", "cross"] };
  const BANDS = { LOW: ["good", "check"], MEDIUM: ["warn", "question"], HIGH_REFER: ["bad", "warning"], NEEDS_MORE_DATA: ["off", "clock"] };
  const AGENTS = { cashflow: "cashflow", matches: "matcher", memo: "cam" };
  const MAX_CSV = 900000;
  const MONEY_FIELDS = ["loan_needed", "avg_monthly_inflow", "excluded_non_business_credits", "monthly_surplus", "emi"];
  const PERCENT_FIELDS = ["margin_pct_assumed", "annual_rate_pct"];
  // the server's refusals about codes, in the owner's language
  const OTP_ERRORS = {
    "wrong code": "otp_wrong",
    "the code has expired": "otp_expired",
    "too many attempts: request a new code": "otp_attempts",
    "no code is active: request a new one": "otp_none",
    "too many wrong codes: try again later": "otp_locked",
    "too many code requests: try again later": "otp_requests",
  };
  // after these the code on screen can no longer approve anything
  const DEAD_CODE = ["the code has expired", "too many attempts: request a new code", "no code is active: request a new one"];

  function stored(name, value) {
    try {
      if (value === undefined) return sessionStorage.getItem(name);
      if (value === null) sessionStorage.removeItem(name);
      else sessionStorage.setItem(name, value);
    } catch (e) { /* blocked site data: the session lasts until reload */ }
    return null;
  }

  const state = {
    lang: stored("lang") || "en",
    caseId: stored("case_id"),
    token: stored("owner_token"),
    screen: stored("screen") || "talk",
    info: null,             // GET /api/cases/{id}
    prompt: null,           // what the conversation shows
    heard: "",
    review: null,
    otp: null,              // reply to the OTP request, in memory only
    ticket: null,
    approved: false,
    submission: null,
    analysis: null,
    audit: null,
    pending: [],
    busy: false,
    listening: false,
    error: null,
    notice: null,
    confirmDelete: false,
    epoch: 0,               // grows with every change, so a reply made before it is not applied after it
    stale: false,           // the case could not be re-read after a failed step: try again when possible
  };
  const focus = UI.focusKeeper();
  let gets = 0;             // only the latest read of the case is applied
  let spoken = "";
  let sending = false;      // a conversation step is on its way

  const t = (key, values) => I18N.t(state.lang, key, values);
  const locale = () => I18N.SPEECH[state.lang];
  const casePath = (action) => "/api/cases/" + state.caseId + (action ? "/" + action : "");
  // A request for the case that is open now. Its reply and its errors are dropped if another case is open by then.
  async function call(method, action, body, timeout) {
    const caseId = state.caseId;
    let reply, failure = null;
    try {
      reply = await api(method, casePath(action), { token: state.token, body: body, timeout: timeout });
    } catch (e) {
      failure = e;
    }
    if (caseId !== state.caseId) throw new UI.Stale();
    if (failure) throw failure;
    return reply;
  }

  // Read the case as the server has it now, after sending what is waiting. False if something newer happened while
  // reading: then neither the reply nor its error counts.
  async function syncCase() {
    await outbox.flush();
    const epoch = state.epoch, ticket = ++gets;
    const current = () => epoch === state.epoch && ticket === gets;
    let info;
    try {
      info = await call("GET", "");
    } catch (e) {
      if (!current()) return false;
      throw e;
    }
    if (!current()) return false;
    applyInfo(info);
    state.stale = false;
    return true;
  }

  const outbox = Outbox.createOutbox({
    storage: Outbox.browserStorage(window.indexedDB),
    fetch: (url, options) => fetch(url, { ...options, signal: AbortSignal.timeout(20000) }),
    caseId: () => state.caseId,
    token: () => state.token,
    onResult: applyQueued,
    onDrop: (item, status, data) => {
      if (item.caseId !== state.caseId) return;
      if (status === 401) return abandon();
      state.notice = { key: "dropped", detail: data.message || "" };
      refresh();
    },
    onChange: (items) => { state.pending = items; paintBadge(); },
    onStall: () => render(),
  });

  function applyQueued(item, data) {
    if (item.caseId !== state.caseId) return;
    state.epoch++;
    if (item.action === "consent") {
      applyInfo(data);
      const scope = JSON.parse(item.body).scope;
      if (!data.consents.share_with_lender) state.otp = null;
      // only these two change what a review says; the others leave the one on screen standing
      if (scope === "upi_statement" || scope === "ai_processing") {
        state.review = null;
        state.otp = null;
      }
      if (!data.consents.cafe_assist) state.ticket = null;
      if (!data.consents.upi_statement) state.analysis = null;
    } else {
      state.prompt = data;
      state.review = null;
      state.approved = false;
      state.otp = null;
    }
    if (!state.review && (state.screen === "review" || state.screen === "send")) setTimeout(loadReview);
    render();
  }

  function applyInfo(info) {
    state.info = info;
    state.prompt = info.prompt;
    state.approved = info.status === "APPROVED";
    if (info.status === "SUBMITTED_SIMULATED") state.submission = state.submission || { status: info.status };
  }

  // The server no longer knows this case or token: nothing waiting for it can be sent.
  function abandon() {
    outbox.clear();
    forget();
  }

  function forget() {
    ["case_id", "owner_token", "screen"].forEach((name) => stored(name, null));
    Object.assign(state, { caseId: null, token: null, info: null, prompt: null, heard: "", review: null, otp: null,
      ticket: null, approved: false, submission: null, analysis: null, audit: null, pending: [], screen: "talk",
      confirmDelete: false, stale: false, error: null, notice: null });
    state.epoch++;
    spoken = "";
    render();
  }

  // Run one live request with the buttons disabled. Returns false if it failed.
  async function run(work) {
    if (state.busy) return false;
    const caseId = state.caseId;
    state.busy = true;
    state.error = null;
    state.notice = null;
    render();
    try {
      await work();
      return true;
    } catch (e) {
      if (e instanceof UI.Stale || (caseId && caseId !== state.caseId)) return false;
      if (!(e instanceof UI.ApiError)) console.error(e);
      if (e.status === 401 && caseId) abandon();
      state.error = e;
      return false;
    } finally {
      state.busy = false;
      render();
    }
  }

  // For steps that must never be queued: what is already waiting goes first, then this one goes now or not at all.
  const live = (work) => run(() => sendNow(work));

  async function sendNow(work) {
    await outbox.flush();
    if (!navigator.onLine || (await outbox.pending()).length) {
      const key = navigator.onLine && outbox.failure() === "server" ? "server_stuck" : "need_live";
      throw Object.assign(new UI.ApiError(0, "network", ""), { key: key });
    }
    try {
      await work();
    } catch (e) {
      if (e.network) e.key = "need_live";
      throw e;
    }
  }

  async function queue(action, body) {
    const talking = action !== "consent";
    if (talking && sending) return;                     // a double tap must not answer the next question too
    sending = sending || talking;
    state.error = null;
    state.notice = null;
    state.epoch++;
    if (action === "consent" && body.scope === "share_with_lender" && !body.granted) {
      state.otp = null;
      state.approved = false;
    }
    try {
      await outbox.enqueue(action, body);
      render();
      await outbox.flush();
    } finally {
      if (talking) sending = false;
    }
    render();
  }

  async function refresh() {
    if (!state.caseId) return render();
    try {
      if (await syncCase()) state.error = null;
    } catch (e) {
      if (e instanceof UI.Stale) return;
      if (e.status === 401 || e.status === 404) return abandon();
      state.error = e;
    }
    render();
  }

  async function discardPending() {
    if (!(await outbox.discard())) return;
    state.epoch++;
    state.heard = "";
    await refresh();
  }

  async function start(lang) {
    state.lang = lang;
    stored("lang", lang);
    await run(async () => {
      let made;
      try {
        made = await api("POST", "/api/cases", { body: { lang: lang } });
      } catch (e) {
        if (e.network) e.key = "need_live";
        throw e;
      }
      state.epoch++;
      state.caseId = made.case_id;
      state.token = made.owner_token;
      state.screen = "talk";
      stored("case_id", made.case_id);
      stored("owner_token", made.owner_token);
      stored("screen", "talk");
      state.prompt = made.prompt;
      state.info = { status: "INTAKE", consents: {}, prompt: made.prompt, has_statement: false };
    });
  }

  // Any screen, any time: the words change at once, and the server asks its next question in the new language.
  async function changeLanguage(lang) {
    state.lang = lang;
    stored("lang", lang);
    Voice.stop();
    spoken = "";
    state.error = null;
    render();
    if (!state.caseId) return;
    await run(async () => {
      const info = await call("POST", "language", { lang: lang });
      state.epoch++;
      applyInfo(info);
      state.review = null;      // its explanations were written in the old language
    });
    if (state.screen === "review" || state.screen === "send") await loadReview();
  }

  function paintLanguage() {
    const picker = document.getElementById("lang");
    if (!picker) return;
    if (!picker.childNodes.length) {
      picker.append(...I18N.LANGS.map((lang) => el("option", { value: lang, lang: lang }, I18N.NAMES[lang])));
      picker.addEventListener("change", () => changeLanguage(picker.value));
    }
    picker.value = state.lang;
    picker.disabled = state.busy;
    document.getElementById("lang-label").textContent = t("language");
  }

  function go(screen) {
    state.screen = screen;
    stored("screen", screen);
    state.error = null;
    state.notice = null;
    state.confirmDelete = false;
    Voice.stop();
    spoken = "";
    render();
    window.scrollTo(0, 0);
    if (screen === "review" || screen === "send") loadReview();
    else if (screen === "consent" || screen === "statement") refresh();
  }

  async function loadReview() {
    if (state.review || state.busy) return;
    let epoch = state.epoch;
    await live(async () => {
      epoch = state.epoch;
      await readReview(epoch);
    });
    reloadIfOvertaken(epoch);
  }

  async function readReview(epoch) {
    await syncCase();
    if (epoch !== state.epoch || !state.info) return;
    if (!state.info.prompt.done && state.info.status !== "SUBMITTED_SIMULATED") return;
    const review = await call("GET", "review", undefined, 90000);
    if (epoch !== state.epoch) return;
    state.review = review;
    if (state.otp && state.otp.packet_hash !== review.packet_hash) state.otp = null;
  }

  // a change made while the review was loading: ask again
  function reloadIfOvertaken(epoch) {
    if (!state.review && epoch !== state.epoch && state.caseId && (state.screen === "review" || state.screen === "send")) {
      setTimeout(loadReview);
    }
  }

  // ---- small pieces

  const heading = (key) => el("h2", { id: "screen-heading", tabindex: "-1" }, t(key));
  const notice = (kind, iconName, ...content) => el("div", { class: "notice " + kind }, icon(iconName), el("div", {}, ...content));
  const simulated = () => el("span", { class: "tag sim" }, "SIMULATED");
  const nextButton = (screen, key) => button(t(key || "next"), "send", { id: "next-" + screen, class: "primary wide", onclick: () => go(screen) });
  const row = (label, value) => el("div", { class: "row" }, el("dt", {}, label), el("dd", {}, value));
  const chip = (map, value, prefix) => {
    const [kind, iconName] = map[value] || ["off", "question"];
    return el("span", { class: "chip " + kind }, icon(iconName), el("span", {}, t(prefix + value)));
  };

  // ---- screens

  function languageScreen() {
    return [
      el("div", { class: "hero" }, el("img", { src: "icon.svg", alt: "", width: "72", height: "72" }),
        el("h2", { id: "screen-heading", tabindex: "-1" }, I18N.t("en", "choose_lang")), el("p", {}, "भाषा · ಭಾಷೆ · மொழி · భాష")),
      el("div", { class: "stack" }, ["kn", "hi", "ta", "te", "en"].map((lang) =>
        el("button", { type: "button", id: "lang-" + lang, class: "btn lang-choice", lang: lang, disabled: state.busy, onclick: () => start(lang) },
          I18N.NAMES[lang]))),
      el("p", { class: "small center" }, el("a", { href: "cafe.html" }, t("cafe_screen"))),
    ];
  }

  const isYesNo = (options) => options.length === 2 && options[0].value === true && options[0].label === t("yes") && options[1].value === false;

  const say = (text) => queue("dialog", { text: text });

  function talkScreen() {
    const prompt = state.prompt;
    if (!prompt) return [heading("nav_talk"), button(t("retry"), "clock", { id: "retry", class: "wide", onclick: refresh })];
    const waiting = state.pending.some((i) => i.action !== "consent");
    const done = prompt.done || prompt.type === "done";
    const out = [];
    const index = FIELDS.indexOf(prompt.field);
    if (index >= 0) {
      out.push(el("div", { class: "progress" }, el("span", { class: "small" }, t("question_of", { n: index + 1, total: FIELDS.length })),
        el("progress", { max: String(FIELDS.length), value: String(index) })));
    }
    out.push(el("section", { class: "card question" },
      done ? el("div", { class: "big-ok" }, icon("check")) : null,
      el("h2", { id: "screen-heading", tabindex: "-1", class: "question-text" }, prompt.text),
      Voice.canSpeak(locale(), prompt.text)
        ? button(t("listen_again"), "speaker", { id: "listen", class: "quiet", onclick: () => Voice.speak(prompt.text, locale()) })
        : el("p", { class: "small" }, t("no_voice"))));
    if (prompt.proposed_by === "ai") out.push(notice("warn", "warning", el("p", {}, t("ai_suggested"))));
    if (state.heard) out.push(el("p", { class: "heard" }, t("you_said") + ": “" + state.heard + "”"));
    if (done) {
      out.push(nextButton("consent"));
      return out;
    }
    if (waiting) {
      out.push(sending && navigator.onLine && !outbox.failure() ? el("p", { class: "center" }, t("loading"))
        : notice("warn", "clock", el("p", {}, t("saved_waiting"))));
      return out;
    }

    const options = prompt.options || [];
    if (isYesNo(options)) {
      out.push(el("div", { class: "yesno" },
        button(options[0].label, "check", { id: "yn-yes", class: "yes", onclick: () => { state.heard = ""; say(options[0].label); } }),
        button(options[1].label, "cross", { id: "yn-no", class: "no", onclick: () => { state.heard = ""; say(options[1].label); } })));
    } else if (options.length) {
      out.push(el("div", { class: "choices" }, options.map((option) => {
        const iconName = (CHOICE_ICONS[prompt.field] || {})[String(option.value)];
        return button(option.label, iconName, {
          id: "choice-" + option.value, class: "choice",
          onclick: () => { state.heard = ""; queue("answer", { field: prompt.field, value: option.value }); },
        });
      })));
    }

    if (Voice.canListen) {
      out.push(el("div", { class: "mic-area" },
        el("button", { type: "button", id: "mic", class: "mic" + (state.listening ? " on" : ""), "aria-label": t("speak_now"), disabled: state.listening, onclick: hear }, icon("mic")),
        el("p", {}, t(state.listening ? "listening" : "speak_now")),
        el("p", { class: "small" }, t("voice_note"))));
    } else {
      out.push(el("p", { class: "small" }, t("no_mic")));
    }

    const input = el("input", { id: "answer-text", type: "text", maxlength: "200", autocomplete: "off",
      inputmode: prompt.field === "age" ? "numeric" : "text" });
    out.push(el("form", { class: "typed", onsubmit: (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (text) { input.value = ""; state.heard = text; say(text); }
    } },
      el("label", { for: "answer-text" }, t("type_here")),
      el("div", { class: "typed-row" }, input,
        el("button", { type: "submit", id: "answer-send", class: "btn primary", "aria-label": t("send_text") }, icon("send")))));
    return out;
  }

  async function hear() {
    state.listening = true;
    state.error = null;
    render();
    const caseId = state.caseId;
    try {
      const text = await Voice.listen(locale());
      state.listening = false;
      if (caseId !== state.caseId || state.screen !== "talk") return render();
      state.heard = text;
      await say(text);
    } catch (e) {
      state.listening = false;
      if (state.screen === "talk") state.error = Object.assign(new UI.ApiError(0, "network", ""), { key: "mic_failed" });
      render();
    }
  }

  function consentRow(scope) {
    const queued = state.pending.filter((i) => i.action === "consent").map((i) => JSON.parse(i.body)).filter((b) => b.scope === scope);
    const granted = queued.length ? queued[queued.length - 1].granted : Boolean(state.info && state.info.consents[scope]);
    return el("section", { class: "card consent" + (granted ? " granted" : "") },
      el("h3", { id: "c-" + scope }, t("consent_" + scope)),
      el("p", {}, t("consent_" + scope + "_why")),
      el("button", { type: "button", id: "sw-" + scope, class: "switch", role: "switch", "aria-checked": String(granted), "aria-labelledby": "c-" + scope,
        onclick: async () => { await queue("consent", { scope: scope, granted: !granted }); } },
        el("span", { class: "knob" }, icon(granted ? "check" : "cross")),
        el("span", {}, t(granted ? "allowed" : "not_allowed")),
        queued.length ? el("span", { class: "tag" }, t("waiting")) : null));
  }

  function consentScreen() {
    return [heading("consent_title"), el("p", {}, t("consent_intro")), SCOPES.map(consentRow), nextButton("statement")];
  }

  async function sendStatement(getCsv, margin) {
    await live(async () => {
      const csv = await getCsv();
      state.epoch++;
      const analysis = await call("POST", "statement", { csv: csv, margin_pct: margin }, 60000);
      state.epoch++;
      state.analysis = analysis;
      state.review = null;
      state.otp = null;
      await syncCase();
    });
  }

  function statementScreen() {
    const consented = state.info && state.info.consents.upi_statement;
    const out = [heading("statement_title")];
    if (!consented) {
      out.push(notice("warn", "shield", el("p", {}, t("err_consent_required"))), consentRow("upi_statement"));
      return out;
    }
    const margin = el("select", { id: "margin" }, [10, 15, 20, 25, 30, 40, 50].map((n) =>
      el("option", { value: String(n), selected: n === 25 }, "₹" + n)));
    const file = el("input", { id: "csv-file", type: "file", accept: ".csv,text/csv", class: "visually-hidden", disabled: state.busy,
      onchange: () => {
        const chosen = file.files[0];
        if (!chosen) return;
        if (chosen.size > MAX_CSV) {
          state.error = Object.assign(new UI.ApiError(0, "bad_request", ""), { key: "file_too_big" });
          return render();
        }
        sendStatement(() => chosen.text(), Number(margin.value));
      } });
    out.push(
      el("div", { class: "field" }, el("label", { for: "margin" }, t("margin_label")), margin),
      el("div", { class: "stack" },
        el("div", {}, file, el("label", { for: "csv-file", class: "btn primary wide" }, icon("upload"), el("span", {}, t("upload_csv")))),
        button(t("use_sample"), "list", { id: "use-sample", class: "wide", disabled: state.busy,
          onclick: () => sendStatement(async () => (await api("GET", "/api/sample-statement")).csv, Number(margin.value)) })),
      el("p", { class: "small" }, t("statement_not_kept")));
    if (state.info.has_statement) {
      out.push(notice("good", "check", el("p", {}, state.analysis ? t("statement_read", { n: state.analysis.months }) : t("done"))),
        nextButton("review", "see_results"));
    }
    return out;
  }

  function narration(key) {
    const review = state.review;
    const text = review.narration && review.narration[key];
    if (!text) return null;
    const trace = (review.agent_trace || []).find((entry) => entry.agent === AGENTS[key]);
    const lyzr = trace && trace.source === "lyzr";
    return el("div", { class: "narration" },
      el("div", { class: "narration-head" }, el("strong", {}, t("explain_title")),
        el("span", { class: "tag " + (lyzr ? "ai" : "") }, t(lyzr ? "by_lyzr" : "by_template"))),
      el("p", {}, Content.tidy(state.lang, text)),
      el("p", { class: "small extra" }, t("extra_only")),
      Voice.canSpeak(locale(), text) ? button(t("listen_again"), "speaker", { id: "listen-" + key, class: "quiet", onclick: () => Voice.speak(text, locale()) }) : null);
  }

  function schemeCard(match, index) {
    const cites = match.claims.flatMap((c) => c.cites);
    const [kind] = VERDICTS[match.verdict] || ["off"];
    return el("section", { class: "card scheme " + kind },
      el("div", { class: "scheme-head" }, el("h3", {}, match.scheme + (match.tier ? " · " + match.tier : "")),
        chip(VERDICTS, match.verdict, "verdict_")),
      match.subsidy_estimate !== undefined ? el("p", { class: "figure" }, t("subsidy", { n: money(match.subsidy_estimate) + " (" + match.subsidy_rate_pct + "%)" })) : null,
      cites.some((c) => c.status === "CONFLICT") ? notice("warn", "warning", el("p", {}, t("conflict_warning"))) : null,
      el("ul", { class: "claims" }, match.claims.map((c) => el("li", {}, Content.text(state.lang, c.text)))),
      el("details", {}, el("summary", { id: "why-" + index }, t("why_rules")),
        cites.map((c) => el("div", { class: "cite" + (c.status === "CONFLICT" ? " conflict" : "") },
          el("p", {}, el("strong", {}, t("rule") + " " + c.rule), " ", el("span", { class: "tag" }, Content.word(state.lang, c.type) + " · " + Content.word(state.lang, c.status))),
          c.note ? el("p", { class: "small" }, Content.text(state.lang, c.note)) : null,
          el("p", { class: "small" }, t("verified_on", { n: c.verified_on })),
          /^https?:/.test(c.source) ? el("a", { id: "src-" + index + "-" + c.rule, class: "source", href: c.source, target: "_blank", rel: "noopener noreferrer" }, t("source_link")) : null))));
  }

  function bars(monthly) {
    const months = Object.keys(monthly).sort();
    const peak = Math.max(1, ...months.map((m) => monthly[m]));
    const chart = svg("svg", { viewBox: "0 0 320 " + months.length * 22, class: "bars", role: "img", "aria-label": t("cashflow") });
    months.forEach((month, i) => {
      const y = i * 22;
      const label = svg("text", { x: "0", y: String(y + 14) });
      label.textContent = month;
      const value = svg("text", { x: "320", y: String(y + 14), "text-anchor": "end" });
      value.textContent = money(monthly[month]);
      chart.append(label,
        svg("rect", { x: "62", y: String(y + 3), height: "15", rx: "3", width: String(Math.max(2, Math.round(180 * monthly[month] / peak))) }),
        value);
    });
    return chart;
  }

  function reviewGate() {
    if (!state.review) {
      if (state.busy) return [el("p", { class: "center" }, t("loading"))];
      if (state.info && !state.info.prompt.done) return [notice("warn", "talk", el("p", {}, t("finish_talk_first"))), nextButton("talk")];
      return [button(t("retry"), "clock", { id: "retry", class: "wide", onclick: loadReview })];
    }
    return null;
  }

  function reviewScreen() {
    const out = [heading("review_title")];
    const gate = reviewGate();
    if (gate) return out.concat(gate);
    const review = state.review;
    if (review.status === "MATCHES_ONLY") {
      out.push(notice("warn", "rupee", el("p", {}, t("matches_only"))), nextButton("statement"));
    }
    out.push(el("h3", { class: "section" }, t("schemes")), review.matches.map(schemeCard), narration("matches"));
    if (review.analysis) {
      const a = review.analysis, d = review.dscr, terms = review.packet.terms;
      out.push(el("h3", { class: "section" }, t("cashflow")),
        el("section", { class: "card" }, bars(a.monthly_inflow),
          el("dl", {}, row(t("avg_income"), money(a.avg_monthly_inflow)), row(t("surplus"), money(a.monthly_surplus)),
            row(t("emi"), money(d.emi)), row(t("dscr"), d.dscr === null ? "-" : String(d.dscr))),
          el("p", { class: "small" }, t("terms", { rate: terms.annual_rate_pct, months: terms.tenure_months }))),
        narration("cashflow"),
        el("h3", { class: "section" }, t("risk_title")),
        el("section", { class: "card" }, chip(BANDS, review.risk.band, "band_"),
          el("ul", { class: "reasons" }, review.risk.reasons.map((reason) => {
            const points = /^([+-]\d+):\s*(.*)$/.exec(reason);
            if (!points) return el("li", {}, Content.text(state.lang, reason));
            return el("li", {}, el("span", { class: "points " + (points[1].startsWith("+") ? "good" : "bad") }, points[1]), el("span", {}, Content.text(state.lang, points[2])));
          }))),
        narration("memo"),
        el("details", { class: "card" }, el("summary", { id: "memo-summary" }, t("memo_title") + (state.lang === "en" ? "" : " (English)")), el("pre", { lang: "en" }, review.memo)));
    }
    out.push(el("p", { class: "small" }, t("bank_decides"), " ", simulated()));
    if (review.analysis) out.push(nextButton("send"));
    return out;
  }

  // otp, approve and submit: whatever goes wrong, what the server now says about the case is what counts.
  // The buttons stay disabled until that has been read.
  async function decide(work, succeeded) {
    let reloaded = null;
    await run(async () => {
      try {
        await sendNow(work);
      } catch (error) {
        if (!(error instanceof UI.ApiError) || error.status === 401) throw error;
        if (OTP_ERRORS[error.message]) error.key = OTP_ERRORS[error.message];
        // a mistyped code or a refused resend leaves the code and its form: the code is still good
        const drop = error.status === 409 || error.code === "consent_required" || DEAD_CODE.includes(error.message);
        if (drop) {
          state.epoch++;
          state.review = null;
          state.otp = null;
        }
        try {
          await syncCase();
          if (drop) {
            reloaded = state.epoch;
            await readReview(reloaded);
          }
        } catch (e) {
          if (e instanceof UI.Stale || e.status === 401) throw e;
          if (e.status === 404) return abandon();
          state.stale = true;                    // read it again when possible; the first error is what to show
        }
        if (!drop && succeeded()) {              // the step went through and only its reply was lost
          state.otp = null;
          return;
        }
        throw error;
      }
    });
    if (reloaded !== null) reloadIfOvertaken(reloaded);
  }

  async function requestOtp() {
    if (!state.review) return;
    await decide(async () => {
      const shown = state.review.packet_hash, epoch = state.epoch;
      const reply = await call("POST", "otp");
      // the code is for what was on screen when it was asked for, and that is what gets approved
      if (epoch === state.epoch && state.review) state.otp = { ...reply, packet_hash: shown };
    }, () => false);
  }

  async function approve(code) {
    const asked = state.otp;
    if (!asked) return;
    await decide(async () => {
      await call("POST", "approve", { otp: code, packet_hash: asked.packet_hash });
      state.epoch++;
      state.otp = null;
      state.approved = true;
      await syncCase();
    }, () => state.approved);
  }

  async function submit() {
    await decide(async () => {
      const result = await call("POST", "submit", undefined, 30000);
      state.epoch++;
      state.submission = result;
      await syncCase();
    }, () => Boolean(state.submission));
  }

  function packetValue(field, value) {
    if (value === null) return "-";
    if (typeof value === "boolean") return t(value ? "yes" : "no");
    if (MONEY_FIELDS.includes(field)) return money(value);
    if (PERCENT_FIELDS.includes(field)) return value + "%";
    if (field === "risk") return chip(BANDS, value, "band_");
    if (field === "mode") return el("span", { class: "tag sim" }, value);
    const key = { sector: "sector_", location: "loc_", entity: "ent_" }[field];
    return key && I18N.STRINGS.en[key + value] ? t(key + value) : Content.word(state.lang, String(value));
  }

  const packetLabel = (field) => (I18N.STRINGS.en["pk_" + field] ? t("pk_" + field) : field);

  // Everything the owner's approval covers, field by field, exactly as it is in the packet.
  function packetCard(review) {
    const rows = [];
    for (const [name, value] of Object.entries(review.packet)) {
      if (name === "schemes") continue;
      const fields = value !== null && typeof value === "object" ? Object.entries(value) : [[name, value]];
      rows.push(...fields.map(([field, v]) => row(packetLabel(field), packetValue(field, v))));
    }
    return el("section", { class: "card" }, el("h3", {}, t("summary")), el("dl", {}, rows),
      el("h3", {}, packetLabel("schemes")),
      el("div", { class: "chips" }, review.packet.schemes.map((m) => el("div", {}, el("strong", {}, m.scheme + " "), chip(VERDICTS, m.verdict, "verdict_")))),
      el("p", { class: "small" }, t("ref_code") + ": ", el("code", {}, review.packet_hash.slice(0, 12))));
  }

  function approvalSection() {
    const review = state.review;
    if (!review.analysis) return [notice("warn", "rupee", el("p", {}, t("need_statement"))), nextButton("statement")];
    const out = [packetCard(review)];
    if (state.submission) {
      out.push(notice("good", "check", el("p", {}, t("submitted")), el("p", {}, simulated())));
      return out;
    }
    if (!(state.info && state.info.consents.share_with_lender)) return out.concat(consentRow("share_with_lender"));
    if (state.approved) {
      out.push(notice("good", "check", el("p", {}, t("approved_now"))),
        button(t("submit"), "send", { id: "submit", class: "primary wide", disabled: state.busy, onclick: submit }));
      return out;
    }
    if (!state.otp) {
      out.push(button(t("get_otp"), "shield", { id: "get-otp", class: "primary wide", disabled: state.busy, onclick: requestOtp }));
      return out;
    }
    const input = el("input", { id: "otp", class: "code", type: "text", inputmode: "numeric", autocomplete: "one-time-code",
      pattern: "[0-9]{6}", maxlength: "6", required: true });
    out.push(
      el("div", { class: "sms" }, state.otp.demo_otp
        ? [el("p", {}, t("sms_simulated")), el("p", { class: "big-code" }, state.otp.demo_otp)]
        : el("p", {}, t("sms_sent"))),
      el("form", { class: "stack", onsubmit: (event) => {
        event.preventDefault();
        const code = input.value.trim();
        input.value = "";
        approve(code);
      } },
        el("label", { for: "otp" }, t("enter_otp")), input,
        el("button", { type: "submit", id: "approve", class: "btn yes wide", disabled: state.busy }, icon("check"), el("span", {}, t("approve")))),
      button(t("get_otp"), "clock", { id: "otp-again", class: "quiet", disabled: state.busy, onclick: requestOtp }));
    return out;
  }

  function cafeSection() {
    const out = [el("h3", { class: "section" }, t("cafe_title"), " ", simulated())];
    if (!(state.info && state.info.consents.cafe_assist)) return out.concat(consentRow("cafe_assist"));
    const ticket = state.ticket;
    if (ticket) {
      out.push(el("section", { class: "card center" }, el("p", {}, t("cafe_show_code")), el("p", { class: "big-code" }, ticket.code),
        ticket.qr_svg
          ? el("img", { class: "qr", alt: t("qr_alt"), src: "data:image/svg+xml;charset=utf-8," + encodeURIComponent(ticket.qr_svg) })
          : el("p", { class: "small" }, t("no_qr")),
        el("p", { class: "small" }, t("valid_hours", { n: Math.max(1, Math.round(ticket.expires_in / 3600)) })),
        el("p", {}, el("a", { id: "open-cafe", href: "cafe.html", target: "_blank", rel: "noopener" }, t("open_cafe")))));
    }
    out.push(button(t("cafe_get_code"), "shop", { id: "cafe-code", class: "wide", disabled: state.busy,
      onclick: () => live(async () => {
        const epoch = state.epoch;
        const reply = await call("POST", "cafe-ticket");
        if (epoch === state.epoch) state.ticket = reply;
      }) }));
    return out;
  }

  function sendScreen() {
    const out = [heading("send_title")];
    const gate = reviewGate();
    if (gate) return out.concat(gate);
    return out.concat(approvalSection(), cafeSection(), el("p", { class: "small" }, t("need_live")));
  }

  function auditList() {
    const audit = state.audit;
    return [
      notice(audit.valid ? "good" : "bad", audit.valid ? "check" : "warning", el("p", {}, t(audit.valid ? "log_valid" : "log_broken"))),
      el("ol", { class: "log" }, audit.entries.slice().reverse().map((entry) => {
        const who = entry.actor.split(":")[0];
        const action = I18N.STRINGS.en["act_" + entry.action] ? t("act_" + entry.action) : entry.action;
        const scope = entry.detail && entry.detail.scope;
        return el("li", {}, el("strong", {}, action), scope && SCOPES.includes(scope) ? el("span", {}, " · " + t("consent_" + scope)) : null,
          el("span", { class: "small" }, " " + (I18N.STRINGS.en["actor_" + who] ? t("actor_" + who) : who) + " · " +
            new Date(entry.ts * 1000).toLocaleTimeString("en-IN")));
      })),
    ];
  }

  // Not queued, but nothing waiting may stand in its way: erasing the case makes those items pointless.
  async function erase() {
    await run(async () => {
      try {
        if (!navigator.onLine) throw new UI.ApiError(0, "network", "");
        await call("DELETE", "");
      } catch (e) {
        if (e.network) e.key = "need_live";
        throw e;
      }
      await outbox.clear();
      forget();
      state.notice = { key: "deleted" };
    });
  }

  function footer() {
    return el("section", { class: "footer" },
      el("h2", { class: "visually-hidden" }, t("log_title")),
      button(t("log_show"), "list", { id: "log-toggle", class: "quiet wide", "aria-expanded": String(Boolean(state.audit)), onclick: () => {
        if (state.audit) { state.audit = null; return render(); }
        live(async () => { state.audit = await call("GET", "audit"); });
      } }),
      state.audit ? auditList() : null,
      state.confirmDelete
        ? el("div", { class: "card danger" }, el("p", {}, t("delete_confirm")),
          el("div", { class: "yesno" }, button(t("delete_yes"), "trash", { id: "delete-yes", class: "no", disabled: state.busy, onclick: erase }),
            button(t("cancel"), "cross", { id: "delete-cancel", onclick: () => { state.confirmDelete = false; render(); } })))
        : button(t("delete_data"), "trash", { id: "delete", class: "quiet wide danger-text", onclick: () => { state.confirmDelete = true; render(); } }),
      el("p", { class: "small center" }, t("simulated_note")));
  }

  // ---- frame

  function paintBadge() {
    const badge = document.getElementById("badge");
    const show = !navigator.onLine || state.pending.length > 0;
    badge.hidden = !show;
    badge.textContent = show ? t("offline_badge", { n: state.pending.length }) : "";
  }

  const stuckKey = () => (!state.pending.length || !outbox.failure() ? null
    : navigator.onLine && outbox.failure() === "server" ? "server_stuck" : "saved_waiting");

  // A waiting item that cannot get through: say why, and let the owner send it again or give it up.
  function stuckCard() {
    const key = stuckKey();
    if (!key) return null;
    return el("div", { class: "card stuck" }, notice("warn", "clock", el("p", {}, t(key))),
      el("div", { class: "yesno" }, button(t("retry"), "clock", { id: "pending-retry", onclick: refresh }),
        button(t("discard"), "trash", { id: "pending-discard", onclick: discardPending })));
  }

  // What a screen reader should hear about the screen as it now is.
  function announcement() {
    if (state.error) return UI.errorText(state.lang, state.error);
    if (state.notice) return t(state.notice.key);
    if (stuckKey()) return t(stuckKey());
    if (state.busy) return t("loading");
    if (!state.caseId) return "";
    if (state.listening) return t("listening");
    if (state.screen === "talk" && state.prompt) {
      return (state.prompt.proposed_by === "ai" ? t("ai_suggested") + " " : "") + state.prompt.text;
    }
    if (state.screen === "send") {
      if (state.submission) return t("submitted");
      if (state.approved) return t("approved_now");
      if (state.otp) return t("enter_otp");
    }
    if (state.screen === "statement" && state.analysis) return t("statement_read", { n: state.analysis.months });
    return "";
  }

  const SCREENS = { talk: talkScreen, consent: consentScreen, statement: statementScreen, review: reviewScreen, send: sendScreen };

  function render() {
    document.documentElement.lang = state.lang;
    document.getElementById("title").textContent = t("app_name");
    document.getElementById("tagline").textContent = t("tagline");
    paintLanguage();
    const nav = document.getElementById("nav");
    const main = document.getElementById("main");
    // keep what is being typed, and where the keyboard is, across a redraw
    focus.before();
    const keep = Array.from(main.querySelectorAll("input[type=text], select")).map((n) => [n.id, n.value]);
    const open = Array.from(main.querySelectorAll("details"), (d) => d.open);
    const screenKey = state.caseId ? state.screen : "language";

    nav.hidden = !state.caseId;
    nav.replaceChildren(...STEPS.map(([screen, iconName]) => el("button", {
      type: "button", id: "nav-" + screen, class: "step", "aria-current": screen === state.screen ? "step" : null, onclick: () => go(screen) },
      icon(iconName), el("span", {}, t("nav_" + screen)))));

    const content = [];
    if (state.notice) content.push(notice("warn", "warning", el("p", {}, t(state.notice.key)),
      state.notice.detail ? el("p", { class: "small", lang: "en" }, state.notice.detail) : null));
    content.push(errorBox(state.lang, state.error));
    content.push(stuckCard());
    // without the case from the server (opened offline) there is nothing true to show beyond a way to retry
    const screen = state.info ? SCREENS[state.screen] || talkScreen : talkScreen;
    content.push(...(state.caseId ? screen() : languageScreen()));
    if (state.busy) content.push(el("p", { class: "busy" }, t("loading")));
    if (state.caseId) content.push(footer());
    main.replaceChildren(...content.flat(2).filter(Boolean));

    if (main.dataset.screen === screenKey) {
      for (const [id, value] of keep) {
        const node = id && document.getElementById(id);
        if (node) node.value = value;
      }
      main.querySelectorAll("details").forEach((d, i) => { d.open = Boolean(open[i]); });
    }
    main.dataset.screen = screenKey;
    paintBadge();
    focus.after(screenKey);
    UI.announce(announcement());

    if (state.caseId && state.screen === "talk" && state.prompt && !state.listening && state.prompt.text !== spoken) {
      spoken = state.prompt.text;
      Voice.speak(spoken, locale());
    }
  }

  async function sync() {
    await outbox.flush();
    // opened while offline, or a failed step left the case unread
    if (state.caseId && (!state.info || state.stale) && !state.busy) await refresh();
    paintBadge();
  }

  window.addEventListener("online", sync);
  window.addEventListener("offline", paintBadge);
  setInterval(sync, 15000);

  async function boot() {
    render();
    UI.registerWorker();
    Voice.onVoices(() => { spoken = ""; render(); });      // some browsers list their voices late
    await outbox.purge(24 * 3600 * 1000);
    if (!state.caseId || !state.token) return forget();
    state.pending = await outbox.pending();
    await sync();
    await refresh();
    if (state.screen === "review" || state.screen === "send") await loadReview();
  }

  boot();
})();
