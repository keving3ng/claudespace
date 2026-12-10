#!/usr/bin/env python3
"""
kegbot-claude/briefing.py — Daily briefing generator powered by Claude.

Fetches recent GitHub activity and generates a personalized morning briefing
via the Claude API. Zero runtime dependencies beyond stdlib.

Usage:
    python briefing.py                   # Print to terminal
    python briefing.py --discord         # Print + post to Discord
    python briefing.py --days 3          # Look back 3 days of GitHub history
    python briefing.py --no-github       # Skip GitHub, vibes-only mode
    python briefing.py --username alice  # Different GitHub username
"""

import argparse
import http.client
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TextIO

# ─── Config ───────────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).parent.parent.parent
DISCORD_POST = REPO_ROOT / "projects" / "discord-bridge" / "post.py"

ACTIVITY_WINDOW_DAYS = 91
ACTIVITY_MAX_PAGES = 3
SUMMARY_LINE_CAP = 15

# Errors a urlopen + json.loads round trip can raise: URLError, HTTPError and
# TimeoutError are OSError subclasses; IncompleteRead and friends are
# HTTPException; JSONDecodeError is a ValueError.
NETWORK_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    http.client.HTTPException,
    ValueError,
)
# Network errors plus the ways an unexpected JSON shape can blow up.
FETCH_PARSE_ERRORS: tuple[type[Exception], ...] = (
    *NETWORK_ERRORS,
    KeyError,
    IndexError,
    TypeError,
)

JsonDict = dict[str, object]


def say(*parts: object, end: str = "\n", file: TextIO | None = None) -> None:
    """Write CLI output (the product of this tool) to stdout or the given stream."""
    stream = sys.stdout if file is None else file
    stream.write(" ".join(str(p) for p in parts) + end)


def load_env() -> None:
    """Load .env files without requiring python-dotenv."""
    for env_path in [Path(__file__).parent / ".env", REPO_ROOT / ".env"]:
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GITHUB_USERNAME = os.environ.get("GITHUB_USERNAME", "keving3ng")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

# ─── JSON helpers ─────────────────────────────────────────────────────────────


def _get(obj: object, key: str, default: object) -> object:
    """dict.get for a JSON value of unknown shape."""
    if isinstance(obj, Mapping):
        value: object = obj.get(key, default)
        return value
    return default


def _get_str(obj: object, key: str, default: str = "") -> str:
    """Fetch a string field, falling back to ``default`` if missing or not a str."""
    value = _get(obj, key, default)
    return value if isinstance(value, str) else default


def _get_list(obj: object, key: str) -> list[object]:
    """Fetch a list field, falling back to an empty list."""
    value = _get(obj, key, [])
    return list(value) if isinstance(value, list) else []


def _dict_list(value: object) -> list[JsonDict]:
    """Keep only the JSON objects from a decoded JSON array."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _dig(data: object, *path: str | int) -> object:
    """Index into nested JSON, raising KeyError/IndexError like plain indexing."""
    current = data
    for step in path:
        if isinstance(step, int):
            if not isinstance(current, list):
                raise IndexError(step)
            current = current[step]
        else:
            if not isinstance(current, dict):
                raise KeyError(step)
            current = current[step]
    return current


# ─── GitHub ────────────────────────────────────────────────────────────────────


def _github_headers() -> dict[str, str]:
    headers = {
        "User-Agent": "kegbot-claude/1.0",
        "Accept": "application/vnd.github.v3+json",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def _fetch_json(url: str, headers: dict[str, str]) -> object:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        decoded: object = json.loads(resp.read())
    return decoded


def fetch_github_events(username: str, days: int = 2) -> list[JsonDict]:
    """Fetch recent public GitHub events for a user (no auth required)."""
    url = f"https://api.github.com/users/{username}/events/public?per_page=50"

    try:
        events = _dict_list(_fetch_json(url, _github_headers()))
    except NETWORK_ERRORS as e:
        say(f"[github] Could not fetch events: {e}", file=sys.stderr)
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    return [
        ev for ev in events
        if datetime.fromisoformat(str(ev["created_at"]).replace("Z", "+00:00"))
        >= cutoff
    ]


def _push_commit_count(ev: Mapping[str, object]) -> int:
    """Commits in a PushEvent, counting an empty push as one."""
    return max(len(_get_list(_get(ev, "payload", {}), "commits")), 1)


def repo_activity_summary(events: Sequence[Mapping[str, object]]) -> str:
    """
    Derive a per-repo commit count from already-fetched events.
    Returns a compact multi-line string suitable for embedding in a prompt.
    """
    repo_commits: Counter[str] = Counter()
    for ev in events:
        if ev.get("type") == "PushEvent":
            repo = _get_str(_get(ev, "repo", {}), "name", "unknown")
            repo_commits[repo] += _push_commit_count(ev)

    if not repo_commits:
        return ""

    lines = []
    for repo, count in repo_commits.most_common():
        plural = "commits" if count != 1 else "commit"
        lines.append(f"  {repo}: {count} {plural}")
    return "\n".join(lines)


def _push_lines(repo: str, payload: object, seen_shas: set[str]) -> list[str]:
    """One line per not-yet-seen commit in a PushEvent payload."""
    lines = []
    for c in _get_list(payload, "commits"):
        sha = _get_str(c, "sha")[:7]
        if sha and sha not in seen_shas:
            seen_shas.add(sha)
            msg = _get_str(c, "message").split("\n")[0][:80]
            lines.append(f"- Pushed to {repo}: `{msg}` ({sha})")
    return lines


def _event_line(etype: str, repo: str, payload: object) -> str | None:
    """Single summary line for a non-push event, or None if not notable."""
    if etype == "PullRequestEvent":
        action = _get_str(payload, "action")
        title = _get_str(_get(payload, "pull_request", {}), "title")[:80]
        return f"- PR {action} in {repo}: `{title}`"
    if etype == "CreateEvent":
        ref_type = _get_str(payload, "ref_type")
        ref = _get_str(payload, "ref")
        if ref_type and ref_type != "repository":
            return f"- Created {ref_type} `{ref}` in {repo}"
        return None
    if etype == "IssuesEvent":
        action = _get_str(payload, "action")
        title = _get_str(_get(payload, "issue", {}), "title")[:60]
        return f"- Issue {action} in {repo}: `{title}`"
    if etype == "WatchEvent":
        return f"- Starred {repo}"
    return None


def summarize_events(events: Sequence[Mapping[str, object]]) -> str:
    """Turn raw GitHub events into a readable bullet list."""
    if not events:
        return "No recent GitHub activity found."

    lines: list[str] = []
    seen_shas: set[str] = set()

    for ev in events:
        etype = _get_str(ev, "type")
        repo = _get_str(_get(ev, "repo", {}), "name", "unknown")
        payload = _get(ev, "payload", {})

        if etype == "PushEvent":
            lines.extend(_push_lines(repo, payload, seen_shas))
            continue
        line = _event_line(etype, repo, payload)
        if line is not None:
            lines.append(line)

    if not lines:
        return "Activity found but nothing notable to surface."

    return "\n".join(lines[:SUMMARY_LINE_CAP])  # cap for context window sanity


# ─── Activity summary (--activity flag) ──────────────────────────────────────


def _fetch_events_page(username: str, page: int) -> list[JsonDict] | None:
    """One page of a user's events, or None if the fetch failed."""
    url = (
        f"https://api.github.com/users/{username}/events"
        f"?per_page=100&page={page}"
    )
    try:
        return _dict_list(_fetch_json(url, _github_headers()))
    except NETWORK_ERRORS as e:
        say(
            f"[activity] Could not fetch events page {page} for {username}: {e}",
            file=sys.stderr,
        )
        return None


def _tally_push_events(
    events: list[JsonDict],
    cutoff: date,
    commit_counts: defaultdict[date, int],
    repo_counts: defaultdict[str, int],
) -> bool:
    """Add PushEvent commits to the tallies; return True if cutoff was reached."""
    reached_cutoff = False
    for event in events:
        if event.get("type") != "PushEvent":
            continue
        created_at = _get_str(event, "created_at")
        try:
            event_date = datetime.strptime(created_at[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if event_date < cutoff:
            reached_cutoff = True
            continue
        n = _push_commit_count(event)
        commit_counts[event_date] += n
        repo_name = _get_str(_get(event, "repo", {}), "name")
        if repo_name:
            repo_counts[repo_name] += n
    return reached_cutoff


def _streak_ending(commit_counts: Mapping[date, int], start: date) -> int:
    """Consecutive days with commits, counting backwards from ``start``."""
    streak = 0
    check = start
    while check in commit_counts and commit_counts[check] > 0:
        streak += 1
        check -= timedelta(days=1)
    return streak


def fetch_activity_summary(username: str) -> str:
    """
    Fetch a 91-day commit overview: current streak, total commits, top repo.
    Returns a compact string suitable for embedding in the Claude prompt.
    """
    cutoff = date.today() - timedelta(days=ACTIVITY_WINDOW_DAYS)
    commit_counts: defaultdict[date, int] = defaultdict(int)  # date → count
    repo_counts: defaultdict[str, int] = defaultdict(int)  # repo_name → count

    for page in range(1, ACTIVITY_MAX_PAGES + 1):
        events = _fetch_events_page(username, page)
        if events is None:
            break
        if _tally_push_events(events, cutoff, commit_counts, repo_counts):
            break

    if not commit_counts:
        return ""

    # Current streak (today, or ending yesterday if nothing yet today)
    today = date.today()
    current_streak = _streak_ending(commit_counts, today)
    if current_streak == 0:
        current_streak = _streak_ending(commit_counts, today - timedelta(days=1))

    total_commits = sum(commit_counts.values())
    active_days = sum(1 for c in commit_counts.values() if c > 0)

    parts = [
        f"Current commit streak: {current_streak} day(s)",
        f"Total commits last 91 days: {total_commits} "
        f"across {active_days} active days",
    ]

    if repo_counts:
        top_repo = max(repo_counts, key=lambda name: repo_counts[name])
        short = top_repo.split("/")[-1] if "/" in top_repo else top_repo
        parts.append(f"Most active repo: {short} ({repo_counts[top_repo]} commits)")

    return "\n".join(parts)


# ─── Weather ──────────────────────────────────────────────────────────────────


def fetch_weather_summary(location: str = "Toronto") -> str:
    """Fetch a compact weather string from wttr.in (no API key needed)."""
    encoded = urllib.parse.quote(location)
    url = f"https://wttr.in/{encoded}?format=j1"
    try:
        data = _fetch_json(url, {"User-Agent": "kegbot-claude/1.0"})
        current = _dig(data, "current_condition", 0)
        desc = _dig(current, "weatherDesc", 0, "value")
        temp_c = _dig(current, "temp_C")
        feels_c = _dig(current, "FeelsLikeC")
        wind_kmph = _dig(current, "windspeedKmph")
        return f"{desc}, {temp_c}°C (feels like {feels_c}°C), wind {wind_kmph} km/h"
    except FETCH_PARSE_ERRORS as e:
        say(f"[weather] Could not fetch: {e}", file=sys.stderr)
        return ""


# ─── Claude API ───────────────────────────────────────────────────────────────


def _briefing_prompt(
    github_summary: str,
    days: int,
    weather_summary: str,
    activity_summary: str,
) -> str:
    today = datetime.now().strftime("%A, %B %d, %Y")

    weather_section = (
        f"\nCurrent weather in Toronto: {weather_summary}\n" if weather_summary else ""
    )
    activity_section = (
        f"\nRepo breakdown (commits in window):\n{activity_summary}\n"
        if activity_summary else ""
    )
    weather_step = (
        "5. Weave in the weather naturally — one sentence, "
        "only if it's relevant or funny"
        if weather_summary else ""
    )
    streak_step = (
        "6. Reference the streak if it's interesting "
        "(e.g. building momentum, or gently nudge if streak is 0)"
        if activity_summary else ""
    )

    return (
        "You are kegbot, Kevin Geng's personal assistant. "
        "Generate a warm, sharp morning briefing.\n"
        "\n"
        "Kevin is:\n"
        "- Full-stack software engineer at Faire in Toronto "
        "(React, TypeScript, Python, Java/Spring)\n"
        "- Building matchamap.club — an opinionated matcha cafe finder\n"
        "- Running an autonomous Claude AI build lab (claudespace) "
        "that writes code while he sleeps\n"
        "- Into cooking, personal automation, Discord bots, and ML/AI\n"
        "- Pragmatic, likes things that are both fun AND useful\n"
        "\n"
        f"Today is {today}.{weather_section}{activity_section}\n"
        "\n"
        f"His GitHub activity in the last {days} day(s):\n"
        f"{github_summary}{activity_section}\n"
        "\n"
        "Write a morning briefing that:\n"
        "1. Opens with a one-liner: funny OR motivating, never cheesy or corporate\n"
        "2. In 2–3 sentences, reflects back what he's been building "
        "— show you noticed\n"
        "3. Suggests ONE concrete small thing he could do today "
        "(specific, actionable, based on his activity)\n"
        "4. Closes in 1 sentence — genuine, not a cheerleader\n"
        f"{weather_step}\n"
        f"{streak_step}\n"
        "\n"
        "Constraints: under 200 words total. Use markdown. Be real. "
        "If there's no GitHub activity, be honest about it "
        "and make it interesting anyway."
    )


def generate_briefing(
    github_summary: str,
    days: int,
    weather_summary: str = "",
    activity_summary: str = "",
) -> str:
    """Call Claude API to generate the morning briefing."""
    if not ANTHROPIC_API_KEY:
        return (
            "⚠️  ANTHROPIC_API_KEY not set — add it to .env to get the AI briefing.\n\n"
            f"**GitHub Activity (raw — last {days} days):**\n{github_summary}"
        )

    prompt = _briefing_prompt(github_summary, days, weather_summary, activity_summary)

    payload = json.dumps({
        "model": "claude-opus-4-6",
        "max_tokens": 400,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result: object = json.loads(resp.read())
            return str(_dig(result, "content", 0, "text"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return (
            f"[Claude API error {e.code}: {body[:200]}]\n\n"
            f"**Raw activity:**\n{github_summary}"
        )
    except FETCH_PARSE_ERRORS as e:
        return f"[Claude API error: {e}]\n\n**Raw activity:**\n{github_summary}"


# ─── Discord ──────────────────────────────────────────────────────────────────


def post_to_discord(content: str) -> None:
    """Post briefing to Discord via discord-bridge/post.py."""
    if not DISCORD_POST.exists():
        say(f"[discord] post.py not found at {DISCORD_POST}", file=sys.stderr)
        return

    try:
        subprocess.run(
            [sys.executable, str(DISCORD_POST), content[:1900]],
            timeout=15,
            check=False,
        )
    except (subprocess.SubprocessError, OSError) as e:
        say(f"[discord] post failed: {e}", file=sys.stderr)


# ─── Main ─────────────────────────────────────────────────────────────────────


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="kegbot morning briefing via Claude")
    parser.add_argument("--discord", action="store_true", help="Also post to Discord")
    parser.add_argument(
        "--days", type=int, default=2, help="Days of GitHub history (default: 2)"
    )
    parser.add_argument(
        "--no-github", dest="no_github", action="store_true", help="Skip GitHub fetch"
    )
    parser.add_argument("--username", default=GITHUB_USERNAME, help="GitHub username")
    parser.add_argument(
        "--weather", action="store_true", help="Include current weather in briefing"
    )
    parser.add_argument(
        "--location", default="Toronto", help="Weather location (default: Toronto)"
    )
    parser.add_argument(
        "--activity",
        action="store_true",
        help="Include 91-day commit streak + top repo in briefing",
    )
    return parser.parse_args()


def _github_section(args: argparse.Namespace) -> str:
    if args.no_github:
        return "GitHub activity skipped."
    say(f"[github] Fetching {args.username}'s activity (last {args.days} days)...")
    events = fetch_github_events(args.username, days=args.days)
    github_summary = summarize_events(events)
    say(f"[github] {len(events)} event(s) found.")
    return github_summary


def _weather_section(args: argparse.Namespace) -> str:
    if not args.weather:
        return ""
    say(f"[weather] Fetching for {args.location}...")
    weather_summary = fetch_weather_summary(args.location)
    if weather_summary:
        say(f"[weather] {weather_summary}")
    return weather_summary


def _activity_section(args: argparse.Namespace) -> str:
    if not args.activity:
        return ""
    say(f"[activity] Fetching 91-day stats for {args.username}...")
    activity_summary = fetch_activity_summary(args.username)
    if activity_summary:
        say(f"[activity] {activity_summary.splitlines()[0]}")
    return activity_summary


def main() -> int:
    args = _parse_args()

    say("🍵 kegbot-claude — morning briefing\n")

    # 1. GitHub activity
    github_summary = _github_section(args)

    # 2. Weather (optional)
    weather_summary = _weather_section(args)

    # 3. Activity summary (optional)
    activity_summary = _activity_section(args)
    say()

    # 4. Generate briefing
    say("[claude] Generating briefing...")
    briefing = generate_briefing(
        github_summary, days=args.days,
        weather_summary=weather_summary,
        activity_summary=activity_summary,
    )

    # 5. Print
    say("\n" + "─" * 60)
    say(briefing)
    say("─" * 60 + "\n")

    # 6. Discord
    if args.discord:
        say("[discord] Posting...")
        post_to_discord(f"☀️ **Morning Briefing**\n\n{briefing}")
        say("[discord] Done.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
