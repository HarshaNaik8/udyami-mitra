// The JanAI Cafe operator screen: assist only. The operator token and the code stay in memory.
(function () {
  "use strict";
  const { el, icon, button, money, api, errorBox } = UI;
  const state = { lang: "en", token: null, code: "", view: null, guide: "", guideSource: null, busy: false, error: null,
    session: 0 };           // grows on sign out and on leaving a case: older replies are dropped
  const focus = UI.focusKeeper();
  const t = (key, values) => I18N.t(state.lang, key, values);

  const closeCase = () => Object.assign(state, { view: null, guide: "", guideSource: null, code: "" });

  function leave(signOut) {
    state.session++;
    closeCase();
    Object.assign(state, { busy: false, error: null });
    if (signOut) {
      state.token = null;
      document.getElementById("main").replaceChildren();     // nothing typed survives the redraw
    }
    render();
  }

  async function request(method, path, options) {
    const session = state.session;
    let reply, failure = null;
    try {
      reply = await api(method, path, options);
    } catch (e) {
      failure = e;
    }
    if (session !== state.session) throw new UI.Stale();
    if (failure) throw failure;
    return reply;
  }

  async function run(work) {
    if (state.busy) return;
    const session = state.session;
    state.busy = true;
    state.error = null;
    render();
    try {
      await work();
    } catch (e) {
      if (e instanceof UI.Stale) return;
      if (!(e instanceof UI.ApiError)) console.error(e);
      if (e.network) e.key = "need_live";
      if (e.status === 401 && state.token) { closeCase(); state.token = null; }
      // expired, withdrawn or unknown code: nothing about the case stays on screen
      if (state.token && (e.status === 403 || e.status === 404)) {
        closeCase();
        const typed = document.getElementById("code");
        if (typed) typed.value = "";
      }
      state.error = e;
    } finally {
      if (session === state.session) {
        state.busy = false;
        render();
      }
    }
  }

  const ticketPath = () => "/api/cafe/tickets/" + encodeURIComponent(state.code);

  function field(id, key, attrs) {
    const input = el("input", { id: id, autocomplete: "off", required: true, ...attrs });
    return [input, el("div", { class: "field" }, el("label", { for: id }, t(key)), input)];
  }

  function loginForm() {
    const [operator, operatorBox] = field("operator", "operator_id", { type: "text", maxlength: "40", pattern: "[A-Za-z0-9._\\-]{1,40}" });
    const [pin, pinBox] = field("pin", "pin", { type: "password" });
    return el("form", { class: "card stack", onsubmit: (event) => {
      event.preventDefault();
      const body = { operator_id: operator.value.trim(), pin: pin.value };
      run(async () => { state.token = (await request("POST", "/api/cafe/login", { body: body })).operator_token; });
    } }, el("h2", { id: "screen-heading", tabindex: "-1" }, t("login")), operatorBox, pinBox,
    el("button", { type: "submit", id: "login", class: "btn primary wide", disabled: state.busy }, icon("shield"), el("span", {}, t("login"))));
  }

  function codeForm() {
    const [code, codeBox] = field("code", "enter_code", { type: "text", maxlength: "20", class: "code", autocapitalize: "characters" });
    return el("form", { class: "card stack", onsubmit: (event) => {
      event.preventDefault();
      state.code = code.value.replace(/[\s-]+/g, "").toUpperCase();   // codes are often copied with gaps
      run(async () => {
        const { guide, guide_source: source, ...view } = await request("GET", ticketPath(), { token: state.token, timeout: 60000 });
        Object.assign(state, { view: view, guide: guide, guideSource: source });
      });
    } }, el("h2", { id: "screen-heading", tabindex: "-1" }, t("open")), codeBox,
    el("button", { type: "submit", id: "open", class: "btn primary wide", disabled: state.busy }, icon("list"), el("span", {}, t("open"))));
  }

  function caseView() {
    const view = state.view;
    const next = view.steps.findIndex((s) => s.status === "PENDING");
    return [
      el("section", { class: "card" }, el("h2", { id: "screen-heading", tabindex: "-1" }, t("enter_code")), el("dl", {},
        el("div", { class: "row" }, el("dt", {}, t("application_id")), el("dd", {}, view.application_id)),
        el("div", { class: "row" }, el("dt", {}, t("sector")), el("dd", {}, view.sector ? t("sector_" + view.sector) : "-")),
        el("div", { class: "row" }, el("dt", {}, t("loan_amount")), el("dd", {}, money(view.requested_amount))))),
      el("section", { class: "card" }, el("h2", {}, t("documents")),
        el("ul", { class: "checklist" }, view.document_checklist.map((d, i) =>
          el("li", {}, el("label", {}, el("input", { type: "checkbox", id: "doc-" + i }), el("span", {}, Content.text(state.lang, d))))))),
      el("section", { class: "card" }, el("h2", {}, t("steps"), " ", el("span", { class: "tag sim" }, "SIMULATED")),
        el("ol", { class: "steps" }, view.steps.map((s, i) => {
          const done = s.status !== "PENDING";
          return el("li", { class: done ? "done" : "" },
            el("span", {}, (i + 1) + ". " + t("step_" + s.step)),
            done
              ? el("span", { class: "chip good" }, icon("check"), el("span", {}, t("done") + " · SIMULATED"))
              : button(t("mark_done"), "check", { id: "step-" + s.step, class: "primary no-print", disabled: state.busy || i !== next, onclick: () =>
                run(async () => { state.view = await request("POST", ticketPath() + "/step", { token: state.token, body: { step: s.step } }); }) }));
        }))),
      el("section", { class: "card" }, el("h2", {}, t("guide"), " ",
        el("span", { class: "tag" + (state.guideSource === "lyzr" ? " ai" : "") }, t(state.guideSource === "lyzr" ? "by_lyzr" : "by_template"))),
        el("p", { class: "guide" }, state.guide), el("p", { class: "small extra" }, t("extra_only"))),
      el("div", { class: "stack no-print" },
        button(t("print"), "print", { id: "print", class: "wide", onclick: () => window.print() }),
        button(t("another_code"), "cross", { id: "another", class: "quiet wide", onclick: () => leave(false) })),
    ];
  }

  function render() {
    document.documentElement.lang = state.lang;
    document.getElementById("title").textContent = t("cafe_screen");
    document.getElementById("banner-text").textContent = t("cannot_approve");
    document.getElementById("lang-label").textContent = t("language");
    document.getElementById("sim-note").textContent = t("simulated_note");
    const main = document.getElementById("main");
    focus.before();
    const keep = Array.from(main.querySelectorAll("input"), (n) => [n.id, n.value, n.checked]);
    const content = [errorBox(state.lang, state.error)];
    if (!state.token) content.push(loginForm());
    else {
      content.push(...(state.view ? caseView() : [codeForm()]));
      content.push(button(t("logout"), "cross", { id: "logout", class: "quiet wide no-print", onclick: () => leave(true) }));
    }
    main.replaceChildren(...content.filter(Boolean));
    for (const [id, value, checked] of keep) {
      const node = document.getElementById(id);
      if (node) { node.value = value; node.checked = checked; }
    }
    focus.after(!state.token ? "login" : state.view ? "case" : "code");
    UI.announce(state.error ? UI.errorText(state.lang, state.error) : state.busy ? t("loading") : "");
  }

  const select = document.getElementById("lang");
  select.append(...I18N.LANGS.map((lang) => el("option", { value: lang }, I18N.NAMES[lang])));
  select.addEventListener("change", () => { state.lang = select.value; render(); });
  UI.registerWorker();
  render();
})();
