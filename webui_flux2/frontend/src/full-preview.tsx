import ReactDOM from "react-dom/client";
import { App } from "./ui/App";
import type { JsonRecord, ProductionApi } from "./lib/api/client";
import "./styles.css";
import "./ui/WorkspaceShell.css";

const image = (title: string, hue: number) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 480"><rect width="720" height="480" fill="hsl(${hue} 27% 18%)"/><circle cx="560" cy="110" r="72" fill="hsl(${hue} 44% 70%)" opacity=".4"/><path d="M0 390 170 180l130 160 115-120 305 240v20H0z" fill="hsl(${hue} 30% 58%)"/><text x="360" y="440" text-anchor="middle" font-family="sans-serif" font-size="20" fill="#fff">${title}</text></svg>`)}`;
const photos = [image("Synthetic landscape", 213), image("Synthetic architecture", 28), image("Synthetic garden", 146)];
const job = (id: string, prompt: string, file: string, starred: boolean) => ({ kayit: id, dosya: file, tur: "goruntu", url: photos[Number(id.slice(-1)) % photos.length], thumb: photos[Number(id.slice(-1)) % photos.length], prompt, model: "Z-Image Turbo", tarih: new Date().toISOString(), yildiz: starred });
const syntheticPrompts = [
  { id: "prompt-1", positive: "Soft golden light over a quiet coastal town", positive_tr: "Sahil kasabasında yumuşak altın ışık", negative: "blur, artifacts", tags: ["coastal", "golden hour"], mod: "gorsel", yildiz: true, tarih: new Date().toISOString(), images: [photos[0]], generation_count: 2 },
  { id: "prompt-2", positive: "A tiny glass greenhouse after rain", positive_tr: "Yağmurdan sonra küçük cam sera", negative: "text", tags: ["greenhouse", "rain"], mod: "video", yildiz: false, tarih: new Date().toISOString(), images: [photos[1]], generation_count: 1 },
];
const api: ProductionApi = {
  setup: async () => ({ kurulu: true, runpod: true }),
  me: async () => ({ kullanici: "synthetic-admin", rol: "admin" }),
  vault: async () => ({ acik: true }),
  status: async () => ({ comfy: true, llm: { canli: false }, llm_models: [], model_instances: [
    { id: "z-image", family: "z_image", name: "Z-Image Turbo · Hazır", engine: "comfy", ready: true },
    { id: "flux-klein", family: "flux2_klein", name: "Flux 2 Klein · Hazır", engine: "comfy", ready: true },
    { id: "wan22", family: "wan22_video", name: "Wan 2.2 · Hazır", engine: "comfy", ready: true },
  ] }),
  settings: async () => ({ ayarlar: { form: { model_instance: "z-image", width: 1024, height: 1024 }, ui: { history_width: 360, history_view: "izgara" } } }),
  post: async <T,>(path: string, data: JsonRecord) => {
    if (path === "/api/ayarlar") return { ok: true } as T;
    if (path === "/api/kuyruk") return { is_id: `synthetic-${Date.now()}` } as T;
    if (path.includes("yildiz")) return { ok: true } as T;
    return { ok: true, is_id: `synthetic-${Date.now()}`, ...data } as T;
  },
  get: async <T,>(path: string) => {
    if (path.startsWith("/api/gecmis")) {
      return { toplam: 3, kayitlar: [
        job("synthetic-1", "Sisli dağların üzerinde gün doğumu", "landscape.png", true),
        job("synthetic-2", "Sıcak ışıklı modern taş mimari", "architecture.png", false),
        job("synthetic-3", "Gün ışığında yeşil bir bahçe", "garden.png", false),
      ] } as T;
    }
    if (path === "/api/isler") return { isler: [] } as T;
    if (path.startsWith("/api/sohbetler")) return { sohbetler: [] } as T;
    if (path.startsWith("/api/prompt-gecmisi")) return { kayitlar: syntheticPrompts } as T;
    if (path === "/api/kutuphane") return { items: [], kayitlar: [], toplam: 0 } as T;
    if (path.startsWith("/api/arsiv")) return { items: [], kayitlar: [], toplam: 0 } as T;
    if (path.startsWith("/api/promptlar")) return { promptlar: syntheticPrompts.map(({ id: _id, positive, negative, ...item }) => ({ ad: positive, prompt: positive, negative, ...item })) } as T;
    if (path.startsWith("/api/sistem")) return { sistem: {}, snapshot: {}, logs: [] } as T;
    return { durum: "hazır", ilerleme: { oran: 0 }, isler: [], ayarlar: {} } as T;
  },
};

ReactDOM.createRoot(document.getElementById("root")!).render(<App api={api} port={8189}/>);
