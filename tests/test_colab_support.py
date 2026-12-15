from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
WEBUI_DIR = REPO_ROOT / "webui_flux2"
if str(WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(WEBUI_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_storage(monkeypatch, tmp_path: Path):
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    ctx = SimpleNamespace(
        Path=Path,
        os=os,
        shutil=shutil,
        fcntl=__import__("fcntl"),
        ROOT=runtime,
        COMFY=runtime / "ComfyUI",
        LLAMA_RELEASE={},
        CATALOG={},
        _lock=threading.Lock(),
        _active=None,
        _queue=[],
        _comfy_process=None,
        _data_lock=None,
        _flex=None,
        _ready=False,
        _system_settings_path=None,
        _storage_mode="unknown",
        _state={},
        _active_progress={},
        _last_console_progress={},
        _stop_process=lambda _proc: None,
        _system_settings_read=lambda: {"default_download_order": [], "loras": [], "auto_download": False},
        _model_instances_apply=lambda _s: None,
        _register_lora_groups=lambda _s: None,
        _system_settings_write=lambda _s: None,
        _apply_saved_links=lambda _s: None,
        _system_settings_versions=lambda: [],
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.storage", None)
    storage = importlib.import_module("pod_setup_modules.storage")
    ctx.validate_mount = storage.validate_mount
    return storage, ctx


def test_validate_mount_accepts_non_root_mount_subdirectory(monkeypatch, tmp_path):
    storage, _ctx = _load_storage(monkeypatch, tmp_path)
    fake_mountinfo = "\n".join(
        [
            "29 1 0:25 / / rw,relatime - overlay overlay rw",
            "105 29 0:55 / /content/drive rw,nosuid,nodev - fuse.drive drive rw",
        ]
    )
    original_read_text = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        if str(self) == "/proc/self/mountinfo":
            return fake_mountinfo
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    monkeypatch.setenv("POD_VOLUME_MOUNT", "/content/drive/MyDrive/MoodyWebUI")
    monkeypatch.setenv("POD_ALLOW_EPHEMERAL_DATA", "0")

    assert storage.validate_mount() == Path("/content/drive/MyDrive/MoodyWebUI")


def test_validate_mount_rejects_path_backed_only_by_root(monkeypatch, tmp_path):
    storage, _ctx = _load_storage(monkeypatch, tmp_path)
    fake_mountinfo = "\n".join(
        [
            "29 1 0:25 / / rw,relatime - overlay overlay rw",
            "30 29 0:26 / /proc rw,nosuid,nodev,noexec - proc proc rw",
        ]
    )
    original_read_text = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        if str(self) == "/proc/self/mountinfo":
            return fake_mountinfo
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    monkeypatch.setenv("POD_VOLUME_MOUNT", "/content/drive/MyDrive/MoodyWebUI")
    monkeypatch.setenv("POD_ALLOW_EPHEMERAL_DATA", "0")

    try:
        storage.validate_mount()
    except RuntimeError as exc:
        assert "Kalıcı volume bağlı değil" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError when only / is mounted")

    monkeypatch.setenv("POD_ALLOW_EPHEMERAL_DATA", "1")
    assert storage.validate_mount() == Path("/")


def test_prepare_data_creates_active_mount_subdir_and_validates_flex_prefix(monkeypatch, tmp_path):
    storage, ctx = _load_storage(monkeypatch, tmp_path)
    target_mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    assert not target_mount.exists()

    ctx.validate_mount = lambda: target_mount.resolve()
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(target_mount))
    monkeypatch.setenv("POD_FLEX_PREFIX", "flex")
    monkeypatch.setenv("POD_FLEX_ENCRYPTION_KEY", "test-key")
    monkeypatch.setenv("WEBUI_AUTO_DOWNLOAD", "0")

    accounts = SimpleNamespace(dosya=str(ctx.ROOT / "user-data" / "kullanicilar.json"), kurulu_mu=lambda: False)
    try:
        storage.prepare_data(str(ctx.ROOT / "user-data"), accounts)
        assert target_mount.is_dir()
        assert (target_mount / "flex").is_dir()
        assert ctx._storage_mode == "persistent"
    finally:
        if ctx._data_lock is not None:
            ctx._data_lock.close()


def test_prepare_data_rejects_traversal_flex_prefix(monkeypatch, tmp_path):
    storage, ctx = _load_storage(monkeypatch, tmp_path)
    target_mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    ctx.validate_mount = lambda: target_mount.resolve()
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(target_mount))
    monkeypatch.setenv("POD_FLEX_PREFIX", "../escape")
    monkeypatch.setenv("POD_FLEX_ENCRYPTION_KEY", "test-key")

    accounts = SimpleNamespace(dosya=str(ctx.ROOT / "user-data" / "kullanicilar.json"), kurulu_mu=lambda: False)
    try:
        storage.prepare_data(str(ctx.ROOT / "user-data"), accounts)
    except RuntimeError as exc:
        assert "Flex dizini" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError for invalid POD_FLEX_PREFIX")


def test_clear_rebuildable_storage_never_deletes_symlinked_drive_models(monkeypatch, tmp_path):
    storage, ctx = _load_storage(monkeypatch, tmp_path)
    drive_root = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    drive_models = drive_root / "models"
    (drive_models / "diffusion_models").mkdir(parents=True)
    model_file = drive_models / "diffusion_models" / "zimage.safetensors"
    model_file.write_bytes(b"precious-weights")

    ctx.COMFY.mkdir(parents=True)
    (ctx.COMFY / "main.py").write_text("# comfy", encoding="utf-8")
    (ctx.COMFY / "models").symlink_to(drive_models)
    user_data = ctx.ROOT / "user-data"
    user_data.mkdir(parents=True)

    monkeypatch.setenv("WEBUI_DATA_ROOT", str(user_data))
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(drive_root))
    monkeypatch.delenv("POD_MODEL_STORAGE", raising=False)
    monkeypatch.setitem(sys.modules, "llm", SimpleNamespace(durdur=lambda: None))
    monkeypatch.setitem(sys.modules, "prompt_translation", SimpleNamespace(modeli_bosalt=lambda: None))

    storage.clear_rebuildable_storage()

    assert not ctx.COMFY.exists()
    assert model_file.is_file()
    assert model_file.read_bytes() == b"precious-weights"


def _make_handler(server_port: int, headers: dict[str, str]):
    import server

    handler = server.Handler.__new__(server.Handler)
    handler.headers = headers
    handler.server = SimpleNamespace(server_port=server_port)
    sent: list[tuple[int, bytes, str]] = []

    def fake_send(code, body, ctype="application/json", ek_baslik=None):
        raw = body.encode("utf-8") if isinstance(body, str) else body
        sent.append((code, raw, ctype))

    handler._send = fake_send
    return handler, sent


def test_origin_kontrol_allows_configured_https_origins_and_suffixes(monkeypatch):
    monkeypatch.setenv("WEBUI_ALLOWED_ORIGINS", "abc.trycloudflare.com,.colab.googleusercontent.com")

    ok_exact, sent_exact = _make_handler(
        8189, {"Host": "127.0.0.1:8189", "Origin": "https://abc.trycloudflare.com"}
    )
    assert ok_exact._origin_kontrol() is True
    assert sent_exact == []

    ok_suffix, sent_suffix = _make_handler(
        8192, {"Host": "127.0.0.1:8192", "Origin": "https://user-123.colab.googleusercontent.com"}
    )
    assert ok_suffix._origin_kontrol() is True
    assert sent_suffix == []

    bad_scheme, sent_bad_scheme = _make_handler(
        8189, {"Host": "127.0.0.1:8189", "Origin": "http://abc.trycloudflare.com"}
    )
    assert bad_scheme._origin_kontrol() is False
    assert sent_bad_scheme[0][0] == 403

    bad_host, sent_bad_host = _make_handler(
        8189, {"Host": "127.0.0.1:8189", "Origin": "https://evil.trycloudflare.com"}
    )
    assert bad_host._origin_kontrol() is False
    assert sent_bad_host[0][0] == 403

    bad_suffix, sent_bad_suffix = _make_handler(
        8189, {"Host": "127.0.0.1:8189", "Origin": "https://evilcolab.googleusercontent.com"}
    )
    assert bad_suffix._origin_kontrol() is False
    assert sent_bad_suffix[0][0] == 403


def test_serve_react_preview_injects_webui_port_meta(monkeypatch, tmp_path):
    import urllib.parse
    import server

    dist = tmp_path / "frontend-dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html><head><title>App</title></head><body></body></html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('ok');", encoding="utf-8")
    monkeypatch.setattr(server, "BASE_DIR", str(tmp_path))

    setup_handler, setup_sent = _make_handler(8192, {})
    setup_handler._serve_react_preview(urllib.parse.urlparse("/"))
    assert setup_sent[0][0] == 200
    assert b'<meta name="webui-port" content="8192">' in setup_sent[0][1]

    main_handler, main_sent = _make_handler(8189, {})
    main_handler._serve_react_preview(urllib.parse.urlparse("/index.html"))
    assert main_sent[0][0] == 200
    assert b'<meta name="webui-port" content="8189">' in main_sent[0][1]

    asset_handler, asset_sent = _make_handler(8192, {})
    asset_handler._serve_react_preview(urllib.parse.urlparse("/assets/app.js"))
    assert asset_sent[0][0] == 200
    assert asset_sent[0][1] == b"console.log('ok');"


def test_colab_launch_helpers_and_notebook_structure(monkeypatch, tmp_path):
    from colab import launch

    mountinfo = tmp_path / "mountinfo"
    mydrive = tmp_path / "drive" / "MyDrive"
    mydrive.mkdir(parents=True)

    mountinfo.write_text("29 1 0:25 / / rw - overlay overlay rw\n", encoding="utf-8")
    assert launch.verify_drive_mounted(tmp_path / "drive", mydrive, mountinfo) is False

    mountinfo.write_text(
        f"29 1 0:25 / / rw - overlay overlay rw\n105 29 0:55 / {tmp_path / 'drive'} rw - fuse.drive drive rw\n",
        encoding="utf-8",
    )
    assert launch.verify_drive_mounted(tmp_path / "drive", mydrive, mountinfo) is True

    assert launch.extract_trycloudflare_url("INF |  https://alpha-beta-123.trycloudflare.com  |") == "https://alpha-beta-123.trycloudflare.com"
    assert launch.extract_trycloudflare_url("no tunnel here") is None

    env = {"COLAB_NONINTERACTIVE": "1"}
    launch.resolve_secrets(env)
    assert env["POD_ALLOW_EPHEMERAL_DATA"] == "1"

    env_with_key = {"COLAB_NONINTERACTIVE": "1", "POD_FLEX_ENCRYPTION_KEY": "secret"}
    launch.resolve_secrets(env_with_key)
    assert env_with_key["POD_ALLOW_EPHEMERAL_DATA"] == "0"

    notebook_path = REPO_ROOT / "colab" / "ComfyUI_WebUI_Colab.ipynb"
    notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
    assert notebook["nbformat"] == 4
    assert len(notebook["cells"]) == 1
    assert notebook["cells"][0]["cell_type"] == "code"
    source = "".join(notebook["cells"][0]["source"])
    assert "drive.mount" in source
    assert "runpod/gallery-first" in source
    assert "launch.py" in source


def test_install_comfy_preserves_preexisting_models_symlink(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    comfy = runtime / "ComfyUI"
    drive_models = tmp_path / "drive" / "MyDrive" / "MoodyWebUI" / "models"
    drive_models.mkdir(parents=True)
    marker_file = drive_models / "checkpoints" / "existing.safetensors"
    marker_file.parent.mkdir(parents=True)
    marker_file.write_bytes(b"keep-me")
    comfy.mkdir(parents=True)
    (comfy / "models").symlink_to(drive_models)

    src_repo = tmp_path / "fake-comfy-src"
    (src_repo / "models" / "checkpoints").mkdir(parents=True)
    (src_repo / "models" / "checkpoints" / "put_here").write_text("placeholder", encoding="utf-8")
    (src_repo / "main.py").write_text("print('comfy')", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=src_repo, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=src_repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=src_repo, check=True)
    subprocess.run(["git", "add", "."], cwd=src_repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=src_repo, check=True, stdout=subprocess.DEVNULL)

    import shutil as _shutil
    import time as _time

    def fake_command(cmd, _label, cwd=None, cancel=None):
        if cmd[:2] == ["git", "fetch"]:
            cmd = ["git", "fetch", "--depth", "1", str(src_repo), "HEAD"]
        if cmd[0] == "git":
            subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ctx = SimpleNamespace(
        COMFY=comfy,
        ROOT=runtime,
        COMFY_REF="HEAD",
        os=os,
        shutil=_shutil,
        time=_time,
        subprocess=subprocess,
        sys=sys,
        _command=fake_command,
    )
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.installer", None)
    installer = importlib.import_module("pod_setup_modules.installer")
    installer._torch_smoke = lambda _python_path: True  # sentetik ortamda gerçek torch yok

    installer._install_comfy(threading.Event())

    assert (comfy / ".pod-ready").read_text(encoding="utf-8").startswith("HEAD|")
    assert (comfy / "models").is_symlink()
    assert (comfy / "models").resolve() == drive_models.resolve()
    assert marker_file.read_bytes() == b"keep-me"


def test_ensure_system_packages_skips_python3_venv(monkeypatch):
    from colab import launch

    commands: list[list[str]] = []

    def fake_which(name: str):
        return None if name in ("gpg", "ffmpeg") else "/usr/bin/" + name

    def fake_run(cmd, env=None, cwd=None, text=True, capture_output=True):
        commands.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(launch.shutil, "which", fake_which)
    monkeypatch.setattr(launch.subprocess, "run", fake_run)

    launch.ensure_system_packages()

    assert commands[0] == ["apt-get", "update", "-qq"]
    assert commands[1][:4] == ["apt-get", "install", "-y", "-qq"]
    assert "gnupg" in commands[1]
    assert "ffmpeg" in commands[1]
    assert "python3-venv" not in commands[1]


def test_ensure_venv_uses_uv_python_312_and_reuses_stamped_venv(monkeypatch, tmp_path):
    from colab import launch

    venv_dir = tmp_path / "webui-venv"
    fake_uv = tmp_path / "uv"
    fake_uv.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_uv.chmod(0o755)

    commands: list[list[str]] = []

    def fake_run(cmd, env=None, cwd=None, text=True, capture_output=True):
        commands.append(list(cmd))
        if cmd[:2] == [str(fake_uv), "venv"]:
            (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
            (venv_dir / "bin" / "python").write_text("", encoding="utf-8")
        elif cmd[:3] == [str(fake_uv), "pip", "install"]:
            (venv_dir / "bin" / "uv").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(launch, "VENV_DIR", venv_dir)
    monkeypatch.setattr(launch, "_find_uv", lambda: fake_uv)
    monkeypatch.setattr(launch.subprocess, "run", fake_run)

    py_bin, uv_bin = launch.ensure_venv()
    assert py_bin == venv_dir / "bin" / "python"
    assert uv_bin == venv_dir / "bin" / "uv"
    assert commands[0] == [
        str(fake_uv),
        "venv",
        "--clear",
        "--seed",
        "--python",
        "3.12",
        str(venv_dir),
    ]
    assert commands[1][:6] == [
        str(fake_uv),
        "pip",
        "install",
        "--python",
        str(venv_dir / "bin" / "python"),
        "--no-cache",
    ]

    # Second call should reuse the stamped venv without invoking uv again.
    commands.clear()
    py_bin2, uv_bin2 = launch.ensure_venv()
    assert py_bin2 == py_bin
    assert uv_bin2 == uv_bin
    assert commands == []


def test_ensure_venv_fallback_without_uv_and_error_reporting(monkeypatch, tmp_path, capsys):
    from colab import launch

    venv_dir = tmp_path / "webui-venv-fallback"
    commands: list[list[str]] = []

    def fake_run(cmd, env=None, cwd=None, text=True, capture_output=True):
        commands.append(list(cmd))
        if cmd[:3] == [sys.executable, "-m", "venv"]:
            (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
            (venv_dir / "bin" / "python").write_text("", encoding="utf-8")
            (venv_dir / "bin" / "pip").write_text("", encoding="utf-8")
        elif cmd[:2] == [str(venv_dir / "bin" / "pip"), "install"]:
            (venv_dir / "bin" / "uv").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(launch, "VENV_DIR", venv_dir)
    monkeypatch.setattr(launch, "_ensure_uv_bootstrap", lambda: None)
    monkeypatch.setattr(launch.subprocess, "run", fake_run)

    py_bin, uv_bin = launch.ensure_venv()
    assert py_bin == venv_dir / "bin" / "python"
    assert uv_bin == venv_dir / "bin" / "uv"
    assert any(cmd[:3] == [sys.executable, "-m", "venv"] for cmd in commands)
    assert any(cmd[0] == str(venv_dir / "bin" / "pip") for cmd in commands)

    # Verify _run_checked prints stderr on failure.
    monkeypatch.setattr(
        launch.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "ensurepip missing"),
    )
    try:
        launch._run_checked(["false"], label="test-cmd")
    except subprocess.CalledProcessError:
        pass
    else:
        raise AssertionError("Expected CalledProcessError")
    captured = capsys.readouterr()
    assert "ensurepip missing" in captured.err


def test_discover_colab_proxy_url_and_allowed_origins(monkeypatch, tmp_path):
    from colab import launch

    calls: list[str] = []

    def fake_eval_js(expr: str):
        calls.append(expr)
        if "8189" in expr:
            return "https://abc-8189.colab.googleusercontent.com/"
        if "{'cache': False}" in expr:
            raise RuntimeError("cache option unsupported")
        return "https://xyz-8192.colab.googleusercontent.com"

    fake_colab = SimpleNamespace(output=SimpleNamespace(eval_js=fake_eval_js))
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(colab=fake_colab))
    monkeypatch.setitem(sys.modules, "google.colab", fake_colab)
    monkeypatch.setattr(launch, "ensure_cloudflared", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not download cloudflared")))

    endpoints = launch.expose_webui_endpoints({})

    assert endpoints.webui_url == "https://abc-8189.colab.googleusercontent.com"
    assert endpoints.setup_url == "https://xyz-8192.colab.googleusercontent.com"
    assert endpoints.tunnels == []
    assert calls == [
        "google.colab.kernel.proxyPort(8189, {'cache': False})",
        "google.colab.kernel.proxyPort(8192, {'cache': False})",
        "google.colab.kernel.proxyPort(8192)",
    ]

    env = launch.build_server_env(
        uv_bin=tmp_path / "uv",
        allowed_origins=endpoints.allowed_origins,
        base_env={"WEBUI_ALLOWED_ORIGINS": "existing.trycloudflare.com"},
    )
    assert env["WEBUI_ALLOWED_ORIGINS"] == (
        "existing.trycloudflare.com,"
        "abc-8189.colab.googleusercontent.com,"
        "xyz-8192.colab.googleusercontent.com"
    )
    assert launch._build_setup_surface_url("https://xyz-8192.colab.googleusercontent.com/") == (
        "https://xyz-8192.colab.googleusercontent.com/?surface=setup"
    )


def test_cloudflared_429_falls_back_to_localhostrun_without_crashing(monkeypatch):
    from colab import launch

    monkeypatch.setattr(launch, "discover_colab_proxy_url", lambda _port: None)
    monkeypatch.setattr(launch, "ensure_cloudflared", lambda: Path("/opt/bin/cloudflared"))
    monkeypatch.setattr(launch, "ensure_ssh_client", lambda: "/usr/bin/ssh")
    monkeypatch.setattr(launch.time, "sleep", lambda _s: None)

    started_cmds: list[list[str]] = []

    class FakeProc:
        def __init__(self, lines: list[str], returncode: int | None):
            self.stdout = iter(lines)
            self._returncode = returncode

        def poll(self):
            return self._returncode

        def terminate(self):
            self._returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self._returncode = -9

    def fake_popen(cmd, **_kwargs):
        started_cmds.append(list(cmd))
        if cmd[0] == "/opt/bin/cloudflared":
            return FakeProc(
                [
                    "ERR failed to unmarshal quick Tunnel\n",
                    "failed to request quick Tunnel: quick tunnel provisioning failed with status 429: [10000] Tunnelstore request failed\n",
                ],
                1,
            )
        port = cmd[-2].split(":")[-1]
        sub = "web8189" if port == "8189" else "setup8192"
        return FakeProc(
            [
                "authenticated as anonymous user\n",
                f"{sub}.lhr.life tunneled with tls termination, https://{sub}.lhr.life\n",
            ],
            None,
        )

    monkeypatch.setattr(launch.subprocess, "Popen", fake_popen)

    endpoints = launch.expose_webui_endpoints({"COLAB_TUNNEL_MODE": "auto"})

    assert endpoints.webui_url == "https://web8189.lhr.life"
    assert endpoints.setup_url == "https://setup8192.lhr.life"
    assert endpoints.allowed_origins == "web8189.lhr.life,setup8192.lhr.life"
    # First port tries cloudflared (with 2 attempts), gets 429, then skips cloudflared for second port.
    cloudflared_calls = [c for c in started_cmds if c[0] == "/opt/bin/cloudflared"]
    ssh_calls = [c for c in started_cmds if c[0] == "/usr/bin/ssh"]
    assert len(cloudflared_calls) == 2
    assert len(ssh_calls) == 2
    assert "nokey@localhost.run" in ssh_calls[0]
    assert "-R" in ssh_calls[0]
    assert "80:127.0.0.1:8189" in ssh_calls[0]


def test_colab_proxy_survives_public_tunnel_429_and_ssh_failure(monkeypatch):
    from colab import launch

    monkeypatch.setattr(
        launch,
        "discover_colab_proxy_url",
        lambda port: f"https://proxy-{port}.colab.googleusercontent.com",
    )
    monkeypatch.setattr(launch, "ensure_cloudflared", lambda: Path("/opt/bin/cloudflared"))
    monkeypatch.setattr(
        launch,
        "_start_tunnel",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            launch.CloudflaredRateLimitError("status 429: Tunnelstore request failed")
        ),
    )
    monkeypatch.setattr(
        launch,
        "_start_localhostrun_tunnel",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ssh failed")),
    )

    endpoints = launch.expose_webui_endpoints(
        {"COLAB_TUNNEL_MODE": "auto", "COLAB_PUBLIC_TUNNEL": "1"}
    )
    assert endpoints.webui_url == "https://proxy-8189.colab.googleusercontent.com"
    assert endpoints.setup_url == "https://proxy-8192.colab.googleusercontent.com"
    assert endpoints.tunnels == []
    assert endpoints.allowed_origins == (
        "proxy-8189.colab.googleusercontent.com,proxy-8192.colab.googleusercontent.com"
    )


def test_localhostrun_url_extraction_and_tunnel_mode_validation():
    from colab import launch

    assert launch.extract_localhostrun_url("See https://localhost.run/docs/intro") is None
    assert launch.extract_localhostrun_url("Manage at https://admin.localhost.run") is None
    assert (
        launch.extract_localhostrun_url(
            "\x1b[32mabc123.lhr.life tunneled with tls termination, https://ABC123.lhr.life\x1b[0m"
        )
        == "https://abc123.lhr.life"
    )
    assert (
        launch.extract_localhostrun_url("your url is: https://happy-owl-9.localhost.run")
        == "https://happy-owl-9.localhost.run"
    )
    assert (
        launch.extract_localhostrun_url("tunnel: https://node-42.lhrtunnel.link")
        == "https://node-42.lhrtunnel.link"
    )
    assert launch.is_cloudflared_rate_limited("quick tunnel provisioning failed with status 429: [10000] Tunnelstore request failed") is True
    assert launch.is_cloudflared_rate_limited("connected on port 4290") is False

    assert launch.get_tunnel_mode({}) == "auto"
    assert launch.get_tunnel_mode({"COLAB_TUNNEL_MODE": " COLAB "}) == "colab"
    try:
        launch.get_tunnel_mode({"COLAB_TUNNEL_MODE": "invalid"})
    except ValueError as exc:
        assert "COLAB_TUNNEL_MODE" in str(exc)
    else:
        raise AssertionError("Expected ValueError for invalid COLAB_TUNNEL_MODE")


def test_server_colab_proxy_origin_forwarded_proto_and_cookies(monkeypatch):
    import server

    monkeypatch.setenv(
        "WEBUI_ALLOWED_ORIGINS",
        "https://proxy-8189.colab.googleusercontent.com/,https://proxy-8192.colab.googleusercontent.com",
    )

    ok_8192, sent_8192 = _make_handler(
        8192,
        {
            "Host": "127.0.0.1:8192",
            "Origin": "https://proxy-8192.colab.googleusercontent.com",
            "Referer": "https://proxy-8192.colab.googleusercontent.com/?surface=setup",
            "X-Forwarded-Proto": "https",
        },
    )
    assert ok_8192._origin_kontrol() is True
    assert sent_8192 == []
    assert "; Secure" in ok_8192._oturum_cerezi("tok")[0][1]
    assert "; Secure" in ok_8192._cerez_sil()[0][1]

    downgraded, sent_downgraded = _make_handler(
        8189,
        {
            "Host": "proxy-8189.colab.googleusercontent.com",
            "Origin": "http://proxy-8189.colab.googleusercontent.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert downgraded._origin_kontrol() is False
    assert sent_downgraded[0][0] == 403

    local_http, _ = _make_handler(8189, {"Host": "127.0.0.1:8189"})
    assert "; Secure" not in local_http._oturum_cerezi("tok")[0][1]
    assert "; Secure" not in local_http._cerez_sil()[0][1]


def test_volume_backups_crud_and_security(monkeypatch, tmp_path):
    import flex_store
    volume_backups = flex_store.volume_backups

    mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    mount.mkdir(parents=True)
    fake_pod = SimpleNamespace(validate_mount=lambda: Path("/"))
    monkeypatch.setitem(sys.modules, "pod_setup", fake_pod)
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(mount))
    monkeypatch.setenv("POD_BACKUP_PREFIX", "backups")
    monkeypatch.setenv("POD_VOLUME_LABEL", "Google Drive")

    disabled = volume_backups.status()
    assert disabled["enabled"] is False
    assert disabled["label"] == "Google Drive"
    assert disabled["path"] == ""
    assert disabled["error"]

    try:
        volume_backups.list_backups()
    except volume_backups.VolumeBackupError:
        pass
    else:
        raise AssertionError("Expected VolumeBackupError when volume is unmounted")

    fake_pod.validate_mount = lambda: mount
    enabled = volume_backups.status()
    assert enabled == {
        "enabled": True,
        "label": "Google Drive",
        "path": str(mount / "backups"),
        "error": "",
    }
    assert volume_backups.list_backups() == {"backups": [], "truncated": False}

    src = tmp_path / "local-backup.wuis.gpg"
    payload = b"encrypted-gpg-payload-bytes"
    src.write_bytes(payload)
    uploaded = volume_backups.upload_file(
        src, "Benim Yedeğim", metadata={"has_media": False}
    )
    backup_id = uploaded["id"]
    assert volume_backups.is_backup_id(backup_id) is True
    assert uploaded["size"] == len(payload)
    assert (mount / "backups" / backup_id).is_file()
    assert (mount / "backups" / f"{backup_id}.meta.json").is_file()
    assert not any(p.name.startswith(".tmp-") for p in (mount / "backups").iterdir())

    listed = volume_backups.list_backups()
    assert len(listed["backups"]) == 1
    entry = listed["backups"][0]
    assert entry["id"] == backup_id
    assert entry["size"] == len(payload)
    assert entry["has_media"] is False
    assert entry["created_at"]

    head = volume_backups.head_backup(backup_id)
    assert head["id"] == backup_id
    assert head["size"] == len(payload)

    obj = volume_backups.get_object(backup_id)
    try:
        assert obj["ContentLength"] == len(payload)
        assert obj["Body"].read() == payload
    finally:
        obj["Body"].close()

    dest = tmp_path / "downloaded.wuis.gpg"
    assert volume_backups.download_file(backup_id, dest) == len(payload)
    assert dest.read_bytes() == payload

    for bad_id in (
        "../evil.wuis.gpg",
        "sub/evil.wuis.gpg",
        "sub\\evil.wuis.gpg",
        ".hidden.wuis.gpg",
        "plain.txt",
        "",
        None,
    ):
        assert volume_backups.is_backup_id(bad_id) is False
        try:
            volume_backups.head_backup(bad_id)  # type: ignore[arg-type]
        except volume_backups.VolumeBackupError:
            pass
        else:
            raise AssertionError(f"Expected VolumeBackupError for {bad_id!r}")

    monkeypatch.setenv("POD_BACKUP_PREFIX", "../escape")
    bad_status = volume_backups.status()
    assert bad_status["enabled"] is False
    monkeypatch.setenv("POD_BACKUP_PREFIX", "backups")

    volume_backups.delete_backup(backup_id)
    assert volume_backups.list_backups()["backups"] == []
    assert not (mount / "backups" / f"{backup_id}.meta.json").exists()


def test_storage_status_reports_volume_and_flex_flags(monkeypatch, tmp_path):
    storage, ctx = _load_storage(monkeypatch, tmp_path)
    mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    mount.mkdir(parents=True)

    monkeypatch.setenv("POD_VOLUME_MOUNT", str(mount))
    monkeypatch.setenv("POD_VOLUME_LABEL", "Google Drive")
    monkeypatch.setenv("POD_BACKUP_PREFIX", "backups")
    monkeypatch.setenv("POD_FLEX_PREFIX", "flex")
    monkeypatch.delenv("POD_FLEX_ENCRYPTION_KEY", raising=False)

    ctx.validate_mount = lambda: Path("/")
    ctx._storage_mode = "ephemeral"
    ctx._flex = None
    unmounted = storage.storage_status()
    assert unmounted == {
        "storage_mode": "ephemeral",
        "storage_persistent": False,
        "volume_attached": False,
        "volume_label": "Google Drive",
        "backup_dir_available": False,
        "backup_dir": "",
        "flex_configured": False,
        "flex_key_missing": False,
    }

    ctx.validate_mount = lambda: mount.resolve()
    unkeyed = storage.storage_status()
    assert unkeyed == {
        "storage_mode": "ephemeral",
        "storage_persistent": False,
        "volume_attached": True,
        "volume_label": "Google Drive",
        "backup_dir_available": True,
        "backup_dir": str((mount / "backups").resolve()),
        "flex_configured": False,
        "flex_key_missing": True,
    }

    monkeypatch.setenv("POD_FLEX_ENCRYPTION_KEY", "secret-key")
    ctx._storage_mode = "persistent"
    ctx._flex = object()
    keyed = storage.storage_status()
    assert keyed == {
        "storage_mode": "persistent",
        "storage_persistent": True,
        "volume_attached": True,
        "volume_label": "Google Drive",
        "backup_dir_available": True,
        "backup_dir": str((mount / "backups").resolve()),
        "flex_configured": True,
        "flex_key_missing": False,
    }


def test_settings_write_triggers_checkpoint_outside_bootstrap(monkeypatch, tmp_path):
    import re as _re

    checkpoints: list[str] = []
    settings_path = tmp_path / "user-data" / "system-settings.json"
    ctx = SimpleNamespace(
        json=json,
        hashlib=__import__("hashlib"),
        time=__import__("time"),
        os=os,
        re=_re,
        _system_settings_path=settings_path,
        _bootstrapping=False,
        checkpoint=lambda: checkpoints.append("called"),
    )
    ctx._system_settings_versions = lambda: []
    monkeypatch.setitem(sys.modules, "pod_setup", ctx)
    sys.modules.pop("pod_setup_modules.settings", None)
    settings_mod = importlib.import_module("pod_setup_modules.settings")
    ctx._system_settings_versions = settings_mod._system_settings_versions

    ctx._bootstrapping = True
    settings_mod._system_settings_write({"schema": 1, "auto_download": False})
    assert checkpoints == []

    ctx._bootstrapping = False
    settings_mod._system_settings_write({"schema": 1, "auto_download": True})
    assert checkpoints == ["called"]


def test_volume_backups_and_flex_checkpoint_routes(monkeypatch, tmp_path):
    import io
    import shutil as _shutil
    import tempfile
    import urllib.parse
    import flex_store
    volume_backups = flex_store.volume_backups
    from api.legacy_setup_routes import handle_setup_get, handle_setup_post

    mount = tmp_path / "drive" / "MyDrive" / "MoodyWebUI"
    mount.mkdir(parents=True)
    data_root = tmp_path / "user-data"
    data_root.mkdir(parents=True)
    fake_pod = SimpleNamespace(
        validate_mount=lambda: mount.resolve(),
        is_ready=lambda: True,
        _lock=threading.Lock(),
        _active=None,
        _queue=[],
        _flex=None,
        _system_settings_path=data_root / "system-settings.json",
        storage_status=lambda: {"storage_mode": "ephemeral", "storage_persistent": False},
        checkpoint=lambda: checkpoint_calls.append("checkpoint"),
        refresh_data_lock=lambda: None,
        refresh_after_system_import=lambda: {"model_count": 2, "lora_count": 1, "queued_after_restore": 0},
    )
    checkpoint_calls: list[str] = []
    monkeypatch.setitem(sys.modules, "pod_setup", fake_pod)
    monkeypatch.setenv("POD_VOLUME_MOUNT", str(mount))
    monkeypatch.setenv("POD_BACKUP_PREFIX", "backups")
    monkeypatch.setenv("POD_VOLUME_LABEL", "Google Drive")

    import contextlib

    progress_store: dict[str, dict] = {}
    import_calls: list[dict] = []

    @contextlib.contextmanager
    def fake_prepare_backup(password, medya_haric=False):
        p = tmp_path / "staged-export.wuis.gpg"
        p.write_bytes(f"enc:{password}:{medya_haric}".encode("utf-8"))
        yield str(p)

    def fake_start_job(token, worker, complete_stage):
        res = worker()
        progress_store[token] = {"status": "complete", "stage": complete_stage, "result": res, "error": ""}
        return True

    def fake_import(path, parola, d_root, s_path, ilerleme=None):
        if parola != "correct-pass":
            raise RuntimeError("Parola yanlış")
        if ilerleme:
            ilerleme({"durum": "sisteme_yerlestiriliyor"})
        import_calls.append({"bytes": Path(path).read_bytes(), "data_root": d_root})
        return {"kullanici_sayisi": 1}

    runtime = SimpleNamespace(
        os=os,
        json=json,
        shutil=_shutil,
        tempfile=tempfile,
        uuid=__import__("uuid"),
        urllib=urllib,
        DATA_ROOT=str(data_root),
        volume_backups=volume_backups,
        pod_setup=fake_pod,
        kasa=SimpleNamespace(
            KasaHatasi=RuntimeError,
            hepsini_kapat=lambda: {"user": True},
            sistem_yedegi_ice_aktar=fake_import,
        ),
        _sistem_yedegi_hazirla=fake_prepare_backup,
        _backup_progress_set=lambda tok, **kw: progress_store.setdefault(tok, {}).update(kw),
        _backup_upload_path=lambda tok: str(tmp_path / f"up-{tok}") if tok else None,
        _r2_progress_callback=lambda tok, stg, tot: (lambda _amt: None),
        _r2_start_job=fake_start_job,
        _system_backup_lock=threading.Lock(),
        _isler_kilit=threading.Lock(),
        _kuyruk_calismasi=False,
        _ceviri_calismasi=False,
        _kuyruk=[],
        _ceviri_kuyrugu=[],
        _http_yazma_kosulu=threading.Condition(),
        _http_yazma_istekleri=set(),
        _kapatma_istegi=threading.Event(),
    )

    class RouteHandler:
        def __init__(self, body: bytes = b"", headers: dict[str, str] | None = None):
            self.headers = headers or {}
            self.rfile = io.BytesIO(body)
            self.wfile = io.BytesIO()
            self.status_code = 0
            self.resp_headers: list[tuple[str, str]] = []
            self.sent_body = b""
            self.allow_origin = True
            self.allow_auth = True

        def _origin_kontrol(self):
            if not self.allow_origin:
                self._send(403, '{"hata":"origin hatasi"}')
                return False
            return True

        def _setup_yetkili(self):
            if not self.allow_auth:
                self._send(401, '{"hata":"giris gerekli"}')
                return False
            return True

        def _json_oku(self):
            return json.loads(self.rfile.read().decode("utf-8") or "{}")

        def _send(self, code, body, ctype="application/json", ek_baslik=None):
            self.status_code = code
            self.sent_body = body.encode("utf-8") if isinstance(body, str) else body

        def send_response(self, code):
            self.status_code = code

        def send_header(self, k, v):
            self.resp_headers.append((k, v))

        def end_headers(self):
            pass

    # 1. Create backup without media (include_media=False)
    h_create = RouteHandler(
        json.dumps({"name": "Colab Test", "include_media": False}).encode("utf-8"),
        headers={"X-Backup-Password": "correct-pass"},
    )
    handle_setup_post(h_create, urllib.parse.urlsplit("/api/volume-backups/create"), runtime)
    assert h_create.status_code == 202
    job_id = json.loads(h_create.sent_body)["job_id"]
    created_id = progress_store[job_id]["result"]["id"]

    # 2. List backups via GET /api/volume-backups
    h_list = RouteHandler()
    handle_setup_get(h_list, urllib.parse.urlsplit("/api/volume-backups"), runtime)
    assert h_list.status_code == 200
    list_payload = json.loads(h_list.sent_body)
    assert list_payload["enabled"] is True
    assert list_payload["label"] == "Google Drive"
    assert len(list_payload["backups"]) == 1
    assert list_payload["backups"][0]["id"] == created_id
    assert list_payload["backups"][0]["has_media"] is False

    # 3. Download backup
    h_dl = RouteHandler()
    handle_setup_get(h_dl, urllib.parse.urlsplit(f"/api/volume-backups/download?id={created_id}"), runtime)
    assert h_dl.status_code == 200
    assert h_dl.wfile.getvalue() == b"enc:correct-pass:True"

    # 4. Restore backup (triggers checkpoint)
    h_restore = RouteHandler(
        json.dumps({"id": created_id}).encode("utf-8"),
        headers={"X-Backup-Password": "correct-pass"},
    )
    handle_setup_post(h_restore, urllib.parse.urlsplit("/api/volume-backups/restore"), runtime)
    assert h_restore.status_code == 200
    restore_payload = json.loads(h_restore.sent_body)
    assert restore_payload["model_sayisi"] == 2
    assert restore_payload["lora_sayisi"] == 1
    assert import_calls[0]["bytes"] == b"enc:correct-pass:True"
    assert checkpoint_calls == ["checkpoint"]

    # 5. Flex checkpoint route: 409 when inactive, 200 when active
    h_flex_off = RouteHandler(b"{}")
    handle_setup_post(h_flex_off, urllib.parse.urlsplit("/api/flex-checkpoint"), runtime)
    assert h_flex_off.status_code == 409

    fake_pod._flex = object()
    fake_pod.storage_status = lambda: {"storage_mode": "persistent", "storage_persistent": True}
    h_flex_on = RouteHandler(b"{}")
    handle_setup_post(h_flex_on, urllib.parse.urlsplit("/api/flex-checkpoint"), runtime)
    assert h_flex_on.status_code == 200
    assert json.loads(h_flex_on.sent_body)["synced"] is True
    assert len(checkpoint_calls) == 2

    # 6. Delete backup and path traversal / auth checks
    h_bad_del = RouteHandler(json.dumps({"id": "../evil.wuis.gpg"}).encode("utf-8"))
    handle_setup_post(h_bad_del, urllib.parse.urlsplit("/api/volume-backups/delete"), runtime)
    assert h_bad_del.status_code == 400

    h_del = RouteHandler(json.dumps({"id": created_id}).encode("utf-8"))
    handle_setup_post(h_del, urllib.parse.urlsplit("/api/volume-backups/delete"), runtime)
    assert h_del.status_code == 200
    assert volume_backups.list_backups()["backups"] == []

    h_forbidden = RouteHandler(b"{}")
    h_forbidden.allow_origin = False
    handle_setup_post(h_forbidden, urllib.parse.urlsplit("/api/volume-backups/create"), runtime)
    assert h_forbidden.status_code == 403


def test_colab_launch_backup_env_and_existing_flex_notice(tmp_path, capsys):
    from colab import launch

    env = launch.build_server_env(
        uv_bin=tmp_path / "uv",
        allowed_origins="proxy-8189.colab.googleusercontent.com",
        base_env={"POD_VOLUME_MOUNT": str(tmp_path / "drive")},
    )
    assert env["POD_BACKUP_PREFIX"] == "backups"
    assert env["POD_VOLUME_LABEL"] == "Google Drive"

    flex_dir = tmp_path / "drive" / "flex"
    flex_dir.mkdir(parents=True)
    (flex_dir / "12345-abcdef.tar.gpg").write_bytes(b"snapshot")
    res_env = {
        "COLAB_NONINTERACTIVE": "1",
        "POD_VOLUME_MOUNT": str(tmp_path / "drive"),
        "POD_FLEX_PREFIX": "flex",
    }
    launch.resolve_secrets(res_env)
    out = capsys.readouterr().out
    assert "mevcut şifreli Flex yedekleri bulundu" in out

