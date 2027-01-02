"""Command line: ``python -m incidentpilot api``, ``worker``, ``index``, ``flags``, ``plan``,
``failed``, ``audit``."""

from __future__ import annotations

import argparse
import asyncio
from uuid import UUID

from incidentpilot.domain.flags import Flag
from incidentpilot.domain.memory import alert_of
from incidentpilot.domain.plans import Plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="incidentpilot")
    commands = parser.add_subparsers(dest="command", required=True)
    api = commands.add_parser("api", help="serve the HTTP API (OpenAPI docs at /docs)")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8800)
    commands.add_parser("worker", help="run queued investigations (needs Postgres and Redis)")
    commands.add_parser(
        "index", help="index runbooks and resolved incidents for hybrid search (needs Postgres)"
    )
    flags = commands.add_parser("flags", help="list the feature flags, or change one")
    flags.add_argument("name", nargs="?", choices=[flag.value for flag in Flag])
    flags.add_argument("to", nargs="?", choices=["on", "off", "default"])
    plan = commands.add_parser("plan", help="show the plan of an account, or change it")
    plan.add_argument("email")
    plan.add_argument("to", nargs="?", choices=[plan.value for plan in Plan])
    failed = commands.add_parser("failed", help="list the newest failed runs, or start one again")
    failed.add_argument("again", nargs="?", type=UUID, metavar="RUN_ID")
    commands.add_parser("audit", help="check that nobody changed the audit log")
    args = parser.parse_args(argv)
    if args.command == "flags" and args.name and not args.to:
        parser.error("say what to change it to: on, off or default")
    from incidentpilot.bootstrap import logs

    logs(args.command)
    if args.command == "api":
        from incidentpilot.api.server import serve
        from incidentpilot.bootstrap import create_api

        serve(create_api(), args.host, args.port)
        return 0
    if args.command == "index":
        from incidentpilot.bootstrap import index_documents

        sections, incidents = asyncio.run(index_documents())
        print(f"indexed {sections} runbook sections and {incidents} resolved incidents")
        return 0
    if args.command == "flags":
        from incidentpilot.bootstrap import feature_flags

        to = {"on": True, "off": False, "default": None}
        change = (Flag(args.name), to[args.to]) if args.name else None
        for flag, (on, changed) in asyncio.run(feature_flags(change)).items():
            print(f"{flag:<12} {'on' if on else 'off':<4} {'changed' if changed else 'default'}")
        return 0
    if args.command == "plan":
        from incidentpilot.bootstrap import account_plan

        found_plan = asyncio.run(account_plan(args.email, Plan(args.to) if args.to else None))
        if found_plan is None:
            parser.error("there is no account with this address")
        print(found_plan.value)
        return 0
    if args.command == "failed":
        from incidentpilot.bootstrap import failed_runs

        try:
            found = asyncio.run(failed_runs(args.again))
        except LookupError as exc:
            parser.error(str(exc))
        for run in found:
            alert = None if run.private else alert_of(run)
            about = f"{alert.name} on {alert.service}" if alert else "no alert"
            if run.private:
                about = "a private investigation"
            print(f"{run.id}  {run.created_at:%Y-%m-%d %H:%M}  {about}: {run.reason or run.status}")
        return 0
    if args.command == "audit":
        from incidentpilot.bootstrap import check_audit_log

        check = asyncio.run(check_audit_log())
        if check.broken_at is not None:
            print(f"event {check.broken_at} was changed or is missing; those before it are fine")
            return 1
        print(
            f"{check.last.number} events, none changed. The newest seal: {check.last.value or '-'}"
        )
        return 0
    from incidentpilot.bootstrap import run_worker

    asyncio.run(run_worker())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
