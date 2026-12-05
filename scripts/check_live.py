"""Headless check of the live panel: no JS errors, counters tick, an airport click opens the drawer, and the
browser's ULD / capacity arithmetic matches the Python reference exported in ``fleet.parity``.

    python scripts/check_live.py --site docs            # local files
    python scripts/check_live.py --url https://.../     # the deployed page
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from capture import serve
from playwright.sync_api import sync_playwright


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="docs")
    ap.add_argument("--url", default=None)
    ap.add_argument("--shot", default=None, help="save a screenshot of the drawer here")
    args = ap.parse_args()
    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    httpd = None
    if args.url:
        base = args.url.rstrip("/") + "/"
    else:
        httpd, port = serve(Path(args.site).resolve())
        base = f"http://127.0.0.1:{port}/"
    errors: list[str] = []
    failures: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 1400})
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "index.html?t=12:00&speed=15")
        page.wait_for_function("window.__flowcastLiveReady === true", timeout=30000)
        a = page.evaluate("document.querySelector('#c-2DA-0').textContent")
        page.wait_for_timeout(2500)
        b = page.evaluate("document.querySelector('#c-2DA-0').textContent")
        if a == b:
            failures.append(f"counter did not move ({a})")
        print(f"counter 2DA labels: {a} -> {b}")
        par = page.evaluate("window.__flowcast.live.parity()")
        tot = par["uld"]
        print("ULD reference totals (browser):", {k: tot[k] for k in ("main", "lower", "ulds", "saved")})
        for c in par["cases"]:
            exp = {(x["dest"], x["mode"]): x for x in c["expected"]}
            for g in c["got"]:
                e = exp[(g["dest"], g["mode"])]
                if (
                    e["status"] != g["status"]
                    or abs(e["short"] - g["short"]) > max(25, 0.002 * e["short"])
                    or abs(e["pos"] - g["pos"]) > 0.002
                ):
                    failures.append(f"parity {c['node']}@{c['mark']} {g['dest']}: python {e} browser {g}")
        print(f"capacity parity: {sum(len(c['got']) for c in par['cases'])} pairs compared")
        page.evaluate("window.__flowcast.live.selectNode('ONT')")
        page.wait_for_timeout(900)
        if not page.evaluate(
            "!document.getElementById('drawer').hidden && document.getElementById('dwUld').textContent.includes('ULDs')"
        ):
            failures.append("drawer did not render ULD table")
        n1 = page.evaluate("document.querySelector('#dwUld .tot td:nth-child(5)').textContent")
        page.evaluate(
            "const c = document.getElementById('dwCube'); c.value = 0.62; c.dispatchEvent(new Event('input'))"
        )
        page.wait_for_timeout(300)
        n2 = page.evaluate("document.querySelector('#dwUld .tot td:nth-child(5)').textContent")
        print(f"ULD total at recent util -> 62% custom: {n1} -> {n2}")
        if n1 == n2:
            failures.append("ULD total did not respond to the cube utilization slider")
        if args.shot:
            page.screenshot(path=args.shot)
        browser.close()
    if httpd:
        httpd.shutdown()
    for f in failures:
        print("FAIL:", f)
    if errors:
        print("JS errors:\n  " + "\n  ".join(errors))
    print("OK" if not failures and not errors else "FAILED")
    return 0 if not failures and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
