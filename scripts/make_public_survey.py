"""Strip the private survey export down to columns that are safe to publish.

    uv run scripts/make_public_survey.py

Reads inputs/survey_responses_cleaned.csv, writes data/processed/survey_public.csv. The output is built from an
allowlist: one 0/1 column per road in config/survey_roads.yaml, plus wants_protected and prefers_non_major.
Everything else (names, emails, phones, Strava links, home streets, ages, dates, free text) is never copied.
Rows are sorted by their answers, so their order says nothing about who sent them.
"""

import argparse
import re
import sys
from pathlib import Path

import pandas as pd

from pipeline.config import SURVEY_PRIVATE, SURVEY_PUBLIC, load

YES = {"1", "1.0", "true", "t", "yes", "y", "x"}
NO = {"0", "0.0", "false", "f", "no", "n", ""}


class SurveyError(Exception):
    """Messages name columns, never values."""


def as_flags(column: pd.Series) -> pd.Series | None:
    """0/1 values, or None when the column holds anything but yes/no answers."""
    text = column.fillna("").astype(str).str.strip().str.lower()
    if not text.isin(YES | NO).all() or (text == "").all():
        return None
    return text.isin(YES).astype(int)


def find_columns(table: pd.DataFrame, spec: dict, chosen: dict[str, str]) -> dict[str, str]:
    """Which survey column answers each public one. `chosen` overrides the patterns."""
    rules = [(k, r["explicit_patterns"]) for k, r in spec["roads"].items() if "explicit_patterns" in r]
    rules += [("prefers_non_major", spec["non_major_patterns"])]
    rules += [(k, r["column_patterns"]) for k, r in spec["roads"].items()]
    rules += [("wants_protected", spec["protected_patterns"])]
    unknown = [c for c in chosen.values() if c not in table.columns]
    if unknown:
        raise SurveyError(f"No such column: {', '.join(unknown)}")
    found, free = dict(chosen), [c for c in table.columns if c not in chosen.values()]
    for key, patterns in rules:
        if key in found:
            continue
        hits = [
            c for c in free if any(re.search(p, c, re.I) for p in patterns) and as_flags(table[c]) is not None
        ]
        if len(hits) > 1:
            raise SurveyError(
                f"{key} could be any of: {'; '.join(hits)}. Pick one with --column {key}='<column name>'"
            )
        if hits:
            found[key] = hits[0]
            free.remove(hits[0])
    return found


def make_public(table: pd.DataFrame, chosen: dict[str, str] | None = None, allow_missing: bool = False):
    spec = load("survey_roads")
    wanted = [*spec["roads"], "wants_protected", "prefers_non_major"]
    if bad := set(chosen or {}) - set(wanted):
        raise SurveyError(f"Unknown public column: {', '.join(sorted(bad))}. Known: {', '.join(wanted)}")
    found = find_columns(table, spec, chosen or {})
    flags = {k: as_flags(table[found[k]]) for k in wanted if k in found}
    if not_flags := [found[k] for k, v in flags.items() if v is None]:
        raise SurveyError(f"Not a yes/no column: {', '.join(not_flags)}")
    missing = [k for k in wanted if k not in found]
    if missing and not allow_missing:
        raise SurveyError(
            f"No yes/no column found for: {', '.join(missing)}. "
            "Name them with --column key='<column name>', or pass --allow-missing."
        )
    public = pd.DataFrame(flags).sort_values(list(flags), ascending=False).reset_index(drop=True)
    return public, found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--input", type=Path, default=SURVEY_PRIVATE)
    parser.add_argument("--output", type=Path, default=SURVEY_PUBLIC)
    parser.add_argument(
        "--column", action="append", default=[], metavar="KEY=NAME", help="set a column by hand"
    )
    parser.add_argument(
        "--allow-missing", action="store_true", help="write the file without unmatched columns"
    )
    args = parser.parse_args(argv)
    if not args.input.exists():
        print(f"{args.input} is not there yet. Put the survey export in inputs/ and run this again.")
        return 1
    if any("=" not in c for c in args.column):
        parser.error("--column takes KEY=NAME")
    try:
        table = pd.read_csv(args.input, dtype=str, keep_default_na=False)
        public, found = make_public(table, dict(c.split("=", 1) for c in args.column), args.allow_missing)
    except SurveyError as exc:
        print(exc)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    public.to_csv(args.output, index=False)

    spec = load("survey_roads")
    expected = {k: r["requests"] for k, r in spec["roads"].items()}
    expected |= {k: spec[k] for k in ("wants_protected", "prefers_non_major")}
    print(f"Wrote {args.output}: {len(public)} rows (brief: {spec['respondents']})")
    for key in public:
        count = int(public[key].sum())
        note = "" if count == expected[key] else f"   <- brief says {expected[key]}"
        print(f"  {key:18} {count:3}  from {found[key]!r}{note}")
    print(f"Left out {len(table.columns) - len(found)} other columns. Next: uv run pipeline all --offline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
