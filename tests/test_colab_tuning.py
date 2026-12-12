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

    # T4: --lowvram, --reserve-vram 1.5, --cache-none, --fp16-vae, expandable_segments:True
    t4 = _make_profile(
        "t4",
        15109,
        "--lowvram",
        ["--reserve-vram", "1.5", "--cache-none", "--fp16-vae"],
        {"context": 4096, "threads": 2, "batch": 512, "ubatch": 256, "cache_type_k": "q8_0", "cache_type_v": "q8_0"},
    )
    monkeypatch.setattr(installer, "detect_hardware", lambda: t4)
    ctx._comfy_process = None
    installer._launch_comfy()
    t4_cmd, t4_env = popen_calls[-1]
    assert "--lowvram" in t4_cmd
    assert "--cache-none" in t4_cmd
    assert "--fp16-vae" in t4_cmd
    assert "--reserve-vram" in t4_cmd and "1.5" in t4_cmd
    assert t4_env is not None and t4_env["PYTORCH_CUDA_ALLOC_CONF"] == "expandable_segments:True"

    # L4: --normalvram
    l4 = _make_profile(
        "l4",
        23034,
        "--normalvram",
        ["--reserve-vram", "1.2", "--cache-lru", "2"],
        {"context": 8192, "threads": 8, "batch": 1024, "ubatch": 512, "cache_type_k": "q8_0", "cache_type_v": "q8_0"},
    )
    monkeypatch.setattr(installer, "detect_hardware", lambda: l4)
    ctx._comfy_process = None
    installer._launch_comfy()
    l4_cmd, _ = popen_calls[-1]
    assert "--normalvram" in l4_cmd
    assert "--cache-lru" in l4_cmd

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
    for flag in ("-x", "4", "-s", "4", "-k", "16M", "--continue=true", "--max-tries=6", "--retry-wait=5", "--auto-file-renaming=false"):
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

    # 4. HF fallback via aria2c succeeds with HF_TOKEN header when Xet fails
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

        class StdinXetFail:
            def write(self, _d):
                pass

            def close(self):
                pass

        class ProcXetFail:
            pid = 1235
            returncode = 1
            stdin = StdinXetFail()

            def poll(self):
                return 1

        return ProcXetFail()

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
    assert len(hf_commands) == 2
    assert hf_commands[1][0] == "/usr/bin/aria2c"
    assert "Authorization: Bearer hf_test_token" in hf_commands[1]
    assert (drive / "models" / "diffusion_models" / "weights.safetensors").read_bytes() == hf_payload
    assert not (runtime / ".download-stage" / "weights.safetensors.part").exists()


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
