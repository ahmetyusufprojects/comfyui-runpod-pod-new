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
from pathlib import Path, PurePath, PurePosixPath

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


def _resolve_active_mount() -> Path:
    if os.name == "nt":
        raise VolumeBackupError("Mounted volume yedeklemesi Windows ortamında kullanılamaz.")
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
    return mount


def _resolve_backup_dir() -> Path:
    prefix = _backup_prefix()
    mount = _resolve_active_mount()
    backup_dir = (mount / prefix).resolve()
    if backup_dir.parent != mount or backup_dir.is_symlink():
        raise VolumeBackupError("Yedek dizin yolu geçersiz.")
    return backup_dir


def _resolve_drive_scan_root() -> tuple[Path, Path]:
    if os.name == "nt":
        raise VolumeBackupError("Google Drive taraması Windows ortamında kullanılamaz.")
    raw_scan = (os.environ.get("POD_DRIVE_SCAN_ROOT") or "").strip()
    if not raw_scan:
        raise VolumeBackupError("Google Drive tarama kökü yapılandırılmamış.")
    active_mount = _resolve_active_mount()
    scan_candidate = Path(raw_scan)
    if scan_candidate.is_symlink():
        raise VolumeBackupError("Google Drive tarama kökü sembolik bağlantı olamaz.")
    scan_root = scan_candidate.resolve()
    root = Path("/")
    if scan_root == root or not scan_root.is_dir():
        raise VolumeBackupError("Google Drive tarama kökü erişilebilir değil.")
    if not (
        scan_root == active_mount
        or scan_root.is_relative_to(active_mount)
        or active_mount.is_relative_to(scan_root)
    ):
        raise VolumeBackupError("Google Drive tarama kökü etkin bağlama noktasıyla uyumlu değil.")
    try:
        if os.stat(scan_root).st_dev != os.stat(active_mount).st_dev:
            raise VolumeBackupError("Google Drive tarama kökü etkin Drive bağlaması üzerinde olmalı.")
    except OSError as exc:
        raise VolumeBackupError("Google Drive tarama kökü doğrulanamadı.") from exc
    try:
        mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        active_mps: list[Path] = []
        for line in mounts:
            parts = line.split()
            if len(parts) < 5:
                continue
            mp = Path(parts[4].replace("\\040", " ")).resolve()
            if mp != root and (active_mount == mp or active_mount.is_relative_to(mp)):
                active_mps.append(mp)
        if active_mps and not any(scan_root == mp or scan_root.is_relative_to(mp) for mp in active_mps):
            raise VolumeBackupError("Google Drive tarama kökü aktif Drive bağlama noktasının dışında.")
    except OSError:
        pass
    return scan_root, active_mount


def drive_scan_status() -> dict[str, object]:
    label = _volume_label()
    try:
        scan_root, _ = _resolve_drive_scan_root()
    except VolumeBackupError as exc:
        return {
            "enabled": False,
            "root_label": label,
            "error": str(exc),
        }
    root_label = f"{label} ({scan_root.name})" if scan_root.name else label
    return {
        "enabled": True,
        "root_label": root_label,
        "error": "",
    }


def _drive_skip_paths(active_mount: Path) -> set[Path]:
    skip: set[Path] = set()
    for name in ("models", ".cache", "system-cache"):
        skip.add((active_mount / name).resolve())
    try:
        skip.add((active_mount / _backup_prefix()).resolve())
    except VolumeBackupError:
        pass
    flex_prefix = (os.environ.get("POD_FLEX_PREFIX") or "flex").strip()
    if flex_prefix and _PREFIX_RE.fullmatch(flex_prefix):
        skip.add((active_mount / flex_prefix).resolve())
    return skip


def scan_drive_backups(max_depth: int = 4, max_results: int = 50) -> dict[str, object]:
    """Safely scan POD_DRIVE_SCAN_ROOT for existing .wuis.gpg system backup files."""
    scan_root, active_mount = _resolve_drive_scan_root()
    skip_paths = _drive_skip_paths(active_mount)
    depth_limit = max(0, min(10, int(max_depth)))
    result_limit = max(1, min(200, int(max_results)))

    files: list[dict[str, object]] = []
    vault_files: list[dict[str, object]] = []
    truncated = False
    queue: list[tuple[Path, int]] = [(scan_root, 0)]

    while queue and not truncated:
        current, depth = queue.pop(0)
        if current.is_symlink():
            continue
        try:
            resolved_dir = current.resolve()
        except OSError:
            continue
        if not resolved_dir.is_relative_to(scan_root) or resolved_dir in skip_paths:
            continue
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth < depth_limit:
                        child = Path(entry.path)
                        child_resolved = child.resolve()
                        if child_resolved.is_relative_to(scan_root) and child_resolved not in skip_paths:
                            queue.append((child, depth + 1))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                lower_name = entry.name.lower()
                if not (lower_name.endswith(".wuis.gpg") or lower_name.endswith(".wui.gpg")):
                    continue
                entry_path = Path(entry.path)
                resolved_file = entry_path.resolve()
                if not resolved_file.is_relative_to(scan_root):
                    continue
                stat = entry.stat(follow_symlinks=False)
                if stat.st_size <= 0:
                    continue
                rel_path = entry_path.relative_to(scan_root).as_posix()
                record = {
                    "rel_path": rel_path,
                    "name": entry.name,
                    "size": int(stat.st_size),
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                    "kind": "system" if lower_name.endswith(".wuis.gpg") else "vault",
                }
                if lower_name.endswith(".wuis.gpg"):
                    files.append(record)
                    if len(files) >= result_limit:
                        truncated = True
                        break
                elif len(vault_files) < result_limit:
                    vault_files.append(record)
            except OSError:
                continue

    files.sort(key=lambda item: str(item.get("modified_at") or ""), reverse=True)
    vault_files.sort(key=lambda item: str(item.get("modified_at") or ""), reverse=True)
    return {
        "files": files,
        "vault_files": vault_files,
        "truncated": truncated,
    }


def resolve_drive_file(rel_path: object) -> Path:
    """Safely resolve a relative .wuis.gpg path under POD_DRIVE_SCAN_ROOT."""
    scan_root, _ = _resolve_drive_scan_root()
    if not isinstance(rel_path, str):
        raise VolumeBackupError("Drive dosya yolu geçersiz.")
    cleaned = rel_path.strip()
    if not cleaned or "\x00" in cleaned or "\\" in cleaned or cleaned.startswith("/"):
        raise VolumeBackupError("Drive dosya yolu geçersiz.")
    pure = PurePosixPath(cleaned)
    if pure.is_absolute():
        raise VolumeBackupError("Drive dosya yolu göreli olmalıdır.")
    parts = pure.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise VolumeBackupError("Drive dosya yolu geçersiz.")
    lower = cleaned.lower()
    if lower.endswith(".wui.gpg"):
        raise VolumeBackupError(
            "Tek kullanıcı kasası (.wui.gpg) buradan tam sistem olarak geri yüklenemez; "
            "WebUI içindeki kasa ekranından içe aktarabilirsiniz."
        )
    if not lower.endswith(".wuis.gpg"):
        raise VolumeBackupError("Yalnızca .wuis.gpg uzantılı sistem yedek dosyaları geri yüklenebilir.")

    current = scan_root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise VolumeBackupError("Sembolik bağlantı içeren Drive yoluna izin verilmez.")
    try:
        resolved = current.resolve()
    except OSError as exc:
        raise VolumeBackupError("Drive dosya yolu çözümlenemedi.") from exc
    if resolved == scan_root or not resolved.is_relative_to(scan_root):
        raise VolumeBackupError("Drive dosya yolu izin verilen kökün dışında.")
    if not resolved.is_file():
        raise VolumeBackupError("Seçilen yedek dosyası Google Drive üzerinde bulunamadı.")
    return resolved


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
