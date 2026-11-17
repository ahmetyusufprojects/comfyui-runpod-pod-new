import { useEffect, useRef } from "react";

let locks = 0;
let oldBody = "";
let oldHtml = "";
export function useOverlayScrollLock(open: boolean, media?: string) {
  useEffect(() => {
    if (!open) return;
    const query = media && typeof window.matchMedia === "function" ? window.matchMedia(media) : null;
    let locked = false;
    const sync = () => {
      const shouldLock = !query || query.matches;
      if (shouldLock && !locked) {
        if (locks++ === 0) { oldBody = document.body.style.overflow; oldHtml = document.documentElement.style.overflow; document.body.style.overflow = "hidden"; document.documentElement.style.overflow = "hidden"; }
        locked = true;
      } else if (!shouldLock && locked) {
        locked = false;
        if (--locks === 0) { document.body.style.overflow = oldBody; document.documentElement.style.overflow = oldHtml; }
      }
    };
    sync(); query?.addEventListener("change", sync);
    return () => { query?.removeEventListener("change", sync); if (locked && --locks === 0) { document.body.style.overflow = oldBody; document.documentElement.style.overflow = oldHtml; } };
  }, [open, media]);
}

export function useSwipeToClose(onClose: () => void) {
  const start = useRef<{x: number; y: number} | null>(null);
  return {
    onTouchStart: (event: React.TouchEvent) => { if (event.touches.length === 1) start.current = { x: event.touches[0].clientX, y: event.touches[0].clientY }; },
    onTouchEnd: (event: React.TouchEvent) => { const first = start.current; start.current = null; if (!first || event.changedTouches.length !== 1) return; const dx = event.changedTouches[0].clientX - first.x; const dy = event.changedTouches[0].clientY - first.y; if (dx < -90 && Math.abs(dx) > Math.abs(dy) * 1.5) onClose(); },
  };
}
