"""Exercise the real deployment branches with paths redirected to test data."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'scripts/remote-deploy-signing-service.sh'
NEW = 'a' * 40
OLD = 'b' * 40


def _bash():
    found = shutil.which('bash')
    if found:
        return found
    local = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/Git/bin/bash.exe'
    return str(local) if local.is_file() else None


@pytest.fixture
def deployment(tmp_path):
    bash = _bash()
    if not bash:
        pytest.skip('bash is required for the deployment-script regression')
    root = tmp_path / 'production'
    root.mkdir()
    domain = tmp_path / 'domain.conf'
    domain.write_text('original gateway\n', encoding='utf-8')
    archive = tmp_path / 'siyu-signing-abc.tar.gz'
    archive.write_bytes(b'synthetic signing release')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    original = SOURCE.read_text(encoding='utf-8')
    replacements = {
        'root=/opt/ecommerce-control-center/production': 'root="$CC_TEST_ROOT"',
        'domain_config=/www/server/panel/vhost/nginx/zz-control-center-domain.conf':
            'domain_config="$CC_TEST_DOMAIN"',
        '[[ "$archive" =~ ^/tmp/siyu-signing-[0-9a-f-]+\\.tar\\.gz$ ]] || exit 2':
            '[[ "$archive" == "$CC_TEST_ARCHIVE" ]] || exit 2',
    }
    for old, new in replacements.items():
        assert original.count(old) == 1
        original = original.replace(old, new, 1)
    script = tmp_path / 'deploy.sh'
    script.write_text(original, encoding='utf-8', newline='\n')
    shell_env = tmp_path / 'fake-commands.sh'
    shell_env.write_text(r'''id() { printf '0\n'; }
flock() { return 0; }
curl() { return 0; }
install() {
  # Windows Git Bash cannot apply Linux mode bits; test only copied fixture data.
  if [[ "$1" == -d && "$2" == -m ]]; then mkdir -p "$4"; return; fi
  if [[ "$1" == -m ]]; then
    if [[ "$3" == */domain-config.before && "${CC_FAIL_RESTORE:-0}" == 1 ]]; then return 1; fi
    cp "$3" "$4"; return
  fi
  return 2
}
docker() {
  if [[ "$1" == inspect ]]; then
    if [[ "$*" == *'.Config.Image'* ]]; then printf 'siyu-signing-service:%s\n' "$CC_OLD_SHA"; else printf 'healthy\n'; fi
  elif [[ "$1" == compose && "$*" == *' up -d --no-build signer'* ]]; then
    printf '%s\n' "$SIGNER_IMAGE_TAG" >> "$CC_TEST_ROOT/images.log"
    if [[ "$SIGNER_IMAGE_TAG" == "$CC_OLD_SHA" && "${CC_FAIL_IMAGE_ROLLBACK:-0}" == 1 ]]; then return 1; fi
  fi
  return 0
}
tar() {
  local destination=''
  while (($#)); do if [[ "$1" == -C ]]; then destination="$2"; shift; fi; shift; done
  mkdir -p "$destination/signing_service" "$destination/deploy/production"
  : > "$destination/signing_service/Dockerfile"
  : > "$destination/deploy/production/compose.signing-service.yaml"
  : > "$destination/deploy/production/signing-location.conf"
  : > "$destination/deploy/production/render-signing-domain.py"
}
python3() {
  cp "$2" "$3/domain-config.before"
  printf 'new gateway\n' > "$3/domain-config.candidate"
  printf 'modified\n'
}
nginx() {
  local kind=reload count=0 limit="${CC_FAIL_RELOADS:-0}"
  if [[ "$1" == -t ]]; then kind=test; limit="${CC_FAIL_TESTS:-0}"; fi
  [[ ! -f "$CC_TEST_ROOT/$kind.count" ]] || read -r count < "$CC_TEST_ROOT/$kind.count"
  count=$((count + 1)); printf '%s\n' "$count" > "$CC_TEST_ROOT/$kind.count"
  [[ "$count" -gt "$limit" ]]
}
''', encoding='utf-8', newline='\n')
    env = dict(os.environ, BASH_ENV=shell_env.as_posix(), CC_TEST_ROOT=root.as_posix(),
               CC_TEST_DOMAIN=domain.as_posix(), CC_TEST_ARCHIVE=archive.as_posix(), CC_OLD_SHA=OLD)

    def run(**flags):
        result = subprocess.run([bash, script.as_posix(), NEW, archive.as_posix(), digest],
            env={**env, **flags}, text=True, encoding='utf-8', errors='replace',
            capture_output=True, timeout=30)
        image_log = root / 'images.log'
        assert image_log.is_file(), f'script stopped before activation: {result.stderr}'
        history = image_log.read_text(encoding='utf-8').splitlines()
        return result, history, domain.read_text(encoding='utf-8')

    return run


def test_both_reloads_fail_but_previous_image_is_still_restored(deployment):
    result, images, config = deployment(CC_FAIL_RELOADS='2')
    assert result.returncode != 0
    assert images == [NEW, OLD] and config == 'original gateway\n'
    assert 'signing gateway reload failed' in result.stderr
    assert 'restored signing gateway reload failed' in result.stderr


def test_first_reload_failure_restores_config_and_image(deployment):
    result, images, config = deployment(CC_FAIL_RELOADS='1')
    assert result.returncode != 0
    assert images == [NEW, OLD] and config == 'original gateway\n'
    assert 'signing gateway reload failed' in result.stderr
    assert 'restored signing gateway reload failed' not in result.stderr


def test_gateway_validation_and_recovery_validation_fail_independently(deployment):
    result, images, config = deployment(CC_FAIL_TESTS='2')
    assert result.returncode != 0
    assert images == [NEW, OLD] and config == 'original gateway\n'
    assert 'signing gateway validation failed' in result.stderr
    assert 'restored signing gateway validation failed' in result.stderr


def test_gateway_and_image_rollback_failures_are_both_reported(deployment):
    result, images, _config = deployment(CC_FAIL_RELOADS='2', CC_FAIL_IMAGE_ROLLBACK='1')
    assert result.returncode != 0 and images == [NEW, OLD]
    assert 'restored signing gateway reload failed' in result.stderr
    assert 'signing service rollback failed' in result.stderr


def test_failed_gateway_restore_does_not_prevent_image_rollback(deployment):
    result, images, _config = deployment(CC_FAIL_RELOADS='1', CC_FAIL_RESTORE='1')
    assert result.returncode != 0 and images == [NEW, OLD]
    assert 'signing gateway configuration restore failed' in result.stderr


def test_success_uses_new_image_and_new_configuration(deployment):
    result, images, config = deployment()
    assert result.returncode == 0 and images == [NEW] and config == 'new gateway\n'
