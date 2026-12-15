"""Run the Repo/Runbook MCP server: ``python -m incidentpilot.mcp_servers.repo_runbook``.

stdio by default (an agent process starts it as a child); ``--http PORT`` serves Streamable HTTP.
The repository root comes from INCIDENTPILOT_REPO_ROOT (default: the current directory).
"""

from __future__ import annotations

import argparse
import asyncio

from incidentpilot.mcp_servers.repo_runbook.server import from_settings
from incidentpilot.mcp_servers.repo_runbook.settings import RepoSettings


async def serve(http_port: int | None, host: str) -> None:
    server = from_settings(RepoSettings())
    if http_port is None:
        await server.run_stdio_async()
    else:
        await server.run_streamable_http_async(host=host, port=http_port)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http", type=int, metavar="PORT", help="serve Streamable HTTP")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    asyncio.run(serve(args.http, args.host))


if __name__ == "__main__":
    main()
