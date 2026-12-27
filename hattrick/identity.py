"""Ed25519 keys, canonical JSON signing, and message envelope verification."""

from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey
from pydantic import BaseModel, ConfigDict, Field

KEY_BYTES = 32
SIG_BYTES = 64


class Envelope(BaseModel):
    """Signed message envelope exchanged across the agent network."""

    model_config = ConfigDict(extra="forbid")

    sender: str
    task_id: str
    type: str
    body: dict[str, Any] = Field(default_factory=dict)
    nonce: str
    ts: float
    sig: str = ""

    def signable_dict(self) -> dict[str, Any]:
        """Return all envelope fields covered by the signature."""
        return self.model_dump(exclude={"sig"})


def canonical_json(data: Mapping[str, Any]) -> bytes:
    """Serialize a mapping as deterministic UTF-8 JSON with sorted keys and no spaces."""
    return json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _b64decode_exact(value: str, expected_len: int) -> bytes:
    raw = base64.b64decode(value.encode("ascii"), validate=True)
    if len(raw) != expected_len:
        raise ValueError(f"Expected {expected_len} bytes, got {len(raw)}")
    return raw


def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def generate_keypair() -> tuple[str, str]:
    """Generate a new Ed25519 keypair as base64 (private_key, public_key)."""
    signing_key = SigningKey.generate()
    private_b64 = _b64encode(bytes(signing_key))
    public_b64 = _b64encode(bytes(signing_key.verify_key))
    return private_b64, public_b64


def public_key_from_private(private_key_b64: str) -> str:
    """Derive the base64 Ed25519 public key from a base64 private seed."""
    signing_key = SigningKey(_b64decode_exact(private_key_b64, KEY_BYTES))
    return _b64encode(bytes(signing_key.verify_key))


def is_valid_public_key(public_key_b64: str) -> bool:
    """Return True if public_key_b64 is a well-formed 32-byte Ed25519 public key."""
    if not isinstance(public_key_b64, str) or not public_key_b64:
        return False
    try:
        VerifyKey(_b64decode_exact(public_key_b64, KEY_BYTES))
    except (ValueError, TypeError, UnicodeEncodeError, binascii.Error):
        return False
    return True


def sign_bytes(private_key_b64: str, data: bytes) -> str:
    """Sign raw bytes with an Ed25519 private key and return a base64 signature."""
    signing_key = SigningKey(_b64decode_exact(private_key_b64, KEY_BYTES))
    signed = signing_key.sign(data)
    return _b64encode(signed.signature)


def verify_bytes(public_key_b64: str, data: bytes, sig_b64: str) -> bool:
    """Verify a base64 Ed25519 signature over raw bytes. Returns False on any error."""
    if not isinstance(public_key_b64, str) or not isinstance(sig_b64, str):
        return False
    if not public_key_b64 or not sig_b64:
        return False
    try:
        verify_key = VerifyKey(_b64decode_exact(public_key_b64, KEY_BYTES))
        sig_bytes = _b64decode_exact(sig_b64, SIG_BYTES)
        verify_key.verify(data, sig_bytes)
    except (BadSignatureError, ValueError, TypeError, UnicodeEncodeError, binascii.Error):
        return False
    return True


def sign_dict(private_key_b64: str, payload: Mapping[str, Any]) -> str:
    """Sign the canonical JSON representation of a mapping."""
    return sign_bytes(private_key_b64, canonical_json(payload))


def verify_dict(public_key_b64: str, payload: Mapping[str, Any], sig_b64: str) -> bool:
    """Verify a signature over the canonical JSON representation of a mapping."""
    try:
        data = canonical_json(payload)
    except (TypeError, ValueError):
        return False
    return verify_bytes(public_key_b64, data, sig_b64)


def sign_envelope(
    private_key_b64: str,
    sender: str,
    task_id: str,
    msg_type: str,
    body: dict[str, Any],
    *,
    nonce: str | None = None,
    ts: float | None = None,
) -> Envelope:
    """Construct and sign a new message Envelope."""
    envelope = Envelope(
        sender=sender,
        task_id=task_id,
        type=msg_type,
        body=body,
        nonce=nonce if nonce is not None else secrets.token_hex(16),
        ts=time.time() if ts is None else ts,
        sig="",
    )
    sig = sign_dict(private_key_b64, envelope.signable_dict())
    return envelope.model_copy(update={"sig": sig})


def verify_envelope(envelope: Envelope, public_key_b64: str) -> bool:
    """Verify that envelope.sig matches all other fields under public_key_b64."""
    return verify_dict(public_key_b64, envelope.signable_dict(), envelope.sig)


def identify_signer(envelope: Envelope, public_keys: Mapping[str, str]) -> str | None:
    """Return the registered agent id whose key verifies envelope, or None."""
    try:
        data = canonical_json(envelope.signable_dict())
    except (TypeError, ValueError):
        return None
    for agent_id, public_key_b64 in public_keys.items():
        if verify_bytes(public_key_b64, data, envelope.sig):
            return agent_id
    return None


def write_text_atomic(path: Path, content: str) -> None:
    """Write text atomically to path using a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        last_err: OSError | None = None
        for attempt in range(10):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError as exc:
                # Windows NTFS can transiently deny replace while another thread reads path.
                last_err = exc
                time.sleep(0.01 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def save_key(path: Path, key_b64: str) -> None:
    """Persist a base64 key string to disk atomically."""
    write_text_atomic(path, key_b64.strip() + "\n")


def load_key(path: Path) -> str:
    """Read a base64 key string from disk."""
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(f"Empty key file: {path}")
    return key


def save_owners(path: Path, owners: Mapping[str, str]) -> None:
    """Write owner_id -> public_key mappings to owners.json atomically."""
    for owner_id, public_key in owners.items():
        if not owner_id.strip():
            raise ValueError("Owner id must be non-empty")
        if not is_valid_public_key(public_key):
            raise ValueError(f"Invalid public key for owner {owner_id!r}")
    content = json.dumps(dict(sorted(owners.items())), indent=2) + "\n"
    write_text_atomic(path, content)


def load_owners(path: Path) -> dict[str, str]:
    """Load and validate owner_id -> public_key mappings from owners.json."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to read owners file {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Owners file {path} must contain a JSON object")
    owners: dict[str, str] = {}
    for owner_id, public_key in raw.items():
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("Owner id must be a non-empty string")
        if not isinstance(public_key, str) or not is_valid_public_key(public_key):
            raise ValueError(f"Invalid public key for owner {owner_id!r}")
        owners[owner_id] = public_key
    return owners

