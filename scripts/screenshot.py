"""Screenshot the running app at several zoom levels and states, and report browser errors.

    uv run app &
    uv run scripts/screenshot.py --out data/exports/screens

Uses Playwright's own Chromium, or the one named in BIKEMAP_CHROMIUM.
"""

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import sync_playwright

VIEWS = {
    "start": {},
    "town": {"zoom_out": 2},
    "street": {"zoom_in": 2},
    "all-layers": {"check_all": True},
    "highlight": {"road": "Michigan Avenue"},
    "proposals": {"tab": "Proposals"},
    "sources": {"tab": "Data sources"},
    "phone": {"size": (390, 844)},
}


def shoot(name: str, view: dict, url: str, out: Path, scale: float) -> str:
    width, height = view.get("size", (1440, 900))
    with sync_playwright() as p:
        proxy = os.environ.get("HTTPS_PROXY")
        browser = p.chromium.launch(
            executable_path=os.environ.get("BIKEMAP_CHROMIUM") or None,
            proxy={"server": proxy, "bypass": "127.0.0.1,localhost"} if proxy else None,
        )
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale)
        problems = []
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        page.on(
            "console",
            lambda m: problems.append(m.text) if m.type == "error" and "ERR_" not in m.text else None,
        )
        start = time.monotonic()
        page.goto(url)
        page.wait_for_selector(".leaflet-overlay-pane, .leaflet-pane path", state="attached")
        page.wait_for_function(
            "document.querySelectorAll('path.leaflet-interactive').length > 1000", timeout=30000
        )
        loaded = time.monotonic() - start
        for _ in range(view.get("zoom_out", 0)):
            page.click(".leaflet-control-zoom-out")
            page.wait_for_timeout(500)
        for _ in range(view.get("zoom_in", 0)):
            page.click(".leaflet-control-zoom-in")
            page.wait_for_timeout(500)
        if view.get("check_all"):
            for box in page.query_selector_all(
                "#body-layers .checks input[type=checkbox]:not(:checked):not(:disabled)"
            )[4:]:
                box.click()
        if "road" in view:
            page.get_by_label(view["road"]).check()
        if "tab" in view:
            page.get_by_text(view["tab"], exact=True).click()
            if view["tab"] == "Proposals":
                page.locator(".proposal summary").first.click()
        page.wait_for_timeout(5000)  # basemap images come from NJGIS
        page.screenshot(path=out / f"{name}.png")
        browser.close()
    return f"{name:12} ready in {loaded:.1f}s" + "".join(f"\n    {p}" for p in dict.fromkeys(problems))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8050")
    parser.add_argument("--out", type=Path, default=Path("data/exports/screens"))
    parser.add_argument("--only", nargs="*", choices=VIEWS, default=list(VIEWS))
    parser.add_argument("--scale", type=float, default=1)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        for line in pool.map(lambda n: shoot(n, VIEWS[n], args.url, args.out, args.scale), args.only):
            print(line)


if __name__ == "__main__":
    main()
