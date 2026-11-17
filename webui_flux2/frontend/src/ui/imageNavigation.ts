/** The outer thirds of the visible image navigate; its center toggles full screen. */
export function imageClickZone(event: { clientX: number; currentTarget: EventTarget & Element }): -1 | 0 | 1 {
  const target = event.currentTarget;
  const image = target instanceof HTMLImageElement ? target : target.querySelector("img");
  const rect = (image ?? target).getBoundingClientRect();
  let left = rect.left;
  let width = rect.width;
  if (image && image.naturalWidth && image.naturalHeight && rect.width && rect.height) {
    const scale = Math.min(rect.width / image.naturalWidth, rect.height / image.naturalHeight);
    width = image.naturalWidth * scale;
    left += (rect.width - width) / 2;
  }
  if (!width) return 0;
  const x = (event.clientX - left) / width;
  return x < 1 / 3 ? -1 : x > 2 / 3 ? 1 : 0;
}
