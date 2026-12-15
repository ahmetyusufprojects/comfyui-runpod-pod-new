import { CachedImage } from "../../ui/CachedImage";
import { notify } from "../../ui/notify";
import { useOverlayScrollLock } from "../../ui/overlay";
import { WorkspaceHeader } from "../../ui/WorkspaceShell";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, List, LoaderCircle, RefreshCw, Search, Star, X } from "lucide-react";
import type { ProductionApi } from "../../lib/api/client";
import "./PromptLibrary.css";

interface SavedPrompt { ad?: string; prompt?: string; negative?: string; workflow?: string; model?: string; }
interface GeneratedPrompt {
  kayit?: string; dosya?: string; url?: string; thumb?: string; video_poster_url?: string | null;
  tur?: string; tarih?: string; prompt?: string; model?: string; yildiz?: boolean;
}
interface LibraryEntry { key: string; prompt: string; saved?: SavedPrompt; generations: GeneratedPrompt[]; }
interface Props { api: Pick<ProductionApi, "get" | "post">; }

function promptKey(value: unknown) { return String(value ?? "").trim().replace(/\s+/g, " ").toLocaleLowerCase("tr"); }
function isVideo(item: GeneratedPrompt) { return item.tur === "video" || /\.(mp4|webm|mov)$/i.test(item.dosya || item.url || ""); }
function favoriteItem(entry: LibraryEntry) { return entry.generations.find(item => item.kayit && !isVideo(item) && item.yildiz) || entry.generations.find(item => item.kayit && !isVideo(item)); }

export function PromptLibrary({ api }: Props) {
  const [saved, setSaved] = useState<SavedPrompt[]>([]);
  const [history, setHistory] = useState<GeneratedPrompt[]>([]);
  const [selectedKey, setSelectedKey] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => { if (error) notify(error); }, [error]);
  const [busyKey, setBusyKey] = useState("");
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [listOpen, setListOpen] = useState(false);
  const [query, setQuery] = useState("");
  useOverlayScrollLock(listOpen, "(max-width: 780px)");

  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const [promptData, historyData] = await Promise.all([
        api.get<Record<string, unknown>>("/api/promptlar"),
        api.get<Record<string, unknown>>(`/api/gecmis?sayfa=${page}&adet=100&q=&favoriler=0`),
      ]);
      setSaved(Array.isArray(promptData.promptlar) ? promptData.promptlar as SavedPrompt[] : []);
      setHistory(Array.isArray(historyData.kayitlar) ? historyData.kayitlar as GeneratedPrompt[] : []);
      setTotal(Number(historyData.toplam) || 0);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Prompt kütüphanesi yüklenemedi.");
    } finally { setLoading(false); }
  }, [api, page]);

  useEffect(() => { void load(); }, [load]);

  const entries = useMemo(() => {
    const grouped = new Map<string, LibraryEntry>();
    for (const preset of saved) {
      const prompt = String(preset.prompt ?? "").trim();
      if (!prompt) continue;
      const key = promptKey(prompt);
      grouped.set(key, { key, prompt, saved: preset, generations: [] });
    }
    for (const item of history) {
      const prompt = String(item.prompt ?? "").trim();
      if (!prompt) continue;
      const key = promptKey(prompt);
      const entry = grouped.get(key) ?? { key, prompt, generations: [] };
      entry.generations.push(item);
      grouped.set(key, entry);
    }
    return [...grouped.values()].sort((a, b) => b.generations.length - a.generations.length || a.prompt.localeCompare(b.prompt));
  }, [history, saved]);

  useEffect(() => {
    if (!entries.length) { setSelectedKey(""); return; }
    if (!entries.some(entry => entry.key === selectedKey)) setSelectedKey(entries[0].key);
  }, [entries, selectedKey]);

  const selected = entries.find(entry => entry.key === selectedKey);
  const toggleFavorite = async (entry: LibraryEntry) => {
    const item = favoriteItem(entry);
    if (!item?.kayit || busyKey) return;
    const next = !entry.generations.some(generation => generation.yildiz);
    setBusyKey(entry.key); setError("");
    try {
      await api.post("/api/gecmis/yildiz", { kayit: item.kayit, dosya: item.dosya, yildiz: next });
      setHistory(current => current.map(generation => generation.kayit === item.kayit && generation.dosya === item.dosya ? { ...generation, yildiz: next } : generation));
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Favori güncellenemedi."); }
    finally { setBusyKey(""); }
  };

  const filtered = useMemo(() => {
    const q = query.trim().toLocaleLowerCase("tr");
    if (!q) return entries;
    return entries.filter(entry => `${entry.saved?.ad || ""} ${entry.prompt}`.toLocaleLowerCase("tr").includes(q));
  }, [entries, query]);

  const selectEntry = (key: string) => {
    setSelectedKey(key);
    if (typeof window.matchMedia === "function" && window.matchMedia("(max-width: 780px)").matches) setListOpen(false);
  };

  return <main className="prompt-library-page">
    <WorkspaceHeader section="prompts"><button type="button" onClick={() => setListOpen(value => !value)} aria-expanded={listOpen} aria-controls="prompt-library-panel" aria-label="Promptlar"><List size={15}/><span>Promptlar</span></button><button type="button" onClick={() => void load()} disabled={loading} aria-label="Yenile" title="Yenile"><RefreshCw size={15}/></button></WorkspaceHeader>
    {loading && <p className="prompt-library-page__state" role="status"><LoaderCircle size={17} className="is-spinning"/> Promptlar yükleniyor…</p>}
    {!loading && !error && !entries.length && <div className="prompt-library-page__empty"><b>Henüz prompt yok</b><span>Üretim geçmişi ve Prompt Stüdyosu kayıtları burada görünür.</span></div>}
    {!loading && entries.length > 0 && <div className="prompt-library-page__layout">
      <button type="button" className={`prompt-library-scrim${listOpen ? " is-active" : ""}`} aria-label="Prompt listesini kapat" aria-hidden={!listOpen} tabIndex={listOpen ? 0 : -1} onClick={() => setListOpen(false)} disabled={!listOpen}/>
      <aside id="prompt-library-panel" className={`prompt-library-panel${listOpen ? " is-open" : ""}`} aria-label="Prompt listesi" aria-hidden={!listOpen} hidden={!listOpen} inert={!listOpen}>
        <div className="prompt-library-panel__head">
          <h2>Promptlar</h2>
          <button type="button" className="prompt-library-panel__close" onClick={() => setListOpen(false)} aria-label="Prompt listesini kapat"><X size={16}/></button>
        </div>
        <label className="prompt-library-panel__search"><Search size={14}/><span className="sr-only">Prompt ara</span><input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Prompt ara…"/></label>
        <div className="prompt-library-panel__list">{filtered.map(entry => {
          const favorite = entry.generations.some(item => item.yildiz);
          const canFavorite = Boolean(favoriteItem(entry));
          return <button type="button" key={entry.key} className={`prompt-library-row${entry.key === selectedKey ? " is-selected" : ""}`} aria-pressed={entry.key === selectedKey} onClick={() => selectEntry(entry.key)}>
            <span className="prompt-library-row__text"><b>{entry.saved?.ad || entry.prompt.slice(0, 64)}</b><span>{entry.prompt}</span><small>{entry.generations.length} üretim · {entry.generations.some(item => item.tur === "video") ? "Görsel ve video" : "Görsel"}</small></span>
            {canFavorite && <span className={`prompt-library-row__star${favorite ? " is-active" : ""}`} aria-label={favorite ? "Favori" : "Favori değil"}><Star size={15} fill={favorite ? "currentColor" : "none"}/></span>}
          </button>;
        })}
        {!filtered.length && <p className="prompt-library-panel__empty">Eşleşen prompt yok</p>}
        </div>
        {total > 100 && <nav className="prompt-library-pages" aria-label="Üretim geçmişi sayfaları"><button type="button" onClick={() => setPage(value => Math.max(1, value - 1))} disabled={page <= 1} aria-label="Önceki sayfa"><ChevronLeft size={16}/></button><span>{page} / {Math.ceil(total / 100)}</span><button type="button" onClick={() => setPage(value => Math.min(Math.ceil(total / 100), value + 1))} disabled={page >= Math.ceil(total / 100)} aria-label="Sonraki sayfa"><ChevronRight size={16}/></button></nav>}
      </aside>
      {selected && <section className="prompt-library-detail" aria-label="Seçili prompt ayrıntıları">
        <div className="prompt-library-detail__heading"><div><p className="eyebrow">{selected.saved ? "KAYITLI PROMPT" : "ÜRETİM PROMPTU"}</p><h2>{selected.saved?.ad || "Prompt ayrıntıları"}</h2></div>
          {favoriteItem(selected) && <button type="button" className="prompt-library-detail__favorite" onClick={() => void toggleFavorite(selected)} disabled={Boolean(busyKey)} aria-label={selected.generations.some(item => item.yildiz) ? "Favoriden çıkar" : "Favoriye ekle"}><Star size={16} fill={selected.generations.some(item => item.yildiz) ? "currentColor" : "none"}/>{busyKey === selected.key ? "Kaydediliyor…" : "Favori"}</button>}
        </div>
        <p className="prompt-library-detail__prompt">{selected.prompt}</p>
        {selected.saved?.negative && <p className="prompt-library-detail__negative"><b>Negatif prompt</b>{selected.saved.negative}</p>}
        <div className="prompt-library-detail__stats"><span><b>{selected.generations.length}</b> üretim</span><span>{selected.generations.filter(item => item.tur === "video").length} video · {selected.generations.filter(item => item.tur !== "video").length} görsel</span></div>
        <h3>İlişkili medya</h3>
        {selected.generations.length ? <div className="prompt-library-media">{selected.generations.map((item, index) => <a key={`${item.kayit}-${item.dosya}-${index}`} href={item.url || "#"} target="_blank" rel="noreferrer" className="prompt-library-media__item">
          {item.url && <CachedImage src={item.thumb || item.video_poster_url || item.url} loading="lazy" alt=""/>}<span>{item.tur === "video" ? "Video" : "Görsel"}{item.tarih ? ` · ${item.tarih.replace("T", " ")}` : ""}</span>
        </a>)}</div> : <p className="prompt-library-page__empty">Bu kayıtlı prompt için henüz üretim yok.</p>}
      </section>}
    </div>}
  </main>;
}
