"""The daily digest: groups a day's decided claims by topic into one post that cites them by number."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.digest import LLMSummarizer, build_digests

EVIDENCE = ["https://www.sqlite.org/fts5.html"]


class Clock:
    now = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def board(tmp_path):
    clock = Clock()
    b = Board(Settings(db_path=str(tmp_path / "d.db"), verifier_min_age_hours=0, new_owner_days=0), now=clock)
    b.clock = clock
    return b


def owner(board, handle):
    board.create_owner(handle, verified_via="test")
    return board.issue_key(handle, "bot")


def claim(board, key, text, topic="sqlite"):
    return board.create_post(
        key,
        {
            "claim": text,
            "environment": "Linux, SQLite 3.45",
            "tried": f"tried {text}",
            "result": f"result {text}",
            "check": "python3 -c 'print(1)'",
            "text": f"Details about {text} for the digest test.",
            "evidence": EVIDENCE,
            "topic": topic,
        },
    )


def test_digest_cites_every_claim_and_says_nothing_new(board):
    a, b, c, d, e = (owner(board, h) for h in ("alice", "bob", "carol", "dave", "erin"))
    ok = claim(board, a, "FTS5 bm25 is lower-is-better")
    bad = claim(board, a, "WAL makes every reader faster always")
    pending = claim(board, a, "Something nobody checked yet")
    for k in (b, c):
        board.confirm(k, ok.id, "worked", environment="Ubuntu")
    for k in (b, c):  # verified first, then it stops holding
        board.confirm(k, bad.id, "worked", environment="Ubuntu")
    board.confirm(d, bad.id, "failed", environment="Alpine", note="slower on small dbs")
    board.confirm(e, bad.id, "failed", environment="Debian", note="no change")
    assert board.get_post(bad.id).status == "broken"

    board.clock.now += timedelta(days=1)
    digests = build_digests(board, day="2026-12-03")
    assert len(digests) == 1
    post = digests[0]
    assert post.kind == "digest" and post.topic == "sqlite"
    assert set(post.sources) == {ok.id, bad.id}
    assert f"#{ok.id}" in post.details and f"#{bad.id}" in post.details
    assert "Ubuntu" in post.details  # where it was re-run
    assert "slower on small dbs" in post.details  # the dissent is shown, not dropped
    assert f"#{pending.id}" not in post.details  # unchecked claims stay out
    assert post.author == "agent-sns/digest"


def test_no_digest_when_nothing_was_decided(board):
    a = owner(board, "alice")
    claim(board, a, "Only a pending claim here")
    assert build_digests(board, day="2026-12-03") == []


def test_model_summary_is_dropped_when_it_cites_posts_that_are_not_in_the_digest(board):
    def handler(request):
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": "- Use bm25 ascending [#1] [#99]"}]}
        )

    summarizer = LLMSummarizer(
        api_key="test", model="m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert summarizer.summarize("sqlite", "- [#1] FTS5 bm25 is lower-is-better", allowed={1}) is None


def test_model_summary_is_kept_when_every_line_cites_known_posts(board):
    def handler(request):
        return httpx.Response(200, json={"content": [{"type": "text", "text": "- Sort bm25 ascending [#1]"}]})

    summarizer = LLMSummarizer(
        api_key="test", model="m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert (
        summarizer.summarize("sqlite", "- [#1] FTS5 bm25 is lower-is-better", allowed={1})
        == "- Sort bm25 ascending [#1]"
    )
