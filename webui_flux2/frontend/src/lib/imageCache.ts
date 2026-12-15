// Görseller yalnızca oturum belleğinde tutulur: sunucu yanıtları no-store'dır,
// diskte hiçbir kullanıcı görseli kalmaz. Çıkışta/kapanışta bellek temizlenir.

const cache = new Map<string, string>();
const inflight = new Map<string, Promise<string>>();

export function peekImageUrl(url: string): string | undefined {
  return cache.get(url);
}

export function cachedImageUrl(url: string): Promise<string> {
  if (!url || url.startsWith("data:") || url.startsWith("blob:")) return Promise.resolve(url);
  const hit = cache.get(url);
  if (hit) return Promise.resolve(hit);
  let pending = inflight.get(url);
  if (!pending) {
    pending = fetch(url, { credentials: "same-origin", cache: "no-store" })
      .then(response => {
        if (!response.ok) throw new Error(`görsel yüklenemedi: ${response.status}`);
        return response.blob();
      })
      .then(blob => {
        const objectUrl = URL.createObjectURL(blob);
        cache.set(url, objectUrl);
        inflight.delete(url);
        return objectUrl;
      })
      .catch(() => {
        inflight.delete(url);
        return url;
      });
    inflight.set(url, pending);
  }
  return pending;
}

export function clearImageCache() {
  for (const objectUrl of cache.values()) URL.revokeObjectURL(objectUrl);
  cache.clear();
  inflight.clear();
}

// Çıkışta tarayıcıdaki kullanıcı verisini temizle: bellek görselleri, oturum
// depolaması, stüdyo kayıtları (ps_*) ve varsa Cache Storage kayıtları.
export function purgeBrowserUserData() {
  clearImageCache();
  try { sessionStorage.clear(); } catch { /* yok say */ }
  try {
    const keys: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && (key.startsWith("ps_") || key === "sohbet_llm_model")) keys.push(key);
    }
    keys.forEach(key => localStorage.removeItem(key));
  } catch { /* yok say */ }
  try {
    if ("caches" in window) {
      void caches.keys().then(names => Promise.all(names.map(name => caches.delete(name)))).catch(() => undefined);
    }
  } catch { /* yok say */ }
}
