"""Milestone 1 tests for Ed25519 identity, signing, and envelope verification."""

from __future__ import annotations

from pathlib import Path

import pytest

from hattrick.identity import (
    Envelope,
    canonical_json,
    generate_keypair,
    identify_signer,
    load_key,
    load_owners,
    public_key_from_private,
    save_key,
    save_owners,
    sign_envelope,
    verify_envelope,
)


def test_canonical_json_sorts_keys_without_spaces() -> None:
    raw = canonical_json({"b": 2, "a": {"d": 4, "c": [1, 2]}})
    assert raw == b'{"a":{"c":[1,2],"d":4},"b":2}'


def test_keypair_and_envelope_round_trip() -> None:
    priv, pub = generate_keypair()
    assert public_key_from_private(priv) == pub

    env = sign_envelope(
        priv,
        sender="white",
        task_id="task-1",
        msg_type="facts",
        body={"budget": 500, "rooms": ["R1", "R2"]},
        nonce="n-1",
        ts=1000.0,
    )
    assert verify_envelope(env, pub)
    assert identify_signer(env, {"green": generate_keypair()[1], "white": pub}) == "white"


@pytest.mark.parametrize(
    ("field", "new_value"),
    [
        ("sender", "green"),
        ("task_id", "task-2"),
        ("type", "plan"),
        ("body", {"budget": 999}),
        ("nonce", "n-2"),
        ("ts", 1001.0),
    ],
)
def test_tampered_envelope_field_is_rejected(field: str, new_value: object) -> None:
    priv, pub = generate_keypair()
    env = sign_envelope(
        priv,
        sender="white",
        task_id="task-1",
        msg_type="facts",
        body={"budget": 500},
        nonce="n-1",
        ts=1000.0,
    )
    tampered = env.model_copy(update={field: new_value})
    assert not verify_envelope(tampered, pub)


def test_wrong_key_and_corrupt_signature_are_rejected() -> None:
    priv_a, pub_a = generate_keypair()
    _, pub_b = generate_keypair()
    env = sign_envelope(priv_a, "white", "t1", "facts", {"ok": True})

    assert not verify_envelope(env, pub_b)
    assert not verify_envelope(env.model_copy(update={"sig": ""}), pub_a)
    assert not verify_envelope(env.model_copy(update={"sig": "not-base64!!!"}), pub_a)
    assert not verify_envelope(env, "bad-key")
    assert identify_signer(env, {"green": pub_b}) is None
    assert identify_signer(env, {"green": pub_b, "white": pub_a}) == "white"


def test_envelope_json_round_trip_preserves_signature() -> None:
    priv, pub = generate_keypair()
    env = sign_envelope(priv, "green", "t1", "plan", {"assignments": []}, nonce="abc", ts=42)
    parsed = Envelope.model_validate_json(env.model_dump_json())
    assert verify_envelope(parsed, pub)


def test_save_and_load_keys_and_owners(tmp_path: Path) -> None:
    priv, pub = generate_keypair()
    key_path = tmp_path / "keys" / "owner1.key"
    save_key(key_path, priv)
    assert load_key(key_path) == priv

    owners_path = tmp_path / "owners.json"
    save_owners(owners_path, {"owner-a": pub})
    assert load_owners(owners_path) == {"owner-a": pub}

    owners_path.write_text('{"owner-a": "not-a-key"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid public key"):
        load_owners(owners_path)

