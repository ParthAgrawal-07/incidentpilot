"""``before`` and the ``Link`` header: how a caller asks for the next page (ADR-0054).

The body stays a plain list. When there is more, ``Link: <path?before=...>; rel="next"`` (RFC
8288) is the address of the next page, with the caller's other filters kept.
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Query, Request, Response

from incidentpilot.api.problems import ProblemError
from incidentpilot.domain.paging import Mark


def encode(mark: Mark) -> str:
    raw = f"{mark.at.isoformat()}|{mark.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(text: str) -> Mark:
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()
        at, _, ident = raw.partition("|")
        mark = Mark(datetime.fromisoformat(at), UUID(ident))
    except (ValueError, binascii.Error) as exc:
        raise ProblemError(
            422, "bad-page", "This is not the address of a page", "use the Link header's address"
        ) from exc
    if mark.at.tzinfo is None:
        raise ProblemError(422, "bad-page", "This is not the address of a page")
    return mark


def _before(
    before: Annotated[
        str | None, Query(max_length=200, description="From the previous page's Link header.")
    ] = None,
) -> Mark | None:
    return decode(before) if before else None


Before = Annotated[Mark | None, Depends(_before)]


def link_next(request: Request, response: Response, mark: Mark | None) -> None:
    """Tell the caller where the next page is, if there is one."""
    if mark is None:
        return
    url = request.url.include_query_params(before=encode(mark))
    response.headers["Link"] = f'<{url.path}?{url.query}>; rel="next"'
