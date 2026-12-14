"""Tests for the wave guardian (scripts/wave_guardian.py).

Every case drives the REAL script as a subprocess — no imports, no
network, no fixture files: goals JSONs are generated per-test in tmp dirs.
Test (d) sleeps ~1s (timeout_s: 1 vs a 5s sleep).
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

GUARDIAN = Path(__file__).resolve().parent.parent / "scripts" / "wave_guardian.py"

PASSING_GOALS = {
    "verifyCmds": [
        {"cmd": "echo guardian-ok", "expect": "guardian-ok"},
        {"cmd": "true", "expect": "exit_code:0"},
    ]
}


def run_guardian(goals, extra_args=()):
    with tempfile.TemporaryDirectory() as tmp:
        goals_path = Path(tmp) / "goals.json"
        goals_path.write_text(json.dumps(goals), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(GUARDIAN), "--goals", str(goals_path), *extra_args],
            capture_output=True, text=True, timeout=120, cwd=str(tmp),
        )


def parse_verdict(proc):
    return json.loads(proc.stdout.strip().splitlines()[0])


def test_passing_gates_exit0_and_stable_hash():
    first = run_guardian(PASSING_GOALS)
    assert first.returncode == 0, first.stderr
    verdict = parse_verdict(first)
    assert verdict["pass"] is True
    assert verdict["guardian_version"] == 1
    assert len(verdict["results"]) == 2
    assert all(r["ok"] and r["match"] for r in verdict["results"])
    # Same gates re-run -> identical verdict_hash (started/cwd excluded from it).
    second = run_guardian(PASSING_GOALS)
    assert second.returncode == 0
    assert parse_verdict(second)["verdict_hash"] == verdict["verdict_hash"]
    assert len(verdict["verdict_hash"]) == 64


def test_failing_substring_match_exit1():
    proc = run_guardian({"verifyCmds": [{"cmd": "echo hello-world", "expect": "goodbye"}]})
    assert proc.returncode == 1
    verdict = parse_verdict(proc)
    assert verdict["pass"] is False
    res = verdict["results"][0]
    assert res["ok"] is True and res["match"] is False and res["exit_code"] == 0


def test_exit_code_expect_mismatch_exit1():
    proc = run_guardian({"verifyCmds": [{"cmd": "exit 3", "expect": "exit_code:0"}]})
    assert proc.returncode == 1
    verdict = parse_verdict(proc)
    assert verdict["pass"] is False
    res = verdict["results"][0]
    assert res["exit_code"] == 3 and res["ok"] is True and res["match"] is False


def test_timeout_is_infra_failure_exit2():
    proc = run_guardian({"timeout_s": 1, "verifyCmds": [{"cmd": "sleep 5", "expect": "exit_code:0"}]})
    assert proc.returncode == 2
    verdict = parse_verdict(proc)
    assert verdict["pass"] is False
    res = verdict["results"][0]
    assert res["ok"] is False and res["match"] is False and res["exit_code"] is None
    assert "timeout" in res["error"]
    assert "GUARDIAN-INFRA-ERROR" in proc.stderr


def test_verify_detects_wrong_hash():
    vhash = parse_verdict(run_guardian(PASSING_GOALS))["verdict_hash"]
    ok_run = run_guardian(PASSING_GOALS, extra_args=("--verify", vhash))
    assert "GUARDIAN-VERDICT-HASH-OK" in ok_run.stdout
    assert ok_run.returncode == 0
    wrong = "0" * 64
    bad = run_guardian(PASSING_GOALS, extra_args=("--verify", wrong))
    assert f"GUARDIAN-HASH-MISMATCH expected={vhash} claimed={wrong}" in bad.stdout
    assert bad.returncode == 1
    assert parse_verdict(bad)["pass"] is True  # gates passed; only the claim mismatched


def test_missing_verifycmds_is_infra_exit2():
    proc = run_guardian({"timeout_s": 10})
    assert proc.returncode == 2
    assert "GUARDIAN-INFRA-ERROR" in proc.stderr
    assert "verifyCmds" in proc.stderr
    assert proc.stdout.strip() == ""  # no verdict JSON for a run that never happened
