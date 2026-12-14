const prefix = 'pulse-' + self.registration.scope;
const key = prefix + 'VERSION';
const paths = FILES.map(f => new URL(f,self.registration.scope).href);
self.oninstall = e => e.waitUntil(caches.open(key).then(c=>c.addAll(paths)).then(()=>self.skipWaiting()));
self.onactivate = e => e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith(prefix)&&k!==key).map(k=>caches.delete(k)))).then(()=>clients.claim()));
self.onfetch = e => {
  const url = e.request.url===self.registration.scope ? paths[0] : e.request.url;
  if(paths.includes(url)) e.respondWith(fetch(e.request).catch(()=>caches.open(key).then(c=>c.match(url))));
};
