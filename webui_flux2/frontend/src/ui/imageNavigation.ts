/** The outer thirds navigate; the center toggles the full-screen view. */
export function imageClickZone(event: { clientX: number; currentTarget: EventTarget & Element }): -1 | 0 | 1 {
  const rect = event.currentTarget.getBoundingClientRect();
  if (!rect.width) return 0;
  const x = (event.clientX - rect.left) / rect.width;
  return x < 1 / 3 ? -1 : x > 2 / 3 ? 1 : 0;
}
