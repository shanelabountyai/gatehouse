"""Mutation check: weaken one safety check at a time and confirm the test suite notices.

Run from the repo root:  uv run python tools/mutation_check.py
Each line prints KILLED (some test failed, good) or SURVIVED (no test noticed, a gap). The source file is restored
after every mutation. This is a hand-picked list of the checks that matter most, not a full mutation-testing tool,
and it is not part of CI.
"""
import subprocess, sys, pathlib
REPO = pathlib.Path(__file__).resolve().parents[1]
root = REPO / "src" / "gatehouse"
M = [
 ("policy.py", 'return self._decision("deny", m.GH_NO_RULE,', 'return self._decision("allow", m.GH_NO_RULE,'),
 ("policy.py", 'if action.effect != tier:', 'if False:'),
 ("policy.py", 'if outcome == "allow" and tier == "irreversible":', 'if False:'),
 ("policy.py", 'rule = max(matched, key=lambda r: m.SEVERITY[r["decision"]])', 'rule = matched[0]'),
 ("policy.py", '''            except ConditionError as e:
                return self._decision("deny", m.GH_CONDITION_ERROR,
                                      f"Rule `{rule['id']}` could not be evaluated: {e}.")''', '''            except ConditionError as e:
                continue'''),
 ("engine.py", 'if norm_id(approver) == norm_id(req["requested_by"]):', 'if False:'),
 ("engine.py", 'if policy.is_agent(approver):', 'if False:'),
 ("engine.py", '''            if ts >= req["expires_at"]:
                self._expire(req, ts)
                return ApprovalResult''', '''            if ts > req["expires_at"]:
                self._expire(req, ts)
                return ApprovalResult'''),
 ("engine.py", 'if req is not None and state in ("held", "approved") and ts >= req["expires_at"]:', 'if False:'),
 ("engine.py", 'if action.hash != row["action_hash"]:', 'if False:'),
 ("engine.py", 'if state == "executing":', 'if False:'),
 ("engine.py", 'if state in TERMINAL_WITH_RESULT:', 'if False:'),
 ("engine.py", 'if state == "held":\n            return refuse("awaiting_approval"', 'if False:\n            return refuse("awaiting_approval"'),
 ("engine.py", 'if policy is None or policy.digest != row["policy_digest"]:', 'if False:'),
 ("engine.py", 'if existing is not None and existing["action_hash"] == action.hash:', 'if existing is not None:'),
 ("engine.py", ''' or req["consumed_at"] is not None \\''', ''' \\'''),
 ("audit.py", 'if last and ts < last["ts"]:', 'if False:'),
 ("replay.py", 'if expected.to_dict() != recorded:', 'if False:'),
 ("replay.py", 'and current and human(body.get("by"))', 'and current'),
 ("audit.py", 'if row["prev_hash"] != prev_hash:', 'if False:'),
 ("store.py", "BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;\nCREATE TRIGGER IF NOT EXISTS events_no_delete", "BEGIN SELECT 1; END;\nCREATE TRIGGER IF NOT EXISTS events_no_delete"),
]
survived = 0
for f, old, new in M:
    p = root / f; src = p.read_text()
    assert src.count(old) == 1, (f, old[:50], src.count(old))
    p.write_text(src.replace(old, new))
    try:
        r = subprocess.run(["uv","run","-q","pytest","-x","-q","-p","no:cacheprovider"], cwd=REPO, capture_output=True, text=True)
    finally:
        p.write_text(src)
    tail = [l for l in r.stdout.splitlines() if l.startswith("FAILED")][:1]
    ok = r.returncode != 0
    survived += not ok
    print("KILLED " if ok else "SURVIVED", f, "|", old[:60].replace("\n"," "), "|", tail[0][:110] if tail else "")
print("survived:", survived, "of", len(M))

sys.exit(1 if survived else 0)
