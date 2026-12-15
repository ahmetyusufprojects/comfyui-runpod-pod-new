import { useOverlayScrollLock, useSwipeToClose } from "../../ui/overlay";
import { useWorkspaceActive, WorkspaceHeader } from "../../ui/WorkspaceShell";
import { BottomSheet } from "../../ui/BottomSheet";
import { ImageFullscreen } from "../../ui/ImageFullscreen";
import { useCallback, useEffect, useRef, useState, type ClipboardEvent } from "react";
import { ArrowUp, Check, Copy, Download, History, Image as ImageIcon, Images, LoaderCircle, PenLine, SlidersHorizontal, Square, X } from "lucide-react";
import type { JsonRecord, ProductionApi } from "../../lib/api/client";
import { ASPECT_PRESETS, parseAspectRatio, roundedDimsForRatio, simplifiedRatioText } from "../production/GenerationOptions";
import {
  applyEditInstruction,
  runPromptPipeline,
  translatePrompt,
  type LlmCallable,
  type LlmMessage,
  type PipelineEvent,
} from "./promptPipeline";
import "./PromptStudio.css";

export type PromptMode = "fikir" | "gorsel" | "birlestir" | "video" | "duzenle" | "ceviri";
export type PromptProfile = "auto" | "general" | "z_image" | "flux3" | "krea2" | "illustrious" | "minimaxh3" | "wan22";
export interface PromptResult extends JsonRecord {
  positive?: string;
  positive_tr?: string;
  negative?: string;
  caption_tr?: string;
  tags?: string[];
  sure_ms?: number;
  token?: number;
  tok_s?: number;
  uyari?: string;
  width?: number;
  height?: number;
}
export interface PromptPresetDefaults extends JsonRecord {
  model?: string;
  workflow?: string;
  steps?: number;
  cfg?: number;
  sampler?: string;
  width?: number;
  height?: number;
  max_side?: number;
  max_olcek?: boolean;
  video_model_instance?: string;
  video_profile?: string;
  video_max_side?: number;
  suresn?: number;
  fps?: number;
  image_model?: string;
  model_instance?: string;
  loras?: Array<{ id: string; weight: number }>;
}
export interface SavedPromptPreset extends JsonRecord {
  ad: string;
  prompt: string;
  negative?: string;
}
export type PromptRef = { name: string; mime: string; data: string; preview: string };
type HistoryEntry = PromptResult & { id: string; yildiz?: boolean; tarih?: string; mod?: string; metin?: string; dil?: string };
type LlmOption = { id: string; ad: string; hazir?: boolean };
type JobStatus = "queued" | "running" | "stopping" | "done" | "error" | "cancelled";
type ActiveJob = { id: string; status: JobStatus; message: string };
type LlmStatus = { canli?: boolean; saglik?: string; pid?: number; ctx?: number; ngl?: number; yukleme_ms?: number; uretim_suruyor?: boolean };
type RuntimeStatus = { llm?: LlmStatus; vram_bos_mb?: number | null; uretim_suruyor?: boolean };

export interface StudioRecord {
  id: string;
  userPrompt: string;
  en: string;
  tr: string;
  keywords: string[];
  aspect: string | null;
  negative: string;
  plan?: string;
  events: PipelineEvent[];
  error?: string;
  profile: string;
  createdAt: number;
  serverEntryId?: string;
}

interface Props {
  api: ProductionApi;
  initialPrompt?: string;
  initialNegative?: string;
  editMode?: boolean;
  onApply?: (result: PromptResult) => void;
  onQuickGenerate?: (result: PromptResult, refs: File[]) => void;
  presetDefaults?: PromptPresetDefaults;
  editContext?: string;
  onEditContextChange?: (context: string) => void;
}

const PROFILE_OPTIONS: Array<[PromptProfile, string]> = [
  ["auto", "Otomatik · üretim modelini izle"], ["general", "Genel"], ["z_image", "Z-Image"],
  ["flux3", "Flux 3 Klein"], ["krea2", "Krea 2"], ["illustrious", "Illustrious"],
  ["minimaxh3", "MiniMax H3 · video"], ["wan22", "Wan 2.2 · sessiz video"],
];

const RECORDS_KEY = "ps_pipeline_records_v1";
const EVENT_LABELS: Record<PipelineEvent["type"], string> = {
  user: "Kullanıcı isteği", plan: "Plan", gen: "İngilizce prompt", check_ok: "Sadıklık denetimi",
  check_fail: "Sadıklık eksik", fix: "Düzeltme", reset: "Bağlam sıfırlandı", translate: "Türkçe çeviri",
  edit: "Düzenleme", apply: "Uygulandı", error: "Hata",
};

function readPreference(key: string): string {
  try { return sessionStorage.getItem(key) || ""; } catch { return ""; }
}
function writePreference(key: string, value: string) {
  try { sessionStorage.setItem(key, value); } catch { /* yok say */ }
}
function loadRecords(): StudioRecord[] {
  try {
    const raw = sessionStorage.getItem(RECORDS_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter(item => item && typeof item.en === "string") : [];
  } catch { return []; }
}

export function resolvePromptProfile(profile: PromptProfile, defaults?: PromptPresetDefaults): Exclude<PromptProfile, "auto"> {
  if (profile !== "auto") return profile;
  const video = `${defaults?.workflow ?? ""} ${defaults?.video_model_instance ?? ""} ${defaults?.video_profile ?? ""}`.toLowerCase();
  if (video.includes("video") || video.includes("wan") || video.includes("minimax")) return video.includes("wan") ? "wan22" : "minimaxh3";
  const model = `${defaults?.model ?? ""} ${defaults?.image_model ?? ""} ${defaults?.model_instance ?? ""} ${defaults?.workflow ?? ""}`.toLowerCase();
  if (model.includes("flux3") || model.includes("flux 3")) return "flux3";
  if (model.includes("krea")) return "krea2";
  if (model.includes("illustrious")) return "illustrious";
  if (model.includes("zimage") || model.includes("z-image") || model.includes("z_image")) return "z_image";
  return "general";
}

function dataUrlToFile(ref: PromptRef): File {
  const binary = atob(ref.data);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return new File([bytes], ref.name, { type: ref.mime });
}

function bytesToData(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error(`${file.name} okunamadı.`));
    reader.readAsDataURL(file);
  });
}

function toJobStatus(value: unknown): JobStatus {
  if (value === "kuyrukta") return "queued";
  if (value === "calisiyor") return "running";
  if (value === "bitti") return "done";
  if (value === "hata") return "error";
  if (value === "durduruldu") return "cancelled";
  return "running";
}

export function PromptStudio({ api, initialPrompt = "", initialNegative = "", editMode = false, onApply, onQuickGenerate, presetDefaults }: Props) {
  const [profile, setProfile] = useState<PromptProfile>(() => PROFILE_OPTIONS.some(([value]) => value === readPreference("ps_prompt_profile")) ? readPreference("ps_prompt_profile") as PromptProfile : "auto");
  const [creativity, setCreativity] = useState(() => { const v = Number(readPreference("ps_creativity")); return v >= 0.2 && v <= 1.2 ? v : 0.7; });
  const [llms, setLlms] = useState<LlmOption[]>([]);
  const [runtimeStatus, setRuntimeStatus] = useState<RuntimeStatus>({});
  const [preloadJob, setPreloadJob] = useState<ActiveJob | null>(null);
  const [preloadBusy, setPreloadBusy] = useState(false);
  const [loadedModelId, setLoadedModelId] = useState<string | null>(null);
  const [llmModel, setLlmModel] = useState(() => readPreference("ps_llm_model"));
  const [draft, setDraft] = useState("");
  const [promptFocused, setPromptFocused] = useState(false);
  const [refs, setRefs] = useState<PromptRef[]>([]);
  const [library, setLibrary] = useState<Array<{ ad: string; url: string; thumb?: string }>>([]);
  const [libraryLoading, setLibraryLoading] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [refSubOpen, setRefSubOpen] = useState(false);
  const [editModeOn, setEditModeOn] = useState(editMode);
  const [planned, setPlanned] = useState(() => readPreference("ps_planned") === "true");
  const [fidelity, setFidelity] = useState(() => readPreference("ps_fidelity") !== "false");
  const [aspectMode, setAspectMode] = useState<"auto" | "preset" | "custom">(() => ["preset", "custom"].includes(readPreference("ps_aspect_mode")) ? readPreference("ps_aspect_mode") as "preset" | "custom" : "auto");
  const [aspectPreset, setAspectPreset] = useState(() => readPreference("ps_aspect_preset") || "1:1");
  const [aspectCustomW, setAspectCustomW] = useState(() => Number(readPreference("ps_aspect_custom_w")) > 0 ? Number(readPreference("ps_aspect_custom_w")) : 16);
  const [aspectCustomH, setAspectCustomH] = useState(() => Number(readPreference("ps_aspect_custom_h")) > 0 ? Number(readPreference("ps_aspect_custom_h")) : 9);
  const [busy, setBusy] = useState(false);
  const [activeMessage, setActiveMessage] = useState("");
  const cancelledRef = useRef(false);
  const currentJobRef = useRef<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [records, setRecords] = useState<StudioRecord[]>(loadRecords);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [negative, setNegative] = useState(initialNegative);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [historySearch, setHistorySearch] = useState("");
  const [historyPage, setHistoryPage] = useState(1);
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [saveName, setSaveName] = useState("");
  const [saveStatus, setSaveStatus] = useState("");
  const [presets, setPresets] = useState<SavedPromptPreset[]>([]);
  const [presetsLoading, setPresetsLoading] = useState(false);
  const [presetError, setPresetError] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [eventsOpen, setEventsOpen] = useState(false);
  const [imagesOpen, setImagesOpen] = useState(false);
  const [recordImages, setRecordImages] = useState<Array<{ url: string; thumb?: string; prompt?: string }>>([]);
  const [imagesLoading, setImagesLoading] = useState(false);
  const [fullscreenImage, setFullscreenImage] = useState("");

  const selected = records.find(record => record.id === selectedId) ?? null;
  useEffect(() => { if (!selectedId && records.length) setSelectedId(records[0].id); }, [records, selectedId]);
  useEffect(() => { if (selected) setNegative(selected.negative || ""); }, [selectedId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setNegative(initialNegative); }, [initialNegative]);
  useEffect(() => { setEditModeOn(editMode); }, [editMode]);

  useEffect(() => {
    writePreference("ps_prompt_profile", profile);
    writePreference("ps_planned", String(planned));
    writePreference("ps_fidelity", String(fidelity));
    writePreference("ps_aspect_mode", aspectMode);
    writePreference("ps_aspect_preset", aspectPreset);
    writePreference("ps_aspect_custom_w", String(aspectCustomW));
    writePreference("ps_aspect_custom_h", String(aspectCustomH));
    if (llmModel) writePreference("ps_llm_model", llmModel);
  }, [profile, planned, fidelity, aspectMode, aspectPreset, aspectCustomW, aspectCustomH, llmModel]);

  const persistRecords = useCallback((next: StudioRecord[]) => {
    setRecords(next);
    try { sessionStorage.setItem(RECORDS_KEY, JSON.stringify(next.slice(0, 50))); } catch { /* yok say */ }
  }, []);

  const refreshModelStatus = useCallback(async () => {
    const data = await api.get<JsonRecord>("/api/durum");
    const models = Array.isArray(data.llm_models) ? data.llm_models as LlmOption[] : [];
    setRuntimeStatus({ llm: data.llm as LlmStatus | undefined, vram_bos_mb: typeof data.vram_bos_mb === "number" ? data.vram_bos_mb : null, uretim_suruyor: data.uretim_suruyor === true });
    setLlms(models);
    setLlmModel((current) => models.some((item) => item.id === current) ? current : models.find((item) => item.hazir)?.id || models[0]?.id || "");
  }, [api]);

  useEffect(() => {
    let alive = true;
    refreshModelStatus().catch((reason: unknown) => { if (alive) setError(reason instanceof Error ? reason.message : "LLM modelleri yüklenemedi."); });
    return () => { alive = false; };
  }, [refreshModelStatus]);

  const loadPresets = async () => {
    setPresetsLoading(true); setPresetError("");
    try {
      const data = await api.get<JsonRecord>("/api/promptlar");
      setPresets(Array.isArray(data.promptlar) ? data.promptlar as SavedPromptPreset[] : []);
    } catch (reason) { setPresetError(reason instanceof Error ? reason.message : "Kayıtlı promptlar yüklenemedi."); }
    finally { setPresetsLoading(false); }
  };

  const loadHistory = async (query = historySearch) => {
    setHistoryLoading(true);
    try {
      const data = await api.get<JsonRecord>(`/api/prompt-gecmisi?limit=200&q=${encodeURIComponent(query)}`);
      setHistory(Array.isArray(data.kayitlar) ? data.kayitlar as HistoryEntry[] : []);
      setError("");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Prompt geçmişi yüklenemedi."); }
    finally { setHistoryLoading(false); }
  };

  useEffect(() => { void loadHistory(""); void loadPresets(); }, [api]); // eslint-disable-line react-hooks/exhaustive-deps

  // ----- LLM ön-hazırlık durumu (korundu) -----
  useEffect(() => {
    if (!preloadJob || !["queued", "running", "stopping"].includes(preloadJob.status)) return;
    let alive = true; let timer: number | undefined;
    const poll = async () => {
      try {
        const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(preloadJob.id)}`);
        if (!alive) return;
        const state = toJobStatus(data.durum);
        const progress = data.ilerleme && typeof data.ilerleme === "object" ? data.ilerleme as JsonRecord : {};
        if (state === "done" || state === "error" || state === "cancelled") {
          setStatus(state === "done" ? "LLM modeli hazır." : state === "cancelled" ? "Model hazırlama durduruldu." : String(data.hata ?? "Model hazırlanamadı."));
          setPreloadJob(null);
          if (state === "done") await refreshModelStatus();
          return;
        }
        setPreloadJob(job => job?.id === preloadJob.id ? { ...job, status: state, message: String(progress.calisan ?? "LLM modeli hazırlanıyor") } : job);
      } catch (reason) {
        if (alive) setError(reason instanceof Error ? reason.message : "Model hazırlama durumu okunamadı.");
      } finally { if (alive) timer = window.setTimeout(() => void poll(), 850); }
    };
    void poll();
    return () => { alive = false; if (timer) window.clearTimeout(timer); };
  }, [api, preloadJob?.id, preloadJob?.status, refreshModelStatus]);

  const prepareModel = async (): Promise<string | null> => {
    setPreloadBusy(true); setError("");
    try {
      const queued = await api.post<JsonRecord>("/api/llm/hazirla", { llm_model: llmModel || undefined });
      if (typeof queued.is_id !== "string") throw new Error(String(queued.hata ?? "Model hazırlama işi başlatılamadı."));
      setPreloadJob({ id: queued.is_id, status: "queued", message: "Model hazırlama kuyruğunda" });
      return queued.is_id;
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Model hazırlama başlatılamadı."); return null; }
    finally { setPreloadBusy(false); }
  };

  const modelLoaded = runtimeStatus.llm?.saglik === "ok" && (!loadedModelId || loadedModelId === llmModel);

  // Seçili model yüklü değilse yükler ve bitmesini bekler (prompt gönderimi de aynı yolu kullanır).
  const ensureModelLoaded = async () => {
    if (modelLoaded) return;
    setStatus("Model yükleniyor…");
    const target = llmModel;
    const jobId = preloadJob?.id ?? await prepareModel();
    if (!jobId) throw new Error("Model hazırlama başlatılamadı.");
    for (let attempt = 0; attempt < 280; attempt++) {
      if (cancelledRef.current) throw new Error("iptal edildi");
      await new Promise(resolve => window.setTimeout(resolve, 850));
      const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(jobId)}`);
      const state = toJobStatus(data.durum);
      if (state === "done") { setLoadedModelId(target || null); await refreshModelStatus(); return; }
      if (state === "error" || state === "cancelled") throw new Error(state === "cancelled" ? "Model hazırlama durduruldu." : String(data.hata ?? "Model hazırlanamadı."));
    }
    throw new Error("Model yükleme zaman aşımına uğradı.");
  };

  const cancelPreload = async () => {
    if (!preloadJob) return;
    setPreloadJob({ ...preloadJob, status: "stopping", message: "Durdurma isteği gönderiliyor…" });
    try { await api.post("/api/is/iptal", { is_id: preloadJob.id }); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Model hazırlama durdurulamadı."); }
  };

  // ----- LLM çağrısı: /api/sohbet kuyruğu (sohbetle aynı hat, aynı düşünme davranışı) -----
  const makeLlm = useCallback((refsSnapshot: PromptRef[]): LlmCallable => async (messages: LlmMessage[]) => {
    if (cancelledRef.current) throw new Error("iptal edildi");
    const payloadMessages = messages.map((message, index) => {
      const isLastUser = index === messages.length - 1 && message.role === "user";
      if (isLastUser && refsSnapshot.length) {
        return { role: message.role, content: [{ type: "text", text: message.content }, ...refsSnapshot.map(ref => ({ type: "image_url", image_url: { url: `data:${ref.mime};base64,${ref.data}` } }))] };
      }
      return message;
    });
    const queued = await api.post<JsonRecord>("/api/sohbet", {
      mesajlar: payloadMessages,
      yaraticilik: creativity,
      llm_model: llmModel || undefined,
    });
    if (typeof queued.is_id !== "string") throw new Error(String(queued.hata ?? "LLM işi başlatılamadı."));
    const jobId = queued.is_id;
    currentJobRef.current = jobId;
    try {
      for (;;) {
        if (cancelledRef.current) throw new Error("iptal edildi");
        const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(jobId)}`);
        const state = toJobStatus(data.durum);
        const progress = data.ilerleme && typeof data.ilerleme === "object" ? data.ilerleme as JsonRecord : {};
        setActiveMessage(String(progress.calisan ?? (state === "queued" ? "LLM kuyruğunda" : "Model yanıt veriyor")));
        if (state === "done") {
          const sonuc = (data.sonuc && typeof data.sonuc === "object" ? data.sonuc : {}) as JsonRecord;
          return String(sonuc.yanit ?? sonuc.parca ?? "");
        }
        if (state === "cancelled") throw new Error("iptal edildi");
        if (state === "error") throw new Error(String(data.hata ?? "Model yanıtı alınamadı."));
        await new Promise(resolve => window.setTimeout(resolve, 850));
      }
    } finally {
      if (currentJobRef.current === jobId) { currentJobRef.current = null; }
    }
  }, [api, creativity, llmModel]);

  const stopBusy = async () => {
    cancelledRef.current = true;
    const id = currentJobRef.current;
    if (id) { try { await api.post("/api/is/iptal", { is_id: id }); } catch { /* yok say */ } }
    setStatus("Durdurma isteniyor…");
  };

  const resolvedProfile = resolvePromptProfile(profile, presetDefaults);

  const effectiveAspectText = (pipelineAspect: string | null): string | null => {
    if (aspectMode === "preset") return aspectPreset;
    if (aspectMode === "custom") return simplifiedRatioText(aspectCustomW, aspectCustomH) || null;
    return pipelineAspect;
  };

  const recordDims = (record: StudioRecord) => {
    const parsed = record.aspect ? parseAspectRatio(record.aspect) : null;
    if (!parsed) return undefined;
    const dims = roundedDimsForRatio(parsed.w, parsed.h, 1024, 1024);
    return { width: dims.width, height: dims.height };
  };

  // Üretilen prompt sunucu geçmişine de yazılır; böylece başka cihazda/tarayıcıda da görünür.
  const saveServerHistory = (record: StudioRecord) => {
    void api.post("/api/prompt-gecmisi/kaydet", {
      mod: "fikir", metin: record.userPrompt, positive: record.en, positive_tr: record.tr || undefined,
      negative: record.negative || undefined, tags: record.keywords, model_prompt_profile: record.profile,
    }).catch(() => undefined);
  };

  const submit = async () => {
    const text = draft.trim();
    if (!text || busy) return;
    setBusy(true); setError(""); setStatus(""); cancelledRef.current = false;
    const refsSnapshot = [...refs];
    const llm = makeLlm(refsSnapshot);
    try {
      await ensureModelLoaded();
      if (editModeOn) {
        const base = selected?.en || initialPrompt;
        if (!base.trim()) throw new Error("Düzenlenecek prompt yok. Önce bir prompt üret ya da üretim alanından prompt aç.");
        const edited = await applyEditInstruction(llm, base, text);
        const translated = await translatePrompt(llm, edited.en, text);
        const nowTs = Date.now();
        const updated: StudioRecord = selected && selected.en === base
          ? { ...selected, en: edited.en, tr: translated.tr, keywords: translated.keywords.length ? translated.keywords : selected.keywords, aspect: translated.aspect ?? selected.aspect, events: [...selected.events, ...edited.events, { type: "translate", text: translated.tr, at: nowTs }] }
          : { id: `rec-${nowTs}`, userPrompt: text, en: edited.en, tr: translated.tr, keywords: translated.keywords, aspect: translated.aspect, negative, events: [{ type: "user", text: `(düzenleme) ${text}`, at: nowTs }, ...edited.events], profile: resolvedProfile, createdAt: nowTs };
        persistRecords([updated, ...records.filter(item => item.id !== updated.id)].slice(0, 50));
        saveServerHistory(updated);
        setSelectedId(updated.id);
        setStatus(edited.errors.length ? "Düzenleme kısmen uygulandı; ayrıntılar geçmişte." : "Prompt düzenlendi.");
      } else {
        const out = await runPromptPipeline(llm, text, {
          plan: planned,
          fidelity,
          profileHint: resolvedProfile === "general" ? undefined : resolvedProfile,
        });
        const record: StudioRecord = {
          id: `rec-${Date.now()}`,
          userPrompt: text,
          en: out.en,
          tr: out.tr,
          keywords: out.keywords,
          aspect: effectiveAspectText(out.aspect),
          negative,
          plan: out.plan,
          events: out.events,
          error: out.error,
          profile: resolvedProfile,
          createdAt: Date.now(),
        };
        persistRecords([record, ...records].slice(0, 50));
        saveServerHistory(record);
        setSelectedId(record.id);
        setStatus(out.error ? out.error : "Prompt hazır.");
        void loadHistory("");
      }
      setDraft("");
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "Prompt üretilemedi.";
      if (message.includes("iptal")) setStatus("İstek durduruldu.");
      else setError(message);
    } finally {
      setBusy(false);
      setActiveMessage("");
    }
  };

  // ----- referanslar -----
  const addRefFile = async (file: File) => {
    setError("");
    try {
      const dataUrl = await bytesToData(file);
      const [header, data] = dataUrl.split(",", 2);
      const mime = /data:([^;]+)/.exec(header)?.[1] || file.type || "image/jpeg";
      setRefs(current => [...current.slice(-1), { name: file.name, mime, data, preview: dataUrl }].slice(-2));
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Görsel eklenemedi."); }
  };

  const removeRef = (index: number) => setRefs(current => current.filter((_, i) => i !== index));

  const openLibrary = async () => {
    setLibraryOpen(true);
    setToolsOpen(false);
    setLibraryLoading(true);
    setError("");
    try {
      const data = await api.get<JsonRecord>("/api/kutuphane");
      setLibrary(Array.isArray(data.fotograflar) ? data.fotograflar as Array<{ ad: string; url: string; thumb?: string }> : []);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane yüklenemedi."); }
    finally { setLibraryLoading(false); }
  };

  const addLibraryImage = async (image: { ad: string; url: string }) => {
    try {
      const response = await fetch(image.url, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error("Kütüphane görseli yüklenemedi.");
      const blob = await response.blob();
      await addRefFile(new File([blob], image.ad, { type: blob.type || "image/jpeg" }));
      setLibraryOpen(false);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane görseli yüklenemedi."); }
  };

  const onPaste = (event: ClipboardEvent<HTMLElement>) => {
    const file = Array.from(event.clipboardData.files ?? []).find(item => item.type.startsWith("image/"))
      ?? Array.from(event.clipboardData.items).map(item => item.getAsFile()).find(item => !!item && item.type.startsWith("image/"));
    if (!file) return;
    event.preventDefault();
    void addRefFile(file);
  };

  // ----- kayıt işlemleri -----
  const toPromptResult = (record: StudioRecord): PromptResult => {
    const dims = recordDims(record);
    return {
      positive: record.en,
      positive_tr: record.tr,
      negative: record.negative,
      tags: record.keywords,
      ...(dims ?? {}),
      ...(record.aspect ? { aspect: record.aspect } : {}),
    };
  };

  const applyRecord = (record: StudioRecord) => {
    onApply?.(toPromptResult(record));
    setStatus("Prompt üretim alanına aktarıldı.");
  };

  const quickGenerateRecord = (record: StudioRecord) => {
    if (!onQuickGenerate) { applyRecord(record); return; }
    onQuickGenerate(toPromptResult(record), refs.map(dataUrlToFile));
    setStatus("Prompt ve referanslar üretime gönderildi.");
  };

  const copyRecord = async (record: StudioRecord) => {
    try {
      await navigator.clipboard.writeText(`EN: ${record.en}\nTR: ${record.tr}\nKEYWORDS: ${record.keywords.join(", ")}${record.negative ? `\nNEGATIVE: ${record.negative}` : ""}`);
      setStatus("Prompt panoya kopyalandı.");
    } catch { setError("Panoya kopyalama izni verilmedi."); }
  };

  const savePreset = async () => {
    const record = selected;
    if (!record?.en || !saveName.trim()) { setSaveStatus("Önce bir ad yaz."); return; }
    try {
      const defaults = presetDefaults === undefined
        ? { model: "z_image", workflow: "otomatik", steps: 9, cfg: 1, sampler: "euler", width: 1024, height: 1024, max_side: 1536 }
        : presetDefaults;
      const dims = recordDims(record);
      await api.post("/api/promptlar", { ad: saveName.trim(), prompt: record.en, negative: record.negative, ...defaults, ...(dims ?? {}) });
      setSaveName("");
      setSaveStatus("Prompt kayıtlarına eklendi.");
      await loadPresets();
    } catch (reason) { setSaveStatus(reason instanceof Error ? reason.message : "Prompt kaydedilemedi."); }
  };

  const applyPreset = (preset: SavedPromptPreset) => {
    const savedPrompt = String(preset.prompt ?? "");
    const savedNegative = String(preset.negative ?? "");
    const record: StudioRecord = {
      id: `preset-${preset.ad}`, userPrompt: preset.ad, en: savedPrompt, tr: "", keywords: [],
      aspect: preset.width && preset.height ? simplifiedRatioText(Number(preset.width), Number(preset.height)) : null,
      negative: savedNegative, events: [{ type: "apply", text: "Kayıtlı hazır prompt uygulandı", at: Date.now() }],
      profile: String(preset.model ?? "general"), createdAt: Date.now(),
    };
    persistRecords([record, ...records.filter(item => item.id !== record.id)].slice(0, 50));
    setSelectedId(record.id);
    onApply?.({ ...preset, positive: savedPrompt, negative: savedNegative });
    setStatus(`“${preset.ad}” kaydı üretim alanına uygulandı.`);
  };

  const deletePreset = async (preset: SavedPromptPreset) => {
    try {
      await api.post("/api/promptlar/sil", { ad: preset.ad });
      setPresets(current => current.filter(item => item.ad !== preset.ad));
      setStatus(`“${preset.ad}” kaydı silindi.`);
    } catch (reason) { setPresetError(reason instanceof Error ? reason.message : "Kayıt silinemedi."); }
  };

  const toggleFavorite = async (entry: HistoryEntry) => {
    try {
      await api.post("/api/prompt-gecmisi/yildiz", { id: entry.id, yildiz: !entry.yildiz });
      setHistoryPage(1);
      await loadHistory();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Yıldız değiştirilemedi."); }
  };

  const deleteHistory = async (entry: HistoryEntry) => {
    if (!window.confirm("Bu prompt kaydı silinsin mi?")) return;
    try {
      await api.post("/api/prompt-gecmisi/sil", { id: entry.id });
      setHistory(current => current.filter(item => item.id !== entry.id));
      setStatus("Prompt geçmişinden silindi.");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kayıt silinemedi."); }
  };

  const clearHistory = async () => {
    if (!window.confirm("Tüm prompt geçmişi silinsin mi?")) return;
    try {
      await api.post("/api/prompt-gecmisi/temizle", {});
      setHistory([]);
      setHistoryPage(1);
      setStatus("Prompt geçmişi temizlendi.");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Geçmiş temizlenemedi."); }
  };

  const selectServerEntry = (entry: HistoryEntry) => {
    const record: StudioRecord = {
      id: `srv-${entry.id}`,
      userPrompt: String(entry.metin ?? ""),
      en: String(entry.positive ?? ""),
      tr: String(entry.positive_tr ?? entry.caption_tr ?? ""),
      keywords: Array.isArray(entry.tags) ? entry.tags : [],
      aspect: null,
      negative: String(entry.negative ?? ""),
      events: [
        ...(entry.metin ? [{ type: "user" as const, text: String(entry.metin), at: 0 }] : []),
        ...(entry.positive ? [{ type: "gen" as const, text: String(entry.positive), at: 0 }] : []),
        ...(entry.positive_tr ? [{ type: "translate" as const, text: String(entry.positive_tr), at: 0 }] : []),
      ],
      profile: String(entry.model_prompt_profile ?? "general"),
      createdAt: entry.tarih ? Date.parse(String(entry.tarih)) || Date.now() : Date.now(),
      serverEntryId: entry.id,
    };
    setRecords(current => current.some(item => item.id === record.id) ? current : [record, ...current].slice(0, 50));
    setSelectedId(record.id);
    setHistoryOpen(false);
  };

  const openRecordImages = async (record: StudioRecord) => {
    setImagesOpen(true);
    setImagesLoading(true);
    try {
      const queries = [...new Set([record.en, record.tr, record.userPrompt].filter(Boolean))];
      const byUrl = new Map<string, { url: string; thumb?: string; prompt?: string }>();
      for (const q of queries) {
        const data = await api.get<JsonRecord>(`/api/gecmis?sayfa=1&adet=60&q=${encodeURIComponent(q)}`);
        const items = Array.isArray(data.kayitlar) ? data.kayitlar as Array<{ url?: string; thumb?: string; prompt?: string }> : [];
        for (const item of items) {
          if (!item.url) continue;
          const promptText = String(item.prompt ?? "");
          if (promptText && ![record.en, record.tr, record.userPrompt].some(text => text && promptText === text)) continue;
          byUrl.set(item.url, { url: item.url, thumb: item.thumb, prompt: promptText });
        }
      }
      setRecordImages([...byUrl.values()]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Görseller yüklenemedi."); }
    finally { setImagesLoading(false); }
  };

  const [historyOpen, setHistoryOpen] = useState(false);
  const active = useWorkspaceActive("studio");
  useOverlayScrollLock(historyOpen && active, "(max-width: 540px)");
  const swipeHistory = useSwipeToClose(() => setHistoryOpen(false));

  const localFiltered = records.filter(record => {
    if (favoritesOnly) return false;
    if (!historySearch.trim()) return true;
    const q = historySearch.toLowerCase();
    return [record.en, record.tr, record.userPrompt, record.keywords.join(" ")].some(text => text.toLowerCase().includes(q));
  });
  const serverFiltered = history.filter(item => !favoritesOnly || item.yildiz);
  const historyPerPage = 12;
  const historyPageCount = Math.max(1, Math.ceil(serverFiltered.length / historyPerPage));
  const visibleServer = serverFiltered.slice((Math.min(historyPage, historyPageCount) - 1) * historyPerPage, Math.min(historyPage, historyPageCount) * historyPerPage);
  useEffect(() => { if (historyPage > historyPageCount) setHistoryPage(historyPageCount); }, [historyPage, historyPageCount]);

  const previewUrls = refs.map(ref => ref.preview);
  const statusText = error || (busy ? activeMessage || "Prompt hazırlanıyor" : status);

  return <section className="prompt-studio" aria-label="Prompt stüdyosu">
    <WorkspaceHeader section="studio">
      <button type="button" className="prompt-icon-btn" aria-label="Geçmiş" title="Geçmiş" onClick={() => setHistoryOpen(true)}><History size={16}/></button>
      <select className="prompt-studio__llm-select" aria-label="Prompt LLM modeli" value={llmModel} onChange={event => setLlmModel(event.target.value)}>{!llms.length && <option value="">Model bilgisi yükleniyor</option>}{llms.map(item => <option key={item.id} value={item.id}>{item.ad}{item.hazir ? "" : " · kurulu değil"}</option>)}</select>
      <button type="button" className={`prompt-model-toggle${modelLoaded ? " is-loaded" : ""}`}
        aria-label={modelLoaded ? "Model yüklü" : preloadJob ? "Model yüklemesini durdur" : "Modeli yükle"}
        title={modelLoaded ? "Model yüklü" : preloadJob ? "Model yüklemesini durdur" : "Seçili modeli yükle"}
        disabled={!llmModel || (preloadBusy && !preloadJob) || runtimeStatus.uretim_suruyor === true}
        onClick={() => void (preloadJob ? cancelPreload() : modelLoaded ? refreshModelStatus().catch(() => undefined) : prepareModel())}>
        {preloadJob || preloadBusy ? <LoaderCircle size={16} className="prompt-spinner"/> : modelLoaded ? <Check size={16}/> : <Download size={16}/>}
      </button>
    </WorkspaceHeader>

    <div className="prompt-studio__layout">
      <main className="prompt-studio__editor">
        <section className="studio-record" aria-label="Seçili prompt">
          {selected ? <>
            {selected.error && <p className="prompt-error" role="alert">{selected.error}</p>}
            <div className="studio-record__block"><span>Prompt (EN)</span><p lang="en">{selected.en}</p></div>
            {!!selected.tr && <div className="studio-record__block"><span>Prompt (TR)</span><p>{selected.tr}</p></div>}
            {!!selected.keywords.length && <div className="prompt-tags">{selected.keywords.map(tag => <span key={tag}>{tag}</span>)}</div>}
            <p className="studio-record__meta">{[selected.aspect ? `Oran ${selected.aspect}` : "", selected.profile, new Date(selected.createdAt).toLocaleString("tr-TR")].filter(Boolean).join(" · ")}</p>
            {!!selected.plan && <details className="prompt-details"><summary>Üretim planı</summary><p>{selected.plan}</p></details>}
            <label className="prompt-field prompt-field--wide">Negatif prompt<textarea rows={2} value={negative} onChange={event => setNegative(event.target.value)} placeholder="İsteğe bağlı"/></label>
            <div className="prompt-actions">
              <button className="prompt-primary" type="button" onClick={() => quickGenerateRecord(selected)}>✳ Üret</button>
              <button className="prompt-secondary" type="button" onClick={() => applyRecord(selected)}><Check size={15}/> Üretime aktar</button>
              <button className="prompt-secondary" type="button" onClick={() => void copyRecord(selected)}><Copy size={14}/> Kopyala</button>
              <button className="prompt-secondary" type="button" onClick={() => setEventsOpen(true)}><History size={14}/> Düzenleme geçmişi</button>
              <button className="prompt-secondary" type="button" onClick={() => void openRecordImages(selected)}><Images size={14}/> Görselleri</button>
            </div>
            <div className="prompt-save"><input value={saveName} onChange={event => setSaveName(event.target.value)} placeholder="Prompt kayıt adı" aria-label="Prompt kayıt adı"/><button className="prompt-secondary" type="button" onClick={() => void savePreset()}>Kaydet</button>{saveStatus && <span role="status">{saveStatus}</span>}</div>
          </> : <div className="studio-empty"><p className="eyebrow">PROMPT STÜDYOSU</p><h2>Yeni prompt hazırla</h2><p>İsteğini yaz; İngilizce prompt, Türkçesi, anahtar kelimeler ve önerilen oran üretilsin.</p></div>}
        </section>

        <section className={`composer studio-composer${promptFocused ? " composer--prompt-focused" : ""}`} aria-label="Prompt üretim kutusu" onPaste={onPaste}>
          {refs.length > 0 && <div className="production-references" aria-label="Referans görselleri">{refs.map((ref, index) => <div className="production-reference has-file" key={`${ref.name}-${index}`}><img src={previewUrls[index]} alt={`${index + 1}. referans önizlemesi`}/><span className="production-reference__num">{index + 1}</span><button type="button" className="production-reference__remove" aria-label={`${index + 1}. referansı kaldır`} disabled={busy} onClick={() => removeRef(index)}><X size={11}/></button></div>)}</div>}
          <div className="composer__bar">
            <div className="composer-tools-stack">
              {toolsOpen && <div className="composer-tools-column">
                <button type="button" className={`pill-btn${editModeOn ? " is-active" : ""}`} aria-label="Prompt düzenleme modu" title="Prompt düzenleme modu" aria-pressed={editModeOn} onMouseDown={event => event.preventDefault()} onClick={() => setEditModeOn(value => !value)}><PenLine size={16}/></button>
                <button type="button" className="pill-btn" aria-label="Üretim ayarları" title="Üretim ayarları" onMouseDown={event => event.preventDefault()} onClick={() => { setToolsOpen(false); setSettingsOpen(true); }}><SlidersHorizontal size={16}/></button>
                <div className="composer-menu-wrap">
                  <button type="button" className="pill-btn" aria-label="Referans ekle" title="Referans ekle" aria-expanded={refSubOpen} onMouseDown={event => event.preventDefault()} onClick={() => setRefSubOpen(value => !value)}>+</button>
                  {refSubOpen && <div className="studio-popover">
                    <button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setRefSubOpen(false); fileInputRef.current?.click(); }}><ImageIcon size={15}/> Fotoğraf seç</button>
                    <button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setRefSubOpen(false); void openLibrary(); }}><Images size={15}/> Kütüphaneden seç</button>
                  </div>}
                </div>
              </div>}
              <button type="button" className="pill-btn composer-tools-toggle" aria-label="Ek seçenekler" title="Ek seçenekler" aria-expanded={toolsOpen} onMouseDown={event => event.preventDefault()} onClick={() => { setToolsOpen(value => !value); setRefSubOpen(false); }}>⋯</button>
            </div>
            <label className="sr-only" htmlFor="studio-prompt">Prompt isteği</label>
            <textarea id="studio-prompt" value={draft} onChange={event => setDraft(event.target.value)} onFocus={() => setPromptFocused(true)} onBlur={() => setPromptFocused(false)} onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void submit(); } }} rows={promptFocused ? 4 : 1} placeholder={editModeOn ? "Promptu nasıl değiştireyim? (örn. ikinci cümleyi sil, rengi değiştir…)" : "Ne üretmek istiyorsun?"} />
            <input ref={fileInputRef} className="composer-file-input" type="file" accept="image/jpeg,image/png,image/webp" aria-label="Referans fotoğrafı seç" onChange={event => { const file = event.target.files?.[0]; if (file) void addRefFile(file); event.currentTarget.value = ""; }}/>
            <div className="composer-actions-stack">
              <button type="button" className="send-button composer-send" onMouseDown={event => event.preventDefault()} onClick={() => void submit()} disabled={!draft.trim()} aria-label={editModeOn ? "Düzenlemeyi uygula" : "Prompt üret"}><ArrowUp size={16}/></button>
              <button type="button" className="send-button send-button--stop composer-stop" onMouseDown={event => event.preventDefault()} onClick={() => void stopBusy()} disabled={!busy} aria-label="Durdur"><Square size={13} fill="currentColor"/></button>
            </div>
          </div>
          {(error || statusText) && <div className={`composer__status${error ? " is-error" : ""}`} role={error ? "alert" : "status"}><span className={busy ? "is-active" : ""}/><span className="composer__status-text">{statusText}</span></div>}
        </section>
      </main>

      <aside {...swipeHistory} className={`prompt-history${historyOpen ? " prompt-history--open" : ""}`} aria-label="Kayıtlar ve prompt geçmişi" aria-hidden={!historyOpen} inert={!historyOpen}>
        <div className="prompt-history-toolbar"><button type="button" className="prompt-icon-btn" onClick={() => setHistoryOpen(false)} aria-label="Geçmişi kapat"><X size={17}/></button><input className="prompt-history__search" value={historySearch} onChange={event => { setHistorySearch(event.target.value); setHistoryPage(1); void loadHistory(event.target.value); }} placeholder="Prompt ara…" aria-label="Prompt geçmişinde ara"/><button type="button" className="prompt-icon-btn" aria-label="Yalnızca favoriler" aria-pressed={favoritesOnly} onClick={() => { setFavoritesOnly(value => !value); setHistoryPage(1); }}>{favoritesOnly ? "★" : "☆"}</button><button type="button" className="prompt-icon-btn" aria-label="Tüm geçmişi sil" onClick={() => void clearHistory()}>×</button></div>

        <section className="prompt-saved-presets" aria-label="Kayıtlı promptlar">
          <div className="prompt-history__head"><div><p className="eyebrow">KAYITLAR</p><h2>Hazır promptlar</h2></div><button className="prompt-icon-btn" onClick={() => void loadPresets()} aria-label="Kayıtlı promptları yenile" disabled={presetsLoading}><LoaderCircle size={14} className={presetsLoading ? "prompt-spinner" : ""}/></button></div>
          {presetError && <p className="prompt-error" role="alert">{presetError}</p>}
          {presetsLoading && <p className="prompt-history__empty">Kayıtlar yükleniyor…</p>}
          {!presetsLoading && !presets.length && !presetError && <p className="prompt-history__empty">Henüz kayıtlı prompt yok.</p>}
          <div className="prompt-saved-presets__list">{presets.map(preset => <article className="prompt-saved-preset" key={preset.ad}>
            <div><b>{preset.ad}</b><p>{preset.prompt}</p><small>{[preset.model, preset.workflow, preset.steps ? `${preset.steps} adım` : "", preset.width && preset.height ? `${preset.width} × ${preset.height}` : ""].filter(Boolean).join(" · ")}</small></div>
            <button className="prompt-history-item__apply" onClick={() => applyPreset(preset)}>Uygula</button>
            <button className="prompt-icon-btn prompt-saved-preset__delete" onClick={() => void deletePreset(preset)} aria-label={`${preset.ad} kaydını sil`}>×</button>
          </article>)}</div>
        </section>

        <div className="prompt-history__head"><div><p className="eyebrow">GEÇMİŞ</p><h2>Son promptlar</h2></div><button className="prompt-icon-btn" onClick={() => void loadHistory()} aria-label="Prompt geçmişini yenile" disabled={historyLoading}><LoaderCircle size={14} className={historyLoading ? "prompt-spinner" : ""}/></button></div>
        <div className="prompt-history__list" aria-live="polite">
          {historyLoading && <p className="prompt-history__empty">Geçmiş yükleniyor…</p>}
          {!historyLoading && localFiltered.length === 0 && serverFiltered.length === 0 && <p className="prompt-history__empty">{favoritesOnly ? "Favori prompt yok." : "Henüz prompt kaydı yok."}</p>}
          {localFiltered.map(record => <article className="prompt-history-item" key={record.id}>
            <button type="button" className="prompt-history-item__open" onClick={() => { setSelectedId(record.id); setHistoryOpen(false); }}>{record.keywords.length ? record.keywords.join(" · ") : record.tr || record.en}</button>
            <p className="prompt-history-item__sub">{record.userPrompt}</p>
          </article>)}
          {visibleServer.map(entry => <article className="prompt-history-item" key={entry.id}>
            <div className="prompt-history-item__meta"><span>{entry.tarih?.replace("T", " ") ?? entry.mod ?? "Prompt"}</span><div><button className="prompt-icon-btn" onClick={() => void toggleFavorite(entry)} aria-label={entry.yildiz ? "Favoriden çıkar" : "Favoriye ekle"}>{entry.yildiz ? "★" : "☆"}</button><button className="prompt-icon-btn" onClick={() => void deleteHistory(entry)} aria-label="Geçmiş kaydını sil">×</button></div></div>
            <button type="button" className="prompt-history-item__open" onClick={() => selectServerEntry(entry)}>{entry.tags?.length ? entry.tags.join(" · ") : entry.caption_tr || entry.positive || entry.metin || "Prompt"}</button>
            <button className="prompt-history-item__apply" onClick={() => { selectServerEntry(entry); }}>Aç</button>
          </article>)}
        </div>
        {historyPageCount > 1 && <nav className="prompt-history__pages" aria-label="Prompt geçmişi sayfaları"><button className="prompt-secondary" type="button" aria-label="Önceki prompt geçmişi sayfası" disabled={historyPage <= 1} onClick={() => setHistoryPage((page) => Math.max(1, page - 1))}>‹</button><span>{Math.min(historyPage, historyPageCount)} / {historyPageCount}</span><button className="prompt-secondary" type="button" aria-label="Sonraki prompt geçmişi sayfası" disabled={historyPage >= historyPageCount} onClick={() => setHistoryPage((page) => Math.min(historyPageCount, page + 1))}>›</button></nav>}
      </aside>
    </div>

    <BottomSheet open={settingsOpen} onClose={() => setSettingsOpen(false)} title="Üretim ayarları" ariaLabel="Prompt üretim ayarları">
      <div className="studio-settings">
        <label className="studio-toggle"><input type="checkbox" checked={planned} onChange={event => setPlanned(event.target.checked)}/><span><b>Planlı üretim</b><small>Üretimden önce genel hatları planlar, sonra uygular.</small></span></label>
        <label className="studio-toggle"><input type="checkbox" checked={fidelity} onChange={event => setFidelity(event.target.checked)}/><span><b>Çok aşamalı sadıklık denetimi</b><small>Bağımsız denetçi temel öğelerin eksiksiz olduğunu kontrol eder; eksikse düzeltme ister, iki kez başarısızsa bağlamı sıfırlayıp baştan dener.</small></span></label>
        <label className="studio-field">Görsel oranı<select value={aspectMode} onChange={event => setAspectMode(event.target.value as typeof aspectMode)}><option value="auto">Otomatik · model seçer</option><option value="preset">Hazır oranlar</option><option value="custom">Özel oran</option></select></label>
        {aspectMode === "preset" && <label className="studio-field">Oran<select value={aspectPreset} onChange={event => setAspectPreset(event.target.value)}>{ASPECT_PRESETS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}
        {aspectMode === "custom" && <div className="studio-settings__grid">
          <label className="studio-field">Genişlik<input type="number" min="1" max="8192" value={aspectCustomW} onChange={event => setAspectCustomW(Number(event.target.value))}/></label>
          <label className="studio-field">Yükseklik<input type="number" min="1" max="8192" value={aspectCustomH} onChange={event => setAspectCustomH(Number(event.target.value))}/></label>
          <p className="studio-settings__note">Hesaplanan oran: {simplifiedRatioText(aspectCustomW, aspectCustomH) || "—"}</p>
        </div>}
        <label className="studio-field">Sistem promptu (profil)<select value={profile} onChange={event => setProfile(event.target.value as PromptProfile)}>{PROFILE_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <p className="prompt-helper">Otomatik seçim: {PROFILE_OPTIONS.find(([value]) => value === resolvePromptProfile(profile, presetDefaults))?.[1]}</p>
        <label className="studio-field">Yaratıcılık · {creativity.toFixed(1)}<input type="range" min="0.2" max="1.2" step="0.1" value={creativity} onChange={event => setCreativity(Number(event.target.value))}/></label>
      </div>
    </BottomSheet>

    <BottomSheet open={libraryOpen} onClose={() => setLibraryOpen(false)} title="Kütüphaneden referans seç" ariaLabel="Kütüphaneden referans görseli seç">
      {libraryLoading ? <p className="studio-sheet-empty">Görseller yükleniyor…</p> : library.length ? <div className="studio-library-grid">{library.map(image => <button type="button" key={image.ad} onClick={() => void addLibraryImage(image)}><img src={image.thumb || image.url} alt=""/><span>{image.ad}</span></button>)}</div> : <p className="studio-sheet-empty">Kütüphanede görsel yok.</p>}
    </BottomSheet>

    <BottomSheet open={eventsOpen} onClose={() => setEventsOpen(false)} title="Düzenleme geçmişi" ariaLabel="Prompt düzenleme geçmişi">
      {selected ? <ol className="studio-timeline">{selected.events.map((event, index) => <li key={index} className={`studio-timeline__item studio-timeline__item--${event.type}`}>
        <span className="studio-timeline__label">{EVENT_LABELS[event.type]}</span>
        {event.at > 0 && <time>{new Date(event.at).toLocaleString("tr-TR")}</time>}
        <p>{event.text}</p>
      </li>)}</ol> : <p className="studio-sheet-empty">Kayıt seçilmedi.</p>}
    </BottomSheet>

    <BottomSheet open={imagesOpen} onClose={() => setImagesOpen(false)} title="Bu promptla üretilen görseller" ariaLabel="Promptla üretilen görseller">
      {imagesLoading ? <p className="studio-sheet-empty">Görseller yükleniyor…</p> : recordImages.length ? <div className="studio-images-grid">{recordImages.map(image => <button type="button" key={image.url} onClick={() => setFullscreenImage(image.url)}><img src={image.thumb || image.url} alt=""/></button>)}</div> : <p className="studio-sheet-empty">Bu promptla üretilmiş görsel bulunamadı.</p>}
    </BottomSheet>

    {fullscreenImage && <ImageFullscreen src={fullscreenImage} onClose={() => setFullscreenImage("")}/>}
  </section>;
}
