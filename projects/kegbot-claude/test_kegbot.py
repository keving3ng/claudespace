"""Pure-logic tests for kegbot.py (weather parsing, age and badge formatting)."""

from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

import kegbot

LOCATION = "Toronto"
WEATHER: dict[str, object] = {
    "current_condition": [
        {
            "weatherDesc": [{"value": "Sunny"}],
            "temp_C": "21",
            "FeelsLikeC": "23",
            "humidity": "40",
            "windspeedKmph": "12",
            "winddir16Point": "NW",
        }
    ],
    "nearest_area": [
        {"areaName": [{"value": "Toronto"}], "country": [{"value": "Canada"}]}
    ],
}
THREE_DAYS = 3
FRESH_DAYS = 1
WEEK_DAYS = 7
MONTH_DAYS = 30
STALE_DAYS = 31


def test_parse_weather_formats_all_fields() -> None:
    text = kegbot.parse_weather(WEATHER, LOCATION)
    assert "Toronto, Canada" in text
    assert "21°C" in text and "feels like 23°C" in text
    assert "Sunny" in text
    assert "12 km/h NW" in text


def test_parse_weather_reports_malformed_data() -> None:
    assert kegbot.parse_weather({}, LOCATION).startswith("[weather]")


def test_weather_one_liner() -> None:
    assert (
        kegbot.weather_one_liner(WEATHER)
        == "Sunny, 21°C (feels like 23°C), wind 12 km/h"
    )
    assert kegbot.weather_one_liner({}) == "weather unavailable"


def test_age_str_buckets() -> None:
    now = datetime.now(timezone.utc)
    assert kegbot._age_str("") == "unknown"
    assert kegbot._age_str(now.isoformat()) == "just now"
    day_ago = (now - timedelta(days=1, hours=1)).isoformat()
    assert kegbot._age_str(day_ago) == "yesterday"
    three_days_ago = (now - timedelta(days=THREE_DAYS, hours=1)).isoformat()
    assert kegbot._age_str(three_days_ago) == "3 days ago"


def test_age_str_falls_back_to_date_prefix_on_garbage() -> None:
    assert kegbot._age_str("not-a-date-at-all") == "not-a-date"


def test_freshness_badge_thresholds() -> None:
    assert kegbot._freshness_badge(FRESH_DAYS) == "🟢"
    assert kegbot._freshness_badge(WEEK_DAYS) == "🟡"
    assert kegbot._freshness_badge(MONTH_DAYS) == "🟠"
    assert kegbot._freshness_badge(STALE_DAYS) == "🔴"


@given(st.text())
def test_age_str_never_raises_on_arbitrary_text(raw: str) -> None:
    assert isinstance(kegbot._age_str(raw), str)
