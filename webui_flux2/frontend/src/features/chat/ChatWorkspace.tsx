import { imageClickZone } from "../../ui/imageNavigation";
import { useOverlayScrollLock, useSwipeToClose } from "../../ui/overlay";
import { useWorkspaceActive } from "../../ui/WorkspaceShell";
import { ImageFullscreen } from "../../ui/ImageFullscreen";
import { notify } from "../../ui/notify";
import { WorkspaceHeader } from "../../ui/WorkspaceShell";
import { useCallback, useEffect, useMemo, useRef, useState, type ClipboardEvent, type DragEvent, type ReactNode } from "react";
import { ArrowUp, History, Image, LoaderCircle, MessageSquarePlus, SlidersHorizontal, Square, X } from "lucide-react";
import type { JsonRecord, ProductionApi } from "../../lib/api/client";
import "./ChatWorkspace.css";

type ChatRole = "user" | "assistant";
type ChatImage = { name: string; dataUrl: string };
type ChatMessage = { role: ChatRole; content: string; images?: string[]; thinking?: string; requestExtra?: JsonRecord };
type SavedChat = { id: string; baslik?: string; mesajlar?: ChatMessage[]; guncelleme?: string };
type ModelOption = { id: string; ad: string; hazir?: boolean; gorsel_hazir?: boolean; tuning_defaults?: { context?: number } };
type JobState = "queued" | "running" | "stopping" | "done" | "error" | "cancelled";
type ActiveJob = { id: string; state: JobState; message: string };
type LibraryImage = { ad: string; url: string; thumb?: string };
type LiveMetrics = { tokens?: number; tokensPerSecond?: number; elapsedSeconds?: number };
type MarkdownBlock =
  | { type: "paragraph" | "quote"; text: string }
  | { type: "heading"; level: 1 | 2 | 3; text: string }
  | { type: "list"; ordered: boolean; items: string[] }
  | { type: "code"; language: string; text: string };

const MAX_IMAGES = 6;
const MAX_IMAGE_BYTES = 6 * 1024 * 1024;
const PROMPT_CONVERSION_INSTRUCTION = 'Bu sohbette konuşulan son konuyu, fotoğraf üretimi için kullanılacak ayrıntılı ve uzun bir üretim promptuna dönüştür. Konunun özünü ve kullanıcının niyetini koru; sohbette geçen ayrıntıları prompta taşı. Prompt İngilizce, tek paragraf ve üretmeye hazır olsun; sahne, kompozisyon, kamera, ışık, renk paleti, malzeme/doku, stil ve ruh hali ayrıntılarını içersin. Promptun bittiği yerde ayrı bir satırda yalnızca "Aspect ratio: Genişlik:Yükseklik" biçiminde, bu sahne için önerdiğin en uygun en-boy oranını yaz (örn. Aspect ratio: 16:9). Başka açıklama ekleme.';

interface Props {
  api: ProductionApi;
  initialModel?: string;
  onPromptFromChat?: (prompt: string) => void;
}

export function messageText(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.filter((part) => part && typeof part.text === "string").map((part) => part.text).join("\n");
  return "";
}

export function estimateContextTokens(messages: ChatMessage[], pendingText = "", pendingImages = 0): number {
  return messages.reduce((total, message) => total + Math.ceil(message.content.length / 4) + (message.images?.length ?? 0) * 320 + 48, 0)
    + Math.ceil(pendingText.length / 4) + pendingImages * 320;
}

function storedModel(): string {
  try { return sessionStorage.getItem("sohbet_llm_model") || ""; } catch { return ""; }
}

export function restoreSavedMessage(message: ChatMessage & { resim?: string }): ChatMessage {
  const content = message.content as unknown;
  const imageParts = Array.isArray(content) ? content.flatMap((part) => {
    if (!part || typeof part !== "object") return [];
    const item = part as { type?: unknown; image_url?: { url?: unknown } };
    const url = item.type === "image_url" ? item.image_url?.url : undefined;
    return typeof url === "string" ? [url] : [];
  }) : [];
  return { ...message, content: messageText(content), images: imageParts.length ? imageParts : typeof message.resim === "string" ? [message.resim] : message.images };
}

export function acceptedChatFiles(files: FileList | File[], alreadyAttached: number) {
  const accepted: File[] = [];
  const errors: string[] = [];
  let slots = Math.max(0, MAX_IMAGES - alreadyAttached);
  for (const file of Array.from(files)) {
    if (!file.type.startsWith("image/")) continue;
    if (file.size > MAX_IMAGE_BYTES) { errors.push(`${file.name}: Görsel 6 MB sınırını aşıyor.`); continue; }
    if (slots <= 0) { errors.push("Bir mesaja en fazla 6 görsel eklenebilir."); continue; }
    accepted.push(file); slots -= 1;
  }
  return { accepted, errors };
}

function apiMessages(messages: ChatMessage[]) {
  return messages.slice(-40).map((message) => ({ role: message.role, content: message.images?.length ? [
    { type: "text", text: message.content },
    ...message.images.map((url) => ({ type: "image_url", image_url: { url } })),
  ] : message.content }));
}

function titleFor(chat: SavedChat): string {
  if (chat.baslik?.trim()) return chat.baslik.trim();
  return messageText(chat.mesajlar?.find((message) => message.role === "user")?.content).slice(0, 54) || "Yeni sohbet";
}

function readImages(files: FileList | File[] | null): Promise<ChatImage[]> {
  if (!files?.length) return Promise.resolve([]);
  const selected = Array.from(files).filter((file) => file.type.startsWith("image/")).slice(0, 6);
  return Promise.all(selected.map((file) => new Promise<ChatImage>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, dataUrl: String(reader.result) });
    reader.onerror = () => reject(new Error(`${file.name} okunamadı.`));
    reader.readAsDataURL(file);
  })));
}

function mapJobStatus(value: unknown): JobState {
  if (value === "kuyrukta") return "queued";
  if (value === "calisiyor") return "running";
  if (value === "bitti") return "done";
  if (value === "hata") return "error";
  if (value === "durduruldu") return "cancelled";
  return "running";
}

function positiveNumber(value: unknown): number | undefined {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : undefined;
}

function parseMarkdownBlocks(value: string): MarkdownBlock[] {
  const lines = value.replace(/\r/g, "").split("\n");
  const blocks: MarkdownBlock[] = [];
  let index = 0;
  const isSpecial = (line: string) => /^\s*```/.test(line) || /^#{1,3}\s+/.test(line)
    || /^\s*>/.test(line) || /^\s*(?:[-*+]|\d+[.)])\s+/.test(line);

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }

    const fence = line.match(/^\s*```\s*([\w+#.-]*)\s*$/);
    if (fence) {
      index += 1;
      const code: string[] = [];
      while (index < lines.length && !/^\s*```\s*$/.test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index += 1;
      blocks.push({ type: "code", language: fence[1].toLowerCase(), text: code.join("\n") });
      continue;
    }

    const heading = line.match(/^(#{1,3})\s+(.*)$/);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1].length as 1 | 2 | 3, text: heading[2] });
      index += 1;
      continue;
    }

    if (/^\s*>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^\s*>/.test(lines[index])) quote.push(lines[index++].replace(/^\s*>\s?/, ""));
      blocks.push({ type: "quote", text: quote.join("\n") });
      continue;
    }

    const firstList = line.match(/^\s*(?:([-*+])|(\d+)[.)])\s+(.*)$/);
    if (firstList) {
      const ordered = !!firstList[2];
      const items: string[] = [];
      while (index < lines.length) {
        const item = lines[index].match(/^\s*(?:([-*+])|(\d+)[.)])\s+(.*)$/);
        if (!item || (!!item[2]) !== ordered) break;
        items.push(item[3]);
        index += 1;
      }
      blocks.push({ type: "list", ordered, items });
      continue;
    }

    const paragraph: string[] = [];
    while (index < lines.length && lines[index].trim() && !isSpecial(lines[index])) paragraph.push(lines[index++]);
    if (paragraph.length) blocks.push({ type: "paragraph", text: paragraph.join("\n") });
  }
  return blocks;
}

function safeExternalHref(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch { return null; }
}

function renderInlineMarkdown(value: string, keyPrefix: string): ReactNode[] {
  const result: ReactNode[] = [];
  const tokenPattern = /\*\*\*[^*\n]+\*\*\*|\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`|\*[^*\n]+\*|_[^_\n]+_|\[[^\]\n]+\]\(https?:\/\/[^\s)<>]+\)/g;
  let cursor = 0;
  for (const match of value.matchAll(tokenPattern)) {
    const token = match[0];
    const start = match.index ?? cursor;
    if (start > cursor) result.push(value.slice(cursor, start));
    const key = `${keyPrefix}-${start}`;
    const link = token.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)<>]+)\)$/);
    if (link) {
      const href = safeExternalHref(link[2]);
      result.push(href ? <a key={key} href={href} target="_blank" rel="noopener noreferrer">{link[1]}</a> : link[1]);
    } else if (token.startsWith("***")) result.push(<strong key={key}><em>{token.slice(3, -3)}</em></strong>);
    else if (token.startsWith("**")) result.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith("__")) result.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith("`")) result.push(<code key={key}>{token.slice(1, -1)}</code>);
    else if (token.startsWith("*")) result.push(<em key={key}>{token.slice(1, -1)}</em>);
    else result.push(<em key={key}>{token.slice(1, -1)}</em>);
    cursor = start + token.length;
  }
  if (cursor < value.length) result.push(value.slice(cursor));
  return result;
}

export function ChatMarkdown({ content }: { content: string }) {
  const [copiedCode, setCopiedCode] = useState<number | null>(null);
  const blocks = useMemo(() => parseMarkdownBlocks(content), [content]);

  const copyCode = async (text: string, index: number) => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard is unavailable");
      await navigator.clipboard.writeText(text);
      setCopiedCode(index);
      window.setTimeout(() => setCopiedCode((current) => current === index ? null : current), 1200);
    } catch { setCopiedCode(null); }
  };

  return <div className="chat-markdown">
    {blocks.map((block, index) => {
      const inline = (text: string) => renderInlineMarkdown(text, `block-${index}`);
      if (block.type === "code") return <section className="chat-code-block" key={index}>
        <header>{block.language && <span>{block.language}</span>}<button type="button" aria-label={copiedCode === index ? "Kod kopyalandı" : "Kodu kopyala"} onClick={() => void copyCode(block.text, index)}>{copiedCode === index ? "✓" : "⧉"}</button></header>
        <pre><code>{block.text}</code></pre>
      </section>;
      if (block.type === "heading") {
        if (block.level === 1) return <h1 key={index}>{inline(block.text)}</h1>;
        if (block.level === 2) return <h2 key={index}>{inline(block.text)}</h2>;
        return <h3 key={index}>{inline(block.text)}</h3>;
      }
      if (block.type === "quote") return <blockquote key={index}>{inline(block.text)}</blockquote>;
      if (block.type === "list") {
        const List = block.ordered ? "ol" : "ul";
        return <List key={index}>{block.items.map((item, itemIndex) => <li key={itemIndex}>{inline(item)}</li>)}</List>;
      }
      return <p key={index}>{inline(block.text)}</p>;
    })}
  </div>;
}

export function ChatWorkspace({ api, initialModel }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [savedChats, setSavedChats] = useState<SavedChat[]>([]);
  const [selectedChatId, setSelectedChatId] = useState<string | null>(null);
  const [modelOptions, setModelOptions] = useState<ModelOption[]>([]);
  const [modelId, setModelId] = useState(initialModel || storedModel());
  const [measuredContext, setMeasuredContext] = useState<number | null>(null);
  const [serverContextLimit, setServerContextLimit] = useState(8000);
  const [liveMetrics, setLiveMetrics] = useState<LiveMetrics | null>(null);
  const [draft, setDraft] = useState("");
  const [images, setImages] = useState<ChatImage[]>([]);
  const [activeJob, setActiveJob] = useState<ActiveJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => { if (error) notify(error); }, [error]);
  useEffect(() => { if (notice) notify(notice, "success"); }, [notice]);
  const [search, setSearch] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const active = useWorkspaceActive("chat");
  useOverlayScrollLock(historyOpen && active, "(max-width: 780px)");
  const swipeHistory = useSwipeToClose(() => setHistoryOpen(false));
  const [toolsOpen, setToolsOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [promptFocused, setPromptFocused] = useState(false);
  const [fullscreenImage, setFullscreenImage] = useState("");
  const [imageBusy, setImageBusy] = useState(false);
  const [library, setLibrary] = useState<LibraryImage[]>([]);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const chatSelectionSequence = useRef(0);
  const history = useMemo(() => savedChats.filter((chat) => titleFor(chat).toLocaleLowerCase("tr").includes(search.toLocaleLowerCase("tr"))), [savedChats, search]);
  const selectedModel = modelOptions.find((model) => model.id === modelId);
  const contextLimit = positiveNumber(selectedModel?.tuning_defaults?.context) ?? serverContextLimit;
  const contextUsed = measuredContext ?? estimateContextTokens(messages, draft, images.length);
  const contextPercent = contextLimit > 0 ? Math.min(100, Math.round(contextUsed / contextLimit * 100)) : 0;

  const loadChats = useCallback(async () => {
    const data = await api.post<JsonRecord>("/api/sohbetler", {});
    setSavedChats(Array.isArray(data.sohbetler) ? data.sohbetler as SavedChat[] : []);
  }, [api]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    Promise.all([api.get<JsonRecord>("/api/durum"), api.post<JsonRecord>("/api/sohbetler", {})])
      .then(([status, chats]) => {
        if (!alive) return;
        const options = Array.isArray(status.llm_models) ? status.llm_models as ModelOption[] : [];
        const llm = status.llm && typeof status.llm === "object" ? status.llm as JsonRecord : {};
        setServerContextLimit(positiveNumber(llm.calisan_ctx) ?? positiveNumber(llm.ctx) ?? 8000);
        setModelOptions(options);
        setModelId((current) => initialModel || (options.some(model => model.id === current) ? current : options.find((model) => model.hazir)?.id || options[0]?.id || ""));
        setSavedChats(Array.isArray(chats.sohbetler) ? chats.sohbetler as SavedChat[] : []);
        setError("");
      })
      .catch((reason: unknown) => { if (alive) setError(reason instanceof Error ? reason.message : "Sohbetler yüklenemedi."); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [api, initialModel]);

  useEffect(() => { try { if (modelId) sessionStorage.setItem("sohbet_llm_model", modelId); } catch { /* Browser storage may be disabled. */ } }, [modelId]);

  useEffect(() => {
    let alive = true;
    api.get<JsonRecord>("/api/isler").then((data) => {
      if (!alive) return;
      const jobs = Array.isArray(data.isler) ? data.isler as Array<JsonRecord> : [];
      const job = jobs.filter((item) => item.tur === "llm_chat" && (item.durum === "kuyrukta" || item.durum === "calisiyor")).at(-1);
      if (typeof job?.is_id !== "string") return;
      setMessages((current) => current.length && current.at(-1)?.role === "assistant" ? current : [...current, { role: "assistant", content: "" }]);
      setBusy(true);
      setActiveJob({ id: job.is_id, state: mapJobStatus(job.durum), message: "Devam eden sohbet işi yeniden bağlandı" });
    }).catch(() => { /* Best-effort recovery; chat remains usable if discovery is unavailable. */ });
    return () => { alive = false; };
  }, [api]);

  const newChat = () => {
    if (busy) return;
    chatSelectionSequence.current += 1;
    setLoading(false);
    setSelectedChatId(null);
    setMessages([]);
    setMeasuredContext(null);
    setLiveMetrics(null);
    setDraft("");
    setImages([]);
    setError("");
    setNotice("");
  };

  const selectChat = async (id: string) => {
    if (busy) return;
    const requestSequence = ++chatSelectionSequence.current;
    setLoading(true);
    setError("");
    try {
      const chat = await api.post<SavedChat>(`/api/sohbetler?id=${encodeURIComponent(id)}`, {});
      if (requestSequence !== chatSelectionSequence.current) return;
      setSelectedChatId(chat.id);
      setMessages((chat.mesajlar ?? []).map((message) => restoreSavedMessage(message as ChatMessage & { resim?: string })));
      setMeasuredContext(null);
      setLiveMetrics(null);
      setNotice("");
    } catch (reason) {
      if (requestSequence === chatSelectionSequence.current) setError(reason instanceof Error ? reason.message : "Sohbet açılamadı.");
    } finally {
      if (requestSequence === chatSelectionSequence.current) setLoading(false);
    }
  };

  const deleteChat = async (id: string) => {
    setError("");
    try {
      await api.post("/api/sohbet/sil", { id });
      if (selectedChatId === id) newChat();
      await loadChats();
      setNotice("Sohbet silindi.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Sohbet silinemedi.");
    }
  };

  const cancelJob = async () => {
    if (!activeJob) return;
    setActiveJob({ ...activeJob, state: "stopping", message: "Durdurma isteği gönderiliyor…" });
    try {
      await api.post("/api/is/iptal", { is_id: activeJob.id });
      setActiveJob((job) => job ? { ...job, state: "stopping", message: "Durduruluyor…" } : null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Sohbet durdurulamadı.");
      setActiveJob((job) => job ? { ...job, state: "running", message: "Yanıt bekleniyor" } : null);
    }
  };

  const enqueueChat = async (chatMessages: ChatMessage[], extra: JsonRecord = {}, chatId = selectedChatId) => {
    const queued = await api.post<JsonRecord>("/api/sohbet", {
      mesajlar: apiMessages(chatMessages), yaraticilik: 0.7,
      llm_model: modelId || undefined, sohbet_id: chatId || undefined, ...extra,
    });
    if (typeof queued.is_id !== "string") throw new Error("Sunucu iş numarası döndürmedi.");
    setActiveJob({ id: queued.is_id, state: "queued", message: queued.sira ? `Kuyrukta · sıra ${queued.sira}` : "Yanıt bekleniyor" });
  };

  useEffect(() => {
    if (!activeJob || !["queued", "running", "stopping"].includes(activeJob.state)) return;
    let alive = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const result = await api.get<JsonRecord>(`/api/is/${encodeURIComponent(activeJob.id)}`);
        if (!alive) return;
        const state = mapJobStatus(result.durum);
        const partial = result.sonuc && typeof result.sonuc === "object" ? result.sonuc as JsonRecord : {};
        const progress = result.ilerleme && typeof result.ilerleme === "object" ? result.ilerleme as JsonRecord : {};
        const live = result.llm_canli && typeof result.llm_canli === "object" ? result.llm_canli as JsonRecord : {};
        if (state === "running" && typeof partial.parca === "string") {
          setMessages((current) => current.map((message, index) => index === current.length - 1 && message.role === "assistant"
            ? { ...message, content: partial.parca as string, thinking: typeof partial.dusunme === "string" ? partial.dusunme : message.thinking }
            : message));
        }
        const promptTokens = Number(live.prompt_token ?? partial.prompt_token ?? partial.prompt_tokens);
        if (Number.isFinite(promptTokens) && promptTokens > 0) setMeasuredContext(promptTokens);
        const phaseNames: Record<string, string> = { hazirlik: "Model hazırlanıyor", prompt: "İstek işleniyor", uretim: "Yanıt yazılıyor" };
        const stage = String(progress.calisan ?? phaseNames[String(live.faz ?? "")] ?? (state === "queued" ? "Kuyrukta bekliyor" : "Yanıt hazırlanıyor"));
        const tokenCount = positiveNumber(live.token ?? partial.token);
        const tokensPerSecond = positiveNumber(live.tok_s ?? partial.tok_s);
        const elapsedSeconds = positiveNumber(live.gecen_sn ?? result.gecen ?? (Number(partial.sure_ms) > 0 ? Number(partial.sure_ms) / 1000 : undefined));
        if (tokenCount || tokensPerSecond || elapsedSeconds) setLiveMetrics({ tokens: tokenCount, tokensPerSecond, elapsedSeconds });
        if (state === "done") {
          const answer = String(partial.yanit ?? "");
          const reasoning = typeof partial.reasoning_content === "string" ? partial.reasoning_content : undefined;
          setMessages((current) => current.map((message, index) => index === current.length - 1 && message.role === "assistant"
            ? { ...message, content: answer, thinking: reasoning }
            : message));
          setSelectedChatId(typeof partial.sohbet_id === "string" ? partial.sohbet_id : selectedChatId);
          setBusy(false);
          setActiveJob(null);
          void loadChats();
          return;
        }
        if (state === "error" || state === "cancelled") {
          const message = state === "cancelled" ? "Yanıt durduruldu." : String(result.hata ?? "Sohbet yanıtı alınamadı.");
          setMessages((current) => current.map((item, index) => index === current.length - 1 && item.role === "assistant"
            ? { ...item, content: message }
            : item));
          setBusy(false);
          setActiveJob(null);
          return;
        }
        const queueSuffix = state === "queued" && result.sira ? ` · sıra ${result.sira}` : "";
        setActiveJob((job) => job?.id === activeJob.id ? { ...job, state, message: `${stage}${queueSuffix}` } : job);
      } catch (reason) {
        if (!alive) return;
        setError(reason instanceof Error ? reason.message : "İş durumu okunamadı.");
      } finally {
        if (alive) timer = window.setTimeout(() => void poll(), 700);
      }
    };
    void poll();
    return () => { alive = false; if (timer) window.clearTimeout(timer); };
  }, [activeJob?.id, activeJob?.state, api, loadChats, selectedChatId]);

  const send = async () => {
    if (busy || (!draft.trim() && !images.length)) return;
    setBusy(true);
    setError("");
    setNotice("");
    setMeasuredContext(null);
    setLiveMetrics(null);
    const userText = draft.trim();
    const nextMessages: ChatMessage[] = [...messages, { role: "user", content: userText, images: images.map((image) => image.dataUrl) }];
    setMessages([...nextMessages, { role: "assistant", content: "" }]);
    setDraft("");
    setImages([]);
    try {
      await enqueueChat(nextMessages);
    } catch (reason) {
      setBusy(false);
      setMessages((current) => current.slice(0, -1));
      setError(reason instanceof Error ? reason.message : "Sohbet isteği gönderilemedi.");
    }
  };

  const convertChatToPrompt = async () => {
    if (busy || !messages.length) return;
    setBusy(true); setError(""); setNotice("");
    setMessages((current) => [...current, { role: "assistant", content: "", requestExtra: { ek_talimat: PROMPT_CONVERSION_INSTRUCTION } }]);
    try { await enqueueChat(messages, { ek_talimat: PROMPT_CONVERSION_INSTRUCTION }); }
    catch (reason) {
      setBusy(false); setMessages((current) => current.slice(0, -1));
      setError(reason instanceof Error ? reason.message : "Prompt dönüşümü başlatılamadı.");
    }
  };

  const regenerate = async (index: number) => {
    if (busy || messages[index]?.role !== "assistant") return;
    const before = messages.slice(0, index);
    if (!before.length) return;
    setBusy(true); setError(""); setMeasuredContext(null); setLiveMetrics(null); setMessages([...before, { role: "assistant", content: "" }]);
    try { await enqueueChat(before, messages[index].requestExtra ?? {}, index === messages.length - 1 ? selectedChatId : null); }
    catch (reason) {
      setBusy(false); setMessages(before);
      setError(reason instanceof Error ? reason.message : "Yanıt yeniden üretilemedi.");
    }
  };

  const handleFiles = async (files: FileList | File[] | null) => {
    if (!files?.length) return;
    const { accepted, errors } = acceptedChatFiles(files, images.length);
    if (errors.length) setError(errors.join(" "));
    if (!accepted.length) return;
    setImageBusy(true);
    try {
      const next = await readImages(accepted);
      setImages((current) => [...current, ...next].slice(0, MAX_IMAGES));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Görsel eklenemedi.");
    } finally {
      setImageBusy(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  const openLibrary = async () => {
    const opening = !libraryOpen;
    setLibraryOpen(opening);
    if (!opening) return;
    try {
      const data = await api.get<JsonRecord>("/api/kutuphane");
      setLibrary(Array.isArray(data.fotograflar) ? data.fotograflar as LibraryImage[] : []);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane yüklenemedi."); }
  };

  const selectLibraryImage = async (image: LibraryImage) => {
    if (images.length >= MAX_IMAGES) { setError("Bir mesaja en fazla 6 görsel eklenebilir."); return; }
    setImageBusy(true);
    try {
      const response = await fetch(image.url, { credentials: "same-origin" });
      if (!response.ok) throw new Error("Kütüphane görseli yüklenemedi.");
      const blob = await response.blob();
      if (blob.size > MAX_IMAGE_BYTES) throw new Error("Görsel 6 MB sınırını aşıyor.");
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader(); reader.onload = () => resolve(String(reader.result)); reader.onerror = () => reject(new Error("Görsel okunamadı.")); reader.readAsDataURL(blob);
      });
      setImages((current) => current.length < MAX_IMAGES ? [...current, { name: image.ad, dataUrl }] : current);
      setLibraryOpen(false);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Kütüphane görseli yüklenemedi."); }
    finally { setImageBusy(false); }
  };

  const onPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if ((event.clipboardData.getData("text/plain") || "").trim()) return;
    const files = Array.from(event.clipboardData.items).map((item) => item.getAsFile()).filter((file): file is File => !!file && file.type.startsWith("image/"));
    if (!files.length) return;
    event.preventDefault();
    void handleFiles(files);
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault(); setDragging(false);
    void handleFiles(event.dataTransfer.files);
  };

  return <section className="chat-workspace" aria-label="Sohbet">
    <aside {...swipeHistory} className={`chat-sidebar${historyOpen ? " chat-sidebar--open" : ""}`} aria-label="Sohbet geçmişi">
      <div className="chat-history-toolbar"><button className="chat-icon-btn chat-sidebar__close" onClick={() => setHistoryOpen(false)} aria-label="Sohbet listesini kapat"><X size={17}/></button><label className="chat-search"><span className="sr-only">Sohbet ara</span><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Sohbet ara…" /></label><button className="chat-icon-btn" onClick={newChat} disabled={busy} aria-label="Yeni sohbet">＋</button></div>
      <div className="chat-list" aria-live="polite">
        {loading && <p className="chat-empty">Sohbetler yükleniyor…</p>}
        {!loading && history.length === 0 && <p className="chat-empty">{search ? "Eşleşen sohbet yok." : "Henüz kaydedilmiş sohbet yok."}</p>}
        {history.map((chat) => <div className={`chat-list-item${selectedChatId === chat.id ? " chat-list-item--active" : ""}`} key={chat.id}>
          <button className="chat-list-item__open" onClick={() => { void selectChat(chat.id); setHistoryOpen(false); }} disabled={busy}>
            <span aria-hidden="true">◌</span><span>{titleFor(chat)}</span>
          </button>
          <button className="chat-icon-btn chat-list-item__delete" onClick={() => void deleteChat(chat.id)} aria-label={`${titleFor(chat)} sohbetini sil`} disabled={busy}>×</button>
        </div>)}
      </div>
      <div className="chat-sidebar__foot">Sohbetler bu kullanıcı kasasına kaydedilir.</div>
    </aside>

    <div className="chat-main">
      <WorkspaceHeader section="chat"><button type="button" onClick={() => setHistoryOpen(true)} aria-label="Sohbet geçmişini aç" title="Geçmiş"><History size={15}/></button><button type="button" onClick={newChat} disabled={busy} aria-label="Yeni sohbet" title="Yeni sohbet"><MessageSquarePlus size={15}/></button><select className="chat-header-model" aria-label="Sohbet LLM modeli" value={modelId} onChange={(event) => setModelId(event.target.value)} disabled={busy}>{!modelOptions.length && <option value="">Model yükleniyor</option>}{modelOptions.map(model => <option key={model.id} value={model.id}>{model.ad}{model.hazir ? "" : " · kurulu değil"}</option>)}</select><span className="workspace-header-count" role="progressbar" aria-label="Bağlam kullanımı" aria-valuemin={0} aria-valuemax={100} aria-valuenow={contextPercent} title={`${measuredContext === null ? "Yaklaşık" : "Ölçülen"} bağlam: ${contextUsed} / ${contextLimit} token`}>{contextPercent}%</span></WorkspaceHeader>

      <div className="chat-transcript" aria-live="polite" aria-label="Sohbet mesajları">
        {messages.map((message, index) => <article className={`chat-message chat-message--${message.role}`} key={`${index}-${message.role}`}>
          <div className="chat-message__avatar" aria-hidden="true">{message.role === "assistant" ? "✳" : "S"}</div>
          <div className="chat-message__body"><div className="chat-message__label">{message.role === "assistant" ? "Asistan" : "Sen"}</div>
            {message.images?.map((image, imageIndex) => <img className="chat-message__image" src={image} alt={`Eklenen görsel ${imageIndex + 1}`} key={imageIndex} role="button" tabIndex={0} onClick={event => { const zone = imageClickZone(event); const all = messages.flatMap(message => message.images ?? []); const index = all.indexOf(image); if (zone === 0) setFullscreenImage(image); else if (index >= 0 && all[index + zone]) setFullscreenImage(all[index + zone]); }} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setFullscreenImage(image); } }}/>)}
            {message.role === "assistant" && index === messages.length - 1 && busy && !message.content
              ? <div className="chat-thinking"><LoaderCircle size={15} className="chat-spinner"/> Yanıt hazırlanıyor…</div>
              : message.role === "assistant" ? <ChatMarkdown content={message.content}/> : <p className="chat-message__text">{message.content}</p>}
            {message.thinking && <details className="chat-thinking-details"><summary>Düşünme kaydı</summary><p>{message.thinking}</p></details>}
            {message.role === "assistant" && message.content && !busy && <div className="chat-message__actions"><button className="chat-message__retry" onClick={() => void regenerate(index)}>↻ Yeniden üret</button><button className="chat-message__retry" onClick={() => { void (navigator.clipboard?.writeText(message.content) ?? Promise.reject(new Error("clipboard unavailable"))).then(() => setNotice("Yanıt panoya kopyalandı.")).catch(() => setError("Panoya kopyalama izni verilmedi.")); }}>⧉ Kopyala</button></div>}
          </div>
        </article>)}
        {activeJob && <div className="chat-job-state" role="status"><LoaderCircle size={14} className="chat-spinner"/><span>{activeJob.message}</span>{liveMetrics && <small>{[liveMetrics.tokens != null ? `${liveMetrics.tokens} token` : "", liveMetrics.tokensPerSecond != null ? `${liveMetrics.tokensPerSecond} tok/sn` : "", liveMetrics.elapsedSeconds != null ? `${liveMetrics.elapsedSeconds.toFixed(1)} sn` : ""].filter(Boolean).join(" · ")}</small>}</div>}
      </div>

      <div className={`chat-composer-wrap${dragging ? " chat-composer-wrap--dragging" : ""}${promptFocused ? " chat-composer-wrap--focused" : ""}`} onDragEnter={(event) => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); setDragging(true); } }} onDragOver={(event) => { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); }} onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }} onDrop={onDrop}>
        {images.length > 0 && <div className="chat-attachments" aria-label="Eklenecek görseller">{images.map((image, index) => <div className="chat-attachment" key={`${image.name}-${index}`}>
          <img src={image.dataUrl} alt=""/><span>{image.name}</span><button className="chat-icon-btn" onClick={() => setImages((current) => current.filter((_, itemIndex) => itemIndex !== index))} aria-label={`${image.name} görselini kaldır`}><X size={14}/></button>
        </div>)}</div>}
        {libraryOpen && <div className="chat-library" role="dialog" aria-label="Kütüphaneden görsel seç">{library.length ? library.map((item) => <button key={item.ad} onClick={() => void selectLibraryImage(item)} disabled={imageBusy || images.length >= MAX_IMAGES}><img src={item.thumb || item.url} alt=""/><span>{item.ad}</span></button>) : <p>Kütüphanede görsel yok.</p>}</div>}
        {dragging && <div className="chat-drop-hint">Görselleri mesaja eklemek için bırak</div>}
        <div className="chat-composer">
          <div className="composer-tools-stack">
            {toolsOpen && <div className="composer-tools-column">
              <div className="chat-menu-wrap">
                <button type="button" className="pill-btn" aria-label="Sohbet ayarları" title="Sohbet ayarları" aria-expanded={settingsOpen} onMouseDown={event => event.preventDefault()} onClick={() => { setSettingsOpen(value => !value); setAddOpen(false); }}><SlidersHorizontal size={16}/></button>
                {settingsOpen && <div className="chat-compact-popover"><button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setSettingsOpen(false); void convertChatToPrompt(); }} disabled={busy || !messages.length}>Sohbetten prompt üret</button></div>}
              </div>
              <div className="chat-menu-wrap">
                <button type="button" className="pill-btn" aria-label="Referans ekle" title="Referans ekle" aria-expanded={addOpen} onMouseDown={event => event.preventDefault()} onClick={() => { setAddOpen(value => !value); setSettingsOpen(false); }} disabled={busy || imageBusy || images.length >= MAX_IMAGES}>+</button>
                {addOpen && <div className="chat-compact-popover"><button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setAddOpen(false); fileInput.current?.click(); }}><Image size={15}/> Fotoğraf seç</button><button type="button" onMouseDown={event => event.preventDefault()} onClick={() => { setAddOpen(false); void openLibrary(); }}><Image size={15}/> Kütüphaneden seç</button></div>}
              </div>
            </div>}
            <button type="button" className="pill-btn chat-tools-toggle" aria-label="Ek seçenekler" title="Ek seçenekler" aria-expanded={toolsOpen} onMouseDown={event => event.preventDefault()} onClick={() => { setToolsOpen(value => !value); setAddOpen(false); setSettingsOpen(false); }}>⋯</button>
          </div>
          <input ref={fileInput} type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={(event) => void handleFiles(event.target.files)}/>
          <label className="sr-only" htmlFor="chat-message">Mesaj</label><textarea id="chat-message" rows={promptFocused ? 4 : 1} placeholder="Mesajını yaz…" value={draft} onChange={(event) => setDraft(event.target.value)} onPaste={onPaste} onFocus={() => setPromptFocused(true)} onBlur={() => setPromptFocused(false)} onKeyDown={(event) => { if (event.key === "Escape") event.currentTarget.blur(); if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); event.currentTarget.blur(); void send(); } }}/>
          <div className="composer-actions-stack">
            <button type="button" className="chat-compact-send" onMouseDown={event => event.preventDefault()} onClick={() => void send()} disabled={busy || (!draft.trim() && !images.length) || imageBusy} aria-label="Gönder"><ArrowUp size={16}/></button>
            <button type="button" className="chat-compact-send chat-compact-send--stop" onMouseDown={event => event.preventDefault()} onClick={() => void cancelJob()} disabled={!busy || !activeJob || activeJob.state === "stopping"} aria-label="Yanıtı durdur"><Square size={13} fill="currentColor"/></button>
          </div>
        </div>
      </div>
    </div>
    {fullscreenImage && <ImageFullscreen src={fullscreenImage} onClose={() => setFullscreenImage("")} onStep={direction => { const all = messages.flatMap(message => message.images ?? []); const index = all.indexOf(fullscreenImage); const next = all[index + direction]; if (index >= 0 && next) setFullscreenImage(next); }}/>}
    {historyOpen && <button className="chat-scrim" aria-label="Sohbet geçmişini kapat" onClick={() => setHistoryOpen(false)}/>}
  </section>;
}
