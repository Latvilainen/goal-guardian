"""Tests for fast_goal_closeout.py (scripts/fast_goal_closeout.py).

Every case drives the REAL closeout script as a subprocess, which in turn
drives the REAL wave_guardian.py — no mocks of the gate itself. Gates are
trivial and hermetic (`true` passes, `false` fails); the ledger is a small
tmp_path fixture mirroring the retention ledger shape (header + separator
row): subprocess-only, zero HTTP egress.
"""

import json
import re
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
CLOSEOUT = SCRIPTS / "fast_goal_closeout.py"

HASH_RE = re.compile(r"guardian=([0-9a-f]{64})")

LEDGER_FIXTURE = (
    "# Wave Retention Ledger\n"
    "\n"
    "| date | runId | suffix | engine | goals | agents | tok | dur_min "
    "| verdict | remediations | telemetry | notes |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


def unique_run_id():
    # Unique per test so a stray existing row can never satisfy the
    # duplicate guard.
    return f"demo-run-{uuid.uuid4().hex[:10]}"


def write_goal(tmp_path, goal):
    p = tmp_path / "goal.json"
    p.write_text(json.dumps(goal) if isinstance(goal, dict) else str(goal),
                 encoding="utf-8")
    return str(p)


def run_closeout(tmp_path, goal_args, cwd=None):
    return subprocess.run(
        [sys.executable, str(CLOSEOUT), *goal_args],
        capture_output=True, text=True, timeout=180,
        cwd=str(cwd or tmp_path),
    )


def ledger_rows(text):
    """Data rows of a fixture ledger (skip prose, header, separator)."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if not cells or not cells[0]:
            continue
        if set(cells[0]) <= {"-"} or cells[0].lower() == "date":
            continue
        rows.append(cells)
    return rows


def snapshot(path: Path):
    st = path.stat()
    return {"bytes": path.read_bytes(), "mtime_ns": st.st_mtime_ns}


def assert_untouched(path: Path, snap):
    st = path.stat()
    assert path.read_bytes() == snap["bytes"]
    assert st.st_mtime_ns == snap["mtime_ns"]


# ---------------------------------------------------------------------------
# pass path + duplicate guard
# ---------------------------------------------------------------------------

def test_pass_path_appends_row_once_then_duplicate_guard(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "run_id": run_id, "name": "single-shot-dogfood",
        "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")

    first = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert first.returncode == 0, first.stderr
    text = ledger.read_text(encoding="utf-8")
    rows = ledger_rows(text)
    assert len(rows) == 1  # appended exactly once
    assert run_id in rows[0][1]
    m = HASH_RE.search(ledger.read_text(encoding="utf-8"))
    assert m, "appended row must carry a real guardian verdict_hash"
    assert first.returncode == 0

    # Second run -> duplicate guard fires, no second row.
    second = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert second.returncode == 0, second.stderr
    assert "row already present, skipping append" in second.stdout
    assert len(ledger_rows(ledger.read_text(encoding="utf-8"))) == 1


def test_pass_row_carries_64_hex_hash_and_verdict_hash_line(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert proc.returncode == 0, proc.stderr
    assert "verdict_hash=" in proc.stdout
    row = ledger_rows(ledger.read_text(encoding="utf-8"))[0]
    m = HASH_RE.search(row[8])
    assert m and len(m.group(1)) == 64


def test_pass_path_without_ledger_prints_row_only(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    proc = run_closeout(tmp_path, ["--goal", goal, "--run-id", run_id])
    assert proc.returncode == 0, proc.stderr
    assert f"| {run_id} |" in proc.stdout
    assert HASH_RE.search(proc.stdout), "row must carry the verdict_hash"
    # No stray ledger file appeared.
    assert not (tmp_path / "ledger.md").exists()


# ---------------------------------------------------------------------------
# synthesized-row shape (single-shot path)
# ---------------------------------------------------------------------------

def test_synthesized_row_shape(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "run_id": run_id, "name": "shape-probe", "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert proc.returncode == 0, proc.stderr
    cells = ledger_rows(ledger.read_text(encoding="utf-8"))[0]
    assert len(cells) == 12
    assert cells[0] == datetime.now().strftime("%m-%d")  # date cell = today
    assert cells[1] == run_id
    assert cells[2] == "shape-probe"
    assert cells[3] == "fast-lane"  # engine cell
    assert cells[4:8] == ["?"] * 4  # goals/agents/tok/dur stay ? — never invent
    m = re.fullmatch(r"pass guardian=([0-9a-f]{64})", cells[8])
    assert m, f"verdict cell shape: {cells[8]!r}"
    assert cells[9] == "—"
    assert cells[10] == "closeout via fast_goal_closeout"
    assert cells[11] == "fast-lane (never invent — ? cells stay ?)"


# ---------------------------------------------------------------------------
# fail path — NO ledger write, ESCALATE
# ---------------------------------------------------------------------------

def test_fail_path_no_ledger_write_escalate(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "false", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    snap = snapshot(ledger)

    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert proc.returncode == 1
    assert "FAST-LANE FAIL" in proc.stdout
    assert "ESCALATE:" in proc.stdout
    # The FAIL banner quotes the hash as `verdict_hash=<hash>` (the
    # `guardian=<hash>` cell form is the ledger row's, not the banner's).
    m = re.search(r"verdict_hash=([0-9a-f]{64})", proc.stdout)
    assert m, "FAIL banner quotes the verdict_hash"
    assert "false" in proc.stdout  # failed gate cmd echoed
    assert_untouched(ledger, snap)


def test_infra_guardian_exit2_write_nothing(tmp_path):
    # Entry without a string "cmd" passes this script's non-empty-list check
    # but is schema-invalid to the guardian -> guardian exit 2 (no verdict
    # JSON on stdout) -> FAST-LANE INFRA, zero writes.
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "cwd": str(tmp_path),
        "verifyCmds": [{"expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    snap = snapshot(ledger)

    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert proc.returncode == 2
    assert "FAST-LANE INFRA" in proc.stdout
    assert "ZERO code edits" in proc.stdout
    assert_untouched(ledger, snap)


# ---------------------------------------------------------------------------
# dry-run — echo, zero writes
# ---------------------------------------------------------------------------

def test_dry_run_echoes_guardian_command_zero_writes(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "run_id": run_id, "name": "dry", "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    snap = snapshot(ledger)

    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
        "--dry-run",
    ])
    assert proc.returncode == 0, proc.stderr
    assert "wave_guardian.py" in proc.stdout
    assert "--goals" in proc.stdout
    assert "DRY-RUN" in proc.stdout
    assert run_id in proc.stdout  # row shape echoed
    assert_untouched(ledger, snap)


def test_dry_run_creates_no_ledger_when_absent(tmp_path):
    run_id = unique_run_id()
    goal = write_goal(tmp_path, {
        "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    ledger = tmp_path / "absent-ledger.md"
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
        "--dry-run",
    ])
    assert proc.returncode == 0, proc.stderr
    assert not ledger.exists()


# ---------------------------------------------------------------------------
# goal-file errors — exit 2, clear stderr
# ---------------------------------------------------------------------------

def test_malformed_goal_json_exit2(tmp_path):
    goal = write_goal(tmp_path, "{not json")
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", unique_run_id(),
        "--ledger", str(tmp_path / "ledger.md"),
    ])
    assert proc.returncode == 2
    assert proc.stderr.strip()  # clear one-line error on stderr
    assert "invalid JSON" in proc.stderr


def test_missing_goal_file_exit2(tmp_path):
    proc = run_closeout(tmp_path, [
        "--goal", str(tmp_path / "nope.json"), "--run-id", unique_run_id(),
    ])
    assert proc.returncode == 2
    assert "unreadable goal file" in proc.stderr


def test_empty_verifycmds_exit2(tmp_path):
    goal = write_goal(tmp_path, {"verifyCmds": []})
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", unique_run_id(),
    ])
    assert proc.returncode == 2
    assert "verifyCmds" in proc.stderr
    assert "never mint a pass" in proc.stderr


# ---------------------------------------------------------------------------
# CLI surface + metadata handling
# ---------------------------------------------------------------------------

def test_help_shows_all_five_flags():
    proc = subprocess.run(
        [sys.executable, str(CLOSEOUT), "--help"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0
    for flag in ("--goal", "--run-id", "--ledger", "--timeout-s", "--dry-run"):
        assert flag in proc.stdout, flag


def test_run_id_mismatch_warns_and_uses_run_id_flag(tmp_path):
    goal = write_goal(tmp_path, {
        "run_id": "demo_from_goal_json", "name": "mismatch", "cwd": str(tmp_path),
        "verifyCmds": [{"cmd": "true", "expect": "exit_code:0"}],
    })
    run_id = unique_run_id()
    ledger = tmp_path / "ledger.md"
    ledger.write_text(LEDGER_FIXTURE, encoding="utf-8")
    proc = run_closeout(tmp_path, [
        "--goal", goal, "--run-id", run_id, "--ledger", str(ledger),
    ])
    assert proc.returncode == 0, proc.stderr
    assert "WARN" in proc.stderr and "demo_from_goal_json" in proc.stderr
    rows = ledger_rows(ledger.read_text(encoding="utf-8"))
    assert rows[0][1] == run_id  # --run-id wins, not the goal JSON's run_id
