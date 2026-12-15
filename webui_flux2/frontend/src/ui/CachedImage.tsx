import { cachedImageUrl, peekImageUrl } from "../lib/imageCache";
import { useEffect, useState, type ImgHTMLAttributes } from "react";

// Görseli oturum belleğinden gösterir; ilk açılışta doğrudan URL, hazır olunca blob URL.
export function CachedImage({ src, ...rest }: ImgHTMLAttributes<HTMLImageElement>) {
  const [current, setCurrent] = useState<string>(() => (src ? peekImageUrl(src) ?? src : src ?? ""));
  useEffect(() => {
    let alive = true;
    if (!src) { setCurrent(""); return; }
    setCurrent(peekImageUrl(src) ?? src);
    void cachedImageUrl(src).then(url => { if (alive) setCurrent(url); });
    return () => { alive = false; };
  }, [src]);
  return <img {...rest} src={current} />;
}
