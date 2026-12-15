// Cok asamali prompt uretim hatti (istemci tarafi).
// Model "ajan" gibi calisir ama baglam hafif tutulur: her asama tek is yapar,
// aradaki cikti JSON/op listesi olarak tasinir. LLM cagrilari `LlmCallable`
// uzerinden gider; PromptStudio bunu /api/sohbet kuyruguna baglar, testler
// sahte bir callable kullanir.

export type LlmMessage = { role: "system" | "user" | "assistant"; content: string };
export type LlmCallable = (messages: LlmMessage[]) => Promise<string>;

export interface PipelineEvent {
  type: "user" | "plan" | "gen" | "check_ok" | "check_fail" | "fix" | "reset" | "translate" | "error" | "edit" | "apply";
  text: string;
  at: number;
}

export interface PipelineOptions {
  plan?: boolean;
  fidelity?: boolean;
  profileHint?: string;
  /** Duzenleme modunda onceki prompt; sadiklik denetimine once/sonra olarak gider. */
  previousEn?: string;
}

export interface PipelineResult {
  en: string;
  tr: string;
  keywords: string[];
  aspect: string | null;
  plan?: string;
  events: PipelineEvent[];
  fidelityPassed: boolean;
  error?: string;
}

const now = () => Date.now();

// ------------------------------------------------------------------ yardimcilar
function extractJson(text: string): unknown | null {
  const cleaned = text.replace(/```(?:json)?/gi, "").trim();
  const start = cleaned.indexOf("{");
  const end = cleaned.lastIndexOf("}");
  if (start < 0 || end <= start) return null;
  try {
    return JSON.parse(cleaned.slice(start, end + 1));
  } catch {
    return null;
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function cleanPromptText(text: string): string {
  return text
    .replace(/```(?:text|prompt)?/gi, "")
    .split("\n")
    .map(line => line.trim())
    .filter(Boolean)
    .join(" ")
    .trim();
}

// ------------------------------------------------------------------ kalem & silgi (duzenleme modu)
export type EditOp =
  | { op: "replace"; find: string; replace: string }
  | { op: "delete"; find: string }
  | { op: "delete_sentence"; contains: string }
  | { op: "append"; text: string }
  | { op: "rewrite"; text: string };

export function applyOps(source: string, ops: EditOp[]): { text: string; errors: string[] } {
  let text = source;
  const errors: string[] = [];
  for (const op of ops) {
    if (op.op === "rewrite") {
      text = op.text.trim();
    } else if (op.op === "append") {
      const add = op.text.trim();
      if (add) text = text.replace(/[.\s]+$/, "") + ". " + add.replace(/^\.\s*/, "");
    } else if (op.op === "replace") {
      if (!op.find || !text.includes(op.find)) errors.push(`Bulunamadı: "${op.find}"`);
      else text = text.replace(op.find, op.replace);
    } else if (op.op === "delete") {
      if (!op.find || !text.includes(op.find)) errors.push(`Bulunamadı: "${op.find}"`);
      else text = text.replace(op.find, "").replace(/\s{2,}/g, " ").replace(/\s+([.,!?])/g, "$1").trim();
    } else if (op.op === "delete_sentence") {
      const sentences = text.match(/[^.!?]+[.!?]+/g) ?? [text];
      const kept = sentences.filter(sentence => !sentence.includes(op.contains));
      if (kept.length === sentences.length) errors.push(`Cümle bulunamadı: "${op.contains}"`);
      else text = kept.join(" ").trim();
    }
  }
  return { text: text.trim(), errors };
}

export const EDIT_SYSTEM_PROMPT = [
  "You edit an image-generation prompt with LIGHT operations instead of rewriting it from scratch.",
  "You previously wrote the prompt shown in your previous message. The user now asks for a small edit.",
  "Prefer minimal operations. Reply with ONLY a JSON object, no prose:",
  '{"ops":[{"op":"replace","find":"exact substring","replace":"new text"},',
  '{"op":"delete","find":"exact substring"},',
  '{"op":"delete_sentence","contains":"a word from the sentence"},',
  '{"op":"append","text":"additional sentence"},',
  '{"op":"rewrite","text":"entire new prompt (only when a small edit is not enough)"}],',
  '"note":"one short sentence describing what you changed"}',
  "Rules: find/replace/delete strings must match the previous prompt EXACTLY (case-sensitive).",
  "Changing one word: use replace. Removing one sentence: use delete_sentence. Never echo the full prompt unless rewriting.",
].join("\n");

export interface EditOutcome {
  en: string;
  note: string;
  applied: number;
  errors: string[];
  events: PipelineEvent[];
}

export async function applyEditInstruction(
  llm: LlmCallable,
  currentEn: string,
  instruction: string,
): Promise<EditOutcome> {
  const events: PipelineEvent[] = [{ type: "user", text: instruction, at: now() }];
  const raw = await llm([
    { role: "system", content: EDIT_SYSTEM_PROMPT },
    { role: "assistant", content: currentEn },
    { role: "user", content: instruction },
  ]);
  const parsed = asRecord(extractJson(raw));
  const opsRaw = Array.isArray(parsed?.ops) ? parsed!.ops : null;
  if (!opsRaw) {
    events.push({ type: "error", text: "Model düzenleme biçimi anlaşılamadı; prompt aynen korundu.", at: now() });
    return { en: currentEn, note: "", applied: 0, errors: ["biçim"], events };
  }
  const ops: EditOp[] = [];
  for (const item of opsRaw) {
    const rec = asRecord(item);
    if (!rec || typeof rec.op !== "string") continue;
    if (rec.op === "replace" && typeof rec.find === "string" && typeof rec.replace === "string") ops.push({ op: "replace", find: rec.find, replace: rec.replace });
    else if (rec.op === "delete" && typeof rec.find === "string") ops.push({ op: "delete", find: rec.find });
    else if (rec.op === "delete_sentence" && typeof rec.contains === "string") ops.push({ op: "delete_sentence", contains: rec.contains });
    else if (rec.op === "append" && typeof rec.text === "string") ops.push({ op: "append", text: rec.text });
    else if (rec.op === "rewrite" && typeof rec.text === "string") ops.push({ op: "rewrite", text: rec.text });
  }
  const { text, errors } = applyOps(currentEn, ops);
  const note = typeof parsed?.note === "string" ? parsed.note : "";
  events.push({ type: "edit", text: note || `${ops.length} işlem uygulandı`, at: now() });
  if (errors.length) events.push({ type: "error", text: errors.join("; "), at: now() });
  return { en: text || currentEn, note, applied: ops.length - errors.length, errors, events };
}

// ------------------------------------------------------------------ aşamalar
const PLAN_SYSTEM = "You are a prompt planner. Given a user's image request, output ONLY a JSON object: " +
  "{\"plan\":[\"short bullet\", ...]} with at most 5 short bullets covering: main subject, count/identity, setting, style/medium, colors/light, composition and aspect ratio hint. No prose outside JSON.";

const GEN_SYSTEM = "You write ONE detailed English image-generation prompt. " +
  "Output ONLY the prompt text, no quotes, no preamble, no markdown. " +
  "Cover: subject, count/identity, setting, style/medium, colors, light, composition. Single paragraph.";

const CHECK_SYSTEM = "You are a strict fidelity checker. You receive a user's original request and a produced image prompt. " +
  "Check ONLY the basic, factual elements: main subject present? requested count/identity? requested setting? requested colors? any explicitly requested objects missing? " +
  "Do NOT judge style quality, taste or completeness of decoration. Reply with ONLY JSON: " +
  "{\"ok\":true} or {\"ok\":false,\"missing\":[\"each missing basic element, short\"]}.";

const TRANSLATE_SYSTEM = "You receive an English image prompt. Reply with ONLY a JSON object: " +
  "{\"tr\":\"full Turkish translation of the prompt\",\"keywords\":[\"turkce anahtar kelime\", ...],\"aspect\":\"16:9\"}" +
  " keywords: 4-8 short Turkish keyword phrases (the core elements, in Turkish). " +
  "aspect: the aspect ratio that best fits the prompt as \"W:H\" (e.g. \"16:9\", \"9:16\", \"1:1\", \"4:3\"), or \"auto\" if none stands out.";

async function checkFidelity(
  llm: LlmCallable,
  userPrompt: string,
  producedEn: string,
  opts: PipelineOptions,
): Promise<{ ok: boolean; missing: string[] }> {
  const parts = [`USER REQUEST:\n${userPrompt}`];
  if (opts.previousEn) parts.push(`PREVIOUS PROMPT (before edit):\n${opts.previousEn}`);
  parts.push(`PRODUCED PROMPT:\n${producedEn}`);
  const raw = await llm([
    { role: "system", content: CHECK_SYSTEM },
    { role: "user", content: parts.join("\n\n") },
  ]);
  const parsed = asRecord(extractJson(raw));
  if (!parsed || typeof parsed.ok !== "boolean") return { ok: true, missing: [] }; // biçim çözülemezse durdurma
  const missing = Array.isArray(parsed.missing) ? parsed.missing.filter(item => typeof item === "string") as string[] : [];
  return { ok: parsed.ok && missing.length === 0, missing };
}

async function generateOnce(
  llm: LlmCallable,
  userPrompt: string,
  opts: PipelineOptions,
  extra: { plan?: string; fixMissing?: string[]; fresh?: boolean } = {},
): Promise<string> {
  const system = GEN_SYSTEM + (opts.profileHint ? `\nTarget image-model profile: ${opts.profileHint}. Adapt vocabulary to that model.` : "");
  const messages: LlmMessage[] = [{ role: "system", content: system }];
  if (extra.plan && !extra.fresh) {
    messages.push({ role: "user", content: `PLAN (follow it):\n${extra.plan}\n\nUSER REQUEST:\n${userPrompt}` });
  } else if (extra.fixMissing?.length && !extra.fresh) {
    messages.push({ role: "user", content: `USER REQUEST:\n${userPrompt}\n\nA checker found these requested elements MISSING: ${extra.fixMissing.join(", ")}. Rewrite the prompt so every listed element is present.` });
  } else {
    messages.push({ role: "user", content: userPrompt });
  }
  return cleanPromptText(await llm(messages));
}

export async function translatePrompt(
  llm: LlmCallable,
  en: string,
  fallbackSource = "",
): Promise<{ tr: string; keywords: string[]; aspect: string | null }> {
  let tr = en;
  let keywords: string[] = [];
  let aspect: string | null = null;
  try {
    const raw = await llm([
      { role: "system", content: TRANSLATE_SYSTEM },
      { role: "user", content: en },
    ]);
    const parsed = asRecord(extractJson(raw));
    if (parsed) {
      if (typeof parsed.tr === "string" && parsed.tr.trim()) tr = parsed.tr.trim();
      if (Array.isArray(parsed.keywords)) keywords = (parsed.keywords.filter(item => typeof item === "string") as string[]).map(item => item.trim()).filter(Boolean).slice(0, 8);
      if (typeof parsed.aspect === "string" && parsed.aspect.trim() && parsed.aspect.trim().toLowerCase() !== "auto") aspect = parsed.aspect.trim();
    }
  } catch {
    // çeviri aşaması isteğe bağlı; EN prompt aynen kullanılır
  }
  if (!keywords.length && fallbackSource) {
    keywords = fallbackSource.replace(/[^\p{L}\p{N}\s-]/gu, " ").split(/\s+/).filter(word => word.length > 2).slice(0, 6);
  }
  return { tr, keywords, aspect };
}

export async function runPromptPipeline(
  llm: LlmCallable,
  userPrompt: string,
  opts: PipelineOptions = {},
): Promise<PipelineResult> {
  const events: PipelineEvent[] = [{ type: "user", text: userPrompt, at: now() }];
  let plan: string | undefined;

  if (opts.plan) {
    const raw = await llm([
      { role: "system", content: PLAN_SYSTEM },
      { role: "user", content: userPrompt },
    ]);
    const parsed = asRecord(extractJson(raw));
    const bullets = Array.isArray(parsed?.plan) ? parsed!.plan.filter(item => typeof item === "string") as string[] : [];
    plan = bullets.length ? bullets.map(item => `- ${item}`).join("\n") : cleanPromptText(raw);
    if (plan) events.push({ type: "plan", text: plan, at: now() });
  }

  let en = "";
  let fidelityPassed = !opts.fidelity;
  let error: string | undefined;

  const maxCycles = opts.fidelity ? 2 : 1;
  for (let cycle = 0; cycle < maxCycles; cycle++) {
    en = await generateOnce(llm, userPrompt, opts, cycle === 0 ? { plan } : { fresh: true });
    events.push({ type: "gen", text: en, at: now() });
    if (!opts.fidelity) break;

    let verdict = await checkFidelity(llm, userPrompt, en, opts);
    if (verdict.ok) {
      fidelityPassed = true;
      events.push({ type: "check_ok", text: "Sadıklık denetimi geçti", at: now() });
      break;
    }
    events.push({ type: "check_fail", text: `Eksik: ${verdict.missing.join(", ") || "temel öğe"}`, at: now() });

    en = await generateOnce(llm, userPrompt, opts, { plan, fixMissing: verdict.missing });
    events.push({ type: "fix", text: en, at: now() });
    verdict = await checkFidelity(llm, userPrompt, en, opts);
    if (verdict.ok) {
      fidelityPassed = true;
      events.push({ type: "check_ok", text: "Sadıklık denetimi düzeltme sonrası geçti", at: now() });
      break;
    }
    events.push({ type: "check_fail", text: `Düzeltme sonrası hâlâ eksik: ${verdict.missing.join(", ") || "temel öğe"}`, at: now() });

    if (cycle + 1 < maxCycles) {
      events.push({ type: "reset", text: "Bağlam sıfırlandı; ilk istek aynen yeniden gönderiliyor", at: now() });
    } else {
      fidelityPassed = false;
      error = "Sadıklık denetimi iki döngüde de geçilemedi; son üretilen prompt gösteriliyor.";
      events.push({ type: "error", text: error, at: now() });
    }
  }

  // Çeviri + anahtar kelimeler (Türkçe) + önerilen oran
  const translated = await translatePrompt(llm, en, userPrompt);
  events.push({ type: "translate", text: translated.tr, at: now() });

  return { en, tr: translated.tr, keywords: translated.keywords, aspect: translated.aspect, plan, events, fidelityPassed, error };
}
