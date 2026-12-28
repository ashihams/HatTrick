"""Agent profile definitions, owner-signed registration, and registry storage."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hattrick.identity import is_valid_public_key, sign_dict, verify_dict, write_text_atomic

if TYPE_CHECKING:
    from hattrick.log import EventLog


class RegistryError(ValueError):
    """Raised when profile verification, registration, or registry loading fails."""


class Profile(BaseModel):
    """Signed identity and permission profile for a network agent."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    owner_id: str
    public_key: str
    capabilities: list[str]
    allowed_actions: list[str]
    difference: str = ""
    system_prompt: str = ""
    tools: list[str] = Field(default_factory=list)
    owner_sig: str = ""

    def signable_dict(self) -> dict[str, Any]:
        """Return all profile fields covered by owner_sig."""
        return self.model_dump(exclude={"owner_sig"})


class AgentProfileSpec(BaseModel):
    """Static agent profile definition stored in data/agents.json (no private key secrets)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = ""
    capability: str
    difference: str
    owner: str
    system_prompt: str
    tools: list[str]
    allowed_actions: list[str]
    key: str


def load_agent_profiles(path: Path) -> list[AgentProfileSpec]:
    """Load and validate static agent profile definitions from data/agents.json."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryError(f"Failed to read agent profiles {path}: {exc}") from exc
    if not isinstance(raw, list) or not raw:
        raise RegistryError(f"Agent profiles file {path} must contain a non-empty JSON list")
    specs: list[AgentProfileSpec] = []
    seen_ids: set[str] = set()
    for item in raw:
        try:
            spec = AgentProfileSpec.model_validate(item)
        except ValidationError as exc:
            raise RegistryError(f"Invalid agent profile spec in {path}: {exc}") from exc
        if not spec.id.strip() or not spec.owner.strip() or not spec.capability.strip():
            raise RegistryError(f"Agent profile spec in {path} has empty id, owner, or capability")
        if spec.id in seen_ids:
            raise RegistryError(f"Duplicate agent profile id in {path}: {spec.id!r}")
        seen_ids.add(spec.id)
        specs.append(spec)
    return specs


class RegistryEntry(BaseModel):
    """Stored profile paired with network-assigned registration time."""

    model_config = ConfigDict(extra="forbid")

    profile: Profile
    registered_at: float


def create_signed_profile(
    *,
    agent_id: str,
    name: str,
    owner_id: str,
    owner_private_key: str,
    public_key: str,
    capabilities: list[str],
    allowed_actions: list[str],
    difference: str = "",
    system_prompt: str = "",
    tools: list[str] | None = None,
) -> Profile:
    """Create a Profile signed by the given owner private key."""
    profile = Profile(
        id=agent_id,
        name=name,
        owner_id=owner_id,
        public_key=public_key,
        capabilities=list(capabilities),
        allowed_actions=list(allowed_actions),
        difference=difference,
        system_prompt=system_prompt,
        tools=list(tools or []),
        owner_sig="",
    )
    owner_sig = sign_dict(owner_private_key, profile.signable_dict())
    return profile.model_copy(update={"owner_sig": owner_sig})


def verify_profile(profile: Profile, owner_public_key: str) -> bool:
    """Return True if profile.owner_sig verifies against owner_public_key."""
    return verify_dict(owner_public_key, profile.signable_dict(), profile.owner_sig)


class Registry:
    """File-backed registry enforcing enrolled owner signatures and unique IDs/names."""

    def __init__(self, path: Path, owners: Mapping[str, str]) -> None:
        self.path = path
        self.owners: dict[str, str] = dict(owners)
        self._entries: dict[str, RegistryEntry] = {}
        self.load()

    def load(self) -> None:
        """Load registry entries from disk; raise RegistryError on unreadable state."""
        if not self.path.exists():
            self._entries = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RegistryError(f"Failed to read registry {self.path}: {exc}") from exc
        if not isinstance(raw, list):
            raise RegistryError(f"Registry file {self.path} must contain a JSON list")

        entries: dict[str, RegistryEntry] = {}
        seen_names: set[str] = set()
        for item in raw:
            try:
                entry = RegistryEntry.model_validate(item)
            except ValidationError as exc:
                raise RegistryError(f"Invalid registry entry: {exc}") from exc
            agent_id = entry.profile.id
            name = entry.profile.name
            if agent_id in entries:
                raise RegistryError(f"Duplicate agent id in registry: {agent_id!r}")
            if name in seen_names:
                raise RegistryError(f"Duplicate agent name in registry: {name!r}")
            entries[agent_id] = entry
            seen_names.add(name)
        self._entries = entries

    def save(self) -> None:
        """Persist all registry entries atomically."""
        payload = [entry.model_dump() for entry in self._entries.values()]
        write_text_atomic(self.path, json.dumps(payload, indent=2) + "\n")

    def register(self, profile: Profile) -> RegistryEntry:
        """Validate owner signature and uniqueness, then store and persist profile."""
        if not profile.id.strip():
            raise RegistryError("Agent id must be non-empty")
        if not profile.name.strip():
            raise RegistryError("Agent name must be non-empty")
        if not profile.owner_id.strip():
            raise RegistryError("Owner id must be non-empty")
        if not is_valid_public_key(profile.public_key):
            raise RegistryError(f"Invalid Ed25519 public key for agent {profile.id!r}")

        owner_public_key = self.owners.get(profile.owner_id)
        if not owner_public_key:
            raise RegistryError(f"Unenrolled owner: {profile.owner_id!r}")
        if not verify_profile(profile, owner_public_key):
            raise RegistryError(f"Invalid owner signature for agent {profile.id!r}")

        if profile.id in self._entries:
            raise RegistryError(f"Agent id already registered: {profile.id!r}")
        if any(e.profile.name == profile.name for e in self._entries.values()):
            raise RegistryError(f"Agent name already registered: {profile.name!r}")

        now = time.time()
        max_existing = max((e.registered_at for e in self._entries.values()), default=0.0)
        registered_at = now if now > max_existing else max_existing + 1e-6

        entry = RegistryEntry(profile=profile.model_copy(deep=True), registered_at=registered_at)
        self._entries[profile.id] = entry
        self.save()
        return entry

    def get(self, agent_id: str) -> RegistryEntry | None:
        """Return the RegistryEntry for agent_id, or None."""
        entry = self._entries.get(agent_id)
        return entry.model_copy(deep=True) if entry is not None else None

    def get_profile(self, agent_id: str) -> Profile | None:
        """Return the Profile for agent_id, or None."""
        entry = self.get(agent_id)
        return entry.profile if entry is not None else None

    def get_by_name(self, name: str) -> RegistryEntry | None:
        """Return the RegistryEntry matching name, or None."""
        for entry in self._entries.values():
            if entry.profile.name == name:
                return entry.model_copy(deep=True)
        return None

    def list_entries(self) -> list[RegistryEntry]:
        """Return all registered entries."""
        return [entry.model_copy(deep=True) for entry in self._entries.values()]

    def list_profiles(self) -> list[Profile]:
        """Return all registered profiles."""
        return [entry.profile.model_copy(deep=True) for entry in self._entries.values()]

    def public_keys(self) -> dict[str, str]:
        """Return a mapping of agent_id -> base64 Ed25519 public key."""
        return {agent_id: entry.profile.public_key for agent_id, entry in self._entries.items()}

    def find_by_capability(self, capability: str) -> list[RegistryEntry]:
        """Return all entries whose profile advertises capability."""
        return [
            entry.model_copy(deep=True)
            for entry in self._entries.values()
            if capability in entry.profile.capabilities
        ]

    def discover(
        self,
        capability: str,
        *,
        action: str | None = None,
        eligibility_check: Callable[[str, str], tuple[bool, str]] | None = None,
        score_lookup: Callable[[str], tuple[float, int]] | None = None,
        event_log: EventLog | None = None,
        actor: str = "discovery",
    ) -> RegistryEntry | None:
        """Select the best eligible agent for capability and log candidates/selection.

        Sort order: score (high first), completed tasks (few first), registration time (newest first).
        """
        target_action = capability if action is None else action
        raw_candidates = self.find_by_capability(capability)
        eligible: list[tuple[tuple[float, int, float], RegistryEntry, float, int]] = []
        summaries: list[dict[str, Any]] = []

        for entry in raw_candidates:
            agent_id = entry.profile.id
            if eligibility_check is not None:
                allowed, reason = eligibility_check(agent_id, target_action)
            else:
                allowed = target_action in entry.profile.allowed_actions
                reason = "eligible" if allowed else f"action {target_action!r} not in allowed_actions"

            score, completed = score_lookup(agent_id) if score_lookup is not None else (0.0, 0)
            summaries.append(
                {
                    "id": agent_id,
                    "eligible": allowed,
                    "reason": reason,
                    "score": score,
                    "completed_tasks": completed,
                    "registered_at": entry.registered_at,
                }
            )
            if allowed:
                sort_key = (-score, completed, -entry.registered_at)
                eligible.append((sort_key, entry, score, completed))

        eligible.sort(key=lambda item: item[0])
        if not eligible:
            if event_log is not None:
                event_log.append(
                    actor=actor,
                    action=f"discover:{capability}",
                    decision="deny",
                    reason=f"no eligible agent for capability {capability!r}",
                    details={"capability": capability, "action": target_action, "candidates": summaries},
                )
            return None

        _, winner, win_score, win_completed = eligible[0]
        win_reason = (
            f"selected {winner.profile.id} (score={win_score}, "
            f"completed={win_completed}, registered_at={winner.registered_at:.6f})"
        )
        if event_log is not None:
            event_log.append(
                actor=actor,
                action=f"discover:{capability}",
                decision="allow",
                reason=win_reason,
                details={
                    "capability": capability,
                    "action": target_action,
                    "winner": winner.profile.id,
                    "candidates": summaries,
                },
            )
        return winner.model_copy(deep=True)

