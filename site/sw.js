const CACHE = "taxi-plan-v2";
const key = url => { const u = new URL(url); u.search = ""; return u.href; };
const SHELL = ["./", "index.html", "style.css", "plan-view.js", "app.js", "strings.json", "plan.json", "manifest.webmanifest", "icon.svg"];

self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
// Network first, and past the browser's HTTP cache ("no-cache" revalidates with the server), so a refresh after a scan
// shows the new plan and page code at once; the saved copy is only for when the phone is offline.
self.addEventListener("fetch", e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== location.origin) return;
  e.respondWith(fetch(r, {cache: "no-cache"}).then(res => {
    if (res.ok) { const copy = res.clone(); e.waitUntil(caches.open(CACHE).then(c => c.put(key(r.url), copy))); }
    return res;
  }).catch(() => caches.match(r, {ignoreSearch: true})));
});
