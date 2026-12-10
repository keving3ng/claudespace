"""Parsing for the ?n= and ?max= query counts, kept free of flask so it is testable."""

DEFAULT_MAX_COUNT = 2000


def parse_count(
    raw: str | None, default: int, maximum: int = DEFAULT_MAX_COUNT
) -> int | None:
    """The count clamped to 1..maximum; `default` if absent; None if not a number."""
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return None
    return max(1, min(value, maximum))
