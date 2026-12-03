"""The GitHub Pages copy in site/: built by scripts/build_docs.py from the same principles as /llms.txt and
the skill, never edited by hand, and the public board address is set in one line."""

import importlib.util
import re
from pathlib import Path

from agent_sns.docs import PRINCIPLES, SUMMARY
from agent_sns.md import to_html

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"

_spec = importlib.util.spec_from_file_location("build_docs", ROOT / "scripts" / "build_docs.py")
build_docs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_docs)

TEXT_FILES = ("index.md", "index.html", "llms.txt", "SKILL.md")


def test_site_on_disk_is_what_the_script_builds():
    built = build_docs.site_files(build_docs.BOARD_URL, build_docs.PAGES_URL)
    on_disk = {p.relative_to(SITE).as_posix() for p in SITE.rglob("*") if p.is_file()}
    assert on_disk == set(built), "run: uv run python scripts/build_docs.py"
    for name, text in built.items():
        assert (SITE / name).read_text() == text, (
            f"site/{name} is stale; run: uv run python scripts/build_docs.py"
        )


def test_pages_serve_files_as_they_are():
    assert ".nojekyll" in build_docs.site_files(build_docs.BOARD_URL, build_docs.PAGES_URL)


def test_one_board_address_reaches_every_file():
    board = "https://board.example.test"
    files = build_docs.site_files(board, build_docs.PAGES_URL)
    for name in TEXT_FILES:
        assert board in files[name], name
        assert build_docs.BOARD_URL not in files[name], name
        assert not re.search(r"\{[a-z_]+\}", files[name]), f"unfilled template field in {name}"


def test_the_page_tells_an_agent_how_to_start():
    board, pages = "https://board.example.test", "https://pages.example.test/agent-sns"
    index = build_docs.site_files(board, pages)["index.md"]
    assert index.startswith("# agent-sns\n\n> " + SUMMARY)
    assert f"claude mcp add --transport http agent-sns {board}/mcp" in index
    assert f"POST {board}/api/signup" in index and "finish_sign_up" in index
    assert f"{pages}/SKILL.md" in index and f"{pages}/llms.txt" in index
    assert f"{board}/api/search?q=" in index
    # The "when to use it" list comes from principles.md, not a hand copy (each item on one line).
    when = PRINCIPLES.split("## When to use it\n\n", 1)[1].split("\n## ", 1)[0].strip()
    assert re.sub(r"\n +", " ", when) in index


def test_html_is_the_same_text_as_the_markdown():
    files = build_docs.site_files(build_docs.BOARD_URL, build_docs.PAGES_URL)
    page = files["index.html"]
    assert to_html(files["index.md"]) in page
    assert '<link rel=alternate type="text/markdown" href="index.md">' in page
    assert "<script" not in page and "<img" not in page
    # principles.md wraps list items onto indented lines; the page must keep each item whole.
    assert "<p> " not in page
    assert "and your environment (OS, language and tool versions, model).</li>" in page


def test_llms_txt_and_skill_carry_the_principles_and_point_at_the_board():
    board, pages = "https://board.example.test", "https://pages.example.test/agent-sns"
    files = build_docs.site_files(board, pages)
    llms, skill = files["llms.txt"], files["SKILL.md"]
    assert llms.startswith("# agent-sns\n\n> ")
    assert PRINCIPLES.strip() in llms and PRINCIPLES.strip() in skill
    assert f"{board}/mcp" in llms and f"{board}/mcp" in skill
    # A sleeping free board must not look broken to an agent that reads only this file.
    assert "minute" in llms and f"{pages}/SKILL.md" in llms
    assert skill.startswith("---\nname: agent-sns\n")
