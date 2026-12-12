"""Stage only source files from the latest successfully built gallery image."""
import io
import base64
import json
import os
import py_compile
import re
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

try:
    from runtime_env import is_colab_mode
except ImportError:
    from .runtime_env import is_colab_mode

ROOT = Path(os.environ.get('POD_RUNTIME_ROOT', '/opt/runtime')) / 'app-update'
REPO = 'ahmetyusufprojects/comfyui-runpod-pod'
BRANCH = 'runpod%2Fgallery-first'
CHANNELS = ('stable', 'beta')
_CHANNEL_CACHE = None

def colab_branch():
    """Return the configured git branch name for Colab updates."""
    return (os.environ.get('COLAB_BRANCH') or 'colab').strip() or 'colab'


def _repo_root():
    return Path(__file__).resolve().parent.parent


def check_colab_update(repo_root=None, branch=None):
    """Fetch origin/<branch> and compare local HEAD against remote commit."""
    root = Path(repo_root) if repo_root is not None else _repo_root()
    target_branch = (branch or colab_branch()).strip() or 'colab'
    fetch = subprocess.run(
        ['git', '-C', str(root), 'fetch', '--quiet', 'origin', target_branch],
        text=True, capture_output=True, timeout=45,
    )
    if fetch.returncode != 0:
        detail = (fetch.stderr or fetch.stdout or '').strip()[:200]
        raise RuntimeError(f'Git güncelleme kontrolü başarısız: {detail or "origin erişilemedi"}')
    local = subprocess.run(
        ['git', '-C', str(root), 'rev-parse', 'HEAD'],
        text=True, capture_output=True, timeout=15,
    )
    remote = subprocess.run(
        ['git', '-C', str(root), 'rev-parse', f'origin/{target_branch}'],
        text=True, capture_output=True, timeout=15,
    )
    if local.returncode != 0 or remote.returncode != 0:
        raise RuntimeError('Git sürüm bilgisi okunamadı.')
    local_commit = local.stdout.strip()
    remote_commit = remote.stdout.strip()
    return {
        'branch': target_branch,
        'current_commit': local_commit,
        'remote_commit': remote_commit,
        'update_available': bool(local_commit and remote_commit and local_commit != remote_commit),
    }


def write_colab_restart_marker(*, action='update', branch=None, runtime_root=None, rebuild_frontend=False):
    """Write <POD_RUNTIME_ROOT>/colab-restart.json for colab/launch.py supervision."""
    root = Path(runtime_root) if runtime_root is not None else Path(os.environ.get('POD_RUNTIME_ROOT', '/opt/runtime'))
    root.mkdir(parents=True, exist_ok=True)
    target_branch = (branch or colab_branch()).strip() or 'colab'
    normalized_action = str(action or 'restart').strip().lower()
    wants_update = normalized_action == 'update'
    payload = {
        'action': 'update' if wants_update else 'restart',
        'branch': target_branch,
        'update': wants_update,
        'git_pull': wants_update,
    }
    if rebuild_frontend:
        payload['rebuild_frontend'] = True
    marker = root / 'colab-restart.json'
    marker.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    return marker


def image_channel():
    """Return the update channel selected by the RunPod template or Colab branch."""
    if is_colab_mode():
        return colab_branch()
    global _CHANNEL_CACHE
    configured = os.environ.get('WEBUI_IMAGE_CHANNEL')
    if configured:
        value = configured.strip().lower()
        if value not in CHANNELS:
            raise RuntimeError('İmaj kanalı stable veya beta olmalı.')
        return value
    if _CHANNEL_CACHE is not None:
        return _CHANNEL_CACHE
    try:
        _CHANNEL_CACHE = _infer_channel_from_image()
    except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError):
        _CHANNEL_CACHE = 'stable'
    return _CHANNEL_CACHE

def _image_baseline():
    return {
        'docker/Dockerfile.gallery': Path('/opt/pod/base.Dockerfile').read_bytes(),
        'docker/supervisor.py': Path('/opt/pod/supervisor.py').read_bytes(),
        'docker/models.json': Path('/opt/pod/models.json').read_bytes(),
    }

def _source_baseline(commit):
    names = ('docker/Dockerfile.gallery', 'docker/supervisor.py', 'docker/models.json')
    return {name: _fetch(f'https://raw.githubusercontent.com/{REPO}/{commit}/{name}',
                         4 * 1024 * 1024) for name in names}

def _infer_channel_from_image():
    current = _image_baseline()
    stable = _source_baseline(_stable_commit())
    beta = _source_baseline(_beta_commit())
    stable_match = current == stable
    beta_match = current == beta
    if stable_match != beta_match:
        return 'stable' if stable_match else 'beta'
    # Old templates did not provide a channel marker. Stable is the safe
    # fallback when both tags share a base or the source has moved on.
    return 'stable'

def _stable_commit():
    url = (f'https://api.github.com/repos/{REPO}/contents/docker/stable-image.txt'
           f'?ref={BRANCH}')
    value = json.loads(_fetch(url, 16 * 1024)).get('content')
    if not isinstance(value, str):
        raise RuntimeError('Stable sürüm işaretçisi okunamadı.')
    try:
        tag = base64.b64decode(value, validate=False).decode('ascii').strip()
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError('Stable sürüm işaretçisi geçersiz.') from None
    match = re.fullmatch(r'gallery-([0-9a-f]{40})', tag)
    if not match:
        raise RuntimeError('Stable imaj sürümü geçersiz.')
    return match.group(1)

def _beta_commit():
    api = (f'https://api.github.com/repos/{REPO}/actions/workflows/'
           f'gallery-image.yml/runs?branch={BRANCH}&status=success&per_page=1')
    runs = json.loads(_fetch(api, 1024 * 1024)).get('workflow_runs') or []
    commit = runs[0].get('head_sha') if runs else ''
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise RuntimeError('Başarılı bir beta imajı bulunamadı.')
    return commit

def _fetch(url, limit):
    req = urllib.request.Request(url, headers={'User-Agent': 'RunPod-WebUI-Updater',
                                              'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=45) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError('Güncelleme paketi çok büyük.')
    return data

def prepare(channel=None):
    if is_colab_mode():
        info = check_colab_update(branch=channel)
        return info['remote_commit']
    channel = channel or image_channel()
    if channel not in CHANNELS:
        raise RuntimeError('İmaj kanalı stable veya beta olmalı.')
    commit = _stable_commit() if channel == 'stable' else _beta_commit()
    archive = _fetch(f'https://codeload.github.com/{REPO}/tar.gz/{commit}', 32 * 1024 * 1024)
    ROOT.mkdir(parents=True, exist_ok=True)
    stage = ROOT / 'stage'
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as tar:
        members = {}
        for member in tar:
            parts = Path(member.name).parts
            if len(parts) < 2 or not member.isfile():
                continue
            name = '/'.join(parts[1:])
            if name in ('docker/Dockerfile.gallery', 'docker/models.json', 'docker/supervisor.py') or name.startswith('webui_flux2/'):
                if '..' in parts or member.size > 4 * 1024 * 1024:
                    raise RuntimeError('Güncelleme paketinde geçersiz dosya var.')
                members[name] = tar.extractfile(member).read()
    baseline = Path('/opt/pod/base.Dockerfile').read_bytes()
    if (members.get('docker/Dockerfile.gallery') != baseline or
            members.get('docker/supervisor.py') != Path('/opt/pod/supervisor.py').read_bytes()):
        raise RuntimeError('Bu sürüm temel imaj değişikliği içeriyor; yeni Pod açılması gerekiyor.')
    required = ['arsiv.py', 'auth.py', 'comfy_client.py', 'flex_store.py', 'image_graphs.py',
                'image_utils.py', 'enhancement_graphs.py', 'kasa.py', 'llm.py', 'pod_setup.py', 'app_update.py',
                'prompt_store.py', 'prompt_translation.py', 'server.py', 'index.html',
                'setup.html', 'video_r2v_api.json', 'video_wan22_api.json', 'static/app.js', 'static/app.css',
                'static/setup.js', 'static/setup.css', 'model_prompts/flux.json',
                'model_prompts/krea2.txt', 'model_prompts/minimaxh3.txt', 'model_prompts/wan22.txt', 'model_prompts/z_image.txt',
                'api/__init__.py', 'api/app.py', 'api/health.py', 'api/legacy.py',
                'api/legacy_setup_routes.py', 'api/legacy_main_routes.py',
                'api/legacy_auth_routes.py', 'api/legacy_admin_routes.py',
                'api/legacy_media_routes.py', 'api/legacy_queue_routes.py',
                'api/legacy_ai_routes.py',
                'llm_runtime/__init__.py', 'llm_runtime/engine.py',
                'llm_runtime/metrics.py', 'llm_runtime/prompting.py',
                'llm_runtime/transport.py',
                'kasa_modules/__init__.py', 'kasa_modules/accounts.py',
                'kasa_modules/backup.py', 'kasa_modules/crypto.py',
                'kasa_modules/vault.py',
                'pod_setup_modules/__init__.py', 'pod_setup_modules/catalog.py',
                'pod_setup_modules/downloads.py', 'pod_setup_modules/installer.py',
                'pod_setup_modules/settings.py', 'pod_setup_modules/storage.py',
                'services/__init__.py', 'services/user_content.py',
                'services/media_enhancement.py', 'services/video_generation.py',
                'services/job_queue.py', 'services/generation.py']
    if any('webui_flux2/' + name not in members for name in required) or 'docker/models.json' not in members:
        raise RuntimeError('Güncelleme paketi eksik.')
    for relative in required:
        data = members['webui_flux2/' + relative]
        dest = stage / 'webui_flux2' / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        if dest.suffix == '.py':
            py_compile.compile(str(dest), doraise=True)
    json.loads(members['docker/models.json'])
    (stage / 'models.json').write_bytes(members['docker/models.json'])
    return commit
