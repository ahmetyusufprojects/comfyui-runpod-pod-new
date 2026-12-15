from __future__ import annotations

import importlib
import subprocess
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
    assert installer._torch_cuda_wheel("570.124.06") == "cu128"
    assert installer._torch_cuda_wheel("580.82.07") == "cu130"
    assert installer._torch_cuda_wheel("620.70.10") == "cu130"


def _comfy_kitchen_tree(tmp_path):
    ext = (tmp_path / "comfy-venv" / "lib" / "python3.12" / "site-packages"
           / "comfy_kitchen" / "backends" / "cuda" / "_C.abi3.so")
    ext.parent.mkdir(parents=True)
    ext.write_bytes(b"synthetic")
    return ext


def _driver_stub(version):
    return SimpleNamespace(
        check_output=lambda *args, **kwargs: version + "\n",
        SubprocessError=subprocess.SubprocessError)


def test_reconcile_disables_comfy_kitchen_cuda_below_cu130(monkeypatch, tmp_path):
    installer, context = _installer(monkeypatch)
    ext = _comfy_kitchen_tree(tmp_path)
    context.ROOT = tmp_path
    context.subprocess = _driver_stub("570.124.06")

    assert installer._reconcile_comfy_kitchen_cuda() is True
    assert not ext.exists()
    assert ext.with_name("_C.abi3.so.disabled").is_file()
    # Idempotent on the next launch.
    assert installer._reconcile_comfy_kitchen_cuda() is False


def test_reconcile_keeps_comfy_kitchen_cuda_on_cu130(monkeypatch, tmp_path):
    installer, context = _installer(monkeypatch)
    ext = _comfy_kitchen_tree(tmp_path)
    context.ROOT = tmp_path
    context.subprocess = _driver_stub("580.82.07")

    assert installer._reconcile_comfy_kitchen_cuda() is False
    assert ext.is_file()


def test_disable_comfy_kitchen_cuda_without_ext_is_noop(monkeypatch, tmp_path):
    installer, context = _installer(monkeypatch)
    context.ROOT = tmp_path

    assert installer._disable_incompatible_comfy_kitchen_cuda("cu126") is False
