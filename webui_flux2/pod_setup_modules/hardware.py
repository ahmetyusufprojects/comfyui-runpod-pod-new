"""Hardware detection and tier-aware runtime profiles for Colab and RunPod."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any

_CACHE_LOCK = threading.Lock()
_CACHED_PROFILES: dict[tuple[str, str], "HardwareProfile"] = {}


@dataclass
class HardwareProfile:
    """Detected GPU, RAM, CPU, and storage profile with derived runtime defaults."""

    tier: str
    gpu_name: str
    vram_total_mb: int
    vram_free_mb: int
    compute_cap: str
    driver_version: str
    ram_total_mb: int
    ram_free_mb: int
    cpu_count: int
    ssd_total_mb: int
    ssd_free_mb: int
    drive_path: str
    drive_free_mb: int | None
    comfy_vram_flag: str
    comfy_extra_args: list[str]
    llm_defaults: dict[str, Any]
    recommended_groups: list[str]
    warning_groups: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation of this profile."""
        return asdict(self)


def _parse_int(raw: str) -> int:
    text = (raw or "").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _query_nvidia_smi() -> tuple[str, int, int, str, str] | None:
    try:
        output = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,compute_cap,driver_version",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=10,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None

    for line in (output or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5:
            continue
        gpu_name = parts[0]
        vram_total_mb = _parse_int(parts[1])
        vram_free_mb = _parse_int(parts[2])
        compute_cap = "" if parts[3].upper() in ("N/A", "[N/A]") else parts[3]
        driver_version = "" if parts[4].upper() in ("N/A", "[N/A]") else parts[4]
        if not gpu_name and vram_total_mb <= 0:
            return None
        return gpu_name, vram_total_mb, vram_free_mb, compute_cap, driver_version
    return None


def _read_ram_mb() -> tuple[int, int]:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            values_kb: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                tokens = rest.strip().split()
                if tokens:
                    values_kb[key.strip()] = _parse_int(tokens[0])
            total_kb = values_kb.get("MemTotal", 0)
            avail_kb = values_kb.get("MemAvailable", values_kb.get("MemFree", 0))
            if total_kb > 0:
                return total_kb // 1024, avail_kb // 1024
        except OSError:
            pass

    try:
        import psutil  # type: ignore[import-untyped]

        vm = psutil.virtual_memory()
        return int(vm.total // (1024 * 1024)), int(vm.available // (1024 * 1024))
    except Exception:
        return 0, 0


def _read_disk_mb(target: Path) -> tuple[int, int]:
    candidate = target
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    if not candidate.exists():
        candidate = Path("/")
    try:
        usage = shutil.disk_usage(candidate)
        return int(usage.total // (1024 * 1024)), int(usage.free // (1024 * 1024))
    except OSError:
        return 0, 0


def _read_drive_free_mb(drive_path: str) -> int | None:
    if not drive_path:
        return None
    target = Path(drive_path)
    if not target.exists():
        return None
    try:
        usage = shutil.disk_usage(target)
        return int(usage.free // (1024 * 1024))
    except OSError:
        return None


def _classify_tier(gpu_name: str, vram_total_mb: int, ram_total_mb: int) -> str:
    lower = (gpu_name or "").strip().lower()
    if not lower and vram_total_mb <= 0:
        return "cpu"
    if "a100" in lower or "h100" in lower or vram_total_mb >= 34000:
        return "a100"
    if "l4" in lower or 20000 <= vram_total_mb < 34000:
        return "l4"
    if "t4" in lower or (12000 <= vram_total_mb < 20000 and ram_total_mb < 22000):
        return "t4"
    return "generic_gpu"


def _build_comfy_flags(tier: str, vram_total_mb: int, ram_total_mb: int) -> tuple[str, list[str]]:
    if tier == "cpu":
        return "", []
    low_system_ram = 0 < ram_total_mb < 20480
    if tier == "t4":
        # T4 (15 GB VRAM / ~12.7 GB RAM, Turing sm_75): use DynamicVRAM instead of --lowvram
        # and force FP16 Tensor Cores + fp16_accumulation (no native BF16/FP8 hardware).
        return "", [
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
    if tier == "l4":
        args = (
            ["--enable-dynamic-vram", "--reserve-vram", "1.0", "--cache-none", "--fp16-vae"]
            if low_system_ram
            else ["--enable-dynamic-vram", "--reserve-vram", "1.0", "--cache-lru", "2"]
        )
        args.extend(["--fast", "fp16_accumulation", "fp8_matrix_mult"])
        return "", args
    if tier == "a100":
        args = (
            ["--reserve-vram", "1.5", "--cache-none", "--fp16-vae"]
            if low_system_ram
            else ["--reserve-vram", "1.5"]
        )
        return "--highvram", args

    # generic_gpu
    if vram_total_mb >= 34000:
        vram_flag = "--highvram"
        extra = (
            ["--reserve-vram", "1.5", "--cache-none", "--fp16-vae"]
            if low_system_ram
            else ["--reserve-vram", "1.5"]
        )
        return vram_flag, extra
    reserve = "0.8" if 0 < vram_total_mb < 10000 else "1.0"
    extra = (
        ["--enable-dynamic-vram", "--reserve-vram", reserve, "--cache-none", "--fp16-vae"]
        if (low_system_ram or vram_total_mb < 20000)
        else ["--enable-dynamic-vram", "--reserve-vram", reserve]
    )
    return "", extra


def _build_llm_defaults(tier: str, vram_total_mb: int, cpu_count: int) -> dict[str, Any]:
    default_model_group = "llm_4b" if vram_total_mb < 20000 else "llm_26b"
    if tier == "cpu":
        return {
            "context": 2048,
            "max_context": 4096,
            "threads": max(1, cpu_count),
            "batch": 256,
            "ubatch": 128,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "flash_attn": False,
            "gpu_layers": 0,
            "default_model_group": default_model_group,
        }
    if tier == "t4" or (tier == "generic_gpu" and vram_total_mb < 20000):
        return {
            "context": 4096,
            "max_context": 8192,
            "threads": max(1, min(cpu_count, 4)),
            "batch": 512,
            "ubatch": 256,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "flash_attn": True,
            "gpu_layers": "all",
            "default_model_group": default_model_group,
        }
    if tier == "l4" or (tier == "generic_gpu" and vram_total_mb < 34000):
        return {
            "context": 8192,
            "max_context": 16384,
            "threads": max(1, min(cpu_count, 8)),
            "batch": 1024,
            "ubatch": 512,
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "flash_attn": True,
            "gpu_layers": "all",
            "default_model_group": default_model_group,
        }
    return {
        "context": 16384,
        "max_context": 32768,
        "threads": max(1, min(cpu_count, 12)),
        "batch": 2048,
        "ubatch": 512,
        "cache_type_k": "f16",
        "cache_type_v": "f16",
        "flash_attn": True,
        "gpu_layers": "all",
        "default_model_group": default_model_group,
    }


def _build_group_guidance(tier: str, vram_total_mb: int) -> tuple[list[str], dict[str, str]]:
    if tier == "t4":
        return (
            ["zimage", "flux", "illustrious", "llm_4b", "translation"],
            {
                "video": "T4 (16 GB VRAM / ~12.7 GB RAM) üzerinde MiniMax H3 video belleğe sığmayabilir.",
                "video_quality": "T4 üzerinde MiniMax H3 turbo video bellek sınırını aşabilir.",
                "video_wan22": "T4 (16 GB VRAM) üzerinde Wan 2.2 14B bellek sınırını aşabilir.",
                "llm_26b": "T4 (16 GB VRAM) üzerinde 26B LLM sığmaz; 4B model önerilir.",
                "llm_qwen27b": "T4 (16 GB VRAM) üzerinde 27B LLM sığmaz; 4B model önerilir.",
                "krea2": "T4 üzerinde büyük difüzyon modeli yüksek bellek baskısı oluşturabilir.",
                "qwen_image_edit": "T4 üzerinde 8B metin kodlayıcı ile yoğun RAM/VRAM kullanımı oluşabilir.",
            },
        )
    if tier == "l4":
        return (
            [
                "zimage",
                "flux",
                "flux3",
                "krea2",
                "qwen_image_edit_turbo",
                "illustrious",
                "llm_26b",
                "translation",
            ],
            {
                "video": "L4 (24 GB VRAM) üzerinde MiniMax H3 video sıkı bellek sınırında çalışır; A100 önerilir.",
                "video_quality": "L4 (24 GB VRAM) üzerinde MiniMax H3 turbo video yüksek VRAM gerektirir.",
            },
        )
    if tier == "a100":
        return (
            [
                "zimage",
                "flux",
                "flux3",
                "krea2",
                "qwen_image_edit",
                "qwen_image_edit_turbo",
                "illustrious",
                "video_quality",
                "video_wan22",
                "llm_26b",
                "llm_qwen27b",
                "translation",
            ],
            {},
        )
    if tier == "cpu":
        return (
            ["translation"],
            {
                "zimage": "NVIDIA GPU tespit edilemedi; görsel üretimi CUDA GPU gerektirir.",
                "flux": "NVIDIA GPU tespit edilemedi; görsel üretimi CUDA GPU gerektirir.",
                "video": "NVIDIA GPU tespit edilemedi; video üretimi CUDA GPU gerektirir.",
                "video_wan22": "NVIDIA GPU tespit edilemedi; video üretimi CUDA GPU gerektirir.",
                "llm_26b": "NVIDIA GPU tespit edilemedi; 26B LLM çalıştırılamaz.",
                "llm_qwen27b": "NVIDIA GPU tespit edilemedi; 27B LLM çalıştırılamaz.",
            },
        )
    # generic_gpu
    if vram_total_mb < 20000:
        return (
            ["zimage", "flux", "illustrious", "llm_4b", "translation"],
            {
                "video": "Bu GPU (<20 GB VRAM) üzerinde MiniMax H3 video belleğe sığmayabilir.",
                "video_wan22": "Bu GPU (<20 GB VRAM) üzerinde Wan 2.2 14B bellek sınırını aşabilir.",
                "llm_26b": "Bu GPU (<20 GB VRAM) üzerinde 26B LLM sığmayabilir; 4B model önerilir.",
                "llm_qwen27b": "Bu GPU (<20 GB VRAM) üzerinde 27B LLM sığmayabilir; 4B model önerilir.",
            },
        )
    return (
        ["zimage", "flux", "flux3", "illustrious", "llm_26b", "translation"],
        {},
    )


def _resolve_drive_path(drive_path: str | Path | None) -> str:
    if drive_path is not None:
        return str(drive_path).strip()
    env_mount = (os.environ.get("POD_VOLUME_MOUNT") or "").strip()
    if env_mount:
        return env_mount
    env_colab = (os.environ.get("COLAB_DRIVE_DIR") or "").strip()
    if env_colab and env_colab.lower() != "auto":
        return env_colab
    return ""


def clear_hardware_cache() -> None:
    """Clear cached hardware profiles (primarily for tests)."""
    with _CACHE_LOCK:
        _CACHED_PROFILES.clear()


def detect_hardware(
    runtime_root: str | Path | None = None,
    drive_path: str | Path | None = None,
    force_refresh: bool = False,
) -> HardwareProfile:
    """Detect GPU, RAM, CPU, and storage capabilities and cache the result."""
    resolved_runtime = Path(runtime_root or os.environ.get("POD_RUNTIME_ROOT", "/opt/runtime"))
    resolved_drive = _resolve_drive_path(drive_path)
    cache_key = (str(resolved_runtime), resolved_drive)

    with _CACHE_LOCK:
        if not force_refresh and cache_key in _CACHED_PROFILES:
            return _CACHED_PROFILES[cache_key]

    gpu = _query_nvidia_smi()
    if gpu is None:
        gpu_name = ""
        vram_total_mb = 0
        vram_free_mb = 0
        compute_cap = ""
        driver_version = ""
    else:
        gpu_name, vram_total_mb, vram_free_mb, compute_cap, driver_version = gpu

    ram_total_mb, ram_free_mb = _read_ram_mb()
    cpu_count = os.cpu_count() or 1
    ssd_total_mb, ssd_free_mb = _read_disk_mb(resolved_runtime)
    drive_free_mb = _read_drive_free_mb(resolved_drive)

    tier = _classify_tier(gpu_name, vram_total_mb, ram_total_mb)
    comfy_vram_flag, comfy_extra_args = _build_comfy_flags(tier, vram_total_mb, ram_total_mb)
    llm_defaults = _build_llm_defaults(tier, vram_total_mb, cpu_count)
    recommended_groups, warning_groups = _build_group_guidance(tier, vram_total_mb)

    profile = HardwareProfile(
        tier=tier,
        gpu_name=gpu_name,
        vram_total_mb=vram_total_mb,
        vram_free_mb=vram_free_mb,
        compute_cap=compute_cap,
        driver_version=driver_version,
        ram_total_mb=ram_total_mb,
        ram_free_mb=ram_free_mb,
        cpu_count=cpu_count,
        ssd_total_mb=ssd_total_mb,
        ssd_free_mb=ssd_free_mb,
        drive_path=resolved_drive,
        drive_free_mb=drive_free_mb,
        comfy_vram_flag=comfy_vram_flag,
        comfy_extra_args=comfy_extra_args,
        llm_defaults=llm_defaults,
        recommended_groups=recommended_groups,
        warning_groups=warning_groups,
    )

    with _CACHE_LOCK:
        _CACHED_PROFILES[cache_key] = profile
    return profile


def get_hardware_summary(
    runtime_root: str | Path | None = None,
    drive_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return the detected hardware profile as a dictionary."""
    return detect_hardware(runtime_root=runtime_root, drive_path=drive_path).to_dict()
