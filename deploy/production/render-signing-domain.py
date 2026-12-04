"""Prepare a narrowly scoped domain-vhost change without editing the source."""
from pathlib import Path
import os
import sys


def render(original: str, snippet: str) -> str | None:
    marker = '    location = /health {'
    if original.count('server_name center.mysiyuai.top;') != 2 or original.count(marker) != 1:
        raise ValueError('unexpected center domain configuration')
    if snippet in original:
        return None
    # Upgrade only the exact previously shipped signing location.
    legacy = snippet.replace('client_max_body_size 1536k;', 'client_max_body_size 128k;')
    if legacy != snippet and original.count(legacy) == 1 and original.count('/signing/') == 1:
        return original.replace(legacy, snippet, 1)
    if '/signing/' in original:
        raise ValueError('an unrecognized signing location already exists')
    return original.replace(marker, snippet + '\n' + marker, 1)


def main(config: Path, release: Path) -> None:
    original = config.read_text(encoding='utf-8')
    snippet = (release / 'deploy/production/signing-location.conf').read_text(encoding='utf-8')
    candidate_text = render(original, snippet)
    if candidate_text is None:
        print('unchanged')
        return
    backup, candidate = release / 'domain-config.before', release / 'domain-config.candidate'
    backup.write_text(original, encoding='utf-8')
    candidate.write_text(candidate_text, encoding='utf-8')
    os.chmod(backup, 0o600)
    os.chmod(candidate, 0o600)
    print('modified')


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]))
