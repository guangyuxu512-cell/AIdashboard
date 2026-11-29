"""Recognize a helper from the locally accepted, signed RPA app release."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.capability_updates import _no_duplicates


def signed_rpa_helper_digests(data_directory: Path, public_key: bytes) -> frozenset[str]:
    try:
        path = data_directory / "update-state.json"
        if path.is_symlink() or path.stat().st_size > 128 * 1024 or len(public_key) != 32:
            return frozenset()
        state = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
        envelope = state["active"]
        if state["schema"] != 1 or not isinstance(envelope, dict) or set(envelope) != {"manifest", "signature"}:
            return frozenset()
        raw = base64.b64decode(envelope["manifest"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(raw) > 64 * 1024 or len(signature) != 64:
            return frozenset()
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, raw)
        item = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
        digest = item["helper_tree_sha256"]
        if (item["schema_version"] != 1 or item["platform"] != "windows-x86_64"
                or type(item["sequence"]) is not int or item["sequence"] != state["acceptedSequence"]
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            return frozenset()
        return frozenset({digest})
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, InvalidSignature):
        return frozenset()
