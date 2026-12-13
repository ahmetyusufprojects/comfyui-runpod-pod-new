from __future__ import annotations

import http.server
import socketserver
import sys
import threading
import time
from pathlib import Path

import pytest

WEBUI_ROOT = Path(__file__).resolve().parents[1] / "webui_flux2"
if str(WEBUI_ROOT) not in sys.path:
    sys.path.insert(0, str(WEBUI_ROOT))

import llm  # noqa: E402


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def test_cancel_while_llama_server_loading_aborts_immediately(monkeypatch, tmp_path):
    """Cancelling during startup health polling aborts sub-second and stops the process."""
    monkeypatch.setattr(llm, "YUKLEME_BEKLEME", 120)
    monkeypatch.setattr(llm, "PID_PATH", str(tmp_path / "llm.pid"))
    monkeypatch.setattr(llm, "LOG_PATH", str(tmp_path / "llm.log"))
    monkeypatch.setattr(llm, "MODEL_PATH", str(tmp_path / "model.gguf"))
    monkeypatch.setattr(llm, "MULTIMODAL_ENABLED", False)
    monkeypatch.setattr(llm, "_ACTIVE_MTP_PATH", None)
    monkeypatch.setattr(llm, "_ACTIVE_MTP_EMBEDDED", False)
    (tmp_path / "model.gguf").write_bytes(b"gguf")

    class _FakeProc:
        pid = 424242

        def poll(self):
            return None

    stopped = threading.Event()
    polling_started = threading.Event()

    monkeypatch.setattr(llm, "_gpu_backend_dogrula", lambda iptal=None: None)
    monkeypatch.setattr(llm, "model_dogrula", lambda: None)
    monkeypatch.setattr(llm, "_port_sahibi", lambda: None)
    monkeypatch.setattr(llm, "_dosyalari_isit", lambda iptal=None: 0)
    monkeypatch.setattr(llm, "_surec_yasiyor", lambda pid: pid == 424242)

    def _loading_health(saniye=3):
        polling_started.set()
        return "loading"

    monkeypatch.setattr(llm, "_saglik", _loading_health)
    monkeypatch.setattr(llm.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    monkeypatch.setattr(llm, "durdur", lambda: stopped.set())

    errors = []
    started = time.monotonic()

    def _run():
        try:
            llm.sohbet_et([{"role": "user", "content": "merhaba"}])
        except llm.LLMHatasi as exc:
            errors.append(exc)

    worker = threading.Thread(target=_run)
    worker.start()
    assert polling_started.wait(timeout=2.0), "startup did not reach health polling"
    assert llm.iptal_istegi() is True
    worker.join(timeout=2.0)
    elapsed = time.monotonic() - started

    assert not worker.is_alive(), "sohbet_et stayed stuck after cancel"
    assert elapsed < 3.0, f"cancel took too long: {elapsed:.2f}s"
    assert stopped.is_set(), "durdur() must clean up cancelled startup process"
    assert len(errors) == 1 and errors[0].kod == "iptal"
    assert not llm.istek_suruyor(), "lock/state must be cleaned up"


def test_cancel_during_slow_chat_response_aborts_immediately_and_cleans_state(monkeypatch):
    """Cancelling while llama-server is blocked before sending headers aborts immediately."""
    request_received = threading.Event()
    release_server = threading.Event()

    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            if length:
                self.rfile.read(length)
            request_received.set()
            release_server.wait(timeout=10.0)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                pass

        def log_message(self, format, *args):
            return

    server = _ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        monkeypatch.setattr(llm, "ADRES", f"http://127.0.0.1:{port}")
        monkeypatch.setattr(llm, "ISTEK_SURE", 120)
        monkeypatch.setattr(llm, "baslat", lambda **kw: 0)
        monkeypatch.setattr(llm, "_slot_verisi", lambda: None)

        errors = []
        started = time.monotonic()

        def _run():
            try:
                llm.sohbet_et([{"role": "user", "content": "uzun bekleme"}], stream=True)
            except llm.LLMHatasi as exc:
                errors.append(exc)

        worker = threading.Thread(target=_run)
        worker.start()
        assert request_received.wait(timeout=2.0), "server did not receive chat request"
        assert llm.iptal_istegi() is True
        worker.join(timeout=2.0)
        elapsed = time.monotonic() - started

        assert not worker.is_alive(), "sohbet_et blocked on slow response after cancel"
        assert elapsed < 2.0, f"cancel took too long: {elapsed:.2f}s"
        assert len(errors) == 1 and errors[0].kod == "iptal"
        assert not llm.istek_suruyor()
        assert llm._active_request_cancel is None
        assert llm._active_request_closers == []
    finally:
        release_server.set()
        server.shutdown()
        server.server_close()


def test_startup_failure_exited_process_fails_fast_with_clear_error(monkeypatch, tmp_path):
    """An exited llama-server process fails fast with log context instead of hanging."""
    log_file = tmp_path / "llm_server.log"
    log_file.write_text("CUDA out of memory\nfailed to load model\n", encoding="utf-8")

    monkeypatch.setattr(llm, "YUKLEME_BEKLEME", 180)
    monkeypatch.setattr(llm, "PID_PATH", str(tmp_path / "llm.pid"))
    monkeypatch.setattr(llm, "LOG_PATH", str(log_file))
    monkeypatch.setattr(llm, "MODEL_PATH", str(tmp_path / "model.gguf"))
    monkeypatch.setattr(llm, "MULTIMODAL_ENABLED", False)
    monkeypatch.setattr(llm, "_ACTIVE_MTP_PATH", None)
    monkeypatch.setattr(llm, "_ACTIVE_MTP_EMBEDDED", False)
    (tmp_path / "model.gguf").write_bytes(b"gguf")

    class _ExitedProc:
        pid = 515151

        def poll(self):
            return 1

    monkeypatch.setattr(llm, "_gpu_backend_dogrula", lambda iptal=None: None)
    monkeypatch.setattr(llm, "model_dogrula", lambda: None)
    monkeypatch.setattr(llm, "_port_sahibi", lambda: None)
    monkeypatch.setattr(llm, "_dosyalari_isit", lambda iptal=None: 0)
    monkeypatch.setattr(llm, "_saglik", lambda saniye=3: None)
    monkeypatch.setattr(llm, "_surec_yasiyor", lambda pid: False)
    monkeypatch.setattr(llm.subprocess, "Popen", lambda *a, **kw: _ExitedProc())
    monkeypatch.setattr(llm, "durdur", lambda: None)

    started = time.monotonic()
    with pytest.raises(llm.LLMHatasi) as exc_info:
        llm.baslat()
    elapsed = time.monotonic() - started

    assert elapsed < 2.0, f"startup failure took too long: {elapsed:.2f}s"
    assert exc_info.value.kod == "surec"
    assert "llama-server başlamadı" in str(exc_info.value)
    assert "CUDA out of memory" in str(exc_info.value)


def test_missing_llama_server_binary_fails_fast_with_clear_error(monkeypatch, tmp_path):
    """Missing llama-server binary surfaces a clear error immediately on Linux/Colab."""
    if llm.os.name == "nt":
        pytest.skip("Linux/Colab binary check")
    monkeypatch.setattr(llm, "LLAMA_SERVER", str(tmp_path / "missing-llama-server"))
    with pytest.raises(llm.LLMHatasi) as exc_info:
        llm._gpu_backend_dogrula()
    assert exc_info.value.kod == "surec"
    assert "bulunamadı" in str(exc_info.value)


def test_consecutive_llm_requests_keep_server_warm_with_mtp(monkeypatch, tmp_path):
    """Consecutive RunPod LLM jobs with an MTP sidecar must not unload/reload the model."""
    model_file = tmp_path / "model.gguf"
    mtp_file = tmp_path / "mtp.gguf"
    pid_file = tmp_path / "llm.pid"
    log_file = tmp_path / "llm.log"
    model_file.write_bytes(b"gguf-main")
    mtp_file.write_bytes(b"gguf-mtp")

    profiles = {
        "llm_26b": {
            "model": str(model_file),
            "mmproj": None,
            "model_identity": "llm_26b Gemma4-26B-MTP",
            "model_size": None,
            "model_sha256": None,
            "mmproj_size": None,
            "mmproj_sha256": None,
            "mtp": str(mtp_file),
            "mtp_embedded": True,
            "mtp_size": None,
            "mtp_sha256": None,
            "gpu_device": "CUDA0",
            "gpu_layers": "all",
            "context": 8192,
            "reasoning": "on",
            "label": "Gemma 4 26B",
        }
    }

    monkeypatch.setattr(llm, "RUNPOD_MODE", True)
    monkeypatch.setattr(llm, "_RUNPOD_PROFILES", profiles)
    monkeypatch.setattr(llm, "_refresh_runpod_profiles", lambda: None)
    monkeypatch.setattr(llm, "PID_PATH", str(pid_file))
    monkeypatch.setattr(llm, "LOG_PATH", str(log_file))
    monkeypatch.setattr(llm, "_gpu_backend_dogrula", lambda iptal=None: None)
    monkeypatch.setattr(llm, "_dosyalari_isit", lambda iptal=None: 0)
    monkeypatch.setattr(llm, "_gpu_sureci_mi", lambda pid: True)
    monkeypatch.setattr(llm, "_calisan_ctx", None)
    monkeypatch.setattr(llm, "_calisan_profile", None)
    monkeypatch.setattr(llm, "_calisan_signature", None)

    running = {"alive": False, "popen_calls": 0, "stop_calls": 0}

    class _FakeProc:
        pid = 616161

        def poll(self):
            return None if running["alive"] else 0

    def _fake_popen(*args, **kwargs):
        running["popen_calls"] += 1
        running["alive"] = True
        return _FakeProc()

    def _fake_durdur():
        running["stop_calls"] += 1
        running["alive"] = False

    monkeypatch.setattr(llm.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(llm, "durdur", _fake_durdur)
    monkeypatch.setattr(llm, "_surec_yasiyor", lambda pid: running["alive"] and pid == 616161)
    monkeypatch.setattr(llm, "_port_sahibi", lambda: 616161 if running["alive"] else None)
    monkeypatch.setattr(llm, "_saglik", lambda saniye=3: "ok" if running["alive"] else None)

    # First request: cold start
    llm.model_ayarla("llm_26b")
    llm.ayarlarini_uygula({}, "llm_26b")
    llm.baglam_ayarla(8192)
    assert llm.baglam_degisti() is False
    llm.baslat()
    assert running["popen_calls"] == 1
    assert running["stop_calls"] == 0

    # Second consecutive request: same profile and settings must stay warm
    llm.model_ayarla("llm_26b")
    llm.ayarlarini_uygula({}, "llm_26b")
    llm.baglam_ayarla(8192)
    assert llm.baglam_degisti() is False
    warm_ms = llm.baslat()
    assert warm_ms == 0
    assert running["popen_calls"] == 1
    assert running["stop_calls"] == 0
    assert llm._pid_ctx_oku() == 8192


def test_gpu_backend_dogrula_caches_per_binary_and_invalidates_on_change(monkeypatch, tmp_path):
    """_gpu_backend_dogrula caches CUDA verification per binary stat and re-runs if binary changes."""
    if llm.os.name == "nt":
        pytest.skip("Linux/Colab binary check")
    binary = tmp_path / "llama-server"
    binary.write_bytes(b"v1")

    monkeypatch.setattr(llm, "LLAMA_SERVER", str(binary))
    monkeypatch.setattr(llm, "GPU_DEVICE", "CUDA0")
    monkeypatch.setattr(llm, "_GPU_BACKEND_CACHE", None)

    calls = {"count": 0}

    class _FakeListProc:
        returncode = 0

        def poll(self):
            return 0

        def communicate(self):
            return "ggml_cuda_init: found 1 CUDA devices:\n  CUDA0: NVIDIA L4\n", ""

    def _fake_popen(*args, **kwargs):
        calls["count"] += 1
        return _FakeListProc()

    monkeypatch.setattr(llm.subprocess, "Popen", _fake_popen)

    llm._gpu_backend_dogrula()
    llm._gpu_backend_dogrula()
    assert calls["count"] == 1

    # Updating the binary invalidates the cache
    binary.write_bytes(b"v2-updated-binary")
    llm._gpu_backend_dogrula()
    assert calls["count"] == 2


def test_durdur_kills_unresponsive_linux_process_on_terminate_timeout(monkeypatch, tmp_path):
    """On Linux, durdur() must SIGKILL _linux_process if terminate()+wait times out."""
    if llm.os.name == "nt":
        pytest.skip("Linux/Colab process stop test")
    pid_path = tmp_path / "llama.pid"
    monkeypatch.setattr(llm, "PID_PATH", str(pid_path))
    llm._pid_yaz(727272, 8192)

    events = []

    class _StubbornProc:
        pid = 727272

        def terminate(self):
            events.append("terminate")

        def kill(self):
            events.append("kill")

        def wait(self, timeout=None):
            if "kill" not in events:
                raise llm.subprocess.TimeoutExpired(cmd=["llama-server"], timeout=timeout)
            events.append("wait_after_kill")
            return -9

    monkeypatch.setattr(llm, "_linux_process", _StubbornProc())
    monkeypatch.setattr(llm, "_surec_yasiyor", lambda pid: pid == 727272 and "kill" not in events)

    llm.durdur()

    assert events == ["terminate", "kill", "wait_after_kill"]
    assert llm._linux_process is None
    assert not pid_path.exists()


def test_baslat_cleans_up_orphaned_llama_server_on_port(monkeypatch, tmp_path):
    """If an orphaned llama-server holds the port with no matching PID file, baslat() stops it and recovers."""
    if llm.os.name == "nt":
        pytest.skip("Linux/Colab orphaned llama-server test")
    model_file = tmp_path / "model.gguf"
    model_file.write_bytes(b"gguf")
    pid_path = tmp_path / "llama.pid"
    log_path = tmp_path / "llama.log"

    monkeypatch.setattr(llm, "MODEL_PATH", str(model_file))
    monkeypatch.setattr(llm, "MULTIMODAL_ENABLED", False)
    monkeypatch.setattr(llm, "PID_PATH", str(pid_path))
    monkeypatch.setattr(llm, "LOG_PATH", str(log_path))
    monkeypatch.setattr(llm, "LLAMA_SERVER", "/usr/local/bin/llama-server")
    monkeypatch.setattr(llm, "model_dogrula", lambda: None)
    monkeypatch.setattr(llm, "_gpu_backend_dogrula", lambda iptal=None: None)
    monkeypatch.setattr(llm, "_dosyalari_isit", lambda iptal=None: 0)
    monkeypatch.setattr(llm, "_saglik", lambda saniye=3: None)
    monkeypatch.setattr(llm, "_linux_llama_command", lambda pid: ["/opt/llama/llama-server", "--port", "8191"])

    state = {"orphan_alive": True, "stopped": 0, "started": 0}

    def _fake_port_sahibi():
        return 818181 if state["orphan_alive"] else None

    def _fake_durdur():
        state["stopped"] += 1
        state["orphan_alive"] = False
        try:
            pid_path.unlink()
        except OSError:
            pass

    class _FakeProc:
        pid = 828282

        def poll(self):
            return None

    def _fake_popen(*args, **kwargs):
        state["started"] += 1
        return _FakeProc()

    monkeypatch.setattr(llm, "_port_sahibi", _fake_port_sahibi)
    monkeypatch.setattr(llm, "durdur", _fake_durdur)
    monkeypatch.setattr(llm.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(llm, "_hazir_bekle", lambda pid, baslama, iptal=None: 15)

    ms = llm.baslat()

    assert ms == 15
    assert state["stopped"] == 1
    assert state["started"] == 1

