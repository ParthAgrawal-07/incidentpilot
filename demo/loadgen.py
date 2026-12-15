"""Steady traffic for the demo: python -m demo.loadgen --rps 5 --duration 600."""

from __future__ import annotations

import argparse
import asyncio
import random
import time
from collections import Counter

import httpx

ITEMS = ("widget", "gadget", "gizmo", "doohickey")


async def _one(client: httpx.AsyncClient, url: str, stats: Counter[str]) -> None:
    params: dict[str, str | int] = {"item": random.choice(ITEMS), "qty": random.randint(1, 3)}
    try:
        response = await client.get(f"{url}/checkout", params=params)
        stats[str(response.status_code)] += 1
    except httpx.HTTPError as exc:
        stats[type(exc).__name__] += 1


async def run(url: str, rps: float, duration_s: float, timeout_s: float = 5.0) -> Counter[str]:
    """Send about `rps` requests per second for `duration_s` seconds; return status counts."""
    stats: Counter[str] = Counter()
    interval = 1 / rps
    deadline = time.monotonic() + duration_s
    tasks: set[asyncio.Task[None]] = set()
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        while time.monotonic() < deadline:
            task = asyncio.create_task(_one(client, url, stats))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            await asyncio.sleep(interval)
        await asyncio.gather(*tasks)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--rps", type=float, default=5.0)
    parser.add_argument("--duration", type=float, default=60.0, help="seconds")
    args = parser.parse_args()
    stats = asyncio.run(run(args.url, args.rps, args.duration))
    print(dict(stats))


if __name__ == "__main__":
    main()
