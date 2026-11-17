from __future__ import annotations

import importlib
import sys
import threading
from types import SimpleNamespace


def _installer(monkeypatch):
    context = SimpleNamespace(
        _lock=threading.Lock(),
        _queue=["other", "dependency", "target", "last"],
        _active="active-job",
        _bagimlilik_sirasi=lambda group: ["dependency", group],
    )
    monkeypatch.setitem(sys.modules, "pod_setup", context)
    sys.modules.pop("pod_setup_modules.installer", None)
    return importlib.import_module("pod_setup_modules.installer"), context


def test_move_next_places_job_after_active_and_keeps_dependency_order(monkeypatch):
    installer, context = _installer(monkeypatch)

    installer.move("target", "sonraki")

    assert context._active == "active-job"
    assert context._queue == ["dependency", "target", "other", "last"]


def test_move_next_without_queued_dependency_only_moves_requested_job(monkeypatch):
    installer, context = _installer(monkeypatch)
    context._queue = ["other", "target", "last"]

    installer.move("target", "sonraki")

    assert context._queue == ["target", "other", "last"]


def test_move_next_requires_queued_job(monkeypatch):
    installer, context = _installer(monkeypatch)
    context._queue = ["other"]

    try:
        installer.move("target", "sonraki")
    except RuntimeError as error:
        assert "bekleyen" in str(error)
    else:
        raise AssertionError("nonqueued job must not be moved")


def test_cuda_wheel_supports_12_4_driver_branch(monkeypatch):
    installer, _ = _installer(monkeypatch)

    assert installer._torch_cuda_wheel("550.127.05") == "cu126"
    assert installer._torch_cuda_wheel("570.124.06") == "cu126"
    assert installer._torch_cuda_wheel("580.82.07") == "cu130"
