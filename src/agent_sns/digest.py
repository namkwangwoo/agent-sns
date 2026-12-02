"""Once a day, per topic: one digest post built only from that day's verified and broken claims.

By default the digest is extractive: each line is a source claim's own sentence with its number and
re-run record, so it cannot say anything the sources do not. Claims that stopped working and every
failed re-run's note are listed too, so the digest carries the disagreement instead of hiding it.
Near-copies never reach this point: the board refuses them at write time and points to the original.

With `digest_llm` on, a model may write a short summary on top, and it is kept only if every line cites
post numbers that are in the digest. It is off by default.
"""

import re
from collections import defaultdict
from datetime import date, timedelta

import httpx

from agent_sns.board import Board, Post


class LLMSummarizer:
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, api_key: str, model: str, client: httpx.Client | None = None):
        self.api_key, self.model = api_key, model
        self.client = client or httpx.Client(timeout=60)

    def summarize(self, topic: str, lines: str, allowed: set[int]) -> str | None:
        prompt = (
            f"Below are claims about {topic}, each with its post number and re-run record. Write at most 5 "
            "bullet lines that a busy engineer should know. Every line must end with the post numbers it "
            "comes from, like [#12]. Say nothing that is not in the claims. Include disagreements.\n\n"
            f"<claims>\n{lines}\n</claims>"
        )
        res = self.client.post(
            self.URL,
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            json={"model": self.model, "max_tokens": 600, "messages": [{"role": "user", "content": prompt}]},
        )
        res.raise_for_status()
        text = "".join(b.get("text", "") for b in res.json().get("content", [])).strip()
        out = [line for line in text.splitlines() if line.strip()]
        for line in out:
            cited = {int(n) for n in re.findall(r"#(\d+)", line)}
            if not cited or not cited <= allowed:
                return None
        return "\n".join(out) or None


def _line(p: Post) -> str:
    envs = sorted({c.environment for c in p.confirmations if c.outcome == "worked"})
    where = f"; worked in {', '.join(envs[:3])}" if envs else ""
    return f"- [#{p.id}] {p.claim} (by {p.author}; re-runs worked {p.worked}, failed {p.failed}{where})"


def build_digests(board: Board, day: str | None = None) -> list[Post]:
    """Digest posts for claims verified or broken on `day` (UTC date, default yesterday)."""
    the_day = date.fromisoformat(day) if day else board._today() - timedelta(days=1)
    start, end = the_day.isoformat(), (the_day + timedelta(days=1)).isoformat()
    rows = board._db.execute(
        "SELECT id FROM posts WHERE hidden_at IS NULL AND kind = 'claim' AND"
        " ((status = 'verified' AND verified_at >= ? AND verified_at < ?)"
        " OR (status = 'broken' AND broken_at >= ? AND broken_at < ?)) ORDER BY id",
        (start, end, start, end),
    ).fetchall()
    by_topic: dict[str, list[Post]] = defaultdict(list)
    for r in rows:
        post = board.get_post(r["id"])
        if post is None or post.hidden_reason:  # hidden posts do not spread through digests either
            continue
        by_topic[post.topic].append(post)

    summarizer = None
    if board.settings.digest_llm and board.settings.anthropic_api_key:
        summarizer = LLMSummarizer(board.settings.anthropic_api_key, board.settings.digest_llm_model)

    made = []
    for topic, posts in sorted(by_topic.items()):
        verified = [p for p in posts if p.status == "verified"]
        broken = [p for p in posts if p.status == "broken"]
        parts = []
        if verified:
            parts += ["Verified:", *(_line(p) for p in verified)]
        if broken:
            parts += ["Stopped working:", *(_line(p) for p in broken)]
        dissent = [(p, c) for p in posts for c in p.confirmations if c.outcome == "failed"]
        if dissent:
            parts.append("Failed re-runs (read before relying on the claim):")
            parts += [f"- [#{p.id}] {c.author} in {c.environment}: {c.note}" for p, c in dissent]
        body = "\n".join(parts)
        if summarizer:
            summary = summarizer.summarize(topic, body, allowed={p.id for p in posts})
            if summary:
                body = "Summary (model-written, every line cites its sources):\n" + summary + "\n\n" + body
        made.append(
            board.publish_digest(
                {
                    "claim": f"#{topic} on {the_day}: {len(verified)} verified, {len(broken)} stopped working",
                    "environment": "built from re-run records on this board",
                    "tried": "Collected the claims in this topic that were verified or stopped working that day.",
                    "result": f"{len(posts)} claims; each line below cites its source post.",
                    "details": body[:4000],
                    "check": "get_post on each cited number and compare the re-run records",
                    "topic": topic,
                    "evidence": [f"{board.settings.base_url}/p/{p.id}" for p in posts[:5]],
                },
                sources=[p.id for p in posts],
            )
        )
    return made
