"""The command line. This is the only module that may read the wall clock: every engine call gets `now` from
here, either from `--now` or, when that is left out, from the system clock."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gatehouse import audit, fixtures
from gatehouse.engine import Gatehouse
from gatehouse.errors import GatehouseError
from gatehouse.executors import FakeExecutor
from gatehouse.replay import replay
from gatehouse.store import connect

EXIT_OK, EXIT_PROBLEMS, EXIT_REFUSED, EXIT_USAGE = 0, 1, 2, 64


def _now(args: argparse.Namespace) -> datetime:
    if args.now:
        when = datetime.fromisoformat(args.now)
        if when.tzinfo is None:
            raise SystemExit("--now needs a time zone, for example 2026-12-24T22:05:00-06:00")
        return when
    return datetime.now(UTC)


def _action_source(args: argparse.Namespace) -> Any:
    given = [x for x in (args.scenario, args.file, args.json) if x]
    if len(given) != 1:
        raise SystemExit("give exactly one of --scenario, --file or --json")
    if args.scenario:
        try:
            return fixtures.scenario(args.scenario)["action"]
        except KeyError:
            raise SystemExit(f"no scenario named {args.scenario}; see `gatehouse scenarios`") from None
    if args.file:
        return Path(args.file).read_text(encoding="utf-8")
    return args.json


def _executor(args: argparse.Namespace) -> FakeExecutor:
    return FakeExecutor(world_path=f"{args.db}.fakeworld.json")


def cmd_init(gate: Gatehouse, args: argparse.Namespace) -> int:
    body = json.loads(Path(args.policy).read_text(encoding="utf-8")) if args.policy else fixtures.demo_policy()
    policy = gate.load_policy(body, _now(args))
    print(f"policy {policy.version} loaded  digest {policy.digest[:12]}  "
          f"rules {len(policy.body['rules'])}  approvers {', '.join(policy.approvers)}")
    return EXIT_OK


def cmd_scenarios(gate: Gatehouse, args: argparse.Namespace) -> int:
    for s in fixtures.scenarios():
        a = s["action"]
        print(f"{s['name']:<34} {a['agent']:<20} {a['tool']}.{a['action']:<26} expect {s['expect']['outcome']}")
    return EXIT_OK


def cmd_propose(gate: Gatehouse, args: argparse.Namespace) -> int:
    p = gate.propose(_action_source(args), _now(args))
    d = p.decision
    print(f"decision  {d.outcome.upper()}  rule {d.rule_id}  policy {d.policy_version}")
    print(f"reason    {d.reason}")
    if p.action_id:
        print(f"action    {p.action_id}  state {p.state}" + ("  (already proposed; nothing new was decided)" if p.repeated else ""))
    if p.request_id:
        print(f"request   {p.request_id}  expires {p.expires_at}")
    return EXIT_OK


def cmd_queue(gate: Gatehouse, args: argparse.Namespace) -> int:
    rows = gate.pending()
    if not rows:
        print("no requests are waiting")
    for r in rows:
        print(f"{r['request_id']}  {r['requested_by']}  {r['tool']}.{r['action']}  ({r['effect']})  expires {r['expires_at']}")
        print(f"    why held: {r['reason']}  [{r['rule_id']}]")
        print(f"    payload:  {json.dumps(r['payload'], sort_keys=True)}")
    return EXIT_OK


def cmd_approve(gate: Gatehouse, args: argparse.Namespace) -> int:
    r = gate.approve(args.request, args.by, _now(args))
    print(("approved  " if r.ok else f"refused   {r.code}  ") + r.reason)
    return EXIT_OK if r.ok else EXIT_REFUSED


def cmd_deny(gate: Gatehouse, args: argparse.Namespace) -> int:
    r = gate.deny(args.request, args.by, _now(args), note=args.note)
    print(("denied    " if r.ok else f"refused   {r.code}  ") + r.reason)
    return EXIT_OK if r.ok else EXIT_REFUSED


def _print_execution(r: Any) -> int:
    print(f"{r.status:<12} {r.code}  tool called this time: {'yes' if r.executed else 'no'}")
    print(f"             {r.reason}")
    if r.result is not None:
        print(f"result       {json.dumps(r.result, sort_keys=True)}")
    return EXIT_OK if r.status in ("executed", "already_done", "reconciled") else EXIT_REFUSED


def cmd_execute(gate: Gatehouse, args: argparse.Namespace) -> int:
    return _print_execution(gate.execute(_action_source(args), _executor(args), _now(args)))


def cmd_reconcile(gate: Gatehouse, args: argparse.Namespace) -> int:
    return _print_execution(gate.reconcile(args.key, args.by, _executor(args), _now(args), args.stale_after))


def cmd_expire(gate: Gatehouse, args: argparse.Namespace) -> int:
    done = gate.expire_due(_now(args))
    print(f"expired {len(done)} request(s)" + (": " + ", ".join(done) if done else ""))
    return EXIT_OK


def cmd_log(gate: Gatehouse, args: argparse.Namespace) -> int:
    for row in audit.read_events(gate.conn):
        if args.action and row["action_id"] != args.action:
            continue
        body = json.loads(row["body"])
        if row["type"] == "policy.loaded":
            body = {"version": body["version"], "digest": body["digest"]}
        text = json.dumps(body, sort_keys=True)
        if not args.full and len(text) > 150:
            text = text[:147] + "..."
        print(f"{row['seq']:>4}  {row['ts']}  {row['type']:<20} {row['action_id'] or '-':<20} {text}")
    return EXIT_OK


def cmd_head(gate: Gatehouse, args: argparse.Namespace) -> int:
    seq, digest = audit.head(gate.conn)
    print(f"{seq} {digest}")
    return EXIT_OK


def cmd_replay(gate: Gatehouse, args: argparse.Namespace) -> int:
    report = replay(gate.conn, expect_head=args.expect_head)
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        return EXIT_OK if report.ok else EXIT_PROBLEMS
    print(f"events {report.events}  decisions rebuilt {report.decisions_checked}  "
          f"not re-derivable {report.decisions_not_rederivable}  actions {len(report.actions)}")
    print(f"head   {report.head_seq} {report.head_hash}")
    if report.ok:
        print("OK     the chain verifies and every decision rebuilt from the log matches what was recorded")
        return EXIT_OK
    print(f"FAILED {len(report.problems)} problem(s):")
    for p in report.problems:
        print(f"  - {p}")
    return EXIT_PROBLEMS


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gatehouse", description="A policy gate between AI agents and the tools they call. "
                                "Local demo only: the only executor is a fake.")
    p.add_argument("--db", default="gatehouse.sqlite", help="SQLite file (default: ./gatehouse.sqlite)")
    p.add_argument("--now", help="the time to act at, ISO 8601 with a zone; default: the system clock")
    sub = p.add_subparsers(dest="command", required=True)

    def action_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--scenario", help="a packaged synthetic scenario (see `gatehouse scenarios`)")
        sp.add_argument("--file", help="a JSON file holding one action")
        sp.add_argument("--json", help="one action as JSON text")

    sp = sub.add_parser("init", help="create the database and load a policy (default: the packaged demo policy)")
    sp.add_argument("--policy", help="a policy JSON file")
    sp.set_defaults(fn=cmd_init)
    sub.add_parser("scenarios", help="list the packaged synthetic scenarios").set_defaults(fn=cmd_scenarios)
    sp = sub.add_parser("propose", help="ask the gate to decide one action")
    action_args(sp)
    sp.set_defaults(fn=cmd_propose)
    sub.add_parser("queue", help="show requests waiting for a human").set_defaults(fn=cmd_queue)
    for name, fn, text in (("approve", cmd_approve, "approve a held request"), ("deny", cmd_deny, "deny a held request")):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("request")
        sp.add_argument("--as", dest="by", required=True, help="the named approver")
        if name == "deny":
            sp.add_argument("--note")
        sp.set_defaults(fn=fn)
    sp = sub.add_parser("execute", help="run a decided action through the fake executor; safe to repeat")
    action_args(sp)
    sp.set_defaults(fn=cmd_execute)
    sp = sub.add_parser("reconcile", help="close an action that was started and never finished, without re-running it")
    sp.add_argument("key", help="the idempotency key")
    sp.add_argument("--as", dest="by", required=True, help="the named approver")
    sp.add_argument("--stale-after", type=int, default=300, help="seconds since the start before reconciling is allowed")
    sp.set_defaults(fn=cmd_reconcile)
    sub.add_parser("expire", help="expire every request whose time has come").set_defaults(fn=cmd_expire)
    sp = sub.add_parser("log", help="print the audit log")
    sp.add_argument("--action", help="only this action id")
    sp.add_argument("--full", action="store_true", help="do not shorten event bodies")
    sp.set_defaults(fn=cmd_log)
    sub.add_parser("head", help="print the number and hash of the last event").set_defaults(fn=cmd_head)
    sp = sub.add_parser("replay", help="rebuild every decision from the log and verify the chain")
    sp.add_argument("--expect-head", help="fail unless the log ends with this hash")
    sp.add_argument("--json", dest="as_json", action="store_true")
    sp.set_defaults(fn=cmd_replay)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = connect(args.db)
    try:
        return args.fn(Gatehouse(conn), args)
    except GatehouseError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_USAGE
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
