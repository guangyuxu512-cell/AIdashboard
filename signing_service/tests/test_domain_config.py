import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
path = ROOT / 'deploy/production/render-signing-domain.py'
spec = importlib.util.spec_from_file_location('render_signing_domain', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
SNIPPET = (ROOT / 'deploy/production/signing-location.conf').read_text(encoding='utf-8')
DOMAIN = ('server {\n    server_name center.mysiyuai.top;\n    location / { return 301 https://$host$request_uri; }\n}\n'
          'server {\n    server_name center.mysiyuai.top;\n    location = /health {\n'
          '        proxy_pass http://127.0.0.1:18001;\n    }\n'
          '    location / { proxy_pass http://127.0.0.1:18080; }\n}\n')


def test_domain_route_changes_only_the_new_location_and_is_idempotent():
    candidate = module.render(DOMAIN, SNIPPET)
    assert candidate == DOMAIN.replace('    location = /health {', SNIPPET + '\n    location = /health {', 1)
    assert module.render(candidate, SNIPPET) is None
    assert SNIPPET in (ROOT / 'deploy/production/host-nginx.conf.template').read_text(encoding='utf-8')


def test_unexpected_vhost_or_existing_route_is_never_overwritten():
    with pytest.raises(ValueError):
        module.render(DOMAIN.replace('location = /health', 'location = /other'), SNIPPET)
    with pytest.raises(ValueError):
        module.render(DOMAIN + '\nlocation /signing/ { return 403; }\n', SNIPPET)


def test_existing_shipped_signing_location_is_upgraded_without_other_changes():
    legacy = SNIPPET.replace('client_max_body_size 1536k;', 'client_max_body_size 128k;')
    assert legacy != SNIPPET
    existing = DOMAIN.replace('    location = /health {', legacy + '\n    location = /health {', 1)
    expected = DOMAIN.replace('    location = /health {', SNIPPET + '\n    location = /health {', 1)
    assert module.render(existing, SNIPPET) == expected
    assert module.render(expected, SNIPPET) is None
    with pytest.raises(ValueError):
        module.render(existing.replace('proxy_read_timeout 20s;', 'proxy_read_timeout 30s;'), SNIPPET)
