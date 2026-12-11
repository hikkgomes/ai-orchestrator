const SHELL_CACHE = "relay-shell-v8";
const SHELL = ["/", "/manifest.webmanifest", "/icon.svg", "/icon-192.png", "/icon-512.png"];
self.addEventListener("install", event => {
  event.waitUntil(caches.open(SHELL_CACHE).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith("relay-shell-") && key !== SHELL_CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  // Never cache private APIs, files, conversations or credentials.
  if (event.request.method !== "GET" || url.origin !== self.location.origin || !SHELL.includes(url.pathname)) return;
  event.respondWith(fetch(event.request).then(response => {
    if (response.ok) {
      const copy = response.clone();
      event.waitUntil(caches.open(SHELL_CACHE).then(cache => cache.put(event.request, copy)));
    }
    return response;
  }).catch(async () => (await caches.match(event.request)) || Response.error()));
});
self.addEventListener("push", event => {
  let message = {};
  try { message = event.data?.json() || {}; } catch { /* A generic notification still lets the owner open Relay. */ }
  const url = new URL(message.url || "/", self.location.origin);
  const target = url.origin === self.location.origin ? url.pathname + url.search + url.hash : "/";
  event.waitUntil(self.registration.showNotification(String(message.title || "Relay"), {
    body: String(message.body || "Open Relay to continue."),
    icon: "/icon-192.png", badge: "/icon-192.png", tag: String(message.tag || "relay"),
    data: {url: target, conversationId: message.conversationId || "", nodeId: message.nodeId || "local"},
  }));
});
self.addEventListener("notificationclick", event => {
  event.notification.close();
  event.waitUntil((async () => {
    const data = event.notification.data || {};
    const target = new URL(data.url || "/", self.location.origin);
    if (target.origin !== self.location.origin) return;
    const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    const existing = windows.find(client => new URL(client.url).origin === self.location.origin);
    if (existing) {
      await existing.navigate(target.href);
      await existing.focus();
    } else await self.clients.openWindow(target.href);
  })());
});
