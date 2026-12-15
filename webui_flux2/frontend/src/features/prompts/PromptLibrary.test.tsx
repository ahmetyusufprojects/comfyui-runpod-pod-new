import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PromptLibrary } from "./PromptLibrary";
import { ToastStack } from "../../ui/notify";
import type { ProductionApi } from "../../lib/api/client";

afterEach(cleanup);
function fakeApi(overrides: Partial<ProductionApi> = {}): ProductionApi {
  return {
    setup: vi.fn().mockResolvedValue({}), me: vi.fn().mockResolvedValue({}), vault: vi.fn().mockResolvedValue({}),
    status: vi.fn().mockResolvedValue({}), settings: vi.fn().mockResolvedValue({}), post: vi.fn().mockResolvedValue({}),
    get: vi.fn().mockImplementation(async (path: string) => path === "/api/promptlar" ? { promptlar: [] } : { kayitlar: [] }),
    ...overrides,
  };
}

describe("PromptLibrary", () => {
  it("birleştirir kayıtlı promptları üretim geçmişiyle ve medya sayılarını gösterir", async () => {
    const api = fakeApi({ get: vi.fn().mockImplementation(async (path: string) => path === "/api/promptlar"
      ? { promptlar: [{ ad: "Gece şehir", prompt: "A neon city at night", negative: "blur" }, { ad: "Kayıtsız prompt", prompt: "An empty desert" }] }
      : { kayitlar: [
        { kayit: "a.json", dosya: "a.png", prompt: "A neon city at night", url: "/media/a.png", tarih: "2026-01-02T10:00", tur: "image" },
        { kayit: "b.json", dosya: "b.mp4", prompt: "A neon city at night", url: "/media/b.mp4", video_poster_url: "/media/b.jpg", tarih: "2026-01-03T10:00", tur: "video" },
      ] }),
    });
    render(<><PromptLibrary api={api}/><ToastStack/></>);
    fireEvent.click(await screen.findByRole("button", { name: "Promptlar" }));
    fireEvent.click(await screen.findByRole("button", { name: /Gece şehir/ }));
    expect(screen.getByText("2", { selector: ".prompt-library-detail__stats b" })).toBeInTheDocument();
    expect(screen.getByText("1 video · 1 görsel")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Video/ })).toHaveAttribute("href", "/media/b.mp4");
    expect(api.get).toHaveBeenCalledWith("/api/gecmis?sayfa=1&adet=100&q=&favoriler=0");
  });

  it("toggles a generation favorite using the existing history API", async () => {
    const post = vi.fn().mockResolvedValue({ yildiz: true });
    const api = fakeApi({ post, get: vi.fn().mockImplementation(async (path: string) => path === "/api/promptlar" ? { promptlar: [] } : { kayitlar: [{ kayit: "entry.json", dosya: "entry.png", prompt: "A calm forest", url: "/forest.png", tur: "image", yildiz: false }] }) });
    render(<><PromptLibrary api={api}/><ToastStack/></>);
    fireEvent.click(await screen.findByRole("button", { name: "Promptlar" }));
    fireEvent.click(await screen.findByRole("button", { name: /A calm forest/ }));
    fireEvent.click(screen.getByRole("button", { name: "Favoriye ekle" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/api/gecmis/yildiz", { kayit: "entry.json", dosya: "entry.png", yildiz: true }));
    expect(await screen.findByRole("button", { name: "Favoriden çıkar" })).toBeInTheDocument();
  });

  it("shows a recoverable empty and error state", async () => {
    const api = fakeApi({ get: vi.fn().mockRejectedValue(new Error("Bağlantı yok")) });
    render(<><PromptLibrary api={api}/><ToastStack/></>);
    expect(await screen.findByRole("alert")).toHaveTextContent("Bağlantı yok");
    fireEvent.click(screen.getByRole("button", { name: "Yenile" }));
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(4));
  });

  it("paginates past the first 100 history records", async () => {
    const get = vi.fn().mockImplementation(async (path: string) => {
      if (path === "/api/promptlar") return { promptlar: [] };
      if (path.includes("sayfa=1")) return { toplam: 101, kayitlar: [{ kayit: "page-1.json", dosya: "page-1.png", prompt: "First page prompt", url: "/page-1.png", tur: "image" }] };
      return { toplam: 101, kayitlar: [{ kayit: "page-2.json", dosya: "page-2.png", prompt: "Second page prompt", url: "/page-2.png", tur: "image" }] };
    });
    render(<><PromptLibrary api={fakeApi({ get })}/><ToastStack/></>);
    fireEvent.click(await screen.findByRole("button", { name: "Promptlar" }));

    expect((await screen.findAllByText("First page prompt")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Sonraki sayfa" }));
    expect((await screen.findAllByText("Second page prompt")).length).toBeGreaterThan(0);
    await waitFor(() => expect(get).toHaveBeenCalledWith("/api/gecmis?sayfa=2&adet=100&q=&favoriler=0"));
    expect(screen.getByText("2 / 2")).toBeInTheDocument();
  });
});
