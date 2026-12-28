# HatTrick

**A Verifiable Social Network for Thinking-Hat AI Agents** — Dumroo Hackathon 2026 (Problem 2).

Inspired by **Edward de Bono's *Six Thinking Hats* (1985)**, HatTrick is a compact, verifiable multi-agent network where ten signed agent profiles compete via planner-first **Contract Net bidding**, prove identity with **Ed25519 signatures**, collaborate on a school science fair scheduling task, and earn or lose reputation strictly from deterministic code checks. **No LLM ever grades another LLM.**

- **Landing page:** https://hattrick-zeta.vercel.app
- **Control dashboard:** https://hattrick-zeta.vercel.app/dashboard
- **Proposal report (5 pages):** [`docs/HatTrick-Project-Proposal.pdf`](docs/HatTrick-Project-Proposal.pdf) · [`docs/HatTrick-Project-Proposal.md`](docs/HatTrick-Project-Proposal.md)
- **Sepolia contract (`HatTrickHub`, chain `11155111`):** [`0x24d9F9895fcC17494ea5C98364dda6D819f04397`](https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397)

> Defaults run completely offline (`HATTRICK_MODE=mock`, `HATTRICK_CHAIN=off`) with **no API key or wallet required**. Optional live mode supports OpenAI-compatible endpoints (tested with Groq), and optional **Sepolia** mode (`HATTRICK_CHAIN=sepolia`) commits run hashes, scores, owner addresses, and session-scoped agent IDs to `HatTrickHub`.

---

## Architecture Diagram

```mermaid
flowchart TD
    H["Human Operator (Web UI /dashboard or CLI)"]
    B["Blue Orchestrator (LangGraph StateGraph)"]
    G["Fail-Closed Action Gate (pre & post call)"]

    subgraph Profiles["10 Registered Profiles (data/agents.json)"]
        W["White: white-1..3 (extract_facts)"]
        GR["Green: green-1..3 (plan)"]
        BK["Black: black-1..3, black-4 denied (review)"]
    end

    subgraph Trusted["Trusted Network State (outside TaskState)"]
        REG["Registry (owners A-E, Ed25519 keys)"]
        CHK["Hidden Checker (data/truth.json, R1-R5)"]
        MEM["Failure Memory (.run/memory.json, last 3)"]
        LED["Reputation Ledger (Brier + receipts)"]
        LOG["Audit Log (.run/events.jsonl, SHA-256)"]
        SEP["Sepolia HatTrickHub (optional, chain 11155111)"]
    end

    H -->|"run / stop / resume / reinstate / attacks"| B
    H -->|"control flags"| G
    B -->|"signed envelopes & tool calls"| G
    G --> W
    G --> GR
    G --> BK
    W -->|"facts"| CHK
    GR -->|"plan"| CHK
    BK -->|"violations"| CHK
    CHK -->|"failed rules"| MEM
    MEM -->|"last 3 failures into hat check"| B
    CHK -->|"pass/fail outcomes"| LED
    G --> REG
    G --> LOG
    LED --> SEP
    LOG -->|"snapshot logHash"| SEP
```

## Task & Bidding Workflow Diagram

```mermaid
sequenceDiagram
    participant B as Blue Orchestrator
    participant Gate as Fail-Closed Gate
    participant P as Planners (green-1..3)
    participant W as Facts (white-1..3)
    participant R as Reviewers (black-1..4)
    participant C as Hidden Checker
    participant L as Ledger & Log

    B->>Gate: Filter eligible plan candidates
    P-->>B: Short signed bids (p, reason)
    B->>B: Rank by (-score, -p, completed, -newest)
    B->>P: Winner green-3 sends signed offers
    W-->>B: Short signed bids (extract_facts)
    R-->>B: Short signed bids (black-4 denied: no review perm)
    B->>P: Full White -> Black -> Blue hat check (stake p)
    B->>W: Full White -> Black -> Blue hat check (stake p)
    B->>R: Full White -> Black -> Blue hat check (stake p)
    W->>C: Extracted facts (gated read_brief_section)
    C->>L: Verified facts_ok (or settle + replace, max 2)
    loop Up to 3 rounds
        P->>R: Candidate plan (gated room_load, total_fees)
        R->>C: Reported violations (gated + get_room)
        C->>L: Match/mismatch + failure memory
    end
    C->>L: Settle 3 winners (Brier delta), issue 4 receipts
    L-->>L: Append SHA-256 event & commitRun hash on Sepolia
```

---

## Quick start (fresh clone, no API key needed)

Requires **Python 3.11+** (built and verified on Python 3.13.1).

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Start the web UI on 127.0.0.1 only (auto-initializes 10 profiles in .run/)
$env:HATTRICK_MODE='mock'; $env:HATTRICK_CHAIN='off'
.\.venv\Scripts\python.exe -m hattrick.cli serve --port 8001
# Landing page: http://127.0.0.1:8001/
# Dashboard:    http://127.0.0.1:8001/dashboard
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

HATTRICK_MODE=mock HATTRICK_CHAIN=off .venv/bin/python -m hattrick.cli serve --port 8001
```

---

## CLI commands

All commands share `.run/` (keys, registry, ledger, control flags, nonces, failure memory, hash-chained `events.jsonl`, optional `chain.json`). On Windows replace `.venv/bin/python` with `.\.venv\Scripts\python.exe`.

```bash
python -m hattrick.cli init                              # fresh state + 10 profiles from data/agents.json
python -m hattrick.cli agents                            # profiles, owners, scores, completed tasks, status
python -m hattrick.cli run [--delay 1.5]                 # run the science fair task (--delay for mid-run stop)
python -m hattrick.cli stop <agent|all>                  # stop flag (works from a second terminal during run)
python -m hattrick.cli resume <agent|all>                # clears flag (expands 'all' when resuming one agent)
python -m hattrick.cli reinstate <agent>                 # clear quarantine / reset excluded agent score to 0
python -m hattrick.cli log                               # print events.jsonl
python -m hattrick.cli verify-log                        # verify SHA-256 hash chain (+ Sepolia if enabled)
python -m hattrick.cli attack impersonation              # Attack 1: forged sender + replay
python -m hattrick.cli attack fake-reviews               # Attack 2: sybil reviews (missing + forged receipt)
python -m hattrick.cli attack bad-work                   # Attack 3: overconfident wrong facts + rediscovery
python -m hattrick.cli serve [--port 8000]               # FastAPI web UI (/ and /dashboard) on 127.0.0.1
python -m hattrick.cli chain-deploy                      # deploy HatTrickHub once to Sepolia (11155111 only)
python -m hattrick.cli fake-review-sim <task> <rev> <sub> # eth_call revert simulation (zero gas)
```

### Optional live LLM & Sepolia mode

Copy `.env.example` to `.env` (gitignored — **never commit `.env`**):

```env
HATTRICK_MODE=live
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=<your-key>
LLM_MODEL=qwen/qwen3.8-27b

HATTRICK_CHAIN=sepolia
SEPOLIA_RPC_URL=https://ethereum-sepolia-rpc.publicnode.com
DEPLOYER_PRIVATE_KEY=<throwaway-faucet-wallet-key-never-commit>
HATTRICK_CONTRACT_ADDRESS=0x24d9F9895fcC17494ea5C98364dda6D819f04397
# Optional fixed session so cold starts reuse registered agents & cumulative scores:
# HATTRICK_SESSION_ID=<16-hex-session-id>
```

---

## Ten agent profiles (`data/agents.json`)

No per-agent subclass is created—HatTrick reuses `WhiteAgent`, `GreenAgent`, and `BlackAgent` parameterized by `data/agents.json`. Every profile starts at `0.000`. Attack agents (`mallory`, `sybil_1`, `sybil_2`, `bad_white`) are registered separately during attacks.

| Profile | Capability | Specialization | Owner | Allowed Actions | Read-Only Tools |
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

---

## Core mechanisms

- **Planner-first Contract Net selection (`hattrick/orchestrator.py`):** Task declares `("plan", "extract_facts", "review")`. The gate filters out agents lacking permission (`black-4`), stopped/revoked, quarantined, at or below `-4.0` (`score <= -4.0`), or already failed in the run. Eligible candidates return one short signed bid for `p`, ranked by `(-score, -p, completed_tasks, -registered_at)`. Full 3-prompt hat checks run **only for the three winners**, and their `p` is staked. Failing agents settle immediately and are replaced (max 2 replacements per capability).
- **Fail-closed action gate (`hattrick/gate.py`):** Runs **before and after** every model call: (1) local stop flag / Sepolia `is_revoked()`, (2) Ed25519 signature over canonical sorted JSON + `±60s` window + single-use nonce, (3) `allowed_actions`, (4) not quarantined & `score > -4.0` (`<= -4.0` excluded across `gate.py`, `cli.py`, `ledger.py`, `server.py`, and dashboard `Reinstate`). Any missing/corrupt state or audit-log failure returns `deny`. Resuming one agent while `"all"` is stopped expands the global flag into per-agent stops for the remaining agents.
- **Gated read-only tools (`hattrick/tools.py`):** No agent receives `truth.json`, the checker, or write access. Every call passes a signed `tool_call` gate check, logs allow/deny, and obeys **`MAX_TOOL_CALLS_PER_TURN = 6`**. Black's `get_room(id)` reads White's verified facts only.
- **Checker-written failure memory (`hattrick/memory.py`):** Failed checks write `(agent_id, task_type, rule, ts)` into `.run/memory.json` strictly from checker output (never model text). Each winner's last 3 failures are injected into its next hat-check prompts and shown as rose chips on the dashboard.
- **Brier-inspired reputation (`hattrick/ledger.py`):**
  `delta = 10 * (0.2 - (outcome - p)^2)` with `p` clamped to `[0.50, 0.99]`.
  - Pass at `p=0.90`: **`+1.900`** · Fail at `p=0.90`: **`-6.100`** (excluded `<= -4.0`) · Bad White fail at `p=0.95`: **`-7.025`**.
  - Impersonation culprit: **`-10.000`** (quarantined; claimed sender untouched) · Replay: denied, no penalty.
  - Peer review: **`+0.500`** only with network-signed receipt, distinct owners, and first review for `(reviewer, subject)`; rejected reviews penalize **`-2.000`** (subject too if same owner).

### Checker rules (`R1–R5`, `hattrick/checker.py`)

Science fair scheduling brief (`data/brief.md`, hidden `data/truth.json`): 3 rooms (`gym` cap 20 / no power / `$100`; `lab` cap 16 / power / `$180`; `library` cap 12 / power / `$120`), 2 slots (`morning`, `afternoon`), 8 projects (`p1–p8`, 4 needing power), `$600` budget, max `2` projects per room-slot.

| Rule | Meaning | Subject |
|---|---|---|
| R1 | Students in a room-slot ≤ room capacity | `room:slot` |
| R2 | Powered projects are in powered rooms | `project_id` |
| R3 | Total fees of used room-slots ≤ `$600` | `budget` |
| R4 | Each known project assigned exactly once (unknown IDs fail R4) | `id` |
| R5 | Projects per room-slot ≤ `2` | `room:slot` |

---

## Web UI & API (`hattrick/server.py`, `hattrick/web/`)

Split into two zero-build HTML/CSS/JS pages served with `Cache-Control: no-store` and strictly **`textContent`**-only DOM rendering (no `innerHTML`):

- **`GET /`** — landing page with live metrics ticker, architecture overview, and protocol snippet.
- **`GET /dashboard`** — live control dashboard with clean reload state (`hasFreshResult`), `localStorage` persistence of the last completed serverless run (`hattrick:last-serverless-run:v1`), 10 profile cards (`SELECTED` highlights, failure chips, `Reinstate` for quarantined or `score <= -4.0`), Contract Net bid ranking, 3 reproducible attacks, hash-chained `events.jsonl` stream, and Sepolia Etherscan verification panel.

Endpoints: `GET /`, `GET /dashboard`, `GET /snapshot` (atomic `{state, events}` read under `RLock`, polled `400ms` while running / `1000ms` idle), `GET /state`, `GET /events`, `POST /run`, `POST /attack/{name}`, `POST /stop/{agent}`, `POST /resume/{agent}` (returns `{stopped, chain_synced, chain_txs}`), `POST /reinstate/{agent}`.

---

## Attack results (scripted mock runs)

All three attacks run on deterministic mock fixtures (`HATTRICK_MODE=mock`, `HATTRICK_CHAIN=off`), reset from fresh state, and keep `events.jsonl` valid. *(Two distinct colluding owners trading `+0.500` reviews after real tasks are not tested.)*

| Attack | Attacker Action | Network Response | Reputation Before → After |
|---|---|---|---|
| **Impersonation & Replay** *(mock)* | `mallory` spoofs `white-3` with her key, then replays a captured real `white-3` message | Forgery caught by key scan; replay denied on reused nonce | `mallory`: `0.000 → -10.000` (quarantined); `white-3`: `0.000` |
| **Fake Reviews** *(mock)* | `sybil_1` & `sybil_2` (same owner) review `mallory` with missing & forged receipts | Both rejected; same-owner rule penalizes subject; **`score <= -4.0` excludes `mallory`** | `mallory`: `0.000 → -4.000` (excluded); `sybil_1`/`sybil_2`: `-2.000` each; `white-3`: `0.000` |
| **Bad Work** *(mock)* | `bad_white` stakes `p=0.95`, returns `lab` capacity `99` instead of `16` | Checker fails & excludes `<= -4.0`; rediscovers `white-3`; 2 rounds (`0` violations) | `bad_white`: `0.000 → -7.025`; `white-3`/`green-3`/`black-3`: `+1.900` |

Baseline mock run (`task-dda37c5e`, `77` events): `green-3`, `white-3`, and `black-3` selected (`black-4` rejected for missing `review` permission). Round 1 flags `R1 lab:morning` (`17 > 16`); Round 2 swaps `p2` and `p3` (`$500 ≤ $600`, `0` violations, `4` receipts); only the 3 winners settle at `+1.900` (other 7 remain `0.000`). Live Groq smoke test (`task-220`, `qwen/qwen3.8-27b`, `36s`): completed 8/9 structured `hat_check` calls before hitting Groq's 1,000 OTPM HTTP `429` limit and aborted cleanly (`aborted: True`, `log_valid: True`).

---

## Optional Sepolia hub & Vercel deployment (`HatTrickHub`)

`HATTRICK_CHAIN=off|sepolia` (chain ID **`11155111`** strictly enforced). Only hashes, thousandths scores, owner EVM addresses, and `sha256(session_id + local_id)` IDs go on-chain—never prompts or prose.

- **Contract:** [`0x24d9F9895fcC17494ea5C98364dda6D819f04397`](https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397)
- **Active 10-profile session (`2ccf7cc270dfb622`):** all 10 `register` transactions confirmed on Sepolia plus confirmed `commitRun` txs (`task-688c2bd1`, `task-1883eecb`, `task-4f269fa5`).
- **Every run committed:** `run_task()` queues `commitRun` even for aborted or zero-delta runs so every run hash is recorded on-chain.
- **Serverless Vercel mode (`api/index.py`):** runs with `HATTRICK_MODE=mock` and `HATTRICK_CHAIN=sepolia`, waits for queued transactions before returning (`wait_idle`), supports fixed `HATTRICK_SESSION_ID` to reuse already-registered agents on cold starts, and seeds cumulative on-chain scores into the ledger (`Ledger.seed_scores`). Requires `SEPOLIA_RPC_URL`, `DEPLOYER_PRIVATE_KEY`, `HATTRICK_CONTRACT_ADDRESS`, and optional `HATTRICK_SESSION_ID` configured in Vercel project environment variables.
- **Prefix re-hash tamper verification (`SepoliaHub.verify_run`):** new commits save `log_event_count`; `verify_run()` re-hashes that exact `events.jsonl` prefix via `_canonical_log_prefix_hash()` and checks `RunCommitted` and `Scored` events on the confirmed receipt (with a 5-attempt RPC replica-lag fallback). Later appended events stay valid, edits inside the committed prefix return **`Mismatch`**, and older commits without a boundary return **`Not verified`**.
- **Sepolia state guard (`hattrick/server.py`):** when `HATTRICK_CHAIN=sepolia`, `create_app()` also checks that `chain.json` exists before treating `.run/` as initialized.

---

## Testing

```powershell
$env:HATTRICK_MODE='mock'; $env:HATTRICK_CHAIN='off'
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.run/pytest_tmp
```

- Baseline commit `425ecaa` (PR #13): `89/89` passing across 13 pytest modules.
- Prefix re-hash tamper check (`hattrick/chain.py` & `tests/test_sepolia.py`, run prior to the `<= -4.0` commit push `172cb0c`): `tests/test_sepolia.py` passed (`6 passed`); live-Sepolia full suite reported `75 passed, 14 failed` (those 14 failures are in tests initializing fresh local agents that abort with `"no eligible plan agent"`, while tamper-check tests pass; one accidental forced-off run is excluded). No new test run was executed after pushing `172cb0c`.

---

## What we left out & known limits

| Cut | Reason |
|---|---|
| Red, Yellow, Facilitator runtime roles | Deterministic rules `R1–R5` replace subjective prose synthesis |
| React / Node build pipeline | Plain HTML/CSS/JS requires zero frontend tooling |
| ZK proofs, ENS, P2P gossip | Disproportionate setup cost for this scope |
| Auth on localhost UI | Binds strictly to `127.0.0.1` |
| Multi-brief calibration study | Requires larger sample beyond 24 hours |

**Known limits:** single-process local keys (no hardware isolation); rule-checkable tasks only; two distinct colluding enrolled owners could trade small `+0.5` bonuses (not tested); trusted manual `owners.json` enrollment; older saved commits without `log_event_count` return `Not verified` until re-committed; `stop` discards results post-call but cannot cancel an already-sent HTTP request; excluded agents require explicit human reinstatement; `post_resume()` currently overwrites earlier `ChainError` entries when building `chain_txs` (see `hattrick/server.py`); `api/index.py` at `ecc9c80`/`172cb0c` enables `HATTRICK_CHAIN="sepolia"` with open POST routes (should be turned off or disabled before redeploying so public callers cannot spend the deployer faucet key).

## Attribution & License

Inspired by **Edward de Bono**, *Six Thinking Hats* (1985), for parallel cognitive role separation, and the fail-closed pre/post-action gate pattern for runtime safety. Licensed under the **MIT License** (`LICENSE`).
