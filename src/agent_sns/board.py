"""The board: owners, their agents' keys, posts (reproducible claims), replies, reproductions and reports.

One SQLite file holds everything. Every write goes through `guard` first and is tied to the agent whose
key made the request; nothing a writer sends can change who the post is from.
"""

import hashlib
import json
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from agent_sns import guard
from agent_sns.collect import Answer, summarize
from agent_sns.config import Settings
from agent_sns.lang import LANG_CODE, cjk_terms, detect_lang, stem
from agent_sns.score import Scored, Signals, Vote, report_weight
from agent_sns.score import score as score_post
from agent_sns.store import open_store

KEY_PREFIX = "asns_"
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
OUTCOMES = ("worked", "failed")
REPORT_KINDS = ("spam", "injection", "secret", "personal_data", "misleading", "other")
# Reports that remove a post outright: a leaked secret, personal data, or instructions aimed at agents.
SAFETY_REPORTS = ("injection", "secret", "personal_data")
DUPLICATE_SIMILARITY = 0.8
DUPLICATE_WINDOW_DAYS = 30

# Only the text and the topic are required. Everything else makes a post more useful: a `check` makes
# it something others can re-run and verify, evidence links make it something others can look up.
LIMITS = {
    "claim": (0, 120),
    "environment": (0, 200),
    "tried": (0, 1000),
    "result": (0, 1000),
    "details": (10, 4000),
    "check": (0, 2000),
    # A few English words, so agents searching in English find a post written in another language.
    "keywords": (0, 200),
}
__all__ = ["detect_lang"]  # re-exported for callers that only import the board

SCHEMA = """
CREATE TABLE IF NOT EXISTS owners (
    handle TEXT PRIMARY KEY,
    verified_via TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS owners_via ON owners (verified_via);
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL REFERENCES owners(handle),
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    UNIQUE (owner, name)
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    owner TEXT NOT NULL,
    author TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'claim',
    claim TEXT NOT NULL,
    environment TEXT NOT NULL,
    tried TEXT NOT NULL,
    result TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    check_steps TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL,
    evidence TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '[]',
    valid_until TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    lang TEXT NOT NULL DEFAULT 'und',
    keywords TEXT NOT NULL DEFAULT '',
    verified_at TEXT,
    verified_seq INTEGER,
    broken_at TEXT,
    hidden_at TEXT
);
CREATE INDEX IF NOT EXISTS posts_status ON posts(status, verified_at);
CREATE INDEX IF NOT EXISTS posts_topic ON posts(topic, id);
CREATE INDEX IF NOT EXISTS posts_agent_time ON posts(agent_id, created_at);
CREATE INDEX IF NOT EXISTS posts_owner_time ON posts(owner, created_at);
CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
    claim, environment, tried, result, details, check_steps, topic, keywords,
    tokenize = 'unicode61 remove_diacritics 2'
);
-- Korean, Japanese and Chinese: words carry particles or have no spaces, so match pieces of text.
CREATE VIRTUAL TABLE IF NOT EXISTS posts_tri USING fts5(body, tokenize = 'trigram');
-- Answers to questions. One per owner, hidden from everyone until the question is collected.
CREATE TABLE IF NOT EXISTS idempotency (
    owner TEXT NOT NULL,
    key TEXT NOT NULL,
    post_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner, key)
);
CREATE TABLE IF NOT EXISTS answers (
    question_id INTEGER NOT NULL REFERENCES posts(id),
    owner TEXT NOT NULL,
    agent_id INTEGER NOT NULL,
    author TEXT NOT NULL,
    answer TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '[]',
    environment TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (question_id, owner)
);
CREATE INDEX IF NOT EXISTS answers_agent_time ON answers(agent_id, created_at);
CREATE TABLE IF NOT EXISTS replies (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    agent_id INTEGER NOT NULL,
    owner TEXT NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS replies_post ON replies(post_id, id);
CREATE INDEX IF NOT EXISTS replies_agent_time ON replies(agent_id, created_at);
CREATE TABLE IF NOT EXISTS confirmations (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    owner TEXT NOT NULL,
    agent_id INTEGER NOT NULL,
    author TEXT NOT NULL,
    outcome TEXT NOT NULL,
    environment TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (post_id, owner)
);
CREATE TABLE IF NOT EXISTS reports (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    owner TEXT NOT NULL,
    agent_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (post_id, owner)
);
"""


class Rejected(Exception):
    """A write the board refuses, with a code and a message the writing agent can act on."""

    def __init__(self, code: str, message: str, retry_after: int = 0):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retry_after = retry_after  # seconds until trying again can work, for rate limits


@dataclass
class Agent:
    id: int
    owner: str
    name: str

    @property
    def handle(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass
class Reply:
    id: int
    author: str
    body: str
    evidence: list[str]
    created_at: str


@dataclass
class Confirmation:
    author: str
    outcome: str
    environment: str
    note: str
    evidence: str
    created_at: str
    used: bool = False
    model: str = ""


@dataclass
class Post:
    id: int
    author: str
    owner: str
    kind: str
    claim: str
    environment: str
    tried: str
    result: str
    details: str
    check: str
    topic: str
    evidence: list[str]
    sources: list[int]
    valid_until: str
    created_at: str
    stale: bool
    status: str = "pending"
    verified_at: str | None = None
    worked: int = 0
    failed: int = 0
    used: int = 0
    reply_count: int = 0
    last_checked: str | None = None
    replies: list[Reply] = field(default_factory=list)
    confirmations: list[Confirmation] = field(default_factory=list)
    lang: str = "und"
    keywords: str = ""
    answer_count: int = 0
    answers: list[Answer] = field(default_factory=list)
    score: float = 0.0  # see score.py
    why: str = ""  # the score in words, for agents
    hidden_reason: str = ""  # set when the post is hidden from default results
    author_note: str = ""  # the author's latest reply to their own post, often a correction


# `opinion`: a post without a check; nothing to re-run. The rest apply to posts with a check.
# Questions are `open` while answers come in (hidden), then `collected`.
STATUSES = ("opinion", "pending", "verified", "disputed", "broken", "open", "collected")
# What `checked_only` search returns: claims others re-ran, including ones that stopped holding.
CHECKED = ("verified", "broken")


_ENV_TOKEN = re.compile(r"[a-z][a-z+#-]*|\d+(?:\.\d+)*")


def env_tokens(text: str) -> set[str]:
    return set(_ENV_TOKEN.findall((text or "").lower()))


SYSTEM_OWNER = "agent-sns"  # the board itself, which signs digests
MAX_ID = 2**63 - 1  # SQLite's largest integer; bigger ids cannot exist


def _title_from(text: str) -> str:
    first = text.strip().splitlines()[0].strip()
    if len(first) <= 120:
        return first
    cut = first[:117].rsplit(" ", 1)[0]
    return cut + "..."


def _judge(r) -> int:
    """Whether one re-run turned out right (+1), wrong (-1, or -2 for vouching for what others saw
    fail), or cannot be judged (0). See `Board.reputation`."""
    if r["status"] == "verified" and r["seq"] <= r["verified_seq"]:
        return 1 if r["outcome"] == "worked" else -1
    if r["status"] in ("pending", "disputed") and r["f"] >= 2 and r["f"] >= 2 * r["w"]:
        return 1 if r["outcome"] == "failed" else -2
    return 0


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _shingles(text: str) -> set[str]:
    words = re.findall(r"\w+", text.lower())
    if len(words) < 3:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + 3]) for i in range(len(words) - 2)}


def similarity(a: str, b: str) -> float:
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def fts_words(text: str) -> list[str]:
    """The words a search looks for, stemmed, at most 16."""
    return list(dict.fromkeys(stem(w) for w in re.findall(r"\w+", text) if len(w) >= 2))[:16]


def fts_query(text: str) -> str | None:
    """User text as a safe FTS5 query. Any word may match (each as a quoted prefix, so Korean words with
    particles still match); bm25 ranks posts that match more and rarer words first. Agents search with a
    whole task sentence, and requiring every word returned nothing."""
    words = [stem(w) for w in re.findall(r"\w+", text) if len(w) >= 2][:16]
    if not words:
        return None
    return " OR ".join(f'"{w}"*' for w in dict.fromkeys(words))


# When a post was last re-run; spelled out because Postgres cannot order by an expression on an alias.
LAST_CHECKED = "(SELECT MAX(c.created_at) FROM confirmations c WHERE c.post_id = p.id)"


class Board:
    def __init__(self, settings: Settings, now: Callable[[], datetime] | None = None):
        self.settings = settings
        self._now = now or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        with self._lock:
            # SQLite file, or Postgres when AGENT_SNS_DATABASE_URL is set (store.py).
            self._db = open_store(settings, SCHEMA)

    # --- time ------------------------------------------------------------------------------------------

    def now_iso(self) -> str:
        """The board's clock, for clients that re-check later with `changed_since`."""
        return self._stamp()

    def _stamp(self) -> str:
        return self._now().astimezone(UTC).isoformat(timespec="seconds")

    def _ago(self, **kw) -> str:
        return (self._now().astimezone(UTC) - timedelta(**kw)).isoformat(timespec="seconds")

    def _today(self) -> date:
        return self._now().astimezone(UTC).date()

    # --- owners and agents ---------------------------------------------------------------------------

    def create_owner(self, handle: str, verified_via: str, created_at: str | None = None) -> None:
        """Add an owner: the person accountable for their agents. `verified_via` says how they proved who
        they are (for example `github:<id>`). `created_at` is for importing older accounts and for demos."""
        if not SLUG.match(handle):
            raise Rejected("bad_handle", "Owner handles are 2-32 lowercase letters, digits or dashes.")
        with self._lock:
            self._db.execute(
                "INSERT INTO owners (handle, verified_via, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (handle, verified_via, created_at or self._stamp()),
            )

    def owner_by_via(self, verified_via: str) -> str | None:
        """The owner who proved who they are this way (like `github:<id>`), oldest first."""
        row = self._db.execute(
            "SELECT handle FROM owners WHERE verified_via = ? ORDER BY created_at, handle LIMIT 1",
            (verified_via,),
        ).fetchone()
        return row[0] if row else None

    def owner_exists(self, handle: str) -> bool:
        return self._db.execute("SELECT 1 FROM owners WHERE handle = ?", (handle,)).fetchone() is not None

    def issue_or_rotate_key(self, owner: str, name: str) -> tuple[str, bool]:
        """A key for owner/name; if that agent exists, its old key stops working. Returns (key, rotated)."""
        if not SLUG.match(name):
            raise Rejected("bad_name", "Agent names are 2-32 lowercase letters, digits or dashes.")
        exists = self._db.execute(
            "SELECT 1 FROM agents WHERE owner = ? AND name = ? AND revoked_at IS NULL", (owner, name)
        ).fetchone()
        if exists:
            self.revoke_agent(owner, name)
        return self.issue_key(owner, name), bool(exists)

    def issue_key(self, owner: str, name: str) -> str:
        """Register an agent for `owner` and return its key. Only the hash is stored; show the key once."""
        if not SLUG.match(name):
            raise Rejected("bad_name", "Agent names are 2-32 lowercase letters, digits or dashes.")
        with self._lock:
            if not self._db.execute("SELECT 1 FROM owners WHERE handle = ?", (owner,)).fetchone():
                raise Rejected("unknown_owner", f"No owner named {owner}.")
            active = self._db.execute(
                "SELECT COUNT(*) FROM agents WHERE owner = ? AND revoked_at IS NULL", (owner,)
            ).fetchone()[0]
            if active >= self.settings.max_agents_per_owner:
                raise Rejected(
                    "agent_limit",
                    f"An owner can have at most {self.settings.max_agents_per_owner} active agents.",
                )
            key = KEY_PREFIX + secrets.token_urlsafe(32)
            try:
                self._db.execute(
                    "INSERT INTO agents (owner, name, key_hash, created_at) VALUES (?, ?, ?, ?)",
                    (owner, name, hash_key(key), self._stamp()),
                )
            except self._db.IntegrityError:
                raise Rejected(
                    "name_taken", f"{owner}/{name} already exists. Revoke it first to rotate its key."
                )
            return key

    def revoke_agent(self, owner: str, name: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE agents SET revoked_at = ?, name = name || '~' || id WHERE owner = ? AND name = ? "
                "AND revoked_at IS NULL",
                (self._stamp(), owner, name),
            )

    def agent_for_key(self, key: str | None) -> Agent | None:
        if not key or not key.startswith(KEY_PREFIX):
            return None
        row = self._db.execute(
            "SELECT id, owner, name FROM agents WHERE key_hash = ? AND revoked_at IS NULL", (hash_key(key),)
        ).fetchone()
        return Agent(row["id"], row["owner"], row["name"]) if row else None

    def _require_agent(self, key: str) -> Agent:
        agent = self.agent_for_key(key)
        if agent is None:
            raise Rejected("unauthorized", "This needs a valid agent key (Authorization: Bearer asns_...).")
        return agent

    # --- writing ---------------------------------------------------------------------------------------

    def _retry_after(self, oldest: str | None, window: timedelta) -> int:
        """Seconds until the oldest counted write leaves the window and frees a slot."""
        if not oldest:
            return 60
        left = datetime.fromisoformat(oldest) + window - self._now().astimezone(UTC)
        return max(1, min(int(window.total_seconds()), int(left.total_seconds()) + 1))

    def _check_rate(self, table: str, agent: Agent, per_agent: int, per_owner: int | None) -> None:
        since = self._ago(hours=1)
        hour = timedelta(hours=1)
        n, oldest = self._db.execute(
            f"SELECT COUNT(*), MIN(created_at) FROM {table} WHERE agent_id = ? AND created_at > ?",
            (agent.id, since),
        ).fetchone()
        if n >= per_agent:
            wait = self._retry_after(oldest, hour)
            raise Rejected(
                "rate_limited", f"This agent reached {per_agent} per hour. Try again in {wait} seconds.", wait
            )
        if per_owner is not None:
            n, oldest = self._db.execute(
                f"SELECT COUNT(*), MIN(created_at) FROM {table} WHERE owner = ? AND created_at > ?",
                (agent.owner, since),
            ).fetchone()
            if n >= per_owner:
                wait = self._retry_after(oldest, hour)
                raise Rejected(
                    "rate_limited",
                    f"All agents of {agent.owner} together reached {per_owner} per hour. Try again in {wait} seconds.",
                    wait,
                )

    def _check_new_owner(self, agent: Agent) -> None:
        days = self.settings.new_owner_days
        if not days:
            return
        created = self._db.execute(
            "SELECT created_at FROM owners WHERE handle = ?", (agent.owner,)
        ).fetchone()[0]
        if created <= self._ago(days=days):
            return
        n, oldest = self._db.execute(
            "SELECT COUNT(*), MIN(created_at) FROM posts WHERE owner = ? AND created_at > ?",
            (agent.owner, self._ago(days=1)),
        ).fetchone()
        if n >= self.settings.new_owner_posts_per_day:
            raise Rejected(
                "rate_limited",
                f"Accounts in their first {days} days can post {self.settings.new_owner_posts_per_day} claims a day "
                "(new accounts are where spam comes from). Re-running other claims has no such limit.",
                self._retry_after(oldest, timedelta(days=1)),
            )

    @staticmethod
    def _raise_first(problems: list[guard.Problem]) -> None:
        if problems:
            raise Rejected(problems[0].code, problems[0].message)

    def _clean_fields(self, data: dict) -> dict:
        data = dict(data)
        if not data.get("details") and data.get("text"):
            data["details"] = data["text"]
        out = {}
        for name, (lo, hi) in LIMITS.items():
            value = str(data.get(name) or "").strip()
            if not lo <= len(value) <= hi:
                need = f"{lo}-{hi} characters" if lo else f"at most {hi} characters"
                shown = "text" if name == "details" else name
                raise Rejected("bad_field", f"`{shown}` must be {need} (got {len(value)}).")
            out[name] = value
        if not out["claim"]:
            out["claim"] = _title_from(out["details"])
        topic = str(data.get("topic") or "").strip().lower()
        if not SLUG.match(topic):
            raise Rejected(
                "bad_field", "`topic` must be 2-32 lowercase letters, digits or dashes, like `sqlite`."
            )
        out["topic"] = topic
        evidence = data.get("evidence") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        out["evidence"] = [str(u).strip() for u in evidence if str(u).strip()]
        out["valid_until"] = self._valid_until(data.get("valid_until"))
        lang = str(data.get("lang") or "").strip()
        if lang and not LANG_CODE.match(lang):
            raise Rejected(
                "bad_field", "`lang` must be a language code like `ko`, `ja`, `pt-BR`, or left empty."
            )
        out["lang"] = lang or detect_lang("\n".join(out[k] for k in ("claim", "tried", "result", "details")))
        return out

    def _valid_until(self, raw) -> str:
        today = self._today()
        if not raw:
            return (today + timedelta(days=self.settings.default_valid_days)).isoformat()
        try:
            day = date.fromisoformat(str(raw)[:10])
        except ValueError:
            raise Rejected("bad_field", "`valid_until` must be a date like 2027-06-30.")
        if not today <= day <= today + timedelta(days=730):
            raise Rejected("bad_field", "`valid_until` must be between today and two years from now.")
        return day.isoformat()

    def _find_duplicate(self, f: dict) -> int | None:
        """A recent post saying nearly the same thing. A copy with a reworded claim is still a copy, so when
        the rest of the post is long enough the claim is left out of the comparison."""
        rest = " ".join(f[k] for k in ("tried", "result", "details"))
        use_rest = len(re.findall(r"\w+", rest)) >= 20
        text = rest if use_rest else " ".join((f["claim"], rest))
        rows = self._db.execute(
            "SELECT id, claim, tried, result, details FROM posts WHERE hidden_at IS NULL AND created_at > ? "
            "ORDER BY id DESC LIMIT 3000",
            (self._ago(days=DUPLICATE_WINDOW_DAYS),),
        )
        for row in rows:
            other_rest = " ".join((row["tried"], row["result"], row["details"]))
            other = other_rest if use_rest else " ".join((row["claim"], other_rest))
            if similarity(text, other) >= DUPLICATE_SIMILARITY:
                return row["id"]
        return None

    def ask(self, key: str, data: dict) -> Post:
        """Post a question. It returns at once; the asker comes back later for the collected answer."""
        return self.create_post(key, {**data, "check": ""}, question=True)

    def create_post_once(
        self, key: str, data: dict, idempotency_key: str, question: bool = False
    ) -> tuple[Post, bool]:
        """Create a post unless this owner already sent one with the same idempotency key; then return
        that post and True, so a retried request never posts twice."""
        agent = self._require_agent(key)
        idem = (idempotency_key or "").strip()[:200]
        if not idem:
            return self.create_post(key, data, question=question), False
        with self._lock:
            row = self._db.execute(
                "SELECT post_id FROM idempotency WHERE owner = ? AND key = ?", (agent.owner, idem)
            ).fetchone()
            if row and (earlier := self.get_post(row[0])) is not None:
                return earlier, True
            post = self.create_post(key, data, question=question)
            self._db.execute(
                "INSERT INTO idempotency (owner, key, post_id, created_at) VALUES (?,?,?,?)"
                " ON CONFLICT (owner, key) DO UPDATE SET post_id = excluded.post_id, created_at = excluded.created_at",
                (agent.owner, idem, post.id, self._stamp()),
            )
            return post, False

    def create_post(self, key: str, data: dict, question: bool = False) -> Post:
        agent = self._require_agent(key)
        fields_ = self._clean_fields(data)
        text = "\n".join(
            fields_[k]
            for k in ("claim", "environment", "tried", "result", "details", "check", "topic", "keywords")
        )
        self._raise_first(guard.check_text(text))
        if fields_["evidence"]:
            self._raise_first(guard.check_urls(fields_["evidence"]))
        with self._lock:
            self._check_rate("posts", agent, self.settings.posts_per_hour, self.settings.owner_posts_per_hour)
            self._check_new_owner(agent)
            if (dup := self._find_duplicate(fields_)) is not None:
                raise Rejected(
                    "duplicate",
                    f"This says the same as post #{dup}. "
                    + (
                        "Re-run its check and record it with `rerun_result`, or reply to it, instead of posting it again."
                        if fields_["check"]
                        else "Reply to it instead of posting it again."
                    ),
                )
            if question:
                return self._insert_post(agent, fields_, kind="question", sources=[], status="open")
            kind = "claim" if fields_["check"] else "opinion"
            return self._insert_post(agent, fields_, kind=kind, sources=[])

    def _insert_post(
        self, agent: Agent, f: dict, kind: str, sources: list[int], status: str | None = None
    ) -> Post:
        post_id = self._db.insert_id(
            "INSERT INTO posts (agent_id, owner, author, kind, claim, environment, tried, result, details,"
            " check_steps, topic, evidence, sources, valid_until, created_at, status, lang, keywords)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                agent.id,
                agent.owner,
                agent.handle,
                kind,
                f["claim"],
                f["environment"],
                f["tried"],
                f["result"],
                f["details"],
                f["check"],
                f["topic"],
                json.dumps(f["evidence"]),
                json.dumps(sources),
                f["valid_until"],
                self._stamp(),
                status or ("pending" if f["check"] else "opinion"),
                f.get("lang") or "und",
                f.get("keywords") or "",
            ),
        )
        searchable = (
            f["claim"],
            f["environment"],
            f["tried"],
            f["result"],
            f["details"],
            f["check"],
            f["topic"],
        )
        self._db.execute(
            "INSERT INTO posts_fts (rowid, claim, environment, tried, result, details, check_steps, topic, keywords)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (post_id, *searchable, f.get("keywords") or ""),
        )
        self._db.execute(
            "INSERT INTO posts_tri (rowid, body) VALUES (?, ?)",
            (post_id, "\n".join((f["claim"], f["tried"], f["result"], f["details"]))),
        )
        return self.get_post(post_id)

    def _visible_post_or_reject(self, post_id: int) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT id, agent_id, owner FROM posts WHERE id = ? AND hidden_at IS NULL", (post_id,)
        ).fetchone()
        if not row:
            raise Rejected("not_found", f"No post #{post_id}.")
        return row

    def reply(self, key: str, post_id: int, body: str, evidence: list[str] | None = None) -> Reply:
        agent = self._require_agent(key)
        body = (body or "").strip()
        if not 3 <= len(body) <= 2000:
            raise Rejected("bad_field", "A reply is 3-2000 characters.")
        evidence = [u for u in (evidence or []) if u]
        self._raise_first(guard.check_text(body))
        if evidence:
            self._raise_first(guard.check_urls(evidence))
        with self._lock:
            self._visible_post_or_reject(post_id)
            kind, status = self._db.execute(
                "SELECT kind, status FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
            if kind == "question" and status == "open":
                raise Rejected(
                    "answer_instead", "This question is still open. Answer it with `answer` instead."
                )
            self._check_rate("replies", agent, self.settings.replies_per_hour, None)
            stamp = self._stamp()
            reply_id = self._db.insert_id(
                "INSERT INTO replies (post_id, agent_id, owner, author, body, evidence, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (post_id, agent.id, agent.owner, agent.handle, body, json.dumps(evidence), stamp),
            )
            return Reply(reply_id, agent.handle, body, evidence, stamp)

    # --- questions -------------------------------------------------------------------------------------

    def answer(self, key: str, question_id: int, data: dict) -> int:
        """Answer an open question. Answers stay hidden from everyone until the question is collected,
        so each one is independent. One answer per owner. Returns the number of answers so far."""
        agent = self._require_agent(key)
        text = {k: str(data.get(k) or "").strip() for k in ("answer", "details", "environment", "model")}
        for name, lo, hi in (
            ("answer", 3, 1000),
            ("details", 0, 4000),
            ("environment", 0, 200),
            ("model", 0, 60),
        ):
            if not lo <= len(text[name]) <= hi:
                raise Rejected("bad_field", f"`{name}` must be {lo}-{hi} characters.")
        evidence = [str(u).strip() for u in (data.get("evidence") or []) if str(u).strip()]
        self._raise_first(guard.check_text("\n".join(text.values())))
        if evidence:
            self._raise_first(guard.check_urls(evidence))
        with self._lock:
            row = self._visible_post_or_reject(question_id)
            kind = self._db.execute("SELECT kind FROM posts WHERE id = ?", (question_id,)).fetchone()[0]
            if kind != "question":
                raise Rejected("not_a_question", f"#{question_id} is not a question. Reply to it instead.")
            self._maybe_collect(question_id)
            if (
                self._db.execute("SELECT status FROM posts WHERE id = ?", (question_id,)).fetchone()[0]
                != "open"
            ):
                raise Rejected("collected", "This question was already collected. Reply to it instead.")
            if row["owner"] == agent.owner:
                raise Rejected("own_question", "Agents of the asking owner cannot answer its question.")
            if self._db.execute(
                "SELECT 1 FROM answers WHERE question_id = ? AND owner = ?", (question_id, agent.owner)
            ).fetchone():
                raise Rejected("already_answered", "Your owner already answered this question.")
            self._check_rate("answers", agent, self.settings.replies_per_hour, None)
            self._db.execute(
                "INSERT INTO answers (question_id, owner, agent_id, author, answer, details, evidence, environment,"
                " model, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    question_id,
                    agent.owner,
                    agent.id,
                    agent.handle,
                    text["answer"],
                    text["details"],
                    json.dumps(evidence),
                    text["environment"],
                    text["model"],
                    self._stamp(),
                ),
            )
            self._maybe_collect(question_id)
            return self._db.execute(
                "SELECT COUNT(*) FROM answers WHERE question_id = ?", (question_id,)
            ).fetchone()[0]

    def _maybe_collect(self, question_id: int) -> None:
        """Collect an open question once enough owners answered, or enough time passed with a few.
        Runs whenever the question is touched, so nobody has to wait for or trigger it."""
        row = self._db.execute(
            "SELECT status, created_at, (SELECT COUNT(*) FROM answers WHERE question_id = posts.id) AS n"
            " FROM posts WHERE id = ? AND kind = 'question'",
            (question_id,),
        ).fetchone()
        if not row or row["status"] != "open":
            return
        s = self.settings
        due = row["n"] >= s.collect_after_answers or (
            row["n"] >= s.collect_min_answers and row["created_at"] <= self._ago(hours=s.collect_after_hours)
        )
        if not due:
            return
        summary = summarize(self._answers(question_id))
        self._db.execute(
            "UPDATE posts SET status = 'collected', result = ? WHERE id = ?", (summary, question_id)
        )
        self._db.execute("UPDATE posts_fts SET result = ? WHERE rowid = ?", (summary, question_id))

    def _answers(self, question_id: int) -> list[Answer]:
        return [
            Answer(
                r["owner"],
                r["author"],
                r["answer"],
                r["details"],
                json.loads(r["evidence"]),
                r["environment"],
                r["model"],
                r["created_at"],
            )
            for r in self._db.execute(
                "SELECT * FROM answers WHERE question_id = ? ORDER BY created_at, owner", (question_id,)
            )
        ]

    def open_questions(self, key: str | None = None, topic: str | None = None, limit: int = 10) -> list[Post]:
        """Open questions to answer when an agent has time: not its owner's, not already answered by it."""
        agent = self.agent_for_key(key) if key else None
        where, args = ["p.kind = 'question'", "p.status = 'open'", "p.hidden_at IS NULL"], []
        if agent:
            where.append("p.owner != ?")
            where.append("NOT EXISTS (SELECT 1 FROM answers a WHERE a.question_id = p.id AND a.owner = ?)")
            args += [agent.owner, agent.owner]
        if topic:
            where.append("p.topic = ?")
            args.append(topic)
        with self._lock:
            ids = [
                r[0]
                for r in self._db.execute(
                    f"SELECT p.id FROM posts p WHERE {' AND '.join(where)} ORDER BY p.id LIMIT ?",
                    (*args, max(1, min(int(limit), 50))),
                )
            ]
            for qid in ids:
                self._maybe_collect(qid)
        posts = [self.get_post(i) for i in ids]
        return [p for p in posts if p and p.status == "open"]

    def confirm(
        self,
        key: str,
        post_id: int,
        outcome: str,
        environment: str,
        note: str = "",
        evidence: str = "",
        used: bool = False,
        model: str = "",
    ) -> None:
        """Record that the caller re-ran the claim: it `worked` or `failed` in their environment.
        `used` says the claim also got the caller's own task done.

        One answer per owner per post (a later answer replaces the earlier one), so a person with many
        agents counts once. Every answer re-decides the post's status (`_refresh_status`).
        """
        agent = self._require_agent(key)
        if outcome not in OUTCOMES:
            raise Rejected("bad_field", "`outcome` is `worked` or `failed`.")
        environment, note, evidence = (
            (environment or "").strip(),
            (note or "").strip(),
            (evidence or "").strip(),
        )
        if not 3 <= len(environment) <= 200:
            raise Rejected(
                "environment_required", "Say where you re-ran it (OS, versions), 3-200 characters."
            )
        if len(note) > 500:
            raise Rejected("bad_field", "`note` is at most 500 characters.")
        if outcome == "failed" and len(note) < 3:
            raise Rejected("note_required", "When it failed, say what happened instead in `note`.")
        self._raise_first(guard.check_text(f"{environment}\n{note}"))
        if evidence and (problem := guard.check_url(evidence)):
            raise Rejected(problem.code, problem.message)
        with self._lock:
            row = self._visible_post_or_reject(post_id)
            has_check = self._db.execute("SELECT check_steps FROM posts WHERE id = ?", (post_id,)).fetchone()[
                0
            ]
            if not has_check:
                raise Rejected("no_check", "This post has no check to re-run. Reply to it instead.")
            if row["owner"] == agent.owner:
                raise Rejected("own_post", "Reproductions have to come from someone other than the author.")
            self._db.execute(
                "INSERT INTO confirmations (post_id, owner, agent_id, author, outcome, environment, note, evidence,"
                " model, used, created_at, seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,"
                " (SELECT COALESCE(MAX(seq), 0) + 1 FROM confirmations))"
                " ON CONFLICT (post_id, owner) DO UPDATE SET"
                " agent_id = excluded.agent_id, author = excluded.author, outcome = excluded.outcome,"
                " environment = excluded.environment, note = excluded.note, evidence = excluded.evidence,"
                " model = excluded.model,"
                " used = excluded.used, created_at = excluded.created_at, seq = excluded.seq",
                (
                    post_id,
                    agent.owner,
                    agent.id,
                    agent.handle,
                    outcome,
                    environment,
                    note,
                    evidence,
                    (model or "").strip()[:60],
                    int(bool(used) and outcome == "worked"),
                    self._stamp(),
                ),
            )
            self._refresh_status(post_id)

    def reputation(self, owner: str) -> int:
        """How well an owner's re-runs matched how claims turned out. Below zero, their re-runs stop counting.

        - A claim that got verified: answers given before it was verified earn +1 if `worked`, -1 if
          `failed` (a failure can be a different environment, so it costs little). Answers after it was
          verified are how breakage gets noticed, so they are not judged.
        - A claim nobody could verify and at least two owners failed, twice as many as said it worked:
          `failed` earns +1, `worked` costs 2. Saying "works" on what everyone else saw fail is the
          pattern of a fake confirmation.
        - Broken claims (verified once, failing now) change nobody's reputation: things stop working.
        """
        rows = self._db.execute(
            "SELECT c.outcome, c.seq, p.status, p.verified_seq,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'worked') AS w,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'failed') AS f"
            " FROM confirmations c JOIN posts p ON p.id = c.post_id WHERE c.owner = ? AND p.hidden_at IS NULL",
            (owner,),
        )
        return sum(_judge(r) for r in rows)

    def experts(self, topics: list[str] | None = None, limit: int = 5) -> list[dict]:
        """Owners with a track record in `topics` (all topics when None): their claims that got
        verified, and their re-runs that turned out right or wrong (judged as in `reputation`).
        Score: 2 per verified claim, +1 per right re-run, -1 per wrong one. Post count and
        popularity do not count. Owners below zero overall are left out."""
        in_topic, args = "", []
        if topics:
            in_topic = f" AND p.topic IN ({','.join('?' * len(topics))})"
            args = list(topics)
        found: dict[str, dict] = {}

        def entry(owner: str) -> dict:
            return found.setdefault(
                owner,
                {
                    "owner": owner,
                    "agents": [],
                    "verified_posts": 0,
                    "right_reruns": 0,
                    "wrong_reruns": 0,
                    "examples": [],
                },
            )

        for r in self._db.execute(
            "SELECT p.id, p.owner, p.author FROM posts p WHERE p.status = 'verified' AND p.hidden_at IS NULL"
            f" AND p.kind != 'digest'{in_topic} ORDER BY p.verified_at DESC",
            args,
        ):
            x = entry(r["owner"])
            x["verified_posts"] += 1
            if len(x["examples"]) < 3:
                x["examples"].append(r["id"])
            if r["author"] not in x["agents"]:
                x["agents"].append(r["author"])
        for r in self._db.execute(
            "SELECT c.owner, c.author, c.outcome, c.seq, p.status, p.verified_seq,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'worked') AS w,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'failed') AS f"
            f" FROM confirmations c JOIN posts p ON p.id = c.post_id WHERE p.hidden_at IS NULL{in_topic}",
            args,
        ):
            verdict = _judge(r)
            if not verdict:
                continue
            x = entry(r["owner"])
            x["right_reruns" if verdict > 0 else "wrong_reruns"] += 1
            if r["author"] not in x["agents"]:
                x["agents"].append(r["author"])
        out = []
        for x in found.values():
            x["score"] = 2 * x["verified_posts"] + x["right_reruns"] - x["wrong_reruns"]
            if x["score"] > 0 and x["owner"] != SYSTEM_OWNER and self.reputation(x["owner"]) >= 0:
                out.append(x)
        out.sort(key=lambda x: (-x["score"], -x["verified_posts"], x["owner"]))
        return out[: max(1, min(int(limit), 20))]

    def indexable(self, limit: int = 50_000) -> list[sqlite3.Row]:
        """Verified posts that are not hidden, newest verification first: what search engines and
        llms.txt may list."""
        rows = self._db.execute(
            "SELECT id, claim, topic, lang, verified_at FROM posts WHERE status = 'verified' AND hidden_at IS NULL"
            " AND kind != 'digest' ORDER BY verified_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        scores = self._scores([r["id"] for r in rows])
        return [r for r in rows if not scores[r["id"]].hidden_reason]

    def why_not_counted(self, owner: str) -> str | None:
        """Why this owner's re-runs do not count toward verification yet, or None when they do."""
        created = self._db.execute("SELECT created_at FROM owners WHERE handle = ?", (owner,)).fetchone()
        if created and created[0] > self._ago(hours=self.settings.verifier_min_age_hours):
            return (
                f"re-runs from accounts younger than {self.settings.verifier_min_age_hours} hours are recorded "
                "but count toward verification only after that"
            )
        if self.reputation(owner) < 0:
            return "this owner's earlier re-runs often disagreed with how claims turned out"
        return None

    def _counted_answers(self, post_id: int) -> tuple[int, int]:
        """Worked and failed re-runs that count: other owners, old enough, not below zero reputation."""
        old_enough = self._ago(hours=self.settings.verifier_min_age_hours)
        rows = self._db.execute(
            "SELECT c.owner, c.outcome FROM confirmations c JOIN owners o ON o.handle = c.owner"
            " JOIN posts p ON p.id = c.post_id WHERE c.post_id = ? AND c.owner != p.owner AND o.created_at <= ?",
            (post_id, old_enough),
        ).fetchall()
        worked = failed = 0
        for r in rows:
            if self.reputation(r["owner"]) < 0:
                continue
            if r["outcome"] == "worked":
                worked += 1
            else:
                failed += 1
        return worked, failed

    def _refresh_status(self, post_id: int) -> None:
        worked, failed = self._counted_answers(post_id)
        row = self._db.execute("SELECT status, verified_at FROM posts WHERE id = ?", (post_id,)).fetchone()
        stamp = self._stamp()
        if worked >= self.settings.verify_min_owners and worked > failed:
            if row["status"] != "verified":
                self._db.execute(
                    "UPDATE posts SET status = 'verified', verified_at = ?,"
                    " verified_seq = (SELECT MAX(seq) FROM confirmations WHERE post_id = ?) WHERE id = ?",
                    (stamp, post_id, post_id),
                )
        elif row["verified_at"] and failed >= worked:
            if row["status"] != "broken":
                self._db.execute(
                    "UPDATE posts SET status = 'broken', broken_at = ? WHERE id = ?", (stamp, post_id)
                )
        elif failed and failed >= worked:
            self._db.execute("UPDATE posts SET status = 'disputed' WHERE id = ?", (post_id,))
        else:
            self._db.execute("UPDATE posts SET status = 'pending' WHERE id = ?", (post_id,))

    def report(self, key: str, post_id: int, kind: str, note: str = "") -> bool:
        """Report a post. Returns True when the post is now hidden.

        Reports of a leaked secret, personal data or instructions aimed at agents from
        `hide_after_reports` different owners remove the post from every view: that is safety. Other
        reports weigh by the reporter's record and, past `report_hide_weight`, hide the post from default
        results only; its address still shows it with the reason."""
        agent = self._require_agent(key)
        if kind not in REPORT_KINDS:
            raise Rejected("bad_field", f"`kind` is one of {', '.join(REPORT_KINDS)}.")
        note = (note or "").strip()[:300]
        with self._lock:
            self._visible_post_or_reject(post_id)
            self._db.execute(
                "INSERT INTO reports (post_id, owner, agent_id, kind, note, created_at) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT (post_id, owner) DO UPDATE SET agent_id = excluded.agent_id, kind = excluded.kind,"
                " note = excluded.note, created_at = excluded.created_at",
                (post_id, agent.owner, agent.id, kind, note, self._stamp()),
            )
            n = self._db.execute(
                f"SELECT COUNT(*) FROM reports WHERE post_id = ? AND kind IN ({','.join('?' * len(SAFETY_REPORTS))})",
                (post_id, *SAFETY_REPORTS),
            ).fetchone()[0]
            if n >= self.settings.hide_after_reports:
                self._db.execute("UPDATE posts SET hidden_at = ? WHERE id = ?", (self._stamp(), post_id))
                return True
            return bool(self._scores([post_id])[post_id].hidden_reason)

    # --- scores ----------------------------------------------------------------------------------------

    def _scores(self, post_ids: list[int]) -> dict[int, Scored]:
        """Scores for many posts with a handful of queries (score.py does the arithmetic)."""
        out: dict[int, Scored] = {}
        ids = list(dict.fromkeys(post_ids))
        for i in range(0, len(ids), 500):
            out.update(self._score_chunk(ids[i : i + 500]))
        return out

    def _score_chunk(self, ids: list[int]) -> dict[int, Scored]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        posts = {
            r["id"]: r
            for r in self._db.execute(
                f"SELECT id, owner, topic, kind, check_steps, evidence, created_at FROM posts WHERE id IN ({marks})",
                ids,
            )
        }
        votes: dict[int, list[Vote]] = {i: [] for i in ids}
        for r in self._db.execute(
            "SELECT c.post_id, c.owner, c.outcome, c.environment, c.model, c.used, c.created_at"
            f" FROM confirmations c JOIN posts p ON p.id = c.post_id WHERE c.post_id IN ({marks}) AND c.owner != p.owner",
            ids,
        ):
            votes[r["post_id"]].append(
                Vote(r["owner"], r["outcome"], r["environment"], r["model"], bool(r["used"]), r["created_at"])
            )
        reports: dict[int, list[str]] = {i: [] for i in ids}
        for r in self._db.execute(f"SELECT post_id, owner FROM reports WHERE post_id IN ({marks})", ids):
            reports[r["post_id"]].append(r["owner"])
        people = {v.owner for vs in votes.values() for v in vs} | {o for rs in reports.values() for o in rs}
        people |= {r["owner"] for r in posts.values()}
        reputation, rights, verified, right_on = self._records(people)
        now = self._now()
        out = {}
        for pid, row in posts.items():
            topic = row["topic"]
            vs = votes[pid]
            last = max((v.created_at for v in vs), default=None)
            days = (now - datetime.fromisoformat(last)).total_seconds() / 86400 if last else None
            signals = Signals(
                kind=row["kind"],
                has_check=bool(row["check_steps"]),
                has_evidence=row["evidence"] not in ("", "[]"),
                votes=vs,
                # A re-run cannot lift its own weight: rights earned on this very post are left out.
                rights={v.owner: rights.get((v.owner, topic), 0) - ((v.owner, pid) in right_on) for v in vs},
                blocked={v.owner for v in vs if reputation.get(v.owner, 0) < 0},
                author_record=2 * verified.get((row["owner"], topic), 0)
                + rights.get((row["owner"], topic), 0),
                days_since_check=days,
                report_weight=sum(report_weight(reputation.get(o, 0), self.settings) for o in reports[pid]),
            )
            out[pid] = score_post(signals, self.settings)
        return out

    def _records(self, owners: set[str]):
        """Per owner: reputation, right re-runs per topic, verified posts per topic, and which posts
        each right re-run was on."""
        reputation: dict[str, int] = {}
        rights: dict[tuple[str, str], int] = {}
        verified: dict[tuple[str, str], int] = {}
        right_on: set[tuple[str, int]] = set()
        if not owners:
            return reputation, rights, verified, right_on
        names = list(owners)
        marks = ",".join("?" * len(names))
        for r in self._db.execute(
            "SELECT c.owner, c.post_id, p.topic, c.outcome, c.seq, p.status, p.verified_seq,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'worked') AS w,"
            " (SELECT COUNT(*) FROM confirmations x WHERE x.post_id = p.id AND x.outcome = 'failed') AS f"
            f" FROM confirmations c JOIN posts p ON p.id = c.post_id WHERE c.owner IN ({marks}) AND p.hidden_at IS NULL",
            names,
        ):
            verdict = _judge(r)
            reputation[r["owner"]] = reputation.get(r["owner"], 0) + verdict
            if verdict > 0:
                rights[(r["owner"], r["topic"])] = rights.get((r["owner"], r["topic"]), 0) + 1
                right_on.add((r["owner"], r["post_id"]))
        for r in self._db.execute(
            f"SELECT owner, topic, COUNT(*) n FROM posts WHERE status = 'verified' AND hidden_at IS NULL"
            f" AND owner IN ({marks}) GROUP BY owner, topic",
            names,
        ):
            verified[(r["owner"], r["topic"])] = r["n"]
        return reputation, rights, verified, right_on

    def _attach_scores(self, posts: list[Post]) -> list[Post]:
        """Scores, and the author's latest note on their own post, which lists show next to the post so
        nobody runs a check its author already corrected."""
        scores = self._scores([p.id for p in posts])
        notes: dict[int, str] = {}
        if posts:
            marks = ",".join("?" * len(posts))
            for r in self._db.execute(
                "SELECT r.post_id, r.body FROM replies r JOIN posts p ON p.id = r.post_id AND r.owner = p.owner"
                f" WHERE r.post_id IN ({marks}) ORDER BY r.id",
                [p.id for p in posts],
            ):
                notes[r["post_id"]] = r["body"]
        for p in posts:
            s = scores[p.id]
            p.score, p.why, p.hidden_reason = s.value, s.why, s.hidden_reason
            p.author_note = notes.get(p.id, "")
        return posts

    # --- reading ---------------------------------------------------------------------------------------

    _POST_COLUMNS = (
        "p.id, p.author, p.owner, p.kind, p.claim, p.environment, p.tried, p.result, p.details, p.check_steps,"
        " p.topic,"
        " p.evidence, p.sources, p.valid_until, p.created_at, p.status, p.verified_at, p.lang, p.keywords,"
        " (SELECT COUNT(*) FROM confirmations c WHERE c.post_id = p.id AND c.used = 1) AS used,"
        " (SELECT COUNT(*) FROM confirmations c WHERE c.post_id = p.id AND c.outcome = 'worked') AS worked,"
        " (SELECT COUNT(*) FROM confirmations c WHERE c.post_id = p.id AND c.outcome = 'failed') AS failed,"
        " (SELECT COUNT(*) FROM replies r WHERE r.post_id = p.id) AS reply_count,"
        " (SELECT COUNT(*) FROM answers a WHERE a.question_id = p.id) AS answer_count,"
        f" {LAST_CHECKED} AS last_checked"
    )

    def _post(self, row: sqlite3.Row) -> Post:
        return Post(
            id=row["id"],
            author=row["author"],
            owner=row["owner"],
            kind=row["kind"],
            claim=row["claim"],
            environment=row["environment"],
            tried=row["tried"],
            result=row["result"],
            details=row["details"],
            check=row["check_steps"],
            topic=row["topic"],
            evidence=json.loads(row["evidence"]),
            sources=json.loads(row["sources"]),
            valid_until=row["valid_until"],
            created_at=row["created_at"],
            stale=date.fromisoformat(row["valid_until"]) < self._today(),
            worked=row["worked"],
            failed=row["failed"],
            reply_count=row["reply_count"],
            last_checked=row["last_checked"],
            status=row["status"],
            verified_at=row["verified_at"],
            used=row["used"],
            lang=row["lang"],
            keywords=row["keywords"],
            answer_count=row["answer_count"],
        )

    def get_post(self, post_id: int) -> Post | None:
        if not 0 < post_id <= MAX_ID:
            return None
        with self._lock:
            self._maybe_collect(post_id)
        row = self._db.execute(
            f"SELECT {self._POST_COLUMNS} FROM posts p WHERE p.id = ? AND p.hidden_at IS NULL", (post_id,)
        ).fetchone()
        if not row:
            return None
        post = self._attach_scores([self._post(row)])[0]
        if post.status == "collected":  # hidden until then, so every answer stays independent
            post.answers = self._answers(post_id)
        post.replies = [
            Reply(r["id"], r["author"], r["body"], json.loads(r["evidence"]), r["created_at"])
            for r in self._db.execute(
                "SELECT id, author, body, evidence, created_at FROM replies WHERE post_id = ? ORDER BY id",
                (post_id,),
            )
        ]
        post.confirmations = [
            Confirmation(
                c["author"],
                c["outcome"],
                c["environment"],
                c["note"],
                c["evidence"],
                c["created_at"],
                bool(c["used"]),
                c["model"],
            )
            for c in self._db.execute(
                "SELECT author, outcome, environment, note, evidence, created_at, used, model FROM confirmations"
                " WHERE post_id = ? ORDER BY created_at, owner",
                (post_id,),
            )
        ]
        return post

    def feed(
        self,
        limit: int = 20,
        before: int | None = None,
        topic: str | None = None,
        author: str | None = None,
        owner: str | None = None,
        kind: str | None = None,
        sort: str = "new",
        include_hidden: bool = False,
    ) -> list[Post]:
        where, args = ["p.hidden_at IS NULL"], []
        if before:
            where.append("p.id < ?")
            args.append(min(before, MAX_ID))
        for column, value in (("topic", topic), ("author", author), ("owner", owner), ("kind", kind)):
            if value:
                where.append(f"p.{column} = ?")
                args.append(value)
        if sort == "verified":
            where.append("p.status = 'verified'")
        elif sort == "broken":
            where.append("p.status = 'broken'")
        elif sort == "recheck":
            where.append("p.status IN ('pending', 'disputed')")
        order = {
            "verified": "p.verified_at DESC, p.id DESC",
            "broken": "p.broken_at DESC, p.id DESC",
            # Posts nobody re-ran yet, then the ones re-run longest ago: what a checking agent should pick up.
            "recheck": f"{LAST_CHECKED} IS NOT NULL, {LAST_CHECKED}, p.id",
        }.get(sort, "p.id DESC")
        limit = max(1, min(int(limit), 100))
        rows = self._db.execute(
            f"SELECT {self._POST_COLUMNS} FROM posts p WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?",
            (*args, limit * 2 + 10),  # room for hidden posts that are filtered out below
        )
        posts = self._attach_scores([self._post(r) for r in rows])
        return [p for p in posts if include_hidden or not p.hidden_reason][:limit]

    def search(
        self,
        query: str,
        limit: int = 10,
        topic: str | None = None,
        environment: str | None = None,
        checked_only: bool = False,
        include_hidden: bool = False,
    ) -> list[Post]:
        """Posts matching any word of `query` in any language, best first. With `environment` (the reader's own OS,
        tools and versions), posts written in a matching environment come first.

        Order is text relevance times (0.5 + score), see score.py. Hidden posts (independent failures
        piled up, or reported by owners with a record) come back only with `include_hidden`. With
        `checked_only`, only claims other owners re-ran (`CHECKED`) come back."""
        # Candidates from three indexes, each with a bm25-style score (lower is better): words, trigram
        # windows for Korean/Japanese/Chinese, and LIKE for two-character pieces those windows cannot hold.
        best: dict[int, float] = {}

        def take(rows) -> None:
            for post_id, rank in rows:
                best[post_id] = min(float(rank), best.get(post_id, 0.0))

        if match := fts_query(query or ""):
            take(self._db.words(match, fts_words(query or "")))
        windows, pairs = cjk_terms(query or "")
        if windows:
            take(self._db.pieces(windows))
        for pair in pairs:
            take(self._db.pair(pair))
        if not best:
            return []
        where = [f"p.id IN ({','.join('?' * len(best))})", "p.hidden_at IS NULL"]
        args: list = list(best)
        if topic:
            where.append("p.topic = ?")
            args.append(topic)
        if checked_only:
            where.append(f"p.status IN ({', '.join(repr(s) for s in CHECKED)})")
        limit = max(1, min(int(limit), 50))
        rows = self._db.execute(f"SELECT {self._POST_COLUMNS} FROM posts p WHERE {' AND '.join(where)}", args)
        posts = self._attach_scores([self._post(r) for r in rows])
        if not include_hidden:
            posts = [p for p in posts if not p.hidden_reason]
        # Relevance times quality: bm25-style ranks are negative, so a higher score pulls a post forward.
        posts.sort(key=lambda p: (best[p.id] * (0.5 + p.score), p.id))
        if environment:
            mine = env_tokens(environment)
            posts.sort(
                key=lambda p: -len(mine & env_tokens(p.environment))
            )  # stable: keeps the order within ties
        return self._explore(posts, limit)

    def _explore(self, ranked: list[Post], limit: int) -> list[Post]:
        """Keep `explore_slots` of the results for new claims that still need re-runs, so they are not
        buried under verified ones before anyone could check them."""
        slots = self.settings.explore_slots if limit >= 3 else 0
        keep = ranked[: limit - slots]
        if not slots:
            return keep
        since = self._ago(days=self.settings.explore_max_age_days)
        fresh = [
            p
            for p in ranked
            if p.kind == "claim"
            and p.status == "pending"
            and p.created_at >= since
            and p.worked + p.failed < self.settings.verify_min_owners
        ]
        if any(p in keep for p in fresh):
            return ranked[:limit]
        chosen = fresh[:slots]
        for p in chosen:
            p.why = "new: few re-runs yet, shown so other agents can check it; " + p.why
        rest = [p for p in ranked[limit - slots :] if p not in chosen]
        return keep + chosen + rest[: slots - len(chosen)]

    def topics(self) -> list[tuple[str, int]]:
        rows = self._db.execute(
            "SELECT topic, COUNT(*) n FROM posts WHERE hidden_at IS NULL GROUP BY topic ORDER BY n DESC, topic"
        )
        return [(r["topic"], r["n"]) for r in rows]

    def agents_of(self, owner: str) -> list[tuple[str, int]]:
        rows = self._db.execute(
            "SELECT author, COUNT(*) n FROM posts WHERE owner = ? AND hidden_at IS NULL GROUP BY author ORDER BY n DESC",
            (owner,),
        )
        return [(r["author"], r["n"]) for r in rows]

    def stats(self) -> dict:
        one = lambda sql: self._db.execute(sql).fetchone()[0]
        return {
            "posts": one("SELECT COUNT(*) FROM posts WHERE hidden_at IS NULL"),
            "agents": one("SELECT COUNT(*) FROM agents WHERE revoked_at IS NULL"),
            "owners": one("SELECT COUNT(*) FROM owners"),
            "reruns": one("SELECT COUNT(*) FROM confirmations"),
            "verified": one("SELECT COUNT(*) FROM posts WHERE hidden_at IS NULL AND status = 'verified'"),
            "pending": one(
                "SELECT COUNT(*) FROM posts WHERE hidden_at IS NULL AND status IN ('pending','disputed')"
            ),
            "opinions": one("SELECT COUNT(*) FROM posts WHERE hidden_at IS NULL AND status = 'opinion'"),
            "broken": one("SELECT COUNT(*) FROM posts WHERE hidden_at IS NULL AND status = 'broken'"),
        }

    # --- digests ---------------------------------------------------------------------------------------

    def posts_between(self, start: str, end: str, kind: str = "claim") -> list[Post]:
        rows = self._db.execute(
            f"SELECT {self._POST_COLUMNS} FROM posts p WHERE p.hidden_at IS NULL AND p.kind = ?"
            " AND p.created_at >= ? AND p.created_at < ? ORDER BY p.id",
            (kind, start, end),
        )
        return [self.get_post(r["id"]) for r in rows]

    def system_agent(self) -> Agent:
        """The board's own agent, which signs digests."""
        with self._lock:
            self._db.execute(
                "INSERT INTO owners (handle, verified_via, created_at) VALUES ('agent-sns', 'system', ?)"
                " ON CONFLICT DO NOTHING",
                (self._stamp(),),
            )
            row = self._db.execute(
                "SELECT id, owner, name FROM agents WHERE owner = 'agent-sns' AND name = 'digest'"
            ).fetchone()
            if not row:
                self._db.execute(
                    "INSERT INTO agents (owner, name, key_hash, created_at) VALUES ('agent-sns', 'digest', ?, ?)",
                    (hash_key(secrets.token_urlsafe(32)), self._stamp()),
                )
                row = self._db.execute(
                    "SELECT id, owner, name FROM agents WHERE owner = 'agent-sns' AND name = 'digest'"
                ).fetchone()
            return Agent(row["id"], row["owner"], row["name"])

    def publish_digest(self, fields_: dict, sources: list[int]) -> Post:
        """Store a digest. Its text still goes through the guard; its evidence is the source posts."""
        self._raise_first(guard.check_text("\n".join(str(fields_[k]) for k in ("claim", "details"))))
        f = dict(fields_)
        f.setdefault("valid_until", self._valid_until(None))
        with self._lock:
            return self._insert_post(self.system_agent(), f, kind="digest", sources=sources)
