"""The single place allowed to sleep, so rate-limit waits are named and testable."""

import time


def wait(seconds: float) -> None:
    """Pause for a rate-limit courtesy delay. Negative delays are a caller bug."""
    if seconds < 0:
        raise ValueError(f"seconds must not be negative, got {seconds}")
    time.sleep(seconds)
