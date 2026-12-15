from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import shutil
import sys
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

REF = "8713616fcc321624e306bbd36be5906203dcb0dc"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _installer(monkeypatch, tmp_path, environ=None):
    ctx = SimpleNamespace(
        ROOT=tmp_path / "runtime",
        COMFY=tmp_path / "runtime" / "ComfyUI",
        COMFY_REF=REF,
        os=SimpleNamespace(environ=dict(environ or {}), readlink=os.readlink),
        shutil=shutil,
        urllib=SimpleNamespace(parse=urllib.parse),
        Path=Path,
    )
    ctx.COMFY.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.installer", None)
    return importlib.import_module("pod_setup_modules.installer"), ctx


def _manifest(ref=REF, tier="cu128"):
    return {
        "schema": 1,
        "comfy_ref": ref,
        "bundles": {
            tier: {
                "file": f"bundles/{tier}/comfy-portable-{tier}-{REF[:12]}.tar.zst",
                "sha256": "ab" * 32,
                "size": 123,
                "tier": tier,
            }
        },
    }


def test_select_bundle_matches_ref_and_tier(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    entry = installer._select_comfy_bundle(_manifest(), "cu128", REF)
    assert entry["sha256"] == "ab" * 32
    assert entry["tier"] == "cu128"


def test_select_bundle_skips_on_ref_mismatch(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    assert installer._select_comfy_bundle(_manifest(ref="0" * 40), "cu128", REF) is None
    assert installer._comfy_bundle_plan(_manifest(ref="0" * 40), "cu128", REF) is None


def test_select_bundle_skips_missing_tier_and_unknown_wheel(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    assert installer._select_comfy_bundle(_manifest(), "cu126", REF) is None
    assert installer._select_comfy_bundle(_manifest(), "cu129", REF) is None
    assert installer._select_comfy_bundle(None, "cu128", REF) is None
    assert installer._select_comfy_bundle({"bundles": []}, "cu128", REF) is None


def test_bundle_plan_builds_hf_resolve_url(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    plan = installer._comfy_bundle_plan(_manifest(), "cu128", REF, repo="org/repo")
    assert plan["url"] == (
        "https://huggingface.co/datasets/org/repo/resolve/main/"
        f"bundles/cu128/comfy-portable-cu128-{REF[:12]}.tar.zst")
    assert plan["file"] == f"comfy-portable-cu128-{REF[:12]}.tar.zst"
    assert plan["size"] == 123


def test_bundle_plan_override_url_skips_manifest(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    plan = installer._comfy_bundle_plan(None, "cu126", REF,
                                        override_url="https://example.invalid/x.tar.zst")
    assert plan["url"] == "https://example.invalid/x.tar.zst"
    assert plan["sha256"] is None
    assert installer._comfy_bundle_plan(None, "cu129", REF,
                                        override_url="https://example.invalid/x.tar.zst") is None


def test_tar_member_safety(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)

    assert installer._tar_members_are_safe(["ComfyUI/main.py", "comfy-venv/bin/python"])
    assert not installer._tar_member_is_safe("../evil")
    assert not installer._tar_member_is_safe("/abs/path")
    assert not installer._tar_member_is_safe("ComfyUI/../../evil")
    assert not installer._tar_member_is_safe("")


def test_bundle_failure_falls_back(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)
    monkeypatch.setattr(installer, "_resolve_comfy_bundle",
                        lambda wheel: (_ for _ in ()).throw(RuntimeError("ağ yok")))

    assert installer._try_install_comfy_bundle(threading.Event(), "cu128") is False


def test_bundle_success_writes_marker_and_preserves_models_link(monkeypatch, tmp_path):
    installer, ctx = _installer(monkeypatch, tmp_path)
    drive_models = tmp_path / "drive-models"
    drive_models.mkdir()
    ctx.COMFY.mkdir(parents=True)
    (ctx.COMFY / "models").symlink_to(drive_models)
    plan = {"url": "https://example.invalid/b.tar.zst", "sha256": None,
            "size": None, "tier": "cu128", "file": "b.tar.zst"}

    def fake_extract(archive, dest, cancel):
        comfy = Path(dest) / "ComfyUI"
        (comfy / "models").mkdir(parents=True, exist_ok=True)
        (comfy / "main.py").write_text("print('comfy')", encoding="utf-8")
        venv_python = Path(dest) / "comfy-venv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True, exist_ok=True)
        venv_python.write_text("", encoding="utf-8")

    monkeypatch.setattr(installer, "_resolve_comfy_bundle", lambda wheel: plan)
    monkeypatch.setattr(installer, "_download_comfy_bundle",
                        lambda plan_, cancel: tmp_path / "b.tar.zst")
    monkeypatch.setattr(installer, "_extract_comfy_bundle", fake_extract)
    monkeypatch.setattr(installer, "_torch_smoke", lambda python_path: True)

    assert installer._try_install_comfy_bundle(threading.Event(), "cu128") is True
    assert (ctx.COMFY / ".pod-ready").read_text(encoding="utf-8") == f"{REF}|cu128"
    assert (ctx.COMFY / "models").is_symlink()
    assert (ctx.COMFY / "models").resolve() == drive_models.resolve()


def test_bundle_smoke_failure_cleans_up_for_fallback(monkeypatch, tmp_path):
    installer, ctx = _installer(monkeypatch, tmp_path)
    plan = {"url": "https://example.invalid/b.tar.zst", "sha256": None,
            "size": None, "tier": "cu128", "file": "b.tar.zst"}

    def fake_extract(archive, dest, cancel):
        comfy = Path(dest) / "ComfyUI"
        comfy.mkdir(parents=True, exist_ok=True)
        (comfy / "main.py").write_text("x", encoding="utf-8")
        venv_python = Path(dest) / "comfy-venv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True, exist_ok=True)
        venv_python.touch()

    monkeypatch.setattr(installer, "_resolve_comfy_bundle", lambda wheel: plan)
    monkeypatch.setattr(installer, "_download_comfy_bundle",
                        lambda plan_, cancel: tmp_path / "b.tar.zst")
    monkeypatch.setattr(installer, "_extract_comfy_bundle", fake_extract)
    monkeypatch.setattr(installer, "_torch_smoke", lambda python_path: False)

    assert installer._try_install_comfy_bundle(threading.Event(), "cu128") is False
    assert not (ctx.COMFY / "main.py").exists()
    assert not (ctx.ROOT / "comfy-venv").exists()


def test_bundle_cancel_propagates(monkeypatch, tmp_path):
    installer, _ = _installer(monkeypatch, tmp_path)
    cancel = threading.Event()
    cancel.set()
    plan = {"url": "u", "sha256": None, "size": None, "tier": "cu128", "file": "b.tar.zst"}
    monkeypatch.setattr(installer, "_resolve_comfy_bundle", lambda wheel: plan)

    with pytest.raises(installer.DownloadCancelled):
        installer._try_install_comfy_bundle(cancel, "cu128")


def _upload_script():
    spec = importlib.util.spec_from_file_location(
        "upload_comfy_bundle", REPO_ROOT / "scripts" / "upload-comfy-bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upload_script_parses_bundle_name_and_merges_manifest(tmp_path):
    script = _upload_script()
    name = f"comfy-portable-cu130-{REF[:12]}.tar.zst"
    assert script.parse_bundle_filename(name) == {"tier": "cu130", "ref12": REF[:12]}
    assert script.parse_bundle_filename("other.tar.zst") is None

    bundle = tmp_path / name
    bundle.write_bytes(b"synthetic-bundle")
    entry = script.bundle_entry(bundle)
    assert entry["file"] == f"bundles/cu130/{name}"
    assert entry["sha256"] == hashlib.sha256(b"synthetic-bundle").hexdigest()
    assert entry["size"] == len(b"synthetic-bundle")

    existing = {"schema": 1, "comfy_ref": REF, "updated_at": "old",
                "bundles": {"cu126": {"file": "bundles/cu126/old.tar.zst",
                                       "sha256": "00", "size": 1, "tier": "cu126"}}}
    merged = script.merge_manifest(existing, {"cu130": entry}, REF, "2026-01-01T00:00:00Z")
    assert merged["bundles"]["cu126"]["file"].endswith("old.tar.zst")
    assert merged["bundles"]["cu130"] == entry
    assert merged["schema"] == 1


def test_upload_script_dry_run_needs_no_token_or_network(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    script = _upload_script()
    bundle = tmp_path / f"comfy-portable-cu126-{REF[:12]}.tar.gz"
    bundle.write_bytes(b"synthetic")

    assert script.main(["--dry-run", str(bundle)]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{"):])["comfy_ref"] == REF


def test_upload_script_requires_token_without_dry_run(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    script = _upload_script()
    bundle = tmp_path / f"comfy-portable-cu126-{REF[:12]}.tar.gz"
    bundle.write_bytes(b"synthetic")

    assert script.main([str(bundle)]) == 2
