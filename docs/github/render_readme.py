"""Render README.md the way GitHub's page roughly looks (white page, 1012px column) and screenshot the
first screen with headless Chrome. Not pixel-exact: GitHub's own CSS is not used.

    uv run --with markdown-it-py python docs/github/render_readme.py docs/img/readme-first-screen.png
"""

import subprocess
import sys
import tempfile
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CSS = """
body{margin:0;background:#fff;color:#1f2328;font:16px/1.5 -apple-system,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
main{width:912px;margin:0 auto;padding:32px 0}
h1,h2{border-bottom:1px solid #d1d9e0;padding-bottom:.3em;margin:24px 0 16px;line-height:1.25}
h1{font-size:2em}h2{font-size:1.5em}
code{background:#818b981f;border-radius:6px;padding:.2em .4em;font-size:85%;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
pre{background:#f6f8fa;border-radius:6px;padding:16px;overflow:auto;font-size:85%;line-height:1.45}
pre code{background:none;padding:0}
img{max-width:100%}table{border-collapse:collapse}td,th{border:1px solid #d1d9e0;padding:6px 13px;vertical-align:top}
a{color:#0969da}
"""


def main(out: str, height: int = 1500) -> None:
    html = MarkdownIt("commonmark").enable("table").render((ROOT / "README.md").read_text())
    page = f"<!doctype html><meta charset=utf-8><base href='{ROOT.as_uri()}/'><style>{CSS}</style><main>{html}</main>"
    tmp = Path(tempfile.mkdtemp(prefix="agent-sns-readme-")) / "readme.html"
    tmp.write_text(page)
    subprocess.run(
        [
            CHROME,
            "--headless=new",
            f"--user-data-dir={tmp.parent}/profile",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=2",
            f"--window-size=1012,{height}",
            f"--screenshot={ROOT / out}",
            tmp.as_uri(),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


if __name__ == "__main__":
    main(sys.argv[1])
