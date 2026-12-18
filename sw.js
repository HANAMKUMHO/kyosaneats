/* 홈 화면 설치·오프라인 캐시
   화면 파일: 캐시 우선 / 데이터(data/*.json): 네트워크 우선, 실패 시 캐시 (현장 음영지역 대비) */
const VER = "kyosan-v2";   // 이름·아이콘 바꾸면 숫자를 올려야 휴대폰에 새로 받아짐
const SHELL = ["./", "index.html", "manifest.webmanifest", "assets/icon-192.png", "assets/icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(VER).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== VER).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.includes("/data/") || url.pathname.endsWith("index.html") || url.pathname.endsWith("/")) {
    e.respondWith(fetch(e.request).then(r => {
      const copy = r.clone(); caches.open(VER).then(c => c.put(e.request, copy)); return r;
    }).catch(() => caches.match(e.request)));
    return;
  }
  e.respondWith(caches.match(e.request).then(hit => hit || fetch(e.request)));
});
