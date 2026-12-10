import pytest

from counts import DEFAULT_MAX_COUNT, parse_count

DEFAULT = 300


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT),
        ("50", 50),
        ("5000", DEFAULT_MAX_COUNT),
        ("0", 1),
        # Bug prevented: a negative n sliced lines[5:] and returned the wrong lines.
        ("-5", 1),
        # Bug prevented: a non-number raised ValueError and returned an HTML 500.
        ("abc", None),
        ("", None),
    ],
)
def test_parse_count(raw: str | None, expected: int | None) -> None:
    assert parse_count(raw, DEFAULT) == expected
