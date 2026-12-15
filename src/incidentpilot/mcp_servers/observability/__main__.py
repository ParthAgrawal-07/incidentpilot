"""Run the Observability MCP server: ``python -m incidentpilot.mcp_servers.observability``.

stdio by default (an agent process starts it as a child); ``--http PORT`` serves Streamable HTTP.
"""

from __future__ import annotations

import argparse
import asyncio

import httpx

from incidentpilot.mcp_servers.observability.backends import ObservabilityBackends
from incidentpilot.mcp_servers.observability.server import build_server
from incidentpilot.mcp_servers.observability.settings import ObservabilitySettings


async def serve(http_port: int | None, host: str) -> None:
    settings = ObservabilitySettings()
    async with httpx.AsyncClient(timeout=settings.timeout_s) as http:
        backends = ObservabilityBackends.over(
            http, settings.prometheus_url, settings.loki_url, settings.alertmanager_url
        )
        server = build_server(backends, settings.limits)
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
