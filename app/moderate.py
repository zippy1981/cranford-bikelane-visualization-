"""Review comments before they appear: `uv run moderate`, `uv run moderate approve 3 4`, `uv run moderate reject 5`."""

import argparse
import sys

from app.feedback import Store, proposals


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="moderate", description=__doc__)
    parser.add_argument("action", nargs="?", default="list", choices=["list", "approve", "reject", "votes"])
    parser.add_argument("ids", nargs="*", type=int, help="comment numbers")
    parser.add_argument("--status", default="pending", choices=["pending", "approved", "rejected"])
    args = parser.parse_args(argv)
    store, titles = Store(), {p["id"]: p["title"] for p in proposals()}

    if args.action == "votes":
        for pid, count in sorted(store.tallies().items(), key=lambda kv: -kv[1]["for"]):
            print(f"{count['for']:4} for {count['against']:4} against  {titles[pid]}")
        return
    if args.action == "list":
        waiting = store.comments(args.status)
        print(f"{len(waiting)} {args.status}")
        for c in waiting:
            print(f"\n#{c['id']}  {c['day']}  {titles.get(c['proposal'], c['proposal'])}\n  {c['body']}")
        return
    if not args.ids:
        parser.error(f"say which comments to {args.action}")
    missing = [
        i
        for i in args.ids
        if not store.moderate(i, {"approve": "approved", "reject": "rejected"}[args.action])
    ]
    print(
        f"{args.action}: {len(args.ids) - len(missing)} done" + (f", not found: {missing}" if missing else "")
    )
    sys.exit(1 if missing else 0)
