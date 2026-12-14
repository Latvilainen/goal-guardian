#!/usr/bin/env python3
"""fast_goal_closeout.py — one-shot closeout runner for single-shot goals.

Runs the independent verification guardian (wave_guardian.py, SUBPROCESS
only — never imported) against a goal file's verifyCmds, then emits the
ledger row. Single-shot goals leave no engine run history, so the row is
synthesized with every unknown cell left as `?` (never-invent law: goals /
agents / tokens / duration are never fabricated).

--goal JSON schema (machine-built by the dispatcher):
    {"run_id": "...",          // optional metadata; --run-id wins (warn on mismatch)
     "name": "...",            // ledger suffix cell; empty when absent
     "cwd": "/abs/path",       // guardian cwd; omitted -> guardian default
     "verifyCmds": [{"cmd": "<shell command>", "expect": "exit_code:N | substring"}]}

Exit classes (mirror wave_guardian.py):
    0  all gates passed -> row printed; with --ledger, duplicate-guard then
       ONE atomic append (open 'a', single write — never a read-modify-rewrite)
    1  >=1 gate failed -> FAST-LANE FAIL banner + failed gates + ESCALATE line;
       NO ledger write
    2  malformed/unreadable goal JSON, empty verifyCmds, guardian infra
       failure (incl. timeout/spawn error) or unparseable verdict ->
       FAST-LANE INFRA banner; NO ledger write (infra failure law: re-run
       the deterministic gates, ZERO code edits)

--dry-run: print the exact guardian command + the actions that would follow
(row shape with DRY-RUN placeholders), execute nothing, exit 0.

READ-ONLY invariant: the single ledger append is the ONLY disk write this
script performs (outside tests); the guardian's goals temp file is
unavoidable and lives in a TemporaryDirectory under /tmp. No git commands;
the guardian is resolved relative to this file and invoked via
sys.executable subprocess — never imported.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
GUARDIAN = SCRIPT_DIR / "wave_guardian.py"

ENGINE_CELL = "fast-lane"
ROW_TELEMETRY = "closeout via fast_goal_closeout"
ROW_NOTES = "fast-lane (never invent — ? cells stay ?)"
ESCALATE_LINE = (
    "ESCALATE: banked state → re-dispatch via the wave engine with "
    "RUN-STATE amendment (ALREADY ON DISK — verify-then-run, never re-author)"
)
INFRA_LINE = (
    "FAST-LANE INFRA — re-run deterministic gates, ZERO code edits "
    "(infra failure law)"
)
DEFAULT_TIMEOUT_S = 900


def _err(msg):
    print(f"ERROR: {msg}", file=sys.stderr)


def load_goal(path):
    """Parse + minimally validate the --goal JSON. Raises ValueError on any
    problem (deep verifyCmds-entry validation is the guardian's own law —
    a schema-invalid entry surfaces here as guardian exit 2 = infra)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            goal = json.load(fh)
    except OSError as exc:
        raise ValueError(f"unreadable goal file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in goal file {path}: {exc}") from exc
    if not isinstance(goal, dict):
        raise ValueError("goal JSON must be an object")
    cmds = goal.get("verifyCmds")
    if not isinstance(cmds, list) or not cmds:
        raise ValueError(
            'goal JSON must carry a non-empty "verifyCmds" list '
            "(empty gates never mint a pass)"
        )
    return goal


def build_goals_payload(goal, timeout_s):
    """The guardian --goals JSON: {"cwd"?, "timeout_s", "verifyCmds"}."""
    payload = {"timeout_s": timeout_s, "verifyCmds": goal["verifyCmds"]}
    cwd = goal.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        payload["cwd"] = cwd
    return payload


def run_guardian(goals_payload):
    """Write the goals JSON to a temp file (--goals takes a PATH, not inline
    JSON) and run the guardian as a subprocess. Returns (cmd, proc|None)."""
    cmd = None
    try:
        with tempfile.TemporaryDirectory(prefix="fast_goal_closeout_") as tmp:
            goals_path = os.path.join(tmp, "goals.json")
            with open(goals_path, "w", encoding="utf-8") as fh:
                json.dump(goals_payload, fh)
            cmd = [sys.executable, str(GUARDIAN), "--goals", goals_path]
            return cmd, subprocess.run(
                cmd, capture_output=True, text=True, timeout=goals_payload["timeout_s"] + 120
            )
    except subprocess.TimeoutExpired:
        return cmd, None  # the closeout itself hung -> infra
    except OSError:
        return cmd, None  # could not even spawn the guardian -> infra


def parse_verdict(stdout):
    """The guardian's single-line verdict JSON: the last stdout line starting
    with '{' that parses to a dict carrying verdict_hash. None otherwise."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not (line.startswith("{") and "verdict_hash" in line):
            continue
        try:
            verdict = json.loads(line)
        except ValueError:
            continue
        if isinstance(verdict, dict):
            return verdict
    return None


def synth_row(date_md, run_id, name, verdict_word, vhash):
    """The synthesized single-shot row — EXACT 12-cell ledger shape;
    goals/agents/tok/dur stay `?` (never invent)."""
    return (
        f"| {date_md} | {run_id} | {name} | {ENGINE_CELL} | ? | ? | ? | ? "
        f"| {verdict_word} guardian={vhash} | — | {ROW_TELEMETRY} | {ROW_NOTES} |"
    )


def failed_gate_lines(verdict):
    """One human line per gate that did not run-cleanly or match."""
    lines = []
    for r in verdict.get("results", []):
        if r.get("ok") and r.get("match"):
            continue
        bits = [
            f"FAIL cmd={r.get('cmd')!r}",
            f"expect={r.get('expect')!r}",
            f"ok={r.get('ok')}",
            f"match={r.get('match')}",
            f"exit_code={r.get('exit_code')}",
        ]
        if r.get("error"):
            bits.append(f"error={r.get('error')!r}")
        lines.append("  " + " ".join(bits))
    return lines


def dry_run(goal, run_id, goals_payload, args):
    name = str(goal.get("name") or "").replace("|", "/")
    print("DRY-RUN — would run:")
    print(f"  [sys.executable] {GUARDIAN} --goals <temp-dir>/goals.json")
    print(f"DRY-RUN — goals JSON payload: {json.dumps(goals_payload)}")
    print(
        f"DRY-RUN — would follow: run guardian -> parse single-line verdict "
        f"JSON -> row for run_id={run_id} (synthesized honest row) -> "
        f"duplicate guard -> "
        f"{'single append to ' + args.ledger if args.ledger else 'stdout only (no --ledger)'}"
    )
    print(
        "DRY-RUN — row shape: "
        + synth_row("MM-DD", run_id, name, "DRY-RUN", "DRY-RUN")
    )
    print("DRY-RUN — no subprocess executed, no files written.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Single-shot goal closeout: run the verification guardian "
        "and emit the ledger row (see module docstring)."
    )
    ap.add_argument("--goal", required=True, metavar="GOAL.json",
                    help="goal JSON file (schema in the module docstring)")
    ap.add_argument("--run-id", dest="run_id", required=True, metavar="RUN-ID",
                    help="run id for the ledger row / duplicate guard")
    ap.add_argument("--ledger", default=None, metavar="LEDGER.md",
                    help="ledger markdown to append the row to "
                         "(stdout only when omitted)")
    ap.add_argument("--timeout-s", dest="timeout_s", type=int,
                    default=DEFAULT_TIMEOUT_S, metavar="N",
                    help="per-gate timeout passed to the guardian "
                         "(default 900)")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="print what would run/happen; execute nothing")
    args = ap.parse_args(argv)

    try:
        goal = load_goal(args.goal)
    except ValueError as exc:
        _err(str(exc))
        return 2

    run_id = args.run_id
    goal_run = goal.get("run_id")
    if goal_run and goal_run != run_id:
        print(
            f"WARN: goal JSON run_id={goal_run!r} differs from --run-id "
            f"{run_id!r}; using --run-id",
            file=sys.stderr,
        )
    name = str(goal.get("name") or "").replace("|", "/")
    goals_payload = build_goals_payload(goal, args.timeout_s)

    if args.dry_run:
        return dry_run(goal, run_id, goals_payload, args)

    _cmd, proc = run_guardian(goals_payload)
    verdict = parse_verdict(proc.stdout) if proc is not None else None
    if verdict is None or proc.returncode not in (0, 1):
        # guardian exit 2 (schema-invalid goals / infra) or no parseable
        # verdict JSON on stdout — infrastructure failure either way.
        print(INFRA_LINE)
        if proc is not None and proc.stderr.strip():
            sys.stderr.write(proc.stderr)
        return 2
    vhash = str(verdict.get("verdict_hash") or "unavailable")

    if proc.returncode == 1:
        print(f"FAST-LANE FAIL — guardian verdict_hash={vhash}")
        for line in failed_gate_lines(verdict):
            print(line)
        print(ESCALATE_LINE)
        return 1

    # Guardian exit 0 — build the synthesized row, then the ONLY write path.
    row = synth_row(datetime.now().strftime("%m-%d"), run_id, name, "pass", vhash)

    if not args.ledger:
        print(row)
        print(f"verdict_hash={vhash}")
        return 0

    ledger_path = Path(args.ledger)
    if ledger_path.exists():
        try:
            existing = ledger_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            _err(f"unreadable ledger {args.ledger}: {exc}")
            return 2
        if run_id in existing:
            print("row already present, skipping append")
            print(f"verdict_hash={vhash}")
            return 0
    try:
        with open(args.ledger, "a", encoding="utf-8") as fh:
            fh.write(row + "\n")
    except OSError as exc:
        _err(f"ledger append failed {args.ledger}: {exc}")
        return 2
    print(row)
    print(f"verdict_hash={vhash}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
