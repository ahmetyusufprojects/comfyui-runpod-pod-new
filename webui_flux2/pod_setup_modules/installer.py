"""RunPod setup installer operations.

Shared runtime state and public compatibility API live in pod_setup.
"""

import pod_setup as _ctx

class DownloadCancelled(RuntimeError):
    pass


def _torch_cuda_wheel(driver_version=None):
    """Pick the PyTorch wheel matching the host driver branch.

    Driver >=580 supports CUDA 13 wheels (cu130); 570-579 maps to the
    CUDA 12.8 wheels (cu128, the branch those drivers ship with);
    older branches fall back to cu126, which runs on CUDA 12.4-capable
    drivers via NVIDIA minor-version compatibility. POD_TORCH_CUDA_WHEEL
    overrides the choice for manual recovery.
    """
    override = getattr(getattr(_ctx, "os", None), "environ", {}).get("POD_TORCH_CUDA_WHEEL", "")
    if override in ("cu126", "cu128", "cu129", "cu130"):
        return override
    if driver_version is None:
        try:
            driver_version = _ctx.subprocess.check_output(
                ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                text=True, timeout=10).splitlines()[0].strip()
        except Exception:
            return "cu126"
    branch = int(str(driver_version).split(".")[0])
    if branch >= 580:
        return "cu130"
    if branch >= 570:
        return "cu128"
    return "cu126"


def _torch_smoke(python_path):
    """True when the venv's torch imports and sees the GPU."""
    try:
        result = _ctx.subprocess.run(
            [str(python_path), "-c",
             "import torch,sys; print(torch.__version__, torch.version.cuda, torch.cuda.is_available());"
             "sys.exit(0 if torch.cuda.is_available() else 3)"],
            stdout=_ctx.subprocess.PIPE, stderr=_ctx.subprocess.STDOUT,
            text=True, timeout=180)
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"[comfy] torch smoke ({result.returncode}): {(result.stdout or '').strip()[:300]}\n")
        return result.returncode == 0
    except Exception as exc:
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"[comfy] torch smoke hatası: {exc}\n")
        return False


def _comfy_kitchen_cuda_ext(venv_dir):
    """Locate comfy-kitchen's compiled CUDA extension inside comfy-venv."""
    from pathlib import Path as _Path

    matches = sorted(_Path(venv_dir).glob(
        "lib/python*/site-packages/comfy_kitchen/backends/cuda/_C*.so"))
    return matches[0] if matches else None


def _disable_incompatible_comfy_kitchen_cuda(cuda_wheel):
    """Rename the CUDA 13.0-built comfy-kitchen ext unless torch is cu130.

    comfy-kitchen 0.2.37's Sage int8_attention ignores ComfyUI's cu130
    registry gate and reports available on cu126 installs, so its kernel
    dies on pre-580 drivers with 'CUDA driver version is insufficient
    for CUDA runtime version'. Without the .so, is_available() is False
    and ComfyUI falls back to optimized SDPA.
    """
    if cuda_wheel == "cu130":
        return False
    ext = _comfy_kitchen_cuda_ext(_ctx.ROOT / "comfy-venv")
    if ext is None or not ext.is_file():
        return False
    ext.rename(ext.with_name(ext.name + ".disabled"))
    print(f"[pod-setup] comfy-kitchen CUDA eklentisi devre dışı: {cuda_wheel} "
          "(Sage int8 CUDA 13.0 sürücüsü istiyor)", flush=True)
    return True


def _reconcile_comfy_kitchen_cuda():
    """Re-apply the driver-based ext policy before every ComfyUI launch.

    Existing pods keep their comfy-venv across app updates and
    _install_comfy is skipped via the .pod-ready marker, so the fix
    has to land here to reach running pods without a reset.
    """
    try:
        driver = _ctx.subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True, timeout=10).splitlines()[0].strip()
        cuda_wheel = _torch_cuda_wheel(driver)
    except (OSError, ValueError, IndexError, _ctx.subprocess.SubprocessError):
        cuda_wheel = "cu126"
    return _disable_incompatible_comfy_kitchen_cuda(cuda_wheel)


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
            return
    _ctx._stop_process(process)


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


def _install_custom_nodes(group, cancel):
    """Install pinned optional ComfyUI nodes only when their model group is requested."""
    item = _ctx.CATALOG[group]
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
        except Exception:
            if was_running:
                try:
                    _ctx._launch_comfy()
                except Exception:
                    pass
            raise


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
                _ctx._install_comfy(cancel_event)
                _ctx._install_custom_nodes(group, cancel_event)
                if cancel_event.is_set():
                    raise _ctx.DownloadCancelled("ComfyUI hazırlığı iptal edildi.")
                _ctx._progress(group, "ComfyUI başlatılıyor")
                _ctx._launch_comfy()
            elif item["engine"] == "translation":
                _ctx._progress(group, "Çeviri çalışma ortamı hazırlanıyor")
                _ctx._install_comfy(cancel_event)
            elif item["engine"] == "llama":
                _ctx._progress(group, "llama-server CUDA sürücüsü kontrol ediliyor")
                _ctx._install_llama(cancel_event, group=group)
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


_COMFY_BUNDLE_REPO_DEFAULT = "ahhmet0678/comfyui-linux-portable"
_COMFY_BUNDLE_TIERS = ("cu126", "cu128", "cu130")


def _bundle_env(name):
    environ = getattr(getattr(_ctx, "os", None), "environ", None) or {}
    return environ.get(name, "") or ""


def _comfy_bundle_enabled():
    return _bundle_env("POD_COMFY_BUNDLE").lower() not in ("0", "false", "no", "off")


def _comfy_bundle_repo():
    return _bundle_env("POD_COMFY_BUNDLE_REPO") or _COMFY_BUNDLE_REPO_DEFAULT


def _comfy_bundle_manifest_url(repo=None):
    repo = repo or _comfy_bundle_repo()
    return f"https://huggingface.co/datasets/{repo}/resolve/main/manifest.json"


def _bundle_log(message):
    """Best-effort progress line; bundle problems must never break fallback."""
    try:
        print(f"[pod-setup] comfy bundle: {message}", flush=True)
    except Exception:
        pass
    try:
        root = _ctx.ROOT
        root.mkdir(parents=True, exist_ok=True)
        with (root / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"[comfy-bundle] {message}\n")
    except Exception:
        pass


def _select_comfy_bundle(manifest, tier, comfy_ref):
    """Pure: manifest entry for tier, only when comfy_ref matches exactly."""
    if tier not in _COMFY_BUNDLE_TIERS or not isinstance(manifest, dict):
        return None
    if manifest.get("comfy_ref") != comfy_ref:
        return None
    bundles = manifest.get("bundles")
    if not isinstance(bundles, dict):
        return None
    entry = bundles.get(tier)
    if not isinstance(entry, dict) or not entry.get("file"):
        return None
    if entry.get("tier") not in (None, tier):
        return None
    return {
        "file": entry["file"],
        "tier": tier,
        "sha256": entry.get("sha256"),
        "size": entry.get("size"),
    }


def _comfy_bundle_plan(manifest, tier, comfy_ref, override_url=None, repo=None):
    """Pure: {url, sha256, size, tier, file} for the bundle, or None (skip)."""
    if tier not in _COMFY_BUNDLE_TIERS:
        return None
    if override_url:
        name = override_url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        return {"url": override_url, "sha256": None, "size": None,
                "tier": tier, "file": name or f"comfy-portable-{tier}.tar.zst"}
    entry = _select_comfy_bundle(manifest, tier, comfy_ref)
    if entry is None:
        return None
    repo = repo or _comfy_bundle_repo()
    path = entry["file"]
    if path.startswith(("http://", "https://")):
        url = path
    else:
        quoted = "/".join(_ctx.urllib.parse.quote(part)
                          if getattr(_ctx, "urllib", None) else part
                          for part in str(path).split("/"))
        url = f"https://huggingface.co/datasets/{repo}/resolve/main/{quoted}"
    name = str(path).rstrip("/").rsplit("/", 1)[-1]
    return {"url": url, "sha256": entry.get("sha256"), "size": entry.get("size"),
            "tier": tier, "file": name}


def _tar_member_is_safe(name):
    """Pure path-traversal guard for tar member names."""
    if not name or name.startswith(("/", "\\")):
        return False
    parts = [part for part in str(name).replace("\\", "/").split("/") if part not in ("", ".")]
    return bool(parts) and ".." not in parts


def _tar_members_are_safe(names):
    return all(_tar_member_is_safe(name) for name in names)


def _fetch_comfy_bundle_manifest(repo=None):
    url = _comfy_bundle_manifest_url(repo)
    request = _ctx.urllib.request.Request(
        url, headers={"User-Agent": "RunPod-WebUI comfy-bundle"})
    with _ctx.urllib.request.urlopen(request, timeout=20) as response:
        return _ctx.json.loads(response.read().decode("utf-8"))


def _resolve_comfy_bundle(desired_wheel):
    override = _bundle_env("POD_COMFY_BUNDLE_URL")
    if override:
        plan = _comfy_bundle_plan(None, desired_wheel, getattr(_ctx, "COMFY_REF", ""),
                                  override_url=override)
        if plan is not None and _bundle_env("POD_COMFY_BUNDLE_SHA256"):
            plan["sha256"] = _bundle_env("POD_COMFY_BUNDLE_SHA256")
        return plan
    manifest = _fetch_comfy_bundle_manifest()
    return _comfy_bundle_plan(manifest, desired_wheel, _ctx.COMFY_REF)


def _bundle_sha256_ok(path, expected):
    if not expected or not path.is_file():
        return False
    with path.open("rb") as stream:
        try:
            digest = _ctx.hashlib.file_digest(stream, "sha256", _bufsize=8 * 1024 * 1024)
        except TypeError:
            stream.seek(0)
            digest = _ctx.hashlib.file_digest(stream, "sha256")
    return digest.hexdigest() == expected.lower()


def _download_comfy_bundle(plan, cancel):
    """Resumable download (aria2c like the model downloader, else curl)."""
    cache = _ctx.ROOT / "comfy-bundle-cache"
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / plan["file"]
    if plan.get("sha256") and _bundle_sha256_ok(dest, plan["sha256"]):
        return dest
    url = plan["url"]
    _bundle_log(f"indiriliyor: {plan['file']}")
    progress = {"group": getattr(_ctx, "_active", "") or "comfy",
                "name": plan["file"], "path": str(dest),
                "total": plan.get("size"), "stage": "ComfyUI paketi indiriliyor"}
    if _ctx.shutil.which("aria2c"):
        cmd = ["aria2c", "-x16", "-s16", "-k8M", "--continue=true", "--max-tries=6",
               "--retry-wait=5", "--timeout=30", "--connect-timeout=15",
               "--file-allocation=none", "--auto-file-renaming=false",
               "--allow-overwrite=false", "-d", str(dest.parent), "-o", dest.name]
        if plan.get("sha256"):
            cmd.append("--checksum=sha-256=" + plan["sha256"])
        token = _bundle_env("HF_TOKEN") or _bundle_env("HUGGING_FACE_HUB_TOKEN")
        if token:
            cmd.append("--header=Authorization: Bearer " + token)
        cmd.append(url)
    else:
        cmd = ["curl", "--fail", "--location", "--retry", "3", "--retry-all-errors",
               "--connect-timeout", "30", "-C", "-", "-o", str(dest), url]
    _ctx._command(cmd, "ComfyUI paketi", cancel=cancel, timeout=3600, progress=progress)
    if plan.get("sha256") and not _bundle_sha256_ok(dest, plan["sha256"]):
        dest.unlink(missing_ok=True)
        raise RuntimeError("ComfyUI paketi bütünlüğü doğrulanamadı (sha256).")
    return dest


def _extract_comfy_bundle(archive, dest, cancel):
    """Extract into dest; tar CLI preferred (cancellable), members guarded."""
    dest = _ctx.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    is_zst = str(archive).endswith(".zst")
    tar = _ctx.shutil.which("tar")
    if tar:
        list_cmd = [tar] + (["--zstd"] if is_zst else []) + ["-tf", str(archive)]
        result = _ctx.subprocess.run(list_cmd, capture_output=True, text=True, timeout=600)
        if result.returncode:
            raise RuntimeError("ComfyUI paketi listelenemedi.")
        if not _tar_members_are_safe(result.stdout.splitlines()):
            raise RuntimeError("ComfyUI paketinde güvensiz yol var.")
        extract_cmd = [tar] + (["--zstd"] if is_zst else []) + \
            ["-xf", str(archive), "-C", str(dest)]
        _ctx._command(extract_cmd, "ComfyUI paketi açılıyor", cancel=cancel, timeout=1800)
        return
    if is_zst:
        raise RuntimeError("tar/zstd bulunamadı; .tar.zst açılamıyor.")
    with _ctx.tarfile.open(archive) as package:
        for member in package.getmembers():
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled("ComfyUI paketi iptal edildi.")
            if not _tar_member_is_safe(member.name):
                raise RuntimeError("ComfyUI paketinde güvensiz yol var.")
        try:
            package.extractall(dest, filter="data")
        except TypeError:
            package.extractall(dest)


def _try_install_comfy_bundle(cancel, desired_wheel):
    """Fast path: download+extract the prebuilt tier bundle. True when the
    marker is written; False (after logging) means caller falls back to the
    clone+uv path unchanged. Cancellation always propagates."""
    if not _comfy_bundle_enabled():
        return False
    extracted = False
    models_target = None
    try:
        plan = _resolve_comfy_bundle(desired_wheel)
        if plan is None:
            _bundle_log(f"{desired_wheel} için uygun paket yok; klasik kuruluma geçiliyor.")
            return False
        _bundle_log(f"paket bulunuyor: {plan['file']} ({desired_wheel})")
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled("ComfyUI hazırlığı iptal edildi.")
        archive = _download_comfy_bundle(plan, cancel)
        env_dir = _ctx.ROOT / "comfy-venv"
        models_link = _ctx.COMFY / "models"
        if models_link.is_symlink():
            models_target = _ctx.os.readlink(models_link)
        if env_dir.exists():
            _ctx.shutil.rmtree(env_dir)
        extracted = True
        _extract_comfy_bundle(archive, _ctx.COMFY.parent, cancel)
        if models_target is not None:
            if models_link.is_symlink() or models_link.is_file():
                models_link.unlink()
            elif models_link.is_dir():
                _ctx.shutil.rmtree(models_link)
            models_link.symlink_to(models_target)
        if not (_ctx.COMFY / "main.py").is_file() or not (env_dir / "bin/python").is_file():
            raise RuntimeError("Paket beklenen ComfyUI/comfy-venv düzenini içermiyor.")
        if not _torch_smoke(env_dir / "bin/python"):
            raise RuntimeError("Paket torch CUDA duman testi başarısız oldu.")
        _disable_incompatible_comfy_kitchen_cuda(desired_wheel)
        (_ctx.COMFY / ".pod-ready").write_text(f"{_ctx.COMFY_REF}|{desired_wheel}")
        _bundle_log(f"paket kuruldu: {plan['file']}")
        return True
    except DownloadCancelled:
        raise
    except Exception as exc:
        _bundle_log(f"paket yolu başarısız ({type(exc).__name__}: {exc}); "
                    "klasik kuruluma geçiliyor.")
        if extracted:
            # Remove the partial extraction so the clone path's git checkout
            # cannot collide with untracked files; keep a models symlink.
            try:
                if models_target is not None and models_link.is_symlink():
                    models_link.unlink()
                if _ctx.COMFY.exists():
                    _ctx.shutil.rmtree(_ctx.COMFY)
                if (_ctx.ROOT / "comfy-venv").exists():
                    _ctx.shutil.rmtree(_ctx.ROOT / "comfy-venv")
                if models_target is not None:
                    _ctx.COMFY.mkdir(parents=True, exist_ok=True)
                    (_ctx.COMFY / "models").symlink_to(models_target)
            except Exception:
                pass
        return False


def _install_comfy(cancel):
    marker = _ctx.COMFY / ".pod-ready"
    # The marker records the torch wheel that passed the CUDA smoke test.
    # A wheel mismatch (new GPU/driver moved to another pod, legacy marker
    # without a wheel) forces a venv rebuild instead of silently reusing
    # an incompatible torch build.
    desired_wheel = _torch_cuda_wheel()
    if marker.exists() and marker.read_text().strip() == f"{_ctx.COMFY_REF}|{desired_wheel}":
        return
    if _try_install_comfy_bundle(cancel, desired_wheel):
        return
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
    _ctx._command([uv, "venv", "--python", _ctx.sys.executable, str(env)],
             "ComfyUI Python ortamı", cancel=cancel)
    pip = [uv, "pip", "install", "--python", str(env / "bin/python")]

    def _torch_smoke_ok():
        return _torch_smoke(env / "bin/python")

    def _install_torch(wheel):
        with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
            log.write(f"[comfy] PyTorch sürümü deneniyor: {wheel}\n")
        try:
            _ctx._command(pip + ["--index-url", f"https://download.pytorch.org/whl/{wheel}",
                            "torch==2.11.0", "torchvision==0.26.0"],
                     "GPU bağımlılıkları", cancel=cancel)
        except Exception as exc:
            with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
                log.write(f"[comfy] {wheel} kurulumu başarısız: {exc}\n")
            return False
        return _torch_smoke_ok()

    before = _ctx.time.monotonic()
    # PyTorch 2.11 has no cu124 wheels. cu126 stays in CUDA 12.x and can
    # run on 12.4-capable drivers via NVIDIA minor-version compatibility;
    # ComfyUI disables its CUDA comfy-kitchen backend below cu130, and
    # comfy-kitchen's Sage ext is CUDA 13.0-built too, so it is renamed
    # away below cu130 (see _disable_incompatible_comfy_kitchen_cuda).
    # If the driver-matched wheel fails its smoke test, fall back to
    # cu126 (broadest driver compatibility) once instead of shipping a
    # silently broken venv.
    cuda_wheel = None
    for candidate in dict.fromkeys([desired_wheel, "cu126"]):
        if _install_torch(candidate):
            cuda_wheel = candidate
            break
    if cuda_wheel is None:
        raise RuntimeError("PyTorch hiçbir CUDA tekerleğiyle GPU'da çalışmadı; setup.log'a bakın.")
    stage_done("CUDA PyTorch", before)
    before = _ctx.time.monotonic()
    _ctx._command(pip + ["-r", str(_ctx.COMFY / "requirements.txt"), "transformers>=4.50.3,<5",
                    "huggingface-hub<1"], "ComfyUI bağımlılıkları", cancel=cancel)
    stage_done("ComfyUI Python paketleri", before)
    # ComfyUI/custom requirements must not silently replace the verified
    # wheel (e.g. a default-PyPI torch rebuild); re-verify, reinstall if moved.
    if not _torch_smoke_ok() and not _install_torch(cuda_wheel):
        raise RuntimeError("Bağımlılık kurulumu sonrası torch CUDA doğrulaması başarısız oldu.")
    _disable_incompatible_comfy_kitchen_cuda(cuda_wheel)
    marker.write_text(f"{_ctx.COMFY_REF}|{cuda_wheel}")
    stage_done("Toplam ComfyUI hazırlığı", start)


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
    _reconcile_comfy_kitchen_cuda()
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
    """Segmented resume first; then retry with curl and GitHub's asset API.

    GitHub's release CDN throttles a single connection to well under 1 MiB/s
    from RunPod hosts while parallel range requests are served at full speed,
    so aria2c is preferred whenever it is installed. LLAMA_DOWNLOAD_MIRROR
    may point at a faster copy of the release files.
    """
    sizes = getattr(_ctx, "LLAMA_RELEASE_SIZES", None) or {}
    total = sizes.get(name) or _ctx.LLAMA_RELEASE_ASSETS[name]

    def valid():
        if not archive.is_file() or not archive.stat().st_size:
            return False
        size = archive.stat().st_size
        _ctx._progress(group, "llama-server paketi doğrulanıyor", name=name,
                  downloaded=size, total=total)
        with archive.open('rb') as stream:
            return _ctx.hashlib.file_digest(stream, 'sha256').hexdigest() == expected

    if valid():
        return
    direct = f"https://github.com/ggml-org/llama.cpp/releases/download/{_ctx.LLAMA_TAG}/{name}"
    asset = _ctx.LLAMA_RELEASE_ASSETS[name]
    api = f"https://api.github.com/repos/ggml-org/llama.cpp/releases/assets/{asset}"
    mirror = (_bundle_env("LLAMA_DOWNLOAD_MIRROR") or "").rstrip("/")
    mirrors = [f"{mirror}/{name}"] if mirror else []
    progress = {"group": group, "name": name, "path": str(archive),
                "total": total, "stage": "llama-server paketi indiriliyor"}
    last_error = None
    if _ctx.shutil.which("aria2c"):
        for source in mirrors + [direct]:
            cmd = ["aria2c", "-x16", "-s16", "-k8M", "--continue=true",
                   "--max-tries=6", "--retry-wait=5", "--timeout=30",
                   "--connect-timeout=15", "--file-allocation=none",
                   "--auto-file-renaming=false", "--allow-overwrite=false",
                   "--checksum=sha-256=" + expected,
                   "-d", str(archive.parent), "-o", archive.name, source]
            try:
                _ctx._command(cmd, "llama-server paketi", cancel=cancel, progress=progress)
            except _ctx.DownloadCancelled:
                raise
            except (OSError, RuntimeError) as exc:
                last_error = str(exc)
            else:
                if valid():
                    return
                last_error = "İndirilen paketin bütünlüğü doğrulanamadı."
                archive.unlink(missing_ok=True)
                _ctx.Path(str(archive) + ".aria2").unlink(missing_ok=True)
            with (_ctx.ROOT / "setup.log").open("a", encoding="utf-8") as log:
                log.write("[llama] aria2 indirmesi başarısız: %s\n" % last_error)
    attempts = [(url, True) for url in mirrors] + [(direct, True), (direct, False), (api, False)]
    for source, resume in attempts:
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
            _ctx._command(cmd, "llama-server paketi", cancel=cancel, progress=progress)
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
            return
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


def _process_write_bytes(pid):
    """Bytes written by the process (wchar only).

    For segmented (aria2) downloads the output file's length jumps to
    ~94% as soon as the last segment writes, so st_size is useless as a
    progress signal; wchar tracks the bytes actually written.
    """
    try:
        for line in _ctx.Path('/proc/%d/io' % pid).read_text().splitlines():
            key, value = line.split(':', 1)
            if key == 'wchar':
                return int(value.strip())
    except (OSError, KeyError, ValueError):
        return None
    return None
