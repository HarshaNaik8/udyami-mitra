// Just enough of a browser to run web/app.js and web/cafe.js in node, with a scripted server.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const WEB = path.join(__dirname, "..", "web");

function makeDocument(fixedIds) {
  const document = {};
  class Node {
    constructor(tag) {
      Object.assign(this, { tagName: tag.toUpperCase(), childNodes: [], attrs: {}, listeners: {}, dataset: {},
        parent: null, files: [], hidden: false, checked: false, open: false, _value: null });
    }
    get id() { return this.attrs.id || ""; }
    get disabled() { return "disabled" in this.attrs; }
    get value() { return this._value !== null ? this._value : this.attrs.value || ""; }
    set value(v) { this._value = String(v); }
    get textContent() { return this.childNodes.map((c) => (typeof c === "string" ? c : c.textContent)).join(""); }
    set textContent(text) { this.replaceChildren(String(text)); }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
    addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); }
    append(...nodes) {
      for (const node of nodes) {
        if (typeof node !== "string") node.parent = this;
        this.childNodes.push(node);
      }
    }
    replaceChildren(...nodes) {
      for (const old of this.childNodes) {
        if (typeof old === "string") continue;
        if (all(old).includes(document.activeElement)) document.activeElement = document.body;
        old.parent = null;
      }
      this.childNodes = [];
      this.append(...nodes);
    }
    focus() { if (!this.disabled) document.activeElement = this; }
    get form() { let n = this; while (n && n.tagName !== "FORM") n = n.parent; return n; }
    querySelectorAll(selector) {
      const wanted = selector.split(",").map((s) => /^\s*(\w+)(?:\[type=(\w+)\])?\s*$/.exec(s));
      return all(this).slice(1).filter((n) => wanted.some((w) => n.tagName === w[1].toUpperCase() && (!w[2] || n.attrs.type === w[2])));
    }
    fire(type) {
      for (const handler of this.listeners[type] || []) handler({ preventDefault() {} });
    }
  }
  function all(node) {
    return [node, ...node.childNodes.filter((c) => typeof c !== "string").flatMap(all)];
  }
  document.body = new Node("body");
  document.documentElement = new Node("html");
  document.activeElement = document.body;
  document.createElement = (tag) => new Node(tag);
  document.createElementNS = (_, tag) => new Node(tag);
  document.getElementById = (id) => all(document.body).find((n) => n.id === id) || null;
  document.all = () => all(document.body);
  for (const id of fixedIds) {
    const node = new Node(id === "lang" ? "select" : "div");
    node.setAttribute("id", id);
    document.body.append(node);
  }
  return document;
}

const settle = async () => {
  for (let i = 0; i < 5; i++) {
    for (let j = 0; j < 20; j++) await new Promise((r) => setImmediate(r));
    await new Promise((r) => setTimeout(r, 1));
  }
};

// server(method, path, body) returns [status, data], a promise of that, or throws for a network failure
function load(scripts, fixedIds, server, session) {
  const document = makeDocument(fixedIds);
  const requests = [];
  const store = new Map(Object.entries(session || {}));
  const events = {};
  const context = {
    document, console, crypto: globalThis.crypto, AbortSignal, setTimeout, setImmediate,
    navigator: { onLine: true },
    sessionStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    setInterval: (fn) => { events.interval = fn; },
    addEventListener: (type, fn) => { events[type] = fn; },
    scrollTo() {}, print() {},
    Voice: { canListen: false, canSpeak: () => true, speak() {}, stop() {}, onVoices() {} },
    fetch: async (url, options) => {
      const request = { method: options.method || "GET", url, body: options.body ? JSON.parse(options.body) : undefined };
      requests.push(request);
      const [status, data] = await server(request.method, url, request.body);
      return { ok: status >= 200 && status < 300, status, json: async () => data };
    },
  };
  context.window = context.self = context;
  vm.createContext(context);
  for (const name of scripts) vm.runInContext(fs.readFileSync(path.join(WEB, name), "utf8"), context, { filename: name });
  const $ = (id) => document.getElementById(id);
  async function click(id) {
    const node = $(id);
    if (!node) throw new Error("no control " + id + " in: " + $("main").textContent.slice(0, 600));
    if (node.disabled) throw new Error("disabled: " + id);
    node.focus();
    node.fire("click");
    if (node.attrs.type === "submit") node.form.fire("submit");
    await settle();
  }
  return { context, document, requests, store, events, $, click, text: () => $("main").textContent,
    count: (method, end) => requests.filter((r) => r.method === method && r.url.endsWith(end)).length };
}

// a promise the test resolves when it likes
function held() {
  let release;
  const promise = new Promise((r) => { release = r; });
  return { promise, release };
}

module.exports = { load, settle, held };
