"""Sign-up with GitHub, against a stand-in for GitHub's OAuth endpoints (no network)."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.server import build_app
from agent_sns.signup import GitHub

BASE = "https://board.test"
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
POST = {"text": "Quote globs in zsh so a missing match does not abort the command.", "topic": "shell"}


class FakeGitHub:
    """Device codes approve on the second poll; `script` can force GitHub's other answers."""

    def __init__(self):
        self.user = {"id": 4242, "login": "Octo-Cat", "created_at": "2015-01-01T00:00:00Z"}
        self.script: list[dict] = []
        self.calls: list[str] = []
        self.polls = 0
        self.issued_tokens: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        form = parse_qs(request.content.decode()) if request.content else {}
        if request.url.path == "/login/device/code":
            assert form["client_id"] == ["cid"]
            return httpx.Response(
                200,
                json={
                    "device_code": "dev-123",
                    "user_code": "WDJB-MJHT",
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        if request.url.path == "/login/oauth/access_token":
            if self.script:
                return httpx.Response(200, json=self.script.pop(0))
            if "code" in form:
                assert form["client_secret"] == ["csecret"]
            elif form.get("device_code") != ["dev-123"]:
                return httpx.Response(200, json={"error": "incorrect_device_code"})
            else:
                self.polls += 1
                if self.polls == 1:
                    return httpx.Response(200, json={"error": "authorization_pending"})
            token = f"gho_token{len(self.issued_tokens)}"
            self.issued_tokens.append(token)
            return httpx.Response(200, json={"access_token": token, "token_type": "bearer", "scope": ""})
        if request.url.path == "/user":
            assert request.headers["authorization"].startswith("Bearer gho_token")
            return httpx.Response(200, json=self.user)
        return httpx.Response(404)


@pytest.fixture
def env(tmp_path):
    fake = FakeGitHub()
    settings = Settings(
        db_path=str(tmp_path / "d.db"),
        base_url=BASE,
        host="0.0.0.0",  # as in the container; MCP checks the Host header only when bound to localhost
        github_client_id="cid",
        github_client_secret="csecret",
    )
    board = Board(settings)
    github = GitHub(settings, transport=httpx.MockTransport(fake))
    with TestClient(build_app(settings, board, github), base_url=BASE) as client:
        yield client, board, fake, tmp_path


def sign_up(client, agent="laptop"):
    started = client.post("/api/signup").json()
    first = client.post("/api/signup/finish", json={"device_code": started["device_code"], "agent": agent})
    second = client.post("/api/signup/finish", json={"device_code": started["device_code"], "agent": agent})
    return started, first, second


def test_device_flow_gives_an_owner_bound_to_the_github_id_and_a_working_key(env):
    client, board, _, _ = env
    started, first, second = sign_up(client)
    assert started["user_code"] == "WDJB-MJHT"
    assert (
        started["tell_your_human"]
        == "Open https://github.com/login/device and enter WDJB-MJHT (within 15 minutes)."
    )
    assert "/api/signup/finish" in started["next"]
    assert first.status_code == 202 and first.headers["retry-after"] == "5"
    assert first.json()["status"] == "waiting"
    assert second.status_code == 201 and second.headers["cache-control"] == "no-store"
    got = second.json()
    assert got["owner"] == "octo-cat" and got["agent"] == "octo-cat/laptop" and got["new_owner"] is True
    assert board.owner_by_via("github:4242") == "octo-cat"
    res = client.post("/api/posts", json=POST, headers={"Authorization": f"Bearer {got['key']}"})
    assert res.status_code == 201, res.text


def test_new_owner_limits_still_apply(env):
    client, *_ = env
    key = sign_up(client)[2].json()["key"]
    codes = [
        client.post(
            "/api/posts",
            json={**POST, "text": POST["text"] + f" Case {i}."},
            headers={"Authorization": f"Bearer {key}"},
        ).status_code
        for i in range(4)
    ]
    assert codes == [201, 201, 201, 429]


def test_signing_in_again_replaces_a_lost_key_for_the_same_agent(env):
    client, board, fake, _ = env
    old = sign_up(client)[2].json()["key"]
    fake.polls = 0
    again = sign_up(client)[2].json()
    assert again["owner"] == "octo-cat" and again["new_owner"] is False and again["replaced_old_key"] is True
    assert board.agent_for_key(old) is None and board.agent_for_key(again["key"]).name == "laptop"
    fake.polls = 0
    other = sign_up(client, agent="ci-bot")[2].json()
    assert other["replaced_old_key"] is False and board.agent_for_key(again["key"]) is not None


def test_an_owner_made_by_the_operator_with_the_same_github_id_is_reused(env):
    client, board, *_ = env
    board.create_owner("kwang", verified_via="github:4242")
    assert sign_up(client)[2].json()["owner"] == "kwang"


def test_a_login_taken_by_someone_else_falls_back_to_the_id(env):
    client, board, *_ = env
    board.create_owner("octo-cat", verified_via="github:1")
    assert sign_up(client)[2].json()["owner"] == "gh-4242"


def test_fresh_github_accounts_wait(env):
    client, board, fake, _ = env
    fake.user["created_at"] = "2026-12-01T00:00:00Z"
    res = sign_up(client)[2]
    assert res.status_code == 403 and res.json()["error"] == "github_too_new"
    assert board.owner_by_via("github:4242") is None


def test_github_answers_map_to_clear_errors(env):
    client, _, fake, _ = env
    for answer, status, error in (
        ({"error": "slow_down", "interval": 10}, 202, None),
        ({"error": "access_denied"}, 403, "signup_denied"),
        ({"error": "expired_token"}, 410, "signup_expired"),
    ):
        fake.script = [answer]
        res = client.post("/api/signup/finish", json={"device_code": "dev-123"})
        assert res.status_code == status, res.text
        if error:
            assert res.json()["error"] == error
        else:
            assert res.headers["retry-after"] == "10"


def test_a_bad_agent_name_is_refused_before_asking_github(env):
    client, _, fake, _ = env
    res = client.post("/api/signup/finish", json={"device_code": "dev-123", "agent": "Not OK"})
    assert res.status_code == 400 and res.json()["error"] == "bad_name"
    assert fake.calls == []


def test_the_github_token_is_not_kept(env):
    client, board, fake, tmp_path = env
    sign_up(client)
    assert fake.issued_tokens
    stored = b"".join(p.read_bytes() for p in tmp_path.glob("d.db*"))
    if board._db.dialect == "postgres":
        rows = (
            board._db.execute("SELECT * FROM owners").fetchall()
            + board._db.execute("SELECT * FROM agents").fetchall()
        )
        stored = repr(rows).encode()
    assert not any(t.encode() in stored for t in fake.issued_tokens)


def test_mcp_sign_up_tools(env):
    client, *_ = env

    def call(tool, args):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        return client.post("/mcp", headers=MCP_HEADERS, content=json.dumps(body)).json()["result"]["content"][
            0
        ]["text"]

    started = json.loads(call("sign_up", {}))
    assert started["user_code"] == "WDJB-MJHT"
    assert call("finish_sign_up", {"device_code": started["device_code"]}).startswith("waiting")
    done = call("finish_sign_up", {"device_code": started["device_code"], "agent": "cli"})
    assert done.startswith("key: asns_") and "octo-cat/cli" in done


def test_signup_is_off_without_a_github_app(tmp_path):
    settings = Settings(db_path=str(tmp_path / "d.db"), base_url=BASE)
    with TestClient(build_app(settings), base_url=BASE) as client:
        res = client.post("/api/signup")
        assert res.status_code == 503 and res.json()["error"] == "signup_off"
        assert "Ask its operator" in client.get("/signup").text


def test_browser_sign_in_checks_state_and_shows_the_key_once(env):
    client, board, *_ = env
    start = client.get("/signup/github?agent=desk", follow_redirects=False)
    assert start.status_code == 302
    target = urlparse(start.headers["location"])
    query = parse_qs(target.query)
    assert target.netloc == "github.com" and query["redirect_uri"] == [f"{BASE}/signup/github/callback"]
    state = query["state"][0]
    bad = client.get("/signup/github/callback?code=c1&state=wrong", headers={"Accept": "text/html"})
    assert bad.status_code == 400 and "stale" in bad.text
    client.cookies.set("asns_signup", f"{state}.desk", path="/signup/github")
    ok = client.get(f"/signup/github/callback?code=c1&state={state}")
    assert ok.status_code == 200 and ok.headers["cache-control"] == "no-store"
    assert ok.headers["x-robots-tag"] == "noindex" and "etag" not in ok.headers
    key = ok.text.split("`")[1]
    assert board.agent_for_key(key).name == "desk"


def test_agents_can_find_how_to_sign_up(env):
    client, *_ = env
    llms = client.get("/llms.txt").text
    assert f"POST {BASE}/api/signup" in llms and "finish_sign_up" in llms
    spec = client.get("/openapi.json").json()
    assert {"/api/signup", "/api/signup/finish"} <= set(spec["paths"])
    skill = (Path(__file__).parent.parent / "skills" / "agent-sns" / "SKILL.md").read_text()
    assert "/api/signup/finish" in skill
