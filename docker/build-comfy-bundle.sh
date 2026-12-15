#!/usr/bin/env bash
# Build one portable ComfyUI bundle (ComfyUI source + ready comfy-venv)
# for a single CUDA tier. Usage:
#   docker/build-comfy-bundle.sh <cu126|cu128|cu130> <output-dir>
# Output: <output-dir>/comfy-portable-<tier>-<ref12>.tar.zst (or .tar.gz
# when zstd is unavailable) plus a sibling .sha256 file. The tarball holds
# exactly two top-level dirs: ComfyUI/ and comfy-venv/, matching the paths
# the pod installer expects (_ctx.COMFY and _ctx.ROOT/comfy-venv).
set -euo pipefail

TIER="${1:-}"
OUT_DIR="${2:-}"
case "$TIER" in
  cu126|cu128|cu130) ;;
  *) echo "usage: $0 <cu126|cu128|cu130> <output-dir>" >&2; exit 2 ;;
esac
if [ -z "$OUT_DIR" ]; then
  echo "usage: $0 <cu126|cu128|cu130> <output-dir>" >&2; exit 2
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# COMFY_REF is pinned in webui_flux2/pod_setup.py; keep a single source.
COMFY_REF="$(sed -n 's/^COMFY_REF *= *"\([0-9a-f]\{40\}\)".*/\1/p' \
  "$REPO_ROOT/webui_flux2/pod_setup.py" | head -n 1)"
if ! printf '%s' "$COMFY_REF" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "COMFY_REF okunamadı: webui_flux2/pod_setup.py" >&2; exit 1
fi
REF12="$(printf '%s' "$COMFY_REF" | cut -c1-12)"
echo "[bundle] tier=$TIER ref=$COMFY_REF"

command -v uv >/dev/null 2>&1 || { echo "uv bulunamadı" >&2; exit 1; }
command -v git >/dev/null 2>&1 || { echo "git bulunamadı" >&2; exit 1; }
command -v python3.12 >/dev/null 2>&1 || { echo "python3.12 bulunamadı" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"
mkdir -p "$STAGE" "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

# --- ComfyUI source at the pinned ref (same fetch-by-sha as installer) ---
git init -q "$STAGE/ComfyUI"
git -C "$STAGE/ComfyUI" fetch --depth 1 https://github.com/Comfy-Org/ComfyUI.git "$COMFY_REF"
git -C "$STAGE/ComfyUI" checkout -q --detach FETCH_HEAD
rm -rf "$STAGE/ComfyUI/.git"

# --- venv: python3.12 + tier torch, then ComfyUI requirements -----------
# Torch versions/index mirror webui_flux2/pod_setup_modules/installer.py
# (_install_comfy): torch==2.11.0 / torchvision==0.26.0 from
# https://download.pytorch.org/whl/<tier> (torchaudio at the same release).
uv venv --python python3.12 "$STAGE/comfy-venv"
PY="$STAGE/comfy-venv/bin/python"
uv pip install --python "$PY" --index-url "https://download.pytorch.org/whl/$TIER" \
  "torch==2.11.0" "torchvision==0.26.0" "torchaudio==2.11.0"
# Same extra pins the pod installer installs after requirements.txt.
uv pip install --python "$PY" -r "$STAGE/ComfyUI/requirements.txt" \
  "transformers>=4.50.3,<5" "huggingface-hub<1"

# Import smoke only: the builder need not have a GPU. If a requirements
# install silently replaced the tier wheel (wrong CUDA), reinstall the
# tier trio once and re-check.
expected_cuda="${TIER#cu}"
expected_cuda="${expected_cuda:0:2}.${expected_cuda:2}"
smoke() {
  "$PY" -c "import torch; print(torch.__version__, torch.version.cuda)"
}
actual_cuda="$(smoke | awk '{print $2}')"
if [ "$actual_cuda" != "$expected_cuda" ]; then
  echo "[bundle] CUDA sürümü $actual_cuda (beklenen $expected_cuda); tier tekerlekleri yeniden kuruluyor" >&2
  uv pip install --python "$PY" --index-url "https://download.pytorch.org/whl/$TIER" \
    "torch==2.11.0" "torchvision==0.26.0" "torchaudio==2.11.0"
  smoke
fi

# --- Trim caches, then pack ----------------------------------------------
find "$STAGE" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE" -name '*.pyc' -delete
rm -rf "${UV_CACHE_DIR:-$HOME/.cache/uv}/comfy-bundle-tmp" 2>/dev/null || true

ARCHIVE_BASENAME="comfy-portable-$TIER-$REF12"
if command -v zstd >/dev/null 2>&1 && tar --help 2>/dev/null | grep -q -- '--zstd'; then
  ARCHIVE="$OUT_DIR/$ARCHIVE_BASENAME.tar.zst"
  tar --zstd -cf "$ARCHIVE" -C "$STAGE" ComfyUI comfy-venv
else
  ARCHIVE="$OUT_DIR/$ARCHIVE_BASENAME.tar.gz"
  tar -czf "$ARCHIVE" -C "$STAGE" ComfyUI comfy-venv
fi
(cd "$OUT_DIR" && sha256sum "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256")
echo "[bundle] hazır: $ARCHIVE"
