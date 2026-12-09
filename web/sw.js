// Caches the app shell only. Nothing under /api/ is ever read from or written to a cache.
"use strict";
const CACHE = "udyami-shell-v10";
const SHELL = ["/", "/index.html", "/app.html", "/home.css", "/home.js", "/cafe.html", "/styles.css", "/i18n.js", "/content.js", "/ui.js", "/voice.js", "/outbox.js",
  "/app.js", "/cafe.js", "/manifest.webmanifest", "/icon.svg",
  "/benchmarks.html", "/benchmarks.js", "/benchmarks.json"];
const WAIT_MS = 3000;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys()
    .then((names) => Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

// Fresh from the network when it answers quickly, otherwise the cached copy.
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || url.pathname.startsWith("/api")) return;
  if (!SHELL.includes(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await fetch(event.request, { signal: AbortSignal.timeout(WAIT_MS) });
      if (!response.ok) throw new Error("bad response");
      await cache.put(url.pathname, response.clone());
      return response;
    } catch (e) {
      return (await cache.match(url.pathname)) || Response.error();
    }
  })());
});
