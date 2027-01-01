"""Bounds for opaque event-id components accepted by the event log adapters."""

MAX_COMPONENT = 2**64 - 1


def unsigned_component(value: str) -> int | None:
    """Parse bounded ASCII decimal digits, rejecting anything Redis cannot accept."""
    # Bound the string before int() to avoid huge conversions and Unicode numeric lookalikes.
    if len(value) > 20 or not value.isascii() or not value.isdecimal():
        return None
    number = int(value)
    return number if number <= MAX_COMPONENT else None
