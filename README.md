# goal-guardian

[![tests](https://github.com/Latvilainen/goal-guardian/actions/workflows/tests.yml/badge.svg)](https://github.com/Latvilainen/goal-guardian/actions/workflows/tests.yml)
[![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![license: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

Independent verification for goal-driven agent runs.

**A run that grades itself is a broken thermometer.**

Every dispatched goal carries machine-verifiable commands. This repo ships
the two pieces that close the loop honestly:

- **`scripts/wave_guardian.py`** — executes a goals file's `verifyCmds`
  against the current tree and emits a single-line verdict JSON with a
  reproducible `verdict_hash`.
- **`scripts/fast_goal_closeout.py`** — runs the guardian (as a subprocess,
  never imported), then appends one ledger row per run: pass, or nothing.

Both scripts are stdlib-only Python 3. No dependencies. No network. The
only disk writes are the optional verdict file and the single ledger append.

## The verdict flow

```mermaid
flowchart LR
    C[Contract<br/>verifyCmds]:::goal --> G{Guardian<br/>runs each gate}:::worker
    G -->|every gate ran<br/>and matched| P[exit 0<br/>pass + verdict_hash]:::ok
    G -->|a gate ran but<br/>mismatched its expect| F[exit 1<br/>code failure]:::fail
    G -->|timeout, spawn error,<br/>invalid schema| I[exit 2<br/>infra failure]:::infra
    P --> R[Ledger row<br/>one per run]:::board
    F --> E[Escalate:<br/>fix and re-run]:::neutral
    I --> Z[Re-run the gates<br/>zero code edits]:::neutral

    classDef goal fill:#4f46e5,stroke:#4338ca,color:#fff
    classDef worker fill:#2563eb,stroke:#1d4ed8,color:#fff
    classDef ok fill:#16a34a,stroke:#15803d,color:#fff
    classDef fail fill:#dc2626,stroke:#b91c1c,color:#fff
    classDef infra fill:#ea580c,stroke:#c2410c,color:#fff
    classDef board fill:#475569,stroke:#334155,color:#fff
    classDef neutral fill:#e2e8f0,stroke:#94a3b8,color:#0f172a

    linkStyle default stroke:#64748b,stroke-width:1.5px
    linkStyle 1 stroke:#16a34a,stroke-width:2px
    linkStyle 2 stroke:#dc2626,stroke-width:2px
    linkStyle 3 stroke:#ea580c,stroke-width:2px
```

## The cast

Three roles — and one rule: the run that did the work never grades it.

```mermaid
flowchart LR
    W["worker<br/>did the work<br/>summary = a claim"]:::neutral --> G["wave_guardian.py<br/>separate process<br/>runs the verifyCmds"]:::worker
    G -->|exit 0| P["verdict JSON<br/>pass + verdict_hash"]:::ok
    G -->|exit 1 or 2| X["no pass — FAIL / INFRA"]:::fail
    P --> O["fast_goal_closeout.py<br/>one ledger row"]:::board

    classDef worker fill:#2563eb,stroke:#1d4ed8,color:#fff
    classDef ok fill:#16a34a,stroke:#15803d,color:#fff
    classDef fail fill:#dc2626,stroke:#b91c1c,color:#fff
    classDef board fill:#475569,stroke:#334155,color:#fff
    classDef neutral fill:#e2e8f0,stroke:#94a3b8,color:#0f172a

    linkStyle default stroke:#64748b,stroke-width:1.5px
    linkStyle 1 stroke:#16a34a,stroke-width:2px
    linkStyle 2 stroke:#dc2626,stroke-width:2px
```

| Role | Where | What it may claim |
|---|---|---|
| the worker | elsewhere — the run that produced the work | nothing — its summary is a claim, not evidence |
| the guardian | `scripts/wave_guardian.py` | the verdict — a hash over the gate results |
| the closeout | `scripts/fast_goal_closeout.py` | one ledger row, or nothing (fail paths write nothing) |

## Why a separate guardian

A verifier that runs inside the same engine that produced the work is
self-reported. The failure mode is concrete: a rollup that says
`pass=false` with **zero failed gates listed**. That is not a pass and not
a fail — it is an untrustworthy grading event.

goal-guardian makes verification an independent step: a separate process,
a reproducible hash over the gate results, and a hash check that anyone can
re-run.

## Quickstart

```bash
# 1. Run the guardian on the example goals file.
python3 scripts/wave_guardian.py --goals examples/goals.example.json
# -> one line of verdict JSON with "pass": true and a 64-hex verdict_hash

# 2. Re-run it. Same gates on the same tree -> identical verdict_hash.
python3 scripts/wave_guardian.py --goals examples/goals.example.json

# 3. Quote the hash back to prove the run.
python3 scripts/wave_guardian.py --goals examples/goals.example.json \
  --verify <verdict_hash from step 1>
# -> GUARDIAN-VERDICT-HASH-OK
```

A gate that runs but mismatches its expectation exits `1`:

```bash
echo '{"verifyCmds": [{"cmd": "false", "expect": "exit_code:0"}]}' > /tmp/fail.json
python3 scripts/wave_guardian.py --goals /tmp/fail.json; echo "exit=$?"
# -> verdict line with "pass": false   exit=1
```

A gate that never got to run is infrastructure, not code — exit `2`:

```bash
echo '{"timeout_s": 1, "verifyCmds": [{"cmd": "sleep 5", "expect": "exit_code:0"}]}' > /tmp/slow.json
python3 scripts/wave_guardian.py --goals /tmp/slow.json; echo "exit=$?"
# -> GUARDIAN-INFRA-ERROR on stderr (timeout)   exit=2
```

## Goals JSON

```json
{
  "cwd": "/optional/abs/path",
  "timeout_s": 300,
  "verifyCmds": [
    {"cmd": "python3 -m pytest -q", "expect": "exit_code:0"},
    {"cmd": "echo build-ok", "expect": "build-ok"}
  ]
}
```

- `expect` = `exit_code:N` compares the command's exit code; any other
  string is a substring match against combined stdout+stderr. Missing
  `expect` defaults to `exit_code:0`.
- `cwd` defaults to the invoker's working directory. `timeout_s` defaults
  to 300 per gate.

Exit codes: `0` all gates pass · `1` a gate ran and failed its expect (or
a `--verify` hash mismatch) · `2` infrastructure (timeout, spawn error,
unreadable/invalid goals file).

The verdict is one JSON line on stdout:
`{"guardian_version": 1, "started": ..., "cwd": ..., "results": [...],
"pass": true, "verdict_hash": "<sha256>"}`.
`verdict_hash` covers only `{"guardian_version", "results"}` — timestamps
and paths are excluded, so identical gates on an identical tree reproduce
the hash.

## Use it in your harness

No framework to adopt: the guardian is stdlib Python 3.10+, zero
dependencies, no network. Anything that can run a shell command can call it
— Claude Code, a cron script, CI, your own runner.

```bash
python3 scripts/wave_guardian.py --goals goal.json
code=$?      # branch on this, not on the agent's summary
```

| exit | meaning | action |
|---|---|---|
| `0` | every gate ran and matched | accept — quote `verdict_hash` in the closeout |
| `1` | a gate ran and mismatched | code failure — fix and re-run |
| `2` | a gate could not run | infra failure — re-run the gates, zero code edits |

The gates are whatever you write — `pytest`, `grep`, `curl`, a build
command: anything with an exit code or an output string. The contract
format lives in [goal-contract](https://github.com/Latvilainen/goal-contract).

## One row per run

`fast_goal_closeout.py` wraps the guardian for single-shot goals and emits
a ledger row:

```bash
python3 scripts/fast_goal_closeout.py \
  --goal goal.json --run-id demo-run-001 --ledger ledger.md
```

```markdown
| date | runId | suffix | engine | goals | agents | tok | dur_min | verdict | remediations | telemetry | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 12-14 | demo-run-001 | example-closeout | fast-lane | ? | ? | ? | ? | pass guardian=<64-hex> | — | closeout via fast_goal_closeout | fast-lane (never invent — ? cells stay ?) |
```

Rules the runner enforces:

- **Unknown cells stay `?`.** A single-shot run has no engine telemetry for
  goals/agents/tokens/duration, so those cells are never fabricated.
- **Duplicate guard.** Re-running the same `--run-id` against the same
  ledger prints `row already present, skipping append` and writes nothing.
- **Single atomic append.** The ledger is opened in append mode and written
  once — never a read-modify-rewrite.
- **Fail paths write nothing.** Exit `1` (gate failure) prints a
  `FAST-LANE FAIL` banner with the failed gates and an escalation line;
  exit `2` (infra) prints `FAST-LANE INFRA`. Neither touches the ledger.
- **`--dry-run`** echoes the guardian command, the goals payload, and the
  row shape, then exits `0` without executing anything.

## Tests

```bash
pip install pytest
python3 -m pytest -q
# 19 passed
```

Every test drives the real scripts as subprocesses — the guardian grades
nothing that is mocked. CI runs the same suite on every push (badge above) —
the repo does not ask you to take its test count on faith.

---

**Part of the loop:** [goal-contract](https://github.com/Latvilainen/goal-contract) — the format the gates come from · [demo-ledger](https://github.com/Latvilainen/demo-ledger) — where each row lands · [delm](https://github.com/Latvilainen/delm) — the engine that runs the waves.

## License

Apache-2.0. See [LICENSE](LICENSE).
