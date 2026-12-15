import { CachedImage } from "../../ui/CachedImage";
import { useOverlayScrollLock, useSwipeToClose } from "../../ui/overlay";
import { useWorkspaceActive } from "../../ui/WorkspaceShell";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Grid2X2, List, LoaderCircle, Search, Star, X } from "lucide-react";
import type { ProductionApi } from "../../lib/api/client";
import "./ProductionHistory.css";

export interface ProductionHistoryItem {
  kayit?: string;
  dosya?: string;
  url: string;
  thumb?: string;
  video_poster_url?: string | null;
  tur?: string;
  tarih?: string;
  prompt?: string;
  model?: string;
  negative?: string;
  seed?: number;
  steps?: number;
  cfg?: number;
  sampler?: string;
  width?: number;
  height?: number;
  yildiz?: boolean;
}

interface Props {
  api: Pick<ProductionApi, "get" | "post">;
  open: boolean;
  onClose: () => void;
  onSelect: (item: ProductionHistoryItem) => void;
}

interface HistoryResponse {
  kayitlar?: ProductionHistoryItem[];
  toplam?: number;
}

function mediaSource(item: ProductionHistoryItem) {
  return item.thumb || item.video_poster_url || item.url;
}

export function ProductionHistory({ api, open, onClose, onSelect }: Props) {
  const active = useWorkspaceActive("production");
  useOverlayScrollLock(open && active);
  const swipe = useSwipeToClose(onClose);
  const [items, setItems] = useState<ProductionHistoryItem[]>([]);
  const [query, setQuery] = useState("");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [view, setView] = useState<"grid" | "list">("grid");
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busyItem, setBusyItem] = useState("");
  const [panelWidth, setPanelWidth] = useState(360);
  const [viewportWidth, setViewportWidth] = useState(() => typeof window === "undefined" ? 1280 : window.innerWidth);
  const panelRef = useRef<HTMLElement>(null);
  const resizingRef = useRef(false);
  const resizeStartRef = useRef({ x: 0, width: 360 });
  const pointerIdRef = useRef<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void api.get<Record<string, unknown>>("/api/ayarlar", controller.signal).then(data => {
      if (controller.signal.aborted) return;
      const settings = data.ayarlar && typeof data.ayarlar === "object" ? data.ayarlar as Record<string, unknown> : {};
      const ui = settings.ui && typeof settings.ui === "object" ? settings.ui as Record<string, unknown> : {};
      if (typeof ui.history_width === "number" && Number.isFinite(ui.history_width)) {
        setPanelWidth(Math.max(260, Math.round(ui.history_width)));
      }
      if (ui.history_view === "izgara") setView("grid");
      if (ui.history_view === "akis") setView("list");
    }).catch(() => undefined);
    return () => controller.abort();
  }, [api]);

  useEffect(() => {
    const updateWidth = () => setViewportWidth(window.innerWidth);
    window.addEventListener("resize", updateWidth);
    return () => window.removeEventListener("resize", updateWidth);
  }, []);

  const maxPanelWidth = Math.max(260, viewportWidth);
  const clampedPanelWidth = Math.min(maxPanelWidth, Math.max(260, panelWidth));
  const persistPanelWidth = useCallback((width: number) => {
    setPanelWidth(width);
    void api.post("/api/ayarlar", { ui: { history_width: width } }).catch(() => setError("Geçmiş paneli genişliği kaydedilemedi."));
  }, [api]);
  const finishResize = useCallback((event?: PointerEvent) => {
    if (!resizingRef.current) return;
    if (event && pointerIdRef.current !== null && event.pointerId !== pointerIdRef.current) return;
    resizingRef.current = false;
    pointerIdRef.current = null;
    window.removeEventListener("pointermove", moveResize);
    window.removeEventListener("pointerup", finishPointerResize);
    window.removeEventListener("pointercancel", finishPointerResize);
    document.body.classList.remove("production-history-resizing");
    persistPanelWidth(Math.min(maxPanelWidth, Math.max(260, Math.round(panelRef.current?.getBoundingClientRect().width ?? panelWidth))));
  }, [maxPanelWidth, panelWidth, persistPanelWidth]);
  // Genişlik değişkeni: panelin kendisi (katman kipinde en), ızgara kapsayıcısı ve ana
  // kapsayıcı (masaüstünde iterek açılan sütun eni buradan beslenir).
  const applyWidthVar = useCallback((width: number) => {
    const value = `${width}px`;
    panelRef.current?.style.setProperty("--production-history-width", value);
    panelRef.current?.parentElement?.style.setProperty("--production-history-width", value);
    (panelRef.current?.closest(".production-main--workspace") as HTMLElement | null)?.style.setProperty("--production-history-width", value);
  }, []);

  const moveResize = useCallback((event: PointerEvent) => {
    if (!resizingRef.current) return;
    const width = Math.min(maxPanelWidth, Math.max(260, resizeStartRef.current.width + event.clientX - resizeStartRef.current.x));
    applyWidthVar(width);
  }, [applyWidthVar, maxPanelWidth]);

  useEffect(() => {
    applyWidthVar(clampedPanelWidth);
  }, [applyWidthVar, clampedPanelWidth]);
  const finishPointerResize = useCallback((event: PointerEvent) => finishResize(event), [finishResize]);

  useEffect(() => () => {
    window.removeEventListener("pointermove", moveResize);
    window.removeEventListener("pointerup", finishPointerResize);
    window.removeEventListener("pointercancel", finishPointerResize);
    document.body.classList.remove("production-history-resizing");
  }, [finishPointerResize, moveResize]);

  const beginResize = (event: React.PointerEvent<HTMLDivElement>) => {
    if (typeof window.matchMedia === "function" && window.matchMedia("(max-width: 780px)").matches) return;
    event.preventDefault();
    resizingRef.current = true;
    pointerIdRef.current = event.pointerId;
    resizeStartRef.current = { x: event.clientX, width: panelRef.current?.getBoundingClientRect().width ?? clampedPanelWidth };
    document.body.classList.add("production-history-resizing");
    event.currentTarget.setPointerCapture(event.pointerId);
    window.addEventListener("pointermove", moveResize);
    window.addEventListener("pointerup", finishPointerResize);
    window.addEventListener("pointercancel", finishPointerResize);
  };

  const resizeByKeyboard = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? 80 : 16;
    let width = clampedPanelWidth;
    if (event.key === "ArrowLeft") width -= step;
    else if (event.key === "ArrowRight") width += step;
    else if (event.key === "Home") width = 260;
    else if (event.key === "End") width = maxPanelWidth;
    else return;
    event.preventDefault();
    persistPanelWidth(Math.min(maxPanelWidth, Math.max(260, width)));
  };

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setLoading(true);
      setError("");
      const params = new URLSearchParams({ sayfa: String(page), adet: "12", q: query.trim(), favoriler: favoritesOnly ? "1" : "0" });
      void api.get<HistoryResponse>(`/api/gecmis?${params}`, controller.signal)
        .then(result => {
          if (controller.signal.aborted) return;
          setItems(Array.isArray(result.kayitlar) ? result.kayitlar : []);
          setTotal(Number(result.toplam) || 0);
        })
        .catch(reason => {
          if (controller.signal.aborted) return;
          setItems([]);
          setTotal(0);
          setError(reason instanceof Error ? reason.message : "Üretim geçmişi alınamadı.");
        })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, query.trim() ? 220 : 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [api, favoritesOnly, open, page, query]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const toggleFavorite = async (item: ProductionHistoryItem) => {
    if (!item.kayit || busyItem) return;
    const key = item.kayit;
    setBusyItem(key);
    setError("");
    try {
      const next = !item.yildiz;
      await api.post("/api/gecmis/yildiz", { kayit: item.kayit, dosya: item.dosya, yildiz: next });
      if (favoritesOnly && !next) {
        setItems(current => current.filter(entry => entry.kayit !== item.kayit || entry.dosya !== item.dosya));
        setTotal(current => Math.max(0, current - 1));
      } else {
        setItems(current => current.map(entry => entry.kayit === item.kayit && entry.dosya === item.dosya ? { ...entry, yildiz: next } : entry));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Favori güncellenemedi.");
    } finally { setBusyItem(""); }
  };

  const pages = Math.max(1, Math.ceil(total / 12));
  return <>
    <button type="button" className={`production-history__scrim${open ? " is-active" : ""}`} aria-label="Geçmişi kapat" aria-hidden={!open} tabIndex={open ? 0 : -1} onClick={onClose} disabled={!open}/>
    <aside {...swipe} ref={panelRef} id="production-history-panel" className={`production-history${open ? " is-open" : ""}`} aria-label="Görsel geçmişi" aria-hidden={!open} hidden={!open} style={{ "--production-history-width": `${clampedPanelWidth}px` } as React.CSSProperties}>

    <div className="production-history__toolbar">
      <button type="button" className="production-history__icon" onClick={onClose} aria-label="Geçmişi kapat"><X size={17}/></button>
      <label className="production-history__search"><Search size={14}/><span className="sr-only">Prompt, model veya tarihe göre ara</span><input type="search" placeholder="Prompt, model veya tarih ara" value={query} onChange={event => { setQuery(event.target.value); setPage(1); }}/></label>
      <button type="button" className={`production-history__icon${favoritesOnly ? " is-active" : ""}`} aria-label="Yalnızca favoriler" aria-pressed={favoritesOnly} onClick={() => { setFavoritesOnly(value => !value); setPage(1); }}><Star size={15} fill={favoritesOnly ? "currentColor" : "none"}/></button>
      <button type="button" className={`production-history__icon${view === "grid" ? " is-active" : ""}`} aria-label="Kare kutucuk görünümü" aria-pressed={view === "grid"} onClick={() => { setView("grid"); void api.post("/api/ayarlar", { ui: { history_view: "izgara" } }).catch(() => setError("Geçmiş görünümü kaydedilemedi.")); }}><Grid2X2 size={15}/></button>
      <button type="button" className={`production-history__icon${view === "list" ? " is-active" : ""}`} aria-label="Alt alta görünüm" aria-pressed={view === "list"} onClick={() => { setView("list"); void api.post("/api/ayarlar", { ui: { history_view: "akis" } }).catch(() => setError("Geçmiş görünümü kaydedilemedi.")); }}><List size={15}/></button>
    </div>
    <div className="production-history__resize" role="separator" aria-label="Geçmiş paneli genişliği" aria-orientation="vertical" aria-valuemin={260} aria-valuemax={maxPanelWidth} aria-valuenow={clampedPanelWidth} tabIndex={0} title="Genişliği sürükle veya ok tuşlarıyla ayarla" onPointerDown={beginResize} onKeyDown={resizeByKeyboard}/>
    {error && <p className="production-history__error" role="alert">{error}</p>}
    {loading && <p className="production-history__state" role="status"><LoaderCircle size={16} className="spin"/> Geçmiş yükleniyor…</p>}
    {!loading && !error && items.length === 0 && <div className="production-history__empty"><Search size={19}/><b>{query || favoritesOnly ? "Eşleşen kayıt yok" : "Henüz üretim yok"}</b><span>Ürettiğin görsel ve videolar burada görünür.</span></div>}
    {!loading && !error && items.length > 0 && <div className={`production-history__items${view === "list" ? " is-list" : ""}`}>
      {items.map((item, index) => <article className="production-history__item" key={`${item.kayit ?? "history"}-${item.dosya ?? index}`}>
        <button type="button" className="production-history__select" aria-label={`${item.tur === "video" ? "Videoyu" : "Görseli"} aç`} onClick={() => { onSelect(item); onClose(); }}>
          <CachedImage src={mediaSource(item)} loading="lazy" alt="" onLoad={event => {
            const image = event.currentTarget;
            const ratio = image.naturalWidth && image.naturalHeight ? image.naturalWidth / image.naturalHeight : 1;
            image.closest<HTMLElement>(".production-history__item")?.style.setProperty("--history-image-ratio", String(ratio));
          }} onError={event => { const image = event.currentTarget; if (image.dataset.fallback !== "1" && image.src !== item.url) { image.dataset.fallback = "1"; image.src = item.url; } else image.classList.add("is-broken"); }}/>
        </button>
        <button type="button" className={`production-history__favorite${item.yildiz ? " is-active" : ""}`} aria-label={item.yildiz ? "Favorilerden çıkar" : "Favorilere ekle"} aria-pressed={Boolean(item.yildiz)} disabled={!item.kayit || busyItem === item.kayit} onClick={() => void toggleFavorite(item)}><Star size={14} fill={item.yildiz ? "currentColor" : "none"}/></button>
      </article>)}
    </div>}
    {!loading && total > 12 && <footer className="production-history__pagination"><button type="button" aria-label="Önceki geçmiş sayfası" disabled={page <= 1} onClick={() => setPage(value => value - 1)}><ChevronLeft size={15}/></button><span>{page} / {pages}</span><button type="button" aria-label="Sonraki geçmiş sayfası" disabled={page >= pages} onClick={() => setPage(value => value + 1)}><ChevronRight size={15}/></button></footer>}
  </aside>
  </>;
}
