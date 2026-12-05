// Pending POSTs for flaky networks. Only dialog turns, answers and consents may wait here; the body is serialised
// once and replayed byte for byte with the same Idempotency-Key. No token is stored: it is added when sending.
(function (root) {
  "use strict";
  const QUEUEABLE = ["dialog", "answer", "consent"];

  function makeKey() {
    // getRandomValues also works on plain http, where randomUUID does not exist
    const bytes = root.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function memoryStorage() {
    let items = [], seq = 0;
    return {
      async add(item) { const stored = { ...item, seq: ++seq }; items.push(stored); return stored; },
      async all() { return items.slice(); },
      async remove(n) { items = items.filter((i) => i.seq !== n); },
    };
  }

  function idbStorage(factory) {
    let opened = null;
    function db() {
      opened = opened || new Promise((resolve, reject) => {
        const request = factory.open("udyami-outbox", 1);
        request.onupgradeneeded = () => request.result.createObjectStore("pending", { keyPath: "seq", autoIncrement: true });
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      return opened;
    }
    async function run(mode, work) {
      const connection = await db();
      return new Promise((resolve, reject) => {
        const tx = connection.transaction("pending", mode);
        const request = work(tx.objectStore("pending"));
        tx.oncomplete = () => resolve(request.result);
        tx.onerror = tx.onabort = () => reject(tx.error);
      });
    }
    return {
      async add(item) { const seq = await run("readwrite", (s) => s.add(item)); return { ...item, seq: seq }; },
      all() { return run("readonly", (s) => s.getAll()); },
      async remove(n) { await run("readwrite", (s) => s.delete(n)); },
    };
  }

  // IndexedDB where it works, memory where it does not (private windows, blocked site data).
  function browserStorage(factory) {
    if (!factory) return memoryStorage();
    let chosen = null;
    const pick = () => (chosen = chosen || (async () => {
      const idb = idbStorage(factory);
      try { await idb.all(); return idb; } catch (e) { return memoryStorage(); }
    })());
    return {
      add: async (item) => (await pick()).add(item),
      all: async () => (await pick()).all(),
      remove: async (n) => (await pick()).remove(n),
    };
  }

  // options: storage, fetch, caseId(), token(), onResult(item, data), onDrop(item, status, data), onChange(items),
  // onStall() when what failure() says has changed
  function createOutbox(options) {
    const storage = options.storage;
    const now = options.now || Date.now;
    let running = null, again = false, failure = null;   // why the head item is stuck: null, "network" or "server"

    function stalled(kind) {
      if (failure === kind) return;
      failure = kind;
      tell(options.onStall);
    }

    async function pending() {
      const mine = options.caseId();
      return (await storage.all()).filter((i) => i.caseId === mine).sort((a, b) => a.seq - b.seq);
    }

    function tell(callback, ...args) {
      try { if (callback) callback(...args); } catch (e) { console.error(e); }
    }

    async function changed() { tell(options.onChange, await pending()); }

    async function enqueue(action, body) {
      if (!QUEUEABLE.includes(action)) throw new Error("this action is never queued: " + action);
      const caseId = options.caseId();
      const item = await storage.add({
        key: (options.makeKey || makeKey)(), caseId: caseId, action: action,
        path: "/api/cases/" + encodeURIComponent(caseId) + "/" + action, body: JSON.stringify(body), created: now(),
      });
      again = true;
      await changed();
      return item;
    }

    async function replay() {
      for (;;) {
        const item = (await pending())[0];
        if (!item) return stalled(null);
        let response, data;
        try {
          response = await options.fetch(item.path, {
            method: "POST",
            headers: { "Content-Type": "application/json", "Idempotency-Key": item.key, Authorization: "Bearer " + options.token() },
            body: item.body,
          });
          if (response.status >= 500 || response.status === 408) return stalled("server");      // try again later
          data = await response.json();
        } catch (e) {
          // an unreadable 4xx is still a refusal; anything else is a network failure
          if (!response || response.status < 400) return stalled("network");
          data = {};
        }
        await storage.remove(item.seq);
        stalled(null);
        await changed();
        if (response.status >= 200 && response.status < 300) tell(options.onResult, item, data);
        else tell(options.onDrop, item, response.status, data);
      }
    }

    // One replay at a time, so items leave in the order they were made.
    function flush() {
      if (running) return running;
      running = (async () => {
        try {
          do { again = false; await replay(); } while (again);
        } finally {
          running = null;
        }
      })();
      return running;
    }

    async function clear() {
      for (const item of await pending()) await storage.remove(item.seq);
      stalled(null);
      await changed();
    }

    // The owner gives up on the item that is holding the others back.
    async function discard() {
      const item = (await pending())[0];
      if (!item) return null;
      await storage.remove(item.seq);
      stalled(null);
      await changed();
      return item;
    }

    // Forget what an earlier session left behind: nothing can send it any more.
    async function purge(maxAgeMs) {
      for (const item of await storage.all()) if (now() - item.created > maxAgeMs) await storage.remove(item.seq);
    }

    return { enqueue: enqueue, flush: flush, pending: pending, clear: clear, purge: purge, discard: discard,
      failure: () => failure };
  }

  const api = { QUEUEABLE: QUEUEABLE, createOutbox: createOutbox, memoryStorage: memoryStorage, browserStorage: browserStorage };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Outbox = api;
})(typeof self !== "undefined" ? self : globalThis);
