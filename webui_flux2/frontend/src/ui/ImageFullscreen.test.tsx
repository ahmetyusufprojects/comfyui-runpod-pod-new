import { describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ImageFullscreen } from "./ImageFullscreen";

describe("görsel gezinme bölgeleri", () => {
  it("dikey görselin kendi kenarlarında gezinir, ortasında kapatır", () => {
    const onClose = vi.fn(); const onStep = vi.fn();
    render(<ImageFullscreen src="/ornek.png" onClose={onClose} onStep={onStep}/>);
    const dialog = screen.getByRole("dialog");
    const img = screen.getByAltText("Tam ekran görsel") as HTMLImageElement;
    Object.defineProperties(img, {naturalWidth:{value:400},naturalHeight:{value:800}});
    vi.spyOn(img, "getBoundingClientRect").mockReturnValue({left:0,width:1200,height:800} as DOMRect);
    fireEvent.click(dialog, { clientX: 425 });
    fireEvent.click(dialog, { clientX: 775 });
    expect(onStep.mock.calls).toEqual([[-1], [1]]);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(dialog, { clientX: 600 });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("çift tıklama görseli tıklanan noktaya kenetleyerek büyütür/küçültür", () => {
    cleanup();
    const onClose = vi.fn();
    render(<ImageFullscreen src="/ornek.png" onClose={onClose}/>);
    const dialog = screen.getByRole("dialog");
    const img = screen.getByAltText("Tam ekran görsel") as HTMLImageElement;
    fireEvent.doubleClick(dialog, { clientX: 200, clientY: 150 });
    expect(img.style.transform).toContain("scale(2.5)");
    fireEvent.doubleClick(dialog, { clientX: 200, clientY: 150 });
    expect(img.style.transform).toContain("scale(1)");
    expect(onClose).not.toHaveBeenCalled();
  });
});
