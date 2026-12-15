import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PromptStudio, resolvePromptProfile } from "./PromptStudio";
import type { JsonRecord, ProductionApi } from "../../lib/api/client";

afterEach(() => { cleanup(); localStorage.clear(); sessionStorage.clear(); });

function fakeApi(overrides: Partial<ProductionApi> = {}): ProductionApi {
  return {
    setup: vi.fn().mockResolvedValue({}),
    me: vi.fn().mockResolvedValue({ kullanici: "synthetic-user" }),
    vault: vi.fn().mockResolvedValue({}),
    status: vi.fn().mockResolvedValue({}),
    settings: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    get: vi.fn().mockImplementation(async (path: string) => {
      if (path === "/api/durum") return { llm_models: [{ id: "llm-test", ad: "Synthetic LLM", hazir: true }], llm: { saglik: "ok" } };
      if (path === "/api/promptlar") return { promptlar: [] };
      if (path.startsWith("/api/prompt-gecmisi")) return { kayitlar: [] };
      if (path === "/api/isler") return { isler: [] };
      return {};
    }),
    ...overrides,
  };
}

describe("Prompt Studio kayıtları ve yeniden bağlanma", () => {
  it("otomatik prompt profilini etkin üretim modeline göre çözer", () => {
    expect(resolvePromptProfile("auto", { model: "krea2-instance", workflow: "krea2" })).toBe("krea2");
    expect(resolvePromptProfile("auto", { model: "z_image" })).toBe("z_image");
    expect(resolvePromptProfile("auto", { workflow: "video", video_model_instance: "wan22" })).toBe("wan22");
    expect(resolvePromptProfile("auto", { workflow: "video", video_model_instance: "video" })).toBe("minimaxh3");
  });

  it("prompt üst araçlarını kompakt tutar; yazım alanı odaklanınca 4 satıra çıkar", async () => {
    render(<PromptStudio api={fakeApi()}/>);
    expect(screen.getByLabelText("Prompt LLM modeli")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Geçmiş" })).toBeInTheDocument();
    const prompt = screen.getByLabelText("Prompt isteği");
    expect(prompt).toHaveAttribute("rows", "1");
    fireEvent.focus(prompt);
    expect(prompt).toHaveAttribute("rows", "4");
    expect(screen.getByRole("button", { name: "Prompt üret" })).toBeInTheDocument();
  });

  it("yüklenen kayıtları üretim değerleriyle uygular ve /api/promptlar/sil ile siler", async () => {
    const onApply = vi.fn();
    const api = fakeApi({
      get: vi.fn().mockImplementation(async (path: string) => {
        if (path === "/api/durum") return { llm_models: [{ id: "llm-test", ad: "Synthetic LLM", hazir: true }], llm: { saglik: "ok" } };
        if (path === "/api/promptlar") return { promptlar: [{ ad: "Kare portre", prompt: "Soft portrait", negative: "blur", model: "krea2", steps: 24, width: 896, height: 1152 }] };
        if (path.startsWith("/api/prompt-gecmisi")) return { kayitlar: [] };
        if (path === "/api/isler") return { isler: [] };
        return {};
      }),
    });
    render(<PromptStudio api={api} onApply={onApply}/>);
    expect(await screen.findByText("Kare portre")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Geçmiş" }));
    fireEvent.click(screen.getByRole("button", { name: "Uygula" }));
    expect(onApply).toHaveBeenCalledWith(expect.objectContaining({
      positive: "Soft portrait", negative: "blur", model: "krea2", steps: 24, width: 896, height: 1152,
    }));
    fireEvent.click(screen.getByRole("button", { name: "Kare portre kaydını sil" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/promptlar/sil", { ad: "Kare portre" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Kare portre kaydını sil" })).not.toBeInTheDocument());
  });

  it("çok aşamalı hat: EN prompt üretir, çeviri+anahtar kelime alır ve kayda parent üretim alanlarıyla ekler", async () => {
    sessionStorage.setItem("ps_fidelity", "false");
    const post = vi.fn().mockImplementation(async (path: string, body?: JsonRecord) => {
      if (path === "/api/sohbet") {
        const system = String((body?.mesajlar as Array<{ content?: string }> | undefined)?.[0]?.content ?? "");
        if (system.includes("anahtar kelime")) return { is_id: "job-tr" };
        return { is_id: "job-gen" };
      }
      return {};
    });
    const get = vi.fn().mockImplementation(async (path: string) => {
      if (path === "/api/durum") return { llm_models: [{ id: "llm-test", ad: "Synthetic LLM", hazir: true }], llm: { saglik: "ok" } };
      if (path === "/api/promptlar") return { promptlar: [] };
      if (path.startsWith("/api/prompt-gecmisi")) return { kayitlar: [] };
      if (path === "/api/isler") return { isler: [] };
      if (path === "/api/is/job-gen") return { durum: "bitti", sonuc: { yanit: "A tiny meadow at dawn with soft light" } };
      if (path === "/api/is/job-tr") return { durum: "bitti", sonuc: { yanit: '{"tr":"Sabah ışığında küçük bir çayır","keywords":["çayır","sabah ışığı"],"aspect":"auto"}' } };
      return {};
    });
    const api = fakeApi({ post, get });
    render(<PromptStudio api={api} presetDefaults={{ model: "krea2-instance", workflow: "krea2", steps: 31, cfg: 3.4, sampler: "euler", width: 1216, height: 832, max_side: 1536, loras: [{ id: "soft-light", weight: 0.8 }] }}/>);
    await waitFor(() => expect(screen.getByLabelText("Prompt LLM modeli")).toHaveValue("llm-test"));
    fireEvent.change(screen.getByLabelText("Prompt isteği"), { target: { value: "meadow at dawn" } });
    fireEvent.click(screen.getByRole("button", { name: "Prompt üret" }));
    expect(await screen.findByText("A tiny meadow at dawn with soft light")).toBeInTheDocument();
    expect(await screen.findByText("Sabah ışığında küçük bir çayır")).toBeInTheDocument();
    expect(post).toHaveBeenCalledWith("/api/sohbet", expect.objectContaining({ llm_model: "llm-test" }));
    fireEvent.change(screen.getByLabelText("Prompt kayıt adı"), { target: { value: "Test preset" } });
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/api/promptlar", {
      ad: "Test preset", prompt: "A tiny meadow at dawn with soft light", negative: "", model: "krea2-instance", workflow: "krea2",
      steps: 31, cfg: 3.4, sampler: "euler", width: 1216, height: 832, max_side: 1536, loras: [{ id: "soft-light", weight: 0.8 }],
    }));
  });

  it("yerel pipeline kayıtlarını açılışta geri yükler ve ana ekranda gösterir", async () => {
    sessionStorage.setItem("ps_pipeline_records_v1", JSON.stringify([{
      id: "rec-1", userPrompt: "gece semsiye", en: "A blue umbrella at night", tr: "Gece mavi şemsiye",
      keywords: ["şemsiye", "gece"], aspect: "9:16", negative: "", events: [], profile: "general", createdAt: 1700000000000,
    }]));
    render(<PromptStudio api={fakeApi()}/>);
    expect(await screen.findByText("A blue umbrella at night")).toBeInTheDocument();
    expect(screen.getByText("Gece mavi şemsiye")).toBeInTheDocument();
    expect(screen.getByText("şemsiye")).toBeInTheDocument();
  });
});
