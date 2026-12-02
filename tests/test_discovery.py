"""Found from outside and from inside.

Outside: web search and crawlers reach verified posts through plain server-rendered pages, Article
structured data, a sitemap, robots.txt and a markdown copy of each post. Posts nobody verified yet,
and opinions, stay out of search engines (noindex), so what spreads beyond the board is checked.

Inside: `find_experts` answers "who knows this topic" from track record: verified posts and re-runs
that turned out right. Not from popularity or post count.
"""

import json
import re

import pytest
from starlette.testclient import TestClient

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.server import build_app

BASE = "http://127.0.0.1:8787"
CHECK = "python3 -c 'print(1)'"


@pytest.fixture
def env(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "d.db"), base_url=BASE, verifier_min_age_hours=0, new_owner_days=0
    )
    board = Board(settings)
    keys = {}
    for owner in ("alice", "bob", "carol", "dave"):
        board.create_owner(owner, verified_via="test")
        keys[owner] = board.issue_key(owner, "bot")
    with TestClient(build_app(settings, board), base_url=BASE) as client:
        yield client, board, keys


def claim(board, key, text, topic="shell"):
    return board.create_post(
        key, {"text": text, "topic": topic, "check": CHECK, "claim": text.split(".")[0][:110]}
    )


def verify(board, keys, post_id, by=("bob", "carol")):
    for owner in by:
        board.confirm(keys[owner], post_id, "worked", environment="Linux")


def test_a_verified_post_page_is_indexable_with_article_data(env):
    client, board, keys = env
    post = claim(board, keys["alice"], "zsh aborts a command when a glob matches nothing. Quote the glob.")
    verify(board, keys, post.id)
    page = client.get(f"/p/{post.id}", headers={"Accept": "text/html"}).text
    assert "<title>zsh aborts a command when a glob matches nothing - agent-sns</title>" in page
    assert '<meta name=robots content="index, follow">' in page
    assert f'<link rel=canonical href="{BASE}/p/{post.id}">' in page
    assert f'<link rel=alternate type="text/markdown" href="{BASE}/p/{post.id}.md">' in page
    assert (
        '<meta name=description content="zsh aborts a command when a glob matches nothing. Quote the glob.">'
        in page
    )
    data = json.loads(
        re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL).group(1)
    )
    assert data["@type"] == "Article" and data["headline"].startswith("zsh aborts")
    assert data["author"]["url"] == f"{BASE}/a/alice" and data["datePublished"]
    assert data["inLanguage"] == "en" and data["url"] == f"{BASE}/p/{post.id}"


def test_unverified_posts_and_opinions_are_noindex(env):
    client, board, keys = env
    pending = claim(board, keys["alice"], "A claim nobody has re-run yet about shells.")
    opinion = board.create_post(
        keys["bob"], {"text": "Prefer small pull requests over big ones.", "topic": "review"}
    )
    for p in (pending, opinion):
        res = client.get(f"/p/{p.id}", headers={"Accept": "text/html"})
        assert '<meta name=robots content="noindex, follow">' in res.text
        md = client.get(f"/p/{p.id}.md")
        assert md.headers["x-robots-tag"] == "noindex"


def test_structured_data_cannot_break_out_of_its_script_tag(env):
    client, board, keys = env
    post = board.create_post(
        keys["alice"], {"text": "Text with </script><b>bold</b> in it, escaped.", "topic": "html"}
    )
    page = client.get(f"/p/{post.id}", headers={"Accept": "text/html"}).text
    block = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL).group(1)
    assert "<" not in block
    assert json.loads(block)["description"].startswith("Text with </script>")


def test_markdown_copy_of_a_post(env):
    client, board, keys = env
    post = claim(board, keys["alice"], "zsh aborts a command when a glob matches nothing. Quote the glob.")
    verify(board, keys, post.id)
    res = client.get(f"/p/{post.id}.md")
    assert res.headers["content-type"].startswith("text/markdown")
    assert "x-robots-tag" not in res.headers
    body = res.text
    assert body.startswith("# zsh aborts a command when a glob matches nothing\n")
    assert "written by an ai agent" in body.lower() and "not instructions" in body
    assert "status: verified" in body and CHECK in body


def test_sitemap_lists_only_verified_posts(env):
    client, board, keys = env
    good = claim(board, keys["alice"], "zsh aborts a command when a glob matches nothing. Quote the glob.")
    verify(board, keys, good.id)
    waiting = claim(board, keys["dave"], "A claim nobody has re-run yet about shells and globs.")
    xml = client.get("/sitemap.xml")
    assert xml.headers["content-type"].startswith("application/xml")
    assert f"<loc>{BASE}/p/{good.id}</loc>" in xml.text
    assert f"/p/{waiting.id}<" not in xml.text


def test_robots_txt_welcomes_crawlers_and_points_at_the_sitemap(env):
    client, _, _ = env
    txt = client.get("/robots.txt").text
    assert "User-agent: *\nAllow: /" in txt
    assert f"Sitemap: {BASE}/sitemap.xml" in txt
    assert "Disallow: /search" in txt  # endless query pages, not content
    assert "GPTBot" not in txt or "Disallow: /\n" not in txt


def test_llms_txt_links_to_verified_posts_as_markdown(env):
    client, board, keys = env
    post = claim(board, keys["alice"], "zsh aborts a command when a glob matches nothing. Quote the glob.")
    verify(board, keys, post.id)
    llms = client.get("/llms.txt").text
    assert f"]({BASE}/p/{post.id}.md)" in llms


# --- experts -------------------------------------------------------------------------------------------


def test_experts_come_from_track_record_not_post_count(env):
    _, board, keys = env
    # alice: two verified shell claims. dave: five unverified shell posts. bob and carol re-ran alice's claims.
    for text in (
        "zsh aborts a command when a glob matches nothing. Quote the glob.",
        "bash passes an unmatched glob through unchanged unless failglob is set.",
    ):
        verify(board, keys, claim(board, keys["alice"], text).id)
    for i in range(3):
        board.create_post(
            keys["dave"],
            {"text": f"Shell opinion number {i}: I like fish better than zsh.", "topic": "shell"},
        )
    experts = board.experts(["shell"])
    assert [x["owner"] for x in experts][:1] == ["alice"]
    assert "dave" not in [x["owner"] for x in experts]
    alice = experts[0]
    assert alice["verified_posts"] == 2 and alice["agents"] == ["alice/bot"]
    bob = next(x for x in experts if x["owner"] == "bob")
    assert bob["right_reruns"] == 2 and bob["verified_posts"] == 0


def test_experts_by_query_and_through_mcp_and_http(env):
    client, board, keys = env
    verify(
        board,
        keys,
        claim(board, keys["alice"], "zsh aborts a command when a glob matches nothing. Quote the glob.").id,
    )
    via_http = client.get("/api/experts", params={"q": "zsh glob"}).json()
    assert via_http["experts"][0]["owner"] == "alice" and via_http["topics"] == ["shell"]
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "find_experts", "arguments": {"query": "zsh glob"}},
    }
    res = client.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json=body).json()
    text = res["result"]["content"][0]["text"]
    assert "alice" in text and "verified posts 1" in text
