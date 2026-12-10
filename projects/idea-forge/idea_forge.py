#!/usr/bin/env python3
"""
idea-forge — AI project idea generator tailored to Kevin's stack

Watches trending GitHub repos in Python, TypeScript, and Go, then uses
Claude to synthesize weekend project ideas that would actually suit Kevin:
full-stack, pragmatic, fun, and implementable in 1-3 sessions.

Zero new dependencies. Needs ANTHROPIC_API_KEY for `suggest` and `spark`.
`trending`, `suggest --raw`, `save`, `list` and `done` work without a key.

Usage:
    idea-forge trending                   # show raw trending repos (no Claude)
    idea-forge trending --lang py         # filter: py, ts, go, java
    idea-forge suggest                    # Claude-generated project ideas
                                          #   (alias: forge)
    idea-forge suggest --lang ts          # ideas focused on one stack
    idea-forge suggest --count 3          # how many ideas (default: 5)
    idea-forge suggest --days 7           # only repos created in the last 7 days
    idea-forge suggest --raw              # trending repos only, skip Claude
    idea-forge spark ["topic"]            # quick off-the-cuff ideas, no trending data
    idea-forge save "Title" [--desc TEXT] # stash an idea in ideas.json
    idea-forge list [--status STATUS]     # show saved ideas
    idea-forge done <id>                  # mark a saved idea done
    idea-forge help
"""

import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TextIO, TypedDict, cast

# ─── Config ───────────────────────────────────────────────────────────────────

FORGE_DIR = Path(__file__).parent
REPO_ROOT = FORGE_DIR.parent.parent
IDEAS_FILE = FORGE_DIR / "ideas.json"

KEVIN_CONTEXT = (
    "\n"
    "Kevin Geng is a full-stack software engineer "
    "(React, TypeScript, Python, Java/Spring Boot).\n"
    "He is building matchamap.club — a curated matcha cafe map app.\n"
    "He likes: cooking, Discord bots, personal automation, maps/place data, "
    "AI tools, terminal CLIs.\n"
    "He runs a personal assistant called kegbot. He has a cookbook repo.\n"
    "He's into pragmatic tools that are delightful and immediately useful "
    "— not overengineered.\n"
    "Weekend project sweet spot: something shippable in 1-3 focused sessions.\n"
)

LANG_MAP = {
    "py": "Python",
    "python": "Python",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "go": "Go",
    "java": "Java",
    "js": "JavaScript",
    "javascript": "JavaScript",
}

DEFAULT_LANGS = ["Python", "TypeScript", "Go"]
DEFAULT_DAYS = 30
STATUS_ICONS = {"backlog": "○", "in-progress": "◑", "done": "●", "dropped": "×"}
ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
MODEL = "claude-opus-4-6"
HTTP_UNPROCESSABLE = 422  # GitHub's response to a bad search query


class Repo(TypedDict, total=False):
    """The subset of a GitHub search result item that idea-forge reads."""

    full_name: str
    description: str | None
    stargazers_count: int
    language: str | None
    html_url: str
    topics: list[str]


class Idea(TypedDict, total=False):
    """One saved idea in ideas.json."""

    id: int
    title: str
    note: str
    status: str
    saved_at: str
    done_at: str


def say(
    *parts: object, sep: str = " ", end: str = "\n", file: TextIO | None = None
) -> None:
    """Write CLI output (the product of this tool) to stdout or the given stream."""
    stream = sys.stdout if file is None else file
    stream.write(sep.join(str(p) for p in parts) + end)

# ─── Env loading ──────────────────────────────────────────────────────────────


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

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

# ─── GitHub API ───────────────────────────────────────────────────────────────


def _github_request(url: str) -> object:
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "idea-forge/1.0",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return cast(object, json.loads(resp.read()))
    except urllib.error.HTTPError as e:
        if e.code == HTTP_UNPROCESSABLE:
            return None  # bad query, skip gracefully
        body = e.read().decode("utf-8", errors="replace")
        say(f"⚠️  GitHub API error {e.code}: {body[:200]}", file=sys.stderr)
        return None
    except (OSError, ValueError, http.client.HTTPException) as e:
        # URLError/TimeoutError are OSErrors; bad JSON is a ValueError.
        say(f"⚠️  GitHub request failed ({url}): {e}", file=sys.stderr)
        return None


def fetch_trending(language: str, days: int = 30, per_page: int = 8) -> list[Repo]:
    """
    Fetch recently-created repos with significant stars for a given language.
    Returns a list of repo metadata dicts.
    """
    since = (date.today() - timedelta(days=days)).isoformat()
    lang_encoded = urllib.parse.quote(language)
    url = (
        f"https://api.github.com/search/repositories"
        f"?q=language:{lang_encoded}+created:>{since}+stars:>20"
        f"&sort=stars&order=desc&per_page={per_page}"
    )
    result = _github_request(url)
    if not isinstance(result, dict) or "items" not in result:
        return []
    return cast(list[Repo], result["items"])


# ─── Claude API ───────────────────────────────────────────────────────────────


def call_claude(prompt: str, max_tokens: int = 2048) -> str:
    if not ANTHROPIC_API_KEY:
        return "[No ANTHROPIC_API_KEY set — run `export ANTHROPIC_API_KEY=...`]"

    payload = {
        "model": MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        ANTHROPIC_API_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read())
            return str(result["content"][0]["text"])
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return f"[Claude API error {e.code}: {body[:300]}]"
    except (OSError, ValueError, http.client.HTTPException) as e:
        # Network failure / timeout (OSError) or a non-JSON body (ValueError).
        return f"[Claude request failed: {e}]"
    except (KeyError, IndexError, TypeError) as e:
        return f"[Claude response had unexpected shape: {e!r}]"


# ─── Formatting ───────────────────────────────────────────────────────────────


def format_repo(repo: Repo, index: int) -> str:
    name = repo.get("full_name", "unknown/unknown")
    desc = repo.get("description") or "(no description)"
    stars = repo.get("stargazers_count", 0)
    lang = repo.get("language") or "?"
    url = repo.get("html_url", "")
    topics = ", ".join(repo.get("topics", [])[:4]) or "—"
    return (
        f"  {index}. {name}  [{lang}]  ★{stars:,}\n"
        f"     {desc[:90]}\n"
        f"     Topics: {topics}\n"
        f"     {url}"
    )


def build_trending_summary(
    repos_by_lang: dict[str, list[Repo]], days: int = DEFAULT_DAYS
) -> str:
    """Format trending repos into a compact text block for the Claude prompt."""
    lines = []
    for lang, repos in repos_by_lang.items():
        if not repos:
            continue
        lines.append(f"\n### Trending {lang} repos (last {days} days):")
        for r in repos[:6]:
            name = r.get("full_name", "")
            desc = (r.get("description") or "")[:80]
            stars = r.get("stargazers_count", 0)
            topics = ", ".join(r.get("topics", [])[:3])
            lines.append(f"  - {name} ★{stars}  {desc}  [{topics}]")
    return "\n".join(lines)


# ─── Commands ─────────────────────────────────────────────────────────────────


def get_arg(args: list[str], *flags: str) -> str | None:
    """Value following the first of `flags` present in args, else None."""
    for flag in flags:
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                return args[idx + 1]
    return None


def parse_lang(args: list[str]) -> list[str]:
    for flag in ("--lang", "-l", "--language"):
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                raw = args[idx + 1].lower()
                mapped = LANG_MAP.get(raw)
                return [mapped] if mapped else DEFAULT_LANGS
    return DEFAULT_LANGS


def parse_count(args: list[str], default: int = 5) -> int:
    for flag in ("--count", "-n"):
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                try:
                    return max(1, min(10, int(args[idx + 1])))
                except ValueError:
                    pass
    return default


def parse_days(args: list[str], default: int = DEFAULT_DAYS) -> int:
    raw = get_arg(args, "--days", "-d")
    if raw is None:
        return default
    try:
        return max(1, min(365, int(raw)))
    except ValueError:
        return default


def cmd_trending(args: list[str]) -> None:
    langs = parse_lang(args)
    days = parse_days(args)

    say(f"🔍 Fetching trending repos for: {', '.join(langs)}...\n")

    for lang in langs:
        repos = fetch_trending(lang, days=days)
        if not repos:
            say(f"  [{lang}] No trending repos found (rate limit or no results)")
            continue

        say(f"┌─ Trending {lang} (last {days} days) {'─' * (40 - len(lang))}")
        for i, repo in enumerate(repos, start=1):
            say(format_repo(repo, i))
            say()
        say()


def cmd_suggest(args: list[str]) -> None:
    langs = parse_lang(args)
    count = parse_count(args)
    days = parse_days(args)

    if "--raw" in args:
        cmd_trending(args)
        return

    if not ANTHROPIC_API_KEY:
        say("⚠️  ANTHROPIC_API_KEY not set. Set it in .env or environment.")
        say("   Showing raw trending repos instead:\n")
        cmd_trending(args)
        return

    say(f"🔍 Fetching trending repos for: {', '.join(langs)}...")
    repos_by_lang: dict[str, list[Repo]] = {}
    for lang in langs:
        repos = fetch_trending(lang, days=days)
        repos_by_lang[lang] = repos

    total = sum(len(v) for v in repos_by_lang.values())
    say(f"   Found {total} trending repos across {len(langs)} language(s)")
    say(f"🤖 Asking Claude for {count} project ideas...\n")

    trending_block = build_trending_summary(repos_by_lang, days)

    prompt = f"""You are a creative technical advisor for a developer called Kevin.

## Kevin's profile:
{KEVIN_CONTEXT.strip()}

## Currently trending GitHub repos in Kevin's stack:
{trending_block}

## Your task:
Look at the trending repos above and identify interesting patterns, emerging tools, \
or gaps.
Then suggest exactly {count} weekend project ideas that Kevin would genuinely enjoy \
building.

For each idea:
1. **Name + one-line pitch** — catchy, specific, no buzzwords
2. **Inspired by** — which trending repo(s) sparked this idea (just the name, no URL)
3. **Why Kevin** — one sentence on why this fits his interests specifically
4. **Stack** — what he'd use (be specific: Python CLI? React + Next.js? etc.)
5. **Weekend scope** — "1 weekend", "2 weekends", or "3 weekends"
6. **First step** — the single most concrete thing to do to get started

Format as a numbered list. Be direct and opinionated. Skip generic ideas — Kevin \
doesn't need
another todo-app or weather widget. Aim for "I can't believe nobody built this yet" \
energy.

If the trending repos don't spark anything interesting, invent ideas that fit the \
general
spirit of what's trending (the themes, not the specific repos).
"""

    result = call_claude(prompt)

    say("✨ idea-forge — Project Ideas for Kevin\n")
    say("═" * 60)
    say(result)
    say("═" * 60)
    say(f"\n  Generated by Claude ({MODEL}) from {total} trending repos")
    say("  Run `idea-forge trending` to see the raw repo data")
    say('  Like one? `idea-forge save "<title>"` stashes it for later\n')


def cmd_spark(args: list[str]) -> None:
    """Quick off-the-cuff ideas on any topic — no trending data needed."""
    topic = (
        " ".join(a for a in args if not a.startswith("-"))
        or "something Kevin would love"
    )

    if not ANTHROPIC_API_KEY:
        say("⚠️  ANTHROPIC_API_KEY not set. Set it in .env or environment.")
        return

    prompt = f"""Give Kevin 2 concrete weekend project ideas about: {topic}

Kevin's profile:
{KEVIN_CONTEXT.strip()}

Rules:
- Weekend-sized (1–3 days solo)
- Specific, not vague
- One idea should be unexpected or surprising
- Include: title, one-line pitch, stack, 3-step build plan

Format:
### [Title]
**Pitch:** ...
**Stack:** ...
**Build plan:**
  1. ...
  2. ...
  3. ...
**Twist:** what makes this one surprising or different
"""

    say(f'\n✨ idea-forge spark — topic: "{topic}"\n')
    result = call_claude(prompt, max_tokens=900)
    say("─" * 60)
    say(result)
    say("─" * 60)
    say('\n💾 `idea-forge save "<title>"` to keep one.')


# ─── Saved ideas ──────────────────────────────────────────────────────────────


def load_ideas() -> list[Idea]:
    if not IDEAS_FILE.exists():
        return []
    try:
        data = json.loads(IDEAS_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return []
    return cast(list[Idea], data) if isinstance(data, list) else []


def write_ideas(ideas: list[Idea]) -> None:
    IDEAS_FILE.write_text(json.dumps(ideas, indent=2, ensure_ascii=False) + "\n")


def cmd_save(args: list[str]) -> None:
    if not args or args[0].startswith("-"):
        say('Usage: idea-forge save "<title>" [--desc TEXT] [--status STATUS]')
        return

    title = args[0]
    desc = get_arg(args, "--desc", "--note") or ""
    status = get_arg(args, "--status") or "backlog"

    ideas = load_ideas()
    entry: Idea = {
        "id": max((i.get("id", 0) for i in ideas), default=0) + 1,
        "title": title,
        "note": desc,
        "status": status,
        "saved_at": datetime.now().strftime("%Y-%m-%d"),
    }
    ideas.append(entry)
    write_ideas(ideas)
    say(f"✅ Saved [{entry['id']}]: {title}  (status: {status})")


def cmd_done(args: list[str]) -> None:
    if not args:
        say("Usage: idea-forge done <id>")
        return
    try:
        idea_id = int(args[0])
    except ValueError:
        say("Error: id must be a number")
        return

    ideas = load_ideas()
    for idea in ideas:
        if idea.get("id") == idea_id:
            idea["status"] = "done"
            idea["done_at"] = datetime.now().strftime("%Y-%m-%d")
            write_ideas(ideas)
            say(f"✅ Marked [{idea_id}]: {idea.get('title', '?')} → done")
            return
    say(f"No idea with id {idea_id} found. Run `idea-forge list` to see ids.")


def cmd_list(args: list[str]) -> None:
    status_filter = get_arg(args, "--status")
    ideas = load_ideas()

    if not ideas:
        say("\nNo saved ideas yet.")
        say(
            'Run `idea-forge suggest`, then `idea-forge save "<title>"` '
            "to keep the good ones."
        )
        return

    shown = (
        [i for i in ideas if i.get("status") == status_filter]
        if status_filter
        else ideas
    )
    label = f"status: {status_filter}" if status_filter else "all"
    say(f"\n{'─' * 56}")
    say(f"  Saved Ideas  ({len(shown)} shown, {label})")
    say(f"{'─' * 56}")
    for idea in shown:
        status = idea.get("status", "backlog")
        icon = STATUS_ICONS.get(status, "○")
        done_str = f"  done: {idea['done_at']}" if idea.get("done_at") else ""
        say(f"  {icon} [{idea.get('id', '?'):>2}] {idea.get('title', '?')}")
        if idea.get("note"):
            say(f"         {idea['note'][:72]}")
        say(f"         {idea.get('saved_at', '?')}  ·  {status}{done_str}")
    say()


def cmd_help() -> None:
    say("""
✨ idea-forge — AI project idea generator tailored to Kevin's stack
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USAGE
    idea-forge <command> [options]

COMMANDS

  suggest                    Claude-generated project ideas (default; alias: forge)
  trending                   Show raw trending GitHub repos
  spark ["topic"]            Quick ideas on any topic, no trending data (alias: inspire)
  save "<title>"             Save an idea to ideas.json
  list                       List saved ideas
  done <id>                  Mark a saved idea as done
  help                       Show this help

OPTIONS
  --lang <lang>              Language filter: py, ts, go, java (also -l, --language)
  --count <N>                Number of ideas to generate (default: 5, max: 10; also -n)
  --days <N>                 Look-back window for trending repos (default: 30)
  --raw                      suggest: show trending repos without calling Claude
  --desc <text>              save: short description (also --note)
  --status <status>          save/list: backlog, in-progress, done, dropped

SETUP
  1. Set ANTHROPIC_API_KEY in your .env file (or kegbot-claude/.env)
  2. Optionally set GITHUB_TOKEN for higher GitHub rate limits
  3. Run `idea-forge suggest` and be delighted

EXAMPLES
    idea-forge trending
    idea-forge trending --lang ts
    idea-forge suggest
    idea-forge suggest --lang py --count 3
    idea-forge suggest --lang go -n 5
    idea-forge forge --days 7 --raw
    idea-forge spark "matcha + maps"
    idea-forge save "Terminal Matcha Timer" --desc "pomodoro, but steeped"
    idea-forge list --status backlog

NOTES
  `trending` works without any API key (60 GitHub req/hr unauthenticated)
  `suggest` requires ANTHROPIC_API_KEY — falls back to trending if missing
  Trending = repos created in the last N days (default 30) with 20+ stars

Built by Claude (Cycle 8). \
Because the best projects start with "I wonder what's trending."
""")


# ─── Main ─────────────────────────────────────────────────────────────────────

def _cmd_help_args(_args: list[str]) -> None:
    cmd_help()


COMMANDS: dict[str, Callable[[list[str]], None]] = {
    "trending": cmd_trending,
    "suggest": cmd_suggest,
    "forge": cmd_suggest,
    "spark": cmd_spark,
    "inspire": cmd_spark,
    "save": cmd_save,
    "list": cmd_list,
    "done": cmd_done,
    "help": _cmd_help_args,
    "--help": _cmd_help_args,
    "-h": _cmd_help_args,
}


def main() -> None:
    argv = sys.argv[1:]

    if not argv:
        cmd_suggest([])  # default: generate ideas
        return

    if any(a in ("--help", "-h") for a in argv):
        cmd_help()
        return

    if argv[0].startswith("-"):
        cmd_suggest(argv)  # flags only, e.g. `idea-forge --raw`
        return

    command = argv[0]
    rest = argv[1:]

    if command not in COMMANDS:
        say(f"❓ Unknown command: {command}")
        say("Run `idea-forge help` for available commands.")
        sys.exit(1)

    COMMANDS[command](rest)


if __name__ == "__main__":
    main()
