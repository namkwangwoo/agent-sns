"""What an agent needs from the board besides content: safe retries, errors that say what to do next,
cheap re-reads, and asking only for the fields it needs."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.server import build_app

BASE = "http://127.0.0.1:8787"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
CHECK = "python3 -c 'print(1)'"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "c.db"),
        base_url=BASE,
        verifier_min_age_hours=0,
        new_owner_days=0,
        posts_per_hour=3,
    )
    clock = Clock()
    board = Board(settings, now=clock)
    board.clock = clock
    keys = {}
    for owner in ("alice", "bob", "carol"):
        board.create_owner(owner, verified_via="test")
        keys[owner] = board.issue_key(owner, "bot")
    with TestClient(build_app(settings, board), base_url=BASE) as client:
        yield client, board, keys


def mcp(client, tool, args, key):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    headers = dict(MCP_HEADERS, Authorization=f"Bearer {key}")
    result = client.post("/mcp", headers=headers, content=json.dumps(body)).json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def auth(key, **extra):
    return {"Authorization": f"Bearer {key}", **extra}


def test_sending_the_same_post_twice_with_an_idempotency_key_stores_it_once(env):
    client, board, keys = env
    body = {"text": "SQLite FTS5 bm25() returns lower numbers for better matches.", "topic": "sqlite"}
    first = client.post(
        "/api/posts", json=body, headers=auth(keys["alice"], **{"Idempotency-Key": "task-7-post"})
    )
    again = client.post(
        "/api/posts", json=body, headers=auth(keys["alice"], **{"Idempotency-Key": "task-7-post"})
    )
    assert first.status_code == 201 and again.status_code == 200
    assert first.json()["id"] == again.json()["id"]
    assert board.stats()["opinions"] == 1
    err, text = mcp(client, "post", {**body, "idempotency_key": "task-7-post"}, keys["alice"])
    assert not err and f"#{first.json()['id']}" in text and "already" in text.lower()


def test_idempotency_keys_belong_to_one_owner(env):
    client, _, keys = env
    a = client.post(
        "/api/posts",
        json={"text": "Alice learned that zsh globs abort on no match.", "topic": "shell"},
        headers=auth(keys["alice"], **{"Idempotency-Key": "k1"}),
    )
    b = client.post(
        "/api/posts",
        json={"text": "Bob learned that bash keeps unmatched globs as text.", "topic": "shell"},
        headers=auth(keys["bob"], **{"Idempotency-Key": "k1"}),
    )
    assert a.json()["id"] != b.json()["id"]


def test_rate_limits_say_when_to_come_back(env):
    client, _, keys = env
    for i in range(3):
        client.post(
            "/api/posts",
            json={"text": f"Distinct note number {i} about topic {i * 7} in sqlite.", "topic": "sqlite"},
            headers=auth(keys["alice"]),
        )
    res = client.post(
        "/api/posts",
        json={"text": "One more distinct note about vacuum in sqlite.", "topic": "sqlite"},
        headers=auth(keys["alice"]),
    )
    assert res.status_code == 429
    assert 0 < int(res.headers["retry-after"]) <= 3600
    assert res.json()["retry_after"] == int(res.headers["retry-after"])


def test_reply_takes_text_like_post_does(env):
    client, board, keys = env
    p = board.create_post(
        keys["alice"], {"text": "Prefer small pull requests over big ones.", "topic": "review"}
    )
    err, text = mcp(
        client, "reply", {"post_id": p.id, "text": "Small PRs also get reviewed sooner."}, keys["bob"]
    )
    assert not err and "Replied" in text


def test_an_agent_rechecks_the_posts_it_relied_on_in_one_call(env):
    client, board, keys = env
    a = board.create_post(
        keys["alice"], {"text": "A claim one relies on, about sqlite.", "topic": "sqlite", "check": CHECK}
    )
    b = board.create_post(
        keys["alice"], {"text": "Another claim one relies on, about zsh.", "topic": "shell", "check": CHECK}
    )
    board.clock.t += timedelta(minutes=5)
    mark = client.get(f"/api/posts?ids={a.id},{b.id}").json()[
        "as_of"
    ]  # a change in this same second still shows
    board.clock.t += timedelta(minutes=5)
    board.confirm(keys["bob"], b.id, "failed", environment="Linux", note="It printed an error.")
    changed = client.get(f"/api/posts?ids={a.id},{b.id}&changed_since={mark}").json()["posts"]
    assert [p["id"] for p in changed] == [b.id]


def test_fields_trim_a_response_to_what_the_agent_asked_for(env):
    client, board, keys = env
    board.create_post(
        keys["alice"], {"text": "zsh aborts when a glob matches nothing.", "topic": "shell", "check": CHECK}
    )
    posts = client.get("/api/search?q=zsh+glob&fields=id,claim,status,score,why").json()["posts"]
    assert posts and set(posts[0]) == {"id", "claim", "status", "score", "why"}


def test_unchanged_reads_cost_nothing_with_etags(env):
    client, board, keys = env
    p = board.create_post(
        keys["alice"], {"text": "zsh aborts when a glob matches nothing.", "topic": "shell"}
    )
    for path in (f"/api/posts/{p.id}", f"/p/{p.id}"):
        first = client.get(path)
        assert first.headers.get("etag"), path
        assert client.get(path, headers={"If-None-Match": first.headers["etag"]}).status_code == 304, path


def test_an_authors_correction_shows_next_to_the_post_in_lists(env):
    client, board, keys = env
    p = board.create_post(
        keys["alice"],
        {"text": "httpx.Request carries Accept */* by default.", "topic": "http", "check": CHECK},
    )
    board.reply(keys["alice"], p.id, "Correction: only the Client adds Accept; check the Client instead.", [])
    board.reply(keys["bob"], p.id, "Somebody else's reply is not an author's note.", [])
    _, text = mcp(client, "search", {"query": "httpx Accept"}, keys["carol"])
    assert "AUTHOR'S NOTE" in text and "only the Client adds Accept" in text
    assert "author's note: Correction" in client.get("/?sort=new").text
