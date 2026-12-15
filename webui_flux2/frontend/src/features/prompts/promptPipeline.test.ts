import { describe, expect, it, vi } from "vitest";
import {
  applyEditInstruction,
  applyOps,
  runPromptPipeline,
  type LlmCallable,
  type LlmMessage,
} from "./promptPipeline";

function fakeLlm(handlers: { match: string; respond: string | string[] }[]): LlmCallable {
  const queues = new Map(handlers.map(h => [h.match, Array.isArray(h.respond) ? [...h.respond] : [h.respond]]));
  return async (messages: LlmMessage[]) => {
    const system = messages.find(m => m.role === "system")?.content ?? "";
    for (const [match, queue] of queues) {
      if (system.includes(match)) {
        const next = queue.shift();
        if (next === undefined) throw new Error(`fake llm: no queued response for ${match}`);
        return next;
      }
    }
    throw new Error("fake llm: unmatched system prompt: " + system.slice(0, 60));
  };
}

describe("applyOps (kalem & silgi)", () => {
  const base = "A red umbrella on a rainy street. Neon lights reflect on wet pavement.";
  it("tek kelimeyi değiştirir", () => {
    expect(applyOps(base, [{ op: "replace", find: "red", replace: "blue" }]).text)
      .toBe("A blue umbrella on a rainy street. Neon lights reflect on wet pavement.");
  });
  it("cümleyi siler", () => {
    expect(applyOps(base, [{ op: "delete_sentence", contains: "Neon" }]).text)
      .toBe("A red umbrella on a rainy street.");
  });
  it("bulunamayan metni hata olarak raporlar ve metni korur", () => {
    const out = applyOps(base, [{ op: "delete", find: "purple dragon" }]);
    expect(out.text).toBe(base);
    expect(out.errors).toHaveLength(1);
  });
  it("append ve rewrite uygular", () => {
    expect(applyOps(base, [{ op: "append", text: "A cat watches." }]).text).toContain("A cat watches.");
    expect(applyOps(base, [{ op: "rewrite", text: "Completely new." }]).text).toBe("Completely new.");
  });
});

describe("applyEditInstruction", () => {
  it("JSON op listesini uygular ve notu taşır", async () => {
    const llm = fakeLlm([{ match: "LIGHT operations", respond: '{"ops":[{"op":"replace","find":"red","replace":"yellow"}],"note":"umbrella color changed"}' }]);
    const out = await applyEditInstruction(llm, "A red umbrella in rain.", "make it yellow");
    expect(out.en).toBe("A yellow umbrella in rain.");
    expect(out.note).toBe("umbrella color changed");
    expect(out.applied).toBe(1);
  });
  it("biçim çözülemezse orijinali korur", async () => {
    const llm = fakeLlm([{ match: "LIGHT operations", respond: "sure, here is your prompt: something else" }]);
    const out = await applyEditInstruction(llm, "Original prompt.", "change it");
    expect(out.en).toBe("Original prompt.");
    expect(out.events.some(e => e.type === "error")).toBe(true);
  });
});

describe("runPromptPipeline", () => {
  const translateOk = '{"tr":"Yagmurlu sokakta mavi bir semsiye","keywords":["semsiye","yagmurlu sokak","gece"],"aspect":"9:16"}';

  it("basit hat: EN üret, çeviri+anahtar kelime+oran al", async () => {
    const llm = fakeLlm([
      { match: "ONE detailed English", respond: "A blue umbrella on a rainy street at night." },
      { match: "anahtar kelime", respond: translateOk },
    ]);
    const out = await runPromptPipeline(llm, "gece yagmurlu sokakta mavi semsiye");
    expect(out.en).toContain("blue umbrella");
    expect(out.tr).toContain("semsiye");
    expect(out.keywords).toEqual(["semsiye", "yagmurlu sokak", "gece"]);
    expect(out.aspect).toBe("9:16");
    expect(out.fidelityPassed).toBe(true);
  });

  it("sadiklik: eksik bulunursa düzeltir ve tekrar denetler", async () => {
    const llm = fakeLlm([
      { match: "ONE detailed English", respond: ["A street at night.", "A street at night with a red umbrella."] },
      { match: "fidelity checker", respond: ['{"ok":false,"missing":["red umbrella"]}', '{"ok":true}'] },
      { match: "anahtar kelime", respond: translateOk },
    ]);
    const out = await runPromptPipeline(llm, "night street with red umbrella", { fidelity: true });
    expect(out.en).toContain("red umbrella");
    expect(out.fidelityPassed).toBe(true);
    expect(out.events.map(e => e.type)).toContain("check_fail");
    expect(out.events.map(e => e.type)).toContain("fix");
  });

  it("sadiklik iki dongude de gecemezse baglami sifirlar, sonra hata ile en sonu gosterir", async () => {
    const gen = vi.fn(async () => "still missing the umbrella");
    const llm: LlmCallable = async (messages) => {
      const system = messages.find(m => m.role === "system")?.content ?? "";
      if (system.includes("fidelity checker")) return '{"ok":false,"missing":["red umbrella"]}';
      if (system.includes("anahtar kelime")) return translateOk;
      return gen();
    };
    const out = await runPromptPipeline(llm, "night street with red umbrella", { fidelity: true });
    expect(out.fidelityPassed).toBe(false);
    expect(out.error).toBeTruthy();
    expect(out.events.map(e => e.type)).toContain("reset");
    expect(gen).toHaveBeenCalledTimes(4); // gen + fix + fresh gen + fix
    expect(out.en).toBe("still missing the umbrella");
  });

  it("planli uretim: once plan, sonra plani takip eden uretim", async () => {
    const seen: string[] = [];
    const llm: LlmCallable = async (messages) => {
      const system = messages.find(m => m.role === "system")?.content ?? "";
      const lastUser = [...messages].reverse().find(m => m.role === "user")?.content ?? "";
      seen.push(lastUser);
      if (system.includes("planner")) return '{"plan":["subject: lighthouse","ratio: 16:9"]}';
      if (system.includes("anahtar kelime")) return translateOk;
      return "A lighthouse on cliffs at dusk, wide composition.";
    };
    const out = await runPromptPipeline(llm, "deniz feneri", { plan: true });
    expect(out.plan).toContain("lighthouse");
    expect(seen.some(text => text.includes("PLAN"))).toBe(true);
    expect(out.en).toContain("lighthouse");
  });
});
