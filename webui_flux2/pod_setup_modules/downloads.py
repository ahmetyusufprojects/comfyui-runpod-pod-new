"""RunPod setup downloads operations.

Shared runtime state and public compatibility API live in pod_setup.
"""

import os
from pathlib import Path
import re
import shutil
import threading
import time
import urllib.parse

import pod_setup as _ctx

try:
    from runtime_env import is_colab_mode
except ImportError:
    from ..runtime_env import is_colab_mode

try:
    from pod_setup_modules.http_priority import (
        is_http_busy,
        mark_http_activity,
        wait_for_http_idle,
    )
except ImportError:
    from .http_priority import (
        is_http_busy,
        mark_http_activity,
        wait_for_http_idle,
    )

_RETRY_BACKOFF_SECONDS = (5, 15, 30)
_GIB = 1024 * 1024 * 1024
_REAL_TIME_SLEEP = time.sleep
_FALLBACK_SYNC_LOCK = threading.Lock()
_FALLBACK_SYNC_QUEUE: list[dict] = []
_FALLBACK_SYNC_THREAD: threading.Thread | None = None
_FALLBACK_SYNC_CANCEL = threading.Event()
_FALLBACK_SYNC_STATE: dict = {
    "active": False,
    "waiting_for_downloads": False,
    "queued": [],
    "current_name": None,
    "copied": 0,
    "total": 0,
    "rate_mb_s": None,
    "error": None,
}


class _DriveSyncCancelled(Exception):
    """Internal signal raised when Drive sync is cancelled."""


def _which(binary: str) -> str | None:
    ctx_shutil = getattr(_ctx, "shutil", None)
    if ctx_shutil is not None and ctx_shutil is not shutil:
        found = ctx_shutil.which(binary)
        if found is not None:
            return found
    return shutil.which(binary)


_IONICE_PREFIX_CACHE: dict[str, list[str]] = {}


def _select_ionice_prefix(ionice_bin: str) -> list[str]:
    cached = _IONICE_PREFIX_CACHE.get(ionice_bin)
    if cached is not None:
        return list(cached)
    if not Path(ionice_bin).is_file():
        return [ionice_bin, "-c", "3"]
    for args in (["-c", "3"], ["-c", "2", "-n", "7"]):
        try:
            proc = _ctx.subprocess.run(
                [ionice_bin, *args, "true"],
                stdout=_ctx.subprocess.DEVNULL,
                stderr=_ctx.subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0:
                selected = [ionice_bin, *args]
                _IONICE_PREFIX_CACHE[ionice_bin] = selected
                return list(selected)
        except (OSError, _ctx.subprocess.SubprocessError):
            break
    _IONICE_PREFIX_CACHE[ionice_bin] = []
    return []


def _low_priority_cmd(cmd: list[str]) -> list[str]:
    """Prefix heavy background commands with idle I/O and low CPU priority on POSIX."""
    if os.name == "nt":
        return list(cmd)
    prefix: list[str] = []
    ionice_bin = _which("ionice")
    if ionice_bin:
        prefix.extend(_select_ionice_prefix(ionice_bin))
    nice_bin = _which("nice")
    if nice_bin:
        prefix.extend([nice_bin, "-n", "15"])
    return prefix + list(cmd)


def _invalidate_drive_cache(path=None) -> None:
    fn = getattr(_ctx, "invalidate_drive_archive_cache", None)
    if callable(fn):
        fn(path)
        return
    try:
        from pod_setup_modules.storage import invalidate_drive_archive_cache
    except ImportError:
        from .storage import invalidate_drive_archive_cache
    invalidate_drive_archive_cache(path)


def _disk_usage(path: Path):
    ctx_shutil = getattr(_ctx, "shutil", None)
    if ctx_shutil is not None and ctx_shutil is not shutil:
        return ctx_shutil.disk_usage(path)
    return shutil.disk_usage(path)


def _resolve_path_safe(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(path))


def _runtime_root() -> Path:
    root = getattr(_ctx, "ROOT", None)
    if root is not None:
        return Path(root)
    return Path(_ctx.os.environ.get("POD_RUNTIME_ROOT", "/opt/runtime"))


def _log_line(message: str) -> None:
    root = _runtime_root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "setup.log").open("a", encoding="utf-8") as log:
        log.write(message.rstrip("\n") + "\n")


def _hf_token_error_message() -> str:
    if is_colab_mode():
        return "Model erişim izni gerekiyor. Colab Secrets (🔑) bölümüne HF_TOKEN ekleyin."
    return "Model erişim izni gerekiyor. Pod’a HF_TOKEN ekleyin."


def _civitai_missing_token_message() -> str:
    if is_colab_mode():
        return "Moody Anima için Colab Secrets (🔑) bölümüne CIVITAI_TOKEN ekleyin."
    return "Moody Anima için Pod’a CIVITAI_TOKEN ekleyin."


def _civitai_rejected_token_message() -> str:
    if is_colab_mode():
        return "Civitai model erişimi reddedildi; Colab Secrets (🔑) bölümündeki CIVITAI_TOKEN ayarını kontrol edin."
    return "Civitai model erişimi reddedildi; Pod Secret ayarını kontrol edin."


def _drive_models_dir() -> Path | None:
    """Return the Google Drive cold archive models directory in Colab mode, if configured."""
    if not is_colab_mode():
        return None
    raw = (_ctx.os.environ.get("COLAB_DRIVE_MODELS_DIR") or "").strip()
    if not raw:
        return None
    return Path(raw)


def _sync_refs():
    lock = getattr(_ctx, "_drive_sync_lock", None)
    queue = getattr(_ctx, "_drive_sync_queue", None)
    state = getattr(_ctx, "_drive_sync_state", None)
    cancel_event = getattr(_ctx, "_drive_sync_cancel", None)
    if lock is not None and queue is not None and state is not None:
        return lock, queue, state, (cancel_event if cancel_event is not None else _FALLBACK_SYNC_CANCEL)
    return _FALLBACK_SYNC_LOCK, _FALLBACK_SYNC_QUEUE, _FALLBACK_SYNC_STATE, _FALLBACK_SYNC_CANCEL


def _downloads_busy() -> bool:
    """Return True when normal model installation/download queue has active or queued work."""
    lock = getattr(_ctx, "_lock", None)
    if lock is not None:
        with lock:
            return bool(getattr(_ctx, "_active", None) or getattr(_ctx, "_queue", None))
    return bool(getattr(_ctx, "_active", None) or getattr(_ctx, "_queue", None))


def drive_sync_status() -> dict:
    """Return a snapshot of the background SSD -> Google Drive archive sync worker."""
    lock, _queue, state, _cancel = _sync_refs()
    with lock:
        return {
            "active": bool(state.get("active")),
            "waiting_for_downloads": bool(state.get("waiting_for_downloads")),
            "queued": list(state.get("queued") or []),
            "current_name": state.get("current_name"),
            "copied": int(state.get("copied") or 0),
            "total": int(state.get("total") or 0),
            "rate_mb_s": state.get("rate_mb_s"),
            "error": state.get("error"),
        }


def _reset_sync_state(state: dict, *, keep_error: bool = False) -> None:
    err = state.get("error") if keep_error else None
    state["active"] = False
    state["waiting_for_downloads"] = False
    state["queued"] = []
    state["current_name"] = None
    state["copied"] = 0
    state["total"] = 0
    state["rate_mb_s"] = None
    state["error"] = err
    state.pop("_tmp_dest", None)


def _clear_sync_thread() -> None:
    global _FALLBACK_SYNC_THREAD
    if hasattr(_ctx, "_drive_sync_thread"):
        _ctx._drive_sync_thread = None
    else:
        _FALLBACK_SYNC_THREAD = None


def _wait_for_downloads_or_cancel(lock, state: dict, cancel_event: threading.Event, poll_interval: float = 0.2) -> bool:
    """Yield until normal downloads finish or Drive sync is cancelled. Returns True if cancelled."""
    while _downloads_busy():
        with lock:
            state["active"] = True
            state["waiting_for_downloads"] = True
            state["rate_mb_s"] = None
        if cancel_event.wait(poll_interval):
            return True
    with lock:
        state["waiting_for_downloads"] = False
    return cancel_event.is_set()


def _stop_drive_subprocess(proc) -> None:
    stop_fn = getattr(_ctx, "_stop_process", None)
    if callable(stop_fn):
        try:
            stop_fn(proc)
        except Exception:
            pass
    if hasattr(proc, "poll") and proc.poll() is None and hasattr(proc, "terminate"):
        try:
            proc.terminate()
        except OSError:
            pass


def _copy_to_drive(source: Path, dest: Path, file: dict, lock, state: dict, cancel_event: threading.Event) -> None:
    if not source.is_file():
        return
    tmp_dest = dest.with_name(dest.name + ".tmp")
    with lock:
        state["_tmp_dest"] = str(tmp_dest)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        copied = 0
        previous_copied = 0
        last_report = time.monotonic()
        with source.open("rb") as src_stream, tmp_dest.open("wb") as dst_stream:
            while True:
                if cancel_event.is_set():
                    raise _DriveSyncCancelled()
                if _downloads_busy():
                    if _wait_for_downloads_or_cancel(lock, state, cancel_event):
                        raise _DriveSyncCancelled()
                    last_report = time.monotonic()
                    previous_copied = copied
                if is_http_busy():
                    dst_stream.flush()
                    if wait_for_http_idle(stop_event=cancel_event):
                        raise _DriveSyncCancelled()
                    last_report = time.monotonic()
                    previous_copied = copied
                chunk = src_stream.read(_VERIFY_CHUNK_SIZE)
                if not chunk:
                    break
                dst_stream.write(chunk)
                copied += len(chunk)
                now = time.monotonic()
                if now - last_report >= 0.5:
                    rate = max(0, copied - previous_copied) / max(now - last_report, 0.001) / (1024 * 1024)
                    with lock:
                        state["copied"] = copied
                        state["rate_mb_s"] = round(rate, 2)
                    last_report = now
                    previous_copied = copied
                _REAL_TIME_SLEEP(0.01)
            dst_stream.flush()
        if cancel_event.is_set():
            raise _DriveSyncCancelled()
        os.replace(tmp_dest, dest)
        _write_verification(dest, file)
        _invalidate_drive_cache(dest)
        with lock:
            state["copied"] = copied
        _log_line(f"[pod-setup] Drive arşivine yedeklendi: {file['name']}")
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        raise
    finally:
        with lock:
            state.pop("_tmp_dest", None)


def _remote_source_spec(file: dict) -> tuple[str, dict[str, str] | None]:
    source_type = file.get("source") or "hf"
    if source_type == "civitai":
        token = (_ctx.os.environ.get("CIVITAI_TOKEN") or "").strip()
        if not token or token.startswith("{{"):
            raise RuntimeError(_civitai_missing_token_message())
        host = file.get("host", "civitai.com")
        if host not in _ctx._CIVITAI_HOSTS:
            host = "civitai.com"
        if host.startswith("www."):
            host = host[4:]
        url = f"https://{host}/api/download/models/{int(file['version'])}"
        return url, {"Authorization": f"Bearer {token}"}
    if source_type == "url":
        return str(file["url"]), None
    token = (_ctx.os.environ.get("HF_TOKEN") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token and not token.startswith("{{") else None
    return _hf_resolve_url(file), headers


def _drive_aria2_download(
    url: str,
    tmp_dest: Path,
    file: dict,
    lock,
    state: dict,
    cancel_event: threading.Event,
    headers: dict[str, str] | None = None,
) -> bool:
    aria2c_bin = _which("aria2c")
    if not aria2c_bin or not is_colab_mode():
        return False
    tmp_dest.parent.mkdir(parents=True, exist_ok=True)
    runtime_root = _runtime_root()
    runtime_root.mkdir(parents=True, exist_ok=True)
    cmd = [
        aria2c_bin, "-x", "16", "-s", "16", "-k", "8M",
        "--min-split-size=8M", "--file-allocation=none",
        "--disk-cache=32M",
        "--continue=true", "--max-tries=6", "--retry-wait=5",
        "--auto-file-renaming=false", "--allow-overwrite=true",
        "--console-log-level=warn", "--summary-interval=0",
        "-d", str(tmp_dest.parent), "-o", tmp_dest.name,
    ]
    for key, value in (headers or {}).items():
        cmd.extend(["--header", f"{key}: {value}"])
    cmd.append(url)
    cmd = _low_priority_cmd(cmd)

    while True:
        if cancel_event.is_set():
            raise _DriveSyncCancelled()
        if _downloads_busy():
            if _wait_for_downloads_or_cancel(lock, state, cancel_event):
                raise _DriveSyncCancelled()
        if is_http_busy():
            if wait_for_http_idle(stop_event=cancel_event):
                raise _DriveSyncCancelled()
        previous_time = time.monotonic()
        previous_size = tmp_dest.stat().st_size if tmp_dest.exists() else 0
        process = None
        yielded = False
        try:
            with (runtime_root / "setup.log").open("ab") as log:
                process = _ctx.subprocess.Popen(
                    cmd,
                    stdin=_ctx.subprocess.DEVNULL,
                    stdout=log,
                    stderr=_ctx.subprocess.STDOUT,
                    cwd=runtime_root,
                    start_new_session=True,
                )
                while process.poll() is None:
                    if cancel_event.is_set():
                        _stop_drive_subprocess(process)
                        raise _DriveSyncCancelled()
                    if _downloads_busy():
                        _stop_drive_subprocess(process)
                        yielded = True
                        break
                    cancel_event.wait(0.5)
                    size = tmp_dest.stat().st_size if tmp_dest.exists() else 0
                    now = time.monotonic()
                    rate = max(0, size - previous_size) / max(now - previous_time, 0.001) / (1024 * 1024)
                    with lock:
                        state["copied"] = size
                        state["rate_mb_s"] = round(rate, 2)
                    previous_time, previous_size = now, size
        except _DriveSyncCancelled:
            raise
        except OSError:
            return False
        if yielded:
            continue
        if cancel_event.is_set():
            raise _DriveSyncCancelled()
        if process is None or process.returncode != 0:
            tmp_dest.with_name(tmp_dest.name + ".aria2").unlink(missing_ok=True)
            return False
        tmp_dest.with_name(tmp_dest.name + ".aria2").unlink(missing_ok=True)
        return True


def _drive_urllib_download(
    url: str,
    tmp_dest: Path,
    file: dict,
    lock,
    state: dict,
    cancel_event: threading.Event,
    headers: dict[str, str] | None = None,
) -> None:
    helper = """import json, os, sys, urllib.error, urllib.request
c=json.loads(sys.stdin.read()); offset=os.path.getsize(c['part']) if os.path.exists(c['part']) else 0
headers={'User-Agent':'Mozilla/5.0','Accept-Encoding':'identity'}
if offset: headers['Range']='bytes=%d-' % offset
request=urllib.request.Request(c['url'], headers=headers)
for k, v in (c.get('headers') or {}).items():
    request.add_unredirected_header(k, v)
try:
    with urllib.request.urlopen(request, timeout=30) as response:
        append=bool(offset and response.status==206)
        with open(c['part'], 'ab' if append else 'wb') as output:
            while True:
                chunk=response.read(1024*1024)
                if not chunk: break
                output.write(chunk)
except urllib.error.HTTPError as error:
    print('HTTP %d' % error.code, flush=True)
    if error.code == 416: sys.exit(43)
    if error.code in (429, 502, 503): sys.exit(44)
    sys.exit(42 if error.code in (401, 403) else 1)
except Exception:
    print('download failed', flush=True); sys.exit(1)
"""
    runtime_root = _runtime_root()
    runtime_root.mkdir(parents=True, exist_ok=True)
    payload = _ctx.json.dumps({"url": url, "part": str(tmp_dest), "headers": headers or {}}).encode("utf-8")

    for attempt in range(len(_RETRY_BACKOFF_SECONDS) + 1):
        while True:
            if cancel_event.is_set():
                raise _DriveSyncCancelled()
            if _downloads_busy():
                if _wait_for_downloads_or_cancel(lock, state, cancel_event):
                    raise _DriveSyncCancelled()
            if is_http_busy():
                if wait_for_http_idle(stop_event=cancel_event):
                    raise _DriveSyncCancelled()
            previous_time = time.monotonic()
            previous_size = tmp_dest.stat().st_size if tmp_dest.exists() else 0
            yielded = False
            with (runtime_root / "setup.log").open("ab") as log:
                process = _ctx.subprocess.Popen(
                    _low_priority_cmd([_ctx.sys.executable, "-c", helper]),
                    stdin=_ctx.subprocess.PIPE,
                    stdout=log,
                    stderr=_ctx.subprocess.STDOUT,
                    cwd=runtime_root,
                    start_new_session=True,
                )
                process.stdin.write(payload)
                process.stdin.close()
                while process.poll() is None:
                    if cancel_event.is_set():
                        _stop_drive_subprocess(process)
                        raise _DriveSyncCancelled()
                    if _downloads_busy():
                        _stop_drive_subprocess(process)
                        yielded = True
                        break
                    cancel_event.wait(0.5)
                    size = tmp_dest.stat().st_size if tmp_dest.exists() else 0
                    now = time.monotonic()
                    rate = max(0, size - previous_size) / max(now - previous_time, 0.001) / (1024 * 1024)
                    with lock:
                        state["copied"] = size
                        state["rate_mb_s"] = round(rate, 2)
                    previous_time, previous_size = now, size
            if yielded:
                continue
            break

        if cancel_event.is_set():
            raise _DriveSyncCancelled()
        rc = int(process.returncode or 0)
        if rc == 44 and attempt < len(_RETRY_BACKOFF_SECONDS):
            if cancel_event.wait(_RETRY_BACKOFF_SECONDS[attempt]):
                raise _DriveSyncCancelled()
            continue
        if rc == 42:
            source_type = file.get("source") or "hf"
            raise RuntimeError(_civitai_rejected_token_message() if source_type == "civitai" else _hf_token_error_message())
        if rc not in (0, 43):
            raise RuntimeError(f"Drive indirmesi başarısız oldu (kod {rc}).")
        return


def _download_remote_to_drive(dest: Path, file: dict, lock, state: dict, cancel_event: threading.Event) -> None:
    url, headers = _remote_source_spec(file)
    tmp_dest = dest.with_name(dest.name + ".tmp")
    with lock:
        state["_tmp_dest"] = str(tmp_dest)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        used_aria2 = _drive_aria2_download(url, tmp_dest, file, lock, state, cancel_event, headers=headers)
        if not used_aria2:
            _drive_urllib_download(url, tmp_dest, file, lock, state, cancel_event, headers=headers)
        if cancel_event.is_set():
            raise _DriveSyncCancelled()
        if not _call_valid_model(tmp_dest, file, cancel=cancel_event, group="drive_sync"):
            raise RuntimeError("Model dosyasının bütünlüğü doğrulanamadı.")
        os.replace(tmp_dest, dest)
        _write_verification(dest, file)
        _invalidate_drive_cache(dest)
        final_size = dest.stat().st_size if dest.is_file() else int(file.get("size") or 0)
        with lock:
            state["copied"] = final_size
        _log_line(f"[pod-setup] Drive arşivine indirildi: {file['name']}")
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        tmp_dest.with_name(tmp_dest.name + ".aria2").unlink(missing_ok=True)
        raise
    finally:
        with lock:
            state.pop("_tmp_dest", None)


def _drive_sync_worker() -> None:
    lock, queue, state, cancel_event = _sync_refs()
    while True:
        with lock:
            if cancel_event.is_set() or not queue:
                queue.clear()
                _reset_sync_state(state, keep_error=not cancel_event.is_set())
                _clear_sync_thread()
                return
            next_name = queue[0]["name"]
            queued_rest = [item["name"] for item in queue[1:]]

        if _downloads_busy():
            with lock:
                state["active"] = True
                state["waiting_for_downloads"] = True
                state["current_name"] = next_name
                state["queued"] = queued_rest
                state["rate_mb_s"] = None
            if _wait_for_downloads_or_cancel(lock, state, cancel_event):
                with lock:
                    queue.clear()
                    _reset_sync_state(state)
                    _clear_sync_thread()
                return

        if is_http_busy():
            with lock:
                state["active"] = True
                state["current_name"] = next_name
                state["queued"] = queued_rest
                state["rate_mb_s"] = None
            if wait_for_http_idle(stop_event=cancel_event):
                with lock:
                    queue.clear()
                    _reset_sync_state(state)
                    _clear_sync_thread()
                return

        with lock:
            if cancel_event.is_set() or not queue:
                queue.clear()
                _reset_sync_state(state, keep_error=not cancel_event.is_set())
                _clear_sync_thread()
                return
            job = queue.pop(0)
            mode = job.get("mode") or "copy"
            source = Path(job["source"]) if job.get("source") else None
            dest = Path(job["dest"])
            file = job["file"]
            total = (
                source.stat().st_size
                if mode == "copy" and source is not None and source.is_file()
                else int(file.get("size") or 0)
            )
            state["active"] = True
            state["waiting_for_downloads"] = False
            state["queued"] = [item["name"] for item in queue]
            state["current_name"] = job["name"]
            state["copied"] = 0
            state["total"] = total
            state["rate_mb_s"] = None
            state["error"] = None

        try:
            if mode == "remote":
                _download_remote_to_drive(dest, file, lock, state, cancel_event)
            elif source is not None:
                _copy_to_drive(source, dest, file, lock, state, cancel_event)
        except _DriveSyncCancelled:
            with lock:
                queue.clear()
                _reset_sync_state(state)
                _clear_sync_thread()
            _log_line(f"[pod-setup] Drive arşivi aktarımı iptal edildi: {job['name']}")
            return
        except Exception as exc:
            with lock:
                state["error"] = f"{job['name']}: {type(exc).__name__}"
            _log_line(f"[pod-setup] UYARI: Drive arşivine yedeklenemedi ({job['name']}: {type(exc).__name__}).")


def _enqueue_drive_job(job: dict) -> bool:
    lock, queue, state, cancel_event = _sync_refs()
    file = job["file"]
    job_key = (file["dir"], file["name"])
    with lock:
        if state.get("active") and state.get("current_name") == file["name"]:
            return False
        if any((item["file"]["dir"], item["file"]["name"]) == job_key for item in queue):
            return False
        queue.append(job)
        state["queued"] = [item["name"] for item in queue]
        current_thread = getattr(_ctx, "_drive_sync_thread", _FALLBACK_SYNC_THREAD)
        if current_thread is None or not current_thread.is_alive():
            cancel_event.clear()
            worker = threading.Thread(target=_drive_sync_worker, name="colab-drive-sync", daemon=True)
            if hasattr(_ctx, "_drive_sync_thread"):
                _ctx._drive_sync_thread = worker
            else:
                globals()["_FALLBACK_SYNC_THREAD"] = worker
            worker.start()
    return True


def _enqueue_drive_sync(source_path: Path, file: dict) -> bool:
    """Queue a non-blocking background copy from local SSD to Google Drive archive."""
    if not is_colab_mode():
        return False
    if _ctx.os.environ.get("PERSIST_MODELS_ON_DRIVE", "1") == "0":
        return False
    drive_dir = _drive_models_dir()
    if drive_dir is None:
        return False
    dest = drive_dir / file["dir"] / file["name"]
    if _resolve_path_safe(dest) == _resolve_path_safe(source_path):
        return False
    if dest.is_file() and _size_matches(dest, file) and _model_verified(dest, file):
        return False
    return _enqueue_drive_job({
        "mode": "copy",
        "source": str(source_path),
        "dest": str(dest),
        "file": dict(file),
        "name": file["name"],
    })


def _auto_enqueue_drive_sync(source_path: Path, file: dict) -> bool:
    """Enqueue background Drive sync after SSD download only when explicitly enabled."""
    if _ctx.os.environ.get("COLAB_AUTO_SYNC_MODELS_TO_DRIVE", "0") != "1":
        return False
    return _enqueue_drive_sync(source_path, file)


def cancel_drive_sync() -> dict:
    """Cancel any active or queued Drive sync/download and clean up temporary files."""
    lock, queue, state, cancel_event = _sync_refs()
    cancel_event.set()
    with lock:
        queue.clear()
        state["queued"] = []
        state["waiting_for_downloads"] = False
        tmp_path = state.get("_tmp_dest")
        worker = getattr(_ctx, "_drive_sync_thread", _FALLBACK_SYNC_THREAD)
    if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
        worker.join(timeout=2.0)
    if tmp_path:
        Path(tmp_path).unlink(missing_ok=True)
        Path(str(tmp_path) + ".aria2").unlink(missing_ok=True)
    with lock:
        _reset_sync_state(state)
    _invalidate_drive_cache()
    return drive_sync_status()


def save_group_to_drive(group_id: str) -> dict:
    """Archive a model group to Google Drive (from local SSD or directly from remote)."""
    catalog = getattr(_ctx, "CATALOG", None) or {}
    if not group_id or group_id not in catalog:
        raise ValueError(f"Bilinmeyen model grubu: {group_id}")
    if not is_colab_mode():
        raise RuntimeError("Drive arşivi yalnızca Colab ortamında kullanılabilir.")
    drive_dir = _drive_models_dir()
    if drive_dir is None:
        raise RuntimeError("COLAB_DRIVE_MODELS_DIR tanımlı değil.")
    try:
        drive_dir.mkdir(parents=True, exist_ok=True)
        if not os.access(drive_dir, os.W_OK):
            raise RuntimeError("Google Drive model dizini yazılabilir değil.")
    except OSError as exc:
        raise RuntimeError(f"Google Drive model dizini hazırlanamadı: {exc}") from exc

    group = catalog[group_id]
    models_root = Path(getattr(_ctx, "MODELS", _runtime_root() / "ComfyUI" / "models"))
    queued: list[str] = []
    skipped: list[str] = []
    for file in group.get("files") or []:
        dest = drive_dir / file["dir"] / file["name"]
        if dest.is_file() and _size_matches(dest, file) and _model_verified(dest, file):
            skipped.append(file["name"])
            continue
        local_source = models_root / file["dir"] / file["name"]
        if (
            _resolve_path_safe(dest) != _resolve_path_safe(local_source)
            and local_source.is_file()
            and _size_matches(local_source, file)
            and _model_verified(local_source, file)
        ):
            _enqueue_drive_job({
                "mode": "copy",
                "source": str(local_source),
                "dest": str(dest),
                "file": dict(file),
                "name": file["name"],
            })
        else:
            _enqueue_drive_job({
                "mode": "remote",
                "source": None,
                "dest": str(dest),
                "file": dict(file),
                "name": file["name"],
            })
        queued.append(file["name"])
    return {"group": group_id, "queued": queued, "skipped": skipped}


def _stage_from_drive(drive_source: Path, target: Path, file: dict, cancel, group: str) -> bool:
    """Copy a model file from Google Drive archive to local SSD with progress and single-pass verification."""
    if not drive_source.is_file() or not _size_matches(drive_source, file):
        return False
    verified_fn = getattr(_ctx, "_model_verified", _model_verified)
    drive_verified = bool(verified_fn(drive_source, file))
    expected = (file.get("sha256") or "").strip().lower()
    verify_sha256 = bool(expected) and not drive_verified

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = target.with_name(target.name + ".tmp")
    total = drive_source.stat().st_size
    copied = 0
    previous_copied = 0
    started = _ctx.time.monotonic()
    last_report = started
    hasher = _ctx.hashlib.sha256() if verify_sha256 else None
    stage_label = "Google Drive'dan yerel SSD'ye aktarılıyor"
    _ctx._progress(group, stage_label, name=file["name"], downloaded=0, total=total, rate=None)
    try:
        with drive_source.open("rb") as src_stream, tmp_dest.open("wb") as dst_stream:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _ctx.DownloadCancelled(
                        "Model aktarımı iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                if is_http_busy():
                    if wait_for_http_idle(stop_event=cancel):
                        raise _ctx.DownloadCancelled(
                            "Model aktarımı iptal edildi; kaldığı yer korunup devam ettirilebilir."
                        )
                    last_report = _ctx.time.monotonic()
                    previous_copied = copied
                chunk = src_stream.read(_VERIFY_CHUNK_SIZE)
                if not chunk:
                    break
                if hasher is not None:
                    hasher.update(chunk)
                dst_stream.write(chunk)
                copied += len(chunk)
                now = _ctx.time.monotonic()
                if now - last_report >= 0.5:
                    rate = max(0, copied - previous_copied) / max(now - last_report, 0.001) / (1024 * 1024)
                    _ctx._progress(
                        group,
                        stage_label,
                        name=file["name"],
                        downloaded=copied,
                        total=total,
                        rate=round(rate, 2),
                    )
                    last_report = now
                    previous_copied = copied
                _REAL_TIME_SLEEP(0)
            dst_stream.flush()
            os.fsync(dst_stream.fileno())
        if hasher is not None and hasher.hexdigest().lower() != expected:
            tmp_dest.unlink(missing_ok=True)
            _log_line(f"[pod-setup] Drive arşivi bütünlük doğrulaması başarısız: {file['name']}")
            return False
        os.replace(tmp_dest, target)
        _ctx._write_verification(target, file)
        elapsed = max(_ctx.time.monotonic() - started, 0.001)
        _ctx._progress(
            group,
            stage_label,
            name=file["name"],
            downloaded=copied,
            total=total,
            rate=round(copied / elapsed / (1024 * 1024), 2),
        )
        return True
    except BaseException:
        tmp_dest.unlink(missing_ok=True)
        raise


def _is_drive_destination(target: Path) -> bool:
    if not is_colab_mode():
        return False
    candidates = [Path(os.path.abspath(target)), _resolve_path_safe(target)]
    drive_root = Path("/content/drive")
    vol_raw = (_ctx.os.environ.get("POD_VOLUME_MOUNT") or "").strip()
    vol_paths = []
    if vol_raw:
        vol_path = Path(vol_raw)
        if vol_path != Path("/"):
            vol_paths.extend([Path(os.path.abspath(vol_path)), _resolve_path_safe(vol_path)])
    for cand in candidates:
        if cand == drive_root or cand.is_relative_to(drive_root):
            return True
        for vp in vol_paths:
            if vp != Path("/") and (cand == vp or cand.is_relative_to(vp)):
                return True
    return False


def _staging_plan(target: Path, file: dict) -> tuple[bool, Path | None]:
    """Use local SSD staging on Colab when writing to Google Drive and space permits."""
    if not _is_drive_destination(target):
        return False, None
    runtime_root = _runtime_root()
    probe = runtime_root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists():
        probe = Path("/")
    try:
        ssd_free = int(_disk_usage(probe).free)
    except OSError:
        return False, None
    expected_size = int(file.get("size") or 0)
    required = int(expected_size * 1.15) + 2 * _GIB if expected_size > 0 else 4 * _GIB
    if ssd_free <= required:
        return False, None
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", file.get("name") or target.name).strip("._") or "model"
    stage_dir = runtime_root / ".download-stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    return True, stage_dir / f"{safe_name}.part"


_VERIFY_CHUNK_SIZE = 8 * 1024 * 1024


def _size_matches(path: Path, file: dict) -> bool:
    try:
        actual = path.stat().st_size
    except OSError:
        return False
    if actual <= 0:
        return False
    expected_size = int(file.get("size") or 0)
    if expected_size > 0 and actual != expected_size:
        return False
    return True


def _hf_metadata_matches_sha256(local_dir: Path, file: dict) -> bool:
    """Return True when huggingface_hub recorded an LFS ETag matching the expected SHA-256."""
    expected = (file.get("sha256") or "").strip().lower()
    if not expected:
        return True
    try:
        from huggingface_hub._local_folder import get_local_download_paths

        paths = get_local_download_paths(_ctx.Path(local_dir), file["path"])
        lines = paths.metadata_path.read_text(encoding="utf-8").splitlines()
        if len(lines) < 2:
            return False
        etag = lines[1].strip().strip('"').lower()
        return bool(etag) and etag == expected
    except (ImportError, OSError, ValueError, IndexError, AttributeError):
        return False


def _call_valid_model(path: Path, file: dict, cancel=None, group: str | None = None) -> bool:
    validator = getattr(_ctx, "_valid_model", _valid_model)
    if validator is _valid_model:
        return _valid_model(path, file, cancel=cancel, group=group)
    return bool(validator(path, file))


def _promote_to_target(
    source: Path,
    target: Path,
    file: dict,
    cancel,
    group: str,
    *,
    use_stage: bool,
    verify_sha256: bool = False,
) -> bool:
    if not _size_matches(source, file):
        return False
    expected = (file.get("sha256") or "").strip().lower() if verify_sha256 else ""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not use_stage:
        if verify_sha256 and not _call_valid_model(source, file, cancel=cancel, group=group):
            return False
        source.replace(target)
        _ctx._write_verification(target, file)
        _invalidate_drive_cache(target)
        return True
    tmp_dest = target.with_name(target.name + ".tmp")
    total = source.stat().st_size if source.is_file() else file.get("size")
    copied = 0
    previous_copied = 0
    last_report = _ctx.time.monotonic()
    stage_label = "Drive'a kopyalanıyor ve doğrulanıyor" if expected else "Drive'a kopyalanıyor"
    hasher = _ctx.hashlib.sha256() if expected else None
    is_drive = _is_drive_destination(target)
    try:
        with source.open("rb") as src_stream, tmp_dest.open("wb") as dst_stream:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _ctx.DownloadCancelled(
                        "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                chunk = src_stream.read(_VERIFY_CHUNK_SIZE)
                if not chunk:
                    break
                if hasher is not None:
                    hasher.update(chunk)
                dst_stream.write(chunk)
                copied += len(chunk)
                now = _ctx.time.monotonic()
                if now - last_report >= 0.5:
                    rate = max(0, copied - previous_copied) / max(now - last_report, 0.001) / (1024 * 1024)
                    _ctx._progress(
                        group,
                        stage_label,
                        name=file["name"],
                        downloaded=copied,
                        total=total,
                        rate=round(rate, 2),
                    )
                    last_report = now
                    previous_copied = copied
                _REAL_TIME_SLEEP(0)
            dst_stream.flush()
            if not is_drive:
                os.fsync(dst_stream.fileno())
        if hasher is not None and hasher.hexdigest().lower() != expected:
            tmp_dest.unlink(missing_ok=True)
            return False
        os.replace(tmp_dest, target)
        _ctx._write_verification(target, file)
        _invalidate_drive_cache(target)
        return True
    except BaseException:
        tmp_dest.unlink(missing_ok=True)
        raise


def _backoff_sleep(delay: float, cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise _ctx.DownloadCancelled(
            "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
        )
    sleep_fn = getattr(_ctx.time, "sleep", time.sleep)
    if sleep_fn is not _REAL_TIME_SLEEP:
        sleep_fn(delay)
    elif time.sleep is not _REAL_TIME_SLEEP:
        time.sleep(delay)
    elif cancel is not None and hasattr(cancel, "wait"):
        cancel.wait(timeout=delay)
    else:
        sleep_fn(delay)
    if cancel is not None and cancel.is_set():
        raise _ctx.DownloadCancelled(
            "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
        )


def _aria2c_download(
    url: str,
    dest_part: Path,
    file: dict,
    cancel,
    group: str,
    *,
    headers: dict[str, str] | None = None,
) -> bool:
    aria2c_bin = _which("aria2c")
    if not aria2c_bin or not is_colab_mode():
        return False
    dest_part.parent.mkdir(parents=True, exist_ok=True)
    runtime_root = _runtime_root()
    runtime_root.mkdir(parents=True, exist_ok=True)
    cmd = [
        aria2c_bin,
        "-x",
        "16",
        "-s",
        "16",
        "-k",
        "8M",
        "--min-split-size=8M",
        "--file-allocation=none",
        "--disk-cache=32M",
        "--continue=true",
        "--max-tries=6",
        "--retry-wait=5",
        "--auto-file-renaming=false",
        "--allow-overwrite=true",
        "--console-log-level=warn",
        "--summary-interval=0",
        "-d",
        str(dest_part.parent),
        "-o",
        dest_part.name,
    ]
    for key, value in (headers or {}).items():
        cmd.extend(["--header", f"{key}: {value}"])
    cmd.append(url)
    cmd = _low_priority_cmd(cmd)

    previous_time = _ctx.time.monotonic()
    previous_size = dest_part.stat().st_size if dest_part.exists() else 0
    process = None
    try:
        with (runtime_root / "setup.log").open("ab") as log:
            process = _ctx.subprocess.Popen(
                cmd,
                stdin=_ctx.subprocess.DEVNULL,
                stdout=log,
                stderr=_ctx.subprocess.STDOUT,
                cwd=runtime_root,
                start_new_session=True,
            )
            with _ctx._lock:
                _ctx._active_process = process
            while process.poll() is None:
                if cancel.is_set():
                    _ctx._stop_process(process)
                    raise _ctx.DownloadCancelled(
                        "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                _ctx.time.sleep(1)
                size = dest_part.stat().st_size if dest_part.exists() else 0
                now = _ctx.time.monotonic()
                rate = max(0, size - previous_size) / max(now - previous_time, 0.001) / (1024 * 1024)
                _ctx._progress(
                    group,
                    "İndiriliyor",
                    name=file["name"],
                    downloaded=size,
                    total=file.get("size"),
                    rate=round(rate, 2),
                )
                previous_time, previous_size = now, size
    except _ctx.DownloadCancelled:
        raise
    except OSError as exc:
        _log_line(f"[pod-setup] aria2c başlatılamadı ({type(exc).__name__}); yedek indiriciye geçiliyor.")
        return False
    finally:
        if process is not None:
            with _ctx._lock:
                if _ctx._active_process is process:
                    _ctx._active_process = None
    if cancel.is_set():
        raise _ctx.DownloadCancelled(
            "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
        )
    if process.returncode != 0:
        dest_part.with_name(dest_part.name + ".aria2").unlink(missing_ok=True)
        _log_line(f"[pod-setup] aria2c başarısız oldu (kod {process.returncode}); yedek indiriciye geçiliyor.")
        return False
    dest_part.with_name(dest_part.name + ".aria2").unlink(missing_ok=True)
    return True


def _run_urllib_helper(helper: str, payload: bytes, temp: Path, file: dict, cancel, group: str) -> int:
    runtime_root = _runtime_root()
    runtime_root.mkdir(parents=True, exist_ok=True)
    previous_time = _ctx.time.monotonic()
    previous_size = temp.stat().st_size if temp.exists() else 0
    process = None
    try:
        with (runtime_root / "setup.log").open("ab") as log:
            process = _ctx.subprocess.Popen(
                _low_priority_cmd([_ctx.sys.executable, "-c", helper]),
                stdin=_ctx.subprocess.PIPE,
                stdout=log,
                stderr=_ctx.subprocess.STDOUT,
                cwd=runtime_root,
                start_new_session=True,
            )
            with _ctx._lock:
                _ctx._active_process = process
            process.stdin.write(payload)
            process.stdin.close()
            while process.poll() is None:
                if cancel.is_set():
                    _ctx._stop_process(process)
                    raise _ctx.DownloadCancelled(
                        "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                _ctx.time.sleep(1)
                size = temp.stat().st_size if temp.exists() else 0
                now = _ctx.time.monotonic()
                rate = max(0, size - previous_size) / max(now - previous_time, 0.001) / (1024 * 1024)
                _ctx._progress(
                    group,
                    "İndiriliyor",
                    name=file["name"],
                    downloaded=size,
                    total=file.get("size"),
                    rate=round(rate, 2),
                )
                previous_time, previous_size = now, size
    finally:
        if process is not None:
            with _ctx._lock:
                if _ctx._active_process is process:
                    _ctx._active_process = None
    if cancel.is_set():
        raise _ctx.DownloadCancelled(
            "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
        )
    return int(process.returncode or 0)


def _hf_resolve_url(file: dict) -> str:
    revision = urllib.parse.quote(str(file.get("revision") or "main"), safe="")
    path = urllib.parse.quote(str(file["path"]).lstrip("/"), safe="/")
    return f"https://huggingface.co/{file['repo']}/resolve/{revision}/{path}"


def _model(file, cancel, group):
    directory = _ctx.MODELS / file["dir"]
    target = directory / file["name"]
    # Tier 1: Local SSD hit
    if target.is_file() and target.stat().st_size:
        verified_fn = getattr(_ctx, "_model_verified", _model_verified)
        if verified_fn(target, file) and _size_matches(target, file):
            return
        _ctx._progress(
            group,
            "Dosya doğrulanıyor",
            name=file["name"],
            downloaded=0,
            total=file.get("size") or target.stat().st_size,
        )
        if _call_valid_model(target, file, cancel=cancel, group=group):
            _ctx._write_verification(target, file)
            return
        target.unlink(missing_ok=True)
        _ctx._verification_file(target).unlink(missing_ok=True)

    # Tier 2: Google Drive cold archive hit -> copy to local SSD
    drive_dir = _drive_models_dir()
    if drive_dir is not None:
        drive_source = drive_dir / file["dir"] / file["name"]
        if (
            _resolve_path_safe(drive_source) != _resolve_path_safe(target)
            and _stage_from_drive(drive_source, target, file, cancel, group)
        ):
            return

    # Tier 3: Remote download directly to local SSD, then non-blocking Drive archive sync
    source_type = file.get("source") or "hf"
    if source_type == "civitai":
        _ctx._civitai_model(target, file, cancel, group)
        _auto_enqueue_drive_sync(target, file)
        return
    if source_type == "url":
        _ctx._url_model(target, file, cancel, group)
        _auto_enqueue_drive_sync(target, file)
        return

    use_stage, staged_part = _staging_plan(target, file)
    if use_stage and staged_part is not None:
        xet_dir = staged_part.parent / f"{staged_part.name}.hf-xet"
        http_dir = staged_part.parent / f"{staged_part.name}.hf-http"
        aria2_part = staged_part
    else:
        xet_dir = directory / ".incoming"
        http_dir = directory / ".incoming-http"
        aria2_part = target.with_suffix(".part")

    helper = """import json, os, sys
from huggingface_hub import hf_hub_download
from huggingface_hub.errors import HfHubHTTPError
c=json.loads(sys.stdin.read())
# Xet writes blocks out of order; the partial file length is not transfer progress.
# Capture the byte callbacks emitted by hf_xet instead.
try:
    import hf_xet, threading, time
    original_download = hf_xet.download_files
    callback_lock = threading.Lock()
    def measured_download(*args, **kwargs):
        callbacks = kwargs.get('progress_updater') or []
        transferred = [0.0]
        last_write = [0.0]
        def wrap(callback):
            def update(amount):
                callback(amount)
                with callback_lock:
                    transferred[0] += max(0, amount)
                    now = time.monotonic()
                    if now - last_write[0] >= 0.3:
                        tmp = c['progress'] + '.tmp'
                        with open(tmp, 'w') as f:
                            f.write(str(int(transferred[0])))
                        os.replace(tmp, c['progress'])
                        last_write[0] = now
            return update
        kwargs['progress_updater'] = [wrap(cb) for cb in callbacks]
        return original_download(*args, **kwargs)
    hf_xet.download_files = measured_download
except ImportError:
    pass
try:
    hf_hub_download(repo_id=c['repo'], revision=c.get('revision'),
                    filename=c['path'], local_dir=c['local_dir'],
                    token=os.environ.get('HF_TOKEN') or False)
except HfHubHTTPError as e:
    status = getattr(getattr(e, 'response', None), 'status_code', 0)
    print('HTTP ' + str(status), file=sys.stderr, flush=True)
    if status in (401, 403):
        sys.exit(42)
    if status in (429, 502, 503):
        sys.exit(44)
    sys.exit(1)
"""
    runtime_root = _runtime_root()
    root_log = runtime_root / "setup.log"
    runtime_root.mkdir(parents=True, exist_ok=True)
    try:
        stall_limit = max(5, min(1800, int(_ctx.os.environ.get("POD_HF_STALL_SECONDS", "120"))))
    except ValueError:
        stall_limit = 120
    http_requested = _ctx.os.environ.get("HF_HUB_DISABLE_XET", "").lower() in ("1", "true", "yes", "on")
    http_resume = bool(_ctx._hf_incomplete_file(http_dir, file["path"]) or (http_dir / file["path"]).is_file())
    aria2_available = is_colab_mode() and bool(_which("aria2c"))
    if http_requested or http_resume:
        if http_resume:
            modes = ["http", "aria2c"] if aria2_available else ["http"]
        else:
            modes = ["aria2c", "http"] if aria2_available else ["http"]
    else:
        modes = ["aria2c", "xet", "http"] if aria2_available else ["xet", "http"]

    try:
        for mode in modes:
            if cancel.is_set():
                raise _ctx.DownloadCancelled(
                    "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                )
            if mode == "aria2c":
                token = (_ctx.os.environ.get("HF_TOKEN") or "").strip()
                headers = {"Authorization": f"Bearer {token}"} if token and not token.startswith("{{") else None
                if _aria2c_download(_hf_resolve_url(file), aria2_part, file, cancel, group, headers=headers):
                    if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
                        if _promote_to_target(
                            aria2_part, target, file, cancel, group, use_stage=True, verify_sha256=True
                        ):
                            _auto_enqueue_drive_sync(target, file)
                            return
                    else:
                        _ctx._progress(
                            group,
                            "Dosya doğrulanıyor",
                            name=file["name"],
                            downloaded=0,
                            total=file.get("size") or (aria2_part.stat().st_size if aria2_part.is_file() else 0),
                        )
                        if _call_valid_model(aria2_part, file, cancel=cancel, group=group):
                            if _promote_to_target(aria2_part, target, file, cancel, group, use_stage=use_stage):
                                _auto_enqueue_drive_sync(target, file)
                                return
                    aria2_part.unlink(missing_ok=True)
                continue

            incoming = http_dir if mode == "http" else xet_dir
            source = incoming / file["path"]
            source.parent.mkdir(parents=True, exist_ok=True)

            for attempt in range(len(_RETRY_BACKOFF_SECONDS) + 1):
                if cancel.is_set():
                    raise _ctx.DownloadCancelled(
                        "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                previous_time = _ctx.time.monotonic()
                last_activity = previous_time
                partial = _ctx._hf_incomplete_file(incoming, file["path"])
                progress_file = partial if partial and partial.exists() else source
                previous_size = progress_file.stat().st_size if progress_file.exists() else 0
                previous_progress_path = partial
                process = None
                stalled = False
                xet_progress = incoming / ".xet-progress"
                xet_progress.unlink(missing_ok=True)
                env = _ctx.os.environ.copy()
                if mode == "http":
                    env["HF_HUB_DISABLE_XET"] = "1"
                try:
                    with root_log.open("ab") as log:
                        process = _ctx.subprocess.Popen(
                            _low_priority_cmd([_ctx.sys.executable, "-c", helper]),
                            stdin=_ctx.subprocess.PIPE,
                            stdout=log,
                            stderr=_ctx.subprocess.STDOUT,
                            cwd=runtime_root,
                            env=env,
                            start_new_session=True,
                        )
                        with _ctx._lock:
                            _ctx._active_process = process
                        payload = _ctx.json.dumps(
                            {
                                "repo": file["repo"],
                                "revision": file.get("revision"),
                                "path": file["path"],
                                "local_dir": str(incoming),
                                "progress": str(xet_progress),
                            }
                        ).encode("utf-8")
                        process.stdin.write(payload)
                        process.stdin.close()
                        activity_io = _ctx._process_io_bytes(process.pid)
                        while process.poll() is None:
                            if cancel.is_set():
                                _ctx._stop_process(process)
                                raise _ctx.DownloadCancelled(
                                    "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                                )
                            _ctx.time.sleep(1)
                            now = _ctx.time.monotonic()
                            partial = _ctx._hf_incomplete_file(incoming, file["path"])
                            progress_file = partial if partial and partial.exists() else source
                            try:
                                current_size = progress_file.stat().st_size
                            except OSError:
                                current_size = previous_size
                            if mode == "xet":
                                try:
                                    current_size = int(xet_progress.read_text())
                                except (OSError, ValueError):
                                    # An Xet sparse file's length can jump ahead of actual progress.
                                    current_size = 0
                            current_io = _ctx._process_io_bytes(process.pid)
                            if (
                                current_size != previous_size
                                or (
                                    current_io is not None
                                    and activity_io is not None
                                    and current_io - activity_io >= 65536
                                )
                            ):
                                last_activity = now
                                activity_io = current_io
                            elif activity_io is None and current_io is not None:
                                activity_io = current_io
                            stable_partial = (mode == "xet" and xet_progress.exists()) or bool(
                                mode == "http" and partial and previous_progress_path == progress_file
                            )
                            rate = (
                                max(0, current_size - previous_size)
                                / max(now - previous_time, 0.001)
                                / (1024 * 1024)
                                if stable_partial
                                else None
                            )
                            _ctx._progress(
                                group,
                                "İndiriliyor",
                                name=file["name"],
                                downloaded=current_size,
                                total=file.get("size"),
                                rate=round(rate, 2) if rate is not None else None,
                            )
                            previous_time, previous_size = now, current_size
                            previous_progress_path = partial
                            if now - last_activity >= stall_limit:
                                stalled = True
                                _ctx._stop_process(process)
                                break
                finally:
                    if process is not None:
                        with _ctx._lock:
                            if _ctx._active_process is process:
                                _ctx._active_process = None
                xet_progress.unlink(missing_ok=True)
                if cancel.is_set():
                    raise _ctx.DownloadCancelled(
                        "Model indirmesi iptal edildi; kaldığı yer korunup devam ettirilebilir."
                    )
                if process.returncode == 42:
                    raise RuntimeError(_hf_token_error_message())
                if not stalled and process.returncode == 44 and attempt < len(_RETRY_BACKOFF_SECONDS):
                    delay = _RETRY_BACKOFF_SECONDS[attempt]
                    _log_line(
                        f"[pod-setup] Hugging Face geçici HTTP hatası; {delay} sn sonra yeniden deneniyor."
                    )
                    _backoff_sleep(delay, cancel)
                    continue
                if not stalled and process.returncode == 0:
                    hf_verified = (
                        getattr(_ctx, "_valid_model", _valid_model) is _valid_model
                        and _size_matches(source, file)
                        and _hf_metadata_matches_sha256(incoming, file)
                    )
                    if hf_verified:
                        if _promote_to_target(source, target, file, cancel, group, use_stage=use_stage):
                            _auto_enqueue_drive_sync(target, file)
                            return
                    elif use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
                        if _promote_to_target(
                            source, target, file, cancel, group, use_stage=True, verify_sha256=True
                        ):
                            _auto_enqueue_drive_sync(target, file)
                            return
                    else:
                        _ctx._progress(
                            group,
                            "Dosya doğrulanıyor",
                            name=file["name"],
                            downloaded=0,
                            total=file.get("size") or (source.stat().st_size if source.is_file() else 0),
                        )
                        if _call_valid_model(source, file, cancel=cancel, group=group):
                            if _promote_to_target(source, target, file, cancel, group, use_stage=use_stage):
                                _auto_enqueue_drive_sync(target, file)
                                return
                    source.unlink(missing_ok=True)
                break

            if mode == "xet":
                _log_line("[pod-setup] Xet indirmesi ilerlemedi veya başarısız oldu; HTTP ile yeniden deneniyor.")
                # Xet's partial may contain out-of-order blocks; never resume it as HTTP.
                partial = _ctx._hf_incomplete_file(xet_dir, file["path"])
                if partial:
                    partial.unlink(missing_ok=True)
                continue
            if mode == "http":
                raise RuntimeError("Hugging Face indirmesi durdu veya doğrulanamadı; logları kontrol edin.")
        raise RuntimeError("Hugging Face indirmesi durdu veya doğrulanamadı; logları kontrol edin.")
    finally:
        if use_stage and staged_part is not None:
            staged_part.unlink(missing_ok=True)
            staged_part.with_name(staged_part.name + ".aria2").unlink(missing_ok=True)
            shutil.rmtree(xet_dir, ignore_errors=True)
            shutil.rmtree(http_dir, ignore_errors=True)


def _civitai_model(target, file, cancel, group):
    token = _ctx.os.environ.get("CIVITAI_TOKEN")
    if not token or token.startswith("{{"):
        raise RuntimeError(_civitai_missing_token_message())
    target = Path(target)
    use_stage, staged_part = _staging_plan(target, file)
    temp = staged_part if use_stage and staged_part is not None else target.with_suffix(".part")
    if not use_stage:
        target.parent.mkdir(parents=True, exist_ok=True)

    host = file.get("host", "civitai.com")
    if host not in _ctx._CIVITAI_HOSTS:
        host = "civitai.com"
    if host.startswith("www."):
        host = host[4:]
    url = f"https://%s/api/download/models/%d" % (host, int(file["version"]))

    helper = """import json, os, sys, urllib.error, urllib.request
c=json.loads(sys.stdin.read()); token=os.environ.get('CIVITAI_TOKEN')
if not token or token.startswith('{{'):
    print('missing-token', flush=True); sys.exit(42)
offset=os.path.getsize(c['part']) if os.path.exists(c['part']) else 0
headers={'User-Agent':'Mozilla/5.0','Accept-Encoding':'identity'}
if offset: headers['Range']='bytes=%d-' % offset
request=urllib.request.Request(c['url'], headers=headers)
request.add_unredirected_header('Authorization', 'Bearer '+token)
try:
    with urllib.request.urlopen(request, timeout=30) as response:
        append=bool(offset and response.status==206)
        with open(c['part'], 'ab' if append else 'wb') as output:
            while True:
                chunk=response.read(1024*1024)
                if not chunk: break
                output.write(chunk)
except urllib.error.HTTPError as error:
    print('HTTP %d' % error.code, flush=True)
    if error.code == 416: sys.exit(43)
    if error.code in (429, 502, 503): sys.exit(44)
    sys.exit(42 if error.code in (401,403) else 1)
except Exception:
    print('download failed', flush=True); sys.exit(1)
"""
    payload = _ctx.json.dumps({"url": url, "part": str(temp)}).encode("utf-8")
    try:
        used_aria2 = _aria2c_download(
            url,
            temp,
            file,
            cancel,
            group,
            headers={"Authorization": f"Bearer {token}"},
        )
        if used_aria2:
            if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
                if _promote_to_target(temp, target, file, cancel, group, use_stage=True, verify_sha256=True):
                    return
            else:
                _ctx._progress(
                    group,
                    "Dosya doğrulanıyor",
                    name=file["name"],
                    downloaded=0,
                    total=file.get("size") or (temp.stat().st_size if temp.is_file() else 0),
                )
                if _call_valid_model(temp, file, cancel=cancel, group=group):
                    if _promote_to_target(temp, target, file, cancel, group, use_stage=use_stage):
                        return
            temp.unlink(missing_ok=True)

        returncode = 1
        for attempt in range(len(_RETRY_BACKOFF_SECONDS) + 1):
            returncode = _run_urllib_helper(helper, payload, temp, file, cancel, group)
            if returncode == 44 and attempt < len(_RETRY_BACKOFF_SECONDS):
                delay = _RETRY_BACKOFF_SECONDS[attempt]
                _log_line(f"[pod-setup] Civitai geçici HTTP hatası; {delay} sn sonra yeniden deneniyor.")
                _backoff_sleep(delay, cancel)
                continue
            break

        if returncode == 43:
            if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
                if _promote_to_target(temp, target, file, cancel, group, use_stage=True, verify_sha256=True):
                    return
            else:
                _ctx._progress(
                    group,
                    "Dosya doğrulanıyor",
                    name=file["name"],
                    downloaded=0,
                    total=file.get("size") or (temp.stat().st_size if temp.is_file() else 0),
                )
                if _call_valid_model(temp, file, cancel=cancel, group=group):
                    if _promote_to_target(temp, target, file, cancel, group, use_stage=use_stage):
                        return
        if returncode == 42:
            raise RuntimeError(_civitai_rejected_token_message())
        if returncode:
            raise RuntimeError("Civitai modeli indirilemedi; kurulum logunu kontrol edin.")
        if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
            if not _promote_to_target(temp, target, file, cancel, group, use_stage=True, verify_sha256=True):
                temp.unlink(missing_ok=True)
                raise RuntimeError("Model dosyasının bütünlüğü doğrulanamadı.")
            return
        _ctx._progress(
            group,
            "Dosya doğrulanıyor",
            name=file["name"],
            downloaded=0,
            total=file.get("size") or (temp.stat().st_size if temp.is_file() else 0),
        )
        if not _call_valid_model(temp, file, cancel=cancel, group=group):
            temp.unlink(missing_ok=True)
            raise RuntimeError("Model dosyasının bütünlüğü doğrulanamadı.")
        _promote_to_target(temp, target, file, cancel, group, use_stage=use_stage)
    finally:
        if use_stage and staged_part is not None:
            staged_part.unlink(missing_ok=True)
            staged_part.with_name(staged_part.name + ".aria2").unlink(missing_ok=True)


def _url_model(target, file, cancel, group):
    """Direct HTTPS downloads use a cancellable worker and resume partial files."""
    target = Path(target)
    use_stage, staged_part = _staging_plan(target, file)
    temp = staged_part if use_stage and staged_part is not None else target.with_suffix(".part")
    if not use_stage:
        target.parent.mkdir(parents=True, exist_ok=True)

    helper = """import json, os, sys, urllib.error, urllib.request
c=json.loads(sys.stdin.read()); offset=os.path.getsize(c['part']) if os.path.exists(c['part']) else 0
headers={'User-Agent':'Mozilla/5.0','Accept-Encoding':'identity'}
if offset: headers['Range']='bytes=%d-' % offset
request=urllib.request.Request(c['url'],headers=headers)
try:
    with urllib.request.urlopen(request,timeout=30) as response:
        append=bool(offset and response.status==206)
        with open(c['part'],'ab' if append else 'wb') as output:
            while True:
                chunk=response.read(1024*1024)
                if not chunk: break
                output.write(chunk)
except urllib.error.HTTPError as error:
    print('HTTP %d' % error.code,flush=True)
    if error.code in (429, 502, 503): sys.exit(44)
    sys.exit(1)
except Exception:
    print('download failed',flush=True); sys.exit(1)
"""
    payload = _ctx.json.dumps({"url": file["url"], "part": str(temp)}).encode("utf-8")
    try:
        used_aria2 = _aria2c_download(file["url"], temp, file, cancel, group)
        if used_aria2:
            if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
                if _promote_to_target(temp, target, file, cancel, group, use_stage=True, verify_sha256=True):
                    return
            else:
                _ctx._progress(
                    group,
                    "Dosya doğrulanıyor",
                    name=file["name"],
                    downloaded=0,
                    total=file.get("size") or (temp.stat().st_size if temp.is_file() else 0),
                )
                if _call_valid_model(temp, file, cancel=cancel, group=group):
                    if _promote_to_target(temp, target, file, cancel, group, use_stage=use_stage):
                        return
            temp.unlink(missing_ok=True)

        returncode = 1
        for attempt in range(len(_RETRY_BACKOFF_SECONDS) + 1):
            returncode = _run_urllib_helper(helper, payload, temp, file, cancel, group)
            if returncode == 44 and attempt < len(_RETRY_BACKOFF_SECONDS):
                delay = _RETRY_BACKOFF_SECONDS[attempt]
                _log_line(f"[pod-setup] Doğrudan indirmede geçici HTTP hatası; {delay} sn sonra yeniden deneniyor.")
                _backoff_sleep(delay, cancel)
                continue
            break

        if returncode:
            raise RuntimeError("Model indirilemedi; kurulum logunu kontrol edin.")
        if use_stage and getattr(_ctx, "_valid_model", _valid_model) is _valid_model:
            if not _promote_to_target(temp, target, file, cancel, group, use_stage=True, verify_sha256=True):
                temp.unlink(missing_ok=True)
                raise RuntimeError("Model dosyasının bütünlüğü doğrulanamadı.")
            return
        _ctx._progress(
            group,
            "Dosya doğrulanıyor",
            name=file["name"],
            downloaded=0,
            total=file.get("size") or (temp.stat().st_size if temp.is_file() else 0),
        )
        if not _call_valid_model(temp, file, cancel=cancel, group=group):
            temp.unlink(missing_ok=True)
            raise RuntimeError("Model dosyasının bütünlüğü doğrulanamadı.")
        _promote_to_target(temp, target, file, cancel, group, use_stage=use_stage)
    finally:
        if use_stage and staged_part is not None:
            staged_part.unlink(missing_ok=True)
            staged_part.with_name(staged_part.name + ".aria2").unlink(missing_ok=True)


def _valid_model(path, file, *, cancel=None, group=None):
    if not _size_matches(path, file):
        return False
    expected = file.get("sha256")
    if expected is None:
        return True
    expected_lower = str(expected).strip().lower()
    total = path.stat().st_size
    hasher = _ctx.hashlib.sha256()
    hashed = 0
    previous_hashed = 0
    last_report = _ctx.time.monotonic()
    with path.open("rb") as stream:
        while True:
            if cancel is not None and cancel.is_set():
                raise _ctx.DownloadCancelled(
                    "Model doğrulaması iptal edildi; kaldığı yer korunup devam ettirilebilir."
                )
            chunk = stream.read(_VERIFY_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            hashed += len(chunk)
            if group is not None:
                now = _ctx.time.monotonic()
                if now - last_report >= 0.5:
                    rate = max(0, hashed - previous_hashed) / max(now - last_report, 0.001) / (1024 * 1024)
                    _ctx._progress(
                        group,
                        "Dosya doğrulanıyor",
                        name=file.get("name"),
                        downloaded=hashed,
                        total=total,
                        rate=round(rate, 2),
                    )
                    last_report = now
                    previous_hashed = hashed
            _REAL_TIME_SLEEP(0)
    return hasher.hexdigest().lower() == expected_lower


def _verification_file(path):
    return path.with_name(path.name + ".verified")


def _model_present(path):
    return path.is_file() and path.stat().st_size > 0


def _model_verified(path, file):
    if not path.is_file() or not path.stat().st_size:
        return False
    expected = file.get("sha256")
    if not expected:
        return True
    try:
        return _ctx._verification_file(path).read_text(encoding="ascii").strip() == (
            expected.lower() + ":" + str(path.stat().st_size))
    except OSError:
        return False


def _write_verification(path, file):
    expected = file.get("sha256")
    if expected:
        _ctx._verification_file(path).write_text(
            expected.lower() + ":" + str(path.stat().st_size), encoding="ascii")


def _hf_incomplete_file(local_dir, filename):
    """Find Hugging Face's resumable partial file inside its local-dir cache."""
    try:
        from huggingface_hub._local_folder import get_local_download_paths

        paths = get_local_download_paths(_ctx.Path(local_dir), filename)
        candidates = []
        try:
            metadata = paths.metadata_path.read_text(encoding="utf-8").splitlines()
            if len(metadata) >= 2 and metadata[1]:
                candidates.append(paths.incomplete_path(metadata[1]))
        except OSError:
            pass
        # huggingface_hub writes the metadata only after it moves the finished file.
        # While downloading, find its ETag-named temporary file by the stable filename hash.
        prefix = _ctx.base64.urlsafe_b64encode(
            _ctx.hashlib.sha1(paths.metadata_path.name.encode("utf-8")).digest()
        ).decode("ascii")
        candidates.extend(paths.metadata_path.parent.glob(prefix + ".*.incomplete"))
        existing = [path for path in candidates if path.is_file()]
        if existing:
            return max(existing, key=lambda path: path.stat().st_mtime_ns)
    except (ImportError, OSError, ValueError, IndexError, AttributeError):
        pass
    return None
