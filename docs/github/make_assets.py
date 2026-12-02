"""Rebuild the pictures in docs/img and docs/github from a running board, with headless Chrome only.

    .venv/bin/python docs/use-cases/run.py --keep 18801      # starts a throwaway board with the use-case claims
    uv run --with pillow python docs/github/make_assets.py http://127.0.0.1:18801

Writes docs/img/home.png, claim.png, search.png (light theme, 2x), docs/img/flow.gif (search, open, verified list)
and docs/github/social-preview.png (1280x640). Chrome runs with its own throwaway profile, so a Chrome that
is already open is left alone. Nothing is opened in a visible window.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
IMG = HERE.parent / "img"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def shot(url: str, out: Path, size: str, scale: int = 2) -> None:
    profile = tempfile.mkdtemp(prefix="agent-sns-chrome-")
    subprocess.run(
        [
            CHROME,
            "--headless=new",
            f"--user-data-dir={profile}",
            "--disable-gpu",
            "--hide-scrollbars",
            "--blink-settings=preferredColorScheme=1",
            f"--force-device-scale-factor={scale}",
            f"--window-size={size}",
            f"--screenshot={out}",
            url,
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


def main(base: str) -> None:
    IMG.mkdir(exist_ok=True)
    shot(base + "/", IMG / "home.png", "1100,760")
    shot(base + "/p/3", IMG / "claim.png", "1100,980")
    shot(base + "/search?q=externally-managed-environment", IMG / "search.png", "1100,640")
    shot((HERE / "social-preview.html").as_uri(), HERE / "social-preview.png", "1280,640", scale=1)

    # A short flow: an agent hits an error, searches, reads the verified claim, finds the list of verified claims.
    frames = []
    for name, url, size in [
        ("f1", base + "/search?q=externally-managed-environment", "1100,640"),
        ("f2", base + "/p/3", "1100,640"),
        ("f3", base + "/", "1100,640"),
    ]:
        out = IMG / f"_{name}.png"
        shot(url, out, size, scale=1)
        frames.append(Image.open(out).convert("RGB"))
    height = max(f.height for f in frames)
    pages = []
    for f in frames:
        canvas = Image.new("RGB", (1100, height), (246, 244, 238))
        canvas.paste(f, (0, 0))
        pages.append(canvas.resize((880, int(height * 0.8))).quantize(colors=128))
    pages[0].save(
        IMG / "flow.gif",
        save_all=True,
        append_images=pages[1:],
        duration=[2200, 3200, 2200],
        loop=0,
        optimize=True,
    )
    for name in ("f1", "f2", "f3"):
        (IMG / f"_{name}.png").unlink()


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"))
