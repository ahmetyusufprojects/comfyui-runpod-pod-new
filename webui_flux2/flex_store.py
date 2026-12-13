"""Store encrypted, versioned snapshots on RunPod Flex object storage.

The archive is assembled only on the container disk. The network volume receives
only an authenticated GPG-encrypted ``.tar.gpg`` object. The encryption key is
provided by the deployment as ``POD_FLEX_ENCRYPTION_KEY`` and is never written
to disk or included in a subprocess command line.
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePath
from types import SimpleNamespace

_OBJECT = re.compile(r"\d{19}-[a-f0-9]{64}\.tar\.gpg")
_LEGACY_OBJECT = re.compile(r"\d{19}-[a-f0-9]{64}\.tar")
_LEGACY_SETTINGS = re.compile(
    r"system-settings(?:-\d{19}-[a-f0-9]{16}-[a-f0-9]{64})?\.json")
_VAULT = re.compile(r"[a-z0-9][a-z0-9_-]{1,31}(?:\.onceki)?\.tar\.gpg|[a-z0-9][a-z0-9_-]{1,31}\.sure")
_ACCOUNTS = "kullanicilar.json"
_SETTINGS = "system-settings.json"
_GPG_TIMEOUT_SECONDS = 60 * 30


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class FlexStore:
    def __init__(self, root, snapshots, encryption_key=None, gpg_path=None, gpg_home=None):
        self.root = Path(root)
        self.snapshots = Path(snapshots)
        self._encryption_key = (encryption_key if encryption_key is not None else
                                os.environ.get("POD_FLEX_ENCRYPTION_KEY", ""))
        if not isinstance(self._encryption_key, str) or not self._encryption_key.strip():
            raise RuntimeError("Flex yedeği için POD_FLEX_ENCRYPTION_KEY secret'ı gerekli.")
        if "\n" in self._encryption_key or "\r" in self._encryption_key:
            raise RuntimeError("POD_FLEX_ENCRYPTION_KEY tek satır olmalı.")
        self.gpg_path = gpg_path or os.environ.get("GPG_PATH") or shutil.which("gpg")
        if not self.gpg_path:
            raise RuntimeError("Şifreli Flex yedeği için GPG kurulu olmalı.")
        self.gpg_home = gpg_home or os.environ.get("GPG_HOME")
        self.lock = threading.RLock()

    def _objects(self):
        try:
            return sorted((p for p in self.snapshots.iterdir()
                           if _OBJECT.fullmatch(p.name) and p.is_file()
                           and not p.is_symlink()), reverse=True)
        except FileNotFoundError:
            return []

    def _legacy_files(self):
        try:
            return sorted((p for p in self.snapshots.iterdir()
                           if p.is_file() and not p.is_symlink()
                           and (_LEGACY_OBJECT.fullmatch(p.name)
                                or _LEGACY_SETTINGS.fullmatch(p.name))))
        except FileNotFoundError:
            return []

    def _vaults(self):
        return sorted(p for p in (self.root / "kasalar").glob("*")
                      if _VAULT.fullmatch(p.name) and p.is_file() and not p.is_symlink())

    def _run_gpg(self, args, output_path):
        command = [self.gpg_path, "--batch", "--yes", "--no-tty",
                   "--pinentry-mode", "loopback", "--passphrase-fd", "0"]
        if self.gpg_home:
            Path(self.gpg_home).mkdir(mode=0o700, parents=True, exist_ok=True)
            command.extend(("--homedir", str(self.gpg_home)))
        command.extend(args)
        try:
            result = subprocess.run(
                command, input=self._encryption_key.encode("utf-8") + b"\n",
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                timeout=_GPG_TIMEOUT_SECONDS, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            output_path.unlink(missing_ok=True)
            raise RuntimeError("Flex yedeği GPG ile işlenemedi.") from exc
        if result.returncode != 0 or not output_path.is_file():
            output_path.unlink(missing_ok=True)
            raise RuntimeError("Flex yedeği GPG ile doğrulanamadı.")

    def _encrypt(self, source, destination):
        self._run_gpg(["--symmetric", "--cipher-algo", "AES256",
                       "--compress-algo", "none", "--output", str(destination),
                       str(source)], destination)

    def _decrypt(self, source, destination):
        self._run_gpg(["--decrypt", "--output", str(destination), str(source)],
                      destination)

    @staticmethod
    def _archive_digest(name):
        return name.removesuffix(".tar.gpg").rsplit("-", 1)[-1]

    def _snapshot_matches(self, path, digest, encrypted_tmp, archive_tmp):
        try:
            shutil.copyfile(path, encrypted_tmp)
            self._decrypt(encrypted_tmp, archive_tmp)
            return _digest(archive_tmp) == digest
        except (OSError, RuntimeError):
            return False
        finally:
            encrypted_tmp.unlink(missing_ok=True)
            archive_tmp.unlink(missing_ok=True)

    def _encrypt_and_verify(self, source, destination):
        encrypted = self.root / ".flex-migration.gpg"
        decrypted = self.root / ".flex-migration.tmp"
        source_digest = _digest(source)
        destination_created = False
        try:
            if destination.is_symlink():
                raise RuntimeError("Flex geçiş hedefi sembolik bağlantı olamaz.")
            if destination.is_file():
                try:
                    self._decrypt(destination, decrypted)
                    if _digest(decrypted) == source_digest:
                        return True
                except RuntimeError:
                    pass
                # The validated plaintext source is still present. Replacing a
                # partial/stale encrypted copy makes an interrupted migration
                # retryable without deleting the only complete copy.
                destination.unlink()
            self._encrypt(source, encrypted)
            self._decrypt(encrypted, decrypted)
            if _digest(decrypted) != source_digest:
                raise RuntimeError("Şifrelenmiş Flex dosyası doğrulanamadı.")
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(encrypted, destination)
            destination_created = True
            self._decrypt(destination, decrypted)
            if _digest(decrypted) != source_digest:
                raise RuntimeError("Volume üzerindeki Flex dosyası doğrulanamadı.")
            return True
        except Exception:
            if destination_created:
                # The plaintext source remains in place, so an incomplete
                # migration can be safely retried on the next startup.
                destination.unlink(missing_ok=True)
            raise
        finally:
            encrypted.unlink(missing_ok=True)
            decrypted.unlink(missing_ok=True)

    def migrate_legacy(self):
        """Encrypt known plaintext snapshots/settings before using the volume.

        Each source is removed only after an encrypted copy has been decrypted
        and its SHA-256 verified. Unrecognized files are left untouched.
        """
        with self.lock:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
            for source in self._legacy_files():
                digest = _digest(source)
                if _LEGACY_OBJECT.fullmatch(source.name):
                    expected = source.name.removesuffix(".tar").rsplit("-", 1)[-1]
                    if digest != expected:
                        raise RuntimeError(
                            "Eski Flex snapshot özeti uyuşmuyor; düz kaynak korunarak başlangıç durduruldu.")
                    destination = (self.snapshots /
                                   f"{source.name.removesuffix('.tar')}.tar.gpg")
                else:
                    match = re.fullmatch(
                        r"system-settings-\d{19}-[a-f0-9]{16}-([a-f0-9]{64})\.json",
                        source.name)
                    if match and digest != match.group(1):
                        raise RuntimeError(
                            "Eski Flex ayar özeti uyuşmuyor; düz kaynak korunarak başlangıç durduruldu.")
                    destination = self.snapshots / (source.name + ".gpg")
                self._encrypt_and_verify(source, destination)
                source.unlink()

    def _restore_encrypted_legacy_settings(self):
        try:
            files = [p for p in self.snapshots.iterdir()
                     if p.is_file() and not p.is_symlink()
                     and p.name.endswith(".json.gpg")
                     and _LEGACY_SETTINGS.fullmatch(p.name[:-4])]
        except FileNotFoundError:
            return False
        if not files:
            return False

        def sort_key(path):
            match = re.fullmatch(
                r"system-settings-(\d{19})-[a-f0-9]{16}-[a-f0-9]{64}\.json\.gpg",
                path.name)
            return (match.group(1) if match else "0", path.name)

        encrypted = self.root / ".flex-settings-restore.gpg"
        candidate = self.root / ".flex-settings-restore.json"
        try:
            for path in sorted(files, key=sort_key, reverse=True):
                try:
                    shutil.copyfile(path, encrypted)
                    self._decrypt(encrypted, candidate)
                    payload = candidate.read_bytes()
                    if _LEGACY_SETTINGS.fullmatch(path.name[:-4]):
                        match = re.fullmatch(
                            r"system-settings-(\d{19})-([a-f0-9]{16})-([a-f0-9]{64})\.json\.gpg",
                            path.name)
                        if match and hashlib.sha256(payload).hexdigest() != match.group(3):
                            continue
                    value = json.loads(payload.decode("utf-8"))
                    if not isinstance(value, dict) or value.get("schema") != 1:
                        continue
                    if self._write_settings(payload):
                        return True
                except (OSError, RuntimeError, ValueError, UnicodeDecodeError):
                    continue
            raise RuntimeError(
                "Şifreli eski genel ayarlar açılamadı; kayıtlar korunarak başlangıç durduruldu.")
        finally:
            encrypted.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)
            (self.root / ".flex-settings-staged.json").unlink(missing_ok=True)

    def _write_settings(self, payload):
        value = json.loads(payload.decode("utf-8"))
        if not isinstance(value, dict) or value.get("schema") != 1:
            return False
        temporary = self.root / ".flex-settings-staged.json"
        destination = self.root / _SETTINGS
        try:
            temporary.write_bytes(payload)
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return True

    def restore_settings(self):
        """Restore only universal settings without replacing a local account."""
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        objects = self._objects()
        encrypted = self.root / ".flex-settings-snapshot.gpg"
        candidate = self.root / ".flex-settings-snapshot.tar"
        valid_snapshot = False
        try:
            for obj in objects:
                try:
                    shutil.copyfile(obj, encrypted)
                    self._decrypt(encrypted, candidate)
                    if _digest(candidate) != self._archive_digest(obj.name):
                        continue
                    valid_snapshot = True
                    with tarfile.open(candidate, "r") as archive:
                        try:
                            member = archive.getmember(_SETTINGS)
                        except KeyError:
                            continue
                        if not member.isfile():
                            continue
                        stream = archive.extractfile(member)
                        if stream is None:
                            continue
                        with stream:
                            if self._write_settings(stream.read()):
                                return True
                except (OSError, RuntimeError, tarfile.TarError, ValueError):
                    continue
            if objects and not valid_snapshot:
                raise RuntimeError(
                    "Şifreli Flex ayar kopyaları açılamadı; kayıtlar korunarak başlangıç durduruldu.")
            return self._restore_encrypted_legacy_settings()
        finally:
            encrypted.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)

    def restore(self):
        self.snapshots.mkdir(parents=True, exist_ok=True)
        objects = self._objects()
        if not objects:
            self._restore_encrypted_legacy_settings()
            return
        encrypted = self.root / ".flex-restore.tar.gpg"
        candidate = self.root / ".flex-restore.tar"
        staging = self.root / ".flex-restore-staging"
        try:
            valid = None
            restored_names = set()
            for obj in objects:
                try:
                    shutil.copyfile(obj, encrypted)
                    self._decrypt(encrypted, candidate)
                except (OSError, RuntimeError):
                    continue
                if _digest(candidate) == self._archive_digest(obj.name):
                    valid = candidate
                    break
                candidate.unlink(missing_ok=True)
            if valid is None:
                raise RuntimeError("Flex’te doğrulanabilen şifreli kasa kopyası bulunamadı.")

            staging.mkdir(mode=0o700, exist_ok=True)
            staged = []
            seen = set()
            with tarfile.open(valid, "r") as archive:
                for item in archive:
                    name = item.name
                    allowed_vault = (name.startswith("kasalar/")
                                     and _VAULT.fullmatch(name[8:]))
                    if (name in seen or not item.isfile()
                            or (name not in (_ACCOUNTS, _SETTINGS) and not allowed_vault)):
                        raise RuntimeError("Beklenmeyen Flex arşiv girdisi.")
                    seen.add(name)
                    output = staging / name
                    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with archive.extractfile(item) as src, output.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(output, 0o600)
                    if name == _ACCOUNTS:
                        value = json.loads(output.read_text(encoding="utf-8"))
                        if not isinstance(value, dict):
                            raise RuntimeError("Flex hesap kaydı geçersiz.")
                        value["oturumlar"] = {}
                        output.write_text(json.dumps(value, ensure_ascii=False),
                                          encoding="utf-8")
                    staged.append((output, self.root / name))
                    restored_names.add(name)
            if _ACCOUNTS not in restored_names:
                raise RuntimeError("Flex arşivinde kullanıcı kaydı bulunamadı.")
            for source, destination in staged:
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(source, destination)
            if _SETTINGS not in restored_names:
                self._restore_encrypted_legacy_settings()
        finally:
            encrypted.unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    def save(self):
        with self.lock:
            account_file = self.root / _ACCOUNTS
            if not account_file.is_file():
                return
            self.snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
            accounts = json.loads(account_file.read_text(encoding="utf-8"))
            accounts["oturumlar"] = {}
            payload = json.dumps(accounts, ensure_ascii=False).encode("utf-8")
            temporary = self.root / ".flex-save.tar"
            encrypted = self.root / ".flex-save.tar.gpg"
            verified = self.root / ".flex-save-verify.tar"
            try:
                with tarfile.open(temporary, "w") as archive:
                    member = tarfile.TarInfo(_ACCOUNTS)
                    member.mode = 0o600
                    member.size = len(payload)
                    archive.addfile(member, io.BytesIO(payload))
                    settings = self.root / _SETTINGS
                    if settings.is_file():
                        archive.add(settings, arcname=_SETTINGS, recursive=False)
                    for path in self._vaults():
                        archive.add(path, arcname=f"kasalar/{path.name}", recursive=False)
                digest = _digest(temporary)
                existing = self._objects()
                if existing:
                    previous_digest = self._archive_digest(existing[0].name)
                    if not self._snapshot_matches(existing[0], previous_digest,
                                                  encrypted, verified):
                        raise RuntimeError(
                            "Flex yedeği açılamadı; şifreleme anahtarını kontrol edin.")
                    if previous_digest == digest:
                        return
                self._encrypt(temporary, encrypted)
                self._decrypt(encrypted, verified)
                if _digest(verified) != digest:
                    raise RuntimeError("Flex kasa kopyası GPG doğrulamasından geçmedi.")
                destination = self.snapshots / f"{time.time_ns():019d}-{digest}.tar.gpg"
                check = self.root / ".flex-save-readback.tar.gpg"
                check_tar = self.root / ".flex-save-readback.tar"
                try:
                    shutil.copyfile(encrypted, destination)
                    shutil.copyfile(destination, check)
                    self._decrypt(check, check_tar)
                    if _digest(check_tar) != digest:
                        raise RuntimeError("Flex kasa kopyası doğrulanamadı.")
                except Exception:
                    destination.unlink(missing_ok=True)
                    raise
                finally:
                    check.unlink(missing_ok=True)
                    check_tar.unlink(missing_ok=True)
                for old in self._objects()[2:]:
                    try:
                        old.unlink()
                    except OSError:
                        pass
            finally:
                temporary.unlink(missing_ok=True)
                encrypted.unlink(missing_ok=True)
                verified.unlink(missing_ok=True)


# --- Mounted volume / Google Drive system backups (formerly volume_backups.py) ---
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


volume_backups = SimpleNamespace(
    status=status,
    list_backups=list_backups,
    head_backup=head_backup,
    upload_file=upload_file,
    download_file=download_file,
    get_object=get_object,
    delete_backup=delete_backup,
    is_backup_id=is_backup_id,
    VolumeBackupError=VolumeBackupError,
)
