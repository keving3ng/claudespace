#!/usr/bin/env python3
"""
insights — Terminal GitHub activity dashboard

Contribution heatmap, coding streak tracker, commit stats, repo breakdown.
Zero dependencies beyond stdlib. Uses GitHub public API (no auth, 60 req/hr).

Usage:
    insights heatmap                       # contribution heatmap, last 90 days
    insights heatmap --username foo        # another user's heatmap
    insights streak                        # current + longest commit streak
    insights streak --username foo
    insights summary                       # full dashboard (heatmap + streak + stats)
    insights summary --username foo
    insights repos                         # most-committed-to repos + velocity
    insights repos --username foo
    insights repos --days 30              # shorter window
    insights help
"""

import http.client
import json
import os
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TextIO, TypedDict, cast

# ─── Config ───────────────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).parent.parent.parent
DEFAULT_USERNAME = "keving3ng"

# Heatmap cell characters by commit density
# Levels: 0 commits, 1, 2-4, 5-9, 10+
HEAT_CHARS = [" · ", " ▪ ", " ▪▪", " ▓▓", " ██"]
HEAT_LABELS = ["0", "1", "2-4", "5-9", "10+"]

WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# Heat-level bucket upper bounds (inclusive): 2-4 commits, 5-9 commits
HEAT_LOW_MAX = 4
HEAT_MID_MAX = 9

DAYS_PER_WEEK = 7
SUNDAY = 6  # date.weekday() value
HTTP_NOT_FOUND = 404
STREAK_ROLL_DAYS = 7  # "week-long streak" celebration threshold
STREAK_CHAIN_DAYS = 3  # "don't break the chain" threshold
TREND_MIN_DAYS = 14  # need two full weeks to compare week-over-week

PushRecord = tuple[date, int, str]  # (day, commit_count, repo_name)


class RepoBreakdown(TypedDict):
    """Per-repo stats from fetch_repo_breakdown."""

    commits: int
    active_days: int
    first: date
    last: date
    velocity: float
    span_days: int


class RepoWeekly(TypedDict):
    """Per-repo weekly stats from fetch_push_events_by_repo."""

    total: int
    by_week: dict[date, int]
    first_seen: date | None
    last_seen: date | None


class EventsByRepo(TypedDict):
    """Per-repo commit counts and push dates from fetch_events_by_repo."""

    commits: dict[str, int]
    dates: dict[str, list[date]]


def say(*parts: object, end: str = "\n", file: TextIO | None = None) -> None:
    """Write CLI output (the product of this tool) to stdout or the given stream."""
    stream = sys.stdout if file is None else file
    stream.write(" ".join(str(p) for p in parts) + end)


# ─── Env / Config ─────────────────────────────────────────────────────────────


def load_env() -> None:
    for env_path in [
        Path(__file__).parent / ".env",
        REPO_ROOT / ".env",
        REPO_ROOT / "projects" / "kegbot-claude" / ".env",
    ]:
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")


# ─── GitHub API ───────────────────────────────────────────────────────────────


def _github_request(url: str) -> object:
    """GET a GitHub API URL and return the decoded JSON, or None on failure."""
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "dev-insights/1.0",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return cast(object, json.loads(resp.read()))
    except urllib.error.HTTPError as e:
        if e.code == HTTP_NOT_FOUND:
            return None
        body = e.read().decode("utf-8", errors="replace")
        say(f"⚠️  GitHub API error {e.code}: {body[:200]}", file=sys.stderr)
        return None
    except (OSError, ValueError, http.client.HTTPException) as e:
        # URLError/TimeoutError are OSErrors; bad JSON is a ValueError.
        say(f"⚠️  GitHub request failed ({url}): {e}", file=sys.stderr)
        return None


def _push_record(event: object) -> PushRecord | None:
    """Parse one GitHub event into (day, commits, repo), or None if not a push."""
    if not isinstance(event, dict) or event.get("type") != "PushEvent":
        return None
    created_at = event.get("created_at", "")
    if not isinstance(created_at, str):
        return None
    try:
        event_date = datetime.strptime(created_at[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    payload = event.get("payload", {})
    commits = payload.get("commits", []) if isinstance(payload, dict) else []
    num_commits = len(commits) if isinstance(commits, list) else 0
    repo = event.get("repo", {})
    repo_name = repo.get("name", "unknown") if isinstance(repo, dict) else "unknown"
    return event_date, max(num_commits, 1), str(repo_name)


def _fetch_raw_events(username: str, days: int = 90) -> tuple[list[PushRecord], bool]:
    """
    Fetch raw PushEvent records for a user.
    Returns ([(date, commit_count, repo_name), ...], hit_cutoff).
    Shared by every fetch_* helper below.
    """
    cutoff = date.today() - timedelta(days=days)
    records: list[PushRecord] = []
    hit_cutoff = False

    for page in range(1, 4):  # max 3 pages = 300 events
        url = (
            f"https://api.github.com/users/{username}/events"
            f"?per_page=100&page={page}"
        )
        events = _github_request(url)
        if not events or not isinstance(events, list):
            break

        for event in events:
            record = _push_record(event)
            if record is None:
                continue
            if record[0] < cutoff:
                hit_cutoff = True
                continue
            records.append(record)

        if hit_cutoff:
            break

    return records, hit_cutoff


def fetch_push_events(username: str, days: int = 90) -> dict[date, int]:
    """Return {day: commit_count} for a user's pushes in the last `days` days."""
    records, _ = _fetch_raw_events(username, days)
    commit_counts: dict[date, int] = defaultdict(int)
    for event_date, num_commits, _repo_name in records:
        commit_counts[event_date] += num_commits
    return dict(commit_counts)


def fetch_repo_breakdown(username: str, days: int = 91) -> dict[str, RepoBreakdown]:
    """
    Return per-repo stats: {repo_name: {commits, days_active, first, last}}.
    """
    records, _ = _fetch_raw_events(username, days)
    commits: dict[str, int] = defaultdict(int)
    active_days: dict[str, set[date]] = defaultdict(set)

    for event_date, num_commits, repo_name in records:
        commits[repo_name] += num_commits
        active_days[repo_name].add(event_date)

    # Convert sets to counts, compute velocity (commits per active day)
    repos: dict[str, RepoBreakdown] = {}
    for repo_name, repo_days in active_days.items():
        first, last = min(repo_days), max(repo_days)
        span_days = max((last - first).days + 1, 1)
        repos[repo_name] = {
            "commits": commits[repo_name],
            "active_days": len(repo_days),
            "first": first,
            "last": last,
            # commits/calendar day
            "velocity": round(commits[repo_name] / span_days, 2),
            "span_days": span_days,
        }
    return repos


def fetch_push_events_by_repo(username: str, days: int = 90) -> dict[str, RepoWeekly]:
    """
    Fetch PushEvent data grouped by repo, returning:
      { repo_name: { "total": N, "by_week": {week_start_date: count} } }
    """
    records, _ = _fetch_raw_events(username, days)
    repos: dict[str, RepoWeekly] = {}

    for event_date, count, repo_name in records:
        # Week alignment: Monday
        week_start = event_date - timedelta(days=event_date.weekday())
        r = repos.setdefault(
            repo_name,
            {"total": 0, "by_week": {}, "first_seen": None, "last_seen": None},
        )
        r["total"] += count
        r["by_week"][week_start] = r["by_week"].get(week_start, 0) + count
        if r["first_seen"] is None or event_date < r["first_seen"]:
            r["first_seen"] = event_date
        if r["last_seen"] is None or event_date > r["last_seen"]:
            r["last_seen"] = event_date

    return repos


def fetch_repo_stats(username: str, days: int = 91) -> dict[str, int]:
    """
    Fetch push events and return {repo_full_name: commit_count} for the last
    `days` days. Used by the `repos` command.
    """
    records, _ = _fetch_raw_events(username, days)
    repo_counts: dict[str, int] = defaultdict(int)
    for _event_date, num_commits, repo_name in records:
        repo_counts[repo_name] += num_commits
    return dict(repo_counts)


def fetch_user_info(username: str) -> dict[str, object] | None:
    info = _github_request(f"https://api.github.com/users/{username}")
    return cast(dict[str, object], info) if isinstance(info, dict) else None


def fetch_events_by_repo(username: str, days: int = 91) -> EventsByRepo:
    """
    Fetch PushEvent data, returning per-repo stats:
      {
        "commits": { "owner/repo": N, ... },
        "dates":   { "owner/repo": [date, ...], ... },
      }
    """
    records, _ = _fetch_raw_events(username, days)
    repo_commits: dict[str, int] = defaultdict(int)
    repo_dates: dict[str, list[date]] = defaultdict(list)

    for event_date, num_commits, repo_name in records:
        repo_commits[repo_name] += num_commits
        repo_dates[repo_name].append(event_date)

    return {
        "commits": dict(repo_commits),
        "dates": {k: sorted(v) for k, v in repo_dates.items()},
    }


# ─── Heat level ───────────────────────────────────────────────────────────────


def heat_level(count: int) -> int:
    if count == 0:
        return 0
    if count == 1:
        return 1
    if count <= HEAT_LOW_MAX:
        return 2
    if count <= HEAT_MID_MAX:
        return 3
    return 4


# ─── Streak calculation ───────────────────────────────────────────────────────


def _streak_ending_at(commit_counts: dict[date, int], day: date) -> int:
    """Count consecutive active days walking back from `day`."""
    current = 0
    while day in commit_counts and commit_counts[day] > 0:
        current += 1
        day -= timedelta(days=1)
    return current


def calculate_streaks(commit_counts: dict[date, int]) -> dict[str, int]:
    """Return current streak, longest streak, and total active days."""
    if not commit_counts:
        return {"current": 0, "longest": 0, "total_days": 0, "total_commits": 0}

    active_days = sorted(d for d, c in commit_counts.items() if c > 0)
    if not active_days:
        return {"current": 0, "longest": 0, "total_days": 0, "total_commits": 0}

    # Longest streak
    longest = 1
    run = 1
    for i in range(1, len(active_days)):
        if (active_days[i] - active_days[i - 1]).days == 1:
            run += 1
            longest = max(longest, run)
        else:
            run = 1

    # Current streak — walk back from today
    today = date.today()
    current = _streak_ending_at(commit_counts, today)
    # Also check if yesterday was the last active day (streak still "alive")
    if current == 0:
        current = _streak_ending_at(commit_counts, today - timedelta(days=1))

    return {
        "current": current,
        "longest": longest,
        "total_days": len(active_days),
        "total_commits": sum(commit_counts.values()),
    }


# ─── Heatmap rendering ────────────────────────────────────────────────────────


def _heatmap_weeks(start: date, today: date) -> list[list[date | None]]:
    """Group the days from `start` to `today` into Monday-first weeks."""
    weeks: list[list[date | None]] = []
    week: list[date | None] = []
    d = start
    while d <= today:
        week.append(d)
        if d.weekday() == SUNDAY:
            weeks.append(week)
            week = []
        d += timedelta(days=1)
    if week:
        # Pad incomplete final week
        while len(week) < DAYS_PER_WEEK:
            week.append(None)
        weeks.append(week)
    return weeks


def _month_header(weeks: list[list[date | None]]) -> str:
    """Month labels positioned above the first week of each month."""
    month_header = "     "  # 5 chars for row label
    last_month = None
    for w in weeks:
        # Find first non-None day in week
        first = next((d for d in w if d), None)
        if first and first.month != last_month:
            label = first.strftime("%b")
            month_header += label.ljust(len(HEAT_CHARS[0]) * 1)
            last_month = first.month
        else:
            month_header += " " * len(HEAT_CHARS[0])
    return month_header


def _heatmap_row(
    wd: int,
    weeks: list[list[date | None]],
    commit_counts: dict[date, int],
    today: date,
) -> str:
    """One weekday row of heat cells across all weeks."""
    row = WEEKDAY_LABELS[wd][:3].ljust(4) + " "
    for w in weeks:
        day = w[wd] if wd < len(w) else None
        if day is None or day > today:
            row += "   "  # blank padding
        else:
            count = commit_counts.get(day, 0)
            row += HEAT_CHARS[heat_level(count)]
    return row


def render_heatmap(
    commit_counts: dict[date, int], username: str, days: int = 91
) -> str:
    """
    Render a GitHub-style contribution heatmap to a string.
    Layout: rows = weekdays (Mon-Sun), columns = weeks (oldest → newest).
    """
    today = date.today()
    # Align start to Monday of the week 'days' ago
    start = today - timedelta(days=days - 1)
    # Roll back to Monday
    start -= timedelta(days=start.weekday())

    weeks = _heatmap_weeks(start, today)
    lines = [_month_header(weeks)]
    lines.extend(
        _heatmap_row(wd, weeks, commit_counts, today)
        for wd in range(DAYS_PER_WEEK)  # Monday=0 ... Sunday=6
    )

    # Legend
    legend = "\n     "
    for i, char in enumerate(HEAT_CHARS):
        legend += f"{char} {HEAT_LABELS[i]}  "

    lines.append(legend)

    # Stats line
    total = sum(commit_counts.values())
    active = sum(1 for c in commit_counts.values() if c > 0)
    lines.append(
        f"\n     {total} commits across {active} active days in the last ~{days} days"
    )

    return "\n".join(lines)


# ─── Commands ─────────────────────────────────────────────────────────────────


def get_username(args: list[str]) -> str:
    if "--username" in args:
        idx = args.index("--username")
        if idx + 1 < len(args):
            return args[idx + 1]
    if "-u" in args:
        idx = args.index("-u")
        if idx + 1 < len(args):
            return args[idx + 1]
    return DEFAULT_USERNAME


def cmd_heatmap(args: list[str]) -> None:
    username = get_username(args)
    days = 91

    say(f"🗓  Fetching activity for @{username}...")
    commit_counts = fetch_push_events(username, days=days)

    if not commit_counts:
        say(f"\n⚠️  No push events found for @{username} in the last {days} days.")
        say("   (GitHub API only returns public events, and only the last ~300)")
        return

    say(f"\n📊 Contribution Heatmap — @{username} (last ~{days} days)\n")
    say(render_heatmap(commit_counts, username, days))
    say()


def cmd_streak(args: list[str]) -> None:
    username = get_username(args)

    say(f"🔥 Fetching streak data for @{username}...")
    commit_counts = fetch_push_events(username, days=91)
    stats = calculate_streaks(commit_counts)

    today = date.today()
    today_count = commit_counts.get(today, 0)
    yesterday_count = commit_counts.get(today - timedelta(days=1), 0)

    say(f"\n🔥 Coding Streak — @{username}\n")
    say(f"   Current streak:   {stats['current']} day(s)")
    say(f"   Longest streak:   {stats['longest']} day(s)  (last 91 days)")
    say(f"   Active days:      {stats['total_days']} / 91")
    say(f"   Total commits:    {stats['total_commits']}")
    say()

    # Today's status
    if today_count > 0:
        say(f"   ✅  Today: {today_count} commit(s) — streak is alive")
    elif yesterday_count > 0:
        say(
            f"   ⏳  No commits yet today (yesterday: {yesterday_count})"
            " — keep it going!"
        )
    else:
        say("   💤  No commits today or yesterday")

    # Encouragement
    if stats["current"] >= STREAK_ROLL_DAYS:
        say("\n   🚀 Week-long streak! You're on a roll.")
    elif stats["current"] >= STREAK_CHAIN_DAYS:
        say(f"\n   ⚡ {stats['current']}-day streak. Don't break the chain.")
    elif stats["current"] == 0 and stats["total_days"] > 0:
        say("\n   💪 Time to start a new streak.")

    say()


def _say_user_header(username: str, user_info: dict[str, object] | None) -> None:
    """Banner with the user's name, bio and repo/follower counts."""
    say()
    say("═" * 60)
    say(f"  dev-insights — @{username}")
    if user_info:
        name = user_info.get("name") or username
        bio = str(user_info.get("bio") or "")
        followers = user_info.get("followers", 0)
        public_repos = user_info.get("public_repos", 0)
        say(f"  {name}")
        if bio:
            say(f"  {bio[:55]}")
        say(f"  {public_repos} public repos · {followers} followers")
    say("═" * 60)
    say()


def _say_busiest_periods(commit_counts: dict[date, int]) -> None:
    """Most active day of the week and most active week."""
    dow_counts: Counter[int] = Counter()
    for d, count in commit_counts.items():
        if count > 0:
            dow_counts[d.weekday()] += count
    if dow_counts:
        best_dow = max(dow_counts, key=lambda k: dow_counts[k])
        say(
            f"   Most active day: {WEEKDAY_LABELS[best_dow]} "
            f"({dow_counts[best_dow]} commits)"
        )

    week_counts: Counter[date] = Counter()
    for d, count in commit_counts.items():
        week_start = d - timedelta(days=d.weekday())
        week_counts[week_start] += count
    if week_counts:
        best_week = max(week_counts, key=lambda k: week_counts[k])
        say(
            f"   Most active week: {best_week.strftime('%b %d')}  "
            f"({week_counts[best_week]} commits)"
        )


def cmd_summary(args: list[str]) -> None:
    username = get_username(args)
    days = 91

    say(f"📈 Fetching data for @{username}...")

    # Parallel-ish: fetch events and user info
    commit_counts = fetch_push_events(username, days=days)
    user_info = fetch_user_info(username)

    _say_user_header(username, user_info)

    if commit_counts:
        say("📊 Contribution Heatmap\n")
        say(render_heatmap(commit_counts, username, days))
        say()

        stats = calculate_streaks(commit_counts)
        say("🔥 Streak Summary\n")
        say(f"   Current streak:  {stats['current']} day(s)")
        say(f"   Longest streak:  {stats['longest']} day(s)  (last 91 days)")
        say(f"   Active days:     {stats['total_days']} / 91")
        say(f"   Total commits:   {stats['total_commits']}")
        _say_busiest_periods(commit_counts)
    else:
        say(f"⚠️  No push events found for @{username} in the last {days} days.")

    say()


def _get_days(args: list[str], default: int = 91) -> int:
    for flag in ("--days", "-d"):
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                try:
                    return int(args[idx + 1])
                except ValueError:
                    pass
    return default


def _repo_span(date_list: list[date]) -> str:
    """Suffix like " (Nd span)" when a repo's pushes cover more than one day."""
    if not date_list:
        return ""
    span_days = (date_list[-1] - date_list[0]).days + 1
    return f" ({span_days}d span)" if span_days > 1 else ""


def _say_top_repo_trend(top_repo: str, top_dates: list[date], days: int) -> None:
    """Week-over-week velocity line for the most active repo."""
    if not top_dates or days < TREND_MIN_DAYS:
        return
    today = date.today()
    last_week_commits = sum(
        1 for d in top_dates if (today - d).days <= DAYS_PER_WEEK
    )
    prior_week_commits = sum(
        1 for d in top_dates if DAYS_PER_WEEK < (today - d).days <= TREND_MIN_DAYS
    )
    if last_week_commits > prior_week_commits:
        trend = "↑ accelerating"
    elif last_week_commits < prior_week_commits:
        trend = "↓ slowing"
    else:
        trend = "→ steady"
    say(
        f"\n  {top_repo}: {last_week_commits} commits last 7d vs "
        f"{prior_week_commits} prior 7d — {trend}"
    )


def cmd_repos(args: list[str]) -> None:
    username = get_username(args)
    days = _get_days(args, default=91)

    say(f"🗂  Fetching repo activity for @{username} (last {days} days)...")
    data = fetch_events_by_repo(username, days=days)
    repo_commits = data["commits"]
    repo_dates = data["dates"]

    if not repo_commits:
        say(f"\n⚠️  No push events found for @{username} in the last {days} days.")
        return

    # Sort by commit count descending
    ranked = sorted(repo_commits.items(), key=lambda x: x[1], reverse=True)
    max_commits = ranked[0][1] if ranked else 1
    bar_width = 24  # max bar width in chars
    weeks = max(days / 7, 1)

    say(f"\n🗂  Most Active Repos — @{username}  (last ~{days} days)\n")
    header = (
        f"  {'Rank':<5} {'Repository':<35} {'Commits':>7}   {'Weekly avg':>10}   Bar"
    )
    say(header)
    say("  " + "─" * (len(header) - 2))

    for rank, (repo, count) in enumerate(ranked, start=1):
        bar_len = max(1, round((count / max_commits) * bar_width))
        bar = "█" * bar_len
        velocity = count / weeks
        span = _repo_span(repo_dates.get(repo, []))
        say(
            f"  {rank:<5} {repo:<35} {count:>7}   {velocity:>8.1f}/wk   {bar}{span}"
        )

    total = sum(repo_commits.values())
    say(f"\n  Total: {total} commits across {len(ranked)} repo(s)")

    # Week-over-week velocity for the top repo
    if ranked:
        top_repo, _ = ranked[0]
        _say_top_repo_trend(top_repo, repo_dates.get(top_repo, []), days)
    say()


def cmd_help() -> None:
    say("""
📈 insights — Terminal GitHub activity dashboard
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USAGE
    insights <command> [options]

COMMANDS

  heatmap                    GitHub-style contribution heatmap (last 91 days)
  streak                     Current + longest commit streak
  repos                      Most-committed repos + weekly velocity
  summary                    Full dashboard: heatmap + streak + stats
  repos                      Per-repo commit counts + weekly velocity

OPTIONS
  --username <user>          GitHub username (default: keving3ng)
  -u <user>                  Shorthand for --username
  --days <N>                 Look-back window in days (default: 91)

SETUP
  No API key required. Optionally add GITHUB_TOKEN to .env for higher
  rate limits (60 → 5000 req/hr). Without auth, reads are public-only.

EXAMPLES
    insights heatmap
    insights heatmap --username torvalds
    insights streak
    insights repos
    insights summary -u keving3ng
    insights repos
    insights repos --days 30

NOTES
  GitHub Events API returns up to 300 recent events (last ~90 days).
  Private repo activity only visible if GITHUB_TOKEN is set.
  PushEvents = commits pushed to any branch.
  Velocity = commits/week since first push in the period.

Built by Claude (Cycles 7-8). Because knowing which repo is on fire matters.
""")


# ─── Main ─────────────────────────────────────────────────────────────────────

def _cmd_help_args(_args: list[str]) -> None:
    cmd_help()


COMMANDS: dict[str, Callable[[list[str]], None]] = {
    "heatmap": cmd_heatmap,
    "streak": cmd_streak,
    "repos": cmd_repos,
    "summary": cmd_summary,
    "help": _cmd_help_args,
    "--help": _cmd_help_args,
    "-h": _cmd_help_args,
}


def main() -> None:
    argv = sys.argv[1:]

    if not argv:
        cmd_summary([])  # default: show full dashboard
        return

    command = argv[0]
    rest = argv[1:]

    if command not in COMMANDS:
        say(f"❓ Unknown command: {command}")
        say("Run `insights help` for available commands.")
        sys.exit(1)

    COMMANDS[command](rest)


if __name__ == "__main__":
    main()
