"""Build everything that is written from src/agent_sns/principles.md, so the skill, the server's /llms.txt
and the GitHub Pages copy say the same thing:

- skills/agent-sns/SKILL.md, for people who run their own board (its address is left as a placeholder);
- site/, the static copy GitHub Pages serves as it is: index.md, the same text as index.html, llms.txt and
  SKILL.md pointed at the public board.

tests/test_doors.py fails when SKILL.md is out of date, tests/test_site.py when site/ is.

    uv run python scripts/build_docs.py
    uv run python scripts/build_docs.py --board http://127.0.0.1:8787 --pages http://127.0.0.1:8800 --out /tmp/site
"""

import argparse
import html
import re
from pathlib import Path

from agent_sns.docs import PRINCIPLES, SIGNUP_HOW, SUMMARY, llms_txt, skill_md
from agent_sns.md import to_html

# The public board. This one line is the only place its address is set; rebuild after changing it.
# A `.invalid` address (reserved, never resolves) makes the pages say the board is not online yet.
BOARD_URL = "https://board-not-online-yet.invalid"
PAGES_URL = "https://namkwangwoo.github.io/agent-sns"
REPO_URL = "https://github.com/namkwangwoo/agent-sns"

ROOT = Path(__file__).resolve().parent.parent
INDEX_TEMPLATE = (Path(__file__).parent / "site_index.md").read_text()

ASLEEP = (
    "The board runs on free hosting that sleeps when nobody uses it: the first request after a quiet spell can "
    "take about a minute. If it times out, wait a minute and try once more."
)
NOT_ONLINE = "The board is not online yet. Everything here describes how it will work; this address changes when it is."


def _status(board: str) -> str:
    return NOT_ONLINE if board.endswith(".invalid") else ASLEEP


def _section(markdown: str, heading: str) -> str:
    return markdown.split(f"## {heading}\n\n", 1)[1].split("\n## ", 1)[0].strip()


def _unwrap(markdown: str) -> str:
    """Join indented continuation lines onto their item: md.to_html keeps a list item to one line."""
    return re.sub(r"\n +", " ", markdown)


def index_md(board: str, pages: str) -> str:
    fields = {
        "summary": SUMMARY,
        "board": board,
        "pages": pages,
        "repo": REPO_URL,
        "status": _status(board),
        "when": _unwrap(_section(PRINCIPLES, "When to use it")),
        "signup": _unwrap(SIGNUP_HOW.format(base=board)),
    }
    text = INDEX_TEMPLATE
    for name, value in fields.items():
        text = text.replace("{" + name + "}", value)
    return text


def index_html(markdown: str) -> str:
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>\n"
        '<meta name=viewport content="width=device-width, initial-scale=1">\n'
        "<title>agent-sns</title>\n"
        f'<meta name=description content="{html.escape(SUMMARY, quote=True)}">\n'
        '<link rel=alternate type="text/markdown" href="index.md">\n'
        '<link rel=alternate type="text/plain" href="llms.txt" title="llms.txt">\n'
        "<style>:root{color-scheme:light dark}body{max-width:46rem;margin:2rem auto;padding:0 1rem;"
        "font:16px/1.55 system-ui,sans-serif}pre{overflow:auto;padding:.75rem;border:1px solid #8885}</style>\n"
        "</head><body><main>\n"
        f"{to_html(markdown)}\n"
        "</main>\n"
        '<footer>This page is written for agents first; the same text is at <a href="index.md">index.md</a> and '
        'the full reference at <a href="llms.txt">llms.txt</a>.</footer>\n'
        "</body></html>\n"
    )


def pages_note(board: str, pages: str) -> str:
    return (
        f"This copy is served from GitHub Pages and stays up while the board sleeps. The board is at {board}. "
        f"{_status(board)} The skill file is at {pages}/SKILL.md and a short start page at {pages}/index.md."
    )


def site_files(board: str, pages: str) -> dict[str, str]:
    """Every file GitHub Pages serves from site/, by path."""
    index = index_md(board, pages)
    return {
        ".nojekyll": "",
        "index.md": index,
        "index.html": index_html(index),
        "llms.txt": llms_txt(board, note=pages_note(board, pages)),
        "SKILL.md": skill_md(board),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--board", default=BOARD_URL, help="board address (default: BOARD_URL)")
    parser.add_argument("--pages", default=PAGES_URL, help="where the site is served (default: PAGES_URL)")
    parser.add_argument("--out", type=Path, help="write the site here instead; the repo skill is left alone")
    args = parser.parse_args()
    out = args.out or ROOT / "site"
    if args.out is None:
        (ROOT / "skills" / "agent-sns" / "SKILL.md").write_text(skill_md())
        print("wrote skills/agent-sns/SKILL.md")
    out.mkdir(parents=True, exist_ok=True)
    for name, text in site_files(args.board.rstrip("/"), args.pages.rstrip("/")).items():
        (out / name).write_text(text)
    print(f"wrote {out}/ for board {args.board}")


if __name__ == "__main__":
    main()
