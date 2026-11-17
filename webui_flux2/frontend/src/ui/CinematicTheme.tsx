import { useEffect } from "react";
import type { ProductionApi } from "../lib/api/client";

type Mode = "off" | "soft" | "vivid";

function apply(mode: Mode, images: HTMLImageElement[]) {
  const root = document.documentElement;
  if (mode === "off") {
    root.removeAttribute("data-cinematic-mode");
    ["--cinematic-glow", "--cinematic-background", "--cinematic-wave1", "--cinematic-wave2", "--cinematic-wave3"].forEach(key => root.style.removeProperty(key));
    return;
  }
  const image = images.filter(item => item.complete && item.naturalWidth > 32 && item.getBoundingClientRect().width > 48)
    .sort((a, b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
  let r = 58, g = 96, b = 158;
  if (image) {
    try {
      const canvas = document.createElement("canvas"); canvas.width = canvas.height = 24;
      const context = canvas.getContext("2d", { willReadFrequently: true });
      if (context) {
        context.drawImage(image, 0, 0, 24, 24);
        const pixels = context.getImageData(0, 0, 24, 24).data;
        let totalR = 0, totalG = 0, totalB = 0, count = 0;
        for (let i = 0; i < pixels.length; i += 16) { totalR += pixels[i]; totalG += pixels[i + 1]; totalB += pixels[i + 2]; count++; }
        if (count) { r = totalR / count; g = totalG / count; b = totalB / count; }
      }
    } catch { /* Cross-origin or protected images keep the neutral fallback palette. */ }
  }
  const max = Math.max(r, g, b), min = Math.min(r, g, b), neutral = max - min < 30;
  const sat = neutral ? 8 : mode === "soft" ? 32 : 55;
  const hue = `hsl(${Math.round(210 - (b - r) * 0.38)} ${sat}% ${mode === "soft" ? 17 : 20}%)`;
  root.dataset.cinematicMode = mode;
  root.style.setProperty("--cinematic-glow", `hsl(${Math.round(210 - (b - r) * 0.38)} ${sat}% 48%)`);
  root.style.setProperty("--cinematic-background", hue);
  root.style.setProperty("--cinematic-wave1", `hsl(${Math.round(210 - (b - r) * 0.38)} ${sat}% 13%)`);
  root.style.setProperty("--cinematic-wave2", `hsl(${Math.round(235 - (b - r) * 0.3)} ${sat}% 16%)`);
  root.style.setProperty("--cinematic-wave3", `hsl(${Math.round(185 - (b - r) * 0.3)} ${sat}% 11%)`);
}

export function CinematicTheme({ api }: { api: Pick<ProductionApi, "settings"> }) {
  useEffect(() => {
    let mode: Mode = "off";
    let timer = 0;
    const update = () => apply(mode, [...document.querySelectorAll("img")]);
    const schedule = () => {
      if (mode === "off" || timer) return;
      timer = window.setTimeout(() => { timer = 0; update(); }, 100);
    };
    const setMode = (value: unknown) => {
      if (value === "off" || value === "soft" || value === "vivid") mode = value;
      update();
    };
    const onSettings = (event: Event) => setMode((event as CustomEvent<{ cinematic_mode?: unknown }>).detail?.cinematic_mode);
    const observer = new MutationObserver(schedule);
    observer.observe(document.body, { childList: true, subtree: true });
    window.addEventListener("ui-settings-updated", onSettings);
    void api.settings().then(data => {
      const outer = data.ayarlar && typeof data.ayarlar === "object" ? data.ayarlar as Record<string, unknown> : data;
      const ui = outer.ui && typeof outer.ui === "object" ? outer.ui as Record<string, unknown> : {};
      setMode(ui.cinematic_mode);
    }).catch(() => setMode("off"));
    return () => {
      observer.disconnect(); window.removeEventListener("ui-settings-updated", onSettings);
      if (timer) window.clearTimeout(timer);
      setMode("off");
    };
  }, [api]);
  return null;
}
