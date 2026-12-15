import { useEffect } from "react";
import { X } from "lucide-react";
import { useOverlayScrollLock } from "./overlay";
import "./BottomSheet.css";

export interface BottomSheetProps {
  open: boolean;
  onClose: () => void;
  title?: React.ReactNode;
  children: React.ReactNode;
  ariaLabel?: string;
  className?: string;
}

export function BottomSheet({ open, onClose, title, children, ariaLabel, className }: BottomSheetProps) {
  useOverlayScrollLock(open);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const label = ariaLabel ?? (typeof title === "string" ? title : undefined);
  const panelClassName = className ? `bottom-sheet__panel ${className}` : "bottom-sheet__panel";

  return (
    <div className="bottom-sheet-root">
      <div className="bottom-sheet__scrim" data-testid="bottom-sheet-scrim" aria-hidden="true" onClick={onClose} />
      <section className={panelClassName} role="dialog" aria-modal="true" aria-label={label}>
        <header className="bottom-sheet__header">
          <div className="bottom-sheet__title">{title}</div>
          <button type="button" className="bottom-sheet__close" onClick={onClose} autoFocus aria-label="Kapat">
            <X size={18} aria-hidden="true" />
          </button>
        </header>
        <div className="bottom-sheet__body">{children}</div>
      </section>
    </div>
  );
}

export default BottomSheet;
