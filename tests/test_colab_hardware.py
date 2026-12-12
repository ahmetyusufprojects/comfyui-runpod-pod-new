from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
WEBUI_DIR = REPO_ROOT / "webui_flux2"
if str(WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(WEBUI_DIR))


def test_runtime_env_platform_detection(monkeypatch):
    import runtime_env

    monkeypatch.delenv("WEBUI_COLAB", raising=False)
    monkeypatch.delenv("WEBUI_RUNPOD", raising=False)
    assert runtime_env.is_colab_mode() is False
    assert runtime_env.is_runpod_mode() is False
    assert runtime_env.is_cloud_mode() is False
    assert runtime_env.platform_name() == "local"
    assert runtime_env.platform_label() == "Yerel"

    monkeypatch.setenv("WEBUI_RUNPOD", "1")
    assert runtime_env.is_colab_mode() is False
    assert runtime_env.is_runpod_mode() is True
    assert runtime_env.is_cloud_mode() is True
    assert runtime_env.platform_name() == "runpod"
    assert runtime_env.platform_label() == "RunPod"

    monkeypatch.setenv("WEBUI_COLAB", "1")
    assert runtime_env.is_colab_mode() is True
    assert runtime_env.is_runpod_mode() is False
    assert runtime_env.is_cloud_mode() is True
    assert runtime_env.platform_name() == "colab"
    assert runtime_env.platform_label() == "Google Colab"

    monkeypatch.delenv("WEBUI_RUNPOD", raising=False)
    monkeypatch.setenv("WEBUI_COLAB", " 1 ")
    assert runtime_env.is_colab_mode() is True
    assert runtime_env.is_runpod_mode() is False
    assert runtime_env.is_cloud_mode() is True
    assert runtime_env.platform_name() == "colab"
    assert runtime_env.platform_label() == "Google Colab"


def _patch_hw_env(
    monkeypatch,
    tmp_path: Path,
    *,
    nvidia_output: str | Exception,
    mem_total_kb: int,
    mem_avail_kb: int,
    cpu_count: int = 2,
):
    from pod_setup_modules import hardware

    hardware.clear_hardware_cache()
    calls: list[list[str]] = []

    def fake_check_output(cmd, **_kw):
        calls.append(list(cmd))
        if isinstance(nvidia_output, Exception):
            raise nvidia_output
        return nvidia_output

    original_read_text = Path.read_text
    original_is_file = Path.is_file
    fake_meminfo = (
        f"MemTotal:       {mem_total_kb} kB\n"
        f"MemFree:        {mem_avail_kb // 2} kB\n"
        f"MemAvailable:   {mem_avail_kb} kB\n"
    )

    def fake_is_file(self):
        if str(self) == "/proc/meminfo":
            return True
        return original_is_file(self)

    def fake_read_text(self, *args, **kwargs):
        if str(self) == "/proc/meminfo":
            return fake_meminfo
        return original_read_text(self, *args, **kwargs)

    runtime_dir = tmp_path / "runtime"
    drive_dir = tmp_path / "drive"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    drive_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(hardware.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(Path, "read_text", fake_read_text)
    monkeypatch.setattr(hardware.os, "cpu_count", lambda: cpu_count)
    monkeypatch.setattr(
        hardware.shutil,
        "disk_usage",
        lambda path: shutil._ntuple_diskusage(
            100 * 1024 * 1024 * 1024,
            20 * 1024 * 1024 * 1024,
            80 * 1024 * 1024 * 1024,
        )
        if str(path) == str(runtime_dir)
        else shutil._ntuple_diskusage(
            200 * 1024 * 1024 * 1024,
            50 * 1024 * 1024 * 1024,
            150 * 1024 * 1024 * 1024,
        ),
    )
    return hardware, runtime_dir, drive_dir, calls


def test_detect_hardware_t4(monkeypatch, tmp_path):
    hardware, runtime_dir, drive_dir, calls = _patch_hw_env(
        monkeypatch,
        tmp_path,
        nvidia_output="Tesla T4, 15109, 14850, 7.5, 550.54.15\n",
        mem_total_kb=int(12.7 * 1024 * 1024),
        mem_avail_kb=int(10.5 * 1024 * 1024),
        cpu_count=2,
    )

    profile = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert profile.tier == "t4"
    assert profile.gpu_name == "Tesla T4"
    assert profile.vram_total_mb == 15109
    assert profile.vram_free_mb == 14850
    assert profile.compute_cap == "7.5"
    assert profile.driver_version == "550.54.15"
    assert profile.ram_total_mb == int(12.7 * 1024)
    assert profile.cpu_count == 2
    assert profile.ssd_free_mb == 80 * 1024
    assert profile.drive_free_mb == 150 * 1024
    assert profile.comfy_vram_flag == ""
    assert profile.comfy_extra_args == [
        "--enable-dynamic-vram",
        "--reserve-vram",
        "1.0",
        "--cache-none",
        "--fp16-unet",
        "--fp16-text-enc",
        "--fp16-vae",
        "--fast",
        "fp16_accumulation",
    ]
    assert "fp8_matrix_mult" not in profile.comfy_extra_args
    assert profile.llm_defaults["default_model_group"] == "llm_4b"
    assert profile.llm_defaults["gpu_layers"] == "all"
    for blocked_group in ("video", "video_wan22", "llm_26b", "llm_qwen27b"):
        assert blocked_group in profile.warning_groups
    assert "zimage" in profile.recommended_groups

    # Cached call should not re-invoke nvidia-smi; force_refresh=True should.
    assert len(calls) == 1
    cached = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir)
    assert cached is profile
    assert len(calls) == 1
    refreshed = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert len(calls) == 2
    assert refreshed.to_dict() == hardware.get_hardware_summary(runtime_root=runtime_dir, drive_path=drive_dir)


def test_detect_hardware_l4(monkeypatch, tmp_path):
    hardware, runtime_dir, drive_dir, _ = _patch_hw_env(
        monkeypatch,
        tmp_path,
        nvidia_output="NVIDIA L4, 23034, 22600, 8.9, 550.54.15\n",
        mem_total_kb=53 * 1024 * 1024,
        mem_avail_kb=49 * 1024 * 1024,
        cpu_count=12,
    )

    profile = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert profile.tier == "l4"
    assert profile.compute_cap == "8.9"
    assert profile.comfy_vram_flag == ""
    assert profile.comfy_extra_args == [
        "--enable-dynamic-vram",
        "--reserve-vram",
        "1.0",
        "--cache-lru",
        "2",
        "--fast",
        "fp16_accumulation",
        "fp8_matrix_mult",
    ]
    assert profile.llm_defaults["default_model_group"] == "llm_26b"
    assert "llm_26b" in profile.recommended_groups
    assert "llm_26b" not in profile.warning_groups


def test_detect_hardware_a100(monkeypatch, tmp_path):
    hardware, runtime_dir, drive_dir, _ = _patch_hw_env(
        monkeypatch,
        tmp_path,
        nvidia_output="NVIDIA A100-SXM4-40GB, 40960, 40500, 8.0, 550.54.15\n",
        mem_total_kb=83 * 1024 * 1024,
        mem_avail_kb=78 * 1024 * 1024,
        cpu_count=12,
    )

    profile = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert profile.tier == "a100"
    assert profile.compute_cap == "8.0"
    assert profile.comfy_vram_flag == "--highvram"
    assert profile.comfy_extra_args == ["--reserve-vram", "1.5"]
    assert profile.llm_defaults["default_model_group"] == "llm_26b"
    assert profile.warning_groups == {}
    assert "video_quality" in profile.recommended_groups


def test_detect_hardware_cpu_and_generic_gpu(monkeypatch, tmp_path):
    hardware, runtime_dir, drive_dir, _ = _patch_hw_env(
        monkeypatch,
        tmp_path,
        nvidia_output=FileNotFoundError("nvidia-smi not found"),
        mem_total_kb=16 * 1024 * 1024,
        mem_avail_kb=14 * 1024 * 1024,
        cpu_count=4,
    )

    cpu_profile = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert cpu_profile.tier == "cpu"
    assert cpu_profile.gpu_name == ""
    assert cpu_profile.vram_total_mb == 0
    assert cpu_profile.compute_cap == ""
    assert cpu_profile.comfy_vram_flag == ""
    assert cpu_profile.comfy_extra_args == []
    assert cpu_profile.llm_defaults["gpu_layers"] == 0
    assert cpu_profile.llm_defaults["default_model_group"] == "llm_4b"
    assert "zimage" in cpu_profile.warning_groups

    hardware, runtime_dir, drive_dir, _ = _patch_hw_env(
        monkeypatch,
        tmp_path,
        nvidia_output="NVIDIA GeForce RTX 3060, 12288, 12000, 8.6, 550.54.15\n",
        mem_total_kb=32 * 1024 * 1024,
        mem_avail_kb=28 * 1024 * 1024,
        cpu_count=8,
    )
    generic_profile = hardware.detect_hardware(runtime_root=runtime_dir, drive_path=drive_dir, force_refresh=True)
    assert generic_profile.tier == "generic_gpu"
    assert generic_profile.comfy_vram_flag == ""
    assert "--enable-dynamic-vram" in generic_profile.comfy_extra_args
    assert generic_profile.llm_defaults["default_model_group"] == "llm_4b"
