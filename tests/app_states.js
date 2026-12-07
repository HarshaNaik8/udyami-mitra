// Run by tests/test_web_static.py with a real review on stdin: state transitions of web/app.js and web/cafe.js.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { load, settle, held } = require("./dom_stub.js");

const REVIEW = JSON.parse(fs.readFileSync(0, "utf8"));
const I18N = require("../web/i18n.js");
const en = I18N.STRINGS.en;
const clone = (v) => JSON.parse(JSON.stringify(v));
const NETWORK = () => { throw new Error("offline"); };

// A case as the server would hold it; `hooks` override single routes.
function world(screen, changes) {
  const w = {
    status: "REVIEWED",
    consents: { upi_statement: true, ai_processing: false, share_with_lender: true, cafe_assist: false },
    review: clone(REVIEW),
    hooks: {},
    ...changes,
  };
  w.info = () => ({ case_id: "c1", status: w.status, lang: "en", answers: {}, consents: { ...w.consents },
    prompt: { field: null, kind: null, text: "Thank you.", options: [], done: true }, has_statement: true });
  const server = async (method, url, body) => {
    const key = method + " " + url.replace(/^\/api\/(cases\/\w+\/?)?/, "");
    if (w.hooks[key]) return w.hooks[key](body);
    if (key === "GET ") return [200, w.info()];
    if (key === "GET review") return [200, clone(w.review)];
    if (key === "POST otp") return [200, { channel: "SIMULATED_SMS", expires_in: 300, demo_otp: "123456" }];
    if (key === "POST approve") { w.status = "APPROVED"; return [200, { status: "APPROVED" }]; }
    if (key === "POST consent") { w.consents[body.scope] = body.granted; return [200, w.info()]; }
    if (key === "DELETE ") return [200, { erased: true }];
    if (key === "POST cases") return [200, { case_id: "c2", owner_token: "t2", prompt: { field: "sector", kind: "choice", text: "What work?", options: [{ value: "service", label: "Service" }], done: false } }];
    return [404, { error: "not_found", message: "no route " + key }];
  };
  w.app = load(["i18n.js", "content.js", "ui.js", "outbox.js", "app.js"], ["title", "tagline", "nav", "main", "live", "badge"], server,
    { lang: "en", case_id: "c1", owner_token: "t1", screen });
  return w;
}

async function enterOtp(w, code) {
  w.app.$("otp").value = code || "123456";
  await w.app.click("approve");
}

const tests = {
  async "approval shows every packet field with a label, and the reference"() {
    const w = world("send");
    await settle();
    const text = w.app.text();
    for (const [name, value] of Object.entries(REVIEW.packet)) {
      const fields = name !== "schemes" && typeof value === "object" ? Object.keys(value) : [name];
      for (const field of fields) {
        assert.ok(en["pk_" + field], "no label for packet field " + field);
        assert.ok(text.includes(en["pk_" + field]), "not shown: " + field);
      }
    }
    for (const scheme of REVIEW.packet.schemes) assert.ok(text.includes(scheme.scheme));
    assert.ok(text.includes(REVIEW.packet_hash.slice(0, 12)));
  },

  async "every narration says it is only extra explanation"() {
    const w = world("review");
    await settle();
    assert.equal(w.app.text().split(en.extra_only).length - 1, 3);
  },

  async "the hash sent is the one on screen when the code was asked for"() {
    const w = world("send");
    await settle();
    await w.app.click("get-otp");
    w.review.packet_hash = "f".repeat(64);              // the server's review moves on unnoticed
    await enterOtp(w);
    assert.equal(w.app.requests.find((r) => r.url.endsWith("/approve")).body.packet_hash, REVIEW.packet_hash);
    assert.ok(w.app.text().includes(en.approved_now));
  },

  async "a mistyped code keeps the code and its form"() {
    const w = world("send");
    w.hooks["POST approve"] = () => [403, { error: "forbidden", message: "wrong code" }];
    await settle();
    await w.app.click("get-otp");
    const reads = w.app.count("GET", "/c1"), reviews = w.app.count("GET", "/review");
    await enterOtp(w, "000000");
    assert.ok(w.app.count("GET", "/c1") > reads);
    assert.equal(w.app.count("GET", "/review"), reviews);
    assert.ok(w.app.$("otp") && w.app.text().includes("123456"));
    assert.ok(!w.app.$("approve").disabled);
    assert.equal(w.app.$("live").textContent, en.otp_wrong);
    delete w.hooks["POST approve"];                       // the same code, typed correctly
    await enterOtp(w);
    assert.ok(w.app.text().includes(en.approved_now));
    assert.equal(w.app.count("POST", "/otp"), 1);
  },

  async "a refused resend keeps the code and its form"() {
    for (const message of ["too many code requests: try again later", "too many wrong codes: try again later"]) {
      const w = world("send");
      await settle();
      await w.app.click("get-otp");
      w.hooks["POST otp"] = () => [403, { error: "forbidden", message }];
      await w.app.click("otp-again");
      assert.ok(w.app.$("otp") && w.app.text().includes("123456"));
    }
  },

  async "a dead code, a conflict or a withdrawn consent drops review and code, reloads and keeps the error"() {
    for (const [status, error, message, shown] of [
      [403, "forbidden", "the code has expired", en.otp_expired],
      [403, "forbidden", "too many attempts: request a new code", en.otp_attempts],
      [403, "forbidden", "no code is active: request a new one", en.otp_none],
      [403, "consent_required", "no valid consent for 'share_with_lender'", en.err_consent_required],
      [409, "conflict", "the application changed: read the new review before approving", en.err_conflict]]) {
      const w = world("send");
      w.hooks["POST approve"] = () => [status, { error, message }];
      await settle();
      await w.app.click("get-otp");
      const reviews = w.app.count("GET", "/review");
      await enterOtp(w);
      assert.equal(w.app.count("GET", "/review"), reviews + 1, message);
      assert.equal(w.app.$("otp"), null, message);
      assert.ok(w.app.$("get-otp"), message);
      assert.equal(w.app.$("live").textContent, shown);
    }
  },

  async "buttons stay disabled while a failed step is being recovered"() {
    for (const [status, message, control] of [[409, "changed", "approve"], [403, "wrong code", "otp-again"]]) {
      const w = world("send");
      w.hooks["POST approve"] = () => [status, { error: status === 409 ? "conflict" : "forbidden", message }];
      await settle();
      await w.app.click("get-otp");
      const slow = held();
      w.hooks["GET "] = () => slow.promise.then(() => [200, w.info()]);
      await enterOtp(w);
      assert.ok(w.app.$(control).disabled, control);
      w.app.$(control).fire("click");                     // even a click that gets through does nothing
      if (w.app.$("get-otp")) w.app.$("get-otp").fire("click");
      await settle();
      assert.equal(w.app.count("POST", "/otp"), 1);
      delete w.hooks["GET "];
      slow.release();
      await settle();
      assert.equal(w.app.document.all().filter((n) => n.attrs.class === "notice bad").length, 1);
      assert.ok(!w.app.$("otp-again") || !w.app.$("otp-again").disabled);
    }
  },

  async "an approval whose reply is lost shows as approved"() {
    const w = world("send");
    w.hooks["POST approve"] = () => { w.status = "APPROVED"; return NETWORK(); };
    await settle();
    await w.app.click("get-otp");
    await enterOtp(w);
    assert.ok(w.app.$("submit"));
    assert.ok(!w.app.text().includes(en.need_live + " " + en.err_other));
    assert.equal(w.app.document.all().filter((n) => n.attrs.class === "notice bad").length, 0);
  },

  async "a failed submit re-reads the case and keeps the error; a lost reply does not"() {
    for (const reached of [false, true]) {
      const w = world("send", { status: "APPROVED" });
      w.hooks["POST submit"] = () => { if (reached) w.status = "SUBMITTED_SIMULATED"; return NETWORK(); };
      await settle();
      const reads = w.app.count("GET", "/c1");
      await w.app.click("submit");
      assert.ok(w.app.count("GET", "/c1") > reads);
      assert.equal(w.app.$("submit") === null, reached);
      assert.equal(w.app.text().includes(en.submitted), reached);
      assert.equal(w.app.document.all().filter((n) => n.attrs.class === "notice bad").length, reached ? 0 : 1);
    }
  },

  async "a failed code request re-reads the case"() {
    const w = world("send");
    w.hooks["POST otp"] = () => [403, { error: "forbidden", message: "too many code requests: try again later" }];
    await settle();
    const reads = w.app.count("GET", "/c1");
    await w.app.click("get-otp");
    assert.ok(w.app.count("GET", "/c1") > reads);
    assert.ok(w.app.text().includes(en.otp_requests));
  },

  async "withdrawing sharing drops the code"() {
    const w = world("send");
    await settle();
    await w.app.click("get-otp");
    assert.ok(w.app.$("otp"));
    await w.app.click("nav-consent");
    await w.app.click("sw-share_with_lender");
    await w.app.click("sw-share_with_lender");
    await w.app.click("nav-send");
    assert.equal(w.app.$("otp"), null);
    assert.ok(w.app.$("get-otp"));
  },

  async "a late read does not overwrite a newer change"() {
    const w = world("consent", { consents: { upi_statement: false, ai_processing: false, share_with_lender: false, cafe_assist: false } });
    await settle();
    const late = held(), old = w.info();
    w.hooks["GET "] = () => { delete w.hooks["GET "]; return late.promise.then(() => [200, old]); };
    await w.app.click("nav-consent");                    // this read hangs
    await w.app.click("sw-ai_processing");
    late.release();
    await settle();
    assert.equal(w.app.$("sw-ai_processing").getAttribute("aria-checked"), "true");
  },

  async "an erased case's late 401 does not end the next case"() {
    const w = world("consent");
    await settle();
    const late = held();
    w.hooks["GET "] = () => { delete w.hooks["GET "]; return late.promise.then(() => [401, { error: "unauthorized" }]); };
    await w.app.click("nav-consent");
    await w.app.click("delete");
    await w.app.click("delete-yes");
    await w.app.click("lang-en");
    late.release();
    await settle();
    assert.equal(w.app.store.get("case_id"), "c2");
    assert.ok(w.app.text().includes("What work?"));
  },

  async "a stuck item is explained, can be discarded, and never blocks deletion"() {
    for (const [fail, shown] of [[() => [500, { error: "internal" }], en.server_stuck], [NETWORK, en.saved_waiting]]) {
      const w = world("consent");
      await settle();
      w.hooks["POST consent"] = fail;
      await w.app.click("sw-ai_processing");
      assert.ok(w.app.text().includes(shown));
      assert.ok(w.app.$("pending-discard"));
      await w.app.click("pending-discard");
      assert.equal(w.app.$("pending-discard"), null);
      assert.equal(w.app.$("sw-ai_processing").getAttribute("aria-checked"), "false");

      await w.app.click("sw-ai_processing");
      await w.app.click("delete");
      await w.app.click("delete-yes");
      assert.equal(w.app.count("DELETE", "/c1"), 1);
      assert.equal(w.app.store.get("owner_token"), undefined);
      assert.ok(w.app.text().includes(en.deleted));
      assert.equal(w.app.$("badge").hidden, true);
    }
  },

  async "focus stays on a control, moves to the heading on a new screen, and changes are announced"() {
    const w = world("consent");
    await settle();
    await w.app.click("sw-ai_processing");
    assert.equal(w.app.document.activeElement.id, "sw-ai_processing");
    await w.app.click("nav-send");
    assert.equal(w.app.document.activeElement.id, "screen-heading");
    await w.app.click("get-otp");                          // the button is replaced by the code form
    assert.equal(w.app.document.activeElement.id, "screen-heading");
    assert.equal(w.app.$("live").textContent, en.enter_otp);
    await w.app.click("log-toggle");
    assert.equal(w.app.document.activeElement.id, "log-toggle");
  },

  async "the cafe screen forgets the case on 403 and 404, and ignores replies after sign out"() {
    const view = { application_id: "APP-1", requested_amount: 500000, sector: "service", document_checklist: ["Address proof"],
      steps: [{ step: "ekyc", status: "PENDING" }], operator_can_approve: false };
    let open = () => [200, { ...view, guide: "Guide words", guide_source: "fallback" }];
    let step = () => [403, { error: "forbidden", message: "the Cafe code has expired" }];
    const cafe = load(["i18n.js", "content.js", "ui.js", "cafe.js"], ["title", "banner-text", "lang-label", "sim-note", "main", "live", "lang"],
      async (method, url) => {
        if (url === "/api/cafe/login") return [200, { operator_token: "op" }];
        return url.endsWith("/step") ? step() : open();
      });
    await settle();
    const lookUp = async () => { cafe.$("code").value = "ABCD2345"; await cafe.click("open"); };
    cafe.$("operator").value = "op1";
    cafe.$("pin").value = "12345678";
    await cafe.click("login");
    await lookUp();
    assert.ok(cafe.text().includes("Guide words") && cafe.text().includes(en.extra_only));
    await cafe.click("step-ekyc");
    assert.ok(!cafe.text().includes("APP-1") && !cafe.text().includes("Guide words"));
    assert.equal(cafe.$("code").value, "");
    assert.equal(cafe.$("live").textContent, en.err_forbidden);

    open = () => [404, { error: "not_found", message: "no such Cafe code" }];
    cafe.$("code").value = " abcd-23 45 ";
    await cafe.click("open");
    assert.ok(cafe.requests.at(-1).url.endsWith("/tickets/ABCD2345"), cafe.requests.at(-1).url);
    assert.ok(Number(cafe.$("code").getAttribute("maxlength")) >= 16);      // the separators must fit in the box
    await lookUp();
    assert.equal(cafe.$("code").value, "");

    const late = held();
    open = () => late.promise.then(() => [200, { ...view, guide: "Guide words", guide_source: "fallback" }]);
    await lookUp();
    await cafe.click("logout");
    late.release();
    await settle();
    assert.ok(!cafe.text().includes("APP-1"));
    assert.ok(cafe.$("pin"));
    assert.ok(!cafe.$("login").disabled);
  },
};

(async () => {
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); } catch (error) { console.error("FAILED: " + name); throw error; }
  }
  console.log(Object.keys(tests).length + " state checks passed");
  process.exit(0);
})().catch((error) => { console.error(error); process.exit(1); });
