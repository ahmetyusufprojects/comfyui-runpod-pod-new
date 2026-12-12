"""Single-cell Google Colab bootstrapper for ComfyUI WebUI."""

from __future__ import annotations

import getpass
import hashlib
import html
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
WEBUI_DIR = REPO_ROOT / "webui_flux2"
FRONTEND_DIR = WEBUI_DIR / "frontend"
FRONTEND_DIST_DIR = WEBUI_DIR / "frontend-dist"
MODELS_CATALOG = REPO_ROOT / "docker" / "models.json"

VENV_DIR = Path("/opt/webui-venv")
VENV_PYTHON_VERSION = "3.12"
NODE_DIR = Path("/opt/node")
CLOUDFLARED_BIN = Path(os.environ.get("CLOUDFLARED_BIN", "/opt/bin/cloudflared"))

PINNED_VENV_PACKAGES = (
    "Pillow==12.2.0",
    "huggingface-hub==0.36.2",
    "hf-xet>=1.1.0,<2",
    "uv==0.13.7",
    "psutil==7.0.0",
    "boto3==1.44.3",
    "fastapi==0.136.3",
    "uvicorn==0.51.0",
)

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
LOCALHOSTRUN_URL_RE = re.compile(
    r"https://([a-z0-9-]+)\.(lhr\.life|lhrtunnel\.link|localhost\.run)\b",
    re.IGNORECASE,
)
LOCALHOSTRUN_IGNORED_SUBDOMAINS = frozenset(("www", "admin", "docs", "app", "status", "blog"))
CLOUDFLARED_RATE_LIMIT_RE = re.compile(
    r"(?:status\s*429|429\s+too\s+many\s+requests|tunnelstore\s+request\s+failed|rate.?limit)",
    re.IGNORECASE,
)
VALID_TUNNEL_MODES = frozenset(("auto", "colab", "cloudflared", "localhostrun"))
NODE_MIN_VERSION = (20, 19, 0)
FRONTEND_HASH_IGNORE = frozenset(("node_modules", "dist", ".vite", ".vitest-cache"))
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"


def verify_drive_mounted(
    drive_root: Path = Path("/content/drive"),
    mydrive_path: Path = Path("/content/drive/MyDrive"),
    mountinfo_path: Path = Path("/proc/self/mountinfo"),
) -> bool:
    """Return True only when Google Drive is actively mounted under a non-root mount point."""
    if not mydrive_path.is_dir():
        return False
    try:
        lines = mountinfo_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    root = Path("/")
    resolved_mydrive = mydrive_path.resolve()
    resolved_drive = drive_root.resolve()
    for line in lines:
        parts = line.split()
        if len(parts) < 5:
            continue
        mp = Path(parts[4].replace("\\040", " ")).resolve()
        if mp == root:
            continue
        if (
            resolved_mydrive == mp
            or resolved_mydrive.is_relative_to(mp)
            or resolved_drive == mp
            or resolved_drive.is_relative_to(mp)
        ):
            return True
    return False


def _run_checked(
    cmd: list[str],
    *,
    label: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command and print stdout/stderr cleanly to stderr if it fails."""
    proc = subprocess.run(cmd, env=env, cwd=cwd, text=True, capture_output=True)
    if proc.returncode != 0:
        details = "\n".join(
            part.strip()
            for part in (proc.stdout, proc.stderr)
            if part and part.strip()
        )
        if details:
            print(f"[colab] {label} hatası:\n{details}", file=sys.stderr, flush=True)
        raise subprocess.CalledProcessError(
            proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr
        )
    return proc


def _system_cache():
    webui_str = str(WEBUI_DIR)
    if webui_str not in sys.path:
        sys.path.insert(0, webui_str)
    from pod_setup_modules import system_cache

    return system_cache


def _hardware():
    webui_str = str(WEBUI_DIR)
    if webui_str not in sys.path:
        sys.path.insert(0, webui_str)
    from pod_setup_modules import hardware

    return hardware


def resolve_drive_volume_mount(
    environ: dict[str, str] | None = None,
    *,
    mydrive_path: Path = Path("/content/drive/MyDrive"),
) -> Path:
    """Resolve active Google Drive directory, reusing legacy MoodyWebUI when appropriate."""
    env = environ if environ is not None else os.environ
    colab_dir = (env.get("COLAB_DRIVE_DIR") or "").strip()
    if colab_dir and colab_dir.lower() != "auto":
        candidate = Path(colab_dir)
        return candidate if candidate.is_absolute() else (mydrive_path / candidate)

    explicit_mount = (env.get("POD_VOLUME_MOUNT") or "").strip()
    if explicit_mount:
        return Path(explicit_mount)

    colab_default = mydrive_path / "MoodyWebUI_Colab"
    if colab_default.exists():
        return colab_default

    legacy_default = mydrive_path / "MoodyWebUI"
    if legacy_default.is_dir() and any(
        (legacy_default / sub).exists() for sub in ("models", "backups", "flex")
    ):
        print(
            f"[colab] Mevcut Google Drive dizini bulundu ve yeniden kullanılıyor: {legacy_default}",
            flush=True,
        )
        return legacy_default

    return colab_default


def format_hardware_banner(profile: object, volume_mount: Path) -> str:
    """Format a concise one-line hardware banner for Colab startup logs."""
    tier = str(getattr(profile, "tier", "cpu") or "cpu").upper()
    gpu_name = str(getattr(profile, "gpu_name", "") or "")
    vram_total_mb = int(getattr(profile, "vram_total_mb", 0) or 0)
    ram_total_mb = int(getattr(profile, "ram_total_mb", 0) or 0)
    ssd_free_mb = int(getattr(profile, "ssd_free_mb", 0) or 0)
    if tier == "CPU" or not gpu_name:
        gpu_part = "CPU"
    else:
        gpu_part = f"{tier} ({gpu_name}) | VRAM {vram_total_mb / 1024:.1f} GB"
    return (
        f"[colab] Donanım: {gpu_part} | "
        f"RAM {ram_total_mb / 1024:.1f} GB | "
        f"SSD boş {ssd_free_mb / 1024:.1f} GB | "
        f"Drive: {volume_mount}"
    )


def ensure_system_packages() -> None:
    """Install missing apt packages (gnupg, ffmpeg, zstd, aria2)."""
    missing = []
    if shutil.which("gpg") is None:
        missing.append("gnupg")
    if shutil.which("ffmpeg") is None:
        missing.append("ffmpeg")
    if shutil.which("zstd") is None:
        missing.append("zstd")
    if shutil.which("aria2c") is None:
        missing.append("aria2")
    if not missing:
        return
    print(f"[colab] Eksik sistem paketleri kuruluyor: {', '.join(missing)}", flush=True)
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    _run_checked(["apt-get", "update", "-qq"], label="apt-get update", env=env)
    _run_checked(
        ["apt-get", "install", "-y", "-qq", "--no-install-recommends", *missing],
        label="apt-get install",
        env=env,
    )


def _find_uv() -> Path | None:
    candidates: list[Path] = []
    which_uv = shutil.which("uv")
    if which_uv:
        candidates.append(Path(which_uv))
    candidates.extend(
        [
            VENV_DIR / "bin" / "uv",
            Path(sys.executable).parent / "uv",
            Path("/usr/local/bin/uv"),
            Path.home() / ".local" / "bin" / "uv",
            Path.home() / ".cargo" / "bin" / "uv",
        ]
    )
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _ensure_uv_bootstrap() -> Path | None:
    """Locate uv or install it via pip or the standalone installer."""
    existing = _find_uv()
    if existing is not None:
        return existing

    print("[colab] uv kuruluyor...", flush=True)
    try:
        _run_checked(
            [sys.executable, "-m", "pip", "install", "--no-cache-dir", "-q", "uv==0.13.7"],
            label="pip ile uv kurulumu",
        )
        found = _find_uv()
        if found is not None:
            return found
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[colab] pip ile uv kurulamadı ({exc}); standalone kurucu deneniyor...", flush=True)

    try:
        with tempfile.TemporaryDirectory(prefix="uv-install-") as tmp:
            installer_script = Path(tmp) / "install.sh"
            with urllib.request.urlopen("https://astral.sh/uv/install.sh", timeout=60) as resp, installer_script.open("wb") as out:
                shutil.copyfileobj(resp, out)
            _run_checked(["sh", str(installer_script)], label="standalone uv kurulumu")
        found = _find_uv()
        if found is not None:
            return found
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[colab] Standalone uv kurulamadı ({exc}); venv yedek yolu kullanılacak.", flush=True)

    return None


def _create_venv_fallback(venv_dir: Path, python_bin: Path) -> None:
    """Create a venv without uv using python3.X-venv or --without-pip + get-pip.py."""
    ver_pkg = f"python{sys.version_info.major}.{sys.version_info.minor}-venv"
    try:
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        _run_checked(["apt-get", "update", "-qq"], label="apt-get update", env=env)
        _run_checked(
            ["apt-get", "install", "-y", "-qq", "--no-install-recommends", ver_pkg],
            label=f"{ver_pkg} kurulumu",
            env=env,
        )
        _run_checked([sys.executable, "-m", "venv", "--clear", str(venv_dir)], label="python -m venv")
        return
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[colab] {ver_pkg} ile venv oluşturulamadı ({exc}); --without-pip deneniyor...", flush=True)

    _run_checked(
        [sys.executable, "-m", "venv", "--clear", "--without-pip", str(venv_dir)],
        label="python -m venv --without-pip",
    )
    with tempfile.TemporaryDirectory(prefix="get-pip-") as tmp:
        get_pip = Path(tmp) / "get-pip.py"
        with urllib.request.urlopen("https://bootstrap.pypa.io/get-pip.py", timeout=60) as resp, get_pip.open("wb") as out:
            shutil.copyfileobj(resp, out)
        _run_checked([str(python_bin), str(get_pip), "--no-cache-dir", "-q"], label="get-pip.py")


def ensure_venv(system_cache_dir: Path | None = None) -> tuple[Path, Path]:
    """Create, restore from Drive cache, or reuse /opt/webui-venv with Python 3.12."""
    python_bin = VENV_DIR / "bin" / "python"
    uv_bin = VENV_DIR / "bin" / "uv"
    stamp_file = VENV_DIR / ".webui-packages-stamp"
    expected_stamp = " ".join(PINNED_VENV_PACKAGES)

    if (
        python_bin.is_file()
        and uv_bin.is_file()
        and stamp_file.is_file()
        and stamp_file.read_text(encoding="utf-8").strip() == expected_stamp
    ):
        return python_bin, uv_bin

    if system_cache_dir is not None:
        sc = _system_cache()
        if sc.restore_webui_venv(
            system_cache_dir,
            venv_dir=VENV_DIR,
            packages=PINNED_VENV_PACKAGES,
            python_version=VENV_PYTHON_VERSION,
            expected_packages_stamp=expected_stamp,
        ):
            print(f"[colab-cache] WebUI Python ortamı Google Drive'dan geri yüklendi: {VENV_DIR}", flush=True)
            return python_bin, uv_bin

    bootstrap_uv = _ensure_uv_bootstrap()
    if bootstrap_uv is not None:
        if not python_bin.is_file():
            print(f"[colab] Python {VENV_PYTHON_VERSION} ortamı oluşturuluyor: {VENV_DIR}", flush=True)
            try:
                _run_checked(
                    [
                        str(bootstrap_uv),
                        "venv",
                        "--clear",
                        "--seed",
                        "--python",
                        VENV_PYTHON_VERSION,
                        str(VENV_DIR),
                    ],
                    label=f"uv venv (Python {VENV_PYTHON_VERSION})",
                )
            except subprocess.CalledProcessError:
                print(
                    f"[colab] Python {VENV_PYTHON_VERSION} ortamı oluşturulamadı; mevcut Python deneniyor...",
                    flush=True,
                )
                _run_checked(
                    [
                        str(bootstrap_uv),
                        "venv",
                        "--clear",
                        "--seed",
                        "--python",
                        sys.executable,
                        str(VENV_DIR),
                    ],
                    label="uv venv",
                )

        print("[colab] Python bağımlılıkları kuruluyor...", flush=True)
        _run_checked(
            [
                str(bootstrap_uv),
                "pip",
                "install",
                "--python",
                str(python_bin),
                "--no-cache",
                "-q",
                *PINNED_VENV_PACKAGES,
            ],
            label="uv pip install",
        )
    else:
        if not python_bin.is_file():
            print(f"[colab] Python ortamı oluşturuluyor: {VENV_DIR}", flush=True)
            _create_venv_fallback(VENV_DIR, python_bin)

        print("[colab] Python bağımlılıkları kuruluyor...", flush=True)
        pip_bin = VENV_DIR / "bin" / "pip"
        _run_checked(
            [str(pip_bin), "install", "--no-cache-dir", "-q", *PINNED_VENV_PACKAGES],
            label="pip install",
        )

    stamp_file.write_text(expected_stamp + "\n", encoding="utf-8")
    resolved_uv = uv_bin if uv_bin.is_file() else (bootstrap_uv or uv_bin)
    if system_cache_dir is not None:
        try:
            saved = _system_cache().save_webui_venv(
                system_cache_dir,
                venv_dir=VENV_DIR,
                packages=PINNED_VENV_PACKAGES,
                python_version=VENV_PYTHON_VERSION,
            )
            print(f"[colab-cache] WebUI Python ortamı Google Drive'a kaydedildi: {saved}", flush=True)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"[colab-cache] UYARI: WebUI Python ortamı kaydedilemedi ({exc}).", flush=True)
    return python_bin, resolved_uv


def restore_runtime_layers(system_cache_dir: Path, runtime_root: Path) -> None:
    """Restore cached ComfyUI and llama-server runtimes from Drive when absent locally."""
    sc = _system_cache()
    comfy_ref, llama_tag = sc.read_pod_setup_versions(WEBUI_DIR / "pod_setup.py")
    try:
        if sc.restore_comfy_runtime(
            system_cache_dir,
            comfy_root=runtime_root / "ComfyUI",
            runtime_root=runtime_root,
            expected_ref=comfy_ref,
        ):
            print("[colab-cache] ComfyUI çalışma ortamı Google Drive'dan geri yüklendi.", flush=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[colab-cache] UYARI: ComfyUI önbelleği geri yüklenemedi ({exc}).", flush=True)

    llama_path = Path(os.environ.get("LLAMA_SERVER_PATH", str(runtime_root / "bin" / "llama-server")))
    try:
        if sc.restore_llama_runtime(
            system_cache_dir,
            runtime_root=runtime_root,
            llama_server_path=llama_path,
            expected_tag=llama_tag,
        ):
            print("[colab-cache] llama-server çalışma ortamı Google Drive'dan geri yüklendi.", flush=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[colab-cache] UYARI: llama-server önbelleği geri yüklenemedi ({exc}).", flush=True)


def parse_node_version(raw: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", raw or "")
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _node_version_at(node_bin: Path) -> tuple[int, int, int] | None:
    if not node_bin.is_file():
        return None
    try:
        out = subprocess.check_output([str(node_bin), "--version"], text=True, timeout=10).strip()
        return parse_node_version(out)
    except (OSError, subprocess.SubprocessError):
        return None


def ensure_node_22() -> Path:
    """Return the bin directory of a Node >= 20.19 installation, installing Node 22 if needed."""
    for candidate in (
        NODE_DIR / "bin" / "node",
        Path(shutil.which("node")) if shutil.which("node") else None,
    ):
        if candidate is None:
            continue
        version = _node_version_at(candidate)
        if version is not None and version >= NODE_MIN_VERSION:
            return candidate.parent

    print("[colab] Node 22 indiriliyor (/opt/node)...", flush=True)
    machine = os.uname().machine
    arch = "arm64" if machine in ("aarch64", "arm64") else "x64"
    sums_url = "https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt"
    with urllib.request.urlopen(sums_url, timeout=30) as resp:
        sums_text = resp.read().decode("utf-8")
    pattern = re.compile(rf"^([a-f0-9]{{64}})\s+(node-v22\.\d+\.\d+-linux-{arch}\.tar\.xz)$", re.M)
    match = pattern.search(sums_text)
    if not match:
        raise RuntimeError(f"Node 22 paketi bulunamadı ({arch}).")
    expected_sha, filename = match.groups()
    tarball_url = f"https://nodejs.org/dist/latest-v22.x/{filename}"

    with tempfile.TemporaryDirectory(prefix="node22-") as tmp:
        archive = Path(tmp) / filename
        with urllib.request.urlopen(tarball_url, timeout=120) as resp, archive.open("wb") as out:
            shutil.copyfileobj(resp, out)
        actual_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise RuntimeError("İndirilen Node 22 paketinin SHA-256 doğrulaması başarısız.")
        staging = Path(tmp) / "extract"
        staging.mkdir()
        with tarfile.open(archive, "r:xz") as tf:
            tf.extractall(staging, filter="data")
        extracted = next(staging.iterdir())
        if NODE_DIR.exists():
            shutil.rmtree(NODE_DIR)
        NODE_DIR.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(extracted), str(NODE_DIR))
    return NODE_DIR / "bin"


def compute_frontend_hash(frontend_dir: Path = FRONTEND_DIR) -> str:
    """Compute a deterministic short SHA-256 over frontend source files."""
    digest = hashlib.sha256()
    for path in sorted(frontend_dir.rglob("*")):
        rel = path.relative_to(frontend_dir)
        if any(part in FRONTEND_HASH_IGNORE for part in rel.parts):
            continue
        if path.is_file():
            digest.update(rel.as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()[:16]


def ensure_frontend_dist(volume_mount: Path) -> None:
    """Restore cached frontend-dist from Drive or build it with Node 22."""
    sha = compute_frontend_hash(FRONTEND_DIR)
    stamp = FRONTEND_DIST_DIR / ".frontend-sha"
    if (
        (FRONTEND_DIST_DIR / "index.html").is_file()
        and (not stamp.is_file() or stamp.read_text(encoding="utf-8").strip() == sha)
    ):
        return

    cache_dir = volume_mount / ".cache"
    archive_path = cache_dir / f"frontend-dist-{sha}.tar.gz"

    if archive_path.is_file():
        print(f"[colab] Frontend önbellekten yükleniyor ({sha})...", flush=True)
        try:
            staging = FRONTEND_DIST_DIR.parent / f".frontend-dist-tmp-{os.getpid()}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True)
            with tarfile.open(archive_path, "r:gz") as tf:
                tf.extractall(staging, filter="data")
            if (staging / "index.html").is_file():
                (staging / ".frontend-sha").write_text(sha + "\n", encoding="utf-8")
                if FRONTEND_DIST_DIR.exists():
                    shutil.rmtree(FRONTEND_DIST_DIR)
                staging.rename(FRONTEND_DIST_DIR)
                return
            shutil.rmtree(staging, ignore_errors=True)
        except Exception as exc:
            print(f"[colab] Önbellek açılamadı ({exc}); yeniden derlenecek.", flush=True)

    print("[colab] Frontend derleniyor (ilk seferde ~30 sn sürebilir)...", flush=True)
    node_bin_dir = ensure_node_22()
    env = os.environ.copy()
    env["PATH"] = f"{node_bin_dir}:{env.get('PATH', '')}"
    npm_bin = str(node_bin_dir / "npm")

    subprocess.run([npm_bin, "ci", "--no-audit", "--no-fund"], cwd=FRONTEND_DIR, env=env, check=True)
    subprocess.run([npm_bin, "run", "build"], cwd=FRONTEND_DIR, env=env, check=True)

    built_dir = FRONTEND_DIR / "dist"
    if not (built_dir / "index.html").is_file():
        raise RuntimeError("Frontend derlemesi dist/index.html üretmedi.")
    if FRONTEND_DIST_DIR.exists():
        shutil.rmtree(FRONTEND_DIST_DIR)
    shutil.move(str(built_dir), str(FRONTEND_DIST_DIR))

    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_archive = cache_dir / f".frontend-dist-{sha}.{os.getpid()}.tar.gz.tmp"
    with tarfile.open(tmp_archive, "w:gz") as tf:
        for item in sorted(FRONTEND_DIST_DIR.iterdir()):
            tf.add(item, arcname=item.name)
    tmp_archive.replace(archive_path)
    (FRONTEND_DIST_DIR / ".frontend-sha").write_text(sha + "\n", encoding="utf-8")
    print(f"[colab] Frontend önbelleğe kaydedildi: {archive_path}", flush=True)


def setup_local_models_dir(comfy_root: Path, volume_mount: Path) -> Path:
    """Ensure COMFYUI_ROOT/models is a real local SSD directory (never a Drive FUSE symlink)."""
    comfy_root.mkdir(parents=True, exist_ok=True)
    models_dir = comfy_root / "models"
    if models_dir.is_symlink() or models_dir.is_file():
        models_dir.unlink()
    models_dir.mkdir(parents=True, exist_ok=True)
    if os.environ.get("PERSIST_MODELS_ON_DRIVE", "1") != "0":
        (volume_mount / "models").mkdir(parents=True, exist_ok=True)
    return models_dir


# Backward-compatible alias for older callers/tests.
setup_models_symlink = setup_local_models_dir


def _read_colab_secret(name: str) -> str:
    try:
        from google.colab import userdata  # type: ignore[import-not-found]
    except ImportError:
        return ""
    try:
        value = userdata.get(name)
        return value.strip() if isinstance(value, str) else ""
    except Exception:
        return ""


def _can_prompt_interactively(environ: dict[str, str] | None = None) -> bool:
    env = environ if environ is not None else os.environ
    if (env.get("COLAB_NONINTERACTIVE") or "").strip() == "1":
        return False
    return (
        "google.colab" in sys.modules
        or "ipykernel" in sys.modules
        or (sys.stdin is not None and sys.stdin.isatty())
    )


def resolve_secrets(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Load secrets from env or Colab Secrets and configure non-blocking Drive persistence."""
    env = environ if environ is not None else os.environ
    for name in ("POD_FLEX_ENCRYPTION_KEY", "HF_TOKEN", "CIVITAI_TOKEN"):
        if not env.get(name):
            secret = _read_colab_secret(name)
            if secret:
                env[name] = secret
    if not env.get("CIVITAI_TOKEN"):
        alias = (env.get("CIVITAI_API_KEY") or "").strip() or _read_colab_secret("CIVITAI_API_KEY")
        if alias:
            env["CIVITAI_TOKEN"] = alias

    volume_mount = resolve_drive_volume_mount(env)
    has_snapshots = False
    if not env.get("POD_FLEX_ENCRYPTION_KEY"):
        flex_prefix = (env.get("POD_FLEX_PREFIX") or "flex").strip() or "flex"
        flex_dir = volume_mount / flex_prefix
        try:
            has_snapshots = flex_dir.is_dir() and any(
                p.is_file() and p.name.endswith(".tar.gpg") for p in flex_dir.iterdir()
            )
        except OSError:
            has_snapshots = False
        if has_snapshots:
            print(
                f"[colab] Google Drive üzerinde mevcut şifreli Flex yedekleri bulundu ({flex_dir}). "
                "Önceki hesap ve kasalarınızı geri yüklemek için aynı Flex şifreleme anahtarını girin.",
                flush=True,
            )

    noninteractive = (env.get("COLAB_NONINTERACTIVE") or "").strip() == "1"
    prompt_requested = _is_truthy(env.get("COLAB_PROMPT_FLEX_KEY"))
    if (
        not env.get("POD_FLEX_ENCRYPTION_KEY")
        and not noninteractive
        and (has_snapshots or prompt_requested)
        and _can_prompt_interactively(env)
    ):
        try:
            entered = getpass.getpass(
                "Flex şifreleme anahtarı (boş bırakılırsa geçici oturum açılır): "
            ).strip()
            if entered:
                env["POD_FLEX_ENCRYPTION_KEY"] = entered
        except (EOFError, KeyboardInterrupt):
            pass

    if env.get("POD_FLEX_ENCRYPTION_KEY"):
        env["POD_ALLOW_EPHEMERAL_DATA"] = "0"
    else:
        env["POD_ALLOW_EPHEMERAL_DATA"] = "1"
        print(
            f"[colab] Google Drive yedekleri ve Drive modelleri etkin ({volume_mount}).",
            flush=True,
        )
    return env


class CloudflaredRateLimitError(RuntimeError):
    """Raised when Cloudflare quick tunnel provisioning fails with HTTP 429."""


@dataclass
class ExposedEndpoints:
    """Resolved primary/secondary URLs and any background tunnel processes."""

    webui_url: str
    setup_url: str
    colab_webui_url: str | None = None
    colab_setup_url: str | None = None
    public_webui_url: str | None = None
    public_setup_url: str | None = None
    tunnels: list[tuple[int, str, subprocess.Popen[str]]] = field(default_factory=list)

    @property
    def all_urls(self) -> list[str]:
        urls: list[str] = []
        for url in (
            self.colab_webui_url,
            self.colab_setup_url,
            self.public_webui_url,
            self.public_setup_url,
            self.webui_url,
            self.setup_url,
        ):
            if url and url not in urls:
                urls.append(url)
        return urls

    @property
    def allowed_origins(self) -> str:
        return collect_allowed_origins(self.all_urls)


def ensure_cloudflared(binary_path: Path = CLOUDFLARED_BIN) -> Path:
    """Download cloudflared-linux-amd64 if missing."""
    if binary_path.is_file() and os.access(binary_path, os.X_OK):
        return binary_path
    print(f"[colab] cloudflared indiriliyor: {binary_path}", flush=True)
    binary_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = binary_path.with_name(f"{binary_path.name}.{os.getpid()}.tmp")
    with urllib.request.urlopen(CLOUDFLARED_URL, timeout=60) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out)
    tmp.chmod(0o755)
    tmp.replace(binary_path)
    return binary_path


def extract_trycloudflare_url(line: str) -> str | None:
    match = TRYCLOUDFLARE_RE.search(line or "")
    return match.group(0).lower() if match else None


def extract_localhostrun_url(line: str) -> str | None:
    """Extract the assigned public HTTPS tunnel URL from localhost.run SSH output."""
    cleaned = ANSI_ESCAPE_RE.sub("", line or "")
    for match in LOCALHOSTRUN_URL_RE.finditer(cleaned):
        subdomain = match.group(1).lower()
        domain = match.group(2).lower()
        if subdomain in LOCALHOSTRUN_IGNORED_SUBDOMAINS:
            continue
        return f"https://{subdomain}.{domain}"
    return None


def is_cloudflared_rate_limited(output: str) -> bool:
    """Return True when cloudflared output indicates Cloudflare 429 rate limiting."""
    return bool(CLOUDFLARED_RATE_LIMIT_RE.search(output or ""))


def extract_origin_host(url: str) -> str | None:
    """Return normalized lowercase hostname for an HTTP(S) URL, or None."""
    raw = (url or "").strip()
    if not raw:
        return None
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return parsed.hostname.lower()


def collect_allowed_origins(urls: Iterable[str]) -> str:
    """Collect a deduplicated comma-separated list of origin hostnames."""
    hosts: list[str] = []
    for url in urls:
        host = extract_origin_host(url)
        if host and host not in hosts:
            hosts.append(host)
    return ",".join(hosts)


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def get_tunnel_mode(environ: dict[str, str] | None = None) -> str:
    """Validate and return COLAB_TUNNEL_MODE ('auto', 'colab', 'cloudflared', 'localhostrun')."""
    env = environ if environ is not None else os.environ
    raw = (env.get("COLAB_TUNNEL_MODE") or "auto").strip().lower()
    if raw not in VALID_TUNNEL_MODES:
        raise ValueError(
            f"Geçersiz COLAB_TUNNEL_MODE değeri: {raw!r}. "
            f"Beklenenler: {', '.join(sorted(VALID_TUNNEL_MODES))}"
        )
    return raw


def discover_colab_proxy_url(port: int) -> str | None:
    """Resolve Google Colab's built-in authenticated HTTPS proxy URL for a local port."""
    try:
        from google.colab import output as colab_output  # type: ignore[import-not-found]
    except ImportError:
        return None

    eval_js = getattr(colab_output, "eval_js", None)
    if not callable(eval_js):
        return None

    expressions = (
        f"google.colab.kernel.proxyPort({int(port)}, {{'cache': False}})",
        f"google.colab.kernel.proxyPort({int(port)})",
    )
    for expr in expressions:
        try:
            raw = eval_js(expr)
        except Exception:
            continue
        if not isinstance(raw, str):
            continue
        candidate = raw.strip().rstrip("/")
        parsed = urllib.parse.urlparse(candidate)
        if parsed.scheme.lower() in ("http", "https") and parsed.hostname:
            return candidate
    return None


def ensure_ssh_client() -> str:
    """Locate the ssh binary, installing openssh-client via apt-get if unavailable."""
    ssh_bin = shutil.which("ssh")
    if ssh_bin:
        return ssh_bin
    if shutil.which("apt-get") is not None:
        print("[colab] ssh istemcisi (openssh-client) kuruluyor...", flush=True)
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        _run_checked(["apt-get", "update", "-qq"], label="apt-get update", env=env)
        _run_checked(
            ["apt-get", "install", "-y", "-qq", "--no-install-recommends", "openssh-client"],
            label="openssh-client kurulumu",
            env=env,
        )
        ssh_bin = shutil.which("ssh")
        if ssh_bin:
            return ssh_bin
    raise RuntimeError("ssh komutu bulunamadı; localhost.run tüneli başlatılamıyor.")


def _start_url_process(
    cmd: list[str],
    *,
    label: str,
    local_port: int,
    extractor: Callable[[str], str | None],
    timeout_sec: int = 60,
) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    found_url: list[str] = []
    recent_lines: list[str] = []
    ready_event = threading.Event()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            recent_lines.append(line.rstrip())
            if len(recent_lines) > 30:
                recent_lines.pop(0)
            if not found_url:
                url = extractor(line)
                if url:
                    found_url.append(url)
                    ready_event.set()

    thread = threading.Thread(target=reader, daemon=True, name=f"{label}-{local_port}")
    thread.start()

    deadline = time.monotonic() + timeout_sec
    while not ready_event.wait(timeout=0.25):
        if proc.poll() is not None:
            thread.join(timeout=0.5)
            _stop_process(proc)
            tail = "\n".join(recent_lines[-10:])
            if label == "cloudflared" and is_cloudflared_rate_limited(tail):
                raise CloudflaredRateLimitError(f"{label} ({local_port}) erken kapandı:\n{tail}")
            raise RuntimeError(f"{label} ({local_port}) erken kapandı:\n{tail}")
        if time.monotonic() >= deadline:
            _stop_process(proc)
            thread.join(timeout=0.5)
            tail = "\n".join(recent_lines[-10:])
            raise TimeoutError(f"{label} ({local_port}) {timeout_sec}s içinde URL vermedi:\n{tail}")

    return proc, found_url[0]


def _start_tunnel(
    cloudflared_bin: Path,
    local_port: int,
    timeout_sec: int = 60,
    *,
    max_attempts: int = 2,
    retry_delay: float = 2.0,
) -> tuple[subprocess.Popen[str], str]:
    cmd = [
        str(cloudflared_bin),
        "tunnel",
        "--no-autoupdate",
        "--url",
        f"http://127.0.0.1:{int(local_port)}",
    ]
    attempts = max(1, int(max_attempts))
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return _start_url_process(
                cmd,
                label="cloudflared",
                local_port=local_port,
                extractor=extract_trycloudflare_url,
                timeout_sec=timeout_sec,
            )
        except CloudflaredRateLimitError as exc:
            last_exc = exc
            if attempt < attempts:
                print(
                    f"[colab] cloudflared ({local_port}) 429 hız sınırına takıldı; "
                    f"{retry_delay:.0f}s sonra tekrar deneniyor ({attempt}/{attempts})...",
                    flush=True,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay)
            else:
                raise
        except (RuntimeError, TimeoutError) as exc:
            last_exc = exc
            if attempt < attempts:
                print(
                    f"[colab] cloudflared ({local_port}) başlatılamadı; tekrar deneniyor ({attempt}/{attempts})...",
                    flush=True,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay)
            else:
                raise
    assert last_exc is not None
    raise last_exc


def _start_localhostrun_tunnel(
    local_port: int,
    timeout_sec: int = 60,
    ssh_bin: str | None = None,
) -> tuple[subprocess.Popen[str], str]:
    resolved_ssh = ssh_bin or ensure_ssh_client()
    cmd = [
        resolved_ssh,
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ConnectTimeout=20",
        "-R",
        f"80:127.0.0.1:{int(local_port)}",
        "nokey@localhost.run",
    ]
    return _start_url_process(
        cmd,
        label="localhost.run",
        local_port=local_port,
        extractor=extract_localhostrun_url,
        timeout_sec=timeout_sec,
    )


def expose_webui_endpoints(
    environ: dict[str, str] | None = None,
    *,
    ports: tuple[int, int] = (8189, 8192),
) -> ExposedEndpoints:
    """Resolve Colab proxy URLs and/or public fallback tunnels without crashing on 429."""
    env = environ if environ is not None else os.environ
    mode = get_tunnel_mode(env)
    want_public_in_auto = _is_truthy(env.get("COLAB_PUBLIC_TUNNEL"))

    colab_urls: dict[int, str | None] = {
        port: discover_colab_proxy_url(port) for port in ports
    }
    colab_8189 = colab_urls.get(8189)
    colab_8192 = colab_urls.get(8192)
    has_all_colab = all(colab_urls.get(port) for port in ports)

    if mode == "colab":
        if not has_all_colab:
            raise RuntimeError(
                "Colab dahili proxy URL'leri alınamadı; "
                "COLAB_TUNNEL_MODE=auto veya localhostrun kullanın."
            )
        print("[colab] Colab dahili HTTPS proxy bağlantıları hazır (harici tünel kapalı).", flush=True)
        return ExposedEndpoints(
            webui_url=colab_8189 or "",
            setup_url=colab_8192 or "",
            colab_webui_url=colab_8189,
            colab_setup_url=colab_8192,
        )

    if mode == "auto" and has_all_colab and not want_public_in_auto:
        print("[colab] Colab dahili HTTPS proxy bağlantıları hazır (harici tünel gerekmiyor).", flush=True)
        return ExposedEndpoints(
            webui_url=colab_8189 or "",
            setup_url=colab_8192 or "",
            colab_webui_url=colab_8189,
            colab_setup_url=colab_8192,
        )

    needed_public_ports = (
        ports
        if mode in ("cloudflared", "localhostrun") or want_public_in_auto
        else tuple(port for port in ports if not colab_urls.get(port))
    )

    public_urls: dict[int, str | None] = {}
    tunnels: list[tuple[int, str, subprocess.Popen[str]]] = []
    cloudflared_bin: Path | None = None
    cloudflared_blocked = mode == "localhostrun"

    try:
        for port in needed_public_ports:
            proc: subprocess.Popen[str] | None = None
            provider = ""
            url: str | None = None
            last_error: Exception | None = None

            if not cloudflared_blocked:
                try:
                    if cloudflared_bin is None:
                        cloudflared_bin = ensure_cloudflared()
                    print(f"[colab] Cloudflare tüneli başlatılıyor ({port})...", flush=True)
                    proc, url = _start_tunnel(cloudflared_bin, port)
                    provider = "cloudflared"
                except CloudflaredRateLimitError as exc:
                    cloudflared_blocked = True
                    last_error = exc
                    print(
                        f"[colab] cloudflared ({port}) 429 hız sınırına takıldı; "
                        "localhost.run yedek tüneline geçiliyor...",
                        flush=True,
                    )
                except (RuntimeError, TimeoutError, OSError) as exc:
                    last_error = exc
                    print(
                        f"[colab] cloudflared ({port}) başlatılamadı ({exc}); "
                        "localhost.run yedek tüneline geçiliyor...",
                        flush=True,
                    )

            if url is None:
                try:
                    print(f"[colab] localhost.run SSH tüneli başlatılıyor ({port})...", flush=True)
                    proc, url = _start_localhostrun_tunnel(port)
                    provider = "localhost.run"
                except (RuntimeError, TimeoutError, OSError) as exc:
                    last_error = exc

            if url is not None and proc is not None:
                public_urls[port] = url
                tunnels.append((port, provider, proc))
            elif colab_urls.get(port):
                print(
                    f"[colab] UYARI: Genel tünel ({port}) açılamadı ({last_error}); "
                    "Colab dahili proxy bağlantısı ile devam ediliyor.",
                    flush=True,
                )
            else:
                raise RuntimeError(
                    f"Port {port} için erişim tüneli açılamadı: {last_error}"
                ) from last_error
    except Exception:
        for _, _, proc in tunnels:
            _stop_process(proc, timeout=5)
        raise

    public_8189 = public_urls.get(8189)
    public_8192 = public_urls.get(8192)
    if mode in ("cloudflared", "localhostrun"):
        primary_8189 = public_8189 or colab_8189 or ""
        primary_8192 = public_8192 or colab_8192 or ""
    else:
        primary_8189 = colab_8189 or public_8189 or ""
        primary_8192 = colab_8192 or public_8192 or ""

    return ExposedEndpoints(
        webui_url=primary_8189,
        setup_url=primary_8192,
        colab_webui_url=colab_8189,
        colab_setup_url=colab_8192,
        public_webui_url=public_8189,
        public_setup_url=public_8192,
        tunnels=tunnels,
    )


def _stop_process(proc: subprocess.Popen | None, timeout: int = 10) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    except OSError:
        pass


def _wait_for_health(server_proc: subprocess.Popen, urls: tuple[str, ...], timeout_sec: int = 120) -> None:
    deadline = time.monotonic() + timeout_sec
    pending = list(urls)
    while pending:
        if server_proc.poll() is not None:
            raise RuntimeError(f"WebUI sunucusu beklenmedik biçimde durdu (çıkış kodu: {server_proc.returncode}).")
        for url in list(pending):
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    if resp.status == 200:
                        pending.remove(url)
            except OSError:
                pass
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Sunucu sağlık uç noktaları {timeout_sec}s içinde hazır olmadı: {pending}")
        time.sleep(0.5)


def _build_setup_surface_url(setup_url: str) -> str:
    parsed = urllib.parse.urlsplit(setup_url.strip())
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    query["surface"] = ["setup"]
    path = parsed.path if parsed.path else "/"
    if not path.startswith("/"):
        path = "/" + path
    return urllib.parse.urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            path,
            urllib.parse.urlencode(query, doseq=True),
            parsed.fragment,
        )
    )


def _display_links(
    webui_url: str,
    setup_url: str,
    *,
    secondary_webui_url: str | None = None,
    secondary_setup_url: str | None = None,
) -> None:
    setup_surface_url = _build_setup_surface_url(setup_url)
    print("\n" + "=" * 64, flush=True)
    print(f"WebUI (8189):            {webui_url}", flush=True)
    print(f"Model Yöneticisi (8192): {setup_surface_url}", flush=True)
    has_secondary = (
        (secondary_webui_url and secondary_webui_url != webui_url)
        or (secondary_setup_url and secondary_setup_url != setup_url)
    )
    if has_secondary:
        print("-" * 64, flush=True)
        if secondary_webui_url and secondary_webui_url != webui_url:
            print(f"Genel Tünel WebUI (8189):            {secondary_webui_url}", flush=True)
        if secondary_setup_url and secondary_setup_url != setup_url:
            sec_setup_surface = _build_setup_surface_url(secondary_setup_url)
            print(f"Genel Tünel Model Yöneticisi (8192): {sec_setup_surface}", flush=True)
    print("=" * 64 + "\n", flush=True)

    try:
        from IPython.display import HTML, display  # type: ignore[import-not-found]
    except ImportError:
        return

    safe_webui = html.escape(webui_url, quote=True)
    safe_setup = html.escape(setup_surface_url, quote=True)
    buttons = [
        f'<a href="{safe_webui}" target="_blank" rel="noopener" '
        'style="padding:10px 18px;background:#2563eb;color:#fff;text-decoration:none;'
        'border-radius:8px;font-weight:600;">WebUI Aç (8189)</a>',
        f'<a href="{safe_setup}" target="_blank" rel="noopener" '
        'style="padding:10px 18px;background:#0f766e;color:#fff;text-decoration:none;'
        'border-radius:8px;font-weight:600;">Model Yöneticisi Aç (8192)</a>',
    ]
    if secondary_webui_url and secondary_webui_url != webui_url:
        safe_sec_web = html.escape(secondary_webui_url, quote=True)
        buttons.append(
            f'<a href="{safe_sec_web}" target="_blank" rel="noopener" '
            'style="padding:10px 18px;background:#475569;color:#fff;text-decoration:none;'
            'border-radius:8px;font-weight:600;">Genel Tünel WebUI (8189)</a>'
        )
    if secondary_setup_url and secondary_setup_url != setup_url:
        safe_sec_setup = html.escape(_build_setup_surface_url(secondary_setup_url), quote=True)
        buttons.append(
            f'<a href="{safe_sec_setup}" target="_blank" rel="noopener" '
            'style="padding:10px 18px;background:#334155;color:#fff;text-decoration:none;'
            'border-radius:8px;font-weight:600;">Genel Tünel Model Yöneticisi (8192)</a>'
        )
    markup = (
        '<div style="display:flex;gap:12px;flex-wrap:wrap;margin:12px 0;font-family:sans-serif;">'
        + "".join(buttons)
        + "</div>"
    )
    display(HTML(markup))


def build_server_env(
    *,
    uv_bin: Path,
    allowed_origins: str,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Assemble the exact runtime environment expected by server.py in Colab."""
    env = dict(base_env if base_env is not None else os.environ)
    runtime_root = env.get("POD_RUNTIME_ROOT", "/opt/runtime")
    volume_mount = str(resolve_drive_volume_mount(env))

    defaults = {
        "WEBUI_SETUP_PASSWORDLESS": "1",
        "WEBUI_AUTO_DOWNLOAD": "0",
        "COLAB_AUTO_STAGE_DRIVE_MODELS": "1",
        "COLAB_AUTO_SYNC_MODELS_TO_DRIVE": "0",
    }
    for key, value in defaults.items():
        env.setdefault(key, value)

    combined_list: list[str] = []
    for raw_list in (env.get("WEBUI_ALLOWED_ORIGINS", ""), allowed_origins):
        for item in raw_list.split(","):
            normalized = item.strip().lower()
            if normalized and normalized not in combined_list:
                combined_list.append(normalized)
    combined_origins = ",".join(combined_list)

    system_cache_dir = env.get("COLAB_SYSTEM_CACHE_DIR") or str(Path(volume_mount) / "system-cache")
    drive_scan_root = (env.get("POD_DRIVE_SCAN_ROOT") or "").strip()
    if not drive_scan_root:
        mydrive = Path("/content/drive/MyDrive")
        vol_path = Path(volume_mount)
        if vol_path == mydrive or vol_path.is_relative_to(mydrive):
            drive_scan_root = str(mydrive)

    env.update(
        {
            "WEBUI_COLAB": "1",
            "WEBUI_RUNPOD": "1",
            "WEBUI_ASGI": "1",
            "PYTHONUNBUFFERED": "1",
            "POD_RUNTIME_ROOT": runtime_root,
            "WEBUI_DATA_ROOT": f"{runtime_root}/user-data",
            "COMFYUI_ROOT": f"{runtime_root}/ComfyUI",
            "COMFYUI_URL": "127.0.0.1:8188",
            "LLAMA_SERVER_PATH": f"{runtime_root}/bin/llama-server",
            "POD_MODEL_CATALOG": str(MODELS_CATALOG),
            "POD_VOLUME_MOUNT": volume_mount,
            "POD_FLEX_PREFIX": env.get("POD_FLEX_PREFIX") or "flex",
            "POD_BACKUP_PREFIX": env.get("POD_BACKUP_PREFIX") or "backups",
            "POD_VOLUME_LABEL": env.get("POD_VOLUME_LABEL") or "Google Drive",
            "COLAB_SYSTEM_CACHE_DIR": system_cache_dir,
            "GPG_HOME": f"{runtime_root}/gnupg",
            "GPG_PATH": "/usr/bin/gpg",
            "HF_HOME": f"{runtime_root}/hf-cache",
            "XDG_CACHE_HOME": f"{runtime_root}/cache",
            "UV_BIN": str(uv_bin),
            "UV_CACHE_DIR": f"{runtime_root}/uv-cache",
            "WEBUI_ALLOWED_ORIGINS": combined_origins,
        }
    )
    if drive_scan_root:
        env["POD_DRIVE_SCAN_ROOT"] = drive_scan_root
    drive_models_candidate = Path(volume_mount) / "models"
    if env.get("PERSIST_MODELS_ON_DRIVE", "1") != "0" or drive_models_candidate.is_dir():
        env.setdefault("COLAB_DRIVE_MODELS_DIR", str(drive_models_candidate))
    return env


def consume_restart_marker(
    restart_file: Path,
    *,
    volume_mount: Path,
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Process colab-restart.json if present; return True if server.py should relaunch."""
    if not restart_file.is_file():
        return False
    try:
        raw = restart_file.read_text(encoding="utf-8")
        info = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError) as exc:
        print(f"[colab] Yeniden başlatma işareti okunamadı ({exc}); sunucu durduruluyor.", flush=True)
        return False
    finally:
        try:
            restart_file.unlink(missing_ok=True)
        except OSError:
            pass

    if not isinstance(info, dict):
        info = {}

    action = str(info.get("action") or "restart").strip().lower()
    wants_update = action == "update" or bool(info.get("update")) or bool(info.get("git_pull"))
    branch = str(info.get("branch") or os.environ.get("COLAB_BRANCH") or "colab").strip() or "colab"

    if wants_update:
        print(f"[colab] Uygulama güncelleniyor (git pull --ff-only origin {branch})...", flush=True)
        update_result: dict[str, str] = {"status": "ready", "kanal": branch}
        try:
            _run_checked(
                ["git", "-C", str(repo_root), "pull", "--ff-only", "origin", branch],
                label="git pull",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(
                f"[colab] UYARI: git pull başarısız ({exc}); mevcut sürümle yeniden başlatılıyor.",
                flush=True,
            )
            update_result = {"status": "error", "kanal": branch, "message": f"git pull başarısız: {exc}"[:200]}
        try:
            result_dir = restart_file.parent / "app-update"
            result_dir.mkdir(parents=True, exist_ok=True)
            (result_dir / "result.json").write_text(
                json.dumps(update_result, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass
        try:
            ensure_frontend_dist(volume_mount)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"[colab] UYARI: Frontend derlenemedi ({exc}).", flush=True)
    elif info.get("rebuild_frontend"):
        ensure_frontend_dist(volume_mount)

    print("[colab] WebUI sunucusu yeniden başlatılıyor (tünel korunuyor)...", flush=True)
    return True


def _shutdown_gracefully(server_proc: subprocess.Popen | None, tunnels: list[subprocess.Popen]) -> None:
    if server_proc is not None and server_proc.poll() is None:
        print("[colab] WebUI güvenli biçimde kapatılıyor (kasalar Drive'a mühürleniyor)...", flush=True)
        try:
            server_proc.send_signal(signal.SIGTERM)
            server_proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            print("[colab] 60s zaman aşımı; sunucu sonlandırılıyor.", flush=True)
            server_proc.kill()
            server_proc.wait(timeout=5)
        except OSError:
            pass
    for tunnel in tunnels:
        _stop_process(tunnel, timeout=5)
    sync_fn = getattr(os, "sync", None)
    if callable(sync_fn):
        try:
            sync_fn()
        except OSError:
            pass


def main() -> int:
    os.environ["WEBUI_COLAB"] = "1"
    if not verify_drive_mounted():
        print(
            "HATA: Google Drive (/content/drive/MyDrive) bağlı değil! "
            "Önce Colab hücresinde `from google.colab import drive; drive.mount('/content/drive')` çalıştırın.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    volume_mount = resolve_drive_volume_mount()
    os.environ["POD_VOLUME_MOUNT"] = str(volume_mount)
    volume_mount.mkdir(parents=True, exist_ok=True)
    backup_prefix = (os.environ.get("POD_BACKUP_PREFIX") or "backups").strip() or "backups"
    (volume_mount / backup_prefix).mkdir(parents=True, exist_ok=True)
    system_cache_dir = Path(os.environ.get("COLAB_SYSTEM_CACHE_DIR") or str(volume_mount / "system-cache"))
    system_cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("POD_DRIVE_SCAN_ROOT", "/content/drive/MyDrive")

    ensure_system_packages()
    venv_python, venv_uv = ensure_venv(system_cache_dir=system_cache_dir)
    ensure_frontend_dist(volume_mount)

    runtime_root = Path(os.environ.get("POD_RUNTIME_ROOT", "/opt/runtime"))
    for sub in ("user-data", "hf-cache", "cache", "uv-cache"):
        (runtime_root / sub).mkdir(parents=True, exist_ok=True)
    gnupg_dir = runtime_root / "gnupg"
    gnupg_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        gnupg_dir.chmod(0o700)
    except OSError:
        pass

    hw_profile = _hardware().detect_hardware(runtime_root=runtime_root, drive_path=volume_mount)
    print(format_hardware_banner(hw_profile, volume_mount), flush=True)

    restore_runtime_layers(system_cache_dir, runtime_root)
    setup_local_models_dir(runtime_root / "ComfyUI", volume_mount)
    resolve_secrets()

    tunnels: list[subprocess.Popen] = []
    server_proc: subprocess.Popen | None = None
    stop_requested = threading.Event()
    restart_file = runtime_root / "colab-restart.json"
    restart_file.unlink(missing_ok=True)

    def on_sigterm(_signum: int, _frame: object) -> None:
        stop_requested.set()

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, on_sigterm)

    try:
        endpoints = expose_webui_endpoints()
        tunnels.extend(proc for _, _, proc in endpoints.tunnels)

        server_env = build_server_env(
            uv_bin=venv_uv,
            allowed_origins=endpoints.allowed_origins,
        )

        print("[colab] WebUI sunucusu başlatılıyor...", flush=True)
        server_proc = subprocess.Popen(
            [str(venv_python), str(WEBUI_DIR / "server.py")],
            cwd=str(WEBUI_DIR),
            env=server_env,
        )

        _wait_for_health(
            server_proc,
            ("http://127.0.0.1:8192/api/setup-state", "http://127.0.0.1:8189/api/sunucu-hazir"),
            timeout_sec=120,
        )
        secondary_webui = (
            endpoints.public_webui_url
            if endpoints.webui_url != endpoints.public_webui_url
            else endpoints.colab_webui_url
        )
        secondary_setup = (
            endpoints.public_setup_url
            if endpoints.setup_url != endpoints.public_setup_url
            else endpoints.colab_setup_url
        )
        _display_links(
            endpoints.webui_url,
            endpoints.setup_url,
            secondary_webui_url=secondary_webui,
            secondary_setup_url=secondary_setup,
        )

        active_tunnels = list(endpoints.tunnels)
        while not stop_requested.is_set():
            if server_proc.poll() is not None:
                if consume_restart_marker(restart_file, volume_mount=volume_mount):
                    server_env = build_server_env(
                        uv_bin=venv_uv,
                        allowed_origins=endpoints.allowed_origins,
                    )
                    server_proc = subprocess.Popen(
                        [str(venv_python), str(WEBUI_DIR / "server.py")],
                        cwd=str(WEBUI_DIR),
                        env=server_env,
                    )
                    _wait_for_health(
                        server_proc,
                        ("http://127.0.0.1:8192/api/setup-state", "http://127.0.0.1:8189/api/sunucu-hazir"),
                        timeout_sec=120,
                    )
                    print("[colab] WebUI sunucusu yeniden hazır.", flush=True)
                    continue
                print(f"[colab] WebUI sunucusu kapandı (kod: {server_proc.returncode}).", flush=True)
                return int(server_proc.returncode or 0)
            for item in list(active_tunnels):
                port, provider, tunnel = item
                if tunnel.poll() is not None:
                    has_fallback = bool(
                        endpoints.colab_webui_url if port == 8189 else endpoints.colab_setup_url
                    )
                    if has_fallback:
                        print(
                            f"[colab] {provider} tüneli ({port}) kapandı (kod: {tunnel.returncode}); "
                            "Colab dahili proxy bağlantısı açık kalıyor.",
                            flush=True,
                        )
                        active_tunnels.remove(item)
                    else:
                        print(
                            f"[colab] {provider} tüneli ({port}) kapandı (kod: {tunnel.returncode}).",
                            flush=True,
                        )
                        return 1
            time.sleep(1)
        return 0
    except KeyboardInterrupt:
        print("\n[colab] Durdurma isteği alındı.", flush=True)
        return 0
    finally:
        _shutdown_gracefully(server_proc, tunnels)
        signal.signal(signal.SIGTERM, prev_sigterm)


if __name__ == "__main__":
    raise SystemExit(main())
