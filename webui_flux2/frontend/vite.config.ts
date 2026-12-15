import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig(() => {
  const mainTarget = process.env.WEBUI_DEV_MAIN_TARGET ?? "http://127.0.0.1:8189";
  const setupTarget = process.env.WEBUI_DEV_SETUP_TARGET ?? "http://127.0.0.1:8192";
  const mainProxy = { target: mainTarget, changeOrigin: false };
  const mainApiPaths = [
    "/api/app-restart", "/api/app-update", "/api/arsiv", "/api/ayarlar", "/api/backup-export",
    "/api/backup-import", "/api/backup-progress", "/api/backup-upload", "/api/ben", "/api/cikis",
    "/api/durum", "/api/gecmis", "/api/giris", "/api/is", "/api/isler", "/api/kasa",
    "/api/kullanici", "/api/kullanicilar", "/api/kurulum", "/api/kurulum-durumu", "/api/kutuphane",
    "/api/kuyruk", "/api/llm", "/api/log", "/api/loras", "/api/pod-kurulum", "/api/prompt-gecmisi", "/api/prompt-uret",
    "/api/promptlar", "/api/r2-backup", "/api/r2-backup-create", "/api/r2-backup-delete",
    "/api/r2-backup-download", "/api/r2-backup-prepare-restore", "/api/r2-backup-save", "/api/r2-backups",
    "/api/setup-state", "/api/sifre", "/api/sistem", "/api/sohbet", "/api/sohbetler",
    "/api/storage-clean", "/api/sunucu-hazir", "/api/system-settings", "/gecmis", "/arsiv",
  ];
  const proxy: Record<string, string | { target: string; changeOrigin: boolean }> = Object.fromEntries(mainApiPaths.map(path => [path, mainProxy]));
  proxy["/api/sunucu-hazir"] = mainProxy;
  proxy["/api/setup-state"] = { target: setupTarget, changeOrigin: true };
  return {
    plugins: [react(), tailwindcss()],
    server: { proxy, allowedHosts: [".ts.net"] },

  };
});
