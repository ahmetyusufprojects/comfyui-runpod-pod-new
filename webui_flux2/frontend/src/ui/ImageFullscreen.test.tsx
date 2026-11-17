import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ImageFullscreen } from "./ImageFullscreen";

describe("görsel gezinme bölgeleri", () => {
  it("kenarlarda gezinir, ortada kapatır", () => {
    const onClose = vi.fn(); const onStep = vi.fn();
    render(<ImageFullscreen src="/ornek.png" onClose={onClose} onStep={onStep}/>);
    const dialog = screen.getByRole("dialog");
    vi.spyOn(dialog, "getBoundingClientRect").mockReturnValue({ left: 0, width: 300 } as DOMRect);
    fireEvent.click(dialog, { clientX: 30 });
    fireEvent.click(dialog, { clientX: 270 });
    expect(onStep.mock.calls).toEqual([[-1], [1]]);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(dialog, { clientX: 150 });
    expect(onClose).toHaveBeenCalledOnce();
  });
});
