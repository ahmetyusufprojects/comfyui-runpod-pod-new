import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { BottomSheet } from "./BottomSheet";

afterEach(() => cleanup());

describe("alt panel", () => {
  it("kapalıyken hiçbir şey render etmez", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open={false} onClose={onClose} title="Başlık">
        <p>İçerik</p>
      </BottomSheet>,
    );
    expect(screen.queryByText("İçerik")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("açıkken başlığı ve içeriği render eder, başlık dizgeyse aria-label olur", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open onClose={onClose} title="Ayarlar">
        <p>Panel içeriği</p>
      </BottomSheet>,
    );
    expect(screen.getByText("Ayarlar")).toBeInTheDocument();
    expect(screen.getByText("Panel içeriği")).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveAttribute("aria-label", "Ayarlar");
    expect(screen.getByRole("dialog")).toHaveAttribute("aria-modal", "true");
  });

  it("ariaLabel verilirse onu kullanır", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open onClose={onClose} title={<span>Karmaşık</span>} ariaLabel="Özel etiket">
        <p>İçerik</p>
      </BottomSheet>,
    );
    expect(screen.getByRole("dialog")).toHaveAttribute("aria-label", "Özel etiket");
  });

  it("X düğmesi onClose çağırır", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open onClose={onClose} title="Başlık">
        <p>İçerik</p>
      </BottomSheet>,
    );
    fireEvent.click(screen.getByRole("button", { name: /kapat/i }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("Escape tuşu onClose çağırır", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open onClose={onClose} title="Başlık">
        <p>İçerik</p>
      </BottomSheet>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("saydam katmana tıklamak onClose çağırır, panele tıklamak çağırmaz", () => {
    const onClose = vi.fn();
    render(
      <BottomSheet open onClose={onClose} title="Başlık">
        <p>İçerik</p>
      </BottomSheet>,
    );
    fireEvent.click(screen.getByText("İçerik"));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("bottom-sheet-scrim"));
    expect(onClose).toHaveBeenCalledOnce();
  });
});
