"""Blue orchestrator: LangGraph StateGraph coordinating White, Green, and Black."""

from __future__ import annotations

import shutil
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from hattrick.agents.black import BlackAgent
from hattrick.agents.green import GreenAgent
from hattrick.agents.white import WhiteAgent
from hattrick.chain import SepoliaHub, is_chain_enabled
from hattrick.checker import Facts, Plan, Violation, check_facts, check_plan, check_review, load_truth
from hattrick.gate import ControlStore, Gate, NonceStore
from hattrick.identity import (
    generate_keypair,
    load_key,
    load_owners,
    save_key,
    save_owners,
    sign_envelope,
    verify_envelope,
)
from hattrick.ledger import Ledger, issue_receipt
from hattrick.llm import (
    DEFAULT_FIXTURES_DIR,
    DEFAULT_MAX_MODEL_CALLS,
    Bid,
    CallBudget,
    CallLimitExceeded,
    LLMError,
    get_mode,
)
from hattrick.log import EventLog
from hattrick.memory import FailureMemory
from hattrick.registry import Registry, RegistryEntry, create_signed_profile, load_agent_profiles
from hattrick.tools import (
    BLACK_TOOLS,
    GREEN_TOOLS,
    WHITE_TOOLS,
    ToolError,
    ToolGuard,
    make_black_tools,
    make_green_tools,
    make_white_tools,
)

DEFAULT_RUN_DIR = Path(".run")
DEFAULT_DATA_DIR = Path("data")
DEFAULT_MAX_ROUNDS = 3
DEFAULT_MAX_REPLACEMENTS = 2
REQUIRED_CAPABILITIES: tuple[str, ...] = ("plan", "extract_facts", "review")


class TaskState(TypedDict, total=False):
    """Task-only LangGraph state. Identity, permissions, and reputation never live here."""

    task_id: str
    brief: str
    capabilities: list[str]
    white_id: str | None
    green_id: str | None
    black_id: str | None
    white_p: float | None
    green_p: float | None
    black_p: float | None
    facts: dict[str, Any] | None
    facts_ok: bool
    facts_failed_attempts: int
    failed_white_ids: list[str]
    failed_green_ids: list[str]
    failed_black_ids: list[str]
    white_replacements: int
    green_replacements: int
    black_replacements: int
    replaced: list[dict[str, Any]]
    plan: dict[str, Any] | None
    round_num: int
    max_rounds: int
    reported_violations: list[dict[str, str]]
    actual_violations: list[dict[str, str]]
    black_all_ok: bool
    green_ok: bool
    bids: list[dict[str, Any]]
    call_limit_hit: bool
    aborted: bool
    abort_reason: str | None
    receipts: list[dict[str, Any]]
    summary: dict[str, Any]


@dataclass
class NetworkRuntime:
    """Trusted network handles and file paths stored outside LangGraph state."""

    run_dir: Path
    data_dir: Path
    owners_path: Path
    registry: Registry
    ledger: Ledger
    control: ControlStore
    nonces: NonceStore
    event_log: EventLog
    gate: Gate
    network_private_key: str
    network_public_key: str
    memory: FailureMemory
    chain: SepoliaHub | None = None

    @property
    def keys_dir(self) -> Path:
        return self.run_dir / "keys"

    def agent_private_key(self, agent_id: str) -> str:
        """Load the local demo private key for agent_id."""
        return load_key(self.keys_dir / "agents" / f"{agent_id}.key")

    def owner_private_key(self, owner_id: str) -> str:
        """Load the local demo private key for owner_id."""
        return load_key(self.keys_dir / "owners" / f"{owner_id}.key")

    def enroll_owner(self, owner_id: str) -> str:
        """Generate an owner keypair into .run/keys/owners and publish its public key."""
        owners = load_owners(self.owners_path) if self.owners_path.exists() else {}
        if owner_id in owners:
            return self.owner_private_key(owner_id)
        priv, pub = generate_keypair()
        save_key(self.keys_dir / "owners" / f"{owner_id}.key", priv)
        owners[owner_id] = pub
        save_owners(self.owners_path, owners)
        self.registry.owners[owner_id] = pub
        return priv

    def register_agent(
        self,
        *,
        agent_id: str,
        name: str,
        owner_id: str,
        owner_private_key: str,
        capabilities: list[str],
        allowed_actions: list[str],
        difference: str = "",
        system_prompt: str = "",
        tools: list[str] | None = None,
    ) -> tuple[str, RegistryEntry]:
        """Generate an agent keypair, sign its profile with owner key, and register it."""
        priv, pub = generate_keypair()
        save_key(self.keys_dir / "agents" / f"{agent_id}.key", priv)
        profile = create_signed_profile(
            agent_id=agent_id,
            name=name,
            owner_id=owner_id,
            owner_private_key=owner_private_key,
            public_key=pub,
            capabilities=capabilities,
            allowed_actions=allowed_actions,
            difference=difference,
            system_prompt=system_prompt,
            tools=tools,
        )
        entry = self.registry.register(profile)
        return priv, entry


def _build_runtime(
    run_dir: Path,
    data_dir: Path,
    owners: Mapping[str, str],
    network_priv: str,
    network_pub: str,
    *,
    owners_path: Path | None = None,
    chain_enabled: bool | None = None,
) -> NetworkRuntime:
    resolved_owners_path = (data_dir / "owners.json") if owners_path is None else owners_path
    use_chain = is_chain_enabled() if chain_enabled is None else chain_enabled
    chain = SepoliaHub(run_dir=run_dir) if use_chain else None
    registry = Registry(run_dir / "registry.json", owners)
    event_log = EventLog(run_dir / "events.jsonl")
    on_review = chain.submit_review if chain is not None else None
    ledger = Ledger(run_dir / "ledger.json", network_pub, on_accepted_review=on_review)
    control = ControlStore(run_dir / "control.json")
    nonces = NonceStore(run_dir / "nonces.json")
    memory = FailureMemory(run_dir / "memory.json")
    gate = Gate(
        registry=registry,
        ledger=ledger,
        control=control,
        nonces=nonces,
        event_log=event_log,
        chain=chain,
    )
    return NetworkRuntime(
        run_dir=run_dir,
        data_dir=data_dir,
        owners_path=resolved_owners_path,
        registry=registry,
        ledger=ledger,
        control=control,
        nonces=nonces,
        event_log=event_log,
        gate=gate,
        network_private_key=network_priv,
        network_public_key=network_pub,
        memory=memory,
        chain=chain,
    )


def init_network(
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    *,
    owners_path: Path | None = None,
    chain_enabled: bool | None = None,
) -> NetworkRuntime:
    """Create fresh local runtime state, owner/network keys, and profiles from data/agents.json."""
    specs = load_agent_profiles(data_dir / "agents.json")
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    resolved_owners_path = (data_dir / "owners.json") if owners_path is None else owners_path
    resolved_owners_path.parent.mkdir(parents=True, exist_ok=True)

    owners: dict[str, str] = {}
    owner_privs: dict[str, str] = {}
    for spec in specs:
        owner_id = spec.owner
        if owner_id not in owner_privs:
            priv, pub = generate_keypair()
            owner_privs[owner_id] = priv
            owners[owner_id] = pub
            save_key(run_dir / "keys" / "owners" / f"{owner_id}.key", priv)
    save_owners(resolved_owners_path, owners)

    net_priv, net_pub = generate_keypair()
    save_key(run_dir / "keys" / "network.key", net_priv)
    save_key(run_dir / "keys" / "network.pub", net_pub)

    runtime = _build_runtime(
        run_dir,
        data_dir,
        owners,
        net_priv,
        net_pub,
        owners_path=resolved_owners_path,
        chain_enabled=chain_enabled,
    )
    if runtime.chain is not None:
        runtime.chain.init_session()
    runtime.ledger.reset()
    runtime.control.reset()
    runtime.nonces.reset()
    runtime.memory.reset()
    runtime.event_log.path.parent.mkdir(parents=True, exist_ok=True)
    runtime.event_log.path.write_text("", encoding="utf-8")

    for spec in specs:
        _, entry = runtime.register_agent(
            agent_id=spec.id,
            name=spec.name or spec.id,
            owner_id=spec.owner,
            owner_private_key=owner_privs[spec.owner],
            capabilities=[spec.capability],
            allowed_actions=spec.allowed_actions,
            difference=spec.difference,
            system_prompt=spec.system_prompt,
            tools=spec.tools,
        )
        if runtime.chain is not None:
            runtime.chain.register_agent(
                entry.profile.id,
                entry.profile.owner_id,
                entry.profile.public_key,
            )

    runtime.event_log.append(
        actor="network",
        action="init",
        decision="info",
        reason=f"initialized fresh state with {len(specs)} profiles from data/agents.json",
        details={"agents": [spec.id for spec in specs]},
    )
    return runtime


def load_network(
    run_dir: Path = DEFAULT_RUN_DIR,
    data_dir: Path = DEFAULT_DATA_DIR,
    *,
    owners_path: Path | None = None,
    chain_enabled: bool | None = None,
) -> NetworkRuntime:
    """Load existing local runtime state from .run/ and owners.json."""
    resolved_owners_path = (data_dir / "owners.json") if owners_path is None else owners_path
    owners = load_owners(resolved_owners_path)
    net_priv = load_key(run_dir / "keys" / "network.key")
    net_pub = load_key(run_dir / "keys" / "network.pub")
    return _build_runtime(
        run_dir,
        data_dir,
        owners,
        net_priv,
        net_pub,
        owners_path=resolved_owners_path,
        chain_enabled=chain_enabled,
    )


def _default_agent(runtime: NetworkRuntime, role: str, agent_id: str) -> Any:
    profile = runtime.registry.get_profile(agent_id)
    sys_prompt = profile.system_prompt if (profile is not None and profile.system_prompt) else None
    if role == "white":
        return WhiteAgent(agent_id, system_prompt=sys_prompt)
    if role == "green":
        return GreenAgent(agent_id, system_prompt=sys_prompt)
    return BlackAgent(agent_id, system_prompt=sys_prompt)


def _run_bidding(
    runtime: NetworkRuntime,
    capability: str,
    *,
    task_id: str,
    brief: str,
    offerer_id: str | None,
    exclude_ids: set[str] | None,
    get_agent: Any,
    mode: str,
    fixtures_dir: Path,
    budget: CallBudget,
    delay: float,
) -> tuple[str | None, list[dict[str, Any]], str | None]:
    """Contract Net bidding: broadcast signed offer, collect short signed bids, pick winner in code.

    Full 3-prompt hat check runs only for the winning candidate (in hat_check_node).
    Sort order: score (high), then p (high), then completed tasks (few), then newest registration.
    Logs every candidate with score, p, and pick/reject reason.
    """
    candidates = runtime.registry.find_by_capability(capability)
    excluded = exclude_ids or set()
    if offerer_id is not None and capability != "plan":
        offer_priv = runtime.agent_private_key(offerer_id)
        offer_env = sign_envelope(
            offer_priv,
            offerer_id,
            task_id,
            "task_offer",
            {
                "capability": capability,
                "candidates": [e.profile.id for e in candidates],
            },
        )
        offer_gate = runtime.gate.check_before(offer_env, "plan")
        if not offer_gate.allowed:
            return None, [], f"task_offer denied for {offerer_id}: {offer_gate.reason}"
        runtime.event_log.append(
            actor=offerer_id,
            action=f"offer:{capability}",
            decision="info",
            reason=f"broadcast signed {capability} offer to {len(candidates)} candidate(s)",
            details={"task_id": task_id, "candidates": [e.profile.id for e in candidates]},
        )

    role = "white" if capability == "extract_facts" else "green" if capability == "plan" else "black"
    accepted: list[tuple[tuple[float, float, int, float], int]] = []
    recorded_bids: list[dict[str, Any]] = []
    offer_payload = {"task_id": task_id, "capability": capability, "brief": brief}

    for entry in candidates:
        candidate_id = entry.profile.id
        owner_id = entry.profile.owner_id
        rec = runtime.ledger.get_record(candidate_id)

        if candidate_id in excluded:
            rej_reason = "rejected: already failed earlier in this task"
            info = {
                "agent_id": candidate_id,
                "capability": capability,
                "owner_id": owner_id,
                "eligible": False,
                "decision": "rejected",
                "p": None,
                "reason": rej_reason,
                "score": rec.score,
                "completed_tasks": rec.completed_tasks,
                "registered_at": entry.registered_at,
                "selected": False,
            }
            recorded_bids.append(info)
            runtime.event_log.append(
                actor=candidate_id,
                action=f"bid:{capability}",
                decision="deny",
                reason=f"rejected score={rec.score} p=none: {rej_reason}",
                details={"task_id": task_id, **info},
            )
            continue

        elig = runtime.gate.check_eligibility(candidate_id, capability)
        if not elig.allowed:
            info = {
                "agent_id": candidate_id,
                "capability": capability,
                "owner_id": owner_id,
                "eligible": False,
                "decision": "rejected",
                "p": None,
                "reason": elig.reason,
                "score": rec.score,
                "completed_tasks": rec.completed_tasks,
                "registered_at": entry.registered_at,
                "selected": False,
            }
            recorded_bids.append(info)
            runtime.event_log.append(
                actor=candidate_id,
                action=f"bid:{capability}",
                decision="deny",
                reason=f"rejected score={rec.score} p=none: {elig.reason}",
                details={"task_id": task_id, **info},
            )
            continue

        priv = runtime.agent_private_key(candidate_id)
        if delay > 0:
            time.sleep(delay * 0.2)
        agent = get_agent(role, candidate_id)
        recent = runtime.memory.format_recent(candidate_id, limit=3)
        try:
            if hasattr(agent, "bid"):
                bid_obj = Bid.model_validate(
                    agent.bid(
                        offer_payload,
                        recent_failures=recent,
                        mode=mode,
                        fixtures_dir=fixtures_dir,
                        budget=budget,
                    )
                )
            else:
                p_val = float(agent.hat_check(brief, mode=mode, budget=budget))
                bid_obj = Bid(decision="accept", p=p_val, reason="accepted task offer")
        except TypeError:
            bid_obj = Bid.model_validate(
                agent.bid(offer_payload, mode=mode, fixtures_dir=fixtures_dir, budget=budget)
            )
        except (CallLimitExceeded, LLMError) as exc:
            return None, recorded_bids, f"bid failed for {candidate_id}: {exc}"

        signed_bid = sign_envelope(
            priv,
            candidate_id,
            task_id,
            "bid",
            {
                "capability": capability,
                "decision": bid_obj.decision,
                "p": bid_obj.p,
                "reason": bid_obj.reason,
            },
        )
        if not verify_envelope(signed_bid, entry.profile.public_key):
            return None, recorded_bids, f"bid signature verification failed for {candidate_id}"

        rec = runtime.ledger.get_record(candidate_id)
        idx = len(recorded_bids)
        bid_info = {
            "agent_id": candidate_id,
            "capability": capability,
            "owner_id": owner_id,
            "eligible": True,
            "decision": bid_obj.decision,
            "p": float(bid_obj.p),
            "reason": bid_obj.reason,
            "score": rec.score,
            "completed_tasks": rec.completed_tasks,
            "registered_at": entry.registered_at,
            "selected": False,
            "sig": signed_bid.sig[:16] + "...",
        }
        recorded_bids.append(bid_info)
        if bid_obj.decision == "accept":
            sort_key = (-rec.score, -float(bid_obj.p), rec.completed_tasks, -entry.registered_at)
            accepted.append((sort_key, idx))

    if not accepted:
        for info in recorded_bids:
            if info["eligible"]:
                info["selection_reason"] = f"declined: {info['reason']}"
                runtime.event_log.append(
                    actor=info["agent_id"],
                    action=f"bid:{capability}",
                    decision="deny",
                    reason=f"rejected score={info['score']} p={info['p']:.2f}: declined ({info['reason']})",
                    details={"task_id": task_id, **info},
                )
        runtime.event_log.append(
            actor=offerer_id or "blue",
            action=f"discover:{capability}",
            decision="deny",
            reason=f"no eligible accepting bid for capability {capability!r}",
            details={"capability": capability, "bids": recorded_bids},
        )
        return None, recorded_bids, None

    accepted.sort(key=lambda item: item[0])
    _, winner_idx = accepted[0]
    winner = recorded_bids[winner_idx]
    winner_id = str(winner["agent_id"])

    for idx, info in enumerate(recorded_bids):
        if not info["eligible"]:
            continue
        if idx == winner_idx:
            info["selected"] = True
            info["selection_reason"] = (
                f"picked (rank 1: score={info['score']}, p={info['p']:.2f}, "
                f"completed={info['completed_tasks']}, newest)"
            )
            runtime.event_log.append(
                actor=info["agent_id"],
                action=f"bid:{capability}",
                decision="allow",
                reason=(
                    f"picked score={info['score']} p={info['p']:.2f} "
                    f"completed={info['completed_tasks']}: {info['reason']}"
                ),
                details={"task_id": task_id, **info},
            )
        elif info["decision"] == "accept":
            info["selection_reason"] = (
                f"outranked by {winner_id} "
                f"(score={info['score']}, p={info['p']:.2f}, completed={info['completed_tasks']})"
            )
            runtime.event_log.append(
                actor=info["agent_id"],
                action=f"bid:{capability}",
                decision="deny",
                reason=(
                    f"rejected score={info['score']} p={info['p']:.2f}: "
                    f"outranked by {winner_id} ({info['reason']})"
                ),
                details={"task_id": task_id, **info},
            )
        else:
            info["selection_reason"] = f"declined: {info['reason']}"
            runtime.event_log.append(
                actor=info["agent_id"],
                action=f"bid:{capability}",
                decision="deny",
                reason=f"rejected score={info['score']} p={info['p']:.2f}: declined ({info['reason']})",
                details={"task_id": task_id, **info},
            )

    runtime.event_log.append(
        actor=offerer_id or "blue",
        action=f"discover:{capability}",
        decision="allow",
        reason=(
            f"selected {winner_id} (score={winner['score']}, p={winner['p']:.2f}, "
            f"completed={winner['completed_tasks']}, registered_at={winner['registered_at']:.6f})"
        ),
        details={"capability": capability, "winner": winner_id, "bids": recorded_bids},
    )
    return winner_id, recorded_bids, None


def _discover_role(runtime: NetworkRuntime, capability: str) -> RegistryEntry | None:
    return runtime.registry.discover(
        capability,
        eligibility_check=lambda aid, act: (
            (d := runtime.gate.check_eligibility(aid, act)).allowed,
            d.reason,
        ),
        score_lookup=lambda aid: (
            (r := runtime.ledger.get_record(aid)).score,
            r.completed_tasks,
        ),
        event_log=runtime.event_log,
        actor="green" if capability != "plan" else "blue",
    )


def build_workflow(
    runtime: NetworkRuntime,
    *,
    agents: Mapping[str, Any] | None = None,
    truth_path: Path | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    mode: str | None = None,
    delay: float = 0.0,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    max_replacements: int = DEFAULT_MAX_REPLACEMENTS,
    max_facts_attempts: int | None = None,
    budget: CallBudget | None = None,
) -> Any:
    """Compile the 7-node LangGraph StateGraph for HatTrick task execution."""
    active_mode = get_mode() if mode is None else mode
    active_truth_path = (runtime.data_dir / "truth.json") if truth_path is None else truth_path
    active_budget = CallBudget(DEFAULT_MAX_MODEL_CALLS) if budget is None else budget
    effective_max_repl = (
        max(0, max_facts_attempts - 1) if max_facts_attempts is not None else max_replacements
    )
    agent_map: dict[str, Any] = dict(agents) if agents is not None else {}

    def get_agent(role: str, agent_id: str) -> Any:
        return agent_map.get(agent_id) or _default_agent(runtime, role, agent_id)

    def _profile_tools(agent_id: str, default: frozenset[str]) -> frozenset[str]:
        profile = runtime.registry.get_profile(agent_id)
        if profile is not None and profile.tools:
            return frozenset(profile.tools)
        return default

    def _abort(reason: str) -> dict[str, Any]:
        runtime.event_log.append(
            actor="blue",
            action="abort",
            decision="deny",
            reason=reason,
        )
        return {"aborted": True, "abort_reason": reason}

    def discover_node(state: TaskState) -> dict[str, Any]:
        task_id = state["task_id"]
        brief = state["brief"]
        all_bids = list(state.get("bids", []))
        updates: dict[str, Any] = {}

        green_id = state.get("green_id")
        if green_id is None:
            winner, g_bids, abort_reason = _run_bidding(
                runtime,
                "plan",
                task_id=task_id,
                brief=brief,
                offerer_id=None,
                exclude_ids=set(state.get("failed_green_ids", [])),
                get_agent=get_agent,
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
                delay=delay,
            )
            all_bids.extend(g_bids)
            if abort_reason is not None:
                return {**_abort(abort_reason), "bids": all_bids}
            if winner is None:
                return {**_abort("no eligible plan agent"), "bids": all_bids}
            green_id = winner

        white_id = state.get("white_id")
        if white_id is None:
            winner, w_bids, abort_reason = _run_bidding(
                runtime,
                "extract_facts",
                task_id=task_id,
                brief=brief,
                offerer_id=green_id,
                exclude_ids=set(state.get("failed_white_ids", [])),
                get_agent=get_agent,
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
                delay=delay,
            )
            all_bids.extend(w_bids)
            if abort_reason is not None:
                return {**_abort(abort_reason), "bids": all_bids}
            if winner is None:
                return {**_abort("no eligible extract_facts agent"), "bids": all_bids}
            white_id = winner

        black_id = state.get("black_id")
        if black_id is None:
            winner, b_bids, abort_reason = _run_bidding(
                runtime,
                "review",
                task_id=task_id,
                brief=brief,
                offerer_id=green_id,
                exclude_ids=set(state.get("failed_black_ids", [])),
                get_agent=get_agent,
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
                delay=delay,
            )
            all_bids.extend(b_bids)
            if abort_reason is not None:
                return {**_abort(abort_reason), "bids": all_bids}
            if winner is None:
                return {**_abort("no eligible review agent"), "bids": all_bids}
            black_id = winner

        updates.update(
            {
                "green_id": green_id,
                "white_id": white_id,
                "black_id": black_id,
                "bids": all_bids,
                "aborted": False,
                "abort_reason": None,
            }
        )
        return updates

    def hat_check_node(state: TaskState) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        task_id = state["task_id"]
        brief = state["brief"]
        roles: tuple[tuple[str, str, str], ...] = (
            ("green", state["green_id"] or "", "green_p"),
            ("white", state["white_id"] or "", "white_p"),
            ("black", state["black_id"] or "", "black_p"),
        )
        for role, agent_id, key in roles:
            if state.get(key) is not None:
                continue
            priv = runtime.agent_private_key(agent_id)
            env = sign_envelope(
                priv,
                agent_id,
                task_id,
                "hat_check",
                {"role": role},
            )
            before = runtime.gate.check_before(env, "hat_check")
            if not before.allowed:
                return _abort(f"hat_check denied for {agent_id} before call: {before.reason}")
            if delay > 0:
                time.sleep(delay)
            recent = runtime.memory.format_recent(agent_id, limit=3)
            agent = get_agent(role, agent_id)
            try:
                try:
                    p_val = float(
                        agent.hat_check(
                            brief,
                            recent_failures=recent,
                            mode=active_mode,
                            budget=active_budget,
                        )
                    )
                except TypeError:
                    p_val = float(
                        agent.hat_check(
                            brief,
                            mode=active_mode,
                            budget=active_budget,
                        )
                    )
            except (CallLimitExceeded, LLMError) as exc:
                return _abort(f"hat_check failed for {agent_id}: {exc}")
            after = runtime.gate.check_after(env, "hat_check")
            if not after.allowed:
                return _abort(f"hat_check denied for {agent_id} after call: {after.reason}")
            runtime.event_log.append(
                actor=agent_id,
                action="hat_check",
                decision="info",
                reason=f"staked p={p_val}",
                details={"task_id": task_id, "p": p_val},
            )
            updates[key] = p_val
        return updates

    def facts_node(state: TaskState) -> dict[str, Any]:
        white_id = state["white_id"] or ""
        task_id = state["task_id"]
        priv = runtime.agent_private_key(white_id)
        env = sign_envelope(priv, white_id, task_id, "extract_facts", {"brief_len": len(state["brief"])})
        before = runtime.gate.check_before(env, "extract_facts")
        if not before.allowed:
            return _abort(f"extract_facts denied for {white_id} before call: {before.reason}")
        if delay > 0:
            time.sleep(delay)
        facts_data: dict[str, Any] | None = None
        call_limit_hit = False
        try:
            allowed_tools = _profile_tools(white_id, WHITE_TOOLS)
            white_guard = ToolGuard(
                agent_id=white_id,
                owner_action="extract_facts",
                task_id=task_id,
                allowed_tools=allowed_tools,
                gate=runtime.gate,
                agent_private_key=priv,
            )
            white_tools = {t.name: t for t in make_white_tools(state["brief"], white_guard)}
            if "read_brief_section" in allowed_tools:
                white_tools["read_brief_section"].invoke({"section": "Rooms"})
                white_tools["read_brief_section"].invoke({"section": "Projects"})
            facts = get_agent("white", white_id).run(
                state["brief"],
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
            )
            facts_data = Facts.model_validate(facts).model_dump()
        except ToolError as exc:
            runtime.event_log.append(
                actor=white_id,
                action="extract_facts",
                decision="deny",
                reason=f"tool error: {exc}",
                details={"task_id": task_id},
            )
        except CallLimitExceeded as exc:
            call_limit_hit = True
            runtime.event_log.append(
                actor=white_id,
                action="extract_facts",
                decision="deny",
                reason=str(exc),
                details={"task_id": task_id},
            )
        except Exception as exc:
            runtime.event_log.append(
                actor=white_id,
                action="extract_facts",
                decision="deny",
                reason=f"failed to produce valid facts: {exc}",
                details={"task_id": task_id},
            )
        after = runtime.gate.check_after(env, "extract_facts")
        if not after.allowed:
            return _abort(f"extract_facts denied for {white_id} after call: {after.reason}")
        return {"facts": facts_data, "call_limit_hit": call_limit_hit}

    def check_facts_node(state: TaskState) -> dict[str, Any]:
        white_id = state["white_id"] or ""
        white_p = float(state["white_p"] if state.get("white_p") is not None else 0.9)
        truth = load_truth(active_truth_path)
        raw_facts = state.get("facts")
        ok = False
        if raw_facts is not None:
            try:
                ok = check_facts(Facts.model_validate(raw_facts), truth)
            except ValidationError:
                ok = False

        if ok:
            runtime.event_log.append(
                actor="checker",
                action="check_facts",
                decision="allow",
                reason=f"facts from {white_id} match ground truth",
                details={"task_id": state["task_id"], "agent": white_id},
            )
            return {"facts_ok": True}

        delta, rec = runtime.ledger.settle_task(white_id, 0, white_p)
        runtime.memory.record(white_id, "extract_facts", "facts_mismatch")
        attempts = state.get("facts_failed_attempts", 0) + 1
        failed_ids = list(state.get("failed_white_ids", [])) + [white_id]
        replaced = list(state.get("replaced", [])) + [
            {
                "agent_id": white_id,
                "capability": "extract_facts",
                "outcome": 0,
                "p": white_p,
                "delta": delta,
                "score": rec.score,
                "reason": "facts_mismatch",
            }
        ]
        runtime.event_log.append(
            actor="checker",
            action="check_facts",
            decision="deny",
            reason=f"facts from {white_id} failed truth check; settled delta={delta}, score={rec.score}",
            details={"task_id": state["task_id"], "agent": white_id, "delta": delta, "score": rec.score},
        )
        white_replacements = state.get("white_replacements", 0)
        if white_replacements >= effective_max_repl:
            return {
                "facts_ok": False,
                "facts_failed_attempts": attempts,
                "failed_white_ids": failed_ids,
                "replaced": replaced,
                **_abort(f"max extract_facts replacements ({effective_max_repl}) reached"),
            }
        return {
            "facts_ok": False,
            "facts_failed_attempts": attempts,
            "failed_white_ids": failed_ids,
            "white_replacements": white_replacements + 1,
            "replaced": replaced,
            "white_id": None,
            "white_p": None,
            "facts": None,
        }

    def plan_node(state: TaskState) -> dict[str, Any]:
        green_id = state["green_id"] or ""
        task_id = state["task_id"]
        round_num = state.get("round_num", 0) + 1
        priv = runtime.agent_private_key(green_id)
        env = sign_envelope(priv, green_id, task_id, "plan", {"round": round_num})
        before = runtime.gate.check_before(env, "plan")
        if not before.allowed:
            return _abort(f"plan denied for {green_id} before call: {before.reason}")
        if delay > 0:
            time.sleep(delay)

        plan_data: dict[str, Any] | None = None
        call_limit_hit = False
        try:
            facts = Facts.model_validate(state["facts"])
            prev_violations = [Violation.model_validate(v) for v in state.get("reported_violations", [])]
            plan = get_agent("green", green_id).run(
                facts,
                prev_violations,
                round_num,
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
            )
            plan_data = Plan.model_validate(plan).model_dump()
            allowed_tools = _profile_tools(green_id, GREEN_TOOLS)
            green_guard = ToolGuard(
                agent_id=green_id,
                owner_action="plan",
                task_id=task_id,
                allowed_tools=allowed_tools,
                gate=runtime.gate,
                agent_private_key=priv,
            )
            green_tools = {t.name: t for t in make_green_tools(facts, green_guard)}
            if "room_load" in allowed_tools:
                green_tools["room_load"].invoke({"plan": plan_data})
            if "total_fees" in allowed_tools:
                green_tools["total_fees"].invoke({"plan": plan_data})
        except ToolError as exc:
            plan_data = None
            runtime.event_log.append(
                actor=green_id,
                action="plan",
                decision="deny",
                reason=f"tool error: {exc}",
                details={"task_id": task_id, "round": round_num},
            )
        except CallLimitExceeded as exc:
            call_limit_hit = True
            runtime.event_log.append(
                actor=green_id,
                action="plan",
                decision="deny",
                reason=str(exc),
                details={"task_id": task_id, "round": round_num},
            )
        except Exception as exc:
            runtime.event_log.append(
                actor=green_id,
                action="plan",
                decision="deny",
                reason=f"failed to produce valid plan: {exc}",
                details={"task_id": task_id, "round": round_num},
            )

        after = runtime.gate.check_after(env, "plan")
        if not after.allowed:
            return _abort(f"plan denied for {green_id} after call: {after.reason}")
        return {"round_num": round_num, "plan": plan_data, "call_limit_hit": call_limit_hit}

    def review_node(state: TaskState) -> dict[str, Any]:
        black_id = state["black_id"] or ""
        green_id = state["green_id"] or ""
        task_id = state["task_id"]
        round_num = state.get("round_num", 1)
        raw_plan = state.get("plan")
        prior_call_limit = bool(state.get("call_limit_hit", False))
        if raw_plan is None:
            runtime.event_log.append(
                actor="checker",
                action="review",
                decision="deny",
                reason=f"round {round_num}: no valid plan produced by {green_id}",
                details={"task_id": task_id, "round": round_num},
            )
            actual_list = [{"rule": "R4", "subject": "plan"}]
            if not prior_call_limit and round_num >= state.get("max_rounds", max_rounds):
                green_repl = state.get("green_replacements", 0)
                if green_repl < effective_max_repl:
                    green_p = float(state.get("green_p") if state.get("green_p") is not None else 0.9)
                    g_delta, g_rec = runtime.ledger.settle_task(green_id, 0, green_p)
                    runtime.memory.record(green_id, "plan", "R4")
                    replaced = list(state.get("replaced", [])) + [
                        {
                            "agent_id": green_id,
                            "capability": "plan",
                            "outcome": 0,
                            "p": green_p,
                            "delta": g_delta,
                            "score": g_rec.score,
                            "reason": "R4",
                        }
                    ]
                    return {
                        "actual_violations": actual_list,
                        "reported_violations": [],
                        "green_ok": False,
                        "green_id": None,
                        "green_p": None,
                        "plan": None,
                        "round_num": 0,
                        "green_replacements": green_repl + 1,
                        "failed_green_ids": list(state.get("failed_green_ids", [])) + [green_id],
                        "replaced": replaced,
                    }
            return {
                "actual_violations": actual_list,
                "reported_violations": [],
                "green_ok": False,
                "call_limit_hit": prior_call_limit,
            }

        plan = Plan.model_validate(raw_plan)
        truth = load_truth(active_truth_path)
        actual = check_plan(plan, truth)

        priv = runtime.agent_private_key(black_id)
        env = sign_envelope(priv, black_id, task_id, "review", {"round": round_num})
        before = runtime.gate.check_before(env, "review")
        if not before.allowed:
            return _abort(f"review denied for {black_id} before call: {before.reason}")
        if delay > 0:
            time.sleep(delay)

        black_all_ok = state.get("black_all_ok", True)
        call_limit_hit = prior_call_limit
        reported: list[Violation] = []
        matched = False
        black_failed = False
        try:
            facts = Facts.model_validate(state["facts"])
            allowed_tools = _profile_tools(black_id, BLACK_TOOLS)
            black_guard = ToolGuard(
                agent_id=black_id,
                owner_action="review",
                task_id=task_id,
                allowed_tools=allowed_tools,
                gate=runtime.gate,
                agent_private_key=priv,
            )
            black_tools = {t.name: t for t in make_black_tools(facts, black_guard)}
            if "room_load" in allowed_tools:
                black_tools["room_load"].invoke({"plan": raw_plan})
            if "total_fees" in allowed_tools:
                black_tools["total_fees"].invoke({"plan": raw_plan})
            if "get_room" in allowed_tools and facts.rooms:
                black_tools["get_room"].invoke({"room_id": facts.rooms[0].id})
            review_out = get_agent("black", black_id).run(
                facts,
                plan,
                round_num,
                mode=active_mode,
                fixtures_dir=fixtures_dir,
                budget=active_budget,
            )
            reported = list(review_out.violations)
            matched = check_review(reported, actual)
            if not matched:
                black_failed = True
                black_all_ok = False
                runtime.memory.record(black_id, "review", "review_mismatch")
        except ToolError as exc:
            black_failed = True
            black_all_ok = False
            matched = False
            runtime.event_log.append(
                actor=black_id,
                action="review",
                decision="deny",
                reason=f"tool error: {exc}",
                details={"task_id": task_id, "round": round_num},
            )
        except CallLimitExceeded as exc:
            call_limit_hit = True
            black_all_ok = False
            matched = False
            runtime.event_log.append(
                actor=black_id,
                action="review",
                decision="deny",
                reason=str(exc),
                details={"task_id": task_id, "round": round_num},
            )
        except Exception as exc:
            black_failed = True
            black_all_ok = False
            matched = False
            runtime.event_log.append(
                actor=black_id,
                action="review",
                decision="deny",
                reason=f"failed to produce valid review: {exc}",
                details={"task_id": task_id, "round": round_num},
            )

        after = runtime.gate.check_after(env, "review")
        if not after.allowed:
            return _abort(f"review denied for {black_id} after call: {after.reason}")

        runtime.event_log.append(
            actor="checker",
            action="check_review",
            decision="allow" if matched else "deny",
            reason=(
                f"round {round_num}: {black_id} matched checker "
                f"({len(actual)} violation(s))"
                if matched
                else f"round {round_num}: {black_id} mismatch vs checker"
            ),
            details={
                "task_id": task_id,
                "round": round_num,
                "agent": black_id,
                "reported": [v.model_dump() for v in reported],
                "actual": [v.model_dump() for v in actual],
            },
        )

        out: dict[str, Any] = {
            "reported_violations": [v.model_dump() for v in reported],
            "actual_violations": [v.model_dump() for v in actual],
            "black_all_ok": black_all_ok,
            "green_ok": len(actual) == 0,
            "call_limit_hit": call_limit_hit,
        }
        if not call_limit_hit and black_failed:
            black_repl = state.get("black_replacements", 0)
            if black_repl < effective_max_repl:
                black_p = float(state.get("black_p") if state.get("black_p") is not None else 0.9)
                b_delta, b_rec = runtime.ledger.settle_task(black_id, 0, black_p)
                replaced = list(state.get("replaced", [])) + [
                    {
                        "agent_id": black_id,
                        "capability": "review",
                        "outcome": 0,
                        "p": black_p,
                        "delta": b_delta,
                        "score": b_rec.score,
                        "reason": "review_mismatch",
                    }
                ]
                runtime.event_log.append(
                    actor="checker",
                    action="replace:review",
                    decision="deny",
                    reason=(
                        f"{black_id} failed review; settled delta={b_delta}, score={b_rec.score}; "
                        f"selecting replacement ({black_repl + 1}/{effective_max_repl})"
                    ),
                    details={"task_id": task_id, "agent": black_id, "delta": b_delta, "score": b_rec.score},
                )
                out.update(
                    {
                        "black_id": None,
                        "black_p": None,
                        "black_all_ok": True,
                        "black_replacements": black_repl + 1,
                        "failed_black_ids": list(state.get("failed_black_ids", [])) + [black_id],
                        "replaced": replaced,
                    }
                )
                return out

        if not call_limit_hit and len(actual) > 0 and round_num >= state.get("max_rounds", max_rounds):
            green_repl = state.get("green_replacements", 0)
            if green_repl < effective_max_repl:
                green_p = float(state.get("green_p") if state.get("green_p") is not None else 0.9)
                failed_rules = sorted({v.rule for v in actual}) or ["plan_failed"]
                for rule in failed_rules:
                    runtime.memory.record(green_id, "plan", rule)
                g_delta, g_rec = runtime.ledger.settle_task(green_id, 0, green_p)
                replaced = list(state.get("replaced", [])) + [
                    {
                        "agent_id": green_id,
                        "capability": "plan",
                        "outcome": 0,
                        "p": green_p,
                        "delta": g_delta,
                        "score": g_rec.score,
                        "reason": ",".join(failed_rules),
                    }
                ]
                runtime.event_log.append(
                    actor="checker",
                    action="replace:plan",
                    decision="deny",
                    reason=(
                        f"{green_id} failed after {round_num} round(s); settled delta={g_delta}, "
                        f"score={g_rec.score}; selecting replacement ({green_repl + 1}/{effective_max_repl})"
                    ),
                    details={"task_id": task_id, "agent": green_id, "delta": g_delta, "score": g_rec.score},
                )
                out.update(
                    {
                        "green_id": None,
                        "green_p": None,
                        "plan": None,
                        "round_num": 0,
                        "reported_violations": [],
                        "actual_violations": [],
                        "green_replacements": green_repl + 1,
                        "failed_green_ids": list(state.get("failed_green_ids", [])) + [green_id],
                        "replaced": replaced,
                    }
                )
        return out

    def settle_node(state: TaskState) -> dict[str, Any]:
        task_id = state["task_id"]
        white_id = state["white_id"] or ""
        green_id = state["green_id"] or ""
        black_id = state["black_id"] or ""
        white_p = float(state.get("white_p") if state.get("white_p") is not None else 0.9)
        green_p = float(state.get("green_p") if state.get("green_p") is not None else 0.9)
        black_p = float(state.get("black_p") if state.get("black_p") is not None else 0.9)

        green_outcome = 1 if state.get("green_ok", False) else 0
        black_outcome = 1 if state.get("black_all_ok", False) else 0

        if green_outcome == 0:
            failed_rules = sorted({v.get("rule", "plan_failed") for v in state.get("actual_violations", [])})
            if not failed_rules:
                failed_rules = ["plan_failed"]
            for rule in failed_rules:
                runtime.memory.record(green_id, "plan", rule)

        w_delta, w_rec = runtime.ledger.settle_task(white_id, 1, white_p)
        g_delta, g_rec = runtime.ledger.settle_task(green_id, green_outcome, green_p)
        b_delta, b_rec = runtime.ledger.settle_task(black_id, black_outcome, black_p)

        pairs = (
            (green_id, white_id),
            (white_id, green_id),
            (black_id, green_id),
            (green_id, black_id),
        )
        receipts = [
            issue_receipt(runtime.network_private_key, task_id, reviewer, subject).model_dump()
            for reviewer, subject in pairs
            if reviewer and subject and reviewer != subject
        ]

        summary = {
            "task_id": task_id,
            "rounds": state.get("round_num", 0),
            "white_id": white_id,
            "green_id": green_id,
            "black_id": black_id,
            "selected_agents": {"green_id": green_id, "white_id": white_id, "black_id": black_id},
            "final_violations": state.get("actual_violations", []),
            "model_calls_used": active_budget.used,
            "results": {
                white_id: {"outcome": 1, "p": white_p, "delta": w_delta, "score": w_rec.score},
                green_id: {"outcome": green_outcome, "p": green_p, "delta": g_delta, "score": g_rec.score},
                black_id: {"outcome": black_outcome, "p": black_p, "delta": b_delta, "score": b_rec.score},
            },
            "replaced": state.get("replaced", []),
            "bids": state.get("bids", []),
            "receipts_issued": len(receipts),
        }
        runtime.event_log.append(
            actor="network",
            action="settle",
            decision="info",
            reason=(
                f"settled task {task_id}: rounds={summary['rounds']}, "
                f"selected=({green_id}, {white_id}, {black_id}), "
                f"violations={len(summary['final_violations'])}, receipts={len(receipts)}"
            ),
            details=summary,
        )
        return {"receipts": receipts, "summary": summary}

    def _after_discover(state: TaskState) -> Literal["hat_check", "__end__"]:
        return END if state.get("aborted") else "hat_check"

    def _after_hat_check(state: TaskState) -> Literal["facts", "plan", "review", "__end__"]:
        if state.get("aborted"):
            return END
        if not state.get("facts_ok"):
            return "facts"
        if state.get("plan") is None:
            return "plan"
        return "review"

    def _after_facts(state: TaskState) -> Literal["check_facts", "__end__"]:
        return END if state.get("aborted") else "check_facts"

    def _after_check_facts(state: TaskState) -> Literal["plan", "discover", "__end__"]:
        if state.get("aborted"):
            return END
        return "plan" if state.get("facts_ok") else "discover"

    def _after_plan(state: TaskState) -> Literal["review", "__end__"]:
        return END if state.get("aborted") else "review"

    def _after_review(state: TaskState) -> Literal["discover", "plan", "settle", "__end__"]:
        if state.get("aborted"):
            return END
        if state.get("black_id") is None or state.get("green_id") is None:
            return "discover"
        if state.get("call_limit_hit"):
            return "settle"
        if state.get("green_ok"):
            return "settle"
        if state.get("round_num", 0) >= state.get("max_rounds", max_rounds):
            return "settle"
        return "plan"

    graph: StateGraph = StateGraph(TaskState)
    graph.add_node("discover", discover_node)
    graph.add_node("hat_check", hat_check_node)
    graph.add_node("facts", facts_node)
    graph.add_node("check_facts", check_facts_node)
    graph.add_node("plan", plan_node)
    graph.add_node("review", review_node)
    graph.add_node("settle", settle_node)

    graph.add_edge(START, "discover")
    graph.add_conditional_edges("discover", _after_discover)
    graph.add_conditional_edges("hat_check", _after_hat_check)
    graph.add_conditional_edges("facts", _after_facts)
    graph.add_conditional_edges("check_facts", _after_check_facts)
    graph.add_conditional_edges("plan", _after_plan)
    graph.add_conditional_edges("review", _after_review)
    graph.add_edge("settle", END)
    return graph.compile()


def run_task(
    runtime: NetworkRuntime,
    *,
    agents: Mapping[str, Any] | None = None,
    brief_path: Path | None = None,
    truth_path: Path | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    mode: str | None = None,
    delay: float = 0.0,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    max_replacements: int = DEFAULT_MAX_REPLACEMENTS,
    max_facts_attempts: int | None = None,
    max_model_calls: int = DEFAULT_MAX_MODEL_CALLS,
    task_id: str | None = None,
) -> TaskState:
    """Execute one full task through the Blue LangGraph orchestrator."""
    active_brief_path = (runtime.data_dir / "brief.md") if brief_path is None else brief_path
    brief = active_brief_path.read_text(encoding="utf-8")
    budget = CallBudget(max_model_calls)
    workflow = build_workflow(
        runtime,
        agents=agents,
        truth_path=truth_path,
        fixtures_dir=fixtures_dir,
        mode=mode,
        delay=delay,
        max_rounds=max_rounds,
        max_replacements=max_replacements,
        max_facts_attempts=max_facts_attempts,
        budget=budget,
    )
    initial_state: TaskState = {
        "task_id": task_id or f"task-{uuid.uuid4().hex[:8]}",
        "brief": brief,
        "capabilities": list(REQUIRED_CAPABILITIES),
        "white_id": None,
        "green_id": None,
        "black_id": None,
        "white_p": None,
        "green_p": None,
        "black_p": None,
        "facts": None,
        "facts_ok": False,
        "facts_failed_attempts": 0,
        "failed_white_ids": [],
        "failed_green_ids": [],
        "failed_black_ids": [],
        "white_replacements": 0,
        "green_replacements": 0,
        "black_replacements": 0,
        "replaced": [],
        "plan": None,
        "round_num": 0,
        "max_rounds": max_rounds,
        "reported_violations": [],
        "actual_violations": [],
        "black_all_ok": True,
        "green_ok": False,
        "bids": [],
        "call_limit_hit": False,
        "aborted": False,
        "abort_reason": None,
        "receipts": [],
    }
    before_scores = runtime.ledger.local_scores()
    final_state = workflow.invoke(initial_state)
    if runtime.chain is not None:
        after_scores = runtime.ledger.local_scores()
        deltas: dict[str, float] = {}
        for aid in (final_state.get("white_id"), final_state.get("green_id"), final_state.get("black_id")):
            if aid:
                deltas[aid] = 0.0
        all_ids = set(before_scores) | set(after_scores)
        for aid in all_ids:
            diff = round(after_scores.get(aid, 0.0) - before_scores.get(aid, 0.0), 6)
            if diff != 0.0:
                deltas[aid] = diff
        if deltas:
            runtime.chain.commit_run(
                task_id=final_state["task_id"],
                events_path=runtime.event_log.path,
                deltas=deltas,
                local_scores=after_scores,
            )
    return final_state

