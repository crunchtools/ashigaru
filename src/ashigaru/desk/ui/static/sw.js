// The Desk's service worker. Chrome offers to install the Desk only with one; it keeps nothing that
// holds data. Pages, fragments and actions always go to the network. It caches the static files whose
// URL carries their content hash (?v=), and the offline page, shown when a page cannot be reached.
// desk.js registers it as sw.js?v=<hash>, so a deploy that changes the files installs a new worker,
// whose cache is named for that hash; the old worker's cache goes when the new one takes over.
"use strict";
var VERSION = new URL(self.location).searchParams.get("v") || "dev";
var CACHE = "desk-" + VERSION;
var OFFLINE = "/ui/static/offline.html?v=" + VERSION;

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) { return c.add(OFFLINE); }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (n) { return n !== CACHE; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.clients.claim(); }));
});

self.addEventListener("fetch", function (e) {
  var req = e.request;
  var url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {
    e.respondWith(fetch(req).catch(function (err) { console.warn("desk: unreachable", err); return caches.match(OFFLINE); }));
  } else if (url.pathname.indexOf("/ui/static/") === 0 && url.searchParams.has("v")) {
    e.respondWith(caches.open(CACHE).then(function (c) {
      return c.match(req).then(function (hit) {
        return hit || fetch(req).then(function (r) { if (r.ok) c.put(req, r.clone()); return r; });
      });
    }));
  }
});
