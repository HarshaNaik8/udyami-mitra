// Run by tests/test_web_static.py: replay rules of web/outbox.js with in-memory storage and a scripted fetch.
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const { createOutbox, memoryStorage } = require(path.join(__dirname, "..", "web", "outbox.js"));

const reply = (status, data) => ({ status, json: async () => { if (data === undefined) throw new Error("not JSON"); return data; } });

function setup(script) {
  const sent = [], results = [], drops = [], counts = [];
  let caseId = "c1", clock = 1000;
  const storage = memoryStorage();
  const outbox = createOutbox({
    storage,
    caseId: () => caseId,
    token: () => "secret-token",
    now: () => clock,
    fetch: async (url, options) => {
      sent.push({ url, ...options });
      const next = script.length ? script.shift() : reply(200, { ok: sent.length });
      if (next instanceof Error) throw next;
      return typeof next === "function" ? next() : next;
    },
    onResult: (item, data) => results.push([item.action, data]),
    onDrop: (item, status, data) => drops.push([item.action, status, data.error]),
    onChange: (items) => counts.push(items.length),
  });
  return { outbox, storage, script, sent, results, drops, counts, as: (id) => { caseId = id; }, tick: (ms) => { clock += ms; } };
}

const tests = {
  async "stops at a network failure, then replays in order with the same key and bytes"() {
    const s = setup([new Error("offline")]);
    await s.outbox.enqueue("dialog", { text: "ಹೌದು" });
    await s.outbox.enqueue("consent", { scope: "ai_processing", granted: true });
    await s.outbox.flush();
    assert.equal(s.sent.length, 1);                       // the second item waits behind the first
    assert.equal((await s.outbox.pending()).length, 2);
    await s.outbox.flush();
    assert.deepEqual(s.sent.map((r) => r.url), ["/api/cases/c1/dialog", "/api/cases/c1/dialog", "/api/cases/c1/consent"]);
    assert.equal(s.sent[1].body, s.sent[0].body);
    assert.equal(s.sent[0].body, JSON.stringify({ text: "ಹೌದು" }));
    assert.equal(s.sent[1].headers["Idempotency-Key"], s.sent[0].headers["Idempotency-Key"]);
    assert.notEqual(s.sent[2].headers["Idempotency-Key"], s.sent[0].headers["Idempotency-Key"]);
    for (const request of s.sent) {
      assert.equal(request.method, "POST");
      assert.equal(request.headers["Content-Type"], "application/json");
      assert.equal(request.headers.Authorization, "Bearer secret-token");
    }
    assert.equal((await s.outbox.pending()).length, 0);
    assert.deepEqual(s.results.map((r) => r[0]), ["dialog", "consent"]);
    assert.equal(s.counts.at(-1), 0);
  },

  async "drops and reports a 4xx, then carries on"() {
    const s = setup([reply(409, { error: "conflict" }), reply(400), reply(200, {})]);
    for (const text of ["a", "b", "c"]) await s.outbox.enqueue("dialog", { text });
    await s.outbox.flush();
    assert.deepEqual(s.drops, [["dialog", 409, "conflict"], ["dialog", 400, undefined]]);
    assert.equal(s.results.length, 1);
    assert.equal((await s.outbox.pending()).length, 0);
  },

  async "keeps the item on a server error or an unreadable success"() {
    for (const bad of [reply(500, { error: "internal" }), reply(502), reply(408, {}), reply(200)]) {
      const s = setup([bad]);
      await s.outbox.enqueue("answer", { field: "age", value: 30 });
      await s.outbox.flush();
      assert.equal((await s.outbox.pending()).length, 1);
      assert.equal(s.drops.length + s.results.length, 0);
    }
  },

  async "no token is stored"() {
    const s = setup([]);
    await s.outbox.enqueue("dialog", { text: "x" });
    assert.ok(!JSON.stringify(await s.storage.all()).includes("secret-token"));
  },

  async "approval, otp, submit, cafe, statement and case creation are never queued"() {
    const s = setup([]);
    for (const action of ["otp", "approve", "submit", "cafe-ticket", "statement", "review", "", "cases", "step"]) {
      await assert.rejects(s.outbox.enqueue(action, {}), /never queued/);
    }
    assert.equal((await s.storage.all()).length, 0);
  },

  async "an item added while sending is sent by the same replay, once"() {
    let s;
    s = setup([async () => { await s.outbox.enqueue("consent", { n: 2 }); s.outbox.flush(); return reply(200, {}); }]);
    await s.outbox.enqueue("consent", { n: 1 });
    await Promise.all([s.outbox.flush(), s.outbox.flush()]);
    assert.deepEqual(s.sent.map((r) => r.body), ['{"n":1}', '{"n":2}']);
  },

  async "another case's items are left alone, cleared per case and purged when old"() {
    const s = setup([]);
    await s.outbox.enqueue("dialog", { text: "mine" });
    s.as("c2");
    await s.outbox.flush();
    assert.equal(s.sent.length, 0);
    await s.outbox.enqueue("dialog", { text: "theirs" });
    await s.outbox.clear();
    assert.equal((await s.storage.all()).length, 1);
    await s.outbox.purge(500);
    assert.equal((await s.storage.all()).length, 1);
    s.tick(1000);
    await s.outbox.purge(500);
    assert.equal((await s.storage.all()).length, 0);
  },

  async "says why it is stuck, and the head item can be discarded"() {
    const s = setup([reply(503, {}), new Error("offline")]);
    await s.outbox.enqueue("dialog", { text: "a" });
    await s.outbox.enqueue("consent", { n: 2 });
    await s.outbox.flush();
    assert.equal(s.outbox.failure(), "server");
    await s.outbox.flush();
    assert.equal(s.outbox.failure(), "network");
    assert.equal((await s.outbox.discard()).action, "dialog");
    assert.equal(s.outbox.failure(), null);
    await s.outbox.flush();
    assert.equal(s.sent.at(-1).body, '{"n":2}');
    assert.equal(await s.outbox.discard(), null);
  },

  async "clearing forgets why it was stuck"() {
    const s = setup([reply(503, {})]);
    await s.outbox.enqueue("dialog", { text: "a" });
    await s.outbox.flush();
    assert.equal(s.outbox.failure(), "server");
    await s.outbox.clear();
    assert.equal(s.outbox.failure(), null);
  },

  async "keys are random"() {
    const s = setup([]);
    await s.outbox.enqueue("dialog", { text: "x" });
    await s.outbox.enqueue("dialog", { text: "x" });
    const [a, b] = await s.storage.all();
    assert.match(a.key, /^[0-9a-f]{32}$/);
    assert.notEqual(a.key, b.key);
  },
};

(async () => {
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); } catch (error) { console.error("FAILED: " + name); throw error; }
  }
  console.log(Object.keys(tests).length + " outbox checks passed");
})().catch((error) => { console.error(error); process.exit(1); });
