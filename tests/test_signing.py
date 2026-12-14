"""Signing and canonical JSON, pinned to a fixed test vector.

Other implementations of the incident schema (C++, Rust, Go) can check themselves
against the same vector; it is also published in docs/incident-schema.md.
"""

import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from robot_blackbox.signing import (
    canonical_json,
    load_public_key,
    manifest_digest,
    public_key_b64,
    sign_manifest,
    verify_signature,
)

SEED = bytes(range(32))  # test-only private key: 00 01 02 ... 1f
MANIFEST = {"schema_version": "0.1", "incident_id": "20261210T031502Z_collision_3f9a1c",
            "robot": {"id": "arm-07", "site": "Zürich"}, "severity": "critical", "category": "collision"}
CANONICAL = ('{"category":"collision","incident_id":"20261210T031502Z_collision_3f9a1c",'
             '"robot":{"id":"arm-07","site":"Zürich"},"schema_version":"0.1","severity":"critical"}')
DIGEST = "deda27e9656c7a1e64647b26dbc8e2bd311d161a6e813ee9944cee7e7790df73"
PUBLIC_KEY = "A6EHv/POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg="
SIGNATURE = "L/8ympTFlXHcZ8LibWTH25y+Vq3EakdJ8hHCWZKVMz22G3KZzcVagJD8n6Bh0o69uUzG8Yw6X6SpVj6nHnhQAg=="


def _key():
    return Ed25519PrivateKey.from_private_bytes(SEED)


def test_canonical_json_vector():
    # sorted keys, no whitespace, UTF-8 (not \\u escapes): changing any of these breaks other implementations
    assert canonical_json(MANIFEST) == CANONICAL.encode("utf-8")
    assert manifest_digest(MANIFEST) == DIGEST


def test_canonical_form_ignores_key_order():
    shuffled = json.loads(json.dumps(MANIFEST))
    reordered = {k: shuffled[k] for k in reversed(list(shuffled))}
    assert manifest_digest(reordered) == DIGEST


def test_signature_vector_is_deterministic():
    m = sign_manifest(dict(MANIFEST), _key())
    assert m["signature"] == {"algorithm": "ed25519", "public_key": PUBLIC_KEY,
                              "manifest_sha256": DIGEST, "value": SIGNATURE}
    assert public_key_b64(_key()) == PUBLIC_KEY


def test_verify_outcomes():
    signed = sign_manifest(dict(MANIFEST), _key())
    assert verify_signature(signed) == (True, "valid (self-reported key; pass --pubkey to pin the robot's key)")
    pinned = load_public_key(PUBLIC_KEY)
    assert verify_signature(signed, pinned) == (True, "valid (pinned key)")

    other = Ed25519PrivateKey.from_private_bytes(bytes(32))
    ok, msg = verify_signature(signed, other.public_key())
    assert ok is False and msg == "signature does not match the key"

    assert verify_signature(dict(MANIFEST)) == (False, "unsigned")

    edited = json.loads(json.dumps(signed))
    edited["severity"] = "info"
    assert verify_signature(edited) == (False, "manifest was modified after signing")

    forged = json.loads(json.dumps(signed))
    forged["signature"]["value"] = SIGNATURE[:-4] + "AAA="
    assert verify_signature(forged)[0] is False
