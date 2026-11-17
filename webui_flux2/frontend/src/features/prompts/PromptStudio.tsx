import { useOverlayScrollLock, useSwipeToClose } from "../../ui/overlay";
import { useWorkspaceActive } from "../../ui/WorkspaceShell";
import { WorkspaceHeader } from "../../ui/WorkspaceShell";
import { useCallback, useEffect, useRef, useState, type ClipboardEvent } from "react";
import { ArrowUp, Check, LoaderCircle, RefreshCw, X } from "lucide-react";
import type { JsonRecord, ProductionApi } from "../../lib/api/client";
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
type PendingPrompt = { id: string; mode: PromptMode; text: string; refs: PromptRef[] };
type HistoryEntry = PromptResult & { id: string; yildiz?: boolean; tarih?: string; mod?: string; metin?: string };
type LlmOption = { id: string; ad: string; hazir?: boolean };
type JobStatus = "queued" | "running" | "stopping" | "done" | "error" | "cancelled";
type ActiveJob = { id: string; status: JobStatus; message: string };
type LlmStatus = { canli?: boolean; saglik?: string; pid?: number; ctx?: number; ngl?: number; yukleme_ms?: number; uretim_suruyor?: boolean };
type RuntimeStatus = { llm?: LlmStatus; vram_bos_mb?: number | null; uretim_suruyor?: boolean };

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

function readPreference(key: string): string {
  try { return localStorage.getItem(key) || ""; } catch { return ""; }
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

function buildRequest(item: PendingPrompt, profile: PromptProfile, llmModel: string, creativity: number, language: string, bbox: boolean, editContext: string, initialPrompt: string): JsonRecord {
  const text = item.mode === "duzenle"
    ? `Mevcut promptu kullanıcının isteğine göre düzenle.\n\nMevcut prompt:\n${initialPrompt}\n\nDüzenleme isteği:\n${item.text}\n\nÖnceki düzenleme bağlamı:\n${editContext}`
    : item.text;
  return {
    mod: item.mode,
    metin: text,
    dil: language,
    yaraticilik: creativity,
    gorseller: item.refs.map((ref) => ({ mime: ref.mime, veri: ref.data })),
    model_prompt_profile: profile,
    llm_model: llmModel || undefined,
    bbox_mode: profile === "flux3" && bbox,
  };
}

export function PromptStudio({ api, initialPrompt = "", initialNegative = "", editMode = false, onApply, onQuickGenerate, presetDefaults, editContext: suppliedEditContext = "", onEditContextChange }: Props) {
  const [mode, setMode] = useState<PromptMode>(editMode ? "duzenle" : "fikir");
  const [profile, setProfile] = useState<PromptProfile>(() => PROFILE_OPTIONS.some(([value]) => value === readPreference("ps_prompt_profile")) ? readPreference("ps_prompt_profile") as PromptProfile : "auto");
  const [language, setLanguage] = useState("en");
  const [creativity, setCreativity] = useState(0.7);
  const [repeat, setRepeat] = useState(1);
  const [llms, setLlms] = useState<LlmOption[]>([]);
  const [runtimeStatus, setRuntimeStatus] = useState<RuntimeStatus>({});
  const [preloadJob, setPreloadJob] = useState<ActiveJob | null>(null);
  const [preloadBusy, setPreloadBusy] = useState(false);
  const [llmModel, setLlmModel] = useState(() => readPreference("ps_llm_model"));
  const [bbox, setBbox] = useState(() => readPreference("ps_flux3_bbox") === "true");
  const [draft, setDraft] = useState("");
  const [refs, setRefs] = useState<PromptRef[]>([]);
  const [library, setLibrary] = useState<Array<{ ad: string; url: string; thumb?: string }>>([]);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [libraryLoading, setLibraryLoading] = useState(false);
  const [pending, setPending] = useState<PendingPrompt[]>([]);
  const pendingRef = useRef<PendingPrompt[]>([]);
  const runner = useRef(false);
  const [queueRunning, setQueueRunning] = useState(false);
  const [activeJob, setActiveJob] = useState<ActiveJob | null>(null);
  const [result, setResult] = useState<PromptResult | null>(null);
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
  const [editContext, setEditContext] = useState(suppliedEditContext);
  const editContextRef = useRef(suppliedEditContext);
  const fileInputs = useRef<Array<HTMLInputElement | null>>([]);
  const reconnectRef = useRef(false);
  const preloadStorageKey = useRef("");

  const loadPresets = async () => {
    setPresetsLoading(true);
    setPresetError("");
    try {
      const data = await api.get<JsonRecord>("/api/promptlar");
      setPresets(Array.isArray(data.promptlar) ? data.promptlar as SavedPromptPreset[] : []);
    } catch (reason) {
      setPresetError(reason instanceof Error ? reason.message : "Kayıtlı promptlar yüklenemedi.");
    } finally {
      setPresetsLoading(false);
    }
  };

  const applyPreset = (preset: SavedPromptPreset) => {
    const savedPrompt = String(preset.prompt ?? "");
    const savedNegative = String(preset.negative ?? "");
    setResult({ ...preset, positive: savedPrompt, negative: savedNegative });
    setNegative(savedNegative);
    onApply?.({ ...preset, positive: savedPrompt, negative: savedNegative });
    setStatus(`“${preset.ad}” kaydı üretim alanına uygulandı.`);
  };

  const deletePreset = async (preset: SavedPromptPreset) => {
    try {
      await api.post("/api/promptlar/sil", { ad: preset.ad });
      setPresets(current => current.filter(item => item.ad !== preset.ad));
      setStatus(`“${preset.ad}” kaydı silindi.`);
    } catch (reason) {
      setPresetError(reason instanceof Error ? reason.message : "Prompt kaydı silinemedi.");
    }
  };

  const refreshModelStatus = useCallback(async () => {
    const data = await api.get<JsonRecord>("/api/durum");
    const models = Array.isArray(data.llm_models) ? data.llm_models as LlmOption[] : [];
    setRuntimeStatus({ llm: data.llm as LlmStatus | undefined, vram_bos_mb: typeof data.vram_bos_mb === "number" ? data.vram_bos_mb : null, uretim_suruyor: data.uretim_suruyor === true });
    setLlms(models);
    setLlmModel((current) => models.some((item) => item.id === current) ? current : models.find((item) => item.hazir)?.id || models[0]?.id || "");
  }, [api]);

  useEffect(() => {
    setMode(editMode ? "duzenle" : "fikir");
    if (!editMode) {
      setEditContext("");
      editContextRef.current = "";
      onEditContextChange?.("");
    } else {
      setEditContext(suppliedEditContext);
      editContextRef.current = suppliedEditContext;
    }
  }, [editMode]);

  useEffect(() => {
    if (!editMode || editContextRef.current === suppliedEditContext) return;
    editContextRef.current = suppliedEditContext;
    setEditContext(suppliedEditContext);
  }, [editMode, suppliedEditContext]);

  useEffect(() => { setNegative(initialNegative); }, [initialNegative]);

  useEffect(() => {
    try {
      localStorage.setItem("ps_prompt_profile", profile);
      localStorage.setItem("ps_flux3_bbox", String(bbox));
      if (llmModel) localStorage.setItem("ps_llm_model", llmModel);
    } catch { /* Browser storage may be disabled. */ }
  }, [profile, bbox, llmModel]);

  useEffect(() => {
    let alive = true;
    refreshModelStatus().catch((reason: unknown) => { if (alive) setError(reason instanceof Error ? reason.message : "LLM modelleri yüklenemedi."); });
    return () => { alive = false; };
  }, [refreshModelStatus]);

  const loadHistory = async (query = historySearch) => {
    setHistoryLoading(true);
    try {
      const data = await api.get<JsonRecord>(`/api/prompt-gecmisi?limit=200&q=${encodeURIComponent(query)}`);
      setHistory(Array.isArray(data.kayitlar) ? data.kayitlar as HistoryEntry[] : []);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Prompt geçmişi yüklenemedi.");
    } finally {
      setHistoryLoading(false);
    }
  };

  useEffect(() => { void loadHistory(""); }, [api]);
  useEffect(() => { void loadPresets(); }, [api]);

  useEffect(() => {
    let alive = true;
    const reconnectPreload = async () => {
      try {
        const me = await api.me();
        const username = String(me.kullanici ?? "");
        if (!username) return;
        const key = `llm_is_llm_preload_${username}`;
        preloadStorageKey.current = key;
        const data = await api.get<JsonRecord>("/api/isler");
        if (!alive) return;
        const jobs = Array.isArray(data.isler) ? data.isler as JsonRecord[] : [];
        const active = jobs.filter((job) => job.tur === "llm_preload" && (job.durum === "kuyrukta" || job.durum === "calisiyor"));
        let saved = "";
        try { saved = localStorage.getItem(key) ?? ""; } catch { /* storage may be disabled */ }
        const found = (saved && active.find((job) => job.is_id === saved)) || active.at(-1);
        if (typeof found?.is_id !== "string") return;
        try { localStorage.setItem(key, found.is_id); } catch { /* storage may be disabled */ }
        setPreloadJob({ id: found.is_id, status: toJobStatus(found.durum), message: "Önceden başlatılan model hazırlığı izleniyor" });
      } catch { /* A status reconnect is best effort; the Prompt Studio remains usable. */ }
    };
    void reconnectPreload();
    return () => { alive = false; };
  }, [api]);

  useEffect(() => {
    if (!preloadJob || !["queued", "running", "stopping"].includes(preloadJob.status)) return;
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(preloadJob.id)}`);
        if (!alive) return;
        const state = toJobStatus(data.durum);
        const progress = data.ilerleme && typeof data.ilerleme === "object" ? data.ilerleme as JsonRecord : {};
        if (state === "done" || state === "error" || state === "cancelled") {
          setStatus(state === "done" ? "LLM modeli hazır." : state === "cancelled" ? "Model hazırlama durduruldu." : String(data.hata ?? "Model hazırlanamadı."));
          setPreloadJob(null);
          try { if (preloadStorageKey.current) localStorage.removeItem(preloadStorageKey.current); } catch { /* storage may be disabled */ }
          if (state === "done") await refreshModelStatus();
          return;
        }
        setPreloadJob((job) => job?.id === preloadJob.id ? {
          ...job,
          status: state,
          message: String(progress.calisan ?? (state === "queued" ? `LLM kuyruğunda${data.sira ? ` · sıra ${data.sira}` : ""}` : "LLM modeli hazırlanıyor")),
        } : job);
      } catch (reason) {
        if (!alive) return;
        setError(reason instanceof Error ? reason.message : "Model hazırlama durumu okunamadı.");
      } finally {
        if (alive) timer = window.setTimeout(() => void poll(), 850);
      }
    };
    void poll();
    return () => { alive = false; if (timer) window.clearTimeout(timer); };
  }, [api, preloadJob?.id, preloadJob?.status, refreshModelStatus]);

  const prepareModel = async () => {
    setPreloadBusy(true);
    setError("");
    try {
      const queued = await api.post<JsonRecord>("/api/llm/hazirla", { llm_model: llmModel || undefined });
      if (typeof queued.is_id !== "string") throw new Error(String(queued.hata ?? "Model hazırlama işi başlatılamadı."));
      try {
        const me = await api.me();
        const username = String(me.kullanici ?? "");
        if (username) {
          preloadStorageKey.current = `llm_is_llm_preload_${username}`;
          localStorage.setItem(preloadStorageKey.current, queued.is_id);
        }
      } catch { /* A local reconnect hint is optional. */ }
      setPreloadJob({ id: queued.is_id, status: "queued", message: queued.sira ? `Model hazırlama kuyruğunda · sıra ${queued.sira}` : "Model hazırlama kuyruğunda" });
      setStatus("Model hazırlama kuyruğa alındı.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Model hazırlama başlatılamadı.");
    } finally { setPreloadBusy(false); }
  };

  const cancelPreload = async () => {
    if (!preloadJob) return;
    setPreloadJob({ ...preloadJob, status: "stopping", message: "Durdurma isteği gönderiliyor…" });
    try { await api.post("/api/is/iptal", { is_id: preloadJob.id }); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Model hazırlama durdurulamadı."); }
  };

  useEffect(() => {
    let alive = true;
    const reconnect = async () => {
      if (reconnectRef.current) return;
      let user = "";
      let jobId = "";
      try {
        const me = await api.me();
        user = String(me.kullanici ?? "");
        if (!user) return;
        const jobs = await api.get<JsonRecord>("/api/isler");
        if (!alive) return;
        const active = Array.isArray(jobs.isler) ? jobs.isler as JsonRecord[] : [];
        const promptJobs = active.filter(job => job.tur === "llm_prompt" && (job.durum === "kuyrukta" || job.durum === "calisiyor"));
        let savedId = "";
        try { savedId = localStorage.getItem(`llm_is_llm_prompt_${user}`) ?? ""; } catch { /* storage may be disabled */ }
        jobId = (savedId && promptJobs.some(job => job.is_id === savedId) ? savedId : String(promptJobs[promptJobs.length - 1]?.is_id ?? ""));
        if (!jobId) return;
        reconnectRef.current = true;
        try { localStorage.setItem(`llm_is_llm_prompt_${user}`, jobId); } catch { /* storage may be disabled */ }
        runner.current = true;
        setQueueRunning(true);
        setActiveJob({ id: jobId, status: "running", message: "Önceden başlatılan prompt işi izleniyor" });
        const completed = await pollUntilDone(jobId, () => alive);
        if (!alive) return;
        if (completed.state === "done" && completed.data.sonuc) {
          const nextResult = completed.data.sonuc as PromptResult;
          setResult(nextResult);
          setNegative(String(nextResult.negative ?? ""));
          setStatus("Önceden başlatılan prompt işi tamamlandı.");
          await loadHistory();
        } else if (completed.state === "cancelled") {
          setStatus("Önceden başlatılan prompt işi durduruldu.");
        } else if (completed.state === "error") {
          setError(String(completed.data.hata ?? "Önceden başlatılan prompt işi tamamlanamadı."));
        }
      } catch (reason) {
        if (alive) setError(reason instanceof Error ? reason.message : "Önceki prompt işi izlenemedi.");
      } finally {
        if (alive) {
          try { if (localStorage.getItem(`llm_is_llm_prompt_${user}`) === jobId) localStorage.removeItem(`llm_is_llm_prompt_${user}`); } catch { /* storage may be disabled */ }
          setActiveJob(null);
          setQueueRunning(false);
          runner.current = false;
        }
      }
    };
    void reconnect();
    return () => { alive = false; };
  }, [api]);

  const addToQueue = () => {
    setError("");
    const text = draft.trim();
    if (!text && mode !== "birlestir") { setError(mode === "gorsel" ? "Görseldeki değişikliği yaz." : "Önce bir istek yaz."); return; }
    if (mode === "gorsel" && refs.length < 1) { setError("Görsel düzenlemesi için bir referans fotoğraf ekle."); return; }
    if (mode === "birlestir" && refs.length < 2) { setError("Görsel birleştirmek için iki referans ekle."); return; }
    if (mode === "duzenle" && !initialPrompt.trim()) { setError("Düzenlenecek üretim promptu boş."); return; }
    const items = Array.from({ length: Math.max(1, Math.min(10, Math.floor(repeat) || 1)) }, (_, index) => ({
      id: `${Date.now()}-${index}-${Math.random().toString(36).slice(2, 7)}`,
      mode, text, refs: [...refs],
    }));
    const next = [...pendingRef.current, ...items];
    pendingRef.current = next;
    setPending(next);
    setDraft("");
    setStatus(`${items.length} prompt sıraya eklendi.`);
  };

  const movePending = (id: string, direction: -1 | 1) => {
    const next = [...pendingRef.current];
    const index = next.findIndex((item) => item.id === id);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    pendingRef.current = next;
    setPending(next);
  };

  const removePending = (id: string) => {
    const next = pendingRef.current.filter((item) => item.id !== id);
    pendingRef.current = next;
    setPending(next);
  };

  const pollUntilDone = async (id: string, stillActive: () => boolean = () => true): Promise<{ state: JobStatus; data: JsonRecord }> => {
    while (stillActive()) {
      const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(id)}`);
      const state = toJobStatus(data.durum);
      const progress = data.ilerleme && typeof data.ilerleme === "object" ? data.ilerleme as JsonRecord : {};
      const message = String(progress.calisan ?? (state === "queued" ? `LLM kuyruğunda${data.sira ? ` · sıra ${data.sira}` : ""}` : "Prompt hazırlanıyor"));
      if (stillActive()) setActiveJob({ id, status: state, message });
      const current = data.sonuc && typeof data.sonuc === "object" ? data.sonuc as JsonRecord : {};
      if (state === "done" || state === "error" || state === "cancelled") return { state, data: { ...data, sonuc: current } };
      await new Promise((resolve) => window.setTimeout(resolve, 850));
    }
    return { state: "cancelled", data: {} };
  };

  const runQueue = async () => {
    if (runner.current || pendingRef.current.length === 0) return;
    runner.current = true;
    setQueueRunning(true);
    setError("");
    let currentEditContext = editContextRef.current || suppliedEditContext;
    let currentPrompt = initialPrompt;
    let username = "";
    try { username = String((await api.me()).kullanici ?? ""); } catch { /* queue still works if identity lookup is unavailable */ }
    const taskKey = username ? `llm_is_llm_prompt_${username}` : "";
    while (pendingRef.current.length) {
      const [item, ...rest] = pendingRef.current;
      pendingRef.current = rest;
      setPending(rest);
      try {
        const effectiveProfile = resolvePromptProfile(profile, presetDefaults);
        const queued = await api.post<JsonRecord>("/api/prompt-uret", buildRequest(item, effectiveProfile, llmModel, creativity, language, bbox, currentEditContext, currentPrompt));
        if (typeof queued.is_id !== "string") throw new Error("Sunucu iş numarası döndürmedi.");
        if (taskKey) { try { localStorage.setItem(taskKey, queued.is_id); } catch { /* storage may be disabled */ } }
        setActiveJob({ id: queued.is_id, status: "queued", message: queued.sira ? `LLM kuyruğunda · sıra ${queued.sira}` : "Prompt hazırlanıyor" });
        const completed = await pollUntilDone(queued.is_id);
        if (taskKey) { try { if (localStorage.getItem(taskKey) === queued.is_id) localStorage.removeItem(taskKey); } catch { /* storage may be disabled */ } }
        setActiveJob(null);
        if (completed.state === "done") {
          const nextResult = completed.data.sonuc as PromptResult;
          setResult(nextResult);
          setNegative(String(nextResult.negative ?? ""));
          if (editMode && nextResult.positive) {
            currentEditContext = `${currentEditContext}${currentEditContext ? "\n\n" : ""}İstek: ${item.text}\nDüzenlenmiş prompt: ${nextResult.positive}`;
            currentPrompt = nextResult.positive;
            editContextRef.current = currentEditContext;
            setEditContext(currentEditContext);
            onEditContextChange?.(currentEditContext);
            onApply?.(nextResult);
          }
          setStatus("Prompt hazır.");
          await loadHistory();
        } else if (completed.state === "cancelled") {
          setStatus("İş durduruldu; sıradaki prompt devam edecek.");
        } else {
          setError(String(completed.data.hata ?? "Prompt üretimi tamamlanamadı."));
        }
      } catch (reason) {
        if (taskKey) { try { localStorage.removeItem(taskKey); } catch { /* storage may be disabled */ } }
        setActiveJob(null);
        setError(reason instanceof Error ? reason.message : "Prompt isteği gönderilemedi.");
      }
    }
    setQueueRunning(false);
    runner.current = false;
  };

  const cancelActive = async () => {
    if (!activeJob) return;
    setActiveJob({ ...activeJob, status: "stopping", message: "Durduruluyor…" });
    try { await api.post("/api/is/iptal", { is_id: activeJob.id }); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Prompt durdurulamadı."); }
  };

  const addImageFile = async (index: number, file: File) => {
    setError("");
    try {
      const dataUrl = await bytesToData(file);
      const [header, data] = dataUrl.split(",", 2);
      const mime = /data:([^;]+)/.exec(header)?.[1] || file.type || "image/jpeg";
      setRefs((current) => { const next = [...current]; next[index] = { name: file.name, mime, data, preview: dataUrl }; return next; });
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Görsel eklenemedi."); }
    finally { const input = fileInputs.current[index]; if (input) input.value = ""; }
  };

  const addImages = async (index: number, files: FileList | null) => {
    const file = files?.[0];
    if (file) await addImageFile(index, file);
  };

  const removeImage = (index: number) => setRefs((current) => current.filter((_, itemIndex) => itemIndex !== index));

  const openLibrary = async () => {
    const opening = !libraryOpen;
    setLibraryOpen(opening);
    if (!opening) return;
    setLibraryLoading(true);
    setError("");
    try {
      const data = await api.get<JsonRecord>("/api/kutuphane");
      setLibrary(Array.isArray(data.fotograflar) ? data.fotograflar as Array<{ ad: string; url: string; thumb?: string }> : []);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane yüklenemedi."); }
    finally { setLibraryLoading(false); }
  };

  const addLibraryImage = async (image: { ad: string; url: string }) => {
    const slot = refs[0] ? (refs[1] ? 0 : 1) : 0;
    try {
      const response = await fetch(image.url, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error("Kütüphane görseli yüklenemedi.");
      const blob = await response.blob();
      const file = new File([blob], image.ad, { type: blob.type || "image/jpeg" });
      await addImageFile(slot, file);
      setLibraryOpen(false);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane görseli yüklenemedi."); }
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if ((event.clipboardData.getData("text/plain") || "").trim()) return;
    const file = Array.from(event.clipboardData.items).map((item) => item.getAsFile()).find((item) => !!item && item.type.startsWith("image/"));
    if (!file) return;
    event.preventDefault();
    const slot = refs[0] ? (refs[1] ? 0 : 1) : 0;
    void addImageFile(slot, file);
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
      setHistory((current) => current.filter((item) => item.id !== entry.id));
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

  const applyResult = (value: PromptResult) => {
    onApply?.({ ...value, negative });
    setStatus(editMode ? "Düzenleme üretim promptuna uygulandı." : "Prompt üretim alanına aktarıldı.");
  };

  const quickGenerate = () => {
    if (!result?.positive) return;
    if (!onQuickGenerate) { applyResult(result); return; }
    onQuickGenerate({ ...result, negative }, refs.map(dataUrlToFile));
    setStatus("Prompt ve referanslar üretime gönderildi.");
  };

  const savePreset = async () => {
    if (!result?.positive || !saveName.trim()) { setSaveStatus("Önce bir ad yaz."); return; }
    try {
      const defaults = presetDefaults === undefined
        ? { model: "z_image", workflow: "otomatik", steps: 9, cfg: 1, sampler: "euler", width: 1024, height: 1024, max_side: 1536 }
        : presetDefaults;
      await api.post("/api/promptlar", { ad: saveName.trim(), prompt: result.positive, negative, ...defaults });
      setSaveName("");
      setSaveStatus("Prompt kayıtlarına eklendi.");
      await loadPresets();
    } catch (reason) { setSaveStatus(reason instanceof Error ? reason.message : "Prompt kaydedilemedi."); }
  };

  const [historyOpen, setHistoryOpen] = useState(false);
  const active = useWorkspaceActive("studio");
  useOverlayScrollLock(historyOpen && active, "(max-width: 540px)");
  const swipeHistory = useSwipeToClose(() => setHistoryOpen(false));
  const historyItems = history.filter((item) => !favoritesOnly || item.yildiz);
  const historyPerPage = 12;
  const historyPageCount = Math.max(1, Math.ceil(historyItems.length / historyPerPage));
  const visibleHistory = historyItems.slice((Math.min(historyPage, historyPageCount) - 1) * historyPerPage, Math.min(historyPage, historyPageCount) * historyPerPage);
  useEffect(() => {
    if (historyPage > historyPageCount) setHistoryPage(historyPageCount);
  }, [historyPage, historyPageCount]);

  const copyResult = async () => {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(`EN: ${result.positive ?? ""}\nTR: ${result.positive_tr ?? ""}${negative ? `\nNEGATIVE: ${negative}` : ""}`);
      setStatus("Prompt panoya kopyalandı.");
    } catch { setError("Panoya kopyalama izni verilmedi."); }
  };

  return <section className="prompt-studio" aria-label="Prompt stüdyosu">
    <WorkspaceHeader section="studio"><button type="button" onClick={() => setHistoryOpen(true)}>Geçmiş</button><select aria-label="Prompt LLM modeli" value={llmModel} onChange={(event) => setLlmModel(event.target.value)}>{!llms.length && <option value="">Model bilgisi yükleniyor</option>}{llms.map(item => <option key={item.id} value={item.id}>{item.ad}{item.hazir ? "" : " · kurulu değil"}</option>)}</select></WorkspaceHeader>
    <div className="prompt-studio__model-tools">
        <div className="prompt-model-status" role="status" aria-live="polite">
          <span>{runtimeStatus.llm?.canli ? `LLM açık${runtimeStatus.llm.saglik ? ` · ${runtimeStatus.llm.saglik}` : ""}` : "LLM kapalı"}{runtimeStatus.llm?.ctx ? ` · bağlam ${runtimeStatus.llm.ctx}` : ""}{runtimeStatus.llm?.ngl !== undefined ? ` · GPU katmanı ${runtimeStatus.llm.ngl}` : ""}{runtimeStatus.vram_bos_mb != null ? ` · ${runtimeStatus.vram_bos_mb} MB boş VRAM` : ""}{runtimeStatus.llm?.yukleme_ms ? ` · son yükleme ${(runtimeStatus.llm.yukleme_ms / 1000).toFixed(1)} sn` : ""}</span>
          <button className="prompt-icon-btn" type="button" aria-label="LLM durumunu yenile" onClick={() => void refreshModelStatus().catch((reason) => setError(reason instanceof Error ? reason.message : "LLM durumu okunamadı."))}><RefreshCw size={14}/></button>
          {preloadJob ? <button className="prompt-secondary" type="button" onClick={() => void cancelPreload()} disabled={preloadJob.status === "stopping"}><X size={14}/> Model hazırlığını durdur</button> : <button className="prompt-secondary" type="button" onClick={() => void prepareModel()} disabled={preloadBusy || runtimeStatus.llm?.saglik === "ok" || runtimeStatus.llm?.uretim_suruyor === true || runtimeStatus.uretim_suruyor === true || !llmModel}>{preloadBusy ? "Hazırlanıyor…" : runtimeStatus.llm?.saglik === "ok" ? "Model hazır" : "Modeli hazırla"}</button>}
        </div>
        {preloadJob && <p className="prompt-model-job" role="status"><LoaderCircle size={13} className="prompt-spinner"/>{preloadJob.message}</p>}
      </div>

    <div className="prompt-studio__layout">
      <main className="prompt-studio__editor">
        <section className="prompt-card" aria-label="Prompt isteği">
          <div className="prompt-card__top"><div><p className="eyebrow">İSTEK</p><h2>{editMode ? "Mevcut promptu düzenle" : "Yeni prompt hazırla"}</h2></div><span className="prompt-mode-badge">✳ {mode}</span></div>
          {editMode && <div className="prompt-current"><span>Üretim promptu</span><p>{initialPrompt || "Henüz prompt yok."}</p></div>}
          {editMode && editContext && <details className="prompt-details"><summary>Bu üretimdeki düzenleme bağlamı</summary><p>{editContext}</p></details>}
          <div className="prompt-fields">
            <label className="prompt-field">Çalışma biçimi<select value={mode} onChange={(event) => setMode(event.target.value as PromptMode)}>
              <option value="fikir">Fikirden prompt</option><option value="gorsel">Görsel düzenleme</option><option value="birlestir">İki görseli birleştir</option><option value="video">Video sahnesi</option><option value="duzenle">Mevcut promptu düzenle</option><option value="ceviri">Prompt çevirisi</option>
            </select></label>
            <label className="prompt-field">Sistem promptu<select value={profile} onChange={(event) => setProfile(event.target.value as PromptProfile)}>{PROFILE_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          </div>
          <p className="prompt-helper" role="status">{profile === "auto" ? `Otomatik seçim: ${PROFILE_OPTIONS.find(([value]) => value === resolvePromptProfile(profile, presetDefaults))?.[1]} · üretim modelini değiştirmez.` : `${PROFILE_OPTIONS.find(([value]) => value === profile)?.[1]} prompt yönergesi kullanılır.`}</p>
          <div className="prompt-ref-grid">
            {[0, 1].map((index) => <div className={`prompt-ref${refs[index] ? " prompt-ref--filled" : ""}`} key={index}>
              <input ref={(element) => { fileInputs.current[index] = element; }} type="file" accept="image/jpeg,image/png,image/webp" hidden onChange={(event) => void addImages(index, event.target.files)}/>
              {refs[index] ? <><img src={refs[index].preview} alt={`Referans ${index + 1}: ${refs[index].name}`}/><span>{refs[index].name}</span><button className="prompt-icon-btn" aria-label={`Referans ${index + 1} fotoğrafını kaldır`} onClick={() => removeImage(index)}><X size={14}/></button></> : <button className="prompt-ref__add" onClick={() => fileInputs.current[index]?.click()}><span aria-hidden="true">＋</span><span>Referans {index + 1}</span><small>Fotoğraf ekle</small></button>}
            </div>)}
          </div>
          <div className="prompt-ref-actions"><button className="prompt-secondary" type="button" onClick={() => void openLibrary()}>{libraryOpen ? "Kütüphaneyi kapat" : "Kütüphaneden görsel ekle"}</button>{refs.length > 0 && <span>{refs.length}/2 referans</span>}</div>
          {libraryOpen && <div className="prompt-library" role="dialog" aria-label="Kütüphaneden referans görseli seç">{libraryLoading ? <p>Görseller yükleniyor…</p> : library.length ? library.map(image => <button type="button" key={image.ad} onClick={() => void addLibraryImage(image)}><img src={image.thumb || image.url} alt=""/><span>{image.ad}</span></button>) : <p>Kütüphanede görsel yok.</p>}</div>}
          <label className="prompt-field prompt-field--wide">İsteğin<textarea value={draft} onPaste={onPaste} onChange={(event) => setDraft(event.target.value)} rows={4} placeholder={mode === "video" ? "Sahneyi, hareketi ve kamera davranışını anlat…" : mode === "gorsel" ? "Fotoğrafta ne değişsin?" : mode === "duzenle" ? "Mevcut promptta neyi değiştirelim?" : "Ne üretmek istiyorsun?"}/></label>
          <div className="prompt-options">
            <label>Çıktı dili<select value={language} onChange={(event) => setLanguage(event.target.value)}><option value="en">İngilizce</option><option value="tr">Türkçe</option></select></label>
            <label>Yaratıcılık<input type="number" min={0.2} max={1.2} step={0.1} value={creativity} onChange={(event) => setCreativity(Math.min(1.2, Math.max(0.2, Number(event.target.value))))}/></label>
            <label>Prompt sayısı<input type="number" min={1} max={10} step={1} value={repeat} onChange={(event) => setRepeat(Math.min(10, Math.max(1, Number(event.target.value))))}/></label>
          </div>
          {profile === "flux3" && <label className="prompt-check"><input type="checkbox" checked={bbox} onChange={(event) => setBbox(event.target.checked)}/><span><strong>Flux bbox yerleşim tablosu</strong><small>Çıktıya nesne kutularını ekler; ana JSON alanları değişmez.</small></span></label>}
          {error && <p className="prompt-error" role="alert">{error}</p>}
          {status && <p className="prompt-status" role="status">{status}</p>}
          <div className="prompt-actions">
            {queueRunning ? <button className="prompt-primary" onClick={() => void cancelActive()} disabled={!activeJob || activeJob.status === "stopping"}><X size={15}/> Aktif işi durdur</button> : <button className="prompt-secondary" onClick={addToQueue}>＋ Sıraya ekle</button>}
            {!queueRunning && <button className="prompt-primary" onClick={() => void runQueue()} disabled={pending.length === 0}>✳ Kuyruğu başlat{pending.length ? ` · ${pending.length}` : ""}</button>}
          </div>
        </section>

        {(pending.length > 0 || activeJob) && <section className="prompt-queue" aria-label="Prompt kuyruğu">
          <div className="prompt-card__top"><div><p className="eyebrow">İŞ KUYRUĞU</p><h2>{activeJob ? "İşleniyor" : "Bekleyen promptlar"}</h2></div>{activeJob && <span className="prompt-job"><LoaderCircle size={13} className="prompt-spinner"/>{activeJob.message}</span>}</div>
          {pending.map((item, index) => <div className="prompt-queue-item" key={item.id}><span className="prompt-queue-item__number">{index + 1}</span><span className="prompt-queue-item__text">{item.text || `${item.refs.length} referans görsel`}</span><button className="prompt-icon-btn" onClick={() => movePending(item.id, -1)} aria-label="Promptu yukarı taşı" disabled={index === 0 || queueRunning}><ArrowUp size={14}/></button><button className="prompt-icon-btn" onClick={() => movePending(item.id, 1)} aria-label="Promptu aşağı taşı" disabled={index === pending.length - 1 || queueRunning}>↓</button><button className="prompt-icon-btn" onClick={() => removePending(item.id)} aria-label="Promptu kuyruktan kaldır" disabled={queueRunning}>×</button></div>)}
        </section>}

        {result && <section className="prompt-result" aria-live="polite"><div className="prompt-card__top"><div><p className="eyebrow">SONUÇ</p><h2>Hazır prompt</h2></div><span className="prompt-result__meta">{result.sure_ms ? `${(result.sure_ms / 1000).toFixed(1)} sn` : ""}{result.token ? ` · ${result.token} token` : ""}</span></div>
          <label className="prompt-field prompt-field--wide">Prompt<textarea rows={5} value={result.positive ?? ""} readOnly/></label>
          {result.positive_tr && <details className="prompt-details"><summary>Türkçe prompt</summary><p>{result.positive_tr}</p></details>}
          <label className="prompt-field prompt-field--wide">Negatif prompt<textarea rows={2} value={negative} onChange={(event) => setNegative(event.target.value)} placeholder="İsteğe bağlı"/></label>
          {result.caption_tr && <p className="prompt-caption">{result.caption_tr}</p>}
          {!!result.tags?.length && <div className="prompt-tags">{result.tags.map((tag) => <span key={tag}>{tag}</span>)}</div>}
          {result.uyari && <p className="prompt-warning">{result.uyari}</p>}
          <div className="prompt-actions"><button className="prompt-primary" onClick={() => applyResult(result)}><Check size={15}/>{editMode ? "Düzenlemeyi uygula" : "Üretime aktar"}</button>{onQuickGenerate && <button className="prompt-primary" onClick={quickGenerate}>✳ Hızlı üret</button>}<button className="prompt-secondary" onClick={() => void copyResult()}>⧉ Kopyala</button></div>
          <div className="prompt-save"><input value={saveName} onChange={(event) => setSaveName(event.target.value)} placeholder="Prompt kayıt adı" aria-label="Prompt kayıt adı"/><button className="prompt-secondary" onClick={() => void savePreset()}>Kaydet</button>{saveStatus && <span role="status">{saveStatus}</span>}</div>
        </section>}
      </main>

      <aside {...swipeHistory} className={`prompt-history${historyOpen ? " prompt-history--open" : ""}`} aria-label="Kayıtlar ve prompt geçmişi" aria-hidden={!historyOpen} inert={!historyOpen}><div className="prompt-history-toolbar"><button type="button" className="prompt-icon-btn" onClick={() => setHistoryOpen(false)} aria-label="Geçmişi kapat"><X size={17}/></button><input className="prompt-history__search" value={historySearch} onChange={(event) => { setHistorySearch(event.target.value); setHistoryPage(1); void loadHistory(event.target.value); }} placeholder="Prompt ara…" aria-label="Prompt geçmişinde ara"/><button type="button" className="prompt-icon-btn" aria-label="Yalnızca favoriler" aria-pressed={favoritesOnly} onClick={() => { setFavoritesOnly(value => !value); setHistoryPage(1); }}>{favoritesOnly ? "★" : "☆"}</button><button type="button" className="prompt-icon-btn" aria-label="Tüm geçmişi sil" onClick={() => void clearHistory()}>×</button></div>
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
          {!historyLoading && historyItems.length === 0 && <p className="prompt-history__empty">{favoritesOnly ? "Favori prompt yok." : "Henüz prompt kaydı yok."}</p>}
          {visibleHistory.map((entry) => <article className="prompt-history-item" key={entry.id}>
            <div className="prompt-history-item__meta"><span>{entry.tarih?.replace("T", " ") ?? entry.mod ?? "Prompt"}</span><div><button className="prompt-icon-btn" onClick={() => void toggleFavorite(entry)} aria-label={entry.yildiz ? "Favoriden çıkar" : "Favoriye ekle"}>{entry.yildiz ? "★" : "☆"}</button><button className="prompt-icon-btn" onClick={() => void deleteHistory(entry)} aria-label="Geçmiş kaydını sil">×</button></div></div>
            <button className="prompt-history-item__open" onClick={() => { setResult(entry); setNegative(String(entry.negative ?? "")); }}>{entry.positive || entry.caption_tr || entry.metin || "Prompt"}</button>
            <details className="prompt-details"><summary>İstek ve üretim bilgileri</summary><dl>{([ ["İstek", entry.metin], ["Mod", entry.mod], ["Dil", entry.dil], ["Sistem yönergesi", entry.model_prompt_profile], ["BBox", entry.bbox_mode ? "Açık" : ""], ["Yaratıcılık", entry.yaraticilik], ["Uzunluk", entry.uzunluk], ["Referans görsel", entry.gorsel_sayisi], ["Süre", entry.sure_ms ? `${(Number(entry.sure_ms) / 1000).toFixed(1)} sn` : ""], ["Token", entry.token], ["Token/sn", entry.tok_s], ["Prompt token", entry.prompt_token], ["Bağlam", entry.ctx], ["Model yükleme", entry.yukleme_ms ? `${(Number(entry.yukleme_ms) / 1000).toFixed(1)} sn` : ""], ["Deneme", entry.deneme] ] as Array<[string, unknown]>).filter(([, value]) => value !== undefined && value !== null && value !== "").map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{String(value)}</dd></div>)}</dl>{entry.positive && <><h3>Prompt (EN)</h3><p>{entry.positive}</p></>}{entry.positive_tr && <><h3>Prompt (TR)</h3><p>{entry.positive_tr}</p></>}{entry.negative && <><h3>Negatif prompt</h3><p>{entry.negative}</p></>}{entry.caption_tr && <p>{entry.caption_tr}</p>}{!!entry.tags?.length && <p>{entry.tags.join(" · ")}</p>}</details>
            <button className="prompt-history-item__apply" onClick={() => applyResult(entry)}>{editMode ? "Düzenleme alanına uygula" : "Üretime aktar"}</button>
          </article>)}
        </div>
        {historyPageCount > 1 && <nav className="prompt-history__pages" aria-label="Prompt geçmişi sayfaları"><button className="prompt-secondary" type="button" aria-label="Önceki prompt geçmişi sayfası" disabled={historyPage <= 1} onClick={() => setHistoryPage((page) => Math.max(1, page - 1))}>‹</button><span>{Math.min(historyPage, historyPageCount)} / {historyPageCount}</span><button className="prompt-secondary" type="button" aria-label="Sonraki prompt geçmişi sayfası" disabled={historyPage >= historyPageCount} onClick={() => setHistoryPage((page) => Math.min(historyPageCount, page + 1))}>›</button></nav>}
      </aside>
    </div>
  </section>;
}
