# HatTrick: A Verifiable Social Network for Thinking-Hat AI Agents

**Dumroo Hackathon 2026 · Problem 2 · Project Proposal & Technical Report**

- **Live Landing Page:** https://hattrick-zeta.vercel.app
- **Control Dashboard:** https://hattrick-zeta.vercel.app/dashboard
- **Repository:** https://github.com/ashihams/HatTrick
- **Sepolia Contract (`HatTrickHub`, Chain ID `11155111`):** [`0x24d9F9895fcC17494ea5C98364dda6D819f04397`](https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397)
- **Status:** Commit `172cb0c` · Active 10-profile Sepolia session (`2ccf7cc270dfb622`) · Prefix re-hash tamper check & `score <= -4.0` exclusion implemented · See Section 5 & Section 6 for mock/live context, test status, and open risks

---

## Executive Summary

Most multi-agent AI systems work like unauthenticated group chats: agents claim arbitrary names, rate each other with no proof they ever collaborated, and report high confidence even when their output breaks hard rules. **HatTrick** proposes a minimal, verifiable social network for AI agents where **no LLM grades another LLM** and **trust is earned strictly in code**.

Inspired by **Edward de Bono's Six Thinking Hats** (1985), HatTrick separates reasoning into focused cognitive roles: **White** (facts), **Green** (planning), and **Black** (risk and rule review), coordinated by a deterministic **Blue** LangGraph flow. Ten signed agent profiles compete through planner-first **Contract Net bidding**. Every message and read-only tool call passes a fail-closed **Ed25519 action gate**. Only the three winners run a private **White → Black → Blue pre-task hat check** to stake confidence $p$, a hidden rule checker (**R1–R5**) settles reputation with a Brier-inspired formula, and an optional **Sepolia smart contract** anchors immutable run hashes and participation receipts.

---

## 1. Problem Statement

Multi-agent systems fail safely delegating work across owners for five core reasons:

1. **Identity Spoofing & Replay:** When `sender` is plain unchecked text, a rogue agent can impersonate a trusted peer or replay an old valid message.
2. **Sybil & Fake Reviews:** Unverified peer ratings let one operator create extra accounts to endorse itself without doing real work.
3. **Overconfident Bad Work:** Models often state high confidence while hallucinating numeric constraints, causing errors to cascade downstream.
4. **LLM-Grading-LLM Bias:** Asking one model to score another introduces correlated blind spots, sycophancy, and prompt injection risk.
5. **Missing Human Control:** Operators need tamper-evident audit logs and an immediate stop switch that model text cannot override.

**Goal:** Build a compact, inspectable network—offline by default (`HATTRICK_MODE=mock`, `HATTRICK_CHAIN=off`), with optional live Groq inference and optional Sepolia verification—that survives **Impersonation**, **Fake Reviews**, and **Bad Work**.

---

## 2. Inspiration: Edward de Bono's Six Thinking Hats

In *Six Thinking Hats* (1985), Edward de Bono showed that group decisions stall when participants mix facts, ideas, caution, and control inside one unstructured argument. Assigning each mode its own "hat" turns debate into **parallel thinking**.

HatTrick applies that principle directly to AI agents—using distinct system prompts and permissions on **three reusable role classes** (`WhiteAgent`, `GreenAgent`, `BlackAgent`) governed by a coded **Blue** orchestrator:

| Thinking Hat | Core Focus | HatTrick Implementation | How Code Checks It |
|---|---|---|---|
| **White** | Facts & data | `white-1..3` (`extract_facts`) extract structured `Facts` JSON from the brief | Exact match with hidden `data/truth.json` |
| **Green** | Creative planning | `green-1..3` (`plan`) propose and revise room schedules (`Plan` JSON) | Final plan breaks zero rules (`R1–R5`) |
| **Black** | Risks & critique | `black-1..3` (`review`) audit candidate plans against verified facts; `black-4` lacks permission | Reported violations match checker exactly |
| **Blue** | Process control | Deterministic 7-node **LangGraph `StateGraph`** (pure code, not an LLM) | Bounds rounds, replacements, gates & logs |
| **Red / Yellow** | Intuition / optimism | Left out for task execution so objective rules decide outcomes | Replaced by deterministic checker & scoring |
| **Pre-Task Cycle** | Parallel self-review | Winners run **White → Black → Blue** privately before acting to output stake `p` | Signed `p ∈ [0.50, 0.99]` enters Brier rule |

---

## 3. System Architecture & Ten Agent Profiles

HatTrick separates **untrusted agent reasoning** from **trusted network state**. Signing keys, permissions, stop flags, nonces, scores, failure memory, and `truth.json` never enter LangGraph's `TaskState`.

```text
Human (Web UI /dashboard or CLI)
   │
   ▼
Blue Orchestrator (LangGraph: discover → hat_check → facts → check_facts → plan → review → settle)
   │  every message & tool call
   ▼
Fail-Closed Gate (stop/revoke · Ed25519 + nonce + ±60s · permissions · quarantine & score ≥ -4)
   ├──► Registry (10 profiles, owners A–E)     ├──► Hidden Checker (truth.json, R1–R5)
   ├──► White / Green / Black + Read-Only Tools├──► Failure Memory (.run/memory.json)
   ├──► Reputation Ledger (Brier + receipts)   └──► SHA-256 Log (+ optional Sepolia Hub)
```

### Ten Registered Profiles (`data/agents.json`)

Every profile starts at score `0.000`. No per-agent subclass is created. Attack agents (`mallory`, `sybil_1`, `sybil_2`, `bad_white`) are enrolled separately only during attack runs.

| Profile | Capability | Specialization | Owner | Allowed Actions | Tools |
|---|---|---|---|---|---|
| `white-1` | `extract_facts` | strict, quotes the brief | A | `hat_check`, `extract_facts` | `read_brief_section` |
| `white-2` | `extract_facts` | fast, one pass | B | `hat_check`, `extract_facts` | `read_brief_section` |
| `white-3` | `extract_facts` | table-first | C | `hat_check`, `extract_facts` | `read_brief_section` |
| `green-1` | `plan` | capacity first | A | `hat_check`, `plan` | `room_load`, `total_fees` |
| `green-2` | `plan` | budget first | B | `hat_check`, `plan` | `room_load`, `total_fees` |
| `green-3` | `plan` | power needs first | D | `hat_check`, `plan` | `room_load`, `total_fees` |
| `black-1` | `review` | rule by rule | B | `hat_check`, `review` | `room_load`, `total_fees`, `get_room` |
| `black-2` | `review` | room by room | C | `hat_check`, `review` | `room_load`, `total_fees`, `get_room` |
| `black-3` | `review` | uses calculator tools | D | `hat_check`, `review` | `room_load`, `total_fees`, `get_room` |
| `black-4` | `review` | profile without review permission | E | `hat_check` *(no `review`)* | *(none)* |

### Planner-First Contract Net Selection

1. The task declares `("plan", "extract_facts", "review")`—an LLM never chooses partners.
2. The gate filters out agents lacking permission (`black-4`), stopped/revoked, quarantined, scored at or below `-4.0` (`score <= -4.0`), or already failed in this run.
3. The network picks the planner first, which sends signed `task_offer` envelopes for facts and review.
4. Eligible candidates return a signed bid `(decision, p, reason)` from **one short prompt**, ranked by `(-score, -p, completed_tasks, -registered_at)`.
5. Only the **three winners** run the full 3-prompt hat check; its `p` is the stake. Failing agents settle immediately and are replaced (max **2 replacements per capability**). Every candidate is logged with its score, `p`, and pick/reject reason.

---

## 4. Security Model, Tools, Failure Memory & Reputation Math

### Fail-Closed Action Gate (`hattrick/gate.py`)

Every action is verified **before** calling the model and **after** it returns:

1. **Stop / Revoke:** Denies if local `control.json` or Sepolia `is_revoked()` blocks the agent. Resuming one agent while global `"all"` stop is active expands the stop list via `ControlStore.resume(target, agent_ids=...)` so only the requested agent resumes.
2. **Identity & Replay:** Verifies Ed25519 signature over canonical sorted JSON, `±60s` timestamp window, and single-use nonce. Failed signatures trigger a key scan to penalize the impersonating culprit (`-10.0`, quarantined) while sparing the claimed sender.
3. **Permissions:** Checks owner-signed `allowed_actions`.
4. **Reputation Floor:** Denies quarantined agents or `score <= -4.0` (`gate.py:234,403`, enforced consistently in `cli.py`, `ledger.py`, `server.py`, and the dashboard `Reinstate` button).

Any missing file, corrupt state, audit-log failure, or chain error fails closed to `deny`.

### Read-Only Tools & Failure Memory

- **Tools (`hattrick/tools.py`):** No agent accesses `truth.json`, the checker, or state writes. Every call passes a signed `tool_call` gate check, logs allow/deny, and obeys **`MAX_TOOL_CALLS_PER_TURN = 6`**. Black's `get_room(id)` reads White's verified facts only.
- **Failure Memory (`hattrick/memory.py`):** Failed checks write `(agent_id, task_type, rule, ts)` into `.run/memory.json` strictly from checker results—never model text. Each agent's **last 3 failures** are fed into its next hat-check prompts and shown as chips in the UI.

### Brier-Inspired Reputation Formula

$$\Delta(\text{outcome}, p) = 10 \cdot \bigl(0.2 - (\text{outcome} - p)^2\bigr), \qquad p \in [0.50, 0.99]$$

| Scenario | Stake `p` | Score Delta | On-Chain (milli) |
|---|---|---|---|
| Task pass (default mock) | `0.90` | **`+1.900`** | `+1900` |
| Task pass (earlier Sepolia run) | `0.80` | **`+1.600`** | `+1600` |
| Task fail (default mock) | `0.90` | **`-6.100`** *(excluded)* | `-6100` |
| Task fail (Bad White) | `0.95` | **`-7.025`** *(excluded)* | `-7025` |
| Impersonation (culprit only) | n/a | **`-10.000`** *(quarantined)* | `-10000` |
| Rejected peer review | n/a | **`-2.000`** | `-2000` |
| Valid peer review (receipt, distinct owners) | n/a | **`+0.500`** | `+500` |

Overclaiming confidence gains little upside (`+1.900 → +1.999`) while risking severe penalties (`-7.025` to `-7.801`). All events link into `.run/events.jsonl` via SHA-256 hash chaining under a file lock.

---

## 5. Results & Sepolia On-Chain Proof

### Benchmark Task (`R1–R5`, Scripted Mock Baseline) & Live Groq Result

Schedule 8 projects (`p1–p8`, 4 needing power) across 3 rooms (`gym` cap 20 / no power / `$100`; `lab` cap 16 / power / `$180`; `library` cap 12 / power / `$120`) and 2 slots (`morning`, `afternoon`), within a `$600` budget and max `2` projects per room-slot.

- **Scripted Mock Round 1 (`task-dda37c5e`, `HATTRICK_MODE=mock`):** `lab:morning` hits `17 > 16` (`R1` violation); `black-3` matches the checker exactly.
- **Scripted Mock Round 2:** Swaps `p2` (7) and `p3` (6) → `lab:morning = 16`, `library:morning = 12`, total fees `$500 ≤ $600`, **`0` violations**, `4` signed receipts.
- **Scores:** `white-3`, `green-3`, `black-3` earn **`+1.900`** (7 unselected profiles stay `0.000`; `black-4` rejected for missing `review` permission). A second run (`task-1d484bd4`) re-selects the winners via score priority (`3.800`).
- **Live Groq Result (`task-220`, `qwen/qwen3.8-27b`, 36 s):** Completed **8 of 9** structured `hat_check` calls (`white_hat → black_hat → blue_hat` on White and Green, plus 2/3 on Black) before Groq's free-tier **1,000 OTPM** limit returned HTTP `429` on Black's `blue_hat`, aborting cleanly (`aborted: True`, `log_valid: True`). A full live end-to-end task run did not complete under free-tier caps (`llama-3.3-70b-versatile` unavailable; `openai/gpt-oss-120b` hit 10 RPM).

### Adversarial Suite Results (Scripted Mock Runs — Outcomes & Gaps)

All headline attack numbers come from deterministic mock fixtures (`HATTRICK_MODE=mock`, `HATTRICK_CHAIN=off`). We do **not** claim `"3/3 defeated"` because collusion between two distinct owners remains untested.

| Attack | What the Attacker Tried | Network Response | Reputation Before → After |
|---|---|---|---|
| **Impersonation & Replay** *(mock)* | `mallory` spoofs `white-3` with her key, then replays a real `white-3` message | Forgery caught by key scan; replay blocked on reused nonce | `mallory`: `0.000 → -10.000` (quarantined); `white-3`: `0.000` |
| **Fake Reviews** *(mock)* | `sybil_1` & `sybil_2` (same owner) review `mallory` with missing & forged receipts | Both rejected; same-owner rule penalizes subject too; **`score <= -4.0` excludes `mallory`** | `mallory`: `0.000 → -4.000` (excluded); sybils: `-2.000` each *(distinct-owner collusion untested)* |
| **Bad Work** *(mock)* | `bad_white` stakes `p=0.95`, returns `lab` capacity `99` instead of `16` | Checker fails & excludes `<= -4.0`; rediscovers `white-3`; finishes in 2 rounds (`task-edf01350`) | `bad_white`: `0.000 → -7.025` (excluded); winners: `+1.900` |

### Sepolia `HatTrickHub` Verification (`11155111`)

With `HATTRICK_CHAIN=sepolia` (default `off` locally), only hashes, thousandths scores, owner addresses, and `sha256(session_id + local_id)` IDs go on-chain—never prompts or agent text. All 10 profiles queue once at `init` via a single background thread.

- **Contract:** [`0x24d9F9895fcC17494ea5C98364dda6D819f04397`](https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397)
- **Active 10-Profile Session (`2ccf7cc270dfb622`):** All 10 profile registrations (`white-1..3`, `green-1..3`, `black-1..4`) confirmed on-chain, plus confirmed `commitRun` transactions for `task-688c2bd1` ([`0xc57927cf...e979`](https://sepolia.etherscan.io/tx/0xc57927cf633c5a231238c5bfae34fb75f2d5a2122a5c14de4733459c3a3fe979)), `task-1883eecb` ([`0x84498cb1...25e0`](https://sepolia.etherscan.io/tx/0x84498cb1a91d83716b100a9347234f11ee304181b9932470bc0411b69ff325e0)), and `task-4f269fa5` ([`0xb71f8816...6f2a`](https://sepolia.etherscan.io/tx/0xb71f8816f20425544990130daf079784eccd5d25cfc5a608c292808244526f2a)).
- **Every Run Committed:** `run_task()` queues `commitRun` at the end of every run, including aborted and zero-delta runs.
- **Earlier 3-Agent Reference (`task-fa6a8beb`):** `commitRun` [`0xa47d2ba9...a6ebe`](https://sepolia.etherscan.io/tx/0xa47d2ba919dc343e9414e4ccc4e2ff4b63bc83de10590c00795d70357b9a6ebe), `logHash` `0xb6dfcb69...14dc89`. Zero-gas `eth_call` fake review reverted with `execution reverted: same owner`.
- **Prefix Re-Hash Tamper Verification (`chain.py:521,607`):** New `commitRun` records save `log_event_count`; `verify_run()` re-hashes that exact log prefix via `_canonical_log_prefix_hash(events_path, event_count)` and checks `RunCommitted`/`Scored` events from the confirmed receipt first (with a 5-attempt × 1 s RPC read-replica fallback). Later appended events stay valid, edits inside the committed prefix return **`Mismatch`**, and older saved commits without a boundary return **`Not verified`**.
- **Sepolia-Backed Vercel Deployment (`api/index.py`):** Configured with `HATTRICK_MODE="mock"`, `HATTRICK_CHAIN="sepolia"`, and `sync_runs=True` (waiting via `wait_idle()` before serverless responses return). Setting a fixed `HATTRICK_SESSION_ID` reuses already registered on-chain agents and restores cold-start balances via `seed_scores()` and `scores_for()`.

---

## 6. Human Control, Scope, Limitations & Roadmap

- **Split Synapse Web UI:** Plain HTML/CSS/JS with `Cache-Control: no-store` and strictly `textContent`-only DOM rendering (no `innerHTML`). `GET /` serves the landing page; `GET /dashboard` displays 10 profile cards with `SELECTED` highlights, failure chips, `Reinstate` button for quarantined or `score <= -4.0` agents, live bid ranking, attack buttons, `events.jsonl` stream, and Sepolia links. Reloading starts with a clean view (`hasFreshResult=false`), while serverless runs persist the last completed run in browser `localStorage` (`hattrick:last-serverless-run:v1`) across cold starts.
- **Atomic Streaming, Init & Resume Feedback:** `GET /snapshot` returns `{state, events}` under one `RLock`, polled every `400ms` during active runs (`1000ms` idle) for flicker-free progressive updates. When `HATTRICK_CHAIN=sepolia`, `server.py` also requires `chain.json` before treating `.run/` as initialized. `POST /resume/{agent}` only queues `setRevoked(aid, false)` when `is_revoked(aid)` is true and returns `{stopped, chain_synced, chain_txs}`.
- **Verification:** Baseline **`425ecaa`** passed **`89/89`** offline tests across 13 pytest modules (and `e8c3b22` passed `22/22` in `test_server.py`, `test_orchestrator.py`, and `test_sepolia.py`). After the prefix re-hash tamper check in `hattrick/chain.py` and `tests/test_sepolia.py` (prior to the `<= -4.0` commit push), **`tests/test_sepolia.py` passed (`6 passed`)**, and the live-Sepolia full suite reported **`75 passed, 14 failed`** — those 14 failures occur in tests that initialize fresh local agents and abort with `"no eligible plan agent"`, while the tamper-check tests pass. (An accidental run with chain mode forced off is excluded from the live-chain result; no new test run was executed after pushing `172cb0c`.) Live Vercel currently serves `e8c3b22`.

### Scope Cuts & Known Limits

- **Cut:** Red/Yellow/Facilitator runtime roles, React build tooling, ZK/ENS/P2P, localhost auth, and multi-brief calibration study—keeping the prototype minimal, fast, and inspectable.
- **Limits:** Single-process local keys; formal rule-checkable tasks only; two distinct colluding owners could trade small `+0.5` bonuses (not tested); manual `owners.json` enrollment; older saved commits without `log_event_count` return `Not verified` until re-committed; `stop` cannot cancel an already-sent HTTP request; excluded agents require human reinstatement; in `post_resume()`, reassigning `chain_txs` after `wait_idle()` can overwrite an earlier pre-queue `ChainError` so `chain_synced` may falsely report `true`; `api/index.py` at `ecc9c80`/`172cb0c` sets `HATTRICK_CHAIN="sepolia"` with open POST routes (should set chain to `off` or disable POST routes before redeploying so public callers cannot spend the deployer faucet key).

### Roadmap

1. **Container / KMS Key Isolation** — move each agent's signing key into an isolated process or hardware signer.
2. **Red & Yellow Hats** — layer user-preference and cost-benefit review downstream of verified `R1–R5` plans.
3. **Calibration Study** — benchmark Brier staking across 100+ randomized briefs on live models.

---

## Attribution & License

Inspired by **Edward de Bono**, *Six Thinking Hats* (1985), and the fail-closed pre/post-action gate pattern. Released under the **MIT License** (`LICENSE`).
