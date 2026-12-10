"""Pure-logic tests for briefing.py. No network, no Claude calls."""

import briefing

REPO = "someone/repo"
NO_EVENTS_MESSAGE = "No recent GitHub activity found."
NOTHING_NOTABLE_MESSAGE = "Activity found but nothing notable to surface."
SHA_PREFIX_LENGTH = 7
SUMMARY_LINE_CAP = 15


def _push(repo: str, shas: list[str]) -> dict[str, object]:
    return {
        "type": "PushEvent",
        "repo": {"name": repo},
        "payload": {"commits": [{"sha": s, "message": f"msg {s}\nbody"} for s in shas]},
    }


def test_repo_activity_summary_counts_commits_per_repo() -> None:
    events = [_push(REPO, ["a1", "a2"]), _push("other/repo", ["b1"])]
    summary = briefing.repo_activity_summary(events)
    assert f"{REPO}: 2 commits" in summary
    assert "other/repo: 1 commit" in summary
    assert "1 commits" not in summary


def test_repo_activity_summary_empty_when_no_pushes() -> None:
    assert briefing.repo_activity_summary([{"type": "WatchEvent"}]) == ""


def test_summarize_events_empty_input() -> None:
    assert briefing.summarize_events([]) == NO_EVENTS_MESSAGE


def test_summarize_events_dedupes_commits_and_uses_first_message_line() -> None:
    events = [_push(REPO, ["abcdef123456"]), _push(REPO, ["abcdef123456"])]
    summary = briefing.summarize_events(events)
    assert summary.count("(abcdef1)") == 1
    assert "msg abcdef123456" in summary
    assert "body" not in summary


def test_summarize_events_ignores_unknown_event_types() -> None:
    assert (
        briefing.summarize_events([{"type": "ForkEvent", "repo": {"name": REPO}}])
        == NOTHING_NOTABLE_MESSAGE
    )


def test_summarize_events_caps_line_count() -> None:
    events = [{"type": "WatchEvent", "repo": {"name": f"o/r{i}"}} for i in range(40)]
    assert len(briefing.summarize_events(events).splitlines()) == SUMMARY_LINE_CAP
