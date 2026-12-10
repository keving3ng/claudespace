"""Smoke tests for the dev-insights report paths with a stubbed GitHub client."""

from datetime import date, timedelta

import pytest

import insights

USERNAME = "someone"
TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
REPO_A = "someone/repo-a"
REPO_B = "someone/repo-b"
COMMITS_TODAY = 2
COMMITS_YESTERDAY = 1
COMMITS_REPO_B = 3
TOTAL_COMMITS = COMMITS_TODAY + COMMITS_YESTERDAY + COMMITS_REPO_B


def _push_event(day: date, repo: str, commits: int) -> dict[str, object]:
    return {
        "type": "PushEvent",
        "created_at": f"{day.isoformat()}T12:00:00Z",
        "repo": {"name": repo},
        "payload": {"commits": [{"sha": str(i)} for i in range(commits)]},
    }


EVENTS: list[dict[str, object]] = [
    _push_event(TODAY, REPO_A, COMMITS_TODAY),
    _push_event(YESTERDAY, REPO_A, COMMITS_YESTERDAY),
    _push_event(YESTERDAY, REPO_B, COMMITS_REPO_B),
    {"type": "WatchEvent", "created_at": f"{TODAY.isoformat()}T12:00:00Z"},
]


@pytest.fixture(autouse=True)
def stub_github(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_request(url: str) -> dict[str, object] | list[dict[str, object]] | None:
        if "/events" in url:
            return EVENTS if url.endswith("&page=1") else []
        return {"name": "Some One", "bio": "", "followers": 1, "public_repos": 2}

    monkeypatch.setattr(insights, "_github_request", fake_request)


def test_fetch_push_events_counts_commits_per_day() -> None:
    counts = insights.fetch_push_events(USERNAME, days=30)
    assert counts == {
        TODAY: COMMITS_TODAY,
        YESTERDAY: COMMITS_YESTERDAY + COMMITS_REPO_B,
    }


@pytest.mark.parametrize("command", ["heatmap", "streak", "summary", "repos"])
def test_every_report_command_runs(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    insights.COMMANDS[command](["--username", USERNAME])
    assert capsys.readouterr().out.strip()


def test_summary_reports_total_commits(capsys: pytest.CaptureFixture[str]) -> None:
    insights.cmd_summary(["--username", USERNAME])
    assert f"Total commits:   {TOTAL_COMMITS}" in capsys.readouterr().out
