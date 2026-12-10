"""Fresh-checkout test for ensure_local_files.sh."""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent / "ensure_local_files.sh"
LOCAL_FILES = ["PROGRESS.md", "JOURNAL.md", "INBOX.md", "SUGGESTIONS.md"]
CUSTOM_JOURNAL = "## Cycle 9\nkept\n"


def _run(workspace: Path) -> None:
    subprocess.run([str(SCRIPT), str(workspace)], check=True, capture_output=True)


def test_creates_all_missing_files(tmp_path: Path) -> None:
    _run(tmp_path)
    for name in LOCAL_FILES:
        assert (tmp_path / name).is_file()
    assert "**RUN_COUNT:** 0" in (tmp_path / "PROGRESS.md").read_text()


def test_never_overwrites_existing_files(tmp_path: Path) -> None:
    (tmp_path / "JOURNAL.md").write_text(CUSTOM_JOURNAL)
    _run(tmp_path)
    assert (tmp_path / "JOURNAL.md").read_text() == CUSTOM_JOURNAL
