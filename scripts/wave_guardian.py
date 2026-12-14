#!/usr/bin/env python3
"""wave_guardian.py — independent verification guardian for goal verifyCmds.

A run must never grade itself. This guardian executes a goals file's
verifyCmds against the current tree and emits a single-line verdict JSON
whose verdict_hash covers ONLY {"guardian_version", "results"}
(started/cwd excluded), so re-running identical gates on an identical tree
reproduces it. A run rollup must quote this hash verbatim; a rollup without
a matching guardian hash is UNTRUSTWORTHY — it was self-reported by the
engine that produced the work (the pass=false-with-empty-failedLenses class).

Goals JSON schema:
    {"cwd": "/optional/abs/path", "timeout_s": 300,
     "verifyCmds": [{"cmd": "<shell command>", "expect": "<substring | exit_code:N>"}]}
`expect` semantics: `exit_code:N` compares the command's exit code; any other
string is a SUBSTRING match against combined stdout+stderr. Missing "expect"
defaults to "exit_code:0".

Result fields: ok = the gate actually ran (no timeout / spawn error);
match = the expect was satisfied; pass = every result ok AND match.

Exit codes: 0 all gates pass · 1 >=1 gate failed (code failure) or a --verify
hash mismatch · 2 infra failure (timeout, spawn error, unreadable goals file,
invalid schema, unusable --out). A gate whose COMMAND runs but mismatches its
expect is a code failure (1); a gate that never got to run is infra (2).

Standalone: stdlib only, no external imports. Output goes to stdout/stderr;
the only file write is the optional --out verdict file.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

GUARDIAN_VERSION = 1
DEFAULT_TIMEOUT_S = 300


def _infra(msg):
    print(f"GUARDIAN-INFRA-ERROR: {msg}", file=sys.stderr)


def _expect_wellformed(expect):
    if not expect.startswith("exit_code:"):
        return True
    try:
        int(expect.split(":", 1)[1])
    except ValueError:
        return False
    return True


def load_goals(path):
    """Parse + validate the goals JSON. Raises ValueError on any schema problem."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise ValueError(f"unreadable goals file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in goals file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("goals JSON must be an object")
    raw_cmds = data.get("verifyCmds")
    if not isinstance(raw_cmds, list) or not raw_cmds:
        raise ValueError('goals JSON must carry a non-empty "verifyCmds" list')
    gates = []
    for idx, entry in enumerate(raw_cmds):
        if not isinstance(entry, dict) or not isinstance(entry.get("cmd"), str) or not entry["cmd"].strip():
            raise ValueError(f'verifyCmds[{idx}] must be an object with a non-empty string "cmd"')
        expect = entry.get("expect", "exit_code:0")
        if not isinstance(expect, str) or not _expect_wellformed(expect):
            raise ValueError(f'verifyCmds[{idx}] "expect" must be a string or "exit_code:<int>"')
        gates.append({"cmd": entry["cmd"], "expect": expect})
    timeout_s = data.get("timeout_s", DEFAULT_TIMEOUT_S)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
        raise ValueError('"timeout_s" must be a positive number')
    cwd = data.get("cwd") or os.getcwd()
    if not isinstance(cwd, str):
        raise ValueError('"cwd" must be a string path (or omit it)')
    return {"cwd": cwd, "timeout_s": timeout_s, "verifyCmds": gates}


def check_expect(expect, exit_code, combined):
    """`exit_code:N` compares the process exit code; otherwise substring match."""
    if expect.startswith("exit_code:"):
        return exit_code is not None and exit_code == int(expect.split(":", 1)[1])
    return expect in combined


def run_gates(cwd, timeout_s, gates):
    """Run each gate; stop at the first infra failure (later gates never ran)."""
    results, infra_error = [], None
    for idx, gate in enumerate(gates):
        rec = {"cmd": gate["cmd"], "expect": gate["expect"], "exit_code": None, "ok": False, "match": False}
        try:
            proc = subprocess.run(gate["cmd"], shell=True, cwd=cwd, capture_output=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            rec["error"] = f"timeout after {timeout_s}s"
            infra_error = f"gate {idx} timed out after {timeout_s}s: {gate['cmd']}"
            results.append(rec)
            break
        except OSError as exc:
            rec["error"] = f"spawn error: {exc}"
            infra_error = f"gate {idx} failed to spawn (cwd={cwd}): {exc}"
            results.append(rec)
            break
        combined = (proc.stdout or b"").decode("utf-8", errors="replace") + (proc.stderr or b"").decode(
            "utf-8", errors="replace")
        rec["exit_code"] = proc.returncode
        rec["ok"] = True
        rec["match"] = check_expect(gate["expect"], proc.returncode, combined)
        results.append(rec)
    return results, infra_error


def compute_verdict_hash(results):
    """sha256 over canonical JSON of {"guardian_version", "results"}; started/cwd excluded."""
    payload = {"guardian_version": GUARDIAN_VERSION, "results": results}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Independent verification guardian (see module docstring).")
    ap.add_argument("--goals", required=True, help="goals JSON file (schema in the module docstring)")
    ap.add_argument("--verify", metavar="CLAIMED_HASH", help="claimed verdict hash to compare against the recomputed one")
    ap.add_argument("--out", help="optional file to also write the verdict JSON (single line)")
    args = ap.parse_args(argv)

    try:
        goals = load_goals(args.goals)
    except ValueError as exc:
        _infra(str(exc))
        return 2

    cwd = os.path.realpath(goals["cwd"])
    started = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    results, infra_error = run_gates(cwd, goals["timeout_s"], goals["verifyCmds"])
    if infra_error:
        _infra(infra_error)
    gates_pass = not infra_error and all(r["ok"] and r["match"] for r in results)
    verdict = {
        "guardian_version": GUARDIAN_VERSION,
        "started": started,
        "cwd": cwd,
        "results": results,
        "pass": gates_pass,
        "verdict_hash": compute_verdict_hash(results),
    }
    line = json.dumps(verdict)
    print(line)
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as exc:
            _infra(f"could not write --out {args.out}: {exc}")
            return 2
    exit_code = 2 if infra_error else (0 if gates_pass else 1)
    if args.verify:
        claimed = args.verify.strip()
        if claimed.lower() == verdict["verdict_hash"]:
            print("GUARDIAN-VERDICT-HASH-OK")
        else:
            print(f"GUARDIAN-HASH-MISMATCH expected={verdict['verdict_hash']} claimed={claimed}")
            if exit_code == 0:
                exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
