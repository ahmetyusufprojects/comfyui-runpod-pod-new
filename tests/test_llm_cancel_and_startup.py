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
