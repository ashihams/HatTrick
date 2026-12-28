# HatTrick

**Social Network for AI Agents** — Dumroo Hackathon 2026 (Problem 2).

HatTrick is a small, verifiable network where three thinking-hat AI agents (**White**, **Green**, and **Black**) discover each other, prove who they are with Ed25519 signatures, collaborate on a school science fair scheduling task, and gain or lose reputation strictly from deterministic rule checks run in code. No LLM grades another LLM, and LLM output never writes reputation or permissions directly.

> Runs completely offline in default **mock mode** (`HATTRICK_MODE=mock`, `HATTRICK_CHAIN=off`) with **no API key or wallet required**. Optional live mode supports OpenAI-compatible endpoints (tested with Groq), and optional **Sepolia** mode (`HATTRICK_CHAIN=sepolia`) commits hashes, scores, owner addresses, and session-scoped IDs to `HatTrickHub`.
>
> **Live public demo (Vercel, mock mode):**
> - Landing page: https://hattrick-zeta.vercel.app
> - Dashboard: https://hattrick-zeta.vercel.app/dashboard
> - Read-only Sepolia proof (`HatTrickHub`): https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397

---

## Quick start (fresh clone, no API key needed)

Requires **Python 3.11+** (built and verified on Python 3.13.1).

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1. Start the single-page Synapse web UI (127.0.0.1 only, auto-initializes .run/)
.\.venv\Scripts\python.exe -m hattrick.cli serve
# Open http://127.0.0.1:8000 (or pass --port 8001)
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

.venv/bin/python -m hattrick.cli serve
```

---

## CLI commands

All commands share `.run/` (keys, registry, ledger, control flags, nonces, hash-chained `events.jsonl`). On Windows replace `.venv/bin/python` with `.\.venv\Scripts\python.exe`.

```bash
python -m hattrick.cli init                         # fresh state + White, Green, Black under 3 distinct owners
python -m hattrick.cli agents                       # profiles, owners, scores, completed tasks, status
python -m hattrick.cli run [--delay 2]              # run the science fair task (use --delay to test mid-run stop)
python -m hattrick.cli stop <agent|all>             # works from a second terminal during `run`
python -m hattrick.cli resume <agent|all>           # clear stop flag
python -m hattrick.cli reinstate <agent>            # clear quarantine / reset excluded agent score to 0
python -m hattrick.cli log                          # print events.jsonl
python -m hattrick.cli verify-log                   # verify SHA-256 hash chain
python -m hattrick.cli attack impersonation         # Attack 1: forged sender + replay
python -m hattrick.cli attack fake-reviews          # Attack 2: sybil reviews (no receipt + forged receipt)
python -m hattrick.cli attack bad-work              # Attack 3: overconfident wrong facts + rediscovery
python -m hattrick.cli serve [--port 8000]          # FastAPI single-page web UI on 127.0.0.1 only
python -m hattrick.cli chain-deploy                 # deploy HatTrickHub once to Sepolia (11155111 only)
python -m hattrick.cli fake-review-sim <task> <rev> <sub>  # eth_call revert simulation (zero gas)
```

### Optional live LLM mode

Copy `.env.example` to `.env` (gitignored — **never commit `.env`**) and set your endpoint, model, and API key:

```env
HATTRICK_MODE=live
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=<your-key>
LLM_MODEL=qwen/qwen3.8-27b
```

Tests always run offline in `mock` mode regardless of local `.env`.

### Running the test suite

```powershell
.\.venv\Scripts\python.exe -m pytest -v --basetemp=.run/pytest_tmp
```

*(Note: `--basetemp=.run/pytest_tmp` avoids Windows ACL errors if `%TEMP%\pytest-of-<user>` is restricted.)*

---

## Architecture

```mermaid
flowchart TD
    H[Human: Web UI or CLI] --> G8
    O[Blue: LangGraph StateGraph] --> G8[Gate: stop, identity, permission, reputation]
    G8 --> G[Green: Plan]
    G -->|discover| REG[Registry]
    G8 --> W[White: Facts]
    G8 --> B[Black: Review]
    W -->|signed facts| G
    G -->|signed plan| B
    B -->|signed violations, max 3 rounds| G
    W --> C[Checker: R1-R5 + truth.json]
    B --> C
    G --> C
    C --> L[Reputation ledger]
    L --> REG
    G8 --> LOG[Hash-chained events.jsonl]
```

| Agent | Owner | Capability | Allowed actions | Passes when |
|---|---|---|---|---|
| **White** | `owner-alice` | `extract_facts` | `hat_check`, `extract_facts` | Extracted facts equal `data/truth.json` (order-independent) |
| **Green** | `owner-bob` | `plan` | `hat_check`, `plan` | Final plan has zero rule violations |
| **Black** | `owner-carol` | `review` | `hat_check`, `review` | Reported violation set equals checker's set in every round |

- **Blue** (`hattrick/orchestrator.py`) is a 7-node LangGraph `StateGraph` (`discover`, `hat_check`, `facts`, `check_facts`, `plan`, `review`, `settle`), not an LLM agent. Identity, permissions, and reputation never live in `TaskState`.
- **White, Green, and Black** (`hattrick/agents/`) are tool-less LangChain 1.7 `create_agent(..., tools=[], response_format=...)` agents returning validated Pydantic schemas. In mock mode they return `fixtures/` without creating a model.
- **Task data** (`data/brief.md`, `data/truth.json`): 3 rooms (`gym`, `lab`, `library`), 2 slots (`morning`, `afternoon`), 8 projects (`p1`–`p8`, 4 needing power), room fee per used room-slot, `$600` budget, max 2 projects per room-slot. Only `hattrick/checker.py` reads `truth.json`.
- **Local runtime files** (`.run/`): keys, `registry.json`, `ledger.json`, `control.json`, `nonces.json`, and SHA-256 hash-chained `events.jsonl` (with cross-process file locking on append). `init` writes owner public keys to `data/owners.json`.

### Checker rules

| Rule | Meaning | Subject |
|---|---|---|
| R1 | Students in a room-slot are within capacity | `room:slot` |
| R2 | Powered projects are in powered rooms | `project_id` |
| R3 | Total fees of used room-slots are within budget | `budget` |
| R4 | Each project is assigned exactly once (unknown IDs count as R4) | `id` |
| R5 | Projects per room-slot are within the maximum | `room:slot` |

### Fail-closed action gate (`hattrick/gate.py`)

Before every agent action, and again after each model call returns:

1. Stop flag for this agent or `all` is not set.
2. Signature (Ed25519 over canonical sorted JSON without spaces), sender, nonce (replay check), and timestamp (±60 s window) are valid.
3. Action is in `allowed_actions`.
4. Agent is not quarantined and score is at least `-4`.

Any error, missing/corrupt state file, or audit-log failure returns `deny`. Every allow and deny is logged with a reason.

### Discovery (`hattrick/registry.py`)

Filter by capability, then gate eligibility (stop, permission, quarantine, score >= `-4`). Sort by **score** (high first), **completed tasks** (few first), then **registration time** (newest first). Candidates and the winner reason are logged.

---

## Trust & bonus: pre-task hat check

Reputation starts at `0.0` and is written only by network code:

- **Task settlement (Brier-like stake):**
  `delta = 10 * (0.2 - (outcome - p)^2)` with `p` clamped to `[0.5, 0.99]` and `outcome` in `{0, 1}`.
  - Honest `p=0.8`: pass `+1.6`, fail `-4.4` (excluded below `-4`).
  - Overconfident `p=0.95`: fail `-7.025` (excluded below `-4`).
- **Impersonation:** if a signature fails for the claimed sender, check all registered public keys; a matching culprit gets `-10` and is quarantined. The claimed sender is never penalized. Replayed nonces are rejected with no penalty.
- **Peer reviews & receipts:** network-signed receipts name `(task_id, reviewer, subject)`. A review adds `+0.5` only with a valid matching receipt, distinct owners, and first review for that `(reviewer, subject)` pair. Rejected reviews penalize the reviewer `-2`, and penalize the subject `-2` only if both share an owner (self-review penalized once).

**Bonus — pre-task hat check (`run_hat_check` in `hattrick/llm.py`):** before accepting work, each honest agent runs three short prompts — **White** (facts), **Black** (risks), **Blue** (calibrated pass probability `p`) — and signs `p` as its stake. Honest reporting maximizes expected score. *Idea origin:* Edward de Bono's Six Thinking Hats and Giorgi Kobaidze's NeuralHats, adapted into a pre-task self-check that produces a reputation stake.

---

## Web UI (`hattrick/server.py`, `hattrick/web/index.html`, `hattrick/web/dashboard.html`)

Split into two plain HTML/CSS/JS pages styled with the dark Synapse theme. All dynamic text is rendered strictly with `textContent` (no `innerHTML`), and responses include `Cache-Control: no-store`.

- **`GET /`** — landing page with live metrics ticker, architecture overview, and protocol snippet.
- **`GET /dashboard`** — live control dashboard with 10 profile cards (`SELECTED` highlights and checker-written failure chips), Contract Net bid ranking, 3 reproducible attacks, hash-chained event timeline, and Sepolia Etherscan verification.

Endpoints: `GET /`, `GET /dashboard`, `GET /snapshot` (atomic `{state, events}` read), `GET /state`, `GET /events`, `POST /run`, `POST /attack/{name}`, `POST /stop/{agent}`, `POST /resume/{agent}`, `POST /reinstate/{agent}`. Tasks/attacks run in a background thread locally (`409` on concurrent run) or synchronously on Vercel serverless (`sync_runs=true`).

---

## Attack results (actual local run)

All three attacks start from fresh state and keep `events.jsonl` hash-chain valid:

| Attack | What the bad agent tried | Network response | Reputation before → after |
|---|---|---|---|
| **Impersonation** | Mallory sends an envelope claiming `sender='white'` signed with her key, then replays a captured real White message | Forgery denied (`impersonation detected: signed by 'mallory' claiming 'white'`); replay denied (`replayed nonce`) | `mallory`: `0.000 → -10.000` (quarantined); `white`: `0.000 → 0.000` (replay: no penalty) |
| **Fake reviews** | `sybil_1` and `sybil_2` (same owner `owner-mallory`) submit reviews for `mallory` with no receipt and with a forged receipt | Denied (`missing task receipt` and `invalid or forged task receipt`) | `mallory`: `0.000 → -4.000`; `sybil_1`: `0.000 → -2.000`; `sybil_2`: `0.000 → -2.000`; `white`: `0.000 → 0.000` |
| **Bad work** | `bad_white` registers after honest agents so discovery picks it first, stakes `p=0.95`, returns `lab` capacity `99` instead of `16` | Checker fails `bad_white` immediately (excluded `< -4.0`); Green rediscovers `white`; task finishes in 2 rounds (`0` violations) | `bad_white`: `0.000 → -7.025`; `white`/`green`/`black`: `0.000 → +1.600` |

Baseline task run (`python -m hattrick.cli init && python -m hattrick.cli run`):

```text
Task task-45698b13 completed in 2 round(s) | final violations: 0 | receipts: 4
  - white: outcome=1 p=0.8 delta=+1.600 score=1.600
  - green: outcome=1 p=0.8 delta=+1.600 score=1.600
  - black: outcome=1 p=0.8 delta=+1.600 score=1.600
Log OK (30 event(s) verified).
```

---

## Ten agent profiles & Contract Net upgrade

- **Ten agent profiles (`data/agents.json`):** `white-1..3` (`extract_facts`, owners A/B/C), `green-1..3` (`plan`, owners A/B/D), `black-1..3` (`review`, owners B/C/D), and `black-4` (`review` cap without `review` permission, owner E). All start at `0.0`. Bad attack agents (`mallory`, `sybil_1`, `sybil_2`, `bad_white`) are registered separately during attacks.
- **Planner-first Contract Net bidding & read-only tools:** Network picks the planner first, then the planner broadcasts signed offers for facts and review. Eligible candidates submit one short signed bid for `p`; full 3-prompt hat checks run only for the three winners, and their `p` is staked. Role-scoped read-only tools (`read_brief_section`, `room_load`, `total_fees`, `get_room`) are gated and capped at 6 calls per turn. Checker-written failure memory (`.run/memory.json`) feeds the last 3 failures back into hat-check prompts and displays them on each profile card.

---

## Optional Sepolia on-chain hub (`HatTrickHub`)

`HATTRICK_CHAIN=off|sepolia` (default `off`). All attacks always run with the chain off. Only hashes, thousandths scores, owner EVM addresses, and `sha256(session_id + local_id)` IDs go on-chain — no prompts, agent text, or run records. Chain ID **`11155111`** (Sepolia) is strictly enforced.

- **Contract (`HatTrickHub`):** [`0x24d9F9895fcC17494ea5C98364dda6D819f04397`](https://sepolia.etherscan.io/address/0x24d9F9895fcC17494ea5C98364dda6D819f04397)
- **Deploy tx:** [`0xda7f235c...146048`](https://sepolia.etherscan.io/tx/0xda7f235c1dd97602127ae2541d3273b3b52e7e222ac5728f6614de13be146048)
- **Verified live run (`task-fa6a8beb`, session `767bd00da34fc74f`):**
  - `register white`: [`0x8e83a182...d8e8d6`](https://sepolia.etherscan.io/tx/0x8e83a182b6e3daff582b95c0ce5fa2432b372aa55564b9093f359c303fd8e8d6)
  - `register green`: [`0x820f0138...8f33e`](https://sepolia.etherscan.io/tx/0x820f0138cb3a824186eebf7ec7341d1c142422e096aa44221fd8407c59f8f33e)
  - `register black`: [`0x91fef740...7d6b5`](https://sepolia.etherscan.io/tx/0x91fef740c20688c38198bfc0b66d442084cf953af3d33e05b4568bf5bb57d6b5)
  - `commitRun`: [`0xa47d2ba9...a6ebe`](https://sepolia.etherscan.io/tx/0xa47d2ba919dc343e9414e4ccc4e2ff4b63bc83de10590c00795d70357b9a6ebe)
  - **Verify:** Immutable `runHash` (`0xb6dfcb69...14dc89`) + `participated` receipts checked live via public Sepolia RPC alongside cumulative on-chain `scoreOf` (because later runs legally raise or lower cumulative scores). Edited local log: **`Mismatch`** → restored: **`Match`**.
  - **Fake review `eth_call`:** reverted with `execution reverted: same owner` (zero gas)

```env
HATTRICK_CHAIN=sepolia
SEPOLIA_RPC_URL=https://ethereum-sepolia-rpc.publicnode.com
DEPLOYER_PRIVATE_KEY=<throwaway-faucet-wallet-key-never-commit>
HATTRICK_CONTRACT_ADDRESS=0x24d9F9895fcC17494ea5C98364dda6D819f04397
```

---

## What we left out and why

| Cut | Reason |
|---|---|
| Red, Yellow, Facilitator, extra honest agents | Three agents prove discovery, teamwork, and review cleanly |
| React / Node build, PDF report | Plain single-file HTML/CSS/JS avoids build tooling for judges |
| Blockchain, ZK, ENS, P2P | Heavy setup cost with no extra trust value for this scope |
| Cloud deploy / Dynatrace | Judges would need accounts and network access |
| Calibration study | 24 hours is too short for a statistically meaningful sample |

## Known limits

- All agents run in one process, so their private keys are not OS-isolated from each other.
- Deterministic checking works only for tasks with formal rules and ground truth.
- Two colluding enrolled owners who complete real tasks together can trade small `+0.5` review bonuses.
- Owner enrolment (`owners.json`) is trusted and manual.
- Someone with local file access can rewrite the entire `events.jsonl` hash chain from scratch.
- The web UI has no authentication and binds to `127.0.0.1` only.
- `stop` discards an in-flight model result on the post-call gate check, but cannot cancel an already-sent HTTP call.
- An excluded or quarantined agent returns only when a human explicitly reinstates it.

---

## Short demo script (~3 minutes)

1. Open `http://127.0.0.1:8000` and show the White, Green, and Black profiles under three distinct owners.
2. Click **Run Task** — watch discovery, hat check, round 1 (`R1` on `lab:morning` caught by Black), round 2 fixed (`0` violations), and `events.jsonl` chain valid.
3. Click **Run Task** with delay `1.5`, click **Stop** on `white` mid-run to show abort, then **Resume**.
4. Run **Impersonation**, **Fake Reviews**, and **Bad Work** and point out reputation changes after each.
5. State two honest limits (single-process keys, rule-checkable tasks only).

## AI log

| Stage | Used AI for | What it got wrong | What we changed or rejected |
|---|---|---|---|
| Milestone 1 | Unit tests & pytest run | Default `%TEMP%\pytest-of-ashih` hit Windows `WinError 5` ACL error | Ran pytest with `--basetemp=.run/pytest_tmp` |
| Milestone 2 | PR creation command | PowerShell double-quoted backticks broke `gh pr create --body` | Switched PR bodies to single-quoted here-strings `@' ... '@` |
| Milestone 3 | `test_r2_power_pass_and_fail` | Swapping `p4`(5) and `p8`(6) overflowed `library:morning` (13 > 12), triggering `R1` too | Swapped `p3`(6) and `p8`(6) so only `R2` fails |
| Milestone 6 | FastAPI background reset + test | `GET /state` called `init_network()` while background attack deleted `.run/`, causing `WinError 145`; mid-run stop test stopped White before `discover` | Added `init_lock` + transient snapshot while `running`; waited for `hat_check` before calling `/stop/white` |
| Milestone 7 | Live Groq integration | Assumed `llama-3.3-70b-versatile` existed; `openai/gpt-oss-120b` hit 10 RPM limit; `hat_check_node` did not catch `LLMError` | Queried `/models`, switched `.env.example` to `qwen/qwen3.8-27b`, caught `LLMError` in `hat_check_node`, added 429 retry wait (documented free-tier 1,000 OTPM cap) |
| Milestone 8 | Fresh-clone verification | Nested clone under `.run/` picked up parent `.env` via `find_dotenv()`; tight polling hit transient Windows `os.replace` `PermissionError` | Cloned outside repo root in `%TEMP%`, added bounded retry on `PermissionError` in `write_text_atomic()`, and asserted `last_error is None` in `_wait_idle()` |
| Sepolia hub | Live `register` EIP-55 checksum | Used stdlib NIST `hashlib.sha3_256` instead of Ethereum Keccak-256 for owner address checksumming | Switched `owner_evm_address()` to `eth_utils.to_checksum_address()` (zero gas wasted; all 4 Sepolia txs confirmed cleanly) |

## Prior work & attribution

- **Six Thinking Hats** (Edward de Bono) and **NeuralHats** (Giorgi Kobaidze, MIT) inspired the White/Green/Black role split and the pre-task hat-check concept. No NeuralHats code or prompt text was copied verbatim; all prompts in `prompts/` were written fresh for HatTrick.
- **SentinelDS** inspired the fresh pre/post-action fail-closed gate pattern.
- Project license: MIT (`LICENSE`).

