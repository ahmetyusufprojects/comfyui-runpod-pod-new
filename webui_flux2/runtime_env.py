"""Platform detection helpers for local, RunPod, and Google Colab runtimes."""

from __future__ import annotations

import os


def is_colab_mode() -> bool:
    """Return True when running inside Google Colab."""
    return os.environ.get("WEBUI_COLAB", "").strip() == "1"


def is_runpod_mode() -> bool:
    """Return True when running on RunPod (and not inside Google Colab)."""
    return os.environ.get("WEBUI_RUNPOD", "").strip() == "1" and not is_colab_mode()


def is_cloud_mode() -> bool:
    """Return True when running in any cloud runtime (RunPod or Google Colab)."""
    return os.environ.get("WEBUI_RUNPOD", "").strip() == "1" or is_colab_mode()


def platform_name() -> str:
    """Return canonical platform identifier: 'colab', 'runpod', or 'local'."""
    if is_colab_mode():
        return "colab"
    if os.environ.get("WEBUI_RUNPOD", "").strip() == "1":
        return "runpod"
    return "local"


def platform_label() -> str:
    """Return localized human-readable label for the active runtime platform."""
    return {
        "colab": "Google Colab",
        "runpod": "RunPod",
        "local": "Yerel",
    }[platform_name()]
