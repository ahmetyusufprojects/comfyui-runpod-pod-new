import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ProductionApi } from "../../lib/api/client";
import { acceptedChatFiles, ChatMarkdown, ChatWorkspace, estimateContextTokens, restoreSavedMessage } from "./ChatWorkspace";

afterEach(() => cleanup());

function fakeApi(overrides: Partial<ProductionApi> = {}): ProductionApi {
  return {
    setup: vi.fn().mockResolvedValue({}), me: vi.fn().mockResolvedValue({}), vault: vi.fn().mockResolvedValue({}),
    status: vi.fn().mockResolvedValue({}), settings: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockImplementation((path: string) => {
      if (path === "/api/sohbetler") return Promise.resolve({ sohbetler: [{ id: "chat-1", mesajlar: [{ role: "user", content: "Bir sahne" }] }] });
      if (path.startsWith("/api/sohbetler?id=")) return Promise.resolve({ id: "chat-1", mesajlar: [
        { role: "user", content: [{ type: "text", text: "Bir sahne" }, { type: "image_url", image_url: { url: "data:image/png;base64,AA==" } }] },
        { role: "assistant", content: "Eski cevap" },
      ] });
      return Promise.resolve({ is_id: "job-1" });
    }),
    get: vi.fn().mockImplementation((path: string) => path === "/api/isler" ? Promise.resolve({ isler: [] }) : Promise.resolve({ durum: "calisiyor" })),
    ...overrides,
  };
}

describe("React sohbet alanı", () => {
  it("kayıtlı sohbet açıldığında multimodal içerikteki görseli geri getirir", async () => {
    const api = fakeApi();
    render(<ChatWorkspace api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "Bir sahne" }));
    expect(await screen.findByAltText("Eklenen görsel 1")).toHaveAttribute("src", "data:image/png;base64,AA==");
  });

  it("geçmiş düğmesini model ve bağlam araçlarından ayrı sol kenarda sunar", async () => {
    const api = fakeApi({ get: vi.fn().mockImplementation((path: string) => path === "/api/durum" ? Promise.resolve({
      llm_models: [{ id: "llm-a", ad: "Model A", hazir: true }], llm: { ctx: 1000 },
    }) : path === "/api/isler" ? Promise.resolve({ isler: [] }) : Promise.resolve({})) });
    render(<ChatWorkspace api={api}/>);
    expect(screen.getByRole("button", { name: "Sohbet geçmişini aç" })).toBeInTheDocument();
    expect(screen.getByLabelText("Sohbet LLM modeli")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Bağlam kullanımı" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Sohbet geçmişini aç" })).toBeInTheDocument();
  });

  it("sohbet modeli seçimini yenilemeler arasında saklar", async () => {
    const api = fakeApi({ get: vi.fn().mockImplementation((path: string) => path === "/api/durum" ? Promise.resolve({ llm_models: [
      { id: "llm-a", ad: "Model A", hazir: true }, { id: "llm-b", ad: "Model B", hazir: true },
    ] }) : path === "/api/isler" ? Promise.resolve({ isler: [] }) : Promise.resolve({})) });
    render(<ChatWorkspace api={api}/>);
    const model = await screen.findByLabelText("Sohbet LLM modeli");
    fireEvent.change(model, { target: { value: "llm-b" } });
    expect(sessionStorage.getItem("sohbet_llm_model")).toBe("llm-b");
    expect(estimateContextTokens([{ role: "user", content: "abcd" }])).toBe(49);
    expect(screen.getByRole("progressbar", { name: "Bağlam kullanımı" })).toHaveAttribute("title", expect.stringContaining("Yaklaşık"));
  });

  it("asistan yanıtını kopyalama eylemi sunar", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const api = fakeApi();
    render(<ChatWorkspace api={api}/>);
    fireEvent.click(await screen.findByRole("button", { name: "Bir sahne" }));
    fireEvent.click(await screen.findByRole("button", { name: "⧉ Kopyala" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("Eski cevap"));
  });

  it("Markdown gösterirken HTML'i çalıştırmaz ve güvenli biçimleri korur", () => {
    const { container } = render(<ChatMarkdown content={"## Başlık\n\n**kalın** ve `kod`\n\n<script>alert(1)</script>\n\n[javascript](javascript:alert(1))"}/>);
    expect(screen.getByRole("heading", { name: "Başlık" })).toBeInTheDocument();
    expect(screen.getByText("kalın").tagName).toBe("STRONG");
    expect(screen.getByText("kod").tagName).toBe("CODE");
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(container.textContent).toContain("<script>alert(1)</script>");
  });

  it("kod bloğu için kopyalama düğmesi sunar", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    render(<ChatMarkdown content={"```python\nprint('merhaba')\n```"}/>);
    fireEvent.click(screen.getByRole("button", { name: "Kodu kopyala" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("print('merhaba')"));
  });

  it("ölçülen bağlamı model kapasitesine göre yüzdeyle gösterir", async () => {
    const api = fakeApi({ get: vi.fn().mockImplementation((path: string) => path === "/api/durum" ? Promise.resolve({
      llm_models: [{ id: "llm-a", ad: "Model A", hazir: true }], llm: { ctx: 1000 },
    }) : path === "/api/isler" ? Promise.resolve({ isler: [] }) : Promise.resolve({})) });
    render(<ChatWorkspace api={api}/>);
    fireEvent.click(await screen.findByRole("button", { name: "Bir sahne" }));
    const meter = await screen.findByRole("progressbar", { name: "Bağlam kullanımı" });
    expect(meter).toHaveAttribute("aria-valuenow", "42");
    expect(screen.getByText("42%")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Bağlam kullanımı" })).toHaveAttribute("title", expect.stringContaining("Yaklaşık"));
  });

  it("canlı LLM işinde aşama, token ve hızı gösterip ölçülen bağlamı alır", async () => {
    const api = fakeApi({
      post: vi.fn().mockImplementation((path: string) => path === "/api/sohbetler" ? Promise.resolve({ sohbetler: [] })
        : path === "/api/sohbet" ? Promise.resolve({ is_id: "job-live" }) : Promise.resolve({})),
      get: vi.fn().mockImplementation((path: string) => path === "/api/durum" ? Promise.resolve({ llm_models: [], llm: { ctx: 10000 } })
        : path === "/api/isler" ? Promise.resolve({ isler: [] })
          : path === "/api/is/job-live" ? Promise.resolve({ durum: "calisiyor", ilerleme: { calisan: "Yanıt yazılıyor" }, llm_canli: {
            faz: "uretim", prompt_token: 512, token: 13, tok_s: 27.5, gecen_sn: 2.4,
          } }) : Promise.resolve({})),
    });
    render(<ChatWorkspace api={api}/>);
    fireEvent.change(await screen.findByLabelText("Mesaj"), { target: { value: "Merhaba" } });
    fireEvent.click(screen.getByRole("button", { name: "Gönder" }));
    expect(await screen.findByText("Yanıt yazılıyor")).toBeInTheDocument();
    expect(await screen.findByText("13 token · 27.5 tok/sn · 2.4 sn")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("progressbar", { name: "Bağlam kullanımı" })).toHaveAttribute("aria-valuenow", "5"));
    expect(screen.getByRole("progressbar", { name: "Bağlam kullanımı" })).toHaveAttribute("title", expect.stringContaining("Ölçülen"));
  });

  it("hızlı sohbet seçimini eski yanıtın ezmesine izin vermez", async () => {
    let resolveFirst!: (value: { id: string; mesajlar: Array<{ role: string; content: string }> }) => void;
    let resolveSecond!: (value: { id: string; mesajlar: Array<{ role: string; content: string }> }) => void;
    const first = new Promise<{ id: string; mesajlar: Array<{ role: string; content: string }> }>((resolve) => { resolveFirst = resolve; });
    const second = new Promise<{ id: string; mesajlar: Array<{ role: string; content: string }> }>((resolve) => { resolveSecond = resolve; });
    const api = fakeApi({
      post: vi.fn().mockImplementation((path: string) => {
        if (path === "/api/sohbetler") return Promise.resolve({ sohbetler: [
          { id: "chat-a", baslik: "Sohbet A", mesajlar: [] }, { id: "chat-b", baslik: "Sohbet B", mesajlar: [] },
        ] });
        if (path.endsWith("id=chat-a")) return first;
        if (path.endsWith("id=chat-b")) return second;
        return Promise.resolve({});
      }),
    });
    render(<ChatWorkspace api={api}/>);
    fireEvent.click(await screen.findByRole("button", { name: "Sohbet A" }));
    fireEvent.click(screen.getByRole("button", { name: "Sohbet B" }));
    resolveSecond({ id: "chat-b", mesajlar: [{ role: "assistant", content: "B yanıtı" }] });
    expect(await screen.findByText("B yanıtı")).toBeInTheDocument();
    resolveFirst({ id: "chat-a", mesajlar: [{ role: "assistant", content: "A yanıtı" }] });
    await waitFor(() => expect(screen.queryByText("A yanıtı")).not.toBeInTheDocument());
    expect(screen.getByText("B yanıtı")).toBeInTheDocument();
  });

  it("6 MiB üstü görseli reddeder ve altı görsel sınırını birleştirerek uygular", () => {
    const tooLarge = new File([new Uint8Array(6 * 1024 * 1024 + 1)], "large.png", { type: "image/png" });
    const accepted = new File(["x"], "ok.png", { type: "image/png" });
    const result = acceptedChatFiles([tooLarge, accepted], 5);
    expect(result.accepted).toEqual([accepted]);
    expect(result.errors.join(" ")).toContain("6 MB");
    expect(acceptedChatFiles([accepted], 6).accepted).toHaveLength(0);
  });

  it("yeniden açıldığında devam eden LLM sohbet işine bağlanır", async () => {
    const api = fakeApi({ get: vi.fn().mockImplementation((path: string) => {
      if (path === "/api/isler") return Promise.resolve({ isler: [{ tur: "llm_chat", durum: "calisiyor", is_id: "recovered-job" }] });
      if (path === "/api/is/recovered-job") return Promise.resolve({ durum: "bitti", sonuc: { yanit: "Devam eden cevap" } });
      return Promise.resolve({});
    }) });
    render(<ChatWorkspace api={api} />);
    expect(await screen.findByText("Devam eden cevap")).toBeInTheDocument();
  });

  it("sohbetten prompt üretimini legacy ek_talimat alanıyla kuyruğa verir", async () => {
    const api = fakeApi();
    render(<ChatWorkspace api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "Bir sahne" }));
    fireEvent.click(screen.getByRole("button", { name: "Ek seçenekler" }));
    fireEvent.click(screen.getByRole("button", { name: "Sohbet ayarları" }));
    fireEvent.click(await screen.findByRole("button", { name: "Sohbetten prompt üret" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/sohbet", expect.objectContaining({
      mesajlar: expect.any(Array), ek_talimat: expect.stringContaining("Aspect ratio"), sohbet_id: "chat-1",
    })));
  });

  it("asistan yanıtını önceki mesajlardan yeniden üretir", async () => {
    const api = fakeApi();
    render(<ChatWorkspace api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "Bir sahne" }));
    fireEvent.click(await screen.findByRole("button", { name: "↻ Yeniden üret" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/sohbet", expect.objectContaining({
      sohbet_id: "chat-1", mesajlar: [expect.objectContaining({ role: "user" })],
    })));
  });

  it("kaydedilmiş image_url parçalarını metinden ayrı şekilde ayıklar", () => {
    expect(restoreSavedMessage({ role: "user", content: [
      { type: "text", text: "bak" }, { type: "image_url", image_url: { url: "data:image/jpeg;base64,AA" } },
    ] as unknown as string })).toMatchObject({ content: "bak", images: ["data:image/jpeg;base64,AA"] });
  });
});
