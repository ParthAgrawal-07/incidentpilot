"""Pages of lists that are read newest first (ADR-0054)."""

from datetime import datetime
from typing import NamedTuple
from uuid import UUID


class Mark(NamedTuple):
    """Where a page ended. The next page holds what is older: an earlier time, or the same time
    and a smaller id. New entries at the top do not move it, as a page number would."""

    at: datetime
    id: UUID
