// Service worker: when a page cannot be reached, show the offline page below
// instead of the browser's error. It caches nothing on purpose: tickets must
// not stay on the device after signing out. The page is embedded, so changing
// the language or the branding changes this file and browsers update it.
const OFFLINE_PAGE = {{ offline_page | tojson }};

self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", function (event) {
  // Only page loads. Failed POSTs keep the browser's own error page, which
  // can resend the form.
  if (event.request.mode !== "navigate" || event.request.method !== "GET") return;
  event.respondWith(
    fetch(event.request).catch(function () {
      return new Response(OFFLINE_PAGE, {
        status: 503,
        headers: { "Content-Type": "text/html; charset=utf-8" },
      });
    }),
  );
});
