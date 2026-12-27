"""Milestone 1 tests for agent profiles and owner-signed registry."""

from __future__ import annotations

from pathlib import Path

import pytest

from hattrick.identity import generate_keypair
from hattrick.registry import Registry, RegistryError, create_signed_profile, verify_profile


def _make_profile(owner_id: str, owner_priv: str, agent_id: str = "white", name: str = "White"):
    _, agent_pub = generate_keypair()
    return create_signed_profile(
        agent_id=agent_id,
        name=name,
        owner_id=owner_id,
        owner_private_key=owner_priv,
        public_key=agent_pub,
        capabilities=["extract_facts"],
        allowed_actions=["extract_facts"],
    )


def test_register_and_reload_signed_profile(tmp_path: Path) -> None:
    owner_priv, owner_pub = generate_keypair()
    reg_path = tmp_path / "registry.json"
    registry = Registry(reg_path, {"owner-1": owner_pub})

    profile = _make_profile("owner-1", owner_priv)
    assert verify_profile(profile, owner_pub)
    entry = registry.register(profile)
    assert entry.profile == profile

    reloaded = Registry(reg_path, {"owner-1": owner_pub})
    assert reloaded.get_profile("white") == profile
    assert reloaded.get_by_name("White") is not None
    assert reloaded.public_keys() == {"white": profile.public_key}
    assert [e.profile.id for e in reloaded.find_by_capability("extract_facts")] == ["white"]
    assert reloaded.find_by_capability("review") == []


def test_unenrolled_owner_is_rejected(tmp_path: Path) -> None:
    owner_priv, owner_pub = generate_keypair()
    rogue_priv, _ = generate_keypair()
    registry = Registry(tmp_path / "registry.json", {"owner-1": owner_pub})

    profile = _make_profile("owner-rogue", rogue_priv)
    with pytest.raises(RegistryError, match="Unenrolled owner"):
        registry.register(profile)

    assert registry.list_profiles() == []
    assert owner_priv != rogue_priv


def test_bad_or_tampered_owner_signature_is_rejected(tmp_path: Path) -> None:
    owner1_priv, owner1_pub = generate_keypair()
    owner2_priv, _ = generate_keypair()
    registry = Registry(tmp_path / "registry.json", {"owner-1": owner1_pub})

    wrong_signer = _make_profile("owner-1", owner2_priv)
    with pytest.raises(RegistryError, match="Invalid owner signature"):
        registry.register(wrong_signer)

    good = _make_profile("owner-1", owner1_priv)
    escalated = good.model_copy(update={"allowed_actions": ["extract_facts", "review"]})
    with pytest.raises(RegistryError, match="Invalid owner signature"):
        registry.register(escalated)

    assert registry.list_profiles() == []


def test_duplicate_id_and_name_are_rejected(tmp_path: Path) -> None:
    owner_priv, owner_pub = generate_keypair()
    registry = Registry(tmp_path / "registry.json", {"owner-1": owner_pub})

    first = _make_profile("owner-1", owner_priv, agent_id="white", name="White")
    registry.register(first)

    dup_id = _make_profile("owner-1", owner_priv, agent_id="white", name="White 2")
    with pytest.raises(RegistryError, match="id already registered"):
        registry.register(dup_id)

    dup_name = _make_profile("owner-1", owner_priv, agent_id="white-2", name="White")
    with pytest.raises(RegistryError, match="name already registered"):
        registry.register(dup_name)


def test_registration_order_is_strictly_increasing(tmp_path: Path) -> None:
    owner_priv, owner_pub = generate_keypair()
    registry = Registry(tmp_path / "registry.json", {"owner-1": owner_pub})

    e1 = registry.register(_make_profile("owner-1", owner_priv, agent_id="a1", name="A1"))
    e2 = registry.register(_make_profile("owner-1", owner_priv, agent_id="a2", name="A2"))
    assert e2.registered_at > e1.registered_at


def test_corrupted_registry_file_raises(tmp_path: Path) -> None:
    reg_path = tmp_path / "registry.json"
    reg_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(RegistryError, match="Failed to read registry"):
        Registry(reg_path, {})

