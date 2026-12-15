#!/usr/bin/env python3
"""Upload prebuilt ComfyUI portable bundles to a HuggingFace dataset repo.

Bundles are built by docker/build-comfy-bundle.sh and named
comfy-portable-<tier>-<ref12>.tar.zst|.gz. They are uploaded under
bundles/<tier>/ and the root manifest.json is merged:

    {"schema": 1, "comfy_ref": ..., "updated_at": ...,
     "bundles": {"cu126": {"file": ..., "sha256": ..., "size": ..., "tier": ...}}}

Usage:
    HF_TOKEN=... python3 scripts/upload-comfy-bundle.py <bundle-or-dir> [...]
    python3 scripts/upload-comfy-bundle.py --dry-run <paths>

Env: POD_COMFY_BUNDLE_REPO (default ahhmet0678/comfyui-linux-portable),
HF_TOKEN (required unless --dry-run).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_REPO = "ahhmet0678/comfyui-linux-portable"
TIERS = ("cu126", "cu128", "cu130")
_BUNDLE_RE = re.compile(r"^comfy-portable-(cu126|cu128|cu130)-([0-9a-f]{12})\.tar\.(zst|gz)$")


def parse_bundle_filename(name):
    """Return {'tier', 'ref12'} for a bundle filename, else None."""
    match = _BUNDLE_RE.match(Path(name).name)
    if not match:
        return None
    return {"tier": match.group(1), "ref12": match.group(2)}


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_comfy_ref(repo_root=None):
    """Read the pinned COMFY_REF from webui_flux2/pod_setup.py."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parent.parent
    text = (root / "webui_flux2" / "pod_setup.py").read_text(encoding="utf-8")
    match = re.search(r'^COMFY_REF\s*=\s*"([0-9a-f]{40})"', text, re.M)
    return match.group(1) if match else None


def bundle_entry(path, comfy_ref=None):
    """Manifest entry for one bundle file; sha256/size are None if absent."""
    parsed = parse_bundle_filename(path)
    if parsed is None:
        raise ValueError(f"bundle dosya adı tanınmadı: {path}")
    path = Path(path)
    exists = path.is_file()
    return {
        "file": f"bundles/{parsed['tier']}/{path.name}",
        "sha256": sha256_of(path) if exists else None,
        "size": path.stat().st_size if exists else None,
        "tier": parsed["tier"],
    }


def merge_manifest(existing, entries, comfy_ref, updated_at):
    """Merge new entries (tier -> entry) into an existing manifest dict."""
    manifest = dict(existing) if isinstance(existing, dict) else {}
    bundles = dict(manifest.get("bundles") or {}) if isinstance(manifest.get("bundles"), dict) else {}
    bundles.update(entries)
    return {
        "schema": 1,
        "comfy_ref": comfy_ref,
        "updated_at": updated_at,
        "bundles": bundles,
    }


def collect_bundle_paths(inputs):
    paths = []
    for item in inputs:
        path = Path(item)
        if path.is_dir():
            paths.extend(sorted(
                p for p in path.rglob("*")
                if p.is_file() and parse_bundle_filename(p.name)))
        elif parse_bundle_filename(path.name):
            paths.append(path)
        else:
            print(f"[warn] atlanıyor (bundle adı değil): {item}", file=sys.stderr)
    return paths


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="bundle files and/or directories of bundles")
    parser.add_argument("--repo", default=os.environ.get("POD_COMFY_BUNDLE_REPO") or DEFAULT_REPO)
    parser.add_argument("--comfy-ref", default=None, help="defaults to COMFY_REF in webui_flux2/pod_setup.py")
    parser.add_argument("--dry-run", action="store_true", help="print the plan; no network or token needed")
    args = parser.parse_args(argv)

    bundles = collect_bundle_paths(args.paths)
    if not bundles:
        parser.error("yükylenecek bundle bulunamadı (örn. comfy-portable-cu128-<ref12>.tar.zst)")
    comfy_ref = args.comfy_ref or read_comfy_ref()
    if not comfy_ref:
        print("hata: COMFY_REF bulunamadı; --comfy-ref verin.", file=sys.stderr)
        return 2

    entries = {}
    sides = []
    for path in bundles:
        entry = bundle_entry(path)
        entries[entry["tier"]] = entry
        if Path(str(path) + ".sha256").is_file():
            sides.append(Path(str(path) + ".sha256"))

    if args.dry_run:
        print(f"repo (dataset): {args.repo}")
        print(f"comfy_ref: {comfy_ref}")
        for entry in entries.values():
            print(f"upload: {entry['file']} sha256={entry['sha256']} size={entry['size']}")
        for side in sides:
            print(f"upload: bundles/{parse_bundle_filename(side.name[:-len('.sha256')])['tier']}/{side.name}")
        merged = merge_manifest({}, entries, comfy_ref, _utc_now())
        print("manifest.json (mevcut kayıtlarla birleşecek):")
        print(json.dumps(merged, indent=2, sort_keys=True))
        return 0

    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    if not token:
        print("hata: HF_TOKEN ortam değişkeni gerekli "
              "(dataset'e yazma yetkili token). Dry-run için --dry-run kullanın.", file=sys.stderr)
        return 2
    try:
        from huggingface_hub import HfApi
    except ImportError:
        print("hata: huggingface_hub kurulu değil; `pip install huggingface_hub` çalıştırın.", file=sys.stderr)
        return 2

    api = HfApi(token=token)
    try:
        api.create_repo(repo_id=args.repo, repo_type="dataset", exist_ok=True)
    except Exception as exc:
        print(f"hata: dataset reposu oluşturulamadı ({type(exc).__name__}: {exc}); "
              "token'ın bu hesapta repo oluşturma/yazma yetkisi olmalı.", file=sys.stderr)
        return 2
    existing = {}
    try:
        downloaded = api.hf_hub_download(
            repo_id=args.repo, filename="manifest.json", repo_type="dataset")
        existing = json.loads(Path(downloaded).read_text(encoding="utf-8"))
    except Exception as exc:  # ilk yükleme: manifest henüz yok
        print(f"[info] mevcut manifest okunamadı ({type(exc).__name__}); yeni oluşturulacak.")
    if any(entry["sha256"] is None for entry in entries.values()):
        print("hata: yükleme öncesi bundle dosyaları diskte olmalı.", file=sys.stderr)
        return 2

    for path in bundles:
        entry = entries[parse_bundle_filename(path.name)["tier"]]
        api.upload_file(
            path_or_fileobj=str(path), path_in_repo=entry["file"],
            repo_id=args.repo, repo_type="dataset")
        print(f"[ok] {entry['file']}")
    for side in sides:
        tier = parse_bundle_filename(side.name[:-len(".sha256")])["tier"]
        api.upload_file(
            path_or_fileobj=str(side), path_in_repo=f"bundles/{tier}/{side.name}",
            repo_id=args.repo, repo_type="dataset")

    manifest = merge_manifest(existing, entries, comfy_ref, _utc_now())
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        json.dump(manifest, tmp, indent=2, sort_keys=True)
        tmp_path = tmp.name
    try:
        api.upload_file(
            path_or_fileobj=tmp_path, path_in_repo="manifest.json",
            repo_id=args.repo, repo_type="dataset")
    finally:
        os.unlink(tmp_path)
    print("[ok] manifest.json güncellendi")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
