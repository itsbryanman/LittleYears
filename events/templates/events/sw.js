/* LittleYears service worker {{ version }}
 *
 * Caches only the application shell (styles, scripts, icons) and the
 * offline page. Pages and API responses are never cached, so no household
 * data is stored by the service worker. */
"use strict";

const CACHE = "littleyears-shell-{{ version }}";
const OFFLINE_URL = "{% url 'events:offline' %}";
const ASSETS = JSON.parse("{{ assets_json|escapejs }}").concat([OFFLINE_URL]);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(ASSETS))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter(
              (key) => key.startsWith("littleyears-shell-") && key !== CACHE,
            )
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (ASSETS.includes(url.pathname)) {
    event.respondWith(
      caches.match(request).then((cached) => cached || fetch(request)),
    );
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL)));
  }
});
