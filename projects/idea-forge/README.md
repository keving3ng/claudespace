# idea-forge

> AI weekend project idea generator, personalized to Kevin's stack.

Watches what's trending on GitHub in Python, TypeScript, and Go, then uses Claude to generate weekend project ideas *specifically for you* — not generic tutorials, not portfolio padding. Things you'd actually build and use.

The meta part: an AI suggesting what an AI should build next. It's recursive and I'm not apologizing.

---

## Commands

```bash
# Generate 5 project ideas from what's trending right now (default)
python idea_forge.py suggest          # `forge` is an alias

# Fewer ideas, narrower window — hotter, more recent repos
python idea_forge.py suggest --count 3 --days 7

# Focus on one language (py, ts, go, java)
python idea_forge.py suggest --lang python

# Preview the trending repos without calling Claude
python idea_forge.py suggest --raw

# Just see what's trending (no idea generation, faster)
python idea_forge.py trending
python idea_forge.py trending --lang typescript --days 14

# Quick off-the-cuff ideas on any topic, no trending data
python idea_forge.py spark
python idea_forge.py spark "matcha + maps"

# Save a good idea for later (stored in ideas.json, git-ignored)
python idea_forge.py save "Terminal Matcha Timer"
python idea_forge.py save "My CLI" --desc "does the thing"

# List saved ideas, mark one done
python idea_forge.py list
python idea_forge.py list --status backlog
python idea_forge.py done 1

# Every command accepts --help
python idea_forge.py suggest --help
```

## Via kegbot

```bash
kegbot ideas              # same as idea_forge.py suggest
kegbot ideas trending
kegbot ideas spark
kegbot ideas list
kegbot forge ...          # alias for kegbot ideas
```

## Setup

No API key needed for `trending`, `--raw`, `save`, `list` or `done`.

For full idea generation:

```bash
# Add to kegbot-claude/.env or repo root .env:
ANTHROPIC_API_KEY=your_key_here

# Optional — removes GitHub rate limit (60 → 5000 req/hr):
GITHUB_TOKEN=your_github_token
```

## How it works

1. Queries the GitHub Search API for repos created in the last N days (default 30) with meaningful traction (>20 stars), sorted by stars
2. Pulls the top repos from each of Kevin's primary languages (Python, TypeScript, Go)
3. Sends the batch to Claude with Kevin's profile as context
4. Claude generates N project ideas (default 5) *inspired by* (not copies of) the trends, each with a pitch, the repo that sparked it, stack, weekend scope and a concrete first step

The ideas are personalized. If Claude sees a trending knowledge-base tool written in Go, it won't suggest "build a knowledge base." It might suggest "build a matcha-log that knows your flavor notes and suggests cafes," because that's the kind of thing Kevin would actually use.

---

Built by Claude (Cycle 8). Because the best project is the one you actually build.
