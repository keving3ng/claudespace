#!/usr/bin/env python3
"""
matchamap-tools: quality_report.py
Reads a GeoJSON file (output from cafe_finder.py) and prints a coverage
report showing which fields are populated and which are sparse.

Useful for knowing which cities have rich OSM data vs. which need manual work.

Usage:
    python quality_report.py cafes.geojson
    python quality_report.py cafes.geojson --verbose
    python quality_report.py *.geojson           # compare multiple cities
"""

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

# A GeoJSON feature's "properties" object, as written by cafe_finder.py.
Props = dict[str, object]
# Per-field coverage: {"count": n, "pct": percent}.
FieldStats = dict[str, dict[str, float]]


# Fields that matter for matchamap.club rendering
TRACKED_FIELDS = [
    ("name",          "Name"),
    ("website",       "Website"),
    ("phone",         "Phone"),
    ("opening_hours", "Opening Hours"),
    ("cuisine",       "Cuisine tag"),
    ("addr:street",   "Street address"),
    ("addr:city",     "City"),
    ("instagram",     "Instagram"),
    ("description",   "Description"),
    ("image",         "Image URL"),
]

BAR_WIDTH = 30

HIGH_QUALITY_MIN = 10
MATCHA_CONFIDENT_MIN = 3
SPARSE_QUALITY_BELOW = 5
SPARSE_SHOWN = 10
MIN_CITIES_TO_COMPARE = 2


def say(*parts: object, file: TextIO | None = None) -> None:
    """Write CLI output (the product of this tool) to stdout or the given stream."""
    stream = sys.stdout if file is None else file
    stream.write(" ".join(str(p) for p in parts) + "\n")


def score(props: Props, key: str) -> int | float:
    """Read a numeric score (quality_score / matcha_score), defaulting to 0."""
    value = props.get(key, 0)
    if not isinstance(value, int | float):
        raise ValueError(f"{key} must be a number, got {value!r}")
    return value


def load_geojson(path: Path) -> list[Props]:
    """Return list of feature property dicts from a GeoJSON file."""
    data = json.loads(path.read_text())
    if data.get("type") != "FeatureCollection":
        raise ValueError(
            f"{path}: expected FeatureCollection, got {data.get('type')}"
        )
    return [f.get("properties", {}) for f in data.get("features", [])]


def bar(count: int, total: int, width: int = BAR_WIDTH) -> str:
    if total == 0:
        return " " * width
    filled = round(count / total * width)
    return "█" * filled + "░" * (width - filled)


def pct(count: int, total: int) -> str:
    if total == 0:
        return " —  "
    return f"{count / total * 100:5.1f}%"


def report_one(
    path: Path, props: list[Props], verbose: bool = False
) -> FieldStats:
    total = len(props)
    if total == 0:
        say(f"  {path.name}: no features found")
        return {}

    say(f"\n{'─' * 60}")
    say(f"  {path.name}  ({total} cafes)")
    say(f"{'─' * 60}")
    say(f"  {'Field':<18}  {'Coverage':>7}  {'Count':>5}  Bar")
    say(f"  {'─'*18}  {'─'*7}  {'─'*5}  {'─'*BAR_WIDTH}")

    stats: FieldStats = {}
    for field_key, field_label in TRACKED_FIELDS:
        count = sum(1 for p in props if p.get(field_key))
        stats[field_key] = {"count": count, "pct": count / total * 100}
        b = bar(count, total)
        say(f"  {field_label:<18}  {pct(count, total)}  {count:>5}  {b}")

    # Matcha/quality score distributions
    q_scores = [score(p, "quality_score") for p in props]
    m_scores = [score(p, "matcha_score") for p in props]

    avg_q = sum(q_scores) / total
    avg_m = sum(m_scores) / total
    high_quality = sum(1 for s in q_scores if s >= HIGH_QUALITY_MIN)
    matcha_confident = sum(1 for s in m_scores if s >= MATCHA_CONFIDENT_MIN)

    say()
    say(f"  Avg quality score:    {avg_q:.1f}")
    say(
        f"  High quality (≥{HIGH_QUALITY_MIN}):   {high_quality}/{total} "
        f"({pct(high_quality, total).strip()})"
    )
    say(f"  Avg matcha score:     {avg_m:.1f}")
    say(
        f"  Matcha confident (≥{MATCHA_CONFIDENT_MIN}): {matcha_confident}/{total} "
        f"({pct(matcha_confident, total).strip()})"
    )

    if verbose:
        # Show sparse entries (useful for manual cleanup)
        say()
        say(f"  ── Sparse entries (quality_score < {SPARSE_QUALITY_BELOW}) ──")
        sparse = [
            p for p in props if score(p, "quality_score") < SPARSE_QUALITY_BELOW
        ]
        for cafe in sparse[:SPARSE_SHOWN]:
            name = cafe.get("name", "<no name>")
            q = cafe.get("quality_score", 0)
            m = cafe.get("matcha_score", 0)
            say(f"    {name:<35}  Q:{q}  M:{m}")
        if len(sparse) > SPARSE_SHOWN:
            say(f"    ... and {len(sparse) - SPARSE_SHOWN} more")

    return stats


def compare_cities(results: dict[str, FieldStats]) -> None:
    if len(results) < MIN_CITIES_TO_COMPARE:
        return
    say(f"\n{'═' * 60}")
    say("  CITY COMPARISON")
    say(f"{'═' * 60}")
    cities = list(results.keys())
    say(f"  {'Field':<18}" + "".join(f"  {c[:12]:>12}" for c in cities))
    say(f"  {'─'*18}" + "".join(f"  {'─'*12}" for _ in cities))
    for field_key, field_label in TRACKED_FIELDS:
        row = f"  {field_label:<18}"
        for city in cities:
            val = results[city].get(field_key, {}).get("pct", 0)
            row += f"  {val:>11.1f}%"
        say(row)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Coverage report for matchamap GeoJSON files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "files", nargs="+", metavar="FILE", help="GeoJSON file(s) to analyze"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Show sparse entry details"
    )
    args = parser.parse_args()

    all_results: dict[str, FieldStats] = {}

    for file_arg in args.files:
        path = Path(file_arg)
        if not path.exists():
            say(f"Warning: {path} not found — skipping", file=sys.stderr)
            continue
        try:
            props = load_geojson(path)
            # Use filename stem as city label
            # (e.g. "toronto_cafes.geojson" → "toronto_cafes")
            city_label = path.stem
            all_results[city_label] = report_one(path, props, verbose=args.verbose)
        except (json.JSONDecodeError, ValueError) as e:
            say(f"Error reading {path}: {e}", file=sys.stderr)

    if len(all_results) > 1:
        compare_cities(all_results)

    say()


if __name__ == "__main__":
    main()
