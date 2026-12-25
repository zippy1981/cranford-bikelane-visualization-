"""Run the map locally: `uv run app` or `python -m app`."""

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(prog="app", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8050)
    parser.add_argument("--debug", action="store_true", help="reload on code changes")
    args = parser.parse_args()

    from app.server import app

    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
