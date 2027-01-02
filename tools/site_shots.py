"""Take the site's product screenshots from its own pages, showing the recorded runs.

    cd web && npm run build && cd ..
    uv run --group gui --with pillow python tools/site_shots.py

Starts the built site against a stand-in API that has one signed-in person with the three
recorded runs, captures each picture for wide and narrow screens into ``web/public/shots`` and
writes their sizes to ``web/src/data/shots.json``.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

from playwright.sync_api import Browser, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
EXAMPLES = WEB / "src/data/examples"
SITE = "http://localhost:3218"
API_PORT = 3219

Size = dict[str, int]


def _read(name: str) -> Any:
    return json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def history() -> list[dict[str, Any]]:
    rows = []
    for example in _read("index"):
        run = _read(example["id"])["run"]
        rows.append(
            {
                "run_id": run["id"],
                "preset": example["id"],
                "title": example["title"],
                "started_at": run["created_at"],
                "status": run["status"],
                "finding": example["finding"],
                "seconds": run["usage"]["wall_s"],
            }
        )
    return sorted(rows, key=lambda row: str(row["started_at"]), reverse=True)


class StandIn(BaseHTTPRequestHandler):
    answers: ClassVar[dict[str, Any]] = {
        "/v1/account": {"email": "you@example.org"},
        "/v1/site": {"own_incidents": False, "free_first": False},
        "/v1/demo": {"current": None, "own_key": False, "error": None},
        "/v1/account/runs": history(),
        "/v1/account/devices": [
            {
                "id": "1",
                "name": "Chrome on Windows",
                "opened_at": "2026-12-20T09:00:00Z",
                "last_seen_at": "2026-12-28T09:00:00Z",
                "current": True,
            },
            {
                "id": "2",
                "name": "Safari on iPhone",
                "opened_at": "2026-12-21T09:00:00Z",
                "last_seen_at": "2026-12-27T18:30:00Z",
                "current": False,
            },
        ],
    }

    def do_GET(self) -> None:
        body = json.dumps(self.answers.get(self.path)).encode()
        self.send_response(200 if self.path in self.answers else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None: ...


class Camera:
    def __init__(self, browser: Browser) -> None:
        self.browser = browser
        self.sizes: dict[str, dict[str, Size]] = {}

    def open(self, path: str, width: int, *, signed_in: bool = False) -> Page:
        context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            device_scale_factor=2,
            locale="en-US",
            timezone_id="UTC",
            reduced_motion="reduce",
            # Sent as a header: a browser refuses a __Host- cookie from a site without HTTPS.
            extra_http_headers={"Cookie": "__Host-incidentpilot=x"} if signed_in else {},
        )
        page = context.new_page()
        page.goto(SITE + path)
        page.wait_for_load_state("networkidle")
        return page

    def take(self, page: Page, name: str, clip: tuple[float, float, float, float]) -> None:
        from PIL import Image  # type: ignore[import-not-found,unused-ignore]

        x, y, width, height = clip
        area = {"x": x, "y": y, "width": width, "height": height}
        png = page.screenshot(full_page=True, clip=area)  # type: ignore[arg-type]
        phone = name.endswith("-phone")
        target = 780 if phone else 1600
        size = (target, round(target * height / width))
        image = Image.open(io.BytesIO(png)).convert("RGB").resize(size)
        image.save(WEB / f"public/shots/{name}.webp", quality=86, method=6)
        sizes = self.sizes.setdefault(name.removesuffix("-phone"), {})
        sizes["phone" if phone else "wide"] = {"width": size[0], "height": size[1]}


def _box(page: Page, selector: str) -> tuple[float, float, float, float]:
    box = page.locator(selector).first.bounding_box()
    if box is None:
        raise LookupError(selector)
    return box["x"], box["y"] + page.evaluate("scrollY"), box["width"], box["height"]


def capture(camera: Camera) -> None:
    for width, suffix in ((1180, ""), (390, "-phone")):
        page = camera.open("/run?example=orders-time-out", width)
        last = "#incident" if suffix else ".story li:nth-child(4)"
        _, top, _, height = _box(page, last)
        camera.take(page, f"report{suffix}", (0, 0, width, top + height + (14 if suffix else 5)))

        page = camera.open("/history", width, signed_in=True)
        _, top, _, height = _box(page, ".runs")
        camera.take(page, f"history{suffix}", (0, 0, width, top + height + 30))

    for name, example, width, height, suffix in (
        ("evidence", "orders-time-out", 760, 372, ""),
        ("evidence", "orders-time-out", 390, 700, "-phone"),
        ("progress", "stock-is-slow", 600, 428, ""),
        ("progress", "stock-is-slow", 390, 700, "-phone"),
    ):
        page = camera.open(f"/run?example={example}", width)
        section = "#progress"
        if name == "evidence":
            section = "section:has(> .evidence-list)"
            first_two = ".evidence-list li:nth-child(-n+2)"
            page.locator(first_two).evaluate_all("items => items.forEach(i => i.remove())")
            page.click(".evidence-list li:first-child summary")
            page.mouse.move(2, 2)
        x, y, _, _ = _box(page, section)
        camera.take(page, f"{name}{suffix}", (x, y, width - x, height))


@contextmanager
def site_running() -> Iterator[None]:
    """The built site at ``SITE``, with the stand-in API behind it."""
    api = ThreadingHTTPServer(("127.0.0.1", API_PORT), StandIn)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    command = ["node", "node_modules/next/dist/bin/next", "start", "-p", SITE.rsplit(":", 1)[1]]
    environment = {**os.environ, "API_ORIGIN": f"http://127.0.0.1:{API_PORT}"}
    site = subprocess.Popen(  # noqa: S603 - a fixed command
        command, cwd=WEB, env=environment, stdout=subprocess.DEVNULL
    )
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(SITE, timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        yield
    finally:
        site.terminate()
        api.shutdown()


def main() -> None:
    with site_running(), sync_playwright() as playwright:
        camera = Camera(playwright.chromium.launch())
        capture(camera)
    text = json.dumps(camera.sizes, indent=2, sort_keys=True) + "\n"
    (WEB / "src/data/shots.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)


if __name__ == "__main__":
    main()
