"""Render the static dashboard in headless Chromium: check for JS errors, take a screenshot
and record an animated preview (GIF + MP4).

    python scripts/capture.py --site docs --screenshot docs/img/dashboard.png \
        --gif docs/img/dashboard.gif --query "?demo=tour&interval=3500" --seconds 14

Needs `pip install playwright` and a Chrome/Chromium binary (set CHROME=/path if not on PATH),
plus ffmpeg for the GIF/MP4 conversion.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright


def serve(directory: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

    handler = functools.partial(Quiet, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="docs")
    ap.add_argument("--query", default="")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=1180)
    ap.add_argument("--screenshot", default=None)
    ap.add_argument("--wait", type=float, default=7.0, help="seconds before the screenshot")
    ap.add_argument("--gif", default=None)
    ap.add_argument("--mp4", default=None)
    ap.add_argument("--seconds", type=float, default=14.0)
    ap.add_argument("--gif-width", type=int, default=800)
    ap.add_argument("--gif-fps", type=int, default=10)
    ap.add_argument("--gif-crop-height", type=int, default=0, help="keep only the top N px of the page")
    ap.add_argument("--clip-selector", default=None, help="crop the video to this element's box (measured after load)")
    ap.add_argument("--keep-video", default=None, help="also copy the raw .webm here")
    args = ap.parse_args()

    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    httpd, port = serve(Path(args.site).resolve())
    url = f"http://127.0.0.1:{port}/index.html{args.query}"
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        if args.screenshot:
            page = browser.new_page(viewport={"width": args.width, "height": args.height}, device_scale_factor=1)
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            page.wait_for_function(
                "window.__ready === true || window.__flowcastReady === true || window.__skyforgeReady === true",
                timeout=20000,
            )
            page.wait_for_timeout(int(args.wait * 1000))
            page.screenshot(path=args.screenshot, full_page=True)
            page.close()
            print(f"screenshot -> {args.screenshot}")
        if args.gif or args.mp4:
            tmp = Path(tempfile.mkdtemp())
            ctx = browser.new_context(
                viewport={"width": args.width, "height": args.height},
                record_video_dir=str(tmp),
                record_video_size={"width": args.width, "height": args.height},
            )
            page = ctx.new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            clip = None
            if args.clip_selector:
                page.wait_for_function(
                    "document.querySelector(arguments[0]) !== null".replace("arguments[0]", repr(args.clip_selector))
                )
                box = page.locator(args.clip_selector).bounding_box()
                if box:
                    clip = (int(box["width"]) // 2 * 2, int(box["height"]) // 2 * 2, int(box["x"]), int(box["y"]))
            page.wait_for_timeout(int(args.seconds * 1000))
            video = page.video.path() if page.video else None
            ctx.close()
            assert video, "no video recorded"
            if args.keep_video:
                shutil.copy(video, args.keep_video)
            skip = "1.0"  # drop the blank first second while the page loads
            if args.mp4:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-loglevel",
                        "error",
                        "-ss",
                        skip,
                        "-i",
                        video,
                        "-vf",
                        (f"crop={clip[0]}:{clip[1]}:{clip[2]}:{clip[3]}," if clip else "") + "scale=1280:-2",
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-crf",
                        "24",
                        "-movflags",
                        "+faststart",
                        args.mp4,
                    ],
                    check=True,
                )
                print(f"mp4 -> {args.mp4}")
            if args.gif:
                crop = f"crop={args.width}:{args.gif_crop_height}:0:0," if args.gif_crop_height else ""
                if clip:
                    crop = f"crop={clip[0]}:{clip[1]}:{clip[2]}:{clip[3]},"
                vf = (
                    f"{crop}fps={args.gif_fps},scale={args.gif_width}:-1:flags=lanczos,split[a][b];"
                    "[a]palettegen=max_colors=128:stats_mode=diff[p];"
                    "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
                )
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-ss", skip, "-i", video, "-vf", vf, "-loop", "0", args.gif],
                    check=True,
                )
                print(f"gif -> {args.gif}")
        browser.close()
    httpd.shutdown()
    if errors:
        print("JS errors:\n  " + "\n  ".join(errors))
        return 1
    print("no JS errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
