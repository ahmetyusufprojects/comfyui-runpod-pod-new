import { imageClickZone } from "./imageNavigation";
import { useOverlayScrollLock } from "./overlay";
import { useEffect, useRef, useState } from "react";
import "./ImageFullscreen.css";

type View = { s: number; x: number; y: number };

function clampPan(x: number, y: number, s: number, w: number, h: number): View {
  if (s <= 1.001) return { s: 1, x: 0, y: 0 };
  const minX = w - s * w - 48, minY = h - s * h - 48;
  return { s, x: Math.min(48, Math.max(minX, x)), y: Math.min(48, Math.max(minY, y)) };
}

function zoomAt(view: View, px: number, py: number, nextScale: number, w: number, h: number): View {
  const s = Math.min(5, Math.max(1, nextScale));
  if (s <= 1.001) return { s: 1, x: 0, y: 0 };
  const localX = (px - view.x) / view.s, localY = (py - view.y) / view.s;
  return clampPan(px - s * localX, py - s * localY, s, w, h);
}

export function ImageFullscreen({ src, onClose, onStep }: { src: string; onClose: () => void; onStep?: (direction: -1 | 1) => void }) {
  useOverlayScrollLock(true);
  const [view, setView] = useState<View>({ s: 1, x: 0, y: 0 });
  const [animate, setAnimate] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinchStart = useRef<{ midX: number; midY: number; distance: number; view: View; w: number; h: number } | null>(null);
  const dragStart = useRef<{ id: number; lastX: number; lastY: number } | null>(null);
  const moved = useRef(false);
  const suppressClick = useRef(false);
  const lastTap = useRef<{ t: number; x: number; y: number }>({ t: 0, x: 0, y: 0 });
  const viewRef = useRef(view);
  viewRef.current = view;

  useEffect(() => { setView({ s: 1, x: 0, y: 0 }); }, [src]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  // Fare tekerleği: imleç noktasına kenetli yakınlaştırma (tarayıcı yakınlaştırmasını engelle).
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = box.getBoundingClientRect();
      const px = event.clientX - rect.left, py = event.clientY - rect.top;
      setAnimate(false);
      setView(current => zoomAt(current, px, py, current.s * Math.exp(-event.deltaY * 0.0015), rect.width, rect.height));
    };
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, []);

  const rel = (clientX: number, clientY: number) => {
    const rect = boxRef.current?.getBoundingClientRect();
    return { x: rect ? clientX - rect.left : clientX, y: rect ? clientY - rect.top : clientY, w: rect?.width ?? 0, h: rect?.height ?? 0 };
  };

  const toggleZoom = (px: number, py: number, w: number, h: number) => {
    setAnimate(true);
    const current = viewRef.current;
    setView(current.s > 1.01 ? { s: 1, x: 0, y: 0 } : zoomAt(current, px, py, 2.5, w, h));
  };

  const onPointerDown = (event: React.PointerEvent) => {
    setAnimate(false);
    try { event.currentTarget.setPointerCapture(event.pointerId); } catch { /* yok say */ }
    const p = rel(event.clientX, event.clientY);
    pointers.current.set(event.pointerId, { x: p.x, y: p.y });
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      pinchStart.current = { midX: (a.x + b.x) / 2, midY: (a.y + b.y) / 2, distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), view: viewRef.current, w: p.w, h: p.h };
      dragStart.current = null;
      moved.current = true;
    } else if (pointers.current.size === 1) {
      dragStart.current = { id: event.pointerId, lastX: p.x, lastY: p.y };
    }
  };

  const onPointerMove = (event: React.PointerEvent) => {
    if (!pointers.current.has(event.pointerId)) return;
    const p = rel(event.clientX, event.clientY);
    pointers.current.set(event.pointerId, { x: p.x, y: p.y });
    if (pointers.current.size === 2 && pinchStart.current) {
      const start = pinchStart.current;
      const [a, b] = [...pointers.current.values()];
      const distance = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
      const midX = (a.x + b.x) / 2, midY = (a.y + b.y) / 2;
      const s = Math.min(5, Math.max(1, start.view.s * distance / start.distance));
      const localX = (start.midX - start.view.x) / start.view.s, localY = (start.midY - start.view.y) / start.view.s;
      setView(clampPan(midX - s * localX, midY - s * localY, s, start.w, start.h));
      moved.current = true;
      return;
    }
    if (pointers.current.size === 1 && dragStart.current && dragStart.current.id === event.pointerId) {
      const dx = p.x - dragStart.current.lastX, dy = p.y - dragStart.current.lastY;
      if (Math.abs(dx) + Math.abs(dy) > 2) moved.current = true;
      dragStart.current.lastX = p.x; dragStart.current.lastY = p.y;
      const current = viewRef.current;
      if (current.s > 1.01 && moved.current) {
        const rect = boxRef.current?.getBoundingClientRect();
        setView(clampPan(current.x + dx, current.y + dy, current.s, rect?.width ?? 0, rect?.height ?? 0));
      }
    }
  };

  const endPointer = (event: React.PointerEvent) => {
    const wasSingle = pointers.current.size === 1 && pointers.current.has(event.pointerId);
    pointers.current.delete(event.pointerId);
    if (pointers.current.size < 2) pinchStart.current = null;
    if (pointers.current.size === 0) dragStart.current = null;
    if (wasSingle && !moved.current) {
      const p = rel(event.clientX, event.clientY);
      const now = Date.now();
      if (now - lastTap.current.t < 320 && Math.hypot(p.x - lastTap.current.x, p.y - lastTap.current.y) < 36) {
        lastTap.current = { t: 0, x: 0, y: 0 };
        suppressClick.current = true;
        toggleZoom(p.x, p.y, p.w, p.h);
        return;
      }
      lastTap.current = { t: now, x: p.x, y: p.y };
    }
  };

  return <div ref={boxRef} className="image-fullscreen" role="dialog" aria-modal="true" aria-label="Tam ekran görsel; kapatmak için dokun"
    onClick={event => {
      if (suppressClick.current) { suppressClick.current = false; return; }
      if (moved.current) { moved.current = false; return; }
      if (viewRef.current.s > 1.01) return;
      const zone = imageClickZone(event);
      if (zone === 0) onClose(); else onStep?.(zone);
    }}
    onDoubleClick={event => { const p = rel(event.clientX, event.clientY); suppressClick.current = true; toggleZoom(p.x, p.y, p.w, p.h); }}
    onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={endPointer} onPointerCancel={endPointer}>
    <img src={src} alt="Tam ekran görsel" draggable={false} style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})`, transformOrigin: "0 0", transition: animate ? "transform .18s ease-out" : undefined }}/>
  </div>;
}
