import ReactDOM from "react-dom/client";
import { ProductionWorkspace } from "./features/production/ProductionWorkspace";
import type { ProductionApi } from "./lib/api/client";
import "./styles.css";

const artwork = (label: string, background: string, foreground: string) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 480"><rect width="720" height="480" fill="${background}"/><circle cx="560" cy="120" r="68" fill="${foreground}" opacity=".24"/><path d="M0 390 180 210l115 120 120-145 305 240v55H0z" fill="${foreground}" opacity=".45"/><text x="360" y="270" text-anchor="middle" font-family="sans-serif" font-size="26" fill="${foreground}">${label}</text></svg>`)}`;
const alpine = artwork("Synthetic landscape", "#252d3d", "#e7edf5");
const architecture = artwork("Synthetic architecture", "#34271f", "#f0c39d");
const api: ProductionApi = {
  setup: async () => ({ kurulu: true, runpod: true }),
  me: async () => ({ kullanici: "synthetic", rol: "user" }),
  vault: async () => ({ acik: true }),
  status: async () => ({ model_instances: [
    { id: "z-image", family: "z_image", name: "Z-Image Turbo · Hazır", engine: "comfy", ready: true },
    { id: "krea", family: "krea2", name: "Krea 2 · Kurulum bekliyor", engine: "comfy", ready: false },
    { id: "wan22", family: "wan22_video", name: "Wan 2.2 · Hazır", engine: "comfy", ready: true },
  ] }),
  settings: async () => ({ form: { model_instance: "z-image", width: 1024, height: 1024 } }),
  post: async <T,>() => ({ is_id: "synthetic-job" } as T),
  get: async <T,>(path: string) => (path === "/api/ayarlar" ? ({ ayarlar: { ui: { history_width: 360, history_view: "izgara" } } }) : path === "/api/isler" ? ({ isler: [] }) : path.startsWith("/api/gecmis?") ? ({ toplam: 3, kayitlar: [
    { kayit: "synthetic-1.json", dosya: "synthetic-landscape.png", tur: "goruntu", url: alpine, thumb: alpine, tarih: "2026-11-16T12:30:00", prompt: "Sisli dağların üzerinde gün doğumu", model: "Z-Image Turbo", yildiz: true },
    { kayit: "synthetic-2.json", dosya: "synthetic-architecture.png", tur: "goruntu", url: architecture, thumb: architecture, tarih: "2026-11-15T18:10:00", prompt: "Minimalist taş mimari ve sıcak ışık", model: "Flux 2 Klein", yildiz: false },
    { kayit: "synthetic-3.json", dosya: "synthetic-motion.mp4", tur: "video", url: "", thumb: artwork("Synthetic video", "#1e3430", "#c0e1d0"), video_poster_url: artwork("Synthetic video", "#1e3430", "#c0e1d0"), tarih: "2026-11-14T09:05:00", prompt: "Çiçeğin üzerinde süzülen arı", model: "Wan 2.2", yildiz: false },
  ] }) : ({ durum: "calisiyor", ilerleme: { oran: 0 } })) as T,
};

ReactDOM.createRoot(document.getElementById("root")!).render(<ProductionWorkspace api={api} embedded onOpenLibrary={() => window.alert("Sentetik önizleme: Kütüphane açılamıyor.")} onOpenPromptStudio={() => window.alert("Sentetik önizleme: Prompt Stüdyosu açılamıyor.")} />);
