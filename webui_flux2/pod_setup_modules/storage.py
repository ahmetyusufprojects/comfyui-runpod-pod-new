"""RunPod setup storage operations.

Shared runtime state and public compatibility API live in pod_setup.
"""

import re
import stat as _stat
import threading
import time
import pod_setup as _ctx

try:
    from runtime_env import is_colab_mode, platform_name
except ImportError:
    from ..runtime_env import is_colab_mode, platform_name

_BACKUP_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")

def prepare_data(data_root, accounts):
    """Use a mounted volume, or keep the app on container disk if absent."""
    requested_mount = _ctx.Path(_ctx.os.environ.get("POD_VOLUME_MOUNT", "/workspace")).resolve()
    mount = _ctx.validate_mount()
    target = _ctx.Path(data_root).resolve()
    volume_attached = mount == requested_mount and mount != _ctx.Path("/")
    if volume_attached:
        mount.mkdir(parents=True, exist_ok=True)
    _ctx._flex = None
    flex_prefix = _ctx.os.environ.get("POD_FLEX_PREFIX")
    flex_key = _ctx.os.environ.get("POD_FLEX_ENCRYPTION_KEY", "")
    if volume_attached and flex_prefix and flex_key:
        from flex_store import FlexStore

        if not flex_prefix.isascii() or not flex_prefix.replace("-", "").isalnum():
            raise RuntimeError("Flex dizini tek bir güvenli addan oluşmalı.")
        if not target.is_relative_to(_ctx.ROOT) or target == _ctx.ROOT:
            raise RuntimeError("Flex çalışma dizini geçici diskte olmalı.")
        snapshots = (mount / flex_prefix).resolve()
        if snapshots.parent != mount:
            raise RuntimeError("Flex dizini seçilen bağlama noktasında olmalı.")
        snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
        _ctx._flex = FlexStore(target, snapshots)
        _ctx._flex.migrate_legacy()
        # Settings are written on the container disk and enter Flex only inside
        # the encrypted snapshot. Never write a plain JSON object to the volume.
        _ctx._system_settings_path = target / "system-settings.json"
    else:
        if volume_attached and target.is_relative_to(mount):
            raise RuntimeError(
                "Kullanıcı kayıt dizini ağ volume'ünde olamaz; container diskini seçin.")
        if not target.is_relative_to(_ctx.ROOT) or target == _ctx.ROOT:
            raise RuntimeError("Volume yokken kullanıcı verileri container diskinde olmalı.")
        _ctx._system_settings_path = target / "system-settings.json"
        if volume_attached and flex_prefix and not flex_key:
            print("Flex kalıcılığı kapalı; POD_FLEX_ENCRYPTION_KEY olmadan volume'a yazılmayacak.",
                  flush=True)
        elif volume_attached:
            print("Şifreli Flex ayarı yok; kullanıcı kayıtları ve ayarlar container diskinde.",
                  flush=True)
        else:
            print("Kalıcı volume bağlı değil; kullanıcı verileri ve genel ayarlar container diskinde.",
                  flush=True)
    if _ctx._flex is not None:
        _ctx._storage_mode = "persistent"
    elif is_colab_mode() and volume_attached:
        _ctx._storage_mode = "drive_manual"
    else:
        _ctx._storage_mode = "ephemeral"
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ctx._data_lock = (target / ".webui.lock").open("a")
    _ctx.fcntl.flock(_ctx._data_lock, _ctx.fcntl.LOCK_EX | _ctx.fcntl.LOCK_NB)
    if _ctx._flex is not None and not _ctx.Path(accounts.dosya).exists():
        _ctx._flex.restore()
    if (_ctx._flex is not None and not _ctx._system_settings_path.is_file()
            and not _ctx._system_settings_versions()):
        _ctx._flex.restore_settings()
    if not accounts.kurulu_mu() and _ctx.Path(accounts.dosya).exists():
        raise RuntimeError("Kullanıcı kaydı boş veya okunamıyor; yeni hesap oluşturulmadı.")
    # No account is a normal first-run state. The WebUI asks the owner to
    # create the first administrator instead of relying on a shared password.
    settings = _ctx._system_settings_read()
    _ctx._model_instances_apply(settings)
    _ctx._register_lora_groups(settings)
    settings["default_download_order"] = [
        group for group in settings.get("default_download_order", [])
        if group in _ctx.CATALOG and _ctx.CATALOG[group].get("enabled", True)]
    _ctx._bootstrapping = True
    try:
        _ctx._system_settings_write(settings)
    finally:
        _ctx._bootstrapping = False
    _ctx._apply_saved_links(settings)
    _ctx._ready = True
    if _ctx._flex is not None:
        _ctx._flex.save()
    if (settings.get("auto_download")
            and _ctx.os.environ.get("WEBUI_AUTO_DOWNLOAD", "1") != "0"):
        order = list(settings.get("default_download_order", []))
        order.extend(entry["group"] for entry in settings.get("loras", [])
                     if entry.get("auto_download") and entry["group"] not in order)
        for group in order:
            try:
                _ctx.start(group)
            except (ValueError, RuntimeError):
                continue
    if (is_colab_mode()
            and getattr(_ctx, "CATALOG", None)
            and _ctx.os.environ.get("COLAB_AUTO_STAGE_DRIVE_MODELS", "1") != "0"
            and callable(getattr(_ctx, "auto_stage_drive_models", None))):
        def _bg_preload():
            try:
                _ctx.auto_stage_drive_models()
            except Exception as exc:
                print(f"[colab-preload] UYARI: Drive ön yükleme hatası ({type(exc).__name__}).", flush=True)
        _ctx.threading.Thread(target=_bg_preload, name="colab-preload", daemon=True).start()


def validate_mount():
    root = _ctx.Path("/")
    mount = _ctx.Path(_ctx.os.environ.get("POD_VOLUME_MOUNT", "/workspace")).resolve()
    mounts = _ctx.Path("/proc/self/mountinfo").read_text().splitlines()
    if mount != root:
        for line in mounts:
            parts = line.split()
            if len(parts) < 5:
                continue
            mp = _ctx.Path(parts[4].replace("\\040", " ")).resolve()
            if mp != root and (mount == mp or mount.is_relative_to(mp)):
                return mount
    if _ctx.os.environ.get("POD_ALLOW_EPHEMERAL_DATA", "1") == "1":
        return root
    raise RuntimeError("Kalıcı volume bağlı değil.")


def checkpoint():
    if _ctx._flex is not None:
        _ctx._flex.save()


def refresh_data_lock():
    """Reacquire the container-data lock after a full data-tree replacement."""
    lock_path = _ctx.Path(_ctx.os.environ.get("WEBUI_DATA_ROOT", "/opt/runtime/user-data")) / ".webui.lock"
    replacement = lock_path.open("a")
    _ctx.fcntl.flock(replacement, _ctx.fcntl.LOCK_EX | _ctx.fcntl.LOCK_NB)
    previous = _ctx._data_lock
    _ctx._data_lock = replacement
    if previous is not None:
        previous.close()


def storage_status():
    root = _ctx.Path("/")
    requested_mount = _ctx.Path(
        (_ctx.os.environ.get("POD_VOLUME_MOUNT") or "/workspace").strip() or "/workspace"
    ).resolve()
    volume_attached = False
    mount = root
    try:
        mount = _ctx.Path(_ctx.validate_mount()).resolve()
        volume_attached = (mount == requested_mount and mount != root)
    except (RuntimeError, OSError):
        volume_attached = False

    volume_label = (_ctx.os.environ.get("POD_VOLUME_LABEL") or "").strip() or "Volume"
    flex_prefix = (_ctx.os.environ.get("POD_FLEX_PREFIX") or "").strip()
    flex_key = (_ctx.os.environ.get("POD_FLEX_ENCRYPTION_KEY") or "").strip()
    flex_configured = _ctx._flex is not None
    flex_key_missing = bool(volume_attached and flex_prefix and not flex_key)

    backup_prefix = (_ctx.os.environ.get("POD_BACKUP_PREFIX") or "backups").strip() or "backups"
    backup_dir = ""
    backup_dir_available = False
    if volume_attached and _BACKUP_PREFIX_RE.fullmatch(backup_prefix):
        candidate = (mount / backup_prefix).resolve()
        if candidate.parent == mount and not candidate.is_symlink():
            backup_dir = str(candidate)
            backup_dir_available = True

    storage_mode = _ctx._storage_mode
    if (
        is_colab_mode()
        and volume_attached
        and not flex_configured
        and storage_mode in ("ephemeral", "unknown", "")
    ):
        storage_mode = "drive_manual"

    return {
        "storage_mode": storage_mode,
        "storage_persistent": storage_mode == "persistent",
        "platform": platform_name(),
        "volume_attached": volume_attached,
        "volume_label": volume_label,
        "backup_dir_available": backup_dir_available,
        "backup_dir": backup_dir,
        "flex_configured": flex_configured,
        "flex_key_missing": flex_key_missing,
    }


def _drive_models_dir():
    if not is_colab_mode():
        return None
    raw = (_ctx.os.environ.get("COLAB_DRIVE_MODELS_DIR") or "").strip()
    return _ctx.Path(raw) if raw else None


def _file_size_matches(path, file_spec):
    try:
        actual = path.stat().st_size
    except OSError:
        return False
    if actual <= 0:
        return False
    expected = int(file_spec.get("size") or 0)
    return expected <= 0 or actual == expected


_DRIVE_ARCHIVE_CACHE_LOCK = threading.Lock()
_DRIVE_ARCHIVE_CACHE: dict[tuple[str, int], tuple[float, tuple[bool, int]]] = {}
_DRIVE_ARCHIVE_CACHE_TTL = 5.0


def invalidate_drive_archive_cache(path=None) -> None:
    """Clear cached Google Drive archive stat results (all entries or a specific path)."""
    with _DRIVE_ARCHIVE_CACHE_LOCK:
        if path is None:
            _DRIVE_ARCHIVE_CACHE.clear()
            return
        prefix = str(path)
        stale = [key for key in _DRIVE_ARCHIVE_CACHE if key[0] == prefix]
        for key in stale:
            _DRIVE_ARCHIVE_CACHE.pop(key, None)


def _drive_archive_file_info(drive_path, file_spec, ttl: float | None = None) -> tuple[bool, int]:
    expected = int(file_spec.get("size") or 0)
    cache_key = (str(drive_path), expected)
    effective_ttl = _DRIVE_ARCHIVE_CACHE_TTL if ttl is None else float(ttl)
    now = time.monotonic()
    if effective_ttl > 0:
        with _DRIVE_ARCHIVE_CACHE_LOCK:
            entry = _DRIVE_ARCHIVE_CACHE.get(cache_key)
            if entry is not None and entry[0] > now:
                return entry[1]

    drive_ok = False
    actual = 0
    try:
        st = drive_path.stat()
        mode = getattr(st, "st_mode", None)
        is_reg = _stat.S_ISREG(mode) if mode is not None else drive_path.is_file()
        if is_reg and st.st_size > 0:
            actual = int(st.st_size)
            drive_ok = expected <= 0 or actual == expected
    except OSError:
        drive_ok = False
        actual = 0

    result = (drive_ok, actual if drive_ok else 0)
    if effective_ttl > 0:
        with _DRIVE_ARCHIVE_CACHE_LOCK:
            _DRIVE_ARCHIVE_CACHE[cache_key] = (time.monotonic() + effective_ttl, result)
    return result


def _group_storage_info(group, drive_dir):
    item = _ctx.CATALOG[group]
    local_ready = _ctx._group_files_verified(group)
    drive_cached = False
    bytes_to_stage = 0

    if drive_dir is not None:
        all_on_drive = True
        for file_spec in item["files"]:
            if file_spec.get("optional"):
                continue
            local_path = _ctx.MODELS / file_spec["dir"] / file_spec["name"]
            local_ok = _ctx._model_verified(local_path, file_spec)
            drive_path = drive_dir / file_spec["dir"] / file_spec["name"]
            drive_ok, drive_size = _drive_archive_file_info(drive_path, file_spec)
            if not drive_ok:
                all_on_drive = False
            elif not local_ok:
                bytes_to_stage += drive_size if drive_size > 0 else int(file_spec.get("size") or 0)
        drive_cached = all_on_drive

    if local_ready:
        storage_tier = "local_ssd"
    elif drive_cached:
        storage_tier = "drive_archive"
    else:
        storage_tier = "remote"

    estimated_stage_sec = 0
    if not local_ready and drive_cached and bytes_to_stage > 0:
        estimated_stage_sec = max(1, int(round((bytes_to_stage / (1024 ** 3)) * 14)))

    return {
        "drive_cached": drive_cached,
        "local_ready": local_ready,
        "storage_tier": storage_tier,
        "estimated_stage_sec": estimated_stage_sec,
    }


def status():
    drive_dir = _drive_models_dir()
    drive_sync_fn = getattr(_ctx, "drive_sync_status", None)
    drive_sync = (
        drive_sync_fn()
        if callable(drive_sync_fn)
        else {
            "active": False,
            "queued": [],
            "current_name": None,
            "copied": 0,
            "total": 0,
            "rate_mb_s": None,
            "error": None,
        }
    )
    with _ctx._lock:
        groups = []
        for group, item in _ctx.CATALOG.items():
            if not item.get("enabled", True):
                continue
            state, detail = _ctx._state.get(group, ("idle", ""))
            if state == "idle" and _ctx._group_files_complete(group):
                state, detail = "installed", "Model dosyaları diskte hazır."
            if (state == "ready" and item["engine"] == "comfy"
                    and (_ctx._comfy_process is None or _ctx._comfy_process.poll() is not None)):
                state, detail = "installed", "Model dosyaları hazır; ComfyUI yeniden başlatılabilir."
                _ctx._state[group] = (state, detail)
            tier_info = _group_storage_info(group, drive_dir)
            groups.append({"id": group, "ad": item["label"], "durum": state,
                           "ayrinti": detail, "engine": item["engine"],
                           "calisma_hazir": _ctx._runtime_available(group),
                           **tier_info,
                           "dosyalar": [{"ad": file["name"],
                                         "toplam": file.get("size"),
                                         "opsiyonel": bool(file.get("optional")),
                                         "gated": bool(file.get("gated"))}
                                        for file in item["files"]],
                           "bagimliliklar": list(item.get("depends_on", []))})
        return {"gruplar": groups, "aktif": _ctx._active, "sirada": list(_ctx._queue),
                "ilerleme": dict(_ctx._active_progress), "hazir": _ctx._ready,
                "drive_sync": drive_sync,
                **_ctx.storage_status()}


def clear_rebuildable_storage():
    """Remove only regenerable Pod installs, model files, and caches.

    User data and the mounted Flex volume are deliberately outside the deletion
    allowlist. This is a clean reinstall action, not an account reset.
    """
    with _ctx._lock:
        if _ctx._active is not None or _ctx._queue:
            raise RuntimeError("Önce devam eden model indirmelerini tamamlayın veya iptal edin.")
        process = _ctx._comfy_process

    root = _ctx.ROOT.resolve()
    protected = set()
    data_root = _ctx.Path(_ctx.os.environ.get("WEBUI_DATA_ROOT", str(root / "user-data"))).resolve()
    volume = _ctx.Path(_ctx.os.environ.get("POD_VOLUME_MOUNT", "/workspace")).resolve()
    protected.update((data_root, volume))
    drive_models_raw = (_ctx.os.environ.get("COLAB_DRIVE_MODELS_DIR") or "").strip()
    if drive_models_raw:
        protected.add(_ctx.Path(drive_models_raw).resolve())
    model_root = _ctx.Path(_ctx.os.environ.get("POD_MODEL_STORAGE", str(root / "models"))).resolve()

    def overlaps(path, protected_path):
        return (path == protected_path or path.is_relative_to(protected_path)
                or protected_path.is_relative_to(path))

    external_model_root = (model_root if model_root not in (root, _ctx.Path("/"))
                           and not any(overlaps(model_root, item)
                                       for item in (root, *protected))
                           else None)

    candidates = [_ctx.COMFY, root / "comfy-venv", root / "bin", root / "llama",
                  root / "hf-cache", root / "cache", root / "uv-cache",
                  root / "pip-cache"]
    if external_model_root is not None:
        candidates.append(external_model_root)
    for variable in ("HF_HOME", "XDG_CACHE_HOME", "UV_CACHE_DIR"):
        value = _ctx.os.environ.get(variable)
        if value:
            candidates.append(_ctx.Path(value).expanduser())
    candidates.extend(root / name for name in _ctx.LLAMA_RELEASE)
    candidates.extend(root / name for name in
                      ("setup.log", "comfyui.log", "llama.log", "webui.log"))

    safe = []
    seen = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            under_runtime = resolved != root and resolved.is_relative_to(root)
            is_model_storage = (external_model_root is not None
                                and resolved == external_model_root)
            if (not (under_runtime or is_model_storage)
                    or any(overlaps(resolved, item) for item in protected)
                    or resolved in seen):
                continue
            seen.add(resolved)
            safe.append(candidate)
        except (OSError, RuntimeError):
            continue

    _ctx._stop_process(process)
    _ctx._comfy_process = None
    try:
        import llm
        llm.durdur()
    except Exception:
        pass
    try:
        import prompt_translation
        prompt_translation.modeli_bosalt()
    except Exception:
        pass

    removed = 0
    freed = 0
    for candidate in safe:
        try:
            if candidate.is_symlink():
                freed += candidate.lstat().st_size
                candidate.unlink()
                removed += 1
                continue
            if candidate.is_file():
                freed += candidate.stat().st_size
                candidate.unlink()
                removed += 1
                continue
            if not candidate.is_dir():
                continue
            for current, directories, files in _ctx.os.walk(candidate, followlinks=False):
                for name in files:
                    try:
                        child = _ctx.Path(current) / name
                        stat = child.lstat() if child.is_symlink() else child.stat()
                        freed += stat.st_size
                    except OSError:
                        pass
                for name in directories:
                    child = _ctx.Path(current) / name
                    if child.is_symlink():
                        try:
                            freed += child.lstat().st_size
                        except OSError:
                            pass
            _ctx.shutil.rmtree(candidate)
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError("Yeniden kurulabilir dosyalar temizlenemedi (%s)." %
                               type(exc).__name__) from None

    with _ctx._lock:
        _ctx._state.clear()
        _ctx._active_progress.clear()
        _ctx._last_console_progress.clear()
    invalidate_drive_archive_cache()
    return {"removed": removed, "freed_bytes": freed,
            "preserved_user_data": True, "preserved_flex_settings": True}
