"""Command line: ``python -m incidentpilot api``, ``worker`` or ``index``."""

from __future__ import annotations

import argparse
import asyncio
import logging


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
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "api":
        import uvicorn

        uvicorn.run(
            "incidentpilot.bootstrap:create_api", factory=True, host=args.host, port=args.port
        )
        return 0
    if args.command == "index":
        from incidentpilot.bootstrap import index_documents

        sections, incidents = asyncio.run(index_documents())
        print(f"indexed {sections} runbook sections and {incidents} resolved incidents")
        return 0
    from incidentpilot.bootstrap import run_worker

    asyncio.run(run_worker())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
