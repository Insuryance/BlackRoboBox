"""Tamper evidence: SHA-256 file hashes, an append-only hash chain, Ed25519 signatures."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON used for hashing and signing manifests."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def manifest_digest(manifest: Dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return hashlib.sha256(canonical_json(body)).hexdigest()


def generate_keypair(private_path: Path, public_path: Optional[Path] = None) -> Tuple[Path, Path]:
    key = Ed25519PrivateKey.generate()
    private_path = Path(private_path).expanduser()
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    try:
        private_path.chmod(0o600)
    except OSError:  # pragma: no cover - e.g. Windows
        pass
    public_path = Path(public_path or str(private_path) + ".pub").expanduser()
    public_path.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return private_path, public_path


def load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(Path(path).expanduser().read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(f"{path} is not an Ed25519 private key")
    return key


def load_public_key(path_or_b64: str) -> Ed25519PublicKey:
    p = Path(path_or_b64).expanduser()
    if p.exists():
        key = serialization.load_pem_public_key(p.read_bytes())
    else:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(path_or_b64))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("not an Ed25519 public key")
    return key


def public_key_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def sign_manifest(manifest: Dict[str, Any], key: Ed25519PrivateKey) -> Dict[str, Any]:
    digest = manifest_digest(manifest)
    sig = key.sign(bytes.fromhex(digest))
    manifest["signature"] = {
        "algorithm": "ed25519",
        "public_key": public_key_b64(key),
        "manifest_sha256": digest,
        "value": base64.b64encode(sig).decode(),
    }
    return manifest


def verify_signature(manifest: Dict[str, Any], trusted_key: Optional[Ed25519PublicKey] = None) -> Tuple[bool, str]:
    sig = manifest.get("signature")
    if not sig:
        return False, "unsigned"
    digest = manifest_digest(manifest)
    if digest != sig.get("manifest_sha256"):
        return False, "manifest was modified after signing"
    key = trusted_key or Ed25519PublicKey.from_public_bytes(base64.b64decode(sig["public_key"]))
    try:
        key.verify(base64.b64decode(sig["value"]), bytes.fromhex(digest))
    except InvalidSignature:
        return False, "signature does not match the key"
    if trusted_key is None:
        return True, "valid (self-reported key; pass --pubkey to pin the robot's key)"
    return True, "valid (pinned key)"
