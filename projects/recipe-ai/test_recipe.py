"""Pure-logic tests for recipe.py. File paths are redirected into tmp_path."""

from pathlib import Path

import pytest

import recipe

ENTRIES: list[recipe.HistoryEntry] = [
    {"recipe": "Miso Soup"},
    {"recipe": "Pasta"},
    {"recipe": "miso soup"},
]
LATEST_MISO_INDEX = 2
STAR_COUNT = 5


@pytest.fixture
def isolated_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(recipe, "PANTRY_FILE", tmp_path / "pantry.json")
    monkeypatch.setattr(recipe, "HISTORY_FILE", tmp_path / "history.json")
    return tmp_path


def test_find_entry_returns_most_recent_case_insensitive_match() -> None:
    assert recipe._find_entry(ENTRIES, "MISO SOUP") == LATEST_MISO_INDEX


def test_find_entry_returns_none_when_missing() -> None:
    assert recipe._find_entry(ENTRIES, "Tacos") is None


def test_pantry_round_trip_sorts_and_dedupes(isolated_files: Path) -> None:
    recipe.save_pantry(["rice", "egg", "rice"])
    assert recipe.load_pantry() == ["egg", "rice"]


def test_pantry_missing_or_corrupt_file_is_empty(isolated_files: Path) -> None:
    assert recipe.load_pantry() == []
    (isolated_files / "pantry.json").write_text("{not json")
    assert recipe.load_pantry() == []


def test_history_round_trip(isolated_files: Path) -> None:
    recipe.save_history([{"recipe": "Pasta"}])
    assert recipe.load_history() == [{"recipe": "Pasta"}]


def test_star_labels_cover_zero_to_five() -> None:
    assert len(recipe.STARS) == STAR_COUNT + 1
    assert recipe.STARS[STAR_COUNT] == "★" * STAR_COUNT
