"""Command line entry points: `uv run data` runs the whole loop, `uv run pipeline <step>` runs one step."""

import argparse
import sys

from pipeline import build, diff_old, fetch, report, validate


def _steps(args) -> int:
    opts = {"refresh": args.refresh, "offline": args.offline}
    if args.step in ("fetch", "all"):
        fetch.fetch_all(**opts)
    # Everything needed is cached by now; building offline keeps one timestamp per source.
    if args.step in ("build", "all"):
        for name, gdf in build.build(offline=True).items():
            print(f"  {name:22} {len(gdf):6}")
    if args.step in ("diff", "all"):
        print(diff_old.run())
    problems = []
    if args.step in ("validate", "all"):
        problems = validate.run_all()
        print("Validation passed." if not problems else "Validation problems:\n  " + "\n  ".join(problems))
    if args.step in ("report", "all"):
        report.write()
        print("Wrote docs/accuracy_report.md and docs/data_sources.md")
    return 1 if problems else 0


def main(argv: list[str] | None = None, default: str | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pipeline", description=__doc__)
    parser.add_argument(
        "step",
        nargs="?" if default else None,
        default=default,
        choices=["fetch", "build", "diff", "validate", "report", "all"],
    )
    parser.add_argument("--refresh", action="store_true", help="download again even if a cached copy exists")
    parser.add_argument("--offline", action="store_true", help="use cached files only")
    sys.exit(_steps(parser.parse_args(argv)))


def data() -> None:
    main(default="all")
