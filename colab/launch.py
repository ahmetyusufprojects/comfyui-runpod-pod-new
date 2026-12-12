"""Single-cell Google Colab bootstrapper for ComfyUI WebUI."""

from __future__ import annotations

import getpass
import hashlib
import html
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
from pathlib import Path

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
    "uv==0.13.7",
    "psutil==7.0.0",
    "boto3==1.44.3",
    "fastapi==0.136.3",
    "uvicorn==0.51.0",
)

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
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


def ensure_system_packages() -> None:
    """Install missing apt packages (gnupg, ffmpeg)."""
    missing = []
    if shutil.which("gpg") is None:
        missing.append("gnupg")
    if shutil.which("ffmpeg") is None:
        missing.append("ffmpeg")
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


def ensure_venv() -> tuple[Path, Path]:
    """Create or reuse /opt/webui-venv with Python 3.12 and pinned runtime dependencies."""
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
    return python_bin, (uv_bin if uv_bin.is_file() else (bootstrap_uv or uv_bin))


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


def setup_models_symlink(comfy_root: Path, volume_mount: Path) -> None:
    """Symlink COMFYUI_ROOT/models to Google Drive when PERSIST_MODELS_ON_DRIVE=1."""
    if os.environ.get("PERSIST_MODELS_ON_DRIVE", "1") == "0":
        return
    drive_models = volume_mount / "models"
    drive_models.mkdir(parents=True, exist_ok=True)
    comfy_root.mkdir(parents=True, exist_ok=True)
    models_link = comfy_root / "models"
    if models_link.is_symlink():
        if models_link.resolve() == drive_models.resolve():
            return
        models_link.unlink()
    elif models_link.exists():
        if models_link.is_dir():
            for child in models_link.iterdir():
                target = drive_models / child.name
                if not target.exists():
                    shutil.move(str(child), str(target))
            shutil.rmtree(models_link)
        else:
            models_link.unlink()
    models_link.symlink_to(drive_models)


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


def _can_prompt_interactively() -> bool:
    if os.environ.get("COLAB_NONINTERACTIVE") == "1":
        return False
    return (
        "google.colab" in sys.modules
        or "ipykernel" in sys.modules
        or (sys.stdin is not None and sys.stdin.isatty())
    )


def resolve_secrets(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Load secrets from env or Colab Secrets and configure ephemeral fallback."""
    env = environ if environ is not None else os.environ
    for name in ("POD_FLEX_ENCRYPTION_KEY", "HF_TOKEN", "CIVITAI_TOKEN"):
        if not env.get(name):
            secret = _read_colab_secret(name)
            if secret:
                env[name] = secret

    if not env.get("POD_FLEX_ENCRYPTION_KEY") and _can_prompt_interactively():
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
            "UYARI: POD_FLEX_ENCRYPTION_KEY ayarlanmadı; kasa ve kullanıcı verileri "
            "geçici container diskinde tutulacak (Colab oturumu kapanınca silinir).",
            flush=True,
        )
    return env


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


def _start_tunnel(cloudflared_bin: Path, local_port: int, timeout_sec: int = 60) -> tuple[subprocess.Popen[str], str]:
    proc = subprocess.Popen(
        [str(cloudflared_bin), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{local_port}"],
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
                url = extract_trycloudflare_url(line)
                if url:
                    found_url.append(url)
                    ready_event.set()

    thread = threading.Thread(target=reader, daemon=True, name=f"cloudflared-{local_port}")
    thread.start()

    deadline = time.monotonic() + timeout_sec
    while not ready_event.wait(timeout=0.25):
        if proc.poll() is not None:
            _stop_process(proc)
            tail = "\n".join(recent_lines[-10:])
            raise RuntimeError(f"cloudflared ({local_port}) erken kapandı:\n{tail}")
        if time.monotonic() >= deadline:
            _stop_process(proc)
            tail = "\n".join(recent_lines[-10:])
            raise TimeoutError(f"cloudflared ({local_port}) {timeout_sec}s içinde URL vermedi:\n{tail}")

    return proc, found_url[0]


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


def _display_links(webui_url: str, setup_url: str) -> None:
    setup_surface_url = f"{setup_url}/?surface=setup"
    print("\n" + "=" * 64, flush=True)
    print(f"WebUI (8189):            {webui_url}", flush=True)
    print(f"Model Yöneticisi (8192): {setup_surface_url}", flush=True)
    print("=" * 64 + "\n", flush=True)

    try:
        from IPython.display import HTML, display  # type: ignore[import-not-found]
    except ImportError:
        return

    safe_webui = html.escape(webui_url, quote=True)
    safe_setup = html.escape(setup_surface_url, quote=True)
    markup = (
        '<div style="display:flex;gap:12px;flex-wrap:wrap;margin:12px 0;font-family:sans-serif;">'
        f'<a href="{safe_webui}" target="_blank" rel="noopener" '
        'style="padding:10px 18px;background:#2563eb;color:#fff;text-decoration:none;'
        'border-radius:8px;font-weight:600;">WebUI Aç (8189)</a>'
        f'<a href="{safe_setup}" target="_blank" rel="noopener" '
        'style="padding:10px 18px;background:#0f766e;color:#fff;text-decoration:none;'
        'border-radius:8px;font-weight:600;">Model Yöneticisi Aç (8192)</a>'
        "</div>"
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
    volume_mount = env.get("POD_VOLUME_MOUNT", "/content/drive/MyDrive/MoodyWebUI")

    defaults = {
        "WEBUI_SETUP_PASSWORDLESS": "1",
        "WEBUI_AUTO_DOWNLOAD": "0",
    }
    for key, value in defaults.items():
        env.setdefault(key, value)

    existing_origins = [
        item.strip().lower()
        for item in env.get("WEBUI_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    ]
    new_origins = [
        item.strip().lower()
        for item in allowed_origins.split(",")
        if item.strip() and item.strip().lower() not in existing_origins
    ]
    combined_origins = ",".join([*existing_origins, *new_origins])

    env.update(
        {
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
            "POD_FLEX_PREFIX": env.get("POD_FLEX_PREFIX", "flex"),
            "GPG_HOME": f"{runtime_root}/gnupg",
            "GPG_PATH": "/usr/bin/gpg",
            "HF_HOME": f"{runtime_root}/hf-cache",
            "XDG_CACHE_HOME": f"{runtime_root}/cache",
            "UV_BIN": str(uv_bin),
            "UV_CACHE_DIR": f"{runtime_root}/uv-cache",
            "WEBUI_ALLOWED_ORIGINS": combined_origins,
        }
    )
    return env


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


def main() -> int:
    if not verify_drive_mounted():
        print(
            "HATA: Google Drive (/content/drive/MyDrive) bağlı değil! "
            "Önce Colab hücresinde `from google.colab import drive; drive.mount('/content/drive')` çalıştırın.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    volume_mount = Path(os.environ.get("POD_VOLUME_MOUNT", "/content/drive/MyDrive/MoodyWebUI"))
    volume_mount.mkdir(parents=True, exist_ok=True)

    ensure_system_packages()
    venv_python, venv_uv = ensure_venv()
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

    setup_models_symlink(runtime_root / "ComfyUI", volume_mount)
    resolve_secrets()

    cloudflared_bin = ensure_cloudflared()
    tunnels: list[subprocess.Popen] = []
    server_proc: subprocess.Popen | None = None
    stop_requested = threading.Event()

    def on_sigterm(_signum: int, _frame: object) -> None:
        stop_requested.set()

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, on_sigterm)

    try:
        print("[colab] Cloudflare tünelleri başlatılıyor...", flush=True)
        tunnel_8189, url_8189 = _start_tunnel(cloudflared_bin, 8189)
        tunnels.append(tunnel_8189)
        tunnel_8192, url_8192 = _start_tunnel(cloudflared_bin, 8192)
        tunnels.append(tunnel_8192)

        host_8189 = (urllib.parse.urlparse(url_8189).hostname or "").lower()
        host_8192 = (urllib.parse.urlparse(url_8192).hostname or "").lower()
        server_env = build_server_env(
            uv_bin=venv_uv,
            allowed_origins=f"{host_8189},{host_8192}",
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
        _display_links(url_8189, url_8192)

        while not stop_requested.is_set():
            if server_proc.poll() is not None:
                print(f"[colab] WebUI sunucusu kapandı (kod: {server_proc.returncode}).", flush=True)
                return int(server_proc.returncode or 0)
            for idx, tunnel in enumerate(tunnels):
                if tunnel.poll() is not None:
                    port = 8189 if idx == 0 else 8192
                    print(f"[colab] Cloudflare tüneli ({port}) kapandı (kod: {tunnel.returncode}).", flush=True)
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
