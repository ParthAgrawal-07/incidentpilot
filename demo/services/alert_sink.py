"""Alert sink: records Alertmanager webhook payloads until IncidentPilot's API takes over.

Not a fault target. Used by the benchmark runner (IP-5) to capture what an alert looked like.
"""

from __future__ import annotations

import json
import os
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI

MAX_KEPT = 1000


def build(log_file: Path | None = None) -> FastAPI:
    app = FastAPI(title="alert-sink", docs_url=None, redoc_url=None)
    received: deque[dict[str, Any]] = deque(maxlen=MAX_KEPT)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "alert-sink"}

    @app.post("/alerts", status_code=202)
    async def receive(payload: dict[str, Any]) -> dict[str, int]:
        entry = {"received_at": datetime.now(UTC).isoformat(), "payload": payload}
        received.append(entry)
        if log_file is not None:
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        return {"stored": len(received)}

    @app.get("/alerts")
    async def list_alerts() -> list[dict[str, Any]]:
        return list(received)

    @app.delete("/alerts", status_code=204)
    async def clear() -> None:
        received.clear()

    return app


_file = os.getenv("ALERT_SINK_FILE")
app = build(Path(_file) if _file else None)
