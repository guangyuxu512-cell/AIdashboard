import base64
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.rpa_release_trust import signed_rpa_helper_digests


def test_only_accepted_signed_release_can_add_helper_trust(tmp_path):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    manifest = {"schema_version": 1, "platform": "windows-x86_64", "sequence": 12,
                "helper_tree_sha256": "a" * 64}
    raw = json.dumps(manifest).encode()
    state = {"schema": 1, "acceptedSequence": 12, "active": {
        "manifest": base64.b64encode(raw).decode(), "signature": base64.b64encode(key.sign(raw)).decode()}}
    path = tmp_path / "update-state.json"
    assert signed_rpa_helper_digests(tmp_path, public) == frozenset()
    path.write_text(json.dumps(state), encoding="utf-8")
    assert signed_rpa_helper_digests(tmp_path, public) == frozenset({"a" * 64})
    state["acceptedSequence"] = 11
    path.write_text(json.dumps(state), encoding="utf-8")
    assert signed_rpa_helper_digests(tmp_path, public) == frozenset()
    state["acceptedSequence"] = 12
    state["active"]["manifest"] = base64.b64encode(raw.replace(b"aaaa", b"bbbb")).decode()
    path.write_text(json.dumps(state), encoding="utf-8")
    assert signed_rpa_helper_digests(tmp_path, public) == frozenset()
