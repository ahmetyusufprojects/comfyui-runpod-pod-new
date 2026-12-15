import { imageClickZone } from "../../ui/imageNavigation";

import { ImageFullscreen } from "../../ui/ImageFullscreen";
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { WorkspaceHeaderTarget } from "../../ui/WorkspaceShell";
import { ArrowUp, Clock3, Image, SlidersHorizontal, Square, Video, X } from "lucide-react";
import type { JsonRecord, ModelInstance, ProductionApi } from "../../lib/api/client";
import { GenerationOptions, effectiveAspectRatio, type GenerationLoraOption, type GenerationModelOption, type GenerationOptionsValue } from "./GenerationOptions";
import { ProductionHistory, type ProductionHistoryItem } from "./ProductionHistory";
import { PasswordInput } from "../../ui/PasswordInput";

type Phase = "loading" | "setup" | "login" | "vault" | "ready" | "error";
type Mode = "image" | "video";
type Job = { id: string; status: string; progress?: number; message?: string; result?: JsonRecord };
type LoraStatus = GenerationLoraOption & { weight?: number; default_selected?: boolean };

interface Props {
  api: ProductionApi;
  embedded?: boolean;
  initialPrompt?: string;
  initialNegative?: string;
  referenceFile?: File | null;
  onOpenPromptStudio?: (prompt: string, editMode: boolean, negative: string, presetDefaults?: JsonRecord) => void;
  onOpenLibrary?: () => void;
  registerQuickGenerate?: (handler: ((prompt: string, negative: string, files: File[], dims?: { width?: number; height?: number }) => void) | null) => void;
  initialPreset?: JsonRecord;
}

const DEFAULT_OPTIONS: GenerationOptionsValue = {
  mode: "image", imageModelId: "", videoModelId: "wan22", width: 1024, height: 1024,
  resolutionPreset: "1024x1024", aspectLocked: true, aspectMode: "auto", aspectPreset: "1:1", aspectCustomW: 16, aspectCustomH: 9, scaleToMax: true, referenceMaxSide: 1536,
  videoSeconds: 0.5, videoFps: 8, videoMaxSide: 320, videoProfile: "fast",
  steps: 9, seed: -1, cfg: 1, sampler: "dpmpp_2m_sde", fluxBbox: false,
  kreaEditStrength: 0.65, promptAssist: false, promptTranslate: false, promptEdit: false,
  promptRepeat: false, continuous: false, llmModelId: "", loraWeights: {},
  imageEnhance: false, imageEnhanceMethod: "skin", imageEnhanceScale: 2,
  videoEnhance: false, videoEnhanceMethod: "seedvr2_fp8", videoEnhanceScale: 2,
  videoFpsMultiplier: 2,
};

function isVideoModel(item: ModelInstance) {
  const family = item.family.toLowerCase();
  return family === "video" || family === "wan22" || item.id === "video" || item.id === "wan22" || family.includes("video") || family.includes("wan");
}

function savedInstance(value: unknown, models: ModelInstance[], predicate: (item: ModelInstance) => boolean) {
  const text = typeof value === "string" ? value : "";
  return models.find(item => predicate(item) && item.id === text)?.id
    ?? models.find(item => predicate(item) && item.family === text)?.id
    ?? models.find(item => predicate(item) && item.ready)?.id
    ?? models.find(predicate)?.id
    ?? "";
}

function AuthGate({ phase, refresh, api, vaultMissing, vaultRecover }: { phase: Phase; refresh: () => void; api: ProductionApi; vaultMissing: boolean; vaultRecover: boolean }) {
  const [user, setUser] = useState(""), [password, setPassword] = useState(""), [password2, setPassword2] = useState(""), [ackRisk, setAckRisk] = useState(false), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); setBusy(true); setError("");
    try {
      if (phase === "setup") {
        await api.post("/api/kurulum", { kullanici: user.trim(), sifre: password });
        await api.post("/api/giris", { kullanici: user.trim(), sifre: password });
      } else if (phase === "login") await api.post("/api/giris", { kullanici: user.trim(), sifre: password });
      else if (phase === "vault") {
        if (vaultMissing && password !== password2) throw new Error("Kasa parolaları aynı olmalı.");
        if (vaultRecover) await api.post("/api/kasa/kurtar", { parola: password });
        else if (vaultMissing) await api.post("/api/kasa/olustur", { parola: password, parola2: password2, riski_anladim: ackRisk });
        else await api.post("/api/kasa/ac", { parola: password });
      }
      setPassword(""); setPassword2(""); await refresh();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "İşlem tamamlanamadı."); }
    finally { setBusy(false); }
  };
  const title = phase === "setup" ? "İlk hesabını oluştur" : phase === "login" ? "Tekrar hoş geldin" : phase === "vault" ? vaultRecover ? "Kasayı kurtar" : vaultMissing ? "Kasa oluştur" : "Kasayı aç" : "WebUI hazırlanıyor";
  return <main className="auth-page"><form className="auth-card" onSubmit={submit}>
    <span className="auth-mark">M</span><p className="eyebrow">MOODY STUDIO</p><h1>{title}</h1>
    <p className="auth-copy">{phase === "setup" ? "Hesabın ve kasa parolan bu cihazda saklanır." : phase === "login" ? "Devam etmek için hesabına giriş yap." : phase === "vault" ? vaultRecover ? "Tamamlanmamış kasa kurtarma işlemini sürdür." : vaultMissing ? "Yeni şifreli çalışma alanının parolasını belirle." : "Şifreli çalışma alanına erişmek için kasa parolanı gir." : "Sunucuya ulaşılamıyor."}</p>
    {(phase === "setup" || phase === "login") && <label>Kullanıcı adı<input autoComplete="username" autoCapitalize="none" autoCorrect="off" spellCheck={false} value={user} onChange={event => setUser(event.target.value)} required onKeyDown={event => { if (event.key === "Tab") { event.preventDefault(); document.getElementById("authgate-password")?.focus(); } if (event.key === "Enter") { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }}/></label>}
    {phase !== "error" && phase !== "loading" && <label>{phase === "vault" ? vaultMissing ? "Yeni kasa parolası" : "Kasa parolası" : "Parola"}<PasswordInput id="authgate-password" autoComplete={phase === "login" || (phase === "vault" && !vaultMissing) ? "current-password" : "new-password"} value={password} onChange={event => setPassword(event.target.value)} required/></label>}
    {phase === "vault" && vaultMissing && <><label>Yeni kasa parolasını doğrula<PasswordInput autoComplete="new-password" value={password2} onChange={event => setPassword2(event.target.value)} required/></label><label className="ack-risk"><input type="checkbox" checked={ackRisk} onChange={event => setAckRisk(event.target.checked)}/> Parola gücü uyarısını anladım.</label></>}
    {error && <p className="form-error" role="alert">{error}</p>}
    {phase === "error" ? <button type="button" className="primary-button" onClick={refresh}>Yeniden dene</button> : <button className="primary-button" disabled={busy}>{busy ? "Kontrol ediliyor…" : "Devam et"}</button>}
  </form></main>;
}

function mediaOf(result?: JsonRecord | null): { src?: string; poster?: string; video: boolean } {
  if (!result) return { video: false };
  const firstImage = Array.isArray(result.gorseller) ? result.gorseller[0] : undefined;
  const src = (result.video_url ?? firstImage ?? result.url ?? result.src ?? result.image_url) as string | undefined;
  const poster = (result.video_poster_url ?? result.poster_url ?? result.poster) as string | undefined;
  const video = Boolean(result.video_url) || (typeof src === "string" && /\.(mp4|webm|mov)(\?|#|$)/i.test(src));
  return { src: typeof src === "string" && src ? src : undefined, poster: typeof poster === "string" ? poster : undefined, video };
}

function MediaCanvas({ mode, job, fallback, onOpenFullscreen, onStep }: { mode: Mode; job: Job | null; fallback?: JsonRecord | null; onOpenFullscreen: () => void; onStep: (direction: -1 | 1) => void }) {
  const fromJob = mediaOf(job?.result);
  const { src, poster, video } = fromJob.src ? fromJob : mediaOf(fallback);
  return <section className="media-stage" aria-label="Üretim sonucu">
    {src ? video ? <video className="media-stage__media" src={src} poster={poster} controls playsInline/> : <button type="button" className="media-stage__fullscreen" onClick={event => { const zone = imageClickZone(event); if (zone === 0) onOpenFullscreen(); else onStep(zone); }} aria-label="Görseli tam ekranda aç"><img className="media-stage__media" src={src} alt="Üretilen sonuç"/></button> :
      <div className="media-empty" aria-label={mode === "video" ? "Video sonucu burada gösterilecek" : "Görsel sonucu burada gösterilecek"}><span className="media-empty__icon">{mode === "video" ? <Video/> : <Image/>}</span></div>}
  </section>;
}

function Composer({ mode, prompt, setPrompt, busy, onSubmit, onCancel, files, setFiles, onOpenLibrary, onOpenSettings, allowReferences, status, progress, notice, error }: {
  mode: Mode; prompt: string; setPrompt: (prompt: string) => void;
  busy: boolean; onSubmit: () => void; onCancel: () => void; files: File[]; setFiles: React.Dispatch<React.SetStateAction<File[]>>;
  onOpenLibrary?: () => void; onOpenSettings: () => void; allowReferences: boolean;
  status: string; progress: number | null; notice: string; error: string;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const promptInputRef = useRef<HTMLTextAreaElement>(null);
  const [promptFocused, setPromptFocused] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const previewUrls = useMemo(() => files.map(file => URL.createObjectURL(file)), [files]);
  useEffect(() => () => previewUrls.forEach(url => URL.revokeObjectURL(url)), [previewUrls]);
  const removeAt = (index: number) => setFiles(current => current.filter((_, itemIndex) => itemIndex !== index));
  const chooseFile = (file?: File) => { if (file) setFiles(current => current.length < 2 ? [...current, file] : [current[0], file]); setAddOpen(false); };
  const statusText = error || (busy && progress !== null ? `${status} · ${progress}%` : busy ? status : notice || status);
  useEffect(() => {
    if (!promptFocused) return;
    const blurOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        promptInputRef.current?.blur();
        setPromptFocused(false);
      }
    };
    window.addEventListener("keydown", blurOnEscape);
    return () => window.removeEventListener("keydown", blurOnEscape);
  }, [promptFocused]);
  return <section className={`composer${promptFocused ? " composer--prompt-focused" : ""}`} aria-label="Üretim isteği">
    {files.length > 0 && <div className="production-references" aria-label="Referans görselleri">{files.map((file, index) => <div className="production-reference has-file" key={`${file.name}-${index}`}><img src={previewUrls[index]} alt={`${index + 1}. referans önizlemesi`}/><span className="production-reference__num">{index + 1}</span><button type="button" className="production-reference__remove" aria-label={`${index + 1}. referansı kaldır`} disabled={busy} onClick={() => removeAt(index)}><X size={11}/></button></div>)}</div>}
    <div className="composer__bar">
      <div className="composer-tools-stack">
        {toolsOpen && <div className="composer-tools-column">
          <button type="button" className="pill-btn composer-more" aria-label="Üretim ayarları" title="Üretim ayarları" onMouseDown={event => event.preventDefault()} onClick={onOpenSettings}><SlidersHorizontal size={16}/></button>
          <div className="composer-menu-wrap composer-plus-wrap">
            <button type="button" className="pill-btn composer-plus" aria-label="Referans ekle" title="Referans ekle" aria-expanded={addOpen} onMouseDown={event => event.preventDefault()} onClick={() => setAddOpen(value => !value)} disabled={busy || (mode === "video" && !allowReferences)}>+</button>
            {addOpen && <div className="composer-popover"><button type="button" onMouseDown={event => event.preventDefault()} onClick={() => fileInputRef.current?.click()}><Image size={15}/> Fotoğraf seç</button>{onOpenLibrary && <button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setAddOpen(false); onOpenLibrary(); }}><Image size={15}/> Kütüphaneden seç</button>}</div>}
          </div>
        </div>}
        <button type="button" className="pill-btn composer-tools-toggle" aria-label="Ek seçenekler" title="Ek seçenekler" aria-expanded={toolsOpen} onMouseDown={event => event.preventDefault()} onClick={() => { setToolsOpen(value => !value); setAddOpen(false); }}>⋯</button>
      </div>
      <label className="composer__prompt-label sr-only" htmlFor="production-prompt">İsteğini yaz</label><textarea ref={promptInputRef} id="production-prompt" value={prompt} onChange={event => setPrompt(event.target.value)} onFocus={() => setPromptFocused(true)} onBlur={() => setPromptFocused(false)} rows={promptFocused ? 4 : 1} placeholder={mode === "image" ? "Görselini tarif et…" : "Videoda neler olsun?"} aria-disabled={busy}/>
      <input ref={fileInputRef} className="composer-file-input" type="file" accept="image/jpeg,image/png,image/webp" aria-label="Referans fotoğrafı seç" disabled={busy} onChange={event => { chooseFile(event.target.files?.[0]); event.currentTarget.value = ""; }}/>
      <div className="composer-actions-stack">
        <button type="button" className="send-button composer-send" onMouseDown={event => event.preventDefault()} onClick={onSubmit} disabled={!prompt.trim()} aria-label={busy ? "Sıradakini üret" : "Üret"}><ArrowUp size={16}/></button>
        <button type="button" className="send-button send-button--stop composer-stop" onMouseDown={event => event.preventDefault()} onClick={onCancel} disabled={!busy} aria-label="Durdur"><Square size={13} fill="currentColor"/></button>
      </div>
    </div>
    <div className={`composer__status${error ? " is-error" : ""}`} role={error ? "alert" : "status"}><span className={busy ? "is-active" : ""}/><span className="composer__status-text">{statusText}</span>{busy && progress !== null && <span className="composer__status-progress" aria-label={`${progress}%`}>{progress}%</span>}</div>
  </section>;
}

export function ProductionWorkspace({ api, embedded = false, initialPrompt = "", initialNegative = "", referenceFile = null, onOpenPromptStudio, onOpenLibrary, registerQuickGenerate, initialPreset }: Props) {
  const headerTarget = useContext(WorkspaceHeaderTarget);
  const [phase, setPhase] = useState<Phase>(embedded ? "ready" : "loading");
  const [instances, setInstances] = useState<ModelInstance[]>([]);
  const [llmModels, setLlmModels] = useState<GenerationModelOption[]>([]);
  const [loras, setLoras] = useState<LoraStatus[]>([]);
  const [prompt, setPrompt] = useState(initialPrompt);
  const [negative, setNegative] = useState(initialNegative);
  const [files, setFiles] = useState<File[]>(referenceFile ? [referenceFile] : []);
  const [options, setOptions] = useState<GenerationOptionsValue>(DEFAULT_OPTIONS);
  const [job, setJob] = useState<Job | null>(null);
  const [stageResult, setStageResult] = useState<JsonRecord | null>(null);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [autoOpenResult, setAutoOpenResult] = useState(true);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [fullscreenImage, setFullscreenImage] = useState("");
  const steppingHistory = useRef(false);
  const [loadingError, setLoadingError] = useState("");
  const [notice, setNotice] = useState("");
  const [vaultMissing, setVaultMissing] = useState(false);
  const [vaultRecover, setVaultRecover] = useState(false);
  const settingsReady = useRef(false);
  const continuousRef = useRef(false);
  const promptAssistUsedRef = useRef(false);
  const completedJobRef = useRef("");
  const submitJobRef = useRef<(assist: boolean) => Promise<void>>(async () => undefined);
  const oldAspect = useRef(DEFAULT_OPTIONS.width / DEFAULT_OPTIONS.height);

  const legacy = useMemo(() => `${window.location.origin}/?ui=legacy`, []);
  const imageModels = useMemo<GenerationModelOption[]>(() => instances
    .filter(item => item.engine === "comfy" && !isVideoModel(item))
    .map(item => ({ id: item.id, family: item.family, name: item.name, ready: item.ready, generationDefaults: item.generation_defaults })), [instances]);
  const videoModels = useMemo<GenerationModelOption[]>(() => {
    const selected = instances.filter(isVideoModel);
    const supported: GenerationModelOption[] = [];
    for (const family of ["wan22", "video"]) {
      const related = selected.filter(item => family === "wan22"
        ? item.family.toLowerCase().includes("wan") || item.id === family
        : (item.family.toLowerCase().includes("video") && !item.family.toLowerCase().includes("wan")) || item.id === family);
      if (related.length) supported.push({ id: family, family, name: related[0].name, ready: related.some(item => item.ready) });
    }
    return supported;
  }, [instances]);
  const selectedImage = instances.find(item => item.id === options.imageModelId);
  const currentFamily = options.mode === "image" ? selectedImage?.family ?? "" : options.videoModelId;
  const referenceCount = options.mode === "video" && options.videoModelId === "wan22" ? 0 : files.length;
  const busy = Boolean(job && ["queued", "running", "stopping"].includes(job.status));
  const jobStatus = loadingError || (busy ? job?.status === "queued" ? "Sırada bekliyor" : job?.message || "Üretiliyor" : job?.status === "done" ? "Üretim tamamlandı" : job?.status === "error" ? job.message || "Üretim başarısız" : notice || "Hazır");
  const statusPercent = job?.progress == null ? null : Math.round(job.progress * 100);

  const refresh = useCallback(async () => {
    if (!embedded) setPhase("loading");
    setLoadingError("");
    try {
      if (!embedded) {
        const setup = await api.setup();
        if (setup.kurulu === false) { setPhase("setup"); return; }
        try { await api.me(); }
        catch (reason) { if (reason instanceof Error && reason.message.includes("401")) { setPhase("login"); return; } throw reason; }
        const vault = await api.vault();
        if (!vault.acik) { setVaultMissing(vault.kasa_var === false); setVaultRecover(vault.kurtarma === true); setPhase("vault"); return; }
      }
      const [status, settingsResult] = await Promise.all([api.status(), api.settings().catch(() => ({} as JsonRecord))]);
      const modelList = Array.isArray(status.model_instances) ? status.model_instances as ModelInstance[] : [];
      const llms = Array.isArray(status.llm_models) ? status.llm_models as JsonRecord[] : [];
      const settings = (settingsResult.ayarlar ?? settingsResult) as JsonRecord;
      const uiSettings = settings.ui && typeof settings.ui === "object" ? settings.ui as JsonRecord : {};
      setAutoOpenResult(uiSettings.auto_open_result !== false);
      const savedForm = (settings.form ?? {}) as JsonRecord;
      setInstances(modelList);
      setLlmModels(llms.map(item => ({ id: String(item.id ?? ""), name: String(item.ad ?? item.label ?? item.id ?? "LLM"), ready: Boolean(item.hazir) })).filter(item => item.id));
      const imageId = savedInstance(savedForm.model_instance ?? savedForm.image_model, modelList, item => item.engine === "comfy" && !isVideoModel(item));
      const savedVideoId = String(savedForm.video_model_instance ?? "");
      const videoId = savedVideoId === "video" || savedVideoId === "wan22" ? savedVideoId : "wan22";
      const storedLoras = Array.isArray(savedForm.loras) ? savedForm.loras as Array<{ id?: string; weight?: number }> : [];
      const storedWeights = Object.fromEntries(storedLoras.filter(item => typeof item.id === "string").map(item => [String(item.id), Number(item.weight ?? 1)]));
      const savedAspect = Number(savedForm.aspect_ratio);
      const width = Number(savedForm.width ?? 1024), height = Number(savedForm.height ?? 1024);
      const selectedWorkflow = modelList.find(item => item.id === imageId)?.generation_defaults ?? {};
      const nextOptions: GenerationOptionsValue = {
        ...DEFAULT_OPTIONS,
        imageModelId: imageId,
        videoModelId: videoId,
        width: Number.isFinite(width) && width > 0 ? width : 1024,
        height: Number.isFinite(height) && height > 0 ? height : 1024,
        resolutionPreset: `${width}x${height}`,
        aspectLocked: Number.isFinite(savedAspect) ? savedAspect > 0 : true,
        aspectMode: savedForm.aspect_mode === "preset" || savedForm.aspect_mode === "custom" ? savedForm.aspect_mode : "auto",
        aspectPreset: typeof savedForm.aspect_preset === "string" && savedForm.aspect_preset ? savedForm.aspect_preset : "1:1",
        aspectCustomW: Number(savedForm.aspect_custom_w) > 0 ? Number(savedForm.aspect_custom_w) : 16,
        aspectCustomH: Number(savedForm.aspect_custom_h) > 0 ? Number(savedForm.aspect_custom_h) : 9,
        scaleToMax: typeof savedForm.max_olcek === "boolean" ? savedForm.max_olcek : true,
        referenceMaxSide: Number(savedForm.max_side ?? 1536),
        videoSeconds: Number(savedForm.suresn ?? 0.5), videoFps: Number(savedForm.fps ?? 8),
        videoMaxSide: Number(savedForm.video_max_side ?? 320),
        videoProfile: (savedForm.video_profile === "normal" ? "normal" : savedForm.video_profile === "fast" ? "fast" : "quality"),
        steps: Number(savedForm.steps ?? selectedWorkflow.steps ?? settings.uretim_varsayilan_steps ?? 9),
        seed: Number(savedForm.seed ?? settings.uretim_varsayilan_seed ?? -1),
        cfg: Number(savedForm.cfg ?? selectedWorkflow.cfg ?? 1), sampler: String(savedForm.sampler ?? selectedWorkflow.sampler ?? "dpmpp_2m_sde"),
        fluxBbox: Boolean(savedForm.flux3_bbox_mode), kreaEditStrength: Number(savedForm.edit_strength ?? 0.65),
        promptAssist: Boolean(settings.uretim_prompt_destek), promptTranslate: Boolean(settings.uretim_prompt_ceviri),
        promptEdit: Boolean(settings.uretim_prompt_duzenle), promptRepeat: Boolean(settings.uretim_prompt_tekrar),
        llmModelId: String(settings.uretim_llm_model ?? ""),
        loraWeights: Object.keys(storedWeights).length ? storedWeights : {},
        imageEnhance: Boolean((savedForm.enhance_after as JsonRecord | undefined)?.enabled && (savedForm.enhance_after as JsonRecord).type === "image"),
        imageEnhanceMethod: String((savedForm.enhance_after as JsonRecord | undefined)?.preset ?? "skin"),
        imageEnhanceScale: Number((savedForm.enhance_after as JsonRecord | undefined)?.scale ?? 2),
        videoEnhance: Boolean((savedForm.enhance_after as JsonRecord | undefined)?.enabled && (savedForm.enhance_after as JsonRecord).type === "video"),
        videoEnhanceMethod: String((savedForm.enhance_after as JsonRecord | undefined)?.preset ?? "seedvr2_fp8"),
        videoEnhanceScale: Number((savedForm.enhance_after as JsonRecord | undefined)?.scale ?? 2),
        videoFpsMultiplier: Number((savedForm.enhance_after as JsonRecord | undefined)?.fps_multiplier ?? 2),
        continuous: Boolean(settings.uretim_kesintisiz),
      };
      if (!nextOptions.llmModelId) nextOptions.llmModelId = String(llms.find(item => item.hazir)?.id ?? llms[0]?.id ?? "");
      setOptions(nextOptions);
      oldAspect.current = nextOptions.width / Math.max(1, nextOptions.height);
      setPrompt(typeof savedForm.prompt === "string" && !initialPrompt ? savedForm.prompt : initialPrompt);
      setNegative(typeof savedForm.negatif === "string" && !initialNegative ? savedForm.negatif : initialNegative);
      settingsReady.current = true;
      setSettingsLoaded(true);
      setPhase("ready");
    } catch (reason) {
      setLoadingError(reason instanceof Error ? reason.message : "Sunucuya bağlanılamadı.");
      setPhase("error");
    }
  }, [api, embedded]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { if (initialPrompt) setPrompt(initialPrompt); }, [initialPrompt]);
  useEffect(() => { if (initialNegative) setNegative(initialNegative); }, [initialNegative]);
  useEffect(() => { if (referenceFile) setFiles(current => current.length ? [referenceFile, ...current.slice(1)] : [referenceFile]); }, [referenceFile]);
  useEffect(() => {
    if (!initialPreset || !Object.keys(initialPreset).length || !instances.length) return;
    setPrompt(current => typeof initialPreset.prompt === "string" ? initialPreset.prompt : current);
    setNegative(current => typeof initialPreset.negative === "string" ? initialPreset.negative : current);
    setOptions(current => {
      const next = { ...current };
      const presetModel = typeof initialPreset.model === "string" ? initialPreset.model : "";
      const presetWorkflow = String(initialPreset.workflow ?? "");
      if (presetWorkflow === "video") next.mode = "video";
      else if (presetWorkflow) next.mode = "image";
      if (next.mode === "image" && presetModel) {
        const presetId = savedInstance(presetModel, instances, item => item.engine === "comfy" && !isVideoModel(item));
        if (presetId) next.imageModelId = presetId;
      }
      const presetVideoId = String(initialPreset.video_model_instance ?? (next.mode === "video" ? presetModel : ""));
      if (next.mode === "video" && ["video", "wan22"].includes(presetVideoId)) next.videoModelId = presetVideoId;
      for (const [key, property] of [["steps", "steps"], ["cfg", "cfg"], ["width", "width"], ["height", "height"], ["max_side", "referenceMaxSide"]] as const) {
        const value = Number(initialPreset[key]);
        if (Number.isFinite(value) && value > 0) Object.assign(next, { [property]: value });
      }
      if (typeof initialPreset.sampler === "string") next.sampler = initialPreset.sampler;
      if (typeof initialPreset.max_olcek === "boolean") next.scaleToMax = initialPreset.max_olcek;
      if (typeof initialPreset.video_profile === "string" && ["fast", "quality", "normal"].includes(initialPreset.video_profile)) next.videoProfile = initialPreset.video_profile as GenerationOptionsValue["videoProfile"];
      const videoSeconds = Number(initialPreset.suresn), videoFps = Number(initialPreset.fps), videoMaxSide = Number(initialPreset.video_max_side);
      if (Number.isFinite(videoSeconds) && videoSeconds > 0) next.videoSeconds = videoSeconds;
      if (Number.isFinite(videoFps) && videoFps > 0) next.videoFps = videoFps;
      if (Number.isFinite(videoMaxSide) && videoMaxSide > 0) next.videoMaxSide = videoMaxSide;
      if (Array.isArray(initialPreset.loras)) {
        next.loraWeights = Object.fromEntries((initialPreset.loras as Array<{ id?: unknown; weight?: unknown }>)
          .filter(item => typeof item?.id === "string" && Number.isFinite(Number(item.weight)))
          .map(item => [String(item.id), Number(item.weight)]));
      }
      if (Number.isFinite(next.width) && Number.isFinite(next.height)) next.resolutionPreset = `${next.width}x${next.height}`;
      return next;
    });
  }, [initialPreset, instances]);

  useEffect(() => {
    if (!currentFamily || options.mode !== "image") { setLoras([]); return; }
    let active = true;
    api.get<JsonRecord>(`/api/loras?model=${encodeURIComponent(currentFamily)}`).then(result => {
      if (!active) return;
      const list = Array.isArray(result.loras) ? result.loras as JsonRecord[] : [];
      const normalized = list.map(item => ({ id: String(item.id ?? ""), name: String(item.name ?? item.id ?? "LoRA"), ready: Boolean(item.hazir), defaultWeight: Number(item.weight ?? 1), weight: Number(item.weight ?? 1), default_selected: Boolean(item.default_selected) })).filter(item => item.id);
      setLoras(normalized);
      setOptions(current => {
        const selected = Object.keys(current.loraWeights).length ? current.loraWeights : Object.fromEntries(normalized.filter(item => item.default_selected).map(item => [item.id, item.defaultWeight]));
        return { ...current, loraWeights: selected };
      });
    }).catch(() => { if (active) setLoras([]); });
    return () => { active = false; };
  }, [api, currentFamily, options.mode]);

  useEffect(() => {
    if (!settingsLoaded || !settingsReady.current) return;
    const timer = window.setTimeout(() => {
      const image = instances.find(item => item.id === options.imageModelId);
      const enhance = options.mode === "image" ? options.imageEnhance : options.videoEnhance;
      const form = {
        prompt, negatif: negative, model: image?.family ?? "auto", image_model: image?.family ?? "auto", model_instance: image?.id ?? "",
        flux3_bbox_mode: options.fluxBbox, edit_strength: options.kreaEditStrength,
        max_side: files.length ? options.referenceMaxSide : Math.max(options.width, options.height), max_olcek: options.scaleToMax,
        width: options.width, height: options.height, video_max_side: options.videoMaxSide,
        steps: options.steps, cfg: options.cfg, sampler: options.sampler, seed: options.seed,
        workflow: options.mode === "video" ? "video" : files.length > 1 ? "cift" : "tek",
        suresn: options.videoSeconds, fps: options.videoFps, video_profile: options.videoProfile,
        video_model_instance: options.videoModelId, aspect_ratio: effectiveAspectRatio(options) ?? (options.aspectLocked ? options.width / Math.max(1, options.height) : null),
        aspect_mode: options.aspectMode, aspect_preset: options.aspectPreset, aspect_custom_w: options.aspectCustomW, aspect_custom_h: options.aspectCustomH,
        loras: Object.entries(options.loraWeights).map(([id, weight]) => ({ id, weight })),
        enhance_after: enhance ? { enabled: true, type: options.mode, preset: options.mode === "image" ? options.imageEnhanceMethod : options.videoEnhanceMethod,
          scale: options.mode === "image" ? options.imageEnhanceScale : options.videoEnhanceScale,
          fps_multiplier: options.mode === "video" ? options.videoFpsMultiplier : 1 } : null,
      };
      void api.post("/api/ayarlar", {
        form, uretim_prompt_destek: options.promptAssist, uretim_prompt_duzenle: options.promptEdit,
        uretim_prompt_ceviri: options.promptTranslate, uretim_prompt_tekrar: options.promptRepeat,
        uretim_kesintisiz: options.continuous, uretim_llm_model: options.llmModelId,
      }).then(() => setNotice("Ayarlar kaydedildi.")).catch(reason => setLoadingError(reason instanceof Error ? reason.message : "Üretim ayarları kaydedilemedi."));
    }, 650);
    return () => window.clearTimeout(timer);
  }, [api, files.length, instances, negative, options, prompt, settingsLoaded]);

  const queueJob = useCallback(async (assist: boolean, override?: { prompt?: string; negative?: string; files?: File[] }) => {
    const activePrompt = override?.prompt ?? prompt;
    const activeNegative = override?.negative ?? negative;
    const activeFiles = override?.files ?? files;
    const activeReferenceCount = options.mode === "video" && options.videoModelId === "wan22" ? 0 : activeFiles.length;
    if (!activePrompt.trim()) return;
    const selected = options.mode === "image" ? instances.find(item => item.id === options.imageModelId) : instances.find(item => options.videoModelId === "wan22"
      ? (item.family.toLowerCase().includes("wan") || item.id === "wan22")
      : ((item.family.toLowerCase().includes("video") && !item.family.toLowerCase().includes("wan")) || item.id === "video"));
    if (!selected?.ready) { setLoadingError("Önce hazır bir model seç."); setControlsOpen(true); return; }
    if (options.mode === "video" && options.videoModelId === "wan22" && activeFiles.length) { setLoadingError("Wan 2.2 metinden video üretir. Referans fotoğraflarını kaldır veya MiniMax H3 seç."); setControlsOpen(true); return; }
    setLoadingError("");
    const toBase64 = (file: File) => new Promise<string>((resolve, reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || ""); reader.onerror = reject; reader.readAsDataURL(file);
    });
    try {
      if (activeFiles.some(file => !/^image\/(jpeg|png|webp)$/i.test(file.type) || file.size > 25 * 1024 * 1024)) {
        throw new Error("Yalnızca JPEG, PNG veya WebP türünde ve 25 MB'dan küçük referans görselleri ekleyebilirsin.");
      }
      const [image, image2] = await Promise.all([activeFiles[0] ? toBase64(activeFiles[0]) : "", activeFiles[1] ? toBase64(activeFiles[1]) : ""]);
      const requestedLoras = Object.entries(options.loraWeights).map(([id, weight]) => ({ id, weight }));
      const enhanceEnabled = options.mode === "image" ? options.imageEnhance : options.videoEnhance;
      const payload: JsonRecord = {
        prompt: activePrompt, negative: activeNegative, model: options.mode === "image" ? selected.family : "auto",
        image_model: options.mode === "image" ? selected.family : "auto",
        model_instance: options.mode === "image" ? selected.id : null,
        llm_model: options.llmModelId || undefined,
        width: options.width, height: options.height,
        max_side: activeReferenceCount ? options.referenceMaxSide : Math.max(options.width, options.height),
        max_olcek: options.scaleToMax, video_max_side: options.videoMaxSide,
        video_profile: options.videoProfile === "fast" ? "fast" : options.videoProfile,
        video_model_instance: options.mode === "video" ? options.videoModelId : null,
        flux3_bbox_mode: options.fluxBbox, edit_strength: options.kreaEditStrength,
        steps: options.steps, cfg: options.cfg, sampler: options.sampler, seed: options.seed,
        workflow: options.mode === "video" ? "video" : activeFiles.length > 1 ? "cift" : "tek",
        image_base64: image, image2_base64: image2,
        image_mime: activeFiles[0]?.type || "image/jpeg", image2_mime: activeFiles[1]?.type || "image/jpeg",
        is_tipi: options.mode === "video" ? "video-uretim" : activeReferenceCount ? "goruntu-duzenleme" : "goruntu-uretim",
        suresn: options.videoSeconds, fps: options.videoFps,
        prompt_destek: assist, prompt_ceviri: options.mode === "image" && options.promptTranslate,
        enhance_after: enhanceEnabled ? { enabled: true, type: options.mode,
          preset: options.mode === "image" ? options.imageEnhanceMethod : options.videoEnhanceMethod,
          scale: options.mode === "image" ? options.imageEnhanceScale : options.videoEnhanceScale,
          fps_multiplier: options.mode === "video" ? options.videoFpsMultiplier : 1 } : null,
        loras: options.mode === "image" ? requestedLoras : [],
      };
      const response = await api.post<JsonRecord>("/api/kuyruk", payload);
      const id = String(response.is_id ?? response.id ?? "");
      if (!id) throw new Error("Sunucu iş numarası döndürmedi.");
      setJob({ id, status: "queued", progress: 0, message: "İstek kuyruğa alındı" });
      if (assist) promptAssistUsedRef.current = true;
    } catch (reason) { setLoadingError(reason instanceof Error ? reason.message : "İstek gönderilemedi."); continuousRef.current = false; }
  }, [api, files, instances, options, prompt]);
  submitJobRef.current = queueJob;

  useEffect(() => {
    if (!registerQuickGenerate) return;
    registerQuickGenerate((nextPrompt, nextNegative, nextFiles, dims) => {
      setPrompt(nextPrompt);
      setNegative(nextNegative);
      setFiles(nextFiles);
      if (dims?.width && dims?.height) setOptions(current => ({ ...current, width: dims.width!, height: dims.height!, resolutionPreset: `${dims.width}x${dims.height}` }));
      continuousRef.current = false;
      promptAssistUsedRef.current = false;
      void queueJob(false, { prompt: nextPrompt, negative: nextNegative, files: nextFiles });
    });
    return () => registerQuickGenerate(null);
  }, [queueJob, registerQuickGenerate]);

  useEffect(() => {
    if (phase !== "ready" || !job?.id || !["queued", "running", "stopping"].includes(job.status)) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const data = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(job.id)}`);
        if (cancelled) return;
        const progress = data.ilerleme as JsonRecord | undefined;
        const state = String(data.durum ?? "");
        const status = state === "kuyrukta" ? "queued" : state === "calisiyor" ? "running" : state === "bitti" ? "done" : state === "hata" ? "error" : state === "durduruldu" ? "cancelled" : state;
        const raw = Number(progress?.oran ?? 0);
        const next: Job = { ...job, status, progress: raw > 1 ? raw / 100 : raw, message: String(data.hata ?? progress?.calisan ?? (state === "kuyrukta" ? "Sırada bekliyor" : "Üretiliyor")), result: data.sonuc as JsonRecord | undefined };
        setJob(next);
        if (status === "done" && autoOpenResult && next.result && completedJobRef.current !== job.id) {
          completedJobRef.current = job.id;
          setJob(next);
        }
        if (status === "done" && next.result && mediaOf(next.result).src) setStageResult(next.result);
        if (["done", "error", "cancelled"].includes(status) && status !== "done") continuousRef.current = false;
        if (status === "done" && continuousRef.current && completedJobRef.current !== job.id) {
          completedJobRef.current = job.id;
          window.setTimeout(() => {
            if (continuousRef.current) void submitJobRef.current(options.promptAssist && options.promptRepeat && promptAssistUsedRef.current);
          }, 250);
        }
      } catch (reason) { if (!cancelled) setJob({ ...job, message: reason instanceof Error ? reason.message : "İş durumu alınamadı." }); }
    };
    void poll(); const timer = window.setInterval(() => void poll(), 1200);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [api, autoOpenResult, job?.id, job?.status, options.promptAssist, options.promptRepeat, phase]);

  const submit = () => {
    if (options.promptEdit && onOpenPromptStudio) { onOpenPromptStudio(prompt, true, negative, promptPresetDefaults()); return; }
    continuousRef.current = options.continuous;
    promptAssistUsedRef.current = false;
    completedJobRef.current = "";
    void queueJob(options.promptAssist);
  };

  const promptPresetDefaults = () => ({
    model: options.mode === "image" ? selectedImage?.family ?? "auto" : options.videoModelId,
    workflow: options.mode === "video" ? "video" : "otomatik",
    steps: options.steps, cfg: options.cfg, sampler: options.sampler,
    width: options.width, height: options.height,
    max_side: referenceCount ? options.referenceMaxSide : Math.max(options.width, options.height),
    max_olcek: options.scaleToMax,
    video_model_instance: options.videoModelId, video_profile: options.videoProfile,
    video_max_side: options.videoMaxSide, suresn: options.videoSeconds, fps: options.videoFps,
    image_model: selectedImage?.family ?? "auto", model_instance: selectedImage?.id ?? "",
    loras: Object.entries(options.loraWeights).map(([id, weight]) => ({ id, weight })),
  });
  const cancel = async () => {
    continuousRef.current = false;
    if (!job?.id) return;
    try { await api.post("/api/is/iptal", { is_id: job.id }); setJob({ ...job, status: "stopping", message: "Durdurma isteği gönderildi" }); }
    catch (reason) { setLoadingError(reason instanceof Error ? reason.message : "İş durdurulamadı."); }
  };

  const openHistoryItem = (item: ProductionHistoryItem) => {
    const isVideo = item.tur === "video";
    const videoUrl = isVideo ? item.url : undefined;
    setOptions(current => ({ ...current, mode: isVideo ? "video" : "image" }));
    const historyJob: Job = {
      id: item.kayit || `history-${item.dosya || item.url}`,
      status: "done",
      progress: 1,
      message: "Üretim geçmişinden açıldı.",
      result: {
        ...(isVideo ? { video_url: videoUrl } : { gorseller: [item.url] }),
        video_poster_url: item.video_poster_url,
        model: item.model,
        prompt: item.prompt,
        negative: item.negative,
        seed: item.seed,
        steps: item.steps,
        cfg: item.cfg,
        sampler: item.sampler,
        width: item.width,
        height: item.height,
        tarih: item.tarih,
        gecmis: item.kayit,
        gecmis_dosyalar: item.dosya ? [item.dosya] : [],
      },
    };
    setJob(historyJob);
    if (historyJob.result) setStageResult(historyJob.result);
    if (fullscreenImage && !isVideo) setFullscreenImage(item.url);
  };

  const changeOptions = (patch: Partial<GenerationOptionsValue>) => {
    setOptions(current => {
      const next = { ...current, ...patch };
      if (patch.imageModelId !== undefined && patch.imageModelId !== current.imageModelId) {
        const defaults = instances.find(item => item.id === patch.imageModelId)?.generation_defaults ?? {};
        if (typeof defaults.steps === "number") next.steps = defaults.steps;
        if (typeof defaults.cfg === "number") next.cfg = defaults.cfg;
        if (typeof defaults.sampler === "string") next.sampler = defaults.sampler;
      }
      if (patch.width !== undefined && next.aspectLocked) { next.height = Math.max(16, Math.round(patch.width / Math.max(oldAspect.current, 0.01) / 16) * 16); }
      if (patch.height !== undefined && next.aspectLocked) { next.width = Math.max(16, Math.round(patch.height * oldAspect.current / 16) * 16); }
      if (patch.promptAssist) next.promptTranslate = false;
      if (patch.promptTranslate) next.promptAssist = false;
      if (patch.width !== undefined || patch.height !== undefined) oldAspect.current = next.width / Math.max(1, next.height);
      return next;
    });
  };

  const stepHistory = async (direction: -1 | 1) => {
    if (steppingHistory.current) return;
    const record = job?.result?.gecmis;
    const file = Array.isArray(job?.result?.gecmis_dosyalar) ? job.result.gecmis_dosyalar[0] : undefined;
    if (!record) return;
    steppingHistory.current = true;
    try {
      let page = 1;
      let previous: ProductionHistoryItem | undefined;
      let found = false;
      while (true) {
        const data = await api.get<{ kayitlar?: ProductionHistoryItem[]; toplam?: number }>(`/api/gecmis?sayfa=${page}&adet=100`);
        const items = data.kayitlar ?? [];
        for (const item of items) {
          if (item.tur === "video") continue;
          if (found && direction === 1) { openHistoryItem(item); return; }
          if (item.kayit === record && (!file || item.dosya === file)) {
            if (direction === -1) { if (previous) openHistoryItem(previous); return; }
            found = true;
          }
          previous = item;
        }
        if (!items.length || page * 100 >= Number(data.toplam ?? items.length)) break;
        page += 1;
      }
    } catch { setLoadingError("Geçmişteki diğer görseller alınamadı."); }
    finally { steppingHistory.current = false; }
  };
  if (phase !== "ready") return <AuthGate phase={phase} refresh={() => void refresh()} api={api} vaultMissing={vaultMissing} vaultRecover={vaultRecover}/>;
  const canOpenHistoryItem = Boolean(job && job.status === "done" && (job.result?.gecmis || job.result?.gecmis_dosyalar));
  const displayedResult = (mediaOf(job?.result).src ? job?.result : stageResult) ?? {};
  const currentImage = mediaOf(displayedResult).src;
  const heading = <div className="workspace-heading production-top-heading"><button type="button" className="production-history-toggle" aria-expanded={historyOpen} aria-controls="production-history-panel" onClick={() => setHistoryOpen(true)}><Clock3 size={14}/><span>Geçmiş</span></button><div className="production-top-modes" role="group" aria-label="Üretim türü"><button type="button" aria-label="Görsel" title="Görsel" aria-pressed={options.mode === "image"} onClick={() => changeOptions({ mode: "image" })}><Image size={16}/></button><button type="button" aria-label="Video" title="Video" aria-pressed={options.mode === "video"} onClick={() => changeOptions({ mode: "video" })}><Video size={16}/></button></div><span className="production-heading-model" title={options.mode === "image" ? selectedImage?.name : videoModels.find(model => model.id === options.videoModelId)?.name}>{options.mode === "image" ? selectedImage?.name ?? "Model seçilmedi" : videoModels.find(model => model.id === options.videoModelId)?.name ?? "Video modeli seçilmedi"}{(options.mode === "image" ? selectedImage?.ready : videoModels.find(model => model.id === options.videoModelId)?.ready) === false && <small> · hazır değil</small>}</span></div>;
  return <main id="production" className={`production-main production-main--workspace${historyOpen ? " has-open-history" : ""}`}>
    {headerTarget ? createPortal(heading, headerTarget) : heading}
    <div className={`workspace-grid workspace-grid--integrated${historyOpen ? " has-history" : ""}`}>
      <ProductionHistory api={api} open={historyOpen} onClose={() => setHistoryOpen(false)} onSelect={openHistoryItem}/>
      <div className="workspace-center">
        <MediaCanvas mode={options.mode} job={job} fallback={stageResult} onStep={direction => void stepHistory(direction)} onOpenFullscreen={() => setFullscreenImage(String(currentImage ?? ""))}/>
        {canOpenHistoryItem && <section className="production-details" aria-label="Görsel ve üretim bilgileri"><h2>Görsel bilgisi</h2><dl>{([["Prompt", job?.result?.prompt], ["Negatif prompt", job?.result?.negative], ["Model", job?.result?.model], ["Tarih", job?.result?.tarih], ["Genişlik", job?.result?.width], ["Yükseklik", job?.result?.height], ["Seed", job?.result?.seed], ["Adımlar", job?.result?.steps], ["CFG", job?.result?.cfg], ["Örnekleyici", job?.result?.sampler]] as Array<[string, unknown]>).filter(([, value]) => value !== undefined && value !== null && value !== "").map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{String(value)}</dd></div>)}</dl></section>}
      </div>
    </div>
    <Composer mode={options.mode} prompt={prompt} setPrompt={setPrompt} busy={busy} onSubmit={submit} onCancel={() => void cancel()} files={files} setFiles={setFiles} allowReferences={options.mode === "image" || options.videoModelId !== "wan22"} onOpenLibrary={onOpenLibrary} onOpenSettings={() => setControlsOpen(true)} status={jobStatus} progress={statusPercent} notice={notice} error={loadingError}/>
    <GenerationOptions value={options} onChange={changeOptions} imageModels={imageModels} videoModels={videoModels} llmModels={llmModels} loras={loras} referenceCount={referenceCount} negativePrompt={negative} onNegativePromptChange={setNegative} open={controlsOpen} onClose={() => setControlsOpen(false)}/>
    {fullscreenImage && <ImageFullscreen src={fullscreenImage} onClose={() => setFullscreenImage("")} onStep={direction => void stepHistory(direction)}/>}
    {!embedded && <footer className="workspace-footer"><span>Çalışma alanı</span><a href={legacy}>Önceki arayüz ↗</a></footer>}
  </main>;
}
