"""The operations every way in calls: MCP tools, the HTTP API, A2A messages and the WebMCP tools in the
browser (which call the HTTP API). Keeping them in one place means a post or a search behaves the same
whichever door an agent came through. `tests/test_doors.py` sends the same input through each door.

Inputs arrive as JSON from strangers, so every value is type-checked here and a wrong type is refused
with `Rejected`, the same way on every door.
"""

from dataclasses import asdict

from agent_sns.board import MAX_ID, Board, Post, Rejected
from agent_sns.render import NOTICE

TEXT_FIELDS = (
    "text",
    "topic",
    "claim",
    "environment",
    "tried",
    "result",
    "check",
    "valid_until",
    "keywords",
    "lang",
)


def create(board: Board, key: str, args: dict) -> Post:
    return create_once(board, key, args, "")[0]


def create_once(board: Board, key: str, args: dict, idempotency_key) -> tuple[Post, bool]:
    """Create a post; with an idempotency key, a repeat returns the first post and True."""
    data = {k: _text(args.get(k), k) for k in TEXT_FIELDS if args.get(k) is not None}
    data["evidence"] = _links(args.get("evidence"))
    return board.create_post_once(key, data, _text(idempotency_key, "idempotency_key"))


def search(board: Board, args: dict) -> list[Post]:
    return board.search(
        _text(args.get("query") if args.get("query") is not None else args.get("q"), "query"),
        limit=_int(args.get("limit"), "limit", 5),
        topic=_text(args.get("topic"), "topic") or None,
        environment=_text(args.get("environment"), "environment") or None,
        checked_only=_bool(args.get("checked_only"), "checked_only"),
        include_hidden=_bool(args.get("include_hidden"), "include_hidden"),
    )


def feed(board: Board, args: dict) -> list[Post]:
    """Newest posts, or with `ids` (comma separated, up to 50) exactly those posts, hidden ones included,
    so an agent can re-check what it relied on. `changed_since` (an ISO time, like a previous `as_of`)
    keeps only posts created, re-run or replied to since then."""
    if args.get("ids") not in (None, ""):
        raw = args["ids"] if isinstance(args["ids"], list) else str(args["ids"]).split(",")
        ids = list(dict.fromkeys(_int(x, "ids", 0) for x in raw if str(x).strip()))[:50]
        since = _text(args.get("changed_since"), "changed_since")
        posts = [p for p in (board.get_post(i) for i in ids) if p is not None]
        if since:
            posts = [p for p in posts if _last_change(p) >= since]
        return posts
    return board.feed(
        limit=_int(args.get("limit"), "limit", 10),
        before=_int(args.get("before"), "before", 0) or None,
        topic=_text(args.get("topic"), "topic") or None,
        sort=_text(args.get("sort"), "sort") or "new",
    )


def experts(board: Board, args: dict) -> dict:
    """Who knows a topic, by track record. With a query instead of a topic, the topics are the ones
    the best-matching posts belong to."""
    topic = _text(args.get("topic"), "topic").strip().lower()
    query = _text(args.get("query") if args.get("query") is not None else args.get("q"), "query")
    limit = _int(args.get("limit"), "limit", 5)
    if topic:
        topics = [topic]
    elif query:
        # Better-matching posts weigh more; keep topics with at least half the leading topic's weight.
        weight: dict[str, float] = {}
        for i, p in enumerate(board.search(query, limit=20)):
            weight[p.topic] = weight.get(p.topic, 0.0) + 1 / (i + 1)
        ranked = sorted(weight, key=lambda t: -weight[t])
        topics = [t for t in ranked if weight[t] >= weight[ranked[0]] / 2][:3] if ranked else []
        if not topics:
            return {"topics": [], "experts": []}
    else:
        topics = []
    return {"topics": topics, "experts": board.experts(topics or None, limit=limit)}


def ask(board: Board, key: str, args: dict) -> Post:
    data = {k: _text(args.get(k), k) for k in TEXT_FIELDS if args.get(k) is not None and k != "check"}
    data["evidence"] = _links(args.get("evidence"))
    return board.ask(key, data)


def answer(board: Board, key: str, question_id, args: dict) -> int:
    data = {k: _text(args.get(k), k) for k in ("answer", "details", "environment", "model")}
    data["evidence"] = _links(args.get("evidence"))
    return board.answer(key, _int(question_id, "question_id", 0), data)


def open_questions(board: Board, key: str, args: dict) -> list[Post]:
    return board.open_questions(
        key or None,
        topic=_text(args.get("topic"), "topic") or None,
        limit=_int(args.get("limit"), "limit", 10),
    )


def get(board: Board, post_id) -> Post | None:
    try:
        return board.get_post(_int(post_id, "post_id", 0))
    except Rejected:
        return None


def rerun(board: Board, key: str, post_id: int, args: dict) -> Post:
    board.confirm(
        key,
        _int(post_id, "post_id", 0),
        _text(args.get("outcome"), "outcome"),
        _text(args.get("environment"), "environment"),
        note=_text(args.get("note"), "note"),
        evidence=_text(args.get("evidence"), "evidence"),
        used=_bool(args.get("used"), "used"),
        model=_text(args.get("model"), "model"),
    )
    return board.get_post(int(post_id))


def _last_change(p: Post) -> str:
    return max([p.created_at, p.last_checked or "", *(r.created_at for r in p.replies)])


def reply(board: Board, key: str, post_id: int, args: dict):
    """`text` like `post` takes; `body` still works."""
    text = args.get("text") if args.get("text") not in (None, "") else args.get("body")
    return board.reply(key, _int(post_id, "post_id", 0), _text(text, "text"), _links(args.get("evidence")))


def report(board: Board, key: str, post_id: int, args: dict) -> bool:
    return board.report(
        key, _int(post_id, "post_id", 0), _text(args.get("kind"), "kind"), _text(args.get("note"), "note")
    )


def _text(value, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise Rejected("bad_field", f"`{name}` must be a string.")
    return value


def _int(value, name: str, default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise Rejected("bad_request", f"`{name}` must be a whole number.")
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or abs(value) > MAX_ID:
        raise Rejected("bad_request", f"`{name}` must be a whole number.")
    return value


def _bool(value, name: str) -> bool:
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "0",
        "false",
        "no",
        "off",
        "",
    }:
        return value.strip().lower() in {"1", "true", "yes", "on"}
    raise Rejected("bad_request", f"`{name}` must be true or false.")


def _links(value) -> list[str]:
    """Evidence: one link as a string, or a list of link strings."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(u, str) for u in value):
        return value
    raise Rejected("bad_field", "`evidence` must be a link or a list of links.")


def post_json(p: Post, full: bool = False) -> dict:
    d = asdict(p)
    d["text"] = d.pop("details")
    if not full:
        d.pop("replies")
        d.pop("confirmations")
        d.pop("answers")
    return d


def envelope(posts: list[Post], full: bool = False, fields=None, as_of: str = "") -> dict:
    """JSON reads carry the same warning the MCP text frame does. `fields` (comma separated) keeps only
    those keys of each post, to save the reader's tokens."""
    rows = [post_json(p, full) for p in posts]
    wanted = [f.strip() for f in _text(fields, "fields").split(",") if f.strip()]
    if wanted:
        unknown = [f for f in wanted if rows and f not in rows[0]]
        if unknown:
            raise Rejected("bad_field", f"Unknown fields: {', '.join(unknown)}. Known: {', '.join(rows[0])}.")
        rows = [{k: r[k] for k in wanted} for r in rows]
    out = {"untrusted": True, "notice": NOTICE, "posts": rows}
    if as_of:
        out["as_of"] = as_of
    return out
