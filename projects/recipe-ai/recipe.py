#!/usr/bin/env python3
"""
recipe — AI-powered cooking assistant powered by Claude

Ingredient-based recipe suggestions, recipe scaling, weekly meal planning,
a pantry tracker, and a recipe history log with 5-star ratings.
Zero runtime dependencies beyond stdlib.

Usage:
    recipe suggest chicken lemon capers      # instant suggestions
    recipe suggest --pantry                  # use saved pantry
    recipe suggest --pantry butter garlic    # pantry + extras
    recipe scale 2 < recipe.txt             # double a recipe from stdin
    recipe scale 0.5 < recipe.txt           # halve it
    recipe plan                              # 7-day meal plan + shopping list
    recipe plan --days 5 --servings 2       # 5-day plan for 2 people
    recipe pantry list                       # what's in your pantry
    recipe pantry add chicken eggs lemon     # add ingredients
    recipe pantry remove chicken             # remove an ingredient
    recipe pantry clear                      # start fresh
    recipe history log "Chicken Piccata" 4  # log a recipe with a star rating
    recipe history log "Miso Ramen"         # log without rating (unrated)
    recipe history list                      # see your recipe history
    recipe history top                       # top-rated recipes
    recipe history note "Chicken Piccata" "Add more capers next time"
    recipe help                              # this help text
"""

import http.client
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import NotRequired, TypedDict, cast

# ─── Paths ────────────────────────────────────────────────────────────────────

RECIPE_DIR = Path(__file__).parent
REPO_ROOT = RECIPE_DIR.parent.parent
PANTRY_FILE = RECIPE_DIR / "pantry.json"
HISTORY_FILE = RECIPE_DIR / "history.json"

# ─── Constants ────────────────────────────────────────────────────────────────

DOUBLE_MULTIPLIER = 2
MIN_RATING = 1
MAX_RATING = 5
HISTORY_LIST_LIMIT = 20
# `history rate` / `history note` need: subcommand, recipe name, value
MIN_NAME_VALUE_ARGS = 3


class HistoryEntry(TypedDict):
    """One logged recipe in history.json."""

    recipe: str
    date: NotRequired[str]
    rating: NotRequired[int | None]
    notes: NotRequired[str]


# ─── Output ───────────────────────────────────────────────────────────────────


def say(*parts: object, sep: str = " ", end: str = "\n") -> None:
    """Write CLI output (the product of this tool) to stdout."""
    sys.stdout.write(sep.join(str(p) for p in parts) + end)


# ─── Env ──────────────────────────────────────────────────────────────────────


def load_env() -> None:
    for env_path in [RECIPE_DIR / ".env", REPO_ROOT / ".env",
                     REPO_ROOT / "projects" / "kegbot-claude" / ".env"]:
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(
                        k.strip(), v.strip().strip('"').strip("'")
                    )


load_env()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")


# ─── Claude helper ────────────────────────────────────────────────────────────


def claude(prompt: str, max_tokens: int = 800) -> str:
    """Call Claude API and return the text response."""
    if not ANTHROPIC_API_KEY:
        return "⚠️  ANTHROPIC_API_KEY not set. Add it to .env (or kegbot-claude/.env)."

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

    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            result = json.loads(resp.read())
            return cast(str, result["content"][0]["text"])
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return f"[Claude API error {e.code}: {body[:200]}]"
    except (
        OSError,  # URLError, timeouts, connection resets
        http.client.HTTPException,  # truncated / malformed HTTP response
        ValueError,  # invalid JSON body
        KeyError,
        IndexError,
        TypeError,  # response JSON not shaped like a Messages reply
    ) as e:
        return f"[Claude API error: {e}]"


# ─── Pantry ───────────────────────────────────────────────────────────────────


def _read_json_object(path: Path) -> dict[str, object] | None:
    """Parse a JSON file that should hold an object; None if unreadable."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:  # unreadable file or invalid JSON / encoding
        sys.stderr.write(f"Warning: could not read {path} ({e}); using empty.\n")
        return None
    return cast(dict[str, object], data) if isinstance(data, dict) else None


def load_pantry() -> list[str]:
    if not PANTRY_FILE.exists():
        return []
    data = _read_json_object(PANTRY_FILE)
    if data is None:
        return []
    return cast(list[str], data.get("ingredients", []))


def save_pantry(ingredients: list[str]) -> None:
    PANTRY_FILE.write_text(
        json.dumps({"ingredients": sorted(set(ingredients))}, indent=2)
    )


def cmd_pantry(args: list[str]) -> None:
    sub = args[0] if args else "list"

    if sub == "list":
        pantry = load_pantry()
        if not pantry:
            say(
                "🥡 Pantry is empty. Add ingredients with: "
                "recipe pantry add <ingredient...>"
            )
            return
        say(f"🥡 Pantry ({len(pantry)} ingredient(s)):\n")
        for item in sorted(pantry):
            say(f"  • {item}")
        say()

    elif sub == "add":
        items = [a.lower() for a in args[1:] if a]
        if not items:
            say("Usage: recipe pantry add <ingredient...>")
            return
        pantry = load_pantry()
        before = len(pantry)
        pantry = list(set(pantry) | set(items))
        save_pantry(pantry)
        added = len(pantry) - before
        say(f"✅ Added {added} ingredient(s). Pantry now has {len(pantry)} item(s).")

    elif sub == "remove":
        items = [a.lower() for a in args[1:] if a]
        if not items:
            say("Usage: recipe pantry remove <ingredient...>")
            return
        pantry = load_pantry()
        pantry = [p for p in pantry if p not in items]
        save_pantry(pantry)
        say(f"🗑  Removed. Pantry now has {len(pantry)} item(s).")

    elif sub == "clear":
        save_pantry([])
        say("🗑  Pantry cleared.")

    else:
        say(f"Unknown pantry subcommand: {sub}")
        say("Available: list, add, remove, clear")


# ─── suggest command ──────────────────────────────────────────────────────────


def cmd_suggest(args: list[str]) -> None:
    use_pantry = "--pantry" in args
    extra = [a for a in args if not a.startswith("--")]

    pantry = load_pantry() if use_pantry else []
    all_ingredients = list(set(pantry + [e.lower() for e in extra]))

    if not all_ingredients:
        say("🍳 recipe suggest — what have you got?\n")
        say("Usage:")
        say("  recipe suggest chicken lemon capers")
        say("  recipe suggest --pantry              # use saved pantry")
        say("  recipe suggest --pantry olive-oil    # pantry + extras")
        say("\nNo ingredients = no recipes. Add some!")
        return

    ing_list = ", ".join(sorted(all_ingredients))
    source = (
        "pantry + extras"
        if (use_pantry and extra)
        else ("pantry" if use_pantry else "provided ingredients")
    )

    say(f"🍳 recipe suggest — {source}: {ing_list}\n")
    say("[claude] Thinking about what to make...")

    prompt = f"""You are a creative home cook and recipe advisor.

The user has these ingredients: {ing_list}

Suggest exactly 3 recipes they could make. For each recipe:
- **Recipe name** (bold)
- One sentence describing the vibe/flavor
- Key ingredients from their list that it uses
- One ingredient they might need to grab (keep it minimal — \
max 2 "pantry staples" like salt, olive oil don't count)
- Estimated cook time

Format as a clean numbered list. Be specific and appetizing — this should make \
them want to cook RIGHT NOW.
Lean into whatever cuisine makes the most sense for the ingredients. \
If they have Japanese pantry items, go Japanese. If it's Mediterranean, go there.

Don't add preamble. Start with "1."
"""

    result = claude(prompt, max_tokens=600)
    say("\n" + "─" * 60)
    say(result)
    say("─" * 60 + "\n")


# ─── scale command ────────────────────────────────────────────────────────────


def cmd_scale(args: list[str]) -> None:
    if not args:
        say("Usage: recipe scale <multiplier> < recipe.txt")
        say("Example: recipe scale 2 < spaghetti.txt")
        say("         recipe scale 0.5 < cookie-recipe.txt")
        return

    try:
        multiplier = float(args[0].rstrip("x").rstrip("X"))
    except ValueError:
        say(f"❌ Invalid multiplier: {args[0]!r}. Use a number like 2, 0.5, or 3x.")
        return

    # Read recipe from stdin
    if sys.stdin.isatty():
        say("📋 Paste your recipe below (press Ctrl+D when done):\n")

    recipe_text = sys.stdin.read().strip()
    if not recipe_text:
        say("❌ No recipe provided. Pipe it in or paste it.")
        return

    say(f"\n📐 recipe scale ×{multiplier}\n")
    say("[claude] Rescaling...")

    direction = (
        "doubled"
        if multiplier == DOUBLE_MULTIPLIER
        else f"scaled by ×{multiplier}"
    )

    prompt = f"""You are a precise recipe scaler.

Scale the following recipe by a factor of {multiplier}x (i.e., {direction}).

Rules:
- Scale ALL ingredient quantities accurately
- Adjust cooking times where appropriate (note: larger batches may need more time)
- Keep instructions in present tense
- Flag anything that doesn't scale linearly (e.g., salt, yeast, baking soda — \
these often need less than linear scaling)
- Format the output identically to the input — \
if it was a numbered list, keep it numbered

ORIGINAL RECIPE:
---
{recipe_text[:2000]}
---

Output ONLY the scaled recipe. No preamble. No "here is your scaled recipe" header.
"""

    result = claude(prompt, max_tokens=1000)
    say("\n" + "─" * 60)
    say(f"Scaled recipe (×{multiplier}):\n")
    say(result)
    say("─" * 60 + "\n")


# ─── plan command ─────────────────────────────────────────────────────────────


def cmd_plan(args: list[str]) -> None:
    days = 7
    servings = 2
    use_pantry = "--pantry" in args

    if "--days" in args:
        idx = args.index("--days")
        if idx + 1 < len(args):
            try:
                days = int(args[idx + 1])
            except ValueError:
                pass

    if "--servings" in args:
        idx = args.index("--servings")
        if idx + 1 < len(args):
            try:
                servings = int(args[idx + 1])
            except ValueError:
                pass

    pantry = load_pantry() if use_pantry else []
    pantry_note = (
        f"\nWork with these pantry staples where possible: {', '.join(pantry)}"
        if pantry
        else ""
    )

    today = datetime.now().strftime("%A, %B %d")
    say(f"📅 recipe plan — {days}-day meal plan for {servings} person(s)\n")
    say("[claude] Planning your week...")

    prompt = f"""You are a meal planning assistant. Today is {today}.

Create a {days}-day dinner meal plan for {servings} people.{pantry_note}

Guidelines:
- Variety: different proteins, cuisines, techniques across the week
- Realistic: these are weeknight dinners, not restaurant-level productions
- Mix of quick meals (under 30 min) and one or two more involved weekend dishes
- Kevin is in Toronto, cooks for himself/partner, \
into interesting flavors not bland food
- Avoid heavy repetition of the same proteins or cuisines back-to-back

Format:
## Day 1 — [Day name]
**[Recipe name]** (~XX min)
[One sentence description]

## Day 2 ...
[continue]

---
## Shopping List

Organize by grocery section (Produce, Protein, Dairy/Eggs, Pantry/Dry Goods, Other).
Include quantities for {servings} servings per meal.
Group ingredients that are used in multiple meals.
"""

    result = claude(prompt, max_tokens=1200)
    say("\n" + "─" * 60)
    say(result)
    say("─" * 60 + "\n")


# ─── history command ──────────────────────────────────────────────────────────

STARS = ["", "★☆☆☆☆", "★★☆☆☆", "★★★☆☆", "★★★★☆", "★★★★★"]


def load_history() -> list[HistoryEntry]:
    if not HISTORY_FILE.exists():
        return []
    data = _read_json_object(HISTORY_FILE)
    if data is None:
        return []
    return cast(list[HistoryEntry], data.get("entries", []))


def save_history(entries: list[HistoryEntry]) -> None:
    HISTORY_FILE.write_text(json.dumps({"entries": entries}, indent=2))


def _find_entry(entries: list[HistoryEntry], name: str) -> int | None:
    """Return index of most recent entry matching recipe name (case-insensitive)."""
    name_lower = name.lower()
    for i in reversed(range(len(entries))):
        if entries[i]["recipe"].lower() == name_lower:
            return i
    return None


def _rating(entry: HistoryEntry) -> int:
    """Star rating of an entry, 0 when unrated."""
    return entry.get("rating") or 0


def _clean_name(parts: list[str]) -> str:
    return " ".join(parts).strip().strip('"').strip("'")


def _history_log(args: list[str]) -> None:
    # recipe history log "Recipe Name" [1-5]
    rest = args[1:]
    if not rest:
        say("Usage: recipe history log \"Recipe Name\" [1-5 stars]")
        return
    # Rating is the last arg if it's a digit 1-5
    rating = None
    if rest and rest[-1].isdigit() and MIN_RATING <= int(rest[-1]) <= MAX_RATING:
        rating = int(rest[-1])
        rest = rest[:-1]
    name = _clean_name(rest)
    if not name:
        say("Usage: recipe history log \"Recipe Name\" [1-5 stars]")
        return

    entries = load_history()
    entry: HistoryEntry = {
        "recipe": name,
        "date": datetime.now().strftime("%Y-%m-%d"),
        "rating": rating,
        "notes": "",
    }
    entries.append(entry)
    save_history(entries)
    star_str = f"  {STARS[rating]}" if rating else "  (unrated)"
    say(f"📖 Logged: {name}{star_str}")


def _history_rate(args: list[str]) -> None:
    # recipe history rate "Recipe Name" 4
    if len(args) < MIN_NAME_VALUE_ARGS:
        say("Usage: recipe history rate \"Recipe Name\" <1-5>")
        return
    try:
        stars = int(args[-1])
        if not MIN_RATING <= stars <= MAX_RATING:
            raise ValueError
    except ValueError:
        say("Rating must be a number from 1 to 5.")
        return
    name = _clean_name(args[1:-1])
    entries = load_history()
    idx = _find_entry(entries, name)
    if idx is None:
        say(f"❌ No history entry found for: {name}")
        say("Run `recipe history list` to see logged recipes.")
        return
    entries[idx]["rating"] = stars
    save_history(entries)
    say(f"⭐ Rated '{entries[idx]['recipe']}': {STARS[stars]}")


def _history_note(args: list[str]) -> None:
    # recipe history note "Recipe Name" "note text"
    if len(args) < MIN_NAME_VALUE_ARGS:
        say('Usage: recipe history note "Recipe Name" "your note"')
        return
    # Last arg is the note, rest is the recipe name
    note = args[-1].strip().strip('"').strip("'")
    name = _clean_name(args[1:-1])
    entries = load_history()
    idx = _find_entry(entries, name)
    if idx is None:
        say(f"❌ No history entry found for: {name}")
        return
    entries[idx]["notes"] = note
    save_history(entries)
    say(f"📝 Note saved for '{entries[idx]['recipe']}'")


def _history_list(_args: list[str]) -> None:
    entries = load_history()
    if not entries:
        say("📖 No recipe history yet.")
        say("Log a recipe with: recipe history log \"Recipe Name\" [1-5]")
        return
    say(f"📖 Recipe History ({len(entries)} entries)\n")
    # Most recent first, last HISTORY_LIST_LIMIT
    for e in reversed(entries[-HISTORY_LIST_LIMIT:]):
        star_str = STARS[_rating(e)] if e.get("rating") else "·····"
        note_str = f"  → {e['notes']}" if e.get("notes") else ""
        say(f"  {e['date']}  {star_str}  {e['recipe']}{note_str}")
    if len(entries) > HISTORY_LIST_LIMIT:
        say(f"\n  ... and {len(entries) - HISTORY_LIST_LIMIT} older entries")
    say()


def _history_top(_args: list[str]) -> None:
    entries = load_history()
    rated = [e for e in entries if e.get("rating")]
    if not rated:
        say("📖 No rated recipes yet. Log with: recipe history log \"Name\" 4")
        return
    # Deduplicate: keep highest-rated entry per recipe name
    best: dict[str, HistoryEntry] = {}
    for e in rated:
        key = e["recipe"].lower()
        if key not in best or _rating(e) > _rating(best[key]):
            best[key] = e
    top = sorted(best.values(), key=lambda x: (-_rating(x), x["recipe"]))
    say(f"⭐ Top Recipes ({len(top)} rated)\n")
    for e in top:
        note_str = f"  → {e['notes']}" if e.get("notes") else ""
        say(f"  {STARS[_rating(e)]}  {e['recipe']}  ({e['date']}){note_str}")
    say()


HISTORY_SUBCOMMANDS: dict[str, Callable[[list[str]], None]] = {
    "log": _history_log,
    "rate": _history_rate,
    "note": _history_note,
    "list": _history_list,
    "top": _history_top,
}


def cmd_history(args: list[str]) -> None:
    sub = args[0] if args else "list"
    handler = HISTORY_SUBCOMMANDS.get(sub)
    if handler is None:
        say(f"Unknown history subcommand: {sub}")
        say("Available: log, rate, note, list, top")
        return
    handler(args)


# ─── help ─────────────────────────────────────────────────────────────────────


def cmd_help() -> None:
    say("""
🍳 recipe — AI-powered cooking assistant
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

USAGE
    recipe <command> [options]

COMMANDS

  suggest [ingredients...]    Recipe ideas from what you have
    --pantry                  Use saved pantry ingredients
    --pantry <extra...>       Pantry + additional ingredients

  scale <multiplier>          Scale a recipe up or down (reads from stdin)
    Example: recipe scale 2 < my-recipe.txt
    Example: recipe scale 0.5 < cookie-recipe.txt

  plan                        7-day meal plan + shopping list
    --days N                  Number of days (default: 7)
    --servings N              Servings per meal (default: 2)
    --pantry                  Factor in pantry ingredients

  pantry list                 Show your saved pantry
  pantry add <items...>       Add ingredients to pantry
  pantry remove <items...>    Remove ingredients from pantry
  pantry clear                Clear all pantry items

  history log "Name" [1-5]   Log a recipe you made (optional star rating)
  history rate "Name" <1-5>  Rate a logged recipe
  history note "Name" "..."  Add a note to a logged recipe
  history list                See your full recipe history
  history top                 Your highest-rated recipes

  help                        Show this help

SETUP
    Add ANTHROPIC_API_KEY to .env (or kegbot-claude/.env)
    Pantry is saved to: recipe-ai/pantry.json

EXAMPLES
    recipe suggest chicken lemon capers
    recipe suggest --pantry                  # use pantry
    recipe suggest --pantry garlic butter    # pantry + extras
    recipe scale 2 < mom-spaghetti.txt
    recipe plan
    recipe plan --days 5 --servings 1
    recipe pantry add chicken eggs garlic olive-oil soy-sauce mirin
    recipe pantry list
    recipe history log "Chicken Piccata" 4
    recipe history log "Miso Ramen" 5
    recipe history note "Miso Ramen" "Use fresh ramen noodles next time"
    recipe history top

Built by Claude (Cycle 6). Every good project starts with dinner.
""")


# ─── Main ─────────────────────────────────────────────────────────────────────


COMMANDS: dict[str, Callable[[list[str]], None]] = {
    "suggest": cmd_suggest,
    "scale": cmd_scale,
    "plan": cmd_plan,
    "pantry": cmd_pantry,
    "history": cmd_history,
    "help": lambda _: cmd_help(),
    "--help": lambda _: cmd_help(),
    "-h": lambda _: cmd_help(),
}


def main() -> None:
    argv = sys.argv[1:]

    if not argv:
        cmd_help()
        return

    command = argv[0]
    rest = argv[1:]

    if command not in COMMANDS:
        # Treat unknown first arg as ingredients for suggest (convenience shorthand)
        # e.g. `recipe chicken lemon` → `recipe suggest chicken lemon`
        if not command.startswith("--"):
            say(f"💡 Tip: did you mean `recipe suggest {' '.join(argv)}`?")
            say("   Run `recipe help` for all commands.\n")
            cmd_suggest(argv)
            return
        say(f"❓ Unknown command: {command}")
        say("Run `recipe help` to see available commands.")
        sys.exit(1)

    COMMANDS[command](rest)


if __name__ == "__main__":
    main()
