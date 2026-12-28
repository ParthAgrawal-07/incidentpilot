"""Command line: ``python -m incidentpilot api``, ``worker``, ``index`` or ``flags``."""

from __future__ import annotations

import argparse
import asyncio

from incidentpilot.domain.flags import Flag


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
    args = parser.parse_args(argv)
    if args.command == "flags" and args.name and not args.to:
        parser.error("say what to change it to: on, off or default")
    from incidentpilot.bootstrap import logs

    logs(args.command)
    if args.command == "api":
        import uvicorn

        uvicorn.run(
            "incidentpilot.bootstrap:create_api",
            factory=True,
            host=args.host,
            port=args.port,
            log_config=None,  # uvicorn's lines go through our handler too
            access_log=False,  # the API writes its own line per request, without addresses
        )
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
    from incidentpilot.bootstrap import run_worker

    asyncio.run(run_worker())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
