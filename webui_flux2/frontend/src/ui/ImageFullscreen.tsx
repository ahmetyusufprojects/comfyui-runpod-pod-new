import { imageClickZone } from "./imageNavigation";
import { useOverlayScrollLock } from "./overlay";
import { useEffect, useRef, useState } from "react";
import "./ImageFullscreen.css";

export function ImageFullscreen({ src, onClose, onStep }: { src: string; onClose: () => void; onStep?: (direction: -1 | 1) => void }) {
  useOverlayScrollLock(true);
  const [scale, setScale] = useState(1);
  useEffect(() => { setScale(1); }, [src]);
  const pinch = useRef({ distance: 0, scale: 1, moved: false });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  const distance = (touches: React.TouchList) => Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY);
  return <div className="image-fullscreen" role="dialog" aria-modal="true" aria-label="Tam ekran görsel; kapatmak için dokun" onClick={event => { if (!pinch.current.moved) { const zone = imageClickZone(event); if (zone === 0) onClose(); else onStep?.(zone); } pinch.current.moved = false; }}
    onTouchStart={event => { if (event.touches.length === 2) { pinch.current = { distance: distance(event.touches), scale, moved: true }; } }}
    onTouchMove={event => { if (event.touches.length === 2 && pinch.current.distance) { event.preventDefault(); pinch.current.moved = true; setScale(Math.min(5, Math.max(1, pinch.current.scale * distance(event.touches) / pinch.current.distance))); } }}
    onTouchEnd={event => { if (event.touches.length === 0 && pinch.current.moved) window.setTimeout(() => { pinch.current.moved = false; }, 350); }}>
    <img src={src} alt="Tam ekran görsel" draggable={false} style={{ transform: `scale(${scale})` }}/>
  </div>;
}
