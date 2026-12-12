"""Fast sequential Google Drive snapshots for Colab runtime layers.

Stores and restores compressed runtime layers under ``COLAB_SYSTEM_CACHE_DIR``
(e.g. ``/content/drive/MyDrive/MoodyWebUI/system-cache``) using atomic writes so
interrupted Colab sessions never corrupt cached archives.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable

try:
    from pod_setup_modules.http_priority import wait_for_http_idle
except ImportError:
    from .http_priority import wait_for_http_idle

ENV_SYSTEM_CACHE_DIR = "COLAB_SYSTEM_CACHE_DIR"

WEBUI_VENV_LAYER = "webui-venv"
COMFY_RUNTIME_LAYER = "comfy-runtime"
LLAMA_RUNTIME_LAYER = "llama-runtime"


_IONICE_PREFIX_CACHE: dict[str, list[str]] = {}


def _select_ionice_prefix(ionice_bin: str) -> list[str]:
    cached = _IONICE_PREFIX_CACHE.get(ionice_bin)
    if cached is not None:
        return list(cached)
    if not Path(ionice_bin).is_file():
        return [ionice_bin, "-c", "3"]
    for args in (["-c", "3"], ["-c", "2", "-n", "7"]):
        try:
            proc = subprocess.run(
                [ionice_bin, *args, "true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0:
                selected = [ionice_bin, *args]
                _IONICE_PREFIX_CACHE[ionice_bin] = selected
                return list(selected)
        except (OSError, subprocess.SubprocessError):
            break
    _IONICE_PREFIX_CACHE[ionice_bin] = []
    return []


def _low_priority_cmd(cmd: list[str]) -> list[str]:
    """Prefix heavy archive commands with idle I/O and low CPU priority on POSIX."""
    if os.name == "nt":
        return list(cmd)
    prefix: list[str] = []
    ionice_bin = shutil.which("ionice")
    if ionice_bin:
        prefix.extend(_select_ionice_prefix(ionice_bin))
    nice_bin = shutil.which("nice")
    if nice_bin:
        prefix.extend([nice_bin, "-n", "15"])
    return prefix + list(cmd)


def get_cache_dir(environ: dict[str, str] | None = None) -> Path | None:
    """Return the configured Drive system-cache path, or None outside Colab."""
    if os.name == "nt":
        return None
    env = environ if environ is not None else os.environ
    raw = (env.get(ENV_SYSTEM_CACHE_DIR) or "").strip()
    if not raw:
        return None
    return Path(raw)


def _has_zstd() -> bool:
    return shutil.which("zstd") is not None


def _archive_candidates(cache_dir: Path, layer: str) -> tuple[Path, Path]:
    return cache_dir / f"{layer}.tar.zst", cache_dir / f"{layer}.tar.gz"


def _meta_path(archive_path: Path) -> Path:
    return archive_path.with_name(archive_path.name + ".meta.json")


def _read_meta(archive_path: Path) -> dict[str, object]:
    meta_file = _meta_path(archive_path)
    try:
        if meta_file.is_symlink() or not meta_file.is_file():
            return {}
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _write_meta(archive_path: Path, payload: dict[str, object]) -> None:
    meta_file = _meta_path(archive_path)
    meta_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{meta_file.name}.", suffix=".tmp", dir=str(meta_file.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, meta_file)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _select_save_target(cache_dir: Path, layer: str) -> tuple[Path, bool]:
    zst_path, gz_path = _archive_candidates(cache_dir, layer)
    if _has_zstd():
        return zst_path, True
    return gz_path, False


def _select_restore_source(cache_dir: Path, layer: str) -> tuple[Path | None, bool]:
    zst_path, gz_path = _archive_candidates(cache_dir, layer)
    if zst_path.is_file() and _has_zstd():
        return zst_path, True
    if gz_path.is_file():
        return gz_path, False
    return None, False


def _create_tar_archive(
    archive_path: Path,
    *,
    sources: list[tuple[Path, list[str], list[str]]],
    use_zstd: bool,
) -> None:
    """Create a compressed tar archive atomically via a temporary file on Drive."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{archive_path.name}.", suffix=".tmp", dir=str(archive_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    cmd = ["tar", "--zstd" if use_zstd else "-z", "-cf", str(tmp_path)]
    for workdir, excludes, members in sources:
        cmd.extend(["-C", str(workdir)])
        for pattern in excludes:
            cmd.append(f"--exclude={pattern}")
        cmd.extend(members)
    try:
        wait_for_http_idle()
        subprocess.run(
            _low_priority_cmd(cmd),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.replace(tmp_path, archive_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _extract_tar_archive(archive_path: Path, *, dest_dir: Path, use_zstd: bool) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["tar", "--zstd" if use_zstd else "-z", "-xf", str(archive_path), "-C", str(dest_dir)]
    subprocess.run(
        _low_priority_cmd(cmd),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def compute_venv_stamp(packages: Iterable[str], python_version: str) -> str:
    """Compute a deterministic stamp for the WebUI venv layer."""
    pkg_list = list(packages)
    raw = f"{python_version}\n{os.uname().machine}\n" + "\n".join(pkg_list)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def read_pod_setup_versions(pod_setup_path: Path) -> tuple[str | None, str | None]:
    """Read COMFY_REF and LLAMA_TAG from pod_setup.py without importing it."""
    try:
        text = pod_setup_path.read_text(encoding="utf-8")
    except OSError:
        return None, None
    comfy_match = re.search(r'^COMFY_REF\s*=\s*["\']([^"\']+)["\']', text, re.M)
    llama_match = re.search(r'^LLAMA_TAG\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return (
        comfy_match.group(1) if comfy_match else None,
        llama_match.group(1) if llama_match else None,
    )


def save_webui_venv(
    cache_dir: Path,
    *,
    venv_dir: Path,
    packages: Iterable[str],
    python_version: str,
) -> Path:
    """Snapshot /opt/webui-venv into Drive system-cache atomically."""
    if not (venv_dir / "bin" / "python").is_file():
        raise FileNotFoundError(f"WebUI venv bulunamadı: {venv_dir}")
    pkg_list = list(packages)
    stamp = compute_venv_stamp(pkg_list, python_version)
    archive_path, use_zstd = _select_save_target(cache_dir, WEBUI_VENV_LAYER)
    _create_tar_archive(
        archive_path,
        sources=[(venv_dir, [], ["."])],
        use_zstd=use_zstd,
    )
    _write_meta(
        archive_path,
        {
            "layer": WEBUI_VENV_LAYER,
            "stamp": stamp,
            "python_version": python_version,
            "arch": os.uname().machine,
            "packages_hash": hashlib.sha256("\n".join(pkg_list).encode("utf-8")).hexdigest()[:16],
        },
    )
    return archive_path


def restore_webui_venv(
    cache_dir: Path,
    *,
    venv_dir: Path,
    packages: Iterable[str],
    python_version: str,
    expected_packages_stamp: str,
) -> bool:
    """Restore /opt/webui-venv from Drive cache if stamp matches. Return True if ready."""
    archive_path, use_zstd = _select_restore_source(cache_dir, WEBUI_VENV_LAYER)
    if archive_path is None:
        return False
    expected_stamp = compute_venv_stamp(packages, python_version)
    meta = _read_meta(archive_path)
    if meta.get("stamp") != expected_stamp:
        return False

    staging = venv_dir.parent / f".{venv_dir.name}.restore-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    try:
        _extract_tar_archive(archive_path, dest_dir=staging, use_zstd=use_zstd)
        python_bin = staging / "bin" / "python"
        uv_bin = staging / "bin" / "uv"
        stamp_file = staging / ".webui-packages-stamp"
        if python_bin.is_symlink() and not python_bin.exists():
            if uv_bin.is_file():
                subprocess.run(
                    [str(uv_bin), "python", "install", python_version],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
        if not (
            python_bin.is_file()
            and uv_bin.is_file()
            and stamp_file.is_file()
            and stamp_file.read_text(encoding="utf-8").strip() == expected_packages_stamp
        ):
            shutil.rmtree(staging, ignore_errors=True)
            return False
        if venv_dir.exists() or venv_dir.is_symlink():
            shutil.rmtree(venv_dir, ignore_errors=True)
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(venv_dir)
        return True
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(staging, ignore_errors=True)
        return False


def has_comfy_runtime(cache_dir: Path, *, expected_ref: str | None = None) -> bool:
    archive_path, _ = _select_restore_source(cache_dir, COMFY_RUNTIME_LAYER)
    if archive_path is None:
        return False
    if expected_ref:
        meta = _read_meta(archive_path)
        if meta.get("comfy_ref") and meta.get("comfy_ref") != expected_ref:
            return False
    return True


def save_comfy_runtime(
    cache_dir: Path,
    *,
    comfy_root: Path,
    runtime_root: Path,
    comfy_ref: str | None = None,
) -> Path:
    """Snapshot ComfyUI (excluding models/) and comfy-venv to Drive atomically."""
    if not (comfy_root / ".pod-ready").is_file():
        raise FileNotFoundError(f"ComfyUI kurulu değil: {comfy_root}")
    comfy_venv = runtime_root / "comfy-venv"
    sources: list[tuple[Path, list[str], list[str]]] = [
        (
            comfy_root.parent,
            [
                f"{comfy_root.name}/models",
                f"{comfy_root.name}/models/*",
                f"./{comfy_root.name}/models",
                f"./{comfy_root.name}/models/*",
            ],
            [comfy_root.name],
        )
    ]
    if comfy_venv.is_dir():
        sources.append((runtime_root, [], ["comfy-venv"]))

    resolved_ref = comfy_ref or (comfy_root / ".pod-ready").read_text(encoding="utf-8").strip()
    archive_path, use_zstd = _select_save_target(cache_dir, COMFY_RUNTIME_LAYER)
    _create_tar_archive(archive_path, sources=sources, use_zstd=use_zstd)
    _write_meta(
        archive_path,
        {
            "layer": COMFY_RUNTIME_LAYER,
            "comfy_ref": resolved_ref,
            "comfy_dir_name": comfy_root.name,
            "has_comfy_venv": comfy_venv.is_dir(),
            "arch": os.uname().machine,
        },
    )
    return archive_path


def restore_comfy_runtime(
    cache_dir: Path,
    *,
    comfy_root: Path,
    runtime_root: Path,
    expected_ref: str | None = None,
) -> bool:
    """Restore ComfyUI + comfy-venv from Drive cache if local runtime is missing."""
    local_ready = comfy_root / ".pod-ready"
    local_venv_py = runtime_root / "comfy-venv" / "bin" / "python"
    if local_ready.is_file() and local_venv_py.exists():
        if not expected_ref or local_ready.read_text(encoding="utf-8").strip() == expected_ref:
            return False

    archive_path, use_zstd = _select_restore_source(cache_dir, COMFY_RUNTIME_LAYER)
    if archive_path is None:
        return False
    meta = _read_meta(archive_path)
    if expected_ref and meta.get("comfy_ref") and meta.get("comfy_ref") != expected_ref:
        return False

    comfy_dir_name = str(meta.get("comfy_dir_name") or comfy_root.name)
    staging = runtime_root / f".restore-comfy-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    try:
        _extract_tar_archive(archive_path, dest_dir=staging, use_zstd=use_zstd)
        staged_comfy = staging / comfy_dir_name
        if not staged_comfy.is_dir():
            staged_comfy = staging / "ComfyUI"
        if not (staged_comfy / ".pod-ready").is_file():
            shutil.rmtree(staging, ignore_errors=True)
            return False

        # Never overwrite an existing Drive models symlink or local models dir inside comfy_root.
        models_target = None
        existing_models = comfy_root / "models"
        if existing_models.is_symlink():
            models_target = os.readlink(existing_models)
        elif existing_models.exists():
            # Preserve any local directory if Drive symlink hasn't been created yet.
            preserved_models = runtime_root / f".preserved-models-{os.getpid()}"
            if preserved_models.exists():
                shutil.rmtree(preserved_models, ignore_errors=True)
            existing_models.rename(preserved_models)
            models_target = str(preserved_models)

        if comfy_root.exists() or comfy_root.is_symlink():
            shutil.rmtree(comfy_root, ignore_errors=True)
        comfy_root.parent.mkdir(parents=True, exist_ok=True)
        staged_comfy.rename(comfy_root)

        staged_models = comfy_root / "models"
        if staged_models.is_symlink():
            staged_models.unlink()
        elif staged_models.is_dir():
            shutil.rmtree(staged_models, ignore_errors=True)

        if models_target is not None:
            preserved_path = Path(models_target)
            if preserved_path.name.startswith(".preserved-models-") and preserved_path.parent == runtime_root:
                preserved_path.rename(comfy_root / "models")
            else:
                (comfy_root / "models").symlink_to(models_target)

        staged_venv = staging / "comfy-venv"
        if staged_venv.is_dir():
            target_venv = runtime_root / "comfy-venv"
            if target_venv.exists() or target_venv.is_symlink():
                shutil.rmtree(target_venv, ignore_errors=True)
            runtime_root.mkdir(parents=True, exist_ok=True)
            staged_venv.rename(target_venv)

        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def has_llama_runtime(cache_dir: Path, *, expected_tag: str | None = None) -> bool:
    archive_path, _ = _select_restore_source(cache_dir, LLAMA_RUNTIME_LAYER)
    if archive_path is None:
        return False
    if expected_tag:
        meta = _read_meta(archive_path)
        if meta.get("llama_tag") and meta.get("llama_tag") != expected_tag:
            return False
    return True


def save_llama_runtime(
    cache_dir: Path,
    *,
    runtime_root: Path,
    llama_server_path: Path,
    llama_tag: str | None = None,
) -> Path:
    """Snapshot installed llama-server directory + wrapper script to Drive atomically."""
    llama_dir = runtime_root / "llama"
    marker = llama_dir / ".pod-ready"
    if not marker.is_file():
        raise FileNotFoundError(f"llama-server kurulu değil: {llama_dir}")

    members = ["llama"]
    if llama_server_path.is_file() and llama_server_path.is_relative_to(runtime_root):
        members.append(llama_server_path.relative_to(runtime_root).as_posix())

    resolved_tag = llama_tag or marker.read_text(encoding="ascii").strip()
    archive_path, use_zstd = _select_save_target(cache_dir, LLAMA_RUNTIME_LAYER)
    _create_tar_archive(
        archive_path,
        sources=[(runtime_root, [], members)],
        use_zstd=use_zstd,
    )
    _write_meta(
        archive_path,
        {
            "layer": LLAMA_RUNTIME_LAYER,
            "llama_tag": resolved_tag,
            "arch": os.uname().machine,
        },
    )
    return archive_path


def _ensure_llama_wrapper(llama_dir: Path, target: Path) -> bool:
    binary = next(llama_dir.rglob("llama-server"), None)
    runtime = next(llama_dir.rglob("libcudart.so.12"), None)
    if binary is None:
        return False
    lib_dirs = [str(binary.parent)]
    if runtime is not None and str(runtime.parent) not in lib_dirs:
        lib_dirs.append(str(runtime.parent))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    target.write_text(
        f'#!/bin/sh\nexport LD_LIBRARY_PATH="{":".join(lib_dirs)}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        f'exec "{binary}" "$@"\n',
        encoding="utf-8",
    )
    target.chmod(0o755)
    return True


def restore_llama_runtime(
    cache_dir: Path,
    *,
    runtime_root: Path,
    llama_server_path: Path,
    expected_tag: str | None = None,
) -> bool:
    """Restore llama-server + CUDA libs from Drive cache if missing locally."""
    local_marker = runtime_root / "llama" / ".pod-ready"
    if local_marker.is_file() and llama_server_path.is_file():
        if not expected_tag or local_marker.read_text(encoding="ascii").strip() == expected_tag:
            return False

    archive_path, use_zstd = _select_restore_source(cache_dir, LLAMA_RUNTIME_LAYER)
    if archive_path is None:
        return False
    meta = _read_meta(archive_path)
    if expected_tag and meta.get("llama_tag") and meta.get("llama_tag") != expected_tag:
        return False

    staging = runtime_root / f".restore-llama-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    try:
        _extract_tar_archive(archive_path, dest_dir=staging, use_zstd=use_zstd)
        staged_llama = staging / "llama"
        if not (staged_llama / ".pod-ready").is_file():
            shutil.rmtree(staging, ignore_errors=True)
            return False

        target_llama = runtime_root / "llama"
        if target_llama.exists() or target_llama.is_symlink():
            shutil.rmtree(target_llama, ignore_errors=True)
        runtime_root.mkdir(parents=True, exist_ok=True)
        staged_llama.rename(target_llama)

        staged_bin = staging / "bin" / "llama-server"
        if staged_bin.is_file() and str(target_llama) in staged_bin.read_text(encoding="utf-8", errors="ignore"):
            llama_server_path.parent.mkdir(parents=True, exist_ok=True)
            llama_server_path.unlink(missing_ok=True)
            staged_bin.rename(llama_server_path)
            llama_server_path.chmod(0o755)
        else:
            _ensure_llama_wrapper(target_llama, llama_server_path)
        return llama_server_path.is_file()
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        shutil.rmtree(staging, ignore_errors=True)
