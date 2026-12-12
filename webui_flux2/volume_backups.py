"""Mounted volume / Google Drive storage for encrypted WebUI system backups."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePath

DEFAULT_PREFIX = "backups"
DEFAULT_LABEL = "Volume"
_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_OBJECT_ID = re.compile(
    r"\d{8}T\d{6}Z_[a-f0-9]{32}_[A-Za-z0-9_-]{1,48}\.wuis\.gpg\Z"
)
_BACKUP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.wuis\.gpg\Z")
_CHUNK_SIZE = 1024 * 1024


class VolumeBackupError(RuntimeError):
    pass


def _volume_label() -> str:
    return (os.environ.get("POD_VOLUME_LABEL") or "").strip() or DEFAULT_LABEL


def _backup_prefix() -> str:
    raw = os.environ.get("POD_BACKUP_PREFIX")
    if raw is None or not raw.strip():
        return DEFAULT_PREFIX
    prefix = raw.strip()
    if not _PREFIX_RE.fullmatch(prefix):
        raise VolumeBackupError("Yedek dizin adı geçersiz.")
    return prefix


def _get_pod_setup():
    mod = sys.modules.get("pod_setup")
    if mod is not None:
        return mod
    import pod_setup
    return pod_setup


def _resolve_backup_dir() -> Path:
    if os.name == "nt":
        raise VolumeBackupError("Mounted volume yedeklemesi Windows ortamında kullanılamaz.")
    prefix = _backup_prefix()
    raw_mount = (os.environ.get("POD_VOLUME_MOUNT") or "/workspace").strip() or "/workspace"
    requested_mount = Path(raw_mount).resolve()
    root = Path("/")
    if requested_mount == root:
        raise VolumeBackupError("Kalıcı volume bağlı değil.")
    try:
        pod_setup = _get_pod_setup()
        mount = Path(pod_setup.validate_mount()).resolve()
    except (RuntimeError, OSError, ImportError, KeyError, AttributeError) as exc:
        raise VolumeBackupError("Kalıcı volume bağlı değil.") from exc
    if mount != requested_mount or mount == root:
        raise VolumeBackupError("Kalıcı volume bağlı değil.")
    if mount.is_symlink():
        raise VolumeBackupError("Volume bağlama noktası sembolik bağlantı olamaz.")
    backup_dir = (mount / prefix).resolve()
    if backup_dir.parent != mount or backup_dir.is_symlink():
        raise VolumeBackupError("Yedek dizin yolu geçersiz.")
    return backup_dir


def status() -> dict[str, object]:
    label = _volume_label()
    try:
        backup_dir = _resolve_backup_dir()
    except VolumeBackupError as exc:
        return {
            "enabled": False,
            "label": label,
            "path": "",
            "error": str(exc),
        }
    return {
        "enabled": True,
        "label": label,
        "path": str(backup_dir),
        "error": "",
    }


def _safe_name(value: object) -> str:
    raw = PurePath(str(value or "yedek").replace("\\", "/")).name
    stem = raw[:-9] if raw.lower().endswith(".wuis.gpg") else raw.rsplit(".", 1)[0]
    ascii_name = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_name).strip("-_")[:48]
    return slug or "yedek"


def _filename_for(name: object) -> str:
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{now}_{uuid.uuid4().hex}_{_safe_name(name)}.wuis.gpg"


def is_backup_id(name: object) -> bool:
    if not isinstance(name, str):
        return False
    if ".." in name or "/" in name or "\\" in name or "\x00" in name:
        return False
    return bool(_BACKUP_ID.fullmatch(name))


def _target_path(backup_dir: Path, backup_id: object) -> Path:
    if not is_backup_id(backup_id):
        raise VolumeBackupError("Yedek kaydı kimliği geçersiz.")
    resolved_dir = backup_dir.resolve()
    target = (resolved_dir / str(backup_id)).resolve()
    if target.parent != resolved_dir or target.is_symlink():
        raise VolumeBackupError("Yedek kaydı yolu geçersiz.")
    return target


def _meta_path(target: Path) -> Path:
    return target.with_name(target.name + ".meta.json")


def _read_meta(target: Path) -> dict[str, object]:
    meta_file = _meta_path(target)
    try:
        if meta_file.is_symlink() or not meta_file.is_file():
            return {}
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _write_meta(target: Path, payload: dict[str, object]) -> None:
    meta_file = _meta_path(target)
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".meta.json", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, meta_file)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _display_name_from_id(backup_id: str) -> str:
    if _OBJECT_ID.fullmatch(backup_id):
        slug = backup_id.split("_", 2)[-1].removesuffix(".wuis.gpg")
    else:
        slug = backup_id.removesuffix(".wuis.gpg")
    return slug.replace("_", " ").replace("-", " ")


def _entry_from_file(path: Path) -> dict[str, object]:
    stat = path.stat()
    meta = _read_meta(path)
    mtime_iso = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
    created_at = str(meta.get("created_at") or mtime_iso)
    raw_name = meta.get("name")
    name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else _display_name_from_id(path.name)
    has_media = meta.get("has_media")
    if not isinstance(has_media, bool):
        has_media = None
    return {
        "id": path.name,
        "name": name,
        "size": int(stat.st_size),
        "modified": mtime_iso,
        "created_at": created_at,
        "has_media": has_media,
    }


def list_backups() -> dict[str, object]:
    backup_dir = _resolve_backup_dir()
    if not backup_dir.exists():
        return {"backups": [], "truncated": False}
    if not backup_dir.is_dir():
        raise VolumeBackupError("Yedek konumu bir dizin değil.")
    items: list[dict[str, object]] = []
    try:
        entries = list(backup_dir.iterdir())
    except OSError as exc:
        raise VolumeBackupError(f"Yedek listesi okunamadı ({type(exc).__name__}).") from exc
    for entry in entries:
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
            continue
        if not is_backup_id(entry.name):
            continue
        try:
            items.append(_entry_from_file(entry))
        except OSError:
            continue
    items.sort(key=lambda item: str(item.get("created_at") or item.get("modified") or ""), reverse=True)
    return {"backups": items, "truncated": False}


def head_backup(backup_id: str) -> dict[str, object]:
    backup_dir = _resolve_backup_dir()
    target = _target_path(backup_dir, backup_id)
    if not target.is_file():
        raise VolumeBackupError("Yedek dosyası bulunamadı.")
    try:
        return _entry_from_file(target)
    except OSError as exc:
        raise VolumeBackupError(f"Yedek bilgisi okunamadı ({type(exc).__name__}).") from exc


def upload_file(local_path: str | os.PathLike[str], filename: str, callback=None, metadata: dict[str, object] | None = None) -> dict[str, object]:
    backup_dir = _resolve_backup_dir()
    source = Path(local_path)
    if not source.is_file():
        raise VolumeBackupError("Yüklenecek yerel yedek dosyası bulunamadı.")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_id = _filename_for(filename)
    dest_path = _target_path(backup_dir, backup_id)
    safe_label = _safe_name(filename)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".wuis.gpg", dir=str(backup_dir))
    tmp_path = Path(tmp_name)
    total = 0
    try:
        with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
            while True:
                chunk = src.read(_CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
                total += len(chunk)
                if callback is not None:
                    callback(len(chunk))
            dst.flush()
            os.fsync(dst.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, dest_path)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        if isinstance(exc, VolumeBackupError):
            raise
        raise VolumeBackupError(f"Yedek volume'a kaydedilemedi ({type(exc).__name__}).") from exc

    created_at = datetime.now(timezone.utc).isoformat()
    meta_payload: dict[str, object] = {
        "id": backup_id,
        "name": safe_label,
        "size": total,
        "created_at": created_at,
    }
    if isinstance(metadata, dict):
        if isinstance(metadata.get("has_media"), bool):
            meta_payload["has_media"] = metadata["has_media"]
        elif isinstance(metadata.get("exclude_media"), bool):
            meta_payload["has_media"] = not metadata["exclude_media"]
        if isinstance(metadata.get("name"), str) and metadata["name"].strip():
            meta_payload["name"] = metadata["name"].strip()[:80]
    try:
        _write_meta(dest_path, meta_payload)
    except OSError:
        # Sidecar metadata is helpful but non-fatal once the encrypted archive is safely in place.
        pass
    return {
        "id": backup_id,
        "name": str(meta_payload["name"]),
        "size": total,
        "path": str(dest_path),
    }


def download_file(backup_id: str, dest_path: str | os.PathLike[str], callback=None) -> int:
    backup_dir = _resolve_backup_dir()
    target = _target_path(backup_dir, backup_id)
    if not target.is_file():
        raise VolumeBackupError("Yedek dosyası bulunamadı.")
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with target.open("rb") as src, dest.open("wb") as dst:
            while True:
                chunk = src.read(_CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
                total += len(chunk)
                if callback is not None:
                    callback(len(chunk))
            dst.flush()
            os.fsync(dst.fileno())
    except OSError as exc:
        raise VolumeBackupError(f"Yedek okunamadı ({type(exc).__name__}).") from exc
    return total


def get_object(backup_id: str) -> dict[str, object]:
    backup_dir = _resolve_backup_dir()
    target = _target_path(backup_dir, backup_id)
    if not target.is_file():
        raise VolumeBackupError("Yedek dosyası bulunamadı.")
    try:
        size = target.stat().st_size
        stream = target.open("rb")
    except OSError as exc:
        raise VolumeBackupError(f"Yedek açılamadı ({type(exc).__name__}).") from exc
    return {"ContentLength": int(size), "Body": stream}


def delete_backup(backup_id: str) -> None:
    backup_dir = _resolve_backup_dir()
    target = _target_path(backup_dir, backup_id)
    if not target.is_file():
        raise VolumeBackupError("Yedek dosyası bulunamadı.")
    try:
        target.unlink()
    except OSError as exc:
        raise VolumeBackupError(f"Yedek silinemedi ({type(exc).__name__}).") from exc
    try:
        _meta_path(target).unlink(missing_ok=True)
    except OSError:
        pass
