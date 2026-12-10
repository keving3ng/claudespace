"""throttle.wait is the only sleeper; it must pass the delay through unchanged."""

import time

import pytest

import throttle

DELAY_SECONDS = 1.5


def test_wait_sleeps_for_the_requested_time(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    throttle.wait(DELAY_SECONDS)
    assert slept == [DELAY_SECONDS]


def test_wait_rejects_negative_delay() -> None:
    with pytest.raises(ValueError, match="negative"):
        throttle.wait(-1)
