from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
WEBUI_DIR = REPO_ROOT / "webui_flux2"
if str(WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(WEBUI_DIR))


def _load_installer(monkeypatch, tmp_path: Path):
    runtime = tmp_path / "runtime"
    comfy = runtime / "ComfyUI"
    (runtime / "comfy-venv" / "bin").mkdir(parents=True, exist_ok=True)
    (runtime / "comfy-venv" / "bin" / "python").write_text("", encoding="utf-8")
    comfy.mkdir(parents=True, exist_ok=True)

    ctx = SimpleNamespace(
        ROOT=runtime,
        COMFY=comfy,
        COMFY_REF="HEAD",
        os=os,
        shutil=shutil,
        subprocess=subprocess,
        sys=sys,
        time=time,
        _comfy_process=None,
        _gpu_memory=lambda: 24576,
        _command=lambda *_a, **_kw: None,
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.installer", None)
    installer = importlib.import_module("pod_setup_modules.installer")
    return installer, ctx


def _make_profile(tier: str, vram_mb: int, comfy_flag: str, extra_args: list[str], llm_defaults: dict):
    from pod_setup_modules.hardware import HardwareProfile

    return HardwareProfile(
        tier=tier,
        gpu_name=f"Fake {tier.upper()}" if tier != "cpu" else "",
        vram_total_mb=vram_mb,
        vram_free_mb=max(0, vram_mb - 300),
        compute_cap="7.5" if tier == "t4" else ("8.9" if tier == "l4" else ("8.0" if tier == "a100" else "")),
        driver_version="550.54.15" if tier != "cpu" else "",
        ram_total_mb=13004 if tier == "t4" else 54272,
        ram_free_mb=10240 if tier == "t4" else 49152,
        cpu_count=2 if tier == "t4" else 12,
        ssd_total_mb=102400,
        ssd_free_mb=81920,
        drive_path="",
        drive_free_mb=None,
        comfy_vram_flag=comfy_flag,
        comfy_extra_args=extra_args,
        llm_defaults=llm_defaults,
        recommended_groups=[],
        warning_groups={},
    )


def test_launch_comfy_colab_tiers_and_cpu_error(monkeypatch, tmp_path):
    installer, ctx = _load_installer(monkeypatch, tmp_path)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.delenv("PYTORCH_CUDA_ALLOC_CONF", raising=False)

    popen_calls: list[tuple[list[str], dict | None]] = []

    class FakeProc:
        def poll(self):
            return None

    def fake_popen(cmd, cwd=None, env=None, stdout=None, stderr=None):
        popen_calls.append((list(cmd), env))
        return FakeProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)

    # T4: DynamicVRAM (no --lowvram), FP16 Tensor Core flags + fp16_accumulation (no fp8_matrix_mult)
    t4 = _make_profile(
        "t4",
        15109,
        "",
        [
            "--enable-dynamic-vram",
            "--reserve-vram",
            "1.0",
            "--cache-none",
            "--fp16-unet",
            "--fp16-text-enc",
            "--fp16-vae",
            "--fast",
            "fp16_accumulation",
        ],
        {"context": 4096, "threads": 2, "batch": 512, "ubatch": 256, "cache_type_k": "q8_0", "cache_type_v": "q8_0"},
    )
    monkeypatch.setattr(installer, "detect_hardware", lambda: t4)
    ctx._comfy_process = None
    installer._launch_comfy()
    t4_cmd, t4_env = popen_calls[-1]
    assert "--lowvram" not in t4_cmd
    assert "--enable-dynamic-vram" in t4_cmd
    assert "--cache-none" in t4_cmd
    assert "--fp16-unet" in t4_cmd
    assert "--fp16-text-enc" in t4_cmd
    assert "--fp16-vae" in t4_cmd
    assert "--fast" in t4_cmd and "fp16_accumulation" in t4_cmd
    assert "fp8_matrix_mult" not in t4_cmd
    assert "--reserve-vram" in t4_cmd and "1.0" in t4_cmd
    assert t4_env is not None and t4_env["PYTORCH_CUDA_ALLOC_CONF"] == "expandable_segments:True"

    # L4: DynamicVRAM (no invalid --normalvram) + Ada fp16_accumulation & fp8_matrix_mult
    l4 = _make_profile(
        "l4",
        23034,
        "",
        ["--enable-dynamic-vram", "--reserve-vram", "1.0", "--cache-lru", "2", "--fast", "fp16_accumulation", "fp8_matrix_mult"],
        {"context": 8192, "threads": 8, "batch": 1024, "ubatch": 512, "cache_type_k": "q8_0", "cache_type_v": "q8_0"},
    )
    monkeypatch.setattr(installer, "detect_hardware", lambda: l4)
    ctx._comfy_process = None
    installer._launch_comfy()
    l4_cmd, _ = popen_calls[-1]
    assert "--normalvram" not in l4_cmd
    assert "--enable-dynamic-vram" in l4_cmd
    assert "--cache-lru" in l4_cmd
    assert "--fast" in l4_cmd and "fp16_accumulation" in l4_cmd and "fp8_matrix_mult" in l4_cmd

    # A100: --highvram
    a100 = _make_profile(
        "a100",
        40960,
        "--highvram",
        ["--reserve-vram", "1.5"],
        {"context": 16384, "threads": 12, "batch": 2048, "ubatch": 512, "cache_type_k": "f16", "cache_type_v": "f16"},
    )
    monkeypatch.setattr(installer, "detect_hardware", lambda: a100)
    ctx._comfy_process = None
    installer._launch_comfy()
    a100_cmd, _ = popen_calls[-1]
    assert "--highvram" in a100_cmd

    # CPU: clear Turkish error
    cpu = _make_profile("cpu", 0, "", [], {"context": 2048})
    monkeypatch.setattr(installer, "detect_hardware", lambda: cpu)
    ctx._comfy_process = None
    try:
        installer._launch_comfy()
    except RuntimeError as exc:
        msg = str(exc)
        assert "GPU çalışma zamanı seçili değil" in msg
        assert "T4/L4/A100" in msg
    else:
        raise AssertionError("Expected RuntimeError when tier == 'cpu'")

    # Non-Colab RunPod behavior stays intact
    monkeypatch.delenv("WEBUI_COLAB", raising=False)
    ctx._comfy_process = None
    installer._launch_comfy()
    runpod_cmd, runpod_env = popen_calls[-1]
    assert "--reserve-vram" in runpod_cmd
    assert "--cache-none" not in runpod_cmd
    assert runpod_env is None


def test_install_comfy_colab_passes_sys_executable_to_uv_venv(monkeypatch, tmp_path):
    installer, ctx = _load_installer(monkeypatch, tmp_path)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    commands: list[list[str]] = []

    def fake_command(cmd, _label, cwd=None, cancel=None):
        commands.append(list(cmd))

    ctx._command = fake_command
    installer._install_comfy(threading.Event())
    venv_cmds = [cmd for cmd in commands if len(cmd) >= 3 and cmd[1] == "venv"]
    assert venv_cmds
    assert "--python" in venv_cmds[0]
    py_idx = venv_cmds[0].index("--python")
    assert venv_cmds[0][py_idx + 1] == sys.executable


def _load_downloads(monkeypatch, tmp_path: Path):
    runtime = tmp_path / "runtime"
    drive = tmp_path / "drive" / "MyDrive" / "MoodyWebUI_Colab"
    models = drive / "models"
    runtime.mkdir(parents=True, exist_ok=True)
    models.mkdir(parents=True, exist_ok=True)

    progress_events: list[tuple[str, str, str | None]] = []

    ctx = SimpleNamespace(
        ROOT=runtime,
        COMFY=runtime / "ComfyUI",
        MODELS=models,
        os=os,
        Path=Path,
        shutil=shutil,
        subprocess=subprocess,
        sys=sys,
        time=time,
        json=json,
        hashlib=hashlib,
        base64=__import__("base64"),
        _lock=threading.Lock(),
        _active_process=None,
        _CIVITAI_HOSTS=frozenset(("civitai.com", "www.civitai.com", "civitai.red", "www.civitai.red")),
        DownloadCancelled=type("DownloadCancelled", (RuntimeError,), {}),
        _progress=lambda group, stage, *, name=None, **_kw: progress_events.append((group, stage, name)),
        _stop_process=lambda _proc: None,
        _hf_incomplete_file=lambda *_a, **_kw: None,
        _process_io_bytes=lambda _pid: None,
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.downloads", None)
    downloads = importlib.import_module("pod_setup_modules.downloads")
    ctx._valid_model = downloads._valid_model
    ctx._verification_file = downloads._verification_file
    ctx._write_verification = downloads._write_verification
    ctx._url_model = downloads._url_model
    ctx._civitai_model = downloads._civitai_model
    return downloads, ctx, runtime, drive, progress_events


def test_downloads_ssd_staging_atomic_move_and_cleanup(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(drive))
    monkeypatch.setattr(downloads.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        downloads.shutil,
        "disk_usage",
        lambda _p: shutil._ntuple_diskusage(100 * 1024**3, 20 * 1024**3, 80 * 1024**3),
    )

    payload = b"staged-model-bytes-123456"
    sha = hashlib.sha256(payload).hexdigest()
    dest = drive / "models" / "checkpoints" / "test_model.safetensors"
    observed_parts: list[Path] = []
    replace_calls: list[tuple[Path, Path]] = []
    original_replace = os.replace

    def spy_replace(src, dst):
        replace_calls.append((Path(src), Path(dst)))
        return original_replace(src, dst)

    monkeypatch.setattr(downloads.os, "replace", spy_replace)

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        class FakeStdin:
            def __init__(self):
                self.buf = b""

            def write(self, data):
                self.buf += data

            def close(self):
                req = json.loads(self.buf.decode("utf-8"))
                part = Path(req["part"])
                observed_parts.append(part)
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(payload)

        class FakeProc:
            returncode = 0

            def __init__(self):
                self.stdin = FakeStdin()

            def poll(self):
                return 0

        return FakeProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)

    downloads._url_model(
        dest,
        {"url": "https://example.com/test.safetensors", "name": "test_model.safetensors", "size": len(payload), "sha256": sha},
        threading.Event(),
        "test",
    )

    assert len(observed_parts) == 1
    assert observed_parts[0].parent == runtime / ".download-stage"
    assert observed_parts[0].name == "test_model.safetensors.part"
    assert not observed_parts[0].exists()
    assert dest.read_bytes() == payload
    assert downloads._verification_file(dest).is_file()
    assert not dest.with_name(dest.name + ".tmp").exists()
    assert any(src.name == "test_model.safetensors.tmp" and dst == dest for src, dst in replace_calls)


def test_downloads_aria2c_fallback_backoff_and_colab_token_errors(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(drive))
    monkeypatch.setattr(
        downloads.shutil,
        "disk_usage",
        lambda _p: shutil._ntuple_diskusage(100 * 1024**3, 20 * 1024**3, 80 * 1024**3),
    )

    # 1. Colab-friendly token error copy
    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    try:
        downloads._civitai_model(
            drive / "models" / "loras" / "x.safetensors",
            {"source": "civitai", "version": 123, "name": "x.safetensors"},
            threading.Event(),
            "lora",
        )
    except RuntimeError as exc:
        assert "Colab Secrets (🔑) bölümüne CIVITAI_TOKEN ekleyin" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError for missing CIVITAI_TOKEN")

    # 2. aria2c with CivitAI token + fallback to urllib + 429 exponential backoff (5s -> 15s -> 30s)
    monkeypatch.setenv("CIVITAI_TOKEN", "secret-civitai")
    monkeypatch.setattr(downloads.shutil, "which", lambda name: "/usr/bin/aria2c" if name == "aria2c" else None)

    sleeps: list[float] = []
    monkeypatch.setattr(ctx.time, "sleep", lambda s: sleeps.append(s))

    payload = b"civitai-recovered-after-429"
    sha = hashlib.sha256(payload).hexdigest()
    dest = drive / "models" / "loras" / "recovered.safetensors"

    commands: list[list[str]] = []
    urllib_attempts = [0]

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        commands.append(list(cmd))
        if cmd[0] == "/usr/bin/aria2c":
            class FailedAria2:
                returncode = 22

                def poll(self):
                    return 22

            return FailedAria2()

        class FakeUrllibStdin:
            def __init__(self):
                self.buf = b""

            def write(self, data):
                self.buf += data

            def close(self):
                urllib_attempts[0] += 1
                req = json.loads(self.buf.decode("utf-8"))
                if urllib_attempts[0] == 4:
                    Path(req["part"]).write_bytes(payload)

        class FakeUrllibProc:
            def __init__(self):
                self.stdin = FakeUrllibStdin()

            @property
            def returncode(self):
                return 0 if urllib_attempts[0] >= 4 else 44

            def poll(self):
                return self.returncode

        return FakeUrllibProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)

    downloads._civitai_model(
        dest,
        {"source": "civitai", "version": 456, "name": "recovered.safetensors", "size": len(payload), "sha256": sha},
        threading.Event(),
        "lora",
    )

    assert commands[0][0] == "/usr/bin/aria2c"
    for flag in (
        "-x",
        "16",
        "-s",
        "16",
        "-k",
        "8M",
        "--min-split-size=8M",
        "--file-allocation=none",
        "--continue=true",
        "--max-tries=6",
        "--retry-wait=5",
        "--auto-file-renaming=false",
    ):
        assert flag in commands[0]
    assert "Authorization: Bearer secret-civitai" in commands[0]
    assert sleeps == [5, 15, 30]
    assert dest.read_bytes() == payload

    # 3. HF 401/403 token error copy on Colab
    monkeypatch.setattr(downloads.shutil, "which", lambda _name: None)
    monkeypatch.setenv("HF_HUB_DISABLE_XET", "1")

    def fake_hf_403(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        class Stdin403:
            def write(self, _d):
                pass

            def close(self):
                pass

        class Proc403:
            pid = 1234
            returncode = 42
            stdin = Stdin403()

            def poll(self):
                return 42

        return Proc403()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_hf_403)
    try:
        downloads._model(
            {"repo": "black-forest-labs/gated", "revision": "main", "path": "a.safetensors", "dir": "diffusion_models", "name": "a.safetensors"},
            threading.Event(),
            "flux3",
        )
    except RuntimeError as exc:
        assert "Colab Secrets (🔑) bölümüne HF_TOKEN ekleyin" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError for HF 403")

    # 4. Colab HF prioritizes aria2c (16 streams) first with HF_TOKEN header
    monkeypatch.delenv("HF_HUB_DISABLE_XET", raising=False)
    monkeypatch.setenv("HF_TOKEN", "hf_test_token")
    monkeypatch.setattr(downloads.shutil, "which", lambda name: "/usr/bin/aria2c" if name == "aria2c" else None)
    hf_payload = b"hf-aria2c-weights"
    hf_sha = hashlib.sha256(hf_payload).hexdigest()
    hf_commands: list[list[str]] = []

    def fake_hf_with_aria2(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        hf_commands.append(list(cmd))
        if cmd[0] == "/usr/bin/aria2c":
            out_dir = Path(cmd[cmd.index("-d") + 1])
            out_name = cmd[cmd.index("-o") + 1]
            (out_dir / out_name).write_bytes(hf_payload)

            class OkAria2:
                returncode = 0

                def poll(self):
                    return 0

            return OkAria2()
        raise AssertionError(f"Expected aria2c first on Colab, got {cmd}")

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_hf_with_aria2)
    downloads._model(
        {
            "repo": "example/model",
            "revision": "main",
            "path": "weights.safetensors",
            "dir": "diffusion_models",
            "name": "weights.safetensors",
            "size": len(hf_payload),
            "sha256": hf_sha,
        },
        threading.Event(),
        "zimage",
    )
    assert len(hf_commands) == 1
    assert hf_commands[0][0] == "/usr/bin/aria2c"
    for flag in ("-x", "16", "-s", "16", "-k", "8M", "--min-split-size=8M", "--file-allocation=none"):
        assert flag in hf_commands[0]
    assert "Authorization: Bearer hf_test_token" in hf_commands[0]
    assert (drive / "models" / "diffusion_models" / "weights.safetensors").read_bytes() == hf_payload
    assert not (runtime / ".download-stage" / "weights.safetensors.part").exists()

    # 5. Colab HF falls back from aria2c -> xet -> http on failure and preserves 401/403 token error
    fallback_commands: list[tuple[str, str | None]] = []

    def fake_hf_aria2_then_xet_then_http(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        if cmd[0] == "/usr/bin/aria2c":
            fallback_commands.append(("aria2c", None))

            class FailAria2:
                returncode = 22

                def poll(self):
                    return 22

            return FailAria2()

        disable_xet = (env or {}).get("HF_HUB_DISABLE_XET")
        mode_tag = "http" if disable_xet == "1" else "xet"
        fallback_commands.append((mode_tag, disable_xet))

        class StdinMode:
            def write(self, _d):
                pass

            def close(self):
                pass

        rc = 1 if mode_tag == "xet" else 42

        class ProcMode:
            pid = 1236
            returncode = rc
            stdin = StdinMode()

            def poll(self):
                return rc

        return ProcMode()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_hf_aria2_then_xet_then_http)
    try:
        downloads._model(
            {
                "repo": "black-forest-labs/gated2",
                "revision": "main",
                "path": "gated.safetensors",
                "dir": "diffusion_models",
                "name": "gated.safetensors",
            },
            threading.Event(),
            "flux3",
        )
    except RuntimeError as exc:
        assert "Colab Secrets (🔑) bölümüne HF_TOKEN ekleyin" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError after aria2c -> xet -> http 403 fallback")
    assert [tag for tag, _ in fallback_commands] == ["aria2c", "xet", "http"]

    # 6. Non-Colab download order remains unchanged (xet -> http, never aria2c)
    monkeypatch.delenv("WEBUI_COLAB", raising=False)
    monkeypatch.setattr(downloads.shutil, "which", lambda name: "/usr/bin/aria2c" if name == "aria2c" else None)
    non_colab_modes: list[str] = []
    non_colab_payload = b"non-colab-http-weights"
    non_colab_sha = hashlib.sha256(non_colab_payload).hexdigest()

    def fake_non_colab(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        assert cmd[0] != "/usr/bin/aria2c"
        mode_tag = "http" if (env or {}).get("HF_HUB_DISABLE_XET") == "1" else "xet"
        non_colab_modes.append(mode_tag)

        class StdinNonColab:
            def __init__(self):
                self.buf = b""

            def write(self, d):
                self.buf += d

            def close(self):
                if mode_tag == "http":
                    req = json.loads(self.buf.decode("utf-8"))
                    out_file = Path(req["local_dir"]) / req["path"]
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_bytes(non_colab_payload)

        rc = 1 if mode_tag == "xet" else 0

        class ProcNonColab:
            pid = 1237
            returncode = rc
            stdin = StdinNonColab()

            def poll(self):
                return rc

        return ProcNonColab()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_non_colab)
    downloads._model(
        {
            "repo": "example/noncolab",
            "revision": "main",
            "path": "nc.safetensors",
            "dir": "diffusion_models",
            "name": "nc.safetensors",
            "size": len(non_colab_payload),
            "sha256": non_colab_sha,
        },
        threading.Event(),
        "zimage",
    )
    assert non_colab_modes == ["xet", "http"]
    assert (drive / "models" / "diffusion_models" / "nc.safetensors").read_bytes() == non_colab_payload


def test_storage_status_colab_drive_manual_and_platform(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI_Colab"
    mount.mkdir(parents=True, exist_ok=True)

    ctx = SimpleNamespace(
        Path=Path,
        os=os,
        shutil=shutil,
        fcntl=__import__("fcntl"),
        ROOT=runtime,
        COMFY=runtime / "ComfyUI",
        LLAMA_RELEASE={},
        CATALOG={},
        _lock=threading.Lock(),
        _active=None,
        _queue=[],
        _comfy_process=None,
        _data_lock=None,
        _flex=None,
        _ready=False,
        _system_settings_path=None,
        _storage_mode="unknown",
        _state={},
        _active_progress={},
        _last_console_progress={},
        _stop_process=lambda _proc: None,
        _system_settings_read=lambda: {"default_download_order": [], "loras": [], "auto_download": False},
        _model_instances_apply=lambda _s: None,
        _register_lora_groups=lambda _s: None,
        _system_settings_write=lambda _s: None,
        _apply_saved_links=lambda _s: None,
        _system_settings_versions=lambda: [],
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.storage", None)
    storage = importlib.import_module("pod_setup_modules.storage")
    ctx.validate_mount = lambda: mount.resolve()

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("WEBUI_RUNPOD", "1")
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(mount))
    monkeypatch.setenv("POD_VOLUME_LABEL", "Google Drive")
    monkeypatch.setenv("POD_FLEX_PREFIX", "flex")
    monkeypatch.delenv("POD_FLEX_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("WEBUI_AUTO_DOWNLOAD", "0")

    accounts = SimpleNamespace(dosya=str(runtime / "user-data" / "kullanicilar.json"), kurulu_mu=lambda: False)
    try:
        storage.prepare_data(str(runtime / "user-data"), accounts)
        st = storage.storage_status()
        assert st["storage_mode"] == "drive_manual"
        assert st["storage_persistent"] is False
        assert st["volume_attached"] is True
        assert st["flex_key_missing"] is True
        assert st["platform"] == "colab"
    finally:
        if ctx._data_lock is not None:
            ctx._data_lock.close()


def test_engine_colab_t4_defaults_and_models_json_llm_4b(monkeypatch):
    from llm_runtime import engine

    # Verify docker/models.json schema v2 validity and llm_4b presence
    catalog_path = REPO_ROOT / "docker" / "models.json"
    catalog_data = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert catalog_data["schema"] == 2
    assert "llm_4b" in catalog_data["groups"]
    assert "llm_4b" in catalog_data["workflows"]
    assert catalog_data["groups"]["llm_4b"]["engine"] == "llama"
    assert catalog_data["workflows"]["llm_4b"]["group"] == "llm_4b"

    # Run full catalog validation logic on docker/models.json
    fake_ctx = SimpleNamespace(
        CATALOG=catalog_data["groups"],
        WORKFLOWS=catalog_data["workflows"],
        _CIVITAI_HOSTS=frozenset(("civitai.com", "www.civitai.com", "civitai.red", "www.civitai.red")),
        Path=Path,
        re=re,
        urllib=SimpleNamespace(parse=urllib.parse),
    )
    monkeypatch.setitem(sys.modules, "pod_setup", fake_ctx)
    sys.modules.pop("pod_setup_modules.catalog", None)
    catalog_mod = importlib.import_module("pod_setup_modules.catalog")
    catalog_mod._validate_catalog()

    # Verify Colab T4 LLM defaults
    t4 = _make_profile(
        "t4",
        15109,
        "--lowvram",
        ["--reserve-vram", "1.5", "--cache-none", "--fp16-vae"],
        {
            "context": 4096,
            "max_context": 8192,
            "threads": 2,
            "batch": 512,
            "ubatch": 256,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "flash_attn": True,
            "gpu_layers": "all",
            "default_model_group": "llm_4b",
        },
    )
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setattr(engine, "detect_hardware", lambda: t4)
    colab_t4_defaults = engine._profil_ayar_varsayilanlari("llm_4b")
    assert colab_t4_defaults["cache_type_k"] == "q8_0"
    assert colab_t4_defaults["cache_type_v"] == "q8_0"
    assert colab_t4_defaults["context"] == 4096
    assert colab_t4_defaults["threads"] <= 4
    assert colab_t4_defaults["batch"] == 512
    assert colab_t4_defaults["ubatch"] == 256
    assert colab_t4_defaults["gpu_layers"] == "auto"
    assert colab_t4_defaults["flash_attn"] == "on"

    # Verify non-Colab defaults stay untouched
    monkeypatch.delenv("WEBUI_COLAB", raising=False)
    non_colab_defaults = engine._profil_ayar_varsayilanlari("llm_26b")
    assert non_colab_defaults["cache_type_k"] == "f16"
    assert non_colab_defaults["cache_type_v"] == "f16"
    assert non_colab_defaults["threads"] == 8
    assert non_colab_defaults["batch"] == 4096
    assert non_colab_defaults["ubatch"] == 1024


def test_downloads_fast_verification_and_single_pass_stage(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(drive))

    payload = b"fast-verified-model-payload"
    sha = hashlib.sha256(payload).hexdigest()
    file_spec = {
        "dir": "checkpoints",
        "name": "cached_model.safetensors",
        "source": "url",
        "url": "https://example.invalid/cached.safetensors",
        "size": len(payload),
        "sha256": sha,
    }
    target = ctx.MODELS / "checkpoints" / "cached_model.safetensors"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    downloads._write_verification(target, file_spec)

    # 1. Pre-verified existing model skips full SHA-256 re-hashing completely
    def fail_if_rehashed(*_a, **_kw):
        raise AssertionError("_valid_model should not re-hash an already verified file")

    ctx._valid_model = fail_if_rehashed
    downloads._model(file_spec, threading.Event(), "zimage")
    ctx._valid_model = downloads._valid_model

    # 2. Size mismatch rejects immediately without reading/hashing
    assert downloads._valid_model(target, {**file_spec, "size": len(payload) + 10}) is False

    # 3. Cancel stops verification promptly
    cancelled = threading.Event()
    cancelled.set()
    try:
        downloads._valid_model(target, file_spec, cancel=cancelled, group="zimage")
        raise AssertionError("Expected DownloadCancelled")
    except ctx.DownloadCancelled:
        pass

    # 4. Single-pass staged promote verifies hash while copying and rejects corrupt source
    stage_src = runtime / ".download-stage" / "corrupt.part"
    stage_src.parent.mkdir(parents=True, exist_ok=True)
    stage_src.write_bytes(b"corrupted-bytes-same-len-xx")
    corrupt_dest = drive / "models" / "checkpoints" / "corrupt.safetensors"
    ok = downloads._promote_to_target(
        stage_src,
        corrupt_dest,
        {**file_spec, "name": "corrupt.safetensors", "size": len(b"corrupted-bytes-same-len-xx")},
        threading.Event(),
        "zimage",
        use_stage=True,
        verify_sha256=True,
    )
    assert ok is False
    assert not corrupt_dest.exists()
    assert not corrupt_dest.with_name(corrupt_dest.name + ".tmp").exists()

    # Valid staged promote succeeds in one pass and writes .verified marker
    stage_src.write_bytes(payload)
    ok_dest = drive / "models" / "checkpoints" / "promoted.safetensors"
    ok2 = downloads._promote_to_target(
        stage_src,
        ok_dest,
        {**file_spec, "name": "promoted.safetensors"},
        threading.Event(),
        "zimage",
        use_stage=True,
        verify_sha256=True,
    )
    assert ok2 is True
    assert ok_dest.read_bytes() == payload
    assert downloads._model_verified(ok_dest, {**file_spec, "name": "promoted.safetensors"}) is True


def test_colab_drive_archive_to_local_ssd_copy_progress_cancel_and_verification(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, progress_events = _load_downloads(monkeypatch, tmp_path)
    local_models = runtime / "ComfyUI" / "models"
    local_models.mkdir(parents=True, exist_ok=True)
    ctx.MODELS = local_models
    drive_models = drive / "models"
    drive_models.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    payload = b"drive-archive-model-payload-987654"
    sha = hashlib.sha256(payload).hexdigest()
    file_spec = {
        "dir": "checkpoints",
        "name": "zimage_model.safetensors",
        "source": "url",
        "url": "https://example.invalid/should-not-download.safetensors",
        "size": len(payload),
        "sha256": sha,
    }
    drive_file = drive_models / "checkpoints" / "zimage_model.safetensors"
    drive_file.parent.mkdir(parents=True, exist_ok=True)
    drive_file.write_bytes(payload)

    # 1. Unverified on Drive -> single-pass SHA-256 verification while copying to local SSD
    hash_calls = 0
    real_sha256 = hashlib.sha256

    def spy_sha256(*args, **kwargs):
        nonlocal hash_calls
        hash_calls += 1
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(ctx.hashlib, "sha256", spy_sha256)
    downloads._model(file_spec, threading.Event(), "zimage")
    local_file = local_models / "checkpoints" / "zimage_model.safetensors"
    assert local_file.read_bytes() == payload
    assert downloads._model_verified(local_file, file_spec) is True
    assert hash_calls == 1
    assert any(stage == "Google Drive'dan yerel SSD'ye aktarılıyor" for _, stage, _ in progress_events)

    # 2. Verified on Drive -> trusts .verified without extra SHA-256 pass
    local_file.unlink()
    downloads._verification_file(local_file).unlink(missing_ok=True)
    downloads._write_verification(drive_file, file_spec)
    hash_calls = 0
    downloads._model(file_spec, threading.Event(), "zimage")
    assert local_file.read_bytes() == payload
    assert hash_calls == 0

    # 3. Cancel stops Drive -> SSD copy cleanly and removes .tmp
    local_file.unlink()
    downloads._verification_file(local_file).unlink(missing_ok=True)
    cancel_evt = threading.Event()
    cancel_evt.set()
    try:
        downloads._model(file_spec, cancel_evt, "zimage")
        raise AssertionError("Expected DownloadCancelled")
    except ctx.DownloadCancelled:
        pass
    assert not local_file.exists()
    assert not local_file.with_name(local_file.name + ".tmp").exists()


def test_colab_remote_download_local_ssd_and_background_drive_sync(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    local_models = runtime / "ComfyUI" / "models"
    local_models.mkdir(parents=True, exist_ok=True)
    ctx.MODELS = local_models
    drive_models = drive / "models"
    drive_models.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("PERSIST_MODELS_ON_DRIVE", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))
    monkeypatch.delenv("COLAB_AUTO_SYNC_MODELS_TO_DRIVE", raising=False)
    monkeypatch.setattr(downloads.shutil, "which", lambda _name: None)

    payload = b"remote-downloaded-to-ssd-payload"
    sha = hashlib.sha256(payload).hexdigest()
    file_spec = {
        "dir": "loras",
        "name": "remote_lora.safetensors",
        "source": "url",
        "url": "https://example.invalid/remote_lora.safetensors",
        "size": len(payload),
        "sha256": sha,
    }

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        class FakeStdin:
            def __init__(self):
                self.buf = b""

            def write(self, data):
                self.buf += data

            def close(self):
                req = json.loads(self.buf.decode("utf-8"))
                part = Path(req["part"])
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(payload)

        class FakeProc:
            returncode = 0

            def __init__(self):
                self.stdin = FakeStdin()

            def poll(self):
                return 0

        return FakeProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)

    # 1) Default (COLAB_AUTO_SYNC_MODELS_TO_DRIVE unset / "0"): does NOT auto-trigger Drive sync
    downloads._model(file_spec, threading.Event(), "lora")

    local_file = local_models / "loras" / "remote_lora.safetensors"
    assert local_file.read_bytes() == payload
    assert downloads._model_verified(local_file, file_spec) is True
    drive_file = drive_models / "loras" / "remote_lora.safetensors"
    time.sleep(0.1)
    assert not drive_file.exists()
    assert downloads.drive_sync_status()["active"] is False

    # 2) Explicit opt-in (COLAB_AUTO_SYNC_MODELS_TO_DRIVE="1"): auto-triggers background Drive sync
    local_file.unlink()
    downloads._verification_file(local_file).unlink(missing_ok=True)
    monkeypatch.setenv("COLAB_AUTO_SYNC_MODELS_TO_DRIVE", "1")
    downloads._model(file_spec, threading.Event(), "lora")

    assert local_file.read_bytes() == payload
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = downloads.drive_sync_status()
        if drive_file.is_file() and not st["active"]:
            break
        time.sleep(0.05)

    assert drive_file.read_bytes() == payload
    assert downloads._model_verified(drive_file, file_spec) is True
    assert not drive_file.with_name(drive_file.name + ".tmp").exists()


def test_drive_sync_yields_while_downloads_busy_and_resumes(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    local_models = runtime / "ComfyUI" / "models"
    (local_models / "loras").mkdir(parents=True, exist_ok=True)
    drive_models = drive / "models"
    drive_models.mkdir(parents=True, exist_ok=True)
    ctx.MODELS = local_models

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    payload = b"yield-test-payload"
    sha = hashlib.sha256(payload).hexdigest()
    local_file = local_models / "loras" / "yield_lora.safetensors"
    local_file.write_bytes(payload)
    file_spec = {"dir": "loras", "name": "yield_lora.safetensors", "size": len(payload), "sha256": sha}
    downloads._write_verification(local_file, file_spec)

    # Simulate an active normal download
    with ctx._lock:
        ctx._active = "zimage"
        ctx._queue = []

    assert downloads._enqueue_drive_sync(local_file, file_spec) is True

    drive_file = drive_models / "loras" / "yield_lora.safetensors"
    deadline = time.monotonic() + 2.0
    saw_waiting = False
    while time.monotonic() < deadline:
        st = downloads.drive_sync_status()
        if st["waiting_for_downloads"]:
            saw_waiting = True
            break
        time.sleep(0.02)

    assert saw_waiting is True
    assert not drive_file.exists()

    # Release normal download -> Drive sync resumes and completes
    with ctx._lock:
        ctx._active = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = downloads.drive_sync_status()
        if drive_file.is_file() and not st["active"]:
            break
        time.sleep(0.05)

    assert drive_file.read_bytes() == payload
    assert downloads.drive_sync_status()["waiting_for_downloads"] is False


def test_save_group_to_drive_ssd_copy_and_remote_download_and_cancel(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    local_models = runtime / "ComfyUI" / "models"
    (local_models / "diffusion_models").mkdir(parents=True, exist_ok=True)
    drive_models = drive / "models"
    drive_models.mkdir(parents=True, exist_ok=True)
    ctx.MODELS = local_models

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))
    monkeypatch.setattr(downloads.shutil, "which", lambda _name: None)

    ssd_payload = b"ssd-model-bytes"
    remote_payload = b"remote-direct-to-drive-bytes"
    ssd_file = local_models / "diffusion_models" / "ssd_part.safetensors"
    ssd_file.write_bytes(ssd_payload)
    ssd_spec = {
        "dir": "diffusion_models",
        "name": "ssd_part.safetensors",
        "size": len(ssd_payload),
        "sha256": hashlib.sha256(ssd_payload).hexdigest(),
    }
    downloads._write_verification(ssd_file, ssd_spec)

    remote_spec = {
        "dir": "vae",
        "name": "remote_vae.safetensors",
        "source": "url",
        "url": "https://example.invalid/remote_vae.safetensors",
        "size": len(remote_payload),
        "sha256": hashlib.sha256(remote_payload).hexdigest(),
    }
    ctx.CATALOG = {
        "mixed_group": {
            "enabled": True,
            "engine": "comfy",
            "label": "Mixed",
            "files": [ssd_spec, remote_spec],
        }
    }

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        class FakeStdin:
            def __init__(self):
                self.buf = b""

            def write(self, data):
                self.buf += data

            def close(self):
                req = json.loads(self.buf.decode("utf-8"))
                part = Path(req["part"])
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(remote_payload)

        class FakeProc:
            returncode = 0

            def __init__(self):
                self.stdin = FakeStdin()

            def poll(self):
                return 0

        return FakeProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)

    res = downloads.save_group_to_drive("mixed_group")
    assert res["queued"] == ["ssd_part.safetensors", "remote_vae.safetensors"]
    assert res["skipped"] == []

    drive_ssd = drive_models / "diffusion_models" / "ssd_part.safetensors"
    drive_remote = drive_models / "vae" / "remote_vae.safetensors"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = downloads.drive_sync_status()
        if drive_ssd.is_file() and drive_remote.is_file() and not st["active"]:
            break
        time.sleep(0.05)

    assert drive_ssd.read_bytes() == ssd_payload
    assert drive_remote.read_bytes() == remote_payload
    assert downloads._model_verified(drive_remote, remote_spec) is True

    # Calling again skips both verified Drive files
    res2 = downloads.save_group_to_drive("mixed_group")
    assert res2["queued"] == []
    assert res2["skipped"] == ["ssd_part.safetensors", "remote_vae.safetensors"]

    # Test cancel_drive_sync() cleans up .tmp file while download/copy is in flight
    cancel_spec = {
        "dir": "loras",
        "name": "slow_cancel.safetensors",
        "source": "url",
        "url": "https://example.invalid/slow_cancel.safetensors",
        "size": 100,
    }
    ctx.CATALOG["cancel_group"] = {"enabled": True, "engine": "comfy", "label": "Cancel", "files": [cancel_spec]}

    started = threading.Event()
    stopped = threading.Event()

    def slow_popen(cmd, stdin=None, stdout=None, stderr=None, cwd=None, start_new_session=True, env=None):
        class FakeStdin:
            def __init__(self):
                self.buf = b""

            def write(self, data):
                self.buf += data

            def close(self):
                req = json.loads(self.buf.decode("utf-8"))
                part = Path(req["part"])
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(b"partial-tmp")
                started.set()

        class FakeProc:
            returncode = -15

            def __init__(self):
                self.stdin = FakeStdin()

            def poll(self):
                return 0 if stopped.is_set() else None

            def terminate(self):
                stopped.set()

        return FakeProc()

    monkeypatch.setattr(ctx.subprocess, "Popen", slow_popen)
    downloads.save_group_to_drive("cancel_group")
    assert started.wait(timeout=2.0)

    tmp_file = drive_models / "loras" / "slow_cancel.safetensors.tmp"
    assert tmp_file.is_file()

    st_after = downloads.cancel_drive_sync()
    assert st_after["active"] is False
    assert st_after["queued"] == []
    assert not tmp_file.exists()
    assert not (drive_models / "loras" / "slow_cancel.safetensors").exists()


def test_colab_startup_auto_stage_priority_and_ssd_headroom_guard(monkeypatch, tmp_path):
    installer, ctx = _load_installer(monkeypatch, tmp_path)
    drive_models = tmp_path / "drive" / "models"
    local_models = ctx.COMFY / "models"
    local_models.mkdir(parents=True, exist_ok=True)

    ctx.MODELS = local_models
    ctx._ready = True
    ctx._lock = threading.Lock()
    ctx._queue = []
    ctx._active = None
    ctx._state = {}
    ctx._thread = None
    ctx.threading = threading
    ctx._installation_ready = lambda _g: False
    ctx._group_files_verified = lambda _g: False
    ctx._model_present = lambda p: p.is_file() and p.stat().st_size > 0
    ctx._model_verified = lambda p, _f: p.is_file()
    ctx.CATALOG = {
        "extra_group": {
            "enabled": True,
            "engine": "comfy",
            "label": "Extra",
            "files": [{"dir": "checkpoints", "name": "extra.safetensors", "size": 2 * 1024**3}],
        },
        "flux": {
            "enabled": True,
            "engine": "comfy",
            "label": "Flux",
            "files": [{"dir": "diffusion_models", "name": "flux.safetensors", "size": 25 * 1024**3}],
        },
        "llm_4b": {
            "enabled": True,
            "engine": "llama",
            "label": "LLM 4B",
            "files": [{"dir": "llm", "name": "llm4b.gguf", "size": 3 * 1024**3}],
        },
        "zimage": {
            "enabled": True,
            "engine": "comfy",
            "label": "Z-Image",
            "files": [{"dir": "diffusion_models", "name": "zimage.safetensors", "size": 4 * 1024**3}],
        },
    }
    ctx._bagimlilik_sirasi = lambda g: [g]
    ctx._run = lambda: None

    # Create Drive-cached files for all 4 groups
    for g, item in ctx.CATALOG.items():
        f = item["files"][0]
        p = drive_models / f["dir"] / f["name"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        # Override expected size to 0 in test catalog? No, stat().st_size is 1, so set size=0 for test match
        f["size"] = 0

    # Set logical sizes via a custom disk_usage with 20 GiB free and a 10 GiB reserve.
    # Make flux require 12 GiB (would leave 8 GiB < 10 GiB reserve -> skipped!),
    # while zimage (4 GiB) + llm_4b (3 GiB) + extra_group (2 GiB) = 9 GiB (leaves 11 GiB >= 10 GiB)!
    monkeypatch.setattr(
        ctx.shutil,
        "disk_usage",
        lambda _p: shutil._ntuple_diskusage(100 * 1024**3, 80 * 1024**3, 20 * 1024**3),
    )

    real_stat = Path.stat

    def fake_stat(self, *args, **kwargs):
        st = real_stat(self, *args, **kwargs)
        if self.name == "flux.safetensors":
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 12 * 1024**3, st.st_atime, st.st_mtime, st.st_ctime))
        if self.name == "zimage.safetensors":
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 4 * 1024**3, st.st_atime, st.st_mtime, st.st_ctime))
        if self.name == "llm4b.gguf":
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 3 * 1024**3, st.st_atime, st.st_mtime, st.st_ctime))
        if self.name == "extra.safetensors":
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 2 * 1024**3, st.st_atime, st.st_mtime, st.st_ctime))
        return st

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_AUTO_STAGE_DRIVE_MODELS", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    staged = installer.auto_stage_drive_models()
    assert staged == ["zimage", "llm_4b", "extra_group"]
    assert ctx._queue == ["zimage", "llm_4b", "extra_group"]


def test_colab_status_tiers_and_non_colab_regression(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    local_models = runtime / "ComfyUI" / "models"
    drive_models = tmp_path / "drive" / "models"
    local_models.mkdir(parents=True, exist_ok=True)
    drive_models.mkdir(parents=True, exist_ok=True)

    # Local SSD file for zimage
    (local_models / "diffusion_models").mkdir(parents=True, exist_ok=True)
    (local_models / "diffusion_models" / "z.safetensors").write_bytes(b"local-z")

    # Drive-only file for flux (1 GiB logical size -> ~14s)
    (drive_models / "diffusion_models").mkdir(parents=True, exist_ok=True)
    (drive_models / "diffusion_models" / "f.safetensors").write_bytes(b"drive-f")

    ctx = SimpleNamespace(
        Path=Path,
        os=os,
        shutil=shutil,
        ROOT=runtime,
        COMFY=runtime / "ComfyUI",
        MODELS=local_models,
        CATALOG={
            "zimage": {
                "enabled": True,
                "engine": "comfy",
                "label": "Z-Image",
                "files": [{"dir": "diffusion_models", "name": "z.safetensors"}],
            },
            "flux": {
                "enabled": True,
                "engine": "comfy",
                "label": "Flux",
                "files": [{"dir": "diffusion_models", "name": "f.safetensors"}],
            },
            "krea2": {
                "enabled": True,
                "engine": "comfy",
                "label": "Krea 2",
                "files": [{"dir": "diffusion_models", "name": "k.safetensors"}],
            },
        },
        _lock=threading.Lock(),
        _state={},
        _active=None,
        _queue=[],
        _active_progress={},
        _ready=True,
        _comfy_process=None,
        _group_files_complete=lambda g: g == "zimage",
        _group_files_verified=lambda g: g == "zimage",
        _model_verified=lambda p, _f: p.is_file(),
        _runtime_available=lambda _g: False,
        storage_status=lambda: {"storage_mode": "drive_manual", "platform": "colab"},
        drive_sync_status=lambda: {"active": True, "queued": ["a.safetensors"], "current_name": "z.safetensors", "copied": 512, "total": 1024, "rate_mb_s": 50.0, "error": None},
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.storage", None)
    storage = importlib.import_module("pod_setup_modules.storage")

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    st = storage.status()
    by_id = {g["id"]: g for g in st["gruplar"]}
    assert by_id["zimage"]["local_ready"] is True
    assert by_id["zimage"]["storage_tier"] == "local_ssd"
    assert by_id["zimage"]["estimated_stage_sec"] == 0

    assert by_id["flux"]["local_ready"] is False
    assert by_id["flux"]["drive_cached"] is True
    assert by_id["flux"]["storage_tier"] == "drive_archive"
    assert by_id["flux"]["estimated_stage_sec"] >= 1

    assert by_id["krea2"]["local_ready"] is False
    assert by_id["krea2"]["drive_cached"] is False
    assert by_id["krea2"]["storage_tier"] == "remote"
    assert st["drive_sync"]["active"] is True
    assert st["drive_sync"]["current_name"] == "z.safetensors"

    # Non-Colab regression check: WEBUI_COLAB unset
    monkeypatch.delenv("WEBUI_COLAB", raising=False)
    st_non_colab = storage.status()
    by_id_nc = {g["id"]: g for g in st_non_colab["gruplar"]}
    assert by_id_nc["flux"]["drive_cached"] is False
    assert by_id_nc["flux"]["storage_tier"] == "remote"
    assert by_id_nc["flux"]["estimated_stage_sec"] == 0


def test_low_priority_cmd_and_aria2c_disk_cache(monkeypatch, tmp_path):
    downloads, ctx, runtime, drive, _events = _load_downloads(monkeypatch, tmp_path)
    system_cache = importlib.import_module("pod_setup_modules.system_cache")

    # 1. Both ionice and nice present (fake paths so _select_ionice_prefix uses -c 3 without probing)
    monkeypatch.setattr(
        downloads.shutil,
        "which",
        lambda name: f"/fake/bin/{name}" if name in ("ionice", "nice", "aria2c") else None,
    )
    wrapped = downloads._low_priority_cmd(["/fake/bin/aria2c", "-x", "16"])
    assert wrapped == [
        "/fake/bin/ionice", "-c", "3",
        "/fake/bin/nice", "-n", "15",
        "/fake/bin/aria2c", "-x", "16",
    ]

    # 2. Fallback to ionice -c 2 -n 7 when ionice -c 3 fails on a real binary path
    fake_ionice = tmp_path / "ionice"
    fake_ionice.write_text("#!/bin/sh\n", encoding="utf-8")
    downloads._IONICE_PREFIX_CACHE.clear()
    monkeypatch.setattr(
        downloads.shutil,
        "which",
        lambda name: str(fake_ionice) if name == "ionice" else ("/fake/bin/nice" if name == "nice" else None),
    )

    def fake_run(cmd, **_kwargs):
        rc = 1 if "-c" in cmd and "3" in cmd else 0
        return SimpleNamespace(returncode=rc)

    monkeypatch.setattr(ctx.subprocess, "run", fake_run)
    wrapped_fallback = downloads._low_priority_cmd(["tar", "-cf", "out.tar"])
    assert wrapped_fallback == [
        str(fake_ionice), "-c", "2", "-n", "7",
        "/fake/bin/nice", "-n", "15",
        "tar", "-cf", "out.tar",
    ]

    # 3. Graceful degradation when neither ionice nor nice is available
    monkeypatch.setattr(downloads.shutil, "which", lambda _name: None)
    assert downloads._low_priority_cmd(["python", "-c", "pass"]) == ["python", "-c", "pass"]

    # 4. Windows no-op
    monkeypatch.setattr(downloads.os, "name", "nt")
    monkeypatch.setattr(downloads.shutil, "which", lambda name: f"/fake/bin/{name}")
    assert downloads._low_priority_cmd(["aria2c", "-x", "16"]) == ["aria2c", "-x", "16"]
    monkeypatch.setattr(downloads.os, "name", "posix")

    # 5. system_cache._low_priority_cmd behaves identically
    monkeypatch.setattr(system_cache.shutil, "which", lambda _name: None)
    assert system_cache._low_priority_cmd(["tar", "-cf", "a.tar"]) == ["tar", "-cf", "a.tar"]

    # 6. aria2c command includes --disk-cache=32M and low-priority wrapper
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setattr(
        downloads.shutil,
        "which",
        lambda name: f"/fake/bin/{name}" if name in ("ionice", "nice", "aria2c") else None,
    )
    seen_cmds: list[list[str]] = []
    dest_part = runtime / "model.part"

    def fake_popen(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        dest_part.write_bytes(b"ok")
        return SimpleNamespace(returncode=0, poll=lambda: 0)

    monkeypatch.setattr(ctx.subprocess, "Popen", fake_popen)
    ok = downloads._aria2c_download(
        "https://example.com/m.safetensors",
        dest_part,
        {"name": "m.safetensors", "size": 2},
        threading.Event(),
        "zimage",
    )
    assert ok is True
    assert len(seen_cmds) == 1
    assert seen_cmds[0][:5] == ["/fake/bin/ionice", "-c", "3", "/fake/bin/nice", "-n"]
    assert "/fake/bin/aria2c" in seen_cmds[0]
    assert "--disk-cache=32M" in seen_cmds[0]


def test_storage_status_caches_drive_archive_stats_and_invalidates(monkeypatch, tmp_path):
    models_dir = tmp_path / "models"
    drive_models = tmp_path / "drive_models"
    (models_dir / "unet").mkdir(parents=True, exist_ok=True)
    (drive_models / "unet").mkdir(parents=True, exist_ok=True)
    drive_file = drive_models / "unet" / "flux.safetensors"
    drive_file.write_bytes(b"0123456789")

    catalog = {
        "flux": {
            "label": "Flux 2 Klein",
            "enabled": True,
            "engine": "comfy",
            "files": [{"dir": "unet", "name": "flux.safetensors", "size": 10}],
            "depends_on": [],
        },
    }
    ctx = SimpleNamespace(
        os=os,
        Path=Path,
        shutil=shutil,
        _lock=threading.Lock(),
        CATALOG=catalog,
        MODELS=models_dir,
        _state={},
        _active=None,
        _queue=[],
        _active_progress={},
        _ready=False,
        _comfy_process=None,
        _group_files_complete=lambda _g: False,
        _group_files_verified=lambda _g: False,
        _model_verified=lambda p, _f: p.is_file(),
        _runtime_available=lambda _g: False,
        storage_status=lambda: {"storage_mode": "drive_manual", "platform": "colab"},
        drive_sync_status=lambda: {"active": False, "queued": [], "current_name": None, "copied": 0, "total": 0, "rate_mb_s": None, "error": None},
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.storage", None)
    storage = importlib.import_module("pod_setup_modules.storage")
    storage.invalidate_drive_archive_cache()

    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    stat_calls = [0]
    orig_stat = Path.stat

    def counting_stat(self, *args, **kwargs):
        if self == drive_file:
            stat_calls[0] += 1
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", counting_stat)

    st1 = storage.status()
    assert st1["gruplar"][0]["drive_cached"] is True
    assert stat_calls[0] == 1

    # Subsequent polls within TTL must hit the cache and issue zero Drive stat() calls
    st2 = storage.status()
    st3 = storage.status()
    assert st2["gruplar"][0]["drive_cached"] is True
    assert st3["gruplar"][0]["drive_cached"] is True
    assert stat_calls[0] == 1

    # Deleting the file behind the scenes stays cached until invalidated
    drive_file.unlink()
    st4 = storage.status()
    assert st4["gruplar"][0]["drive_cached"] is True
    assert stat_calls[0] == 1

    # Invalidating forces a fresh Drive stat()
    storage.invalidate_drive_archive_cache()
    st5 = storage.status()
    assert st5["gruplar"][0]["drive_cached"] is False
    assert stat_calls[0] == 2


def test_colab_auto_stage_respects_user_settings_and_never_forces_zimage(monkeypatch, tmp_path):
    installer, ctx = _load_installer(monkeypatch, tmp_path)
    drive_models = tmp_path / "drive" / "models"
    local_models = ctx.COMFY / "models"
    local_models.mkdir(parents=True, exist_ok=True)

    ctx.MODELS = local_models
    ctx._ready = True
    ctx._lock = threading.Lock()
    ctx._queue = []
    ctx._active = None
    ctx._state = {}
    ctx._thread = None
    ctx.threading = threading
    ctx._installation_ready = lambda _g: False
    ctx._group_files_verified = lambda _g: False
    ctx._model_present = lambda p: p.is_file() and p.stat().st_size > 0
    ctx._model_verified = lambda p, _f: p.is_file()
    ctx.CATALOG = {
        "zimage": {
            "enabled": True,
            "engine": "comfy",
            "label": "Moody Pro Mix v13.2 FP8 · Z-Image",
            "files": [{"dir": "diffusion_models", "name": "moody-pro.safetensors", "size": 0}],
        },
        "flux": {
            "enabled": True,
            "engine": "comfy",
            "label": "Flux 2 Klein",
            "files": [{"dir": "diffusion_models", "name": "flux.safetensors", "size": 0}],
        },
        "llm_4b": {
            "enabled": True,
            "engine": "llama",
            "label": "LLM 4B",
            "files": [{"dir": "llm", "name": "llm4b.gguf", "size": 0}],
        },
    }
    ctx._bagimlilik_sirasi = lambda g: [g]
    ctx._run = lambda: None
    ctx._system_settings_path = tmp_path / "system-settings.json"

    for item in ctx.CATALOG.values():
        f = item["files"][0]
        p = drive_models / f["dir"] / f["name"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"cached")

    monkeypatch.setattr(
        ctx.shutil,
        "disk_usage",
        lambda _p: shutil._ntuple_diskusage(100 * 1024**3, 50 * 1024**3, 50 * 1024**3),
    )
    monkeypatch.setenv("WEBUI_COLAB", "1")
    monkeypatch.setenv("COLAB_AUTO_STAGE_DRIVE_MODELS", "1")
    monkeypatch.setenv("COLAB_DRIVE_MODELS_DIR", str(drive_models))

    # 1) auto_download=False must disable startup staging completely (even if zimage is cached)
    ctx._system_settings_read = lambda: {
        "schema": 1,
        "auto_download": False,
        "default_download_order": ["zimage", "flux"],
        "loras": [],
    }
    assert installer.auto_stage_drive_models() == []
    assert ctx._queue == []

    # 2) User selected only ["flux", "llm_4b"] -> zimage (Moody Pro Mix) must NOT be enqueued
    ctx._system_settings_read = lambda: {
        "schema": 1,
        "auto_download": True,
        "default_download_order": ["flux", "llm_4b"],
        "loras": [],
    }
    assert installer.auto_stage_drive_models() == ["flux", "llm_4b"]
    assert ctx._queue == ["flux", "llm_4b"]

    # 3) User put "flux" before "zimage" -> user order must be preserved
    ctx._queue.clear()
    ctx._state.clear()
    ctx._system_settings_read = lambda: {
        "schema": 1,
        "auto_download": True,
        "default_download_order": ["flux", "zimage"],
        "loras": [],
    }
    assert installer.auto_stage_drive_models() == ["flux", "zimage"]
    assert ctx._queue == ["flux", "zimage"]


def test_http_priority_pauses_drive_sync_and_resumes_when_idle(monkeypatch, tmp_path):
    from pod_setup_modules import http_priority

    http_priority.reset_http_activity()
    monkeypatch.setenv("COLAB_HTTP_GRACE_SEC", "0.05")

    # Non-interactive polling is only busy while actively in-flight
    http_priority.begin_http_request(interactive=False)
    assert http_priority.is_http_busy() is True
    http_priority.end_http_request(interactive=False)
    assert http_priority.is_http_busy() is False

    # Interactive request holds the grace window briefly after completion
    http_priority.begin_http_request(interactive=True)
    assert http_priority.is_http_busy() is True
    http_priority.end_http_request(interactive=True)
    assert http_priority.is_http_busy(window_sec=1.0) is True
    http_priority.reset_http_activity()
    assert http_priority.is_http_busy() is False

    # Verify _copy_to_drive yields while HTTP is busy and resumes once HTTP becomes idle
    downloads, ctx, _runtime, _drive, _progress = _load_downloads(monkeypatch, tmp_path)
    src = tmp_path / "local.bin"
    dst = tmp_path / "drive" / "local.bin"
    payload = b"hello-drive-priority"
    src.write_bytes(payload)

    ctx._active = None
    ctx._queue = []
    lock = threading.Lock()
    state = {"active": True}
    cancel = threading.Event()
    monkeypatch.setattr(downloads, "_VERIFY_CHUNK_SIZE", 5)

    http_priority.begin_http_request(interactive=True)
    done = threading.Event()
    errors: list[BaseException] = []

    def _run_copy():
        try:
            downloads._copy_to_drive(src, dst, {"name": "local.bin"}, lock, state, cancel)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_run_copy, daemon=True)
    worker.start()

    # Give worker a moment to hit the HTTP-busy gate before any chunk is copied
    time.sleep(0.1)
    assert not done.is_set()
    assert not dst.exists()

    # Release HTTP request and wait for grace window to expire -> copy completes
    http_priority.end_http_request(interactive=True)
    assert done.wait(timeout=3.0)
    assert not errors
    assert dst.read_bytes() == payload
    http_priority.reset_http_activity()
