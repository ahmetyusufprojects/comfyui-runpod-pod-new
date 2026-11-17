import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ProductionApi } from "../../lib/api/client";
import { GalleryWorkspace } from "./GalleryWorkspace";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function fakeApi(overrides: Partial<ProductionApi> = {}): ProductionApi {
  return {
    setup: vi.fn().mockResolvedValue({ kurulu: true }),
    me: vi.fn().mockResolvedValue({}),
    vault: vi.fn().mockResolvedValue({ acik: true }),
    status: vi.fn().mockResolvedValue({}),
    settings: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({ silindi: true, silinen: 1 }),
    get: vi.fn().mockImplementation((path: string) => {
      if (path.startsWith("/api/arsiv")) return Promise.resolve({ toplam: 2, kayitlar: [
        { hash: "a".repeat(64), ad: "first.png", url: "/api/arsiv/gorsel/first", thumb: "/api/arsiv/thumb/first", boyut: [800, 600], bayt: 1000, kaynak_sayisi: 2, kaynaklar: [{ tur: "gecmis", ad: "sample.json" }] },
        { hash: "b".repeat(64), ad: "second.png", url: "/api/arsiv/gorsel/second", thumb: "/api/arsiv/thumb/second", boyut: [600, 800], bayt: 2000 },
      ] });
      if (path === "/api/kutuphane") return Promise.resolve({ fotograflar: [{ ad: "library.png", url: "/kutuphane/library.png", thumb: "/kutuphane/library.png?thumb=1", boyut: [512, 512], bayt: 500 }] });
      if (path.includes("album_id=")) return Promise.resolve({ toplam: 2, kayitlar: [
        { kayit: "album.json", dosya: "one.png", url: "/gecmis/one.png", prompt: "album prompt", tur: "goruntu", width: 512, height: 512, album_id: "c".repeat(64), album_index: 0 },
        { kayit: "album.json", dosya: "two.png", url: "/gecmis/two.png", prompt: "album prompt", tur: "goruntu", width: 512, height: 512, album_id: "c".repeat(64), album_index: 1 },
      ] });
      if (path.startsWith("/api/gecmis")) return Promise.resolve({ toplam: 1, kayitlar: [{ kayit: "album.json", dosya: "cover.png", url: "/gecmis/cover.png", prompt: "A two-image set", tur: "goruntu", album: true, album_id: "c".repeat(64), album_count: 2, album_index: 0 }] });
      return Promise.resolve({});
    }),
    ...overrides,
  };
}

describe("React galeri", () => {
  it("arşivi sayfalı yükler, seçim kipinde çoklu kaldırma isteği gönderir", async () => {
    const api = fakeApi();
    vi.stubGlobal("confirm", vi.fn(() => true));
    render(<GalleryWorkspace api={api} />);

    expect(await screen.findByRole("navigation", { name: "Galeri bölümleri" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "first.png ayrıntılarını aç" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Seç" }));
    fireEvent.click(screen.getByRole("button", { name: "first.png seç" }));
    fireEvent.click(screen.getByRole("button", { name: "second.png seç" }));
    fireEvent.click(screen.getByRole("button", { name: "Arşivden kaldır" }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/arsiv/sil-coklu", { hashes: ["a".repeat(64), "b".repeat(64)] }));
  });

  it("arşivde sayfa değiştirirken önceki seçimleri korur", async () => {
    const firstHash = "a".repeat(64), secondHash = "b".repeat(64);
    const api = fakeApi({
      get: vi.fn().mockImplementation(async (path: string) => {
        if (path.startsWith("/api/arsiv?")) {
          const page = new URLSearchParams(path.split("?")[1]).get("sayfa");
          return page === "2"
            ? { toplam: 25, kayitlar: [{ hash: secondHash, ad: "page-two.png", url: "/page-two.png" }] }
            : { toplam: 25, kayitlar: [{ hash: firstHash, ad: "page-one.png", url: "/page-one.png" }] };
        }
        if (path === "/api/ayarlar") return {};
        return {};
      }),
    });
    vi.stubGlobal("confirm", vi.fn(() => true));
    render(<GalleryWorkspace api={api}/>);

    fireEvent.click(await screen.findByRole("button", { name: "Seç" }));
    fireEvent.click(await screen.findByRole("button", { name: "page-one.png seç" }));
    fireEvent.click(screen.getByRole("button", { name: "Sonraki sayfa" }));
    fireEvent.click(await screen.findByRole("button", { name: "page-two.png seç" }));
    expect(screen.getByText("2 görsel seçildi")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Arşivden kaldır" }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/arsiv/sil-coklu", { hashes: [firstHash, secondHash] }));
  });

  it("görsel ayrıntı görünümünü tam ekran medya sahnesi ve aşağıdaki ayrıntı akışı olarak açar", async () => {
    const api = fakeApi();
    api.get = vi.fn(async (path: string) => path === "/api/ayarlar" ? {} : path.startsWith("/api/gecmis") ? { toplam: 1, kayitlar: [
      { kayit: "synthetic-job.json", dosya: "first.png", url: "/gecmis/first.png", prompt: "Synthetic", tur: "goruntu" },
    ] } : {}) as ProductionApi["get"];
    render(<GalleryWorkspace api={api} initialTab="history" />);
    fireEvent.click(await screen.findByRole("button", { name: "first.png ayrıntılarını aç" }));
    const dialog = screen.getByRole("dialog", { name: "first.png" });
    expect(dialog).not.toHaveClass("is-video");
    expect(dialog.querySelector(".gallery-preview--image-only img")).toBeInTheDocument();
    expect(dialog.querySelector(".gallery-detail")).toBeInTheDocument();
    expect(dialog.querySelector(".gallery-dialog__footer")).toBeInTheDocument();
  });

  it("kütüphane görselini açıp referans olarak aktarır", async () => {
    const api = fakeApi();
    const useReference = vi.fn();
    render(<GalleryWorkspace api={api} initialTab="library" onUseReference={useReference} />);

    fireEvent.click(await screen.findByRole("button", { name: "library.png ayrıntılarını aç" }));
    fireEvent.click(screen.getByRole("button", { name: "Üretimde kullan" }));

    expect(useReference).toHaveBeenCalledWith({ url: "/kutuphane/library.png", name: "library.png", width: 512, height: 512 });
  });

  it("albüm kartından sayfalı albüm görünümüne geçer", async () => {
    const api = fakeApi();
    render(<GalleryWorkspace api={api} initialTab="history" />);

    fireEvent.click(await screen.findByRole("button", { name: /A two-image set/ }));
    expect(await screen.findByRole("button", { name: "one.png ayrıntılarını aç" })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(expect.stringContaining("album_id="));
    expect(screen.getByRole("heading", { name: "A two-image set" })).toBeInTheDocument();
  });

  it("üretim geçmişi kaydını eski silme API sözleşmesiyle kaldırır", async () => {
    const api = fakeApi();
    vi.stubGlobal("confirm", vi.fn(() => true));
    api.get = vi.fn(async (path: string) => {
      if (path === "/api/ayarlar") return {};
      if (path.startsWith("/api/gecmis")) return { toplam: 1, kayitlar: [
        { kayit: "synthetic-job.json", dosya: "result.png", url: "/gecmis/result.png", prompt: "synthetic prompt", tur: "goruntu" },
      ] };
      return {};
    }) as ProductionApi["get"];
    render(<GalleryWorkspace api={api} initialTab="history"/>);
    fireEvent.click(await screen.findByRole("button", { name: "result.png ayrıntılarını aç" }));
    fireEvent.click(screen.getByRole("button", { name: "Geçmişten sil" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/gecmis/sil", { kayit: "synthetic-job.json" }));
  });

  it("üretim geçmişi görünüm tercihini kullanıcı ayarlarında saklar", async () => {
    const api = fakeApi();
    api.get = vi.fn(async (path: string) => {
      if (path === "/api/ayarlar") return { ayarlar: { ui: { history_view: "izgara" } } };
      if (path.startsWith("/api/gecmis")) return { toplam: 0, kayitlar: [] };
      return {};
    }) as ProductionApi["get"];
    render(<GalleryWorkspace api={api} initialTab="history"/>);
    fireEvent.click(await screen.findByRole("button", { name: "Akış" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/ayarlar", { ui: { history_view: "akis" } }));
  });

  it("albümleme ve sinematik renk tercihlerini ayarlardan yükler ve albüm değişikliğini saklar", async () => {
    const api = fakeApi({
      get: vi.fn().mockImplementation((path: string) => path === "/api/ayarlar"
        ? Promise.resolve({ ayarlar: { ui: { history_albums: false, cinematic_mode: "vivid" } } })
        : path.startsWith("/api/gecmis") ? Promise.resolve({ toplam: 0, kayitlar: [] }) : Promise.resolve({})),
    });
    render(<GalleryWorkspace api={api} initialTab="history"/>);

    expect(await screen.findByRole("main")).toHaveAttribute("data-cinematic-mode", "vivid");
    const albumToggle = await screen.findByLabelText("Albümleri grupla");
    expect(albumToggle).not.toBeChecked();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(expect.stringContaining("albume_gore=0"), expect.any(AbortSignal)));
    fireEvent.click(albumToggle);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/ayarlar", { ui: { history_albums: true } }));
  });

  it("geçmişi temizleme API'sini çağırıp kullanıcıya sonucu gösterir", async () => {
    const api = fakeApi({
      post: vi.fn().mockResolvedValue({ temizlendi: 3 }),
      get: vi.fn().mockImplementation((path: string) => path.startsWith("/api/gecmis")
        ? Promise.resolve({ toplam: 3, kayitlar: [{ kayit: "sample.json", dosya: "sample.png", url: "/gecmis/sample.png", prompt: "sample", tur: "goruntu" }] })
        : Promise.resolve({})),
    });
    vi.stubGlobal("confirm", vi.fn(() => true));
    render(<GalleryWorkspace api={api} initialTab="history"/>);

    const clearButton = await screen.findByRole("button", { name: "Geçmişi temizle" });
    await waitFor(() => expect(clearButton).toBeEnabled());
    fireEvent.click(clearButton);

    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/api/gecmis/temizle", {}));
    expect(await screen.findByText("3 kayıt temizlendi.")).toBeInTheDocument();
  });

  it("geçmiş ayrıntısında tam kaydı alır ve ayar yükleme/yeniden üretme eylemlerini aktarır", async () => {
    const metadata = {
      prompt: "final prompt", prompt_tr: "ilk istek", prompt_en: "final prompt", prompt_islem: "prompt_destek",
      negative: "low quality", model: "z_image", steps: 24, cfg: 1.2, sampler: "res_multistep", seed: 42,
      width: 1024, height: 1536,
    };
    const api = fakeApi({
      get: vi.fn().mockImplementation((path: string) => {
        if (path === "/api/ayarlar") return Promise.resolve({});
        if (path.startsWith("/api/gecmis")) return Promise.resolve({ toplam: 1, kayitlar: [
          { kayit: "full-record.json", dosya: "result.png", url: "/gecmis/result.png", prompt: "final prompt", tur: "goruntu" },
        ] });
        if (path === "/gecmis/full-record.json") return Promise.resolve(metadata);
        return Promise.resolve({});
      }),
    });
    const restore = vi.fn(), repeat = vi.fn();
    render(<GalleryWorkspace api={api} initialTab="history" onRestoreSettings={restore} onRepeat={repeat}/>);

    fireEvent.click(await screen.findByRole("button", { name: "result.png ayrıntılarını aç" }));
    expect(await screen.findByText("Prompt Stüdyosu girdisi")).toBeInTheDocument();
    expect(screen.getByText("24")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith("/gecmis/full-record.json", expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Ayarları yükle" }));
    fireEvent.click(screen.getByRole("button", { name: "Yeniden oluştur (aynı promptla)" }));

    expect(restore).toHaveBeenCalledWith(expect.objectContaining({ ...metadata, kayit: "full-record.json", dosya: "result.png" }));
    expect(repeat).toHaveBeenCalledWith(expect.objectContaining({ ...metadata, kayit: "full-record.json", dosya: "result.png" }));
  });

  it("görsel iyileştirmeyi var olan kuyruk sözleşmesiyle gönderir", async () => {
    const post = vi.fn().mockResolvedValue({ is_id: "enhance-job" });
    const api = fakeApi({
      post,
      get: vi.fn().mockImplementation((path: string) => path.startsWith("/api/gecmis")
        ? Promise.resolve({ toplam: 1, kayitlar: [{ kayit: "image-job.json", dosya: "photo.png", url: "/gecmis/photo.png", prompt: "portrait", tur: "goruntu" }] })
        : path === "/gecmis/image-job.json" ? Promise.resolve({ prompt: "portrait" }) : Promise.resolve({})),
    });
    render(<GalleryWorkspace api={api} initialTab="history"/>);
    fireEvent.click(await screen.findByRole("button", { name: "photo.png ayrıntılarını aç" }));
    fireEvent.change(await screen.findByLabelText("İyileştirme modeli"), { target: { value: "realesrgan" } });
    fireEvent.change(screen.getByLabelText("İyileştirme büyütme katsayısı"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Görseli yükselt" }));

    await waitFor(() => expect(post).toHaveBeenCalledWith("/api/kuyruk", {
      postprocess: "image", is_tipi: "goruntu-iyilestirme", kayit: "image-job.json", dosya: "photo.png",
      enhance_preset: "realesrgan", scale: 3, fps_multiplier: 1,
    }));
    expect(await screen.findByText("Kuyruğa eklendi · enhance-job")).toBeInTheDocument();
  });

  it("kapaksız videolar için ilk kare önizleme videosu gösterir", async () => {
    const api = fakeApi({
      get: vi.fn().mockImplementation((path: string) => path.startsWith("/api/gecmis")
        ? Promise.resolve({ toplam: 1, kayitlar: [{ kayit: "video-job.json", dosya: "clip.mp4", url: "/gecmis/clip.mp4", prompt: "video", tur: "video" }] })
        : Promise.resolve({})),
    });
    render(<GalleryWorkspace api={api} initialTab="history"/>);

    expect(await screen.findByLabelText("Video önizlemesi")).toHaveAttribute("src", "/gecmis/clip.mp4");
  });

  it("son geçmiş kaydı silinince geçersiz son sayfada kalmaz", async () => {
    let deleted = false;
    const get = vi.fn().mockImplementation((path: string) => {
      if (path === "/api/ayarlar") return Promise.resolve({});
      if (path.startsWith("/api/gecmis?")) {
        const page = new URLSearchParams(path.split("?")[1]).get("sayfa");
        return page === "2"
          ? Promise.resolve({ toplam: 13, kayitlar: [{ kayit: "last.json", dosya: "last.png", url: "/gecmis/last.png", prompt: "last", tur: "goruntu" }] })
          : Promise.resolve({ toplam: deleted ? 12 : 13, kayitlar: [{ kayit: "first.json", dosya: "first.png", url: "/gecmis/first.png", prompt: "first", tur: "goruntu" }] });
      }
      if (path === "/gecmis/last.json") return Promise.resolve({ prompt: "last" });
      return Promise.resolve({});
    });
    const post = vi.fn().mockImplementation(async () => { deleted = true; return { silindi: true }; });
    const api = fakeApi({ get: get as ProductionApi["get"], post: post as ProductionApi["post"] });
    vi.stubGlobal("confirm", vi.fn(() => true));
    render(<GalleryWorkspace api={api} initialTab="history"/>);

    fireEvent.click(await screen.findByRole("button", { name: "Sonraki sayfa" }));
    fireEvent.click(await screen.findByRole("button", { name: "last.png ayrıntılarını aç" }));
    fireEvent.click(await screen.findByRole("button", { name: "Geçmişten sil" }));

    await waitFor(() => expect(get).toHaveBeenCalledWith(expect.stringContaining("sayfa=1"), expect.any(AbortSignal)));
    expect(await screen.findByRole("button", { name: "first.png ayrıntılarını aç" })).toBeInTheDocument();
  });

  it("ızgarayı iki sütun kare ve etiketsiz tutup akışı tek sütun tam görsel olarak sunar", async () => {
    const api = fakeApi();
    const { container } = render(<GalleryWorkspace api={api} initialTab="library" />);
    const card = await screen.findByRole("button", { name: "library.png ayrıntılarını aç" });
    const grid = container.querySelector(".gallery-grid");
    expect(grid).not.toBeNull();
    expect(grid).not.toHaveClass("gallery-grid--flow");
    expect(card.querySelector(".gallery-card__info")).toBeInTheDocument();
    expect(card.querySelector(".gallery-card__image img")).toHaveAttribute("src", "/kutuphane/library.png?thumb=1");

    fireEvent.click(screen.getByRole("group", { name: "Kütüphane görünümü" }).querySelectorAll("button")[1]);
    expect(grid).toHaveClass("gallery-grid--flow");
    expect(card.querySelector(".gallery-card__info")).toBeInTheDocument();
    expect(card.querySelector(".gallery-card__image img")).toHaveAttribute("src", "/kutuphane/library.png?thumb=1");
    const albumCard = document.createElement("button");
    albumCard.className = "gallery-album-card";
    const albumGrid = document.createElement("div");
    albumGrid.className = "gallery-grid";
    albumGrid.append(albumCard);
    expect(albumGrid).not.toHaveClass("gallery-grid--flow");
  });

  it("medyayı tam ekran görsel sunumunda açıp X ve Escape ile kapatır", async () => {
    const api = fakeApi();
    render(<GalleryWorkspace api={api} initialTab="library" />);
    fireEvent.click(await screen.findByRole("button", { name: "library.png ayrıntılarını aç" }));
    const dialog = screen.getByRole("dialog", { name: "library.png" });
    expect(dialog).toBeInTheDocument();
    expect(dialog.querySelector(".gallery-preview img")).toHaveAttribute("alt", "");
    expect(dialog.querySelector(".gallery-detail")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ayrıntıları kapat" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "library.png ayrıntılarını aç" }));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("albümün son görselinden sonraki albümün ilk görseline geçer", async () => {
    const firstId = "a".repeat(64), secondId = "b".repeat(64);
    const api = fakeApi({
      get: vi.fn().mockImplementation(async (path: string) => {
        if (path === "/api/ayarlar") return {};
        if (path.includes(`album_id=${firstId}`)) return { toplam: 1, kayitlar: [
          { kayit: "first.json", dosya: "first.png", url: "/gecmis/first.png", prompt: "First album", tur: "goruntu", album_id: firstId },
        ] };
        if (path.includes(`album_id=${secondId}`)) return { toplam: 1, kayitlar: [
          { kayit: "second.json", dosya: "second.png", url: "/gecmis/second.png", prompt: "Second album", tur: "goruntu", album_id: secondId },
        ] };
        if (path.startsWith("/api/gecmis")) return { toplam: 2, kayitlar: [
          { kayit: "first.json", dosya: "first.png", url: "/gecmis/first.png", prompt: "First album", tur: "goruntu", album: true, album_id: firstId, album_count: 1, album_index: 0 },
          { kayit: "second.json", dosya: "second.png", url: "/gecmis/second.png", prompt: "Second album", tur: "goruntu", album: true, album_id: secondId, album_count: 1, album_index: 1 },
        ] };
        return {};
      }),
    });
    render(<GalleryWorkspace api={api} initialTab="history"/>);
    fireEvent.click(await screen.findByRole("button", { name: /First album/ }));
    fireEvent.click(await screen.findByRole("button", { name: "first.png ayrıntılarını aç" }));
    fireEvent.click(screen.getByRole("button", { name: "Sonraki öğe" }));
    expect(await screen.findByRole("heading", { name: "second.png" })).toBeInTheDocument();
  });
});
