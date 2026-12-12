"""RunPod setup installer operations.

Shared runtime state and public compatibility API live in pod_setup.
"""

from pathlib import Path
import pod_setup as _ctx

try:
    from runtime_env import is_colab_mode
except ImportError:
    from ..runtime_env import is_colab_mode

try:
    from pod_setup_modules.hardware import detect_hardware
except ImportError:
    from .hardware import detect_hardware

class DownloadCancelled(RuntimeError):
    pass


def _torch_cuda_wheel(driver_version):
    """Pick a PyTorch CUDA 12 wheel for 12.4 hosts, CUDA 13 only on R580+."""
    branch = int(str(driver_version).split(".")[0])
    return "cu130" if branch >= 580 else "cu126"


def start(group):
    if not isinstance(group, str) or group not in _ctx.CATALOG:
        raise ValueError("Bilinmeyen model grubu.")
    if not _ctx.CATALOG[group].get("enabled", True):
        raise ValueError("Bu model grubu kapalı.")
    if not _ctx._ready:
        raise RuntimeError("Pod veri hazırlığı tamamlanmadı; biraz sonra tekrar deneyin.")
    with _ctx._lock:
        for item in _ctx._bagimlilik_sirasi(group):
            if item == _ctx._active:
                if _ctx._active_cancel is not None and _ctx._active_cancel.is_set():
                    raise RuntimeError("Duraklatma veya iptal tamamlanınca devam edebilirsiniz.")
                _ctx._state[item] = ("ready", "")
                continue
            _ctx._pause_requested.discard(item)
            if item in _ctx._queue or _ctx._engine_ready(item):
                _ctx._state[item] = ("ready", "")
                continue
            _ctx._queue.append(item)
            _ctx._state[item] = ("queued", "")
        if _ctx._thread is None or not _ctx._thread.is_alive():
            _ctx._thread = _ctx.threading.Thread(target=_ctx._run, name="pod-setup", daemon=True)
            _ctx._thread.start()


def start_order(groups):
    """Queue the saved install order after restore, skipping prepared groups."""
    if not _ctx._ready:
        return 0
    added = 0
    seen = set()
    with _ctx._lock:
        for group in groups:
            if (not isinstance(group, str) or group not in _ctx.CATALOG
                    or not _ctx.CATALOG[group].get("enabled", True)
                    or group in seen or _ctx._installation_ready(group)):
                continue
            seen.add(group)
            for item in _ctx._bagimlilik_sirasi(group):
                if item == _ctx._active or item in _ctx._queue:
                    continue
                if _ctx._installation_ready(item):
                    continue
                _ctx._queue.append(item)
                _ctx._state[item] = ("queued", "")
                added += 1
        if added and (_ctx._thread is None or not _ctx._thread.is_alive()):
            _ctx._thread = _ctx.threading.Thread(target=_ctx._run, name="pod-setup", daemon=True)
            _ctx._thread.start()
    return added


_COLAB_PRELOAD_PRIORITY = ("zimage", "flux", "llm_4b")
_COLAB_SSD_RESERVE_BYTES = 10 * 1024 * 1024 * 1024  # 10 GiB


def _probe_ssd_free_bytes(path) -> int | None:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists():
        probe = Path("/")
    try:
        return int(_ctx.shutil.disk_usage(probe).free)
    except OSError:
        return None


def auto_stage_drive_models(*, reserve_bytes: int = _COLAB_SSD_RESERVE_BYTES) -> list[str]:
    """Scan COLAB_DRIVE_MODELS_DIR and enqueue Drive-cached groups to local SSD in priority order."""
    if not is_colab_mode() or not _ctx._ready:
        return []
    if _ctx.os.environ.get("COLAB_AUTO_STAGE_DRIVE_MODELS", "1") == "0":
        return []
    drive_raw = (_ctx.os.environ.get("COLAB_DRIVE_MODELS_DIR") or "").strip()
    if not drive_raw:
        return []
    drive_dir = Path(drive_raw)
    if not drive_dir.is_dir():
        return []

    def _file_on_drive(file_spec: dict) -> tuple[bool, int]:
        candidate = drive_dir / file_spec["dir"] / file_spec["name"]
        if not candidate.is_file():
            return False, 0
        try:
            actual = candidate.stat().st_size
        except OSError:
            return False, 0
        if actual <= 0:
            return False, 0
        expected = int(file_spec.get("size") or 0)
        if expected > 0 and actual != expected:
            return False, 0
        return True, actual

    def _file_on_ssd(file_spec: dict) -> bool:
        target = _ctx.MODELS / file_spec["dir"] / file_spec["name"]
        return bool(_ctx._model_present(target) and _ctx._model_verified(target, file_spec))

    def _group_drive_cached(group_id: str) -> bool:
        item = _ctx.CATALOG.get(group_id) or {}
        for file_spec in item.get("files") or []:
            if file_spec.get("optional"):
                continue
            if _file_on_ssd(file_spec):
                continue
            ok, _ = _file_on_drive(file_spec)
            if not ok:
                return False
        return True

    def _group_needed_bytes(group_id: str) -> int:
        total = 0
        for dep in _ctx._bagimlilik_sirasi(group_id):
            item = _ctx.CATALOG.get(dep) or {}
            for file_spec in item.get("files") or []:
                if file_spec.get("optional") or _file_on_ssd(file_spec):
                    continue
                ok, sz = _file_on_drive(file_spec)
                if ok:
                    total += sz
        return total

    ordered_groups: list[str] | None = None
    settings_read = getattr(_ctx, "_system_settings_read", None)
    settings_path = getattr(_ctx, "_system_settings_path", None)
    if callable(settings_read) and settings_path is not None:
        try:
            settings = settings_read() or {}
        except Exception:
            settings = {}
        if isinstance(settings, dict) and settings:
            if settings.get("auto_download") is False:
                return []
            user_order = settings.get("default_download_order")
            if isinstance(user_order, list):
                ordered_groups = []
                for g in user_order:
                    if isinstance(g, str) and g in _ctx.CATALOG and g not in ordered_groups:
                        ordered_groups.append(g)
                for entry in settings.get("loras") or []:
                    if isinstance(entry, dict) and entry.get("auto_download"):
                        lg = entry.get("group")
                        if isinstance(lg, str) and lg in _ctx.CATALOG and lg not in ordered_groups:
                            ordered_groups.append(lg)

    if ordered_groups is None:
        ordered_groups = [g for g in _COLAB_PRELOAD_PRIORITY if g in _ctx.CATALOG]
        for g in _ctx.CATALOG:
            if g not in ordered_groups:
                ordered_groups.append(g)

    ssd_free = _probe_ssd_free_bytes(_ctx.MODELS)
    staged: list[str] = []
    for group in ordered_groups:
        item = _ctx.CATALOG.get(group) or {}
        if not item.get("enabled", True):
            continue
        if _ctx._installation_ready(group) and _ctx._group_files_verified(group):
            continue
        chain = _ctx._bagimlilik_sirasi(group)
        if not all(_group_drive_cached(dep) for dep in chain):
            continue
        needed = _group_needed_bytes(group)
        if ssd_free is not None and (ssd_free - needed) < reserve_bytes:
            print(
                f"[colab-preload] {group}: yerel SSD'de 10 GiB güvenlik payı kalmayacağı için otomatik aktarım atlandı.",
                flush=True,
            )
            continue
        added = start_order([group])
        if added > 0:
            staged.append(group)
            if ssd_free is not None:
                ssd_free = max(0, ssd_free - needed)
    if staged:
        print(f"[colab-preload] Drive arşivinden yerel SSD'ye aktarım sıraya alındı: {', '.join(staged)}", flush=True)
    return staged


def move(group, direction):
    if direction not in ("yukari", "asagi", "sonraki"):
        raise ValueError("Bilinmeyen sıra yönü.")
    with _ctx._lock:
        if group not in _ctx._queue:
            raise RuntimeError("Yalnızca bekleyen modellerin sırası değiştirilebilir.")
        if direction == "sonraki":
            required = [item for item in _ctx._bagimlilik_sirasi(group)
                        if item in _ctx._queue]
            block = [item for item in required if item != group] + [group]
            _ctx._queue[:] = [item for item in _ctx._queue if item not in block]
            _ctx._queue[0:0] = block
            return
        index = _ctx._queue.index(group)
        destination = index + (-1 if direction == "yukari" else 1)
        if 0 <= destination < len(_ctx._queue):
            other = _ctx._queue[destination]
            if (group in _ctx._transitive_dependents(other)
                    or other in _ctx._transitive_dependents(group)):
                raise RuntimeError("Bağımlı modellerin sırası birlikte korunmalı.")
            _ctx._queue[index], _ctx._queue[destination] = _ctx._queue[destination], _ctx._queue[index]


def _stop_process(process):
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except _ctx.subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    except OSError:
        pass


def cancel(group):
    if not isinstance(group, str) or group not in _ctx.CATALOG:
        raise ValueError("Bilinmeyen model grubu.")
    process = None
    with _ctx._lock:
        if group != _ctx._active and group not in _ctx._queue and _ctx._state.get(group, ("idle",))[0] != "paused":
            raise RuntimeError("Bu model şu anda indirilmedi veya hazırlanmadı.")
        _ctx._pause_requested.discard(group)
        dependents = _ctx._transitive_dependents(group)
        queued_dependents = dependents.intersection(_ctx._queue)
        _ctx._queue[:] = [queued for queued in _ctx._queue
                          if queued not in queued_dependents]
        for queued in queued_dependents:
            _ctx._state[queued] = ("cancelled", "Bağımlı model iptal edildi.")
        if group == _ctx._active:
            if _ctx._active_cancel is None:
                raise RuntimeError("İptal işareti bulunamadı.")
            _ctx._active_cancel.set()
            _ctx._active_progress["stage"] = "İptal ediliyor"
            process = _ctx._active_process
        else:
            _ctx._state[group] = ("cancelled", "Sıradan çıkarıldı.")
            _ctx.invalidate_drive_archive_cache()
            return
    _ctx._stop_process(process)
    _ctx.invalidate_drive_archive_cache()


def pause(group):
    if not isinstance(group, str) or group not in _ctx.CATALOG:
        raise ValueError("Bilinmeyen model grubu.")
    process = None
    with _ctx._lock:
        if group == _ctx._active:
            if _ctx._active_cancel is None:
                raise RuntimeError("Duraklatma işareti bulunamadı.")
            _ctx._pause_requested.add(group)
            _ctx._active_cancel.set()
            _ctx._active_progress["stage"] = "Duraklatılıyor"
            process = _ctx._active_process
        elif group in _ctx._queue:
            _ctx._queue.remove(group)
            _ctx._state[group] = ("paused", "Sıradaki iş duraklatıldı.")
            return
        elif _ctx._state.get(group, ("idle",))[0] == "paused":
            return
        else:
            raise RuntimeError("Yalnızca çalışan veya sıradaki indirme duraklatılabilir.")
    _ctx._stop_process(process)


def remove(group):
    if not isinstance(group, str) or group not in _ctx.CATALOG:
        raise ValueError("Bilinmeyen model grubu.")
    with _ctx._lock:
        if _ctx._active is not None or _ctx._queue:
            raise RuntimeError("Devam eden model hazırlıkları tamamlanmalı.")
        for other in _ctx._transitive_dependents(group) - {group}:
            if (_ctx._state.get(other, ("idle",))[0] in ("ready", "installed")
                    or _ctx._group_files_complete(other)):
                raise RuntimeError("Önce bu modeli kullanan " + _ctx.CATALOG[other]["label"] + " grubunu kaldırın.")
        item = _ctx.CATALOG[group]
        if (_ctx._state.get(group, ("idle",))[0] not in ("ready", "installed", "error", "cancelled")
                and not any((_ctx.MODELS / file["dir"] / file["name"]).exists()
                            for file in item["files"])):
            raise RuntimeError("Bu model kurulu görünmüyor.")
        if item["engine"] == "llama":
            import llm

            llm.durdur()
        elif item["engine"] == "translation":
            import prompt_translation

            prompt_translation.modeli_bosalt()
        shared = {(file["dir"], file["name"])
                  for other, config in _ctx.CATALOG.items() if other != group
                  for file in config["files"]}
        for file in item["files"]:
            if (file["dir"], file["name"]) not in shared:
                target = _ctx.MODELS / file["dir"] / file["name"]
                target.unlink(missing_ok=True)
                _ctx._verification_file(target).unlink(missing_ok=True)
                target.with_suffix(".part").unlink(missing_ok=True)
                if (file.get("source") or "hf") == "hf":
                    (_ctx.MODELS / ".incoming" / file["path"]).unlink(missing_ok=True)
        _ctx._state[group] = ("idle", "")
    _ctx.invalidate_drive_archive_cache()


def _progress(group, stage, *, name=None, downloaded=None, total=None, rate=None):
    now = _ctx.time.monotonic()
    log_line = False
    log_rate = None
    with _ctx._lock:
        _ctx._state[group] = ("running", stage)
        _ctx._active_progress.update({"stage": stage, "file": name,
                                 "downloaded": downloaded, "total": total,
                                 "rate_mib_s": rate})
        progress_key = (group, name or "")
        previous = _ctx._last_console_progress.get(progress_key)
        if name and stage == "İndiriliyor":
            if not isinstance(previous, dict) or previous.get("stage") != stage:
                log_line = True
                previous = {"stage": stage, "logged_at": now,
                            "sample_at": now if rate is not None else None,
                            "sample_size": downloaded if rate is not None else None}
            else:
                if rate is None or not isinstance(downloaded, (int, float)):
                    previous["sample_at"] = None
                    previous["sample_size"] = None
                elif previous.get("sample_at") is None:
                    previous["sample_at"] = now
                    previous["sample_size"] = downloaded
                if now - previous["logged_at"] >= 5.0:
                    log_line = True
                    sample_at = previous.get("sample_at")
                    sample_size = previous.get("sample_size")
                    if (rate is not None and isinstance(downloaded, (int, float))
                            and isinstance(sample_at, (int, float))
                            and isinstance(sample_size, (int, float))
                            and now > sample_at and downloaded >= sample_size):
                        log_rate = ((downloaded - sample_size) / (now - sample_at)
                                    / (1024 * 1024))
                    previous["logged_at"] = now
                    previous["sample_at"] = now if rate is not None else None
                    previous["sample_size"] = downloaded if rate is not None else None
            _ctx._last_console_progress[progress_key] = previous
        else:
            log_line = (not isinstance(previous, dict)
                        or previous.get("stage") != stage)
            if log_line:
                _ctx._last_console_progress[progress_key] = {
                    "stage": stage, "logged_at": now,
                    "sample_at": None, "sample_size": None}
    if log_line:
        parts = [f"[pod-setup] {group}: {stage}"]
        if name:
            parts.append(str(name))
        if downloaded is not None:
            if isinstance(total, (int, float)) and total > 0:
                percent = max(0.0, min(100.0, 100.0 * downloaded / total))
                parts.append("%.1f MiB / %.1f MiB (%.0f%%)" %
                             (downloaded / (1024 * 1024),
                              total / (1024 * 1024), percent))
            else:
                parts.append("%.1f MiB" % (downloaded / (1024 * 1024)))
        if isinstance(log_rate, (int, float)):
            parts.append("%.1f MiB/sn" % max(0.0, log_rate))
            if (isinstance(downloaded, (int, float))
                    and isinstance(total, (int, float))
                    and total > downloaded and log_rate > 0):
                remaining = (total - downloaded) / (log_rate * 1024 * 1024)
                if remaining < 60:
                    eta = "kalan %.0f sn" % remaining
                elif remaining < 3600:
                    minutes, seconds = divmod(int(remaining), 60)
                    eta = "kalan %d dk %02d sn" % (minutes, seconds)
                else:
                    hours, remainder = divmod(int(remaining), 3600)
                    eta = "kalan %d sa %d dk" % (hours, remainder // 60)
                parts.append(eta)
        print(" · ".join(parts), flush=True)


def _save_colab_comfy_cache(*, force=False):
    if not _ctx.os.environ.get("COLAB_SYSTEM_CACHE_DIR"):
        return
    from pod_setup_modules import system_cache

    cache_dir = system_cache.get_cache_dir(_ctx.os.environ)
    if cache_dir is None:
        return
    if not force and system_cache.has_comfy_runtime(cache_dir, expected_ref=_ctx.COMFY_REF):
        return
    try:
        saved = system_cache.save_comfy_runtime(
            cache_dir,
            comfy_root=_ctx.COMFY,
            runtime_root=_ctx.ROOT,
            comfy_ref=_ctx.COMFY_REF,
        )
    except Exception as exc:
        print(f"[colab-cache] UYARI: ComfyUI ortamı Drive'a kaydedilemedi ({type(exc).__name__}).", flush=True)
        return
    msg = "[colab-cache] ComfyUI çalışma ortamı Google Drive'a kaydedildi"
    print(f"{msg}: {saved}", flush=True)
    try:
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"{msg}: {saved}\n")
    except OSError:
        pass


def _save_colab_llama_cache(*, force=False):
    if not _ctx.os.environ.get("COLAB_SYSTEM_CACHE_DIR"):
        return
    from pod_setup_modules import system_cache

    cache_dir = system_cache.get_cache_dir(_ctx.os.environ)
    if cache_dir is None:
        return
    if not force and system_cache.has_llama_runtime(cache_dir, expected_tag=_ctx.LLAMA_TAG):
        return
    try:
        saved = system_cache.save_llama_runtime(
            cache_dir,
            runtime_root=_ctx.ROOT,
            llama_server_path=_ctx.Path(_ctx.os.environ["LLAMA_SERVER_PATH"]),
            llama_tag=_ctx.LLAMA_TAG,
        )
    except Exception as exc:
        print(f"[colab-cache] UYARI: llama-server ortamı Drive'a kaydedilemedi ({type(exc).__name__}).", flush=True)
        return
    msg = "[colab-cache] llama-server çalışma ortamı Google Drive'a kaydedildi"
    print(f"{msg}: {saved}", flush=True)
    try:
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"{msg}: {saved}\n")
    except OSError:
        pass


def _install_custom_nodes(group, cancel):
    """Install pinned optional ComfyUI nodes only when their model group is requested."""
    item = _ctx.CATALOG[group]
    installed_any = False
    for node in item.get("custom_nodes", []) or []:
        name = node["name"]
        revision = node["revision"]
        destination = _ctx.COMFY / "custom_nodes" / name
        marker = destination / ".pod-revision"
        try:
            installed_revision = marker.read_text(encoding="ascii").strip()
        except OSError:
            installed_revision = ""
        if installed_revision == revision:
            continue
        process = _ctx._comfy_process
        was_running = process is not None and process.poll() is None
        if process is not None and process.poll() is None:
            _ctx._stop_process(process)
            _ctx._comfy_process = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not (destination / ".git").is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                _ctx._command(["git", "init", str(destination)],
                         name + " eklentisi hazırlanıyor", cancel=cancel)
                _ctx._command(["git", "-C", str(destination), "remote", "add", "origin", node["repo"]],
                         name + " kaynak adresi", cancel=cancel)
            _ctx._command(["git", "-C", str(destination), "fetch", "--depth", "1",
                      "origin", revision], name + " eklentisi indiriliyor", cancel=cancel)
            _ctx._command(["git", "-C", str(destination), "checkout", "--detach", "FETCH_HEAD"],
                     name + " eklentisi sürümü", cancel=cancel)
            requirements = destination / "requirements.txt"
            if requirements.is_file():
                # Reuse ComfyUI's installed CUDA torch stack; installing an add-on's
                # unpinned torch/torchvision requirements can replace the GPU build.
                safe_requirements = destination / ".pod-requirements.txt"
                lines = requirements.read_text(encoding="utf-8").splitlines()
                safe_requirements.write_text("\n".join(
                    line for line in lines
                    if line.strip() and not _ctx.re.match(
                        r"^(torch|torchvision|numpy)(?:[<=>!~;\[]|$)", line.strip(), _ctx.re.I)
                ) + "\n", encoding="utf-8")
                uv = _ctx.os.environ.get("UV_BIN", "uv")
                _ctx._command([uv, "pip", "install", "--python", str(_ctx.ROOT / "comfy-venv/bin/python"),
                          "-r", str(safe_requirements)],
                         name + " Python paketleri", cancel=cancel, timeout=1800)
            marker.write_text(revision, encoding="ascii")
            installed_any = True
        except Exception:
            if was_running:
                try:
                    _ctx._launch_comfy()
                except Exception:
                    pass
            raise
    return installed_any


def _run():
    while True:
        with _ctx._lock:
            if not _ctx._queue:
                _ctx._thread = None
                return
            group = _ctx._active = _ctx._queue.pop(0)
            _ctx._active_cancel = _ctx.threading.Event()
            _ctx._active_progress.clear()
            cancel_event = _ctx._active_cancel
        try:
            item = _ctx.CATALOG[group]
            missing = [dep for dep in item.get("depends_on", [])
                       if not _ctx._engine_ready(dep)]
            if missing:
                raise _ctx.DownloadCancelled("Bağımlı model hazır değil; bu iş güvenli biçimde durduruldu.")
            if item["engine"] == "comfy":
                _ctx._progress(group, "ComfyUI bağımlılıkları hazırlanıyor")
                comfy_installed = _ctx._install_comfy(cancel_event)
                nodes_installed = _ctx._install_custom_nodes(group, cancel_event)
                if cancel_event.is_set():
                    raise _ctx.DownloadCancelled("ComfyUI hazırlığı iptal edildi.")
                _save_colab_comfy_cache(force=bool(comfy_installed or nodes_installed))
                _ctx._progress(group, "ComfyUI başlatılıyor")
                _ctx._launch_comfy()
            elif item["engine"] == "translation":
                _ctx._progress(group, "Çeviri çalışma ortamı hazırlanıyor")
                comfy_installed = _ctx._install_comfy(cancel_event)
                _save_colab_comfy_cache(force=bool(comfy_installed))
            elif item["engine"] == "llama":
                _ctx._progress(group, "llama-server CUDA sürücüsü kontrol ediliyor")
                llama_installed = _ctx._install_llama(cancel_event, group=group)
                _save_colab_llama_cache(force=bool(llama_installed))
            else:
                raise RuntimeError("Model grubu için bilinmeyen çalışma ortamı.")
            optional_failures = []
            for file in item["files"]:
                if cancel_event.is_set():
                    raise _ctx.DownloadCancelled("İndirme iptal edildi.")
                _ctx._progress(group, "İndiriliyor", name=file["name"],
                          downloaded=0, total=file.get("size"))
                try:
                    _ctx._model(file, cancel_event, group)
                except _ctx.DownloadCancelled:
                    raise
                except Exception as exc:
                    if not file.get("optional"):
                        raise
                    optional_failures.append(file["name"])
                    with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
                        log.write("[optional] %s atlandı (%s)\n" %
                                  (file["name"], type(exc).__name__))
                else:
                    target = _ctx.MODELS / file["dir"] / file["name"]
                    if target.is_file():
                        _ctx._progress(group, "Dosya hazır", name=file["name"],
                                  downloaded=target.stat().st_size,
                                  total=file.get("size"))
            if item["engine"] == "comfy":
                _ctx._progress(group, "ComfyUI bağlantısı kontrol ediliyor")
                _ctx._wait_comfy(cancel_event)
            result = ("ready", "Ana model hazır; MTP isteğe bağlı olarak yüklenemedi."
                      if optional_failures else "")
        except _ctx.DownloadCancelled as exc:
            with _ctx._lock:
                paused = group in _ctx._pause_requested
                _ctx._pause_requested.discard(group)
            result = ("paused", "Duraklatıldı; devam ettiğinde kısmi indirmeden sürer.") \
                if paused else ("cancelled", str(exc))
        except (OSError, RuntimeError, _ctx.subprocess.SubprocessError) as exc:
            detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
            result = ("error", detail)
        except Exception as exc:
            result = ("error", type(exc).__name__)
        with _ctx._lock:
            _ctx._state[group] = result
            _ctx._active = None
            _ctx._active_cancel = None
            _ctx._active_process = None
            _ctx._active_progress.clear()
            for key in [key for key in _ctx._last_console_progress if key[0] == group]:
                _ctx._last_console_progress.pop(key, None)
        print(f"[pod-setup] {group}: {result[0]}", flush=True)


def _command(args, label, *, cwd=None, cancel=None, timeout=1800, progress=None):
    _ctx.ROOT.mkdir(parents=True, exist_ok=True)
    with (_ctx.ROOT / "setup.log").open("ab") as log:
        process = _ctx.subprocess.Popen(args, cwd=cwd, stdout=log,
                                   stderr=_ctx.subprocess.STDOUT, stdin=_ctx.subprocess.DEVNULL,
                                   start_new_session=True)
        with _ctx._lock:
            _ctx._active_process = process
        start = _ctx.time.monotonic()
        progress_time = start
        progress_size = 0
        progress_logged = 0.0
        try:
            while process.poll() is None:
                if cancel is not None and cancel.is_set():
                    _ctx._stop_process(process)
                    raise _ctx.DownloadCancelled("Hazırlık iptal edildi.")
                now = _ctx.time.monotonic()
                if now - start > timeout:
                    _ctx._stop_process(process)
                    raise RuntimeError(f"{label} zaman aşımına uğradı.")
                if progress:
                    path = _ctx.Path(progress["path"])
                    size = path.stat().st_size if path.is_file() else 0
                    rate = max(0, size - progress_size) / max(now - progress_time, .001) / (1024 * 1024)
                    if now - progress_logged >= 0.8:
                        _ctx._progress(progress["group"], progress.get("stage", "İndiriliyor"),
                                  name=progress["name"], downloaded=size,
                                  total=progress.get("total"), rate=round(rate, 2))
                        progress_logged = now
                    progress_time, progress_size = now, size
                _ctx.time.sleep(0.2)
            if cancel is not None and cancel.is_set():
                raise _ctx.DownloadCancelled("Hazırlık iptal edildi.")
            if process.returncode:
                raise RuntimeError(f"{label} başarısız oldu (çıkış kodu {process.returncode}).")
            with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
                log.write(f"[timing] {label}: {_ctx.time.monotonic() - start:.1f} sn\n")
        finally:
            with _ctx._lock:
                if _ctx._active_process is process:
                    _ctx._active_process = None


def _install_comfy(cancel):
    marker = _ctx.COMFY / ".pod-ready"
    if marker.exists() and marker.read_text() == _ctx.COMFY_REF:
        return False
    _ctx.COMFY.mkdir(parents=True, exist_ok=True)
    start = _ctx.time.monotonic()

    def stage_done(label, before):
        elapsed = _ctx.time.monotonic() - before
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"[timing] {label}: {elapsed:.1f} sn\n")

    before = _ctx.time.monotonic()
    models_link = _ctx.COMFY / "models"
    models_link_target = _ctx.os.readlink(models_link) if models_link.is_symlink() else None
    if models_link_target is not None:
        models_link.unlink()
    if not (_ctx.COMFY / ".git").is_dir():
        _ctx._command(["git", "init", str(_ctx.COMFY)], "ComfyUI klasörü", cancel=cancel)
    _ctx._command(["git", "fetch", "--depth", "1", "https://github.com/Comfy-Org/ComfyUI.git",
              _ctx.COMFY_REF], "ComfyUI indirmesi", cwd=_ctx.COMFY, cancel=cancel)
    _ctx._command(["git", "checkout", "--detach", "FETCH_HEAD"], "ComfyUI sürümü",
             cwd=_ctx.COMFY, cancel=cancel)
    if models_link_target is not None:
        if models_link.is_symlink():
            models_link.unlink()
        elif models_link.exists():
            _ctx.shutil.rmtree(models_link)
        models_link.symlink_to(models_link_target)
    stage_done("ComfyUI kodu", before)
    env = _ctx.ROOT / "comfy-venv"
    if env.exists():
        _ctx.shutil.rmtree(env)
    uv = _ctx.os.environ.get("UV_BIN", "uv")
    venv_cmd = [uv, "venv", "--python", _ctx.sys.executable, str(env)]
    _ctx._command(venv_cmd, "ComfyUI Python ortamı", cancel=cancel)
    pip = [uv, "pip", "install", "--python", str(env / "bin/python")]
    before = _ctx.time.monotonic()
    try:
        driver = _ctx.subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True, timeout=10).splitlines()[0].strip()
        # PyTorch 2.11 has no cu124 wheels. cu126 stays in CUDA 12.x and can
        # run on 12.4-capable drivers via NVIDIA minor-version compatibility;
        # ComfyUI disables its CUDA comfy-kitchen backend below cu130.
        cuda_wheel = _torch_cuda_wheel(driver)
    except (OSError, ValueError, IndexError, _ctx.subprocess.SubprocessError):
        cuda_wheel = "cu126"
    with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
        log.write(f"[comfy] PyTorch sürümü: {cuda_wheel}\n")
    _ctx._command(pip + ["--index-url", f"https://download.pytorch.org/whl/{cuda_wheel}",
                    "torch==2.11.0", "torchvision==0.26.0"],
             "GPU bağımlılıkları", cancel=cancel)
    stage_done("CUDA PyTorch", before)
    before = _ctx.time.monotonic()
    _ctx._command(pip + ["-r", str(_ctx.COMFY / "requirements.txt"), "transformers>=4.50.3,<5",
                    "huggingface-hub<1"], "ComfyUI bağımlılıkları", cancel=cancel)
    stage_done("ComfyUI Python paketleri", before)
    marker.write_text(_ctx.COMFY_REF)
    stage_done("Toplam ComfyUI hazırlığı", start)
    return True


def _gpu_memory():
    try:
        info = _ctx.subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=10)
        return int(info.splitlines()[0])
    except (OSError, ValueError, IndexError, _ctx.subprocess.SubprocessError):
        raise RuntimeError("NVIDIA GPU belleği tespit edilemedi.") from None


def _launch_comfy():
    if _ctx._comfy_process is not None and _ctx._comfy_process.poll() is None:
        return
    if is_colab_mode():
        profile = detect_hardware()
        if profile.tier == "cpu":
            raise RuntimeError(
                "GPU çalışma zamanı seçili değil: Colab menüsünden Çalışma Zamanı -> "
                "Çalışma zamanı türünü değiştir -> T4/L4/A100 GPU seçin."
            )
        args = []
        if profile.comfy_vram_flag:
            args.append(profile.comfy_vram_flag)
        if profile.comfy_extra_args:
            args.extend(profile.comfy_extra_args)
        if _ctx.os.environ.get("POD_COMFY_FP16_ACCUMULATION") == "1":
            args += ["--fast", "fp16_accumulation"]
        env = _ctx.os.environ.copy()
        if not env.get("PYTORCH_CUDA_ALLOC_CONF"):
            env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
        print(
            f"[pod-setup] ComfyUI ({profile.tier}): {profile.vram_total_mb} MiB VRAM, {' '.join(args)}",
            flush=True,
        )
        with (_ctx.ROOT / "comfyui.log").open("ab") as log:
            _ctx._comfy_process = _ctx.subprocess.Popen(
                [str(_ctx.ROOT / "comfy-venv/bin/python"), str(_ctx.COMFY / "main.py"),
                 "--listen", "127.0.0.1", "--port", "8188", *args],
                cwd=_ctx.COMFY, env=env, stdout=log, stderr=_ctx.subprocess.STDOUT)
        return
    vram = _ctx._gpu_memory()
    args = ["--reserve-vram", "1" if vram < 24576 else "1.5"]
    if vram < 12288:
        args += ["--lowvram"]
    if _ctx.os.environ.get("POD_COMFY_FP16_ACCUMULATION") == "1":
        args += ["--fast", "fp16_accumulation"]
    print(f"[pod-setup] ComfyUI: {vram} MiB VRAM, {' '.join(args)}", flush=True)
    with (_ctx.ROOT / "comfyui.log").open("ab") as log:
        _ctx._comfy_process = _ctx.subprocess.Popen(
            [str(_ctx.ROOT / "comfy-venv/bin/python"), str(_ctx.COMFY / "main.py"),
             "--listen", "127.0.0.1", "--port", "8188", *args],
            cwd=_ctx.COMFY, stdout=log, stderr=_ctx.subprocess.STDOUT)


def _wait_comfy(cancel):
    for _ in range(180):
        if cancel.is_set():
            raise _ctx.DownloadCancelled("ComfyUI hazırlığı iptal edildi.")
        if _ctx._comfy_process.poll() is not None:
            raise RuntimeError("ComfyUI başlatılamadı.")
        try:
            with _ctx.urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2):
                return
        except OSError:
            _ctx.time.sleep(1)
    _ctx._comfy_process.terminate()
    raise RuntimeError("ComfyUI hazır olma süresini aştı.")


def _llama_cuda_devices(target=None):
    target = _ctx.Path(target or _ctx.os.environ["LLAMA_SERVER_PATH"])
    try:
        result = _ctx.subprocess.run([str(target), "--list-devices"],
                                stdout=_ctx.subprocess.PIPE, stderr=_ctx.subprocess.STDOUT,
                                text=True, timeout=30, check=False)
        output = (result.stdout or "").strip()
        if result.returncode:
            output += ("\n" if output else "") + "[çıkış kodu: %d]" % result.returncode
        return output
    except _ctx.subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return (str(output).strip() + "\n" if output else "") + "[GPU listeleme 30 saniyede tamamlanmadı]"
    except OSError as exc:
        return "[GPU listeleme komutu başlatılamadı: %s: %s]" % (
            type(exc).__name__, str(exc)[:300])


def _record_llama_cuda_scan(output):
    """Record only the short device probe so GPU setup failures are diagnosable."""
    with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
        log.write("[llama] --list-devices çıktısı:\n")
        for line in (output or "[boş çıktı]")[:4000].splitlines():
            log.write("[llama] " + line + "\n")


def _download_llama_package(archive, name, expected, cancel, group="llama"):
    """Resume first; retry from scratch and then use GitHub's asset API."""
    def valid():
        if not archive.is_file() or not archive.stat().st_size:
            return False
        size = archive.stat().st_size
        _ctx._progress(group, "llama-server paketi doğrulanıyor", name=name,
                  downloaded=size, total=_ctx.LLAMA_RELEASE_ASSETS[name])
        with archive.open('rb') as stream:
            return _ctx.hashlib.file_digest(stream, 'sha256').hexdigest() == expected

    if valid():
        return
    direct = f"https://github.com/ggml-org/llama.cpp/releases/download/{_ctx.LLAMA_TAG}/{name}"
    asset = _ctx.LLAMA_RELEASE_ASSETS[name]
    api = f"https://api.github.com/repos/ggml-org/llama.cpp/releases/assets/{asset}"
    last_error = None
    for source, resume in ((direct, True), (direct, False), (api, False)):
        if not resume:
            archive.unlink(missing_ok=True)
        cmd = ["curl", "--fail", "--location", "--retry", "3", "--retry-all-errors",
               "--connect-timeout", "30", "--output", str(archive)]
        if resume:
            cmd.extend(["--continue-at", "-"])
        if source == api:
            cmd.extend(["--header", "Accept: application/octet-stream",
                        "--header", "User-Agent: RunPod-WebUI"])
        cmd.append(source)
        try:
            _ctx._command(cmd, "llama-server paketi", cancel=cancel,
                     progress={"group": group, "name": name, "path": str(archive),
                               "total": _ctx.LLAMA_RELEASE_ASSETS[name],
                               "stage": "llama-server paketi indiriliyor"})
        except _ctx.DownloadCancelled:
            raise
        except (OSError, RuntimeError) as exc:
            last_error = str(exc)
        else:
            if valid():
                return
            last_error = "İndirilen paketin bütünlüğü doğrulanamadı."
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write("[llama] Paket indirmesi tekrar denenecek: %s\n" % last_error)
    raise RuntimeError("llama-server paketi indirilemedi. %s Kurulum logunu kontrol edin." %
                       (last_error or "Bağlantı hatası."))


def _install_llama(cancel, group="llama"):
    llama = _ctx.ROOT / "llama"
    marker = llama / ".pod-ready"
    target = _ctx.Path(_ctx.os.environ["LLAMA_SERVER_PATH"])
    if marker.exists() and marker.read_text() == _ctx.LLAMA_TAG:
        devices = _ctx._llama_cuda_devices(target)
        if _ctx.re.search(r"(?m)^\s*CUDA0:", devices):
            return False
        marker.unlink(missing_ok=True)
        _ctx.shutil.rmtree(llama, ignore_errors=True)
        target.unlink(missing_ok=True)
    llama.mkdir(parents=True, exist_ok=True)
    for name, expected in _ctx.LLAMA_RELEASE.items():
        archive = _ctx.ROOT / name
        _ctx._download_llama_package(archive, name, expected, cancel, group=group)
        with _ctx.tarfile.open(archive) as package:
            package.extractall(llama, filter="data")
        archive.unlink()
    binary = next(llama.rglob("llama-server"), None)
    if binary is None:
        raise RuntimeError("llama-server pakette bulunamadı.")
    # The upstream runtime archive has its own top-level directory.
    runtime = next(llama.rglob("libcudart.so.12"), None)
    if runtime is None:
        raise RuntimeError("llama-server CUDA çalışma kitaplığı pakette bulunamadı.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    target.write_text(
        f'#!/bin/sh\nexport LD_LIBRARY_PATH="{binary.parent}:{runtime.parent}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        f'exec "{binary}" "$@"\n',
        encoding="utf-8",
    )
    target.chmod(0o755)
    _ctx._command([str(target), "--version"], "llama-server doğrulaması", cancel=cancel)
    devices = _ctx._llama_cuda_devices(target)
    _ctx._record_llama_cuda_scan(devices)
    if not _ctx.re.search(r"(?m)^\s*CUDA0:", devices):
        detail = (devices or "llama-server cihaz listesi döndürmedi.").strip()[-1200:]
        raise RuntimeError("llama-server CUDA0 aygıtını göremedi; CPU ile yavaş çalışması "
                           "engellendi. Tanı: " + detail)
    with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
        log.write("[llama] GPU aygıtı doğrulandı: " +
                  next(line.strip() for line in devices.splitlines()
                       if line.lstrip().startswith("CUDA0:")) + "\n")
    marker.write_text(_ctx.LLAMA_TAG)
    return True


def _tree_size(directory):
    total = 0
    if not directory.exists():
        return 0
    for root, _, files in _ctx.os.walk(directory):
        for filename in files:
            try:
                total += _ctx.os.path.getsize(_ctx.os.path.join(root, filename))
            except OSError:
                pass
    return total


def _process_io_bytes(pid):
    """Count actual process I/O, including Xet network reads, when available."""
    try:
        values = {}
        for line in _ctx.Path('/proc/%d/io' % pid).read_text().splitlines():
            key, value = line.split(':', 1)
            if key in ('rchar', 'wchar'):
                values[key] = int(value.strip())
        return values['rchar'] + values['wchar']
    except (OSError, KeyError, ValueError):
        return None
