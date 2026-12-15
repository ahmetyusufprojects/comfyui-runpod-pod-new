import { useSyncExternalStore } from "react";
import { X } from "lucide-react";

export type ToastKind = "error" | "success" | "info";
interface Toast { id: number; message: string; kind: ToastKind }

let toasts: Toast[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function emit() { listeners.forEach(listener => listener()); }

export function dismissToast(id: number) {
  toasts = toasts.filter(toast => toast.id !== id);
  emit();
}

export function notify(message: string, kind: ToastKind = "error") {
  const text = message.trim();
  if (!text) return;
  if (toasts.some(toast => toast.message === text && toast.kind === kind)) return;
  const id = nextId++;
  toasts = [...toasts.slice(-4), { id, message: text, kind }];
  emit();
  window.setTimeout(() => dismissToast(id), kind === "error" ? 7000 : kind === "success" ? 3500 : 4500);
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
function getSnapshot() { return toasts; }

export function ToastStack() {
  const items = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  if (!items.length) return null;
  return <div className="toast-stack" aria-live="polite">
    {items.map(toast => <div key={toast.id} className={`toast toast--${toast.kind}`} role={toast.kind === "error" ? "alert" : "status"}>
      <span className="toast__message">{toast.message}</span>
      <button type="button" className="toast__close" onClick={() => dismissToast(toast.id)} aria-label="Bildirimi kapat"><X size={14}/></button>
    </div>)}
  </div>;
}
