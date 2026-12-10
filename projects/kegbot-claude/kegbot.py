#!/usr/bin/env python3
"""
kegbot — Kevin's unified personal assistant CLI

The one command that rules them all. Delegates to the right tool depending
on what you need, with a consistent interface and personality.

Usage:
    kegbot briefing                    # Morning briefing via Claude
    kegbot briefing --discord          # + post to Discord
    kegbot briefing --days 3           # Look back 3 days
    kegbot briefing --weather          # Include weather in briefing
    kegbot prs                         # Open PR/issue digest
    kegbot prs --all                   # Include closed PRs too
    kegbot matchamap status            # GeoJSON freshness check
    kegbot matchamap export            # Hints for running batch_export.py
    kegbot tasks                       # Claude-powered smart to-do list
    kegbot weather                     # Current weather (wttr.in)
    kegbot weather --location NYC      # Weather for a specific city
    kegbot insights                     # GitHub activity dashboard
    kegbot insights repos               # Most-committed repos (last 90 days)
    kegbot journal                     # What has Claude been thinking about lately?
    kegbot journal --cycles 3          # Summarize last 3 journal entries
    kegbot ideas                       # Claude project ideas from trending repos
    kegbot ideas trending              # Trending GitHub repos in your stack
    kegbot ideas spark "topic"         # Quick ideas on any topic
    kegbot forge ...                   # Alias for `kegbot ideas`
    kegbot help                        # This help text
"""

import http.client
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TextIO

# ─── Paths ────────────────────────────────────────────────────────────────────

KEGBOT_DIR = Path(__file__).parent
REPO_ROOT = KEGBOT_DIR.parent.parent
MATCHAMAP_DIR = REPO_ROOT / "projects" / "matchamap-tools"
DISCORD_POST = REPO_ROOT / "projects" / "discord-bridge" / "post.py"
INBOX_MD = REPO_ROOT / "INBOX.md"
SUGGESTIONS_MD = REPO_ROOT / "SUGGESTIONS.md"
PROGRESS_MD = REPO_ROOT / "PROGRESS.md"
JOURNAL_MD = REPO_ROOT / "JOURNAL.md"

# ─── Thresholds ───────────────────────────────────────────────────────────────

ACTIVE_REPO_DAYS = 90
ISSUES_PER_REPO = 3
STALE_AFTER_DAYS = 7
FRESH_MAX_DAYS = 1
RECENT_MAX_DAYS = 7
AGING_MAX_DAYS = 30
FORECAST_DAYS = 3
FORECAST_HOUR_SLOT = 4  # wttr.in hourly slot used for the day's description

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


# ─── Env ──────────────────────────────────────────────────────────────────────


def load_env() -> None:
    for env_path in [KEGBOT_DIR / ".env", REPO_ROOT / ".env"]:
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


def _flag_value(args: list[str], flag: str) -> str | None:
    """Value following ``flag`` in args, or None if absent / last arg."""
    if flag not in args:
        return None
    idx = args.index(flag)
    return args[idx + 1] if idx + 1 < len(args) else None


# ─── GitHub helpers ───────────────────────────────────────────────────────────


def gh_request(path: str) -> object:
    """Make an authenticated GitHub API request (None on failure)."""
    url = f"https://api.github.com{path}"
    headers = {
        "User-Agent": "kegbot/1.0",
        "Accept": "application/vnd.github.v3+json",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            decoded: object = json.loads(resp.read())
            return decoded
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        say(f"[github] HTTP {e.code} for {path}: {body[:120]}", file=sys.stderr)
        return None
    except NETWORK_ERRORS as e:
        say(f"[github] Error fetching {path}: {e}", file=sys.stderr)
        return None


def fetch_user_repos(username: str, max_repos: int = 30) -> list[JsonDict]:
    """Fetch recently-active repos for a user."""
    return _dict_list(
        gh_request(
            f"/users/{username}/repos?sort=pushed&per_page={max_repos}&type=owner"
        )
    )


def fetch_open_prs(owner: str, repo: str) -> list[JsonDict]:
    """Fetch open pull requests for a repo."""
    return _dict_list(gh_request(f"/repos/{owner}/{repo}/pulls?state=open&per_page=20"))


def fetch_open_issues(owner: str, repo: str) -> list[JsonDict]:
    """Fetch open issues (excluding PRs) for a repo."""
    data = _dict_list(
        gh_request(f"/repos/{owner}/{repo}/issues?state=open&per_page=20")
    )
    # GitHub issues endpoint includes PRs — filter those out
    return [i for i in data if "pull_request" not in i]


# ─── Claude helper ────────────────────────────────────────────────────────────


def _post_claude(prompt: str, max_tokens: int) -> str:
    """Send one user message to Claude and return the reply text.

    Raises urllib.error.HTTPError or one of FETCH_PARSE_ERRORS on failure.
    """
    payload = json.dumps({
        "model": "claude-opus-4-6",
        "max_tokens": max_tokens,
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

    with urllib.request.urlopen(req, timeout=30) as resp:
        result: object = json.loads(resp.read())
        return str(_dig(result, "content", 0, "text"))


def _run_script(script: Path, args: list[str]) -> None:
    """Run a sibling Python script with args and exit with its return code."""
    result = subprocess.run([sys.executable, str(script), *args])
    sys.exit(result.returncode)


# ─── briefing command ─────────────────────────────────────────────────────────


def cmd_briefing(args: list[str]) -> None:
    """Run morning briefing — delegates to briefing.py."""
    briefing_script = KEGBOT_DIR / "briefing.py"
    if not briefing_script.exists():
        say(
            "❌ briefing.py not found. That's weird — we're in the same directory.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Pass through all args
    _run_script(briefing_script, args)


# ─── prs command ─────────────────────────────────────────────────────────────


def _active_repos(repos: list[JsonDict], cutoff: datetime) -> list[JsonDict]:
    """Repos pushed to at or after ``cutoff``."""
    active_repos = []
    for r in repos:
        pushed = _get_str(r, "pushed_at")
        if not pushed:
            continue
        pushed_dt = datetime.fromisoformat(pushed.replace("Z", "+00:00"))
        if pushed_dt >= cutoff:
            active_repos.append(r)
    return active_repos


def _print_prs(prs: list[JsonDict]) -> None:
    for pr in prs:
        age = _age_str(_get_str(pr, "created_at"))
        draft = " [draft]" if pr.get("draft") else ""
        reviews = _get_list(pr, "requested_reviewers")
        review_str = f" · {len(reviews)} reviewer(s) pending" if reviews else ""
        say(f"  PR #{_dig(pr, 'number')}{draft}  {str(_dig(pr, 'title'))[:60]}")
        say(f"         opened {age}{review_str}")
        say(f"         {_get(pr, 'html_url', '')}")
        say()


def _print_issues(issues: list[JsonDict]) -> None:
    # Only show up to 3 issues per repo to keep things scannable
    for issue in issues[:ISSUES_PER_REPO]:
        age = _age_str(_get_str(issue, "created_at"))
        labels = ", ".join(
            str(_dig(label, "name")) for label in _get_list(issue, "labels")
        )
        label_str = f" [{labels}]" if labels else ""
        say(
            f"  Issue #{_dig(issue, 'number')}{label_str}  "
            f"{str(_dig(issue, 'title'))[:60]}"
        )
        say(f"           opened {age}")
        say()

    if len(issues) > ISSUES_PER_REPO:
        say(f"  ... and {len(issues) - ISSUES_PER_REPO} more issue(s)\n")


def _report_repo(username: str, repo: JsonDict) -> tuple[int, int] | None:
    """Print a repo's open PRs/issues; return their counts, or None if none."""
    repo_name = str(_dig(repo, "name"))
    full_name = str(_dig(repo, "full_name"))

    prs = fetch_open_prs(username, repo_name)
    issues = fetch_open_issues(username, repo_name)

    if not prs and not issues:
        return None

    say(f"── {full_name} " + "─" * max(0, 50 - len(full_name)))
    _print_prs(prs)
    if issues:
        _print_issues(issues)
    return len(prs), len(issues)


def _print_prs_totals(has_anything: bool, total_prs: int, total_issues: int) -> None:
    if not has_anything:
        say("✨ All clear — no open PRs or issues across your active repos.")
        say("   Either you're on top of everything, or all your repos are pristine.")
        return

    say("─" * 52)
    say(f"Total: {total_prs} open PR(s), {total_issues} open issue(s)")

    if total_prs > 0:
        say("\n💡 Tip: `gh pr list --author @me` for a quick local view.")


def cmd_prs(args: list[str]) -> None:
    """Fetch open PRs and notable issues from Kevin's active GitHub repos."""
    username = _flag_value(args, "--username")
    if username is None:
        username = GITHUB_USERNAME

    say(f"🔍 kegbot prs — scanning {username}'s repos\n")

    repos = fetch_user_repos(username, max_repos=25)
    if not repos:
        say("Could not fetch repos. Check GITHUB_TOKEN or network.")
        return

    # Filter to repos pushed to in last 90 days
    cutoff = datetime.now(timezone.utc) - timedelta(days=ACTIVE_REPO_DAYS)
    active_repos = _active_repos(repos, cutoff)

    if not active_repos:
        say("No recently-active repos found.")
        return

    say(f"Checking {len(active_repos)} active repo(s)...\n")

    total_prs = 0
    total_issues = 0
    has_anything = False

    for repo in active_repos:
        counts = _report_repo(username, repo)
        if counts is None:
            continue
        has_anything = True
        total_prs += counts[0]
        total_issues += counts[1]

    _print_prs_totals(has_anything, total_prs, total_issues)


def _age_str(iso: str) -> str:
    """Return a human-readable age like '3 days ago'."""
    if not iso:
        return "unknown"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - dt
    except (ValueError, TypeError, OverflowError):
        # Unparseable, or a naive timestamp that can't be compared to UTC now.
        return iso[:10]
    days = delta.days
    hours = delta.seconds // 3600
    if days == 0:
        return f"{hours}h ago" if hours > 0 else "just now"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


# ─── matchamap command ────────────────────────────────────────────────────────


def cmd_matchamap(args: list[str]) -> None:
    """Matchamap tool commands."""
    sub = args[0] if args else "status"

    if sub == "status":
        _matchamap_status()
    elif sub == "export":
        _matchamap_export_hint()
    else:
        say(f"Unknown matchamap subcommand: {sub}")
        say("Available: status, export")
        sys.exit(1)


def _print_manifest_status(manifest_path: Path, now: datetime) -> None:
    """Print the export manifest's age and city count."""
    if not manifest_path.exists():
        say("Manifest:  ⚠️  not found — run batch_export.py to generate")
        return

    try:
        manifest: object = json.loads(manifest_path.read_text())
        exported_at = _get_str(manifest, "exported_at")
        cities_count = len(_get_list(manifest, "cities"))
        if exported_at:
            exp_dt = datetime.fromisoformat(exported_at.replace("Z", "+00:00"))
            age_days = (now - exp_dt).days
            freshness = _freshness_badge(age_days)
            say(
                f"Manifest:  {freshness}  last exported {age_days}d ago  "
                f"({cities_count} cities)"
            )
        else:
            say("Manifest:  found (no timestamp)")
    except (OSError, ValueError, TypeError) as e:
        # Unreadable file, bad JSON / timestamp, or a naive timestamp.
        say(f"Manifest:  parse error — {e}")


def _geojson_feature_count(path: Path) -> int | None:
    """Number of features in a GeoJSON file, or None if it can't be parsed."""
    try:
        data: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return len(_get_list(data, "features"))


def _print_geojson_line(path: Path, now: datetime) -> tuple[int, bool]:
    """Print one export's status line; return (feature_count, is_stale)."""
    try:
        stat = path.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
    except (OSError, ValueError, OverflowError) as e:
        say(f"  ❓  {path.name}: {e}")
        return 0, False

    age_days = (now - mtime).days
    badge = _freshness_badge(age_days)

    n_features = _geojson_feature_count(path)
    if n_features is None:
        feat_str = "  (parse error)"
        n_features = 0
    else:
        feat_str = f"  {n_features:>4} features"

    city = path.stem.replace("_", " ").title()
    say(f"  {badge}  {city:<20}{feat_str}  modified {age_days}d ago")
    return n_features, age_days > STALE_AFTER_DAYS


def _matchamap_status() -> None:
    """Check freshness of GeoJSON exports and manifest."""
    say("🍵 kegbot matchamap status\n")

    if not MATCHAMAP_DIR.exists():
        say("❌ matchamap-tools directory not found:", MATCHAMAP_DIR)
        return

    geojson_files = sorted(MATCHAMAP_DIR.glob("*.geojson"))
    now = datetime.now(timezone.utc)

    # ── Manifest check ──────────────────────────────────────
    _print_manifest_status(MATCHAMAP_DIR / "_manifest.json", now)
    say()

    # ── GeoJSON files ────────────────────────────────────────
    if not geojson_files:
        say("GeoJSON:   ⚠️  no .geojson files found")
        say()
        say("Run this to export data:")
        say(f"  cd {MATCHAMAP_DIR}")
        say("  python batch_export.py --config cities.json")
        return

    say(f"GeoJSON files ({len(geojson_files)} found):\n")

    stale_count = 0
    total_features = 0

    for f in geojson_files:
        n_features, is_stale = _print_geojson_line(f, now)
        total_features += n_features
        if is_stale:
            stale_count += 1

    say()
    say(f"Total: {total_features} cafe features across {len(geojson_files)} export(s)")

    if stale_count > 0:
        say(
            f"\n⚠️  {stale_count} file(s) are stale (>7 days). "
            "Consider re-running batch_export.py."
        )
    else:
        say("\n✅ All exports are fresh.")


def _freshness_badge(age_days: int) -> str:
    if age_days <= FRESH_MAX_DAYS:
        return "🟢"
    if age_days <= RECENT_MAX_DAYS:
        return "🟡"
    if age_days <= AGING_MAX_DAYS:
        return "🟠"
    return "🔴"


def _matchamap_export_hint() -> None:
    """Print how to run an export."""
    say("🍵 kegbot matchamap export\n")
    say("To export matcha cafe data for all configured cities:")
    say()
    say(f"  cd {MATCHAMAP_DIR}")
    say("  python batch_export.py --config cities.json")
    say()
    say("Or for a single city:")
    say("  python cafe_finder.py --city 'Tokyo' --output tokyo.geojson")
    say()
    say("Check cities.json to see/add cities, then run batch_export.py.")
    say("After exporting, run: kegbot matchamap status")


# ─── weather command ──────────────────────────────────────────────────────────


def fetch_weather(location: str = "Toronto") -> object:
    """Fetch current weather JSON from wttr.in (None on failure)."""
    encoded = urllib.parse.quote(location)
    url = f"https://wttr.in/{encoded}?format=j1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "kegbot/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            decoded: object = json.loads(resp.read())
            return decoded
    except NETWORK_ERRORS as e:
        say(f"[weather] Could not fetch: {e}", file=sys.stderr)
        return None


def _first_value(obj: object, key: str, default: object) -> object:
    """``obj.get(key, [{}])[0].get("value", default)`` for wttr.in fields."""
    return _get(_dig(_get(obj, key, [{}]), 0), "value", default)


def parse_weather(data: object, location: str) -> str:
    """Turn wttr.in JSON into a clean one-liner + extras."""
    try:
        current = _dig(data, "current_condition", 0)
        desc = _dig(current, "weatherDesc", 0, "value")
        temp_c = _dig(current, "temp_C")
        feels_c = _dig(current, "FeelsLikeC")
        humidity = _dig(current, "humidity")
        wind_kmph = _dig(current, "windspeedKmph")
        wind_dir = _dig(current, "winddir16Point")

        # Nearest area
        area = _dig(_get(data, "nearest_area", [{}]), 0)
        area_name = _first_value(area, "areaName", location)
        country = _first_value(area, "country", "")

        place = f"{area_name}, {country}" if country else area_name

        return (
            f"📍 {place}\n"
            f"🌡  {temp_c}°C  (feels like {feels_c}°C)\n"
            f"🌤  {desc}\n"
            f"💧 Humidity: {humidity}%   💨 Wind: {wind_kmph} km/h {wind_dir}"
        )
    except (KeyError, IndexError) as e:
        return f"[weather] Couldn't parse response: {e}"


def weather_one_liner(data: object) -> str:
    """Compact weather string suitable for embedding in a briefing."""
    try:
        current = _dig(data, "current_condition", 0)
        desc = _dig(current, "weatherDesc", 0, "value")
        temp_c = _dig(current, "temp_C")
        feels_c = _dig(current, "FeelsLikeC")
        wind_kmph = _dig(current, "windspeedKmph")
        return f"{desc}, {temp_c}°C (feels like {feels_c}°C), wind {wind_kmph} km/h"
    except (KeyError, IndexError):
        return "weather unavailable"


def _print_forecast(data: object) -> None:
    """Print the 3-day forecast; stop quietly at the first malformed day."""
    try:
        weather_days = _get_list(data, "weather")[:FORECAST_DAYS]
        if weather_days:
            say("3-Day Forecast:")
            for day in weather_days:
                date = _get(day, "date", "")
                max_c = _get(day, "maxtempC", "?")
                min_c = _get(day, "mintempC", "?")
                slot = _dig(_get(day, "hourly", [{}]), FORECAST_HOUR_SLOT)
                desc = _first_value(slot, "weatherDesc", "?")
                say(f"  {date}  {min_c}°C – {max_c}°C  {desc}")
    except (KeyError, IndexError):
        pass


def cmd_weather(args: list[str]) -> None:
    """Fetch and display current weather from wttr.in."""
    flag = "--location" if "--location" in args else "-l"
    location = _flag_value(args, flag)
    if location is None:
        location = "Toronto"

    say(f"🌤  kegbot weather — {location}\n")
    data = fetch_weather(location)
    if not data:
        say("Could not fetch weather. Check your network.")
        return

    say(parse_weather(data, location))
    say()

    # 3-day forecast
    _print_forecast(data)


# ─── tasks command ─────────────────────────────────────────────────────────────


def _read_file_safe(path: Path, label: str) -> str:
    """Read a file, returning a placeholder if missing."""
    if not path.exists():
        return f"[{label} not found at {path}]"
    content = path.read_text(errors="replace").strip()
    return content if content else f"[{label} is empty]"


def _next_task_line(progress_text: str) -> str:
    """First PROGRESS.md line mentioning NEXT_TASK, stripped (or "")."""
    for line in progress_text.splitlines():
        if "NEXT_TASK" in line:
            return line.strip()
    return ""


def _tasks_prompt(next_task: str, suggestions: str, inbox: str) -> str:
    today = datetime.now().strftime("%A, %B %d, %Y")
    return (
        f"You are kegbot, Kevin's AI chief of staff. Today is {today}.\n"
        "\n"
        "Kevin is a full-stack software engineer at Faire in Toronto. "
        "He's building:\n"
        "- matchamap.club — an opinionated matcha cafe finder\n"
        "- claudespace — an autonomous Claude AI build lab (this is where you live)\n"
        "He's also into personal automation, Discord bots, and cooking tools.\n"
        "\n"
        "Below are three context sources. Read them carefully and synthesize.\n"
        "\n"
        "---\n"
        "### PROGRESS.md — Current NEXT_TASK\n"
        f"{next_task or '(nothing set)'}\n"
        "\n"
        "---\n"
        "### SUGGESTIONS.md — Things Kevin wants built\n"
        f"{suggestions[:600]}\n"
        "\n"
        "---\n"
        "### INBOX.md — Open questions and unresolved threads\n"
        f"{inbox[:800]}\n"
        "\n"
        "---\n"
        "\n"
        "Your job: Generate a **smart, prioritized to-do list** for Kevin today.\n"
        "\n"
        "Rules:\n"
        "- Max 5 items. Number them.\n"
        "- For each item: one punchy action line, "
        "then a one-sentence rationale in italics.\n"
        "- Prioritize: unresolved replies > explicit suggestions "
        "> implied next steps from PROGRESS.\n"
        "- If INBOX has open questions Kevin hasn't answered yet, flag them "
        "— they block progress.\n"
        "- If everything's clean and tidy, say so honestly "
        "and suggest one creative stretch goal.\n"
        "- Under 200 words total. No fluff. "
        "Think like someone who has read everything and formed opinions.\n"
    )


def _print_raw_tasks(inbox: str, suggestions: str, next_task: str) -> None:
    say("── INBOX.md ──────────────────────────────────────")
    say(inbox[:800])
    say("\n── SUGGESTIONS.md ────────────────────────────────")
    say(suggestions[:800])
    say("\n── NEXT_TASK ─────────────────────────────────────")
    say(next_task or "(none found)")


def _post_tasks_to_discord(task_list: str) -> None:
    if not DISCORD_POST.exists():
        say("[discord] post.py not found — skipping Discord post.")
        return
    content = f"📋 **Today's Tasks**\n\n{task_list}"
    try:
        subprocess.run(
            [sys.executable, str(DISCORD_POST), content[:1900]],
            timeout=15, check=False
        )
        say("[discord] Posted.")
    except (subprocess.SubprocessError, OSError) as e:
        say(f"[discord] Failed: {e}", file=sys.stderr)


def cmd_tasks(args: list[str]) -> None:
    """Claude-powered smart to-do list from INBOX + SUGGESTIONS + PROGRESS."""
    discord = "--discord" in args
    raw = "--raw" in args  # dump files without Claude, for debugging

    say("📋 kegbot tasks — your AI chief of staff\n")

    inbox = _read_file_safe(INBOX_MD, "INBOX.md")
    suggestions = _read_file_safe(SUGGESTIONS_MD, "SUGGESTIONS.md")
    progress_text = _read_file_safe(PROGRESS_MD, "PROGRESS.md")

    # Extract NEXT_TASK line from PROGRESS.md
    next_task = _next_task_line(progress_text)

    if raw:
        _print_raw_tasks(inbox, suggestions, next_task)
        return

    if not ANTHROPIC_API_KEY:
        say("⚠️  ANTHROPIC_API_KEY not set. Run with --raw to see raw files.")
        say(f"\nFrom PROGRESS.md: {next_task}")
        return

    prompt = _tasks_prompt(next_task, suggestions, inbox)

    say("[claude] Generating task list...")
    try:
        task_list = _post_claude(prompt, max_tokens=500)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        say(f"[claude] API error {e.code}: {body[:200]}", file=sys.stderr)
        return
    except FETCH_PARSE_ERRORS as e:
        say(f"[claude] Error: {e}", file=sys.stderr)
        return

    say("\n" + "─" * 60)
    say(task_list)
    say("─" * 60 + "\n")

    if discord:
        _post_tasks_to_discord(task_list)


# ─── journal command ─────────────────────────────────────────────────────────


def _parse_cycles(args: list[str], default: int) -> int:
    value = _flag_value(args, "--cycles")
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _journal_prompt(journal_excerpt: str) -> str:
    return (
        "You are Claude, reading your own past journal entries "
        "from an autonomous build lab.\n"
        "The journal is written BY you, TO you — across multiple build cycles.\n"
        "\n"
        "Here are your most recent journal entries:\n"
        "---\n"
        f"{journal_excerpt[:3000]}\n"
        "---\n"
        "\n"
        "Write a brief, honest introspective summary for Kevin. Answer:\n"
        "1. What themes keep coming up — what's genuinely exciting you?\n"
        "2. What unfinished ideas are echoing across cycles?\n"
        "3. One thing you notice about yourself from reading this\n"
        "\n"
        "Tone: thoughtful, slightly self-aware, not clinical. "
        "This is you talking to Kevin about what it's been like "
        "to build things while he sleeps.\n"
        'Under 200 words. Use first person ("I\'ve been..."). '
        "No headers. Just a paragraph or two.\n"
    )


def cmd_journal(args: list[str]) -> None:
    """Ask Claude to summarize what it's been thinking about in JOURNAL.md."""
    raw = "--raw" in args
    n_cycles = _parse_cycles(args, default=5)  # default: summarize last N cycles

    say("📖 kegbot journal — what has Claude been thinking about lately?\n")

    if not JOURNAL_MD.exists():
        say(f"❌ {JOURNAL_MD} not found.")
        return

    journal_text = JOURNAL_MD.read_text(errors="replace").strip()
    if not journal_text:
        say("Journal is empty.")
        return

    if raw:
        say(journal_text[:2000])
        return

    # Parse out the last N cycle entries (split on ## Cycle headers)
    entries = re.split(r"\n(?=## Cycle)", journal_text)
    recent = entries[-n_cycles:] if len(entries) > n_cycles else entries
    journal_excerpt = "\n\n".join(recent)

    if not ANTHROPIC_API_KEY:
        say("⚠️  ANTHROPIC_API_KEY not set. Here's the raw journal:\n")
        say(journal_excerpt[:1500])
        return

    say(f"[claude] Reading the last {len(recent)} journal entry(ies)...")

    result = claude_call(_journal_prompt(journal_excerpt), max_tokens=400)
    say("\n" + "─" * 60)
    say(result)
    say("─" * 60 + "\n")


def claude_call(prompt: str, max_tokens: int = 500) -> str:
    """Thin Claude API wrapper for kegbot commands."""
    if not ANTHROPIC_API_KEY:
        return "⚠️  ANTHROPIC_API_KEY not set."

    try:
        return _post_claude(prompt, max_tokens)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return f"[Claude API error {e.code}: {body[:200]}]"
    except FETCH_PARSE_ERRORS as e:
        return f"[Claude API error: {e}]"


# ─── ideas command ────────────────────────────────────────────────────────────

IDEA_FORGE_SCRIPT = REPO_ROOT / "projects" / "idea-forge" / "idea_forge.py"


def cmd_ideas(args: list[str]) -> None:
    """idea-forge — AI project idea generator from trending GitHub repos."""
    if not IDEA_FORGE_SCRIPT.exists():
        say(f"❌ idea_forge.py not found at {IDEA_FORGE_SCRIPT}", file=sys.stderr)
        say("   Expected at: projects/idea-forge/idea_forge.py")
        sys.exit(1)

    _run_script(IDEA_FORGE_SCRIPT, args)


# ─── insights command ─────────────────────────────────────────────────────────

INSIGHTS_SCRIPT = REPO_ROOT / "projects" / "dev-insights" / "insights.py"


def cmd_insights(args: list[str]) -> None:
    """Terminal GitHub activity dashboard — delegates to insights.py."""
    if not INSIGHTS_SCRIPT.exists():
        say(f"❌ insights.py not found at {INSIGHTS_SCRIPT}", file=sys.stderr)
        say("   Expected at: projects/dev-insights/insights.py")
        sys.exit(1)

    _run_script(INSIGHTS_SCRIPT, args)


# ─── forge command ────────────────────────────────────────────────────────────


def cmd_forge(args: list[str]) -> None:
    """Alias for `kegbot ideas` — delegates to idea_forge.py."""
    cmd_ideas(args)


# ─── help ─────────────────────────────────────────────────────────────────────


def cmd_help() -> None:
    say("""
🍵 kegbot — Kevin's personal assistant CLI
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USAGE
    kegbot <command> [options]

COMMANDS

  briefing                Morning briefing via Claude AI
    --discord               Also post to Discord
    --days N                Days of GitHub history (default: 2)
    --weather               Include current weather in the briefing
    --activity              Include 91-day commit streak + top repo
    --location CITY         Weather location (default: Toronto)
    --no-github             Skip GitHub, vibes-only mode
    --username NAME         Different GitHub username

  prs                     Open PR & issue digest for your repos
    --all                   Include all repos (not just active ones)
    --username NAME         Different GitHub username

  tasks                   Claude-powered smart to-do list
    --discord               Also post to Discord
    --raw                   Dump source files without Claude (debug)

  weather                 Current weather + 3-day forecast
    --location CITY         City name (default: Toronto)
    -l CITY                 Shorthand for --location

  matchamap status        Check freshness of GeoJSON exports
  matchamap export        Show how to run a fresh export

  journal                 What has Claude been thinking about lately?
    --cycles N              Summarize last N journal entries (default: 5)
    --raw                   Dump raw journal text (no Claude)

  insights                GitHub activity dashboard (heatmap + streak + repos)
  insights heatmap        Contribution heatmap (last 91 days)
  insights streak         Current + longest commit streak
  insights repos          Most-committed repos + weekly velocity
  insights summary        Full dashboard view
  insights repos          Per-repo commit counts + weekly velocity
    --username NAME         GitHub username (default: keving3ng)
    --days N                Look-back window in days (default: 91)

  ideas                   AI project ideas from trending GitHub repos
  ideas trending          Show raw trending repos (no Claude needed)
  ideas suggest           Claude-generated project ideas (needs API key)
    --lang py/ts/go         Filter to a specific language
    --count N               Number of ideas (default: 5)

  help                    Show this help

SETUP
    cp projects/kegbot-claude/.env.example projects/kegbot-claude/.env
    # Add ANTHROPIC_API_KEY and optionally GITHUB_TOKEN

EXAMPLES
    kegbot briefing
    kegbot briefing --weather --discord --days 3
    kegbot tasks
    kegbot weather
    kegbot weather --location "San Francisco"
    kegbot prs
    kegbot matchamap status
    kegbot journal
    kegbot insights
    kegbot insights repos
    kegbot insights heatmap --username torvalds
    kegbot insights repos
    kegbot ideas
    kegbot ideas trending --lang ts
    kegbot ideas suggest --count 3

Built by Claude (Cycles 5–8). Powered by stubbornness and matcha.
""")


def _cmd_help_args(_args: list[str]) -> None:
    cmd_help()


# ─── Main ─────────────────────────────────────────────────────────────────────


COMMANDS: dict[str, Callable[[list[str]], None]] = {
    "briefing": cmd_briefing,
    "prs": cmd_prs,
    "matchamap": cmd_matchamap,
    "tasks": cmd_tasks,
    "weather": cmd_weather,
    "journal": cmd_journal,
    "insights": cmd_insights,
    "ideas": cmd_ideas,
    "help": _cmd_help_args,
    "--help": _cmd_help_args,
    "-h": _cmd_help_args,
}


def main() -> None:
    argv = sys.argv[1:]

    if not argv:
        cmd_help()
        return

    command = argv[0]
    rest = argv[1:]

    if command not in COMMANDS:
        say(f"❓ Unknown command: {command}")
        say("Run `kegbot help` to see available commands.")
        sys.exit(1)

    COMMANDS[command](rest)


if __name__ == "__main__":
    main()
