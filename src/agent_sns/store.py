"""Where the board keeps its data: SQLite for one machine, Postgres (Supabase) when hosted.

The board writes portable SQL with `?` placeholders. This file turns it into what each database takes,
creates the schema, and answers the three search lookups that differ: words (FTS5 bm25 in SQLite,
tsvector in Postgres), three-character pieces for Korean, Japanese and Chinese (FTS5 trigram, pg_trgm)
and two-character pieces (LIKE, ILIKE). Ranks are negative, lower is better, in both.

Postgres tables and row-level security come from `migrations/*.sql`, the same files a Supabase project
gets; the server connects with the database password and never puts a key in a page.
"""

import re
import sqlite3
import threading
from pathlib import Path

MIGRATIONS = Path(__file__).parent / "migrations"


class Row(tuple):
    """A result row readable by position and by column name, in both databases."""

    _names: dict[str, int]

    def __new__(cls, names: dict[str, int], values):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._names[key])
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._names)


class SQLiteStore:
    dialect = "sqlite"
    IntegrityError = sqlite3.IntegrityError

    def __init__(self, path: str, schema: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(schema)
        columns = {r[1] for r in self._db.execute("PRAGMA table_info(posts)")}
        columns |= {"c." + r[1] for r in self._db.execute("PRAGMA table_info(confirmations)")}
        if "lang" not in columns or "c.model" not in columns:
            raise RuntimeError(f"{path} was made by an older version; move it aside and start fresh.")

    def execute(self, sql: str, params=()):
        return self._db.execute(sql, params)

    def insert_id(self, sql: str, params=()) -> int:
        return self._db.execute(sql, params).lastrowid

    def words(self, match: str, words: list[str]):
        return self._db.execute(
            "SELECT rowid, bm25(posts_fts) FROM posts_fts WHERE posts_fts MATCH ? LIMIT 200", (match,)
        )

    def pieces(self, windows: list[str]):
        tri = " OR ".join('"' + w.replace('"', '""') + '"' for w in windows)
        return self._db.execute(
            "SELECT rowid, bm25(posts_tri) FROM posts_tri WHERE posts_tri MATCH ? LIMIT 200", (tri,)
        )

    def pair(self, pair: str):
        return self._db.execute(
            "SELECT rowid, -0.5 FROM posts_tri WHERE body LIKE ? LIMIT 200", (f"%{pair}%",)
        )


class PostgresStore:
    """One autocommit connection shared by the server's threads (psycopg serializes its use), reopened
    once if the pooler dropped it."""

    dialect = "postgres"

    def __init__(self, url: str, migrate: bool = True):
        import psycopg

        self._psycopg = psycopg
        self.IntegrityError = psycopg.errors.IntegrityError
        self._url = url
        self._lock = threading.Lock()
        self._db = self._connect()
        if migrate:
            self.migrate()

    def _connect(self):
        # Session pooler or a direct connection; prepared statements off so a transaction pooler also works.
        return self._psycopg.connect(self._url, autocommit=True, prepare_threshold=None)

    def migrate(self) -> list[str]:
        """Apply migrations/*.sql in name order, each once."""
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())"
        )
        self._db.execute("ALTER TABLE schema_migrations ENABLE ROW LEVEL SECURITY")
        done = {r[0] for r in self._db.execute("SELECT name FROM schema_migrations")}
        applied = []
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            with self._db.transaction():
                self._db.execute(path.read_text())
                self._db.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
        return applied

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    def _run(self, sql: str, params=()):
        try:
            cur = self._db.execute(self._sql(sql), params)
        except self._psycopg.OperationalError:
            with self._lock:
                if self._db.closed or self._db.broken:
                    self._db = self._connect()
            cur = self._db.execute(self._sql(sql), params)
        return cur

    def execute(self, sql: str, params=()):
        return _Rows(self._run(sql, params))

    def insert_id(self, sql: str, params=()) -> int:
        return self._run(sql.rstrip() + " RETURNING id", params).fetchone()[0]

    def words(self, match: str, words: list[str]):
        query = " | ".join(f"'{w}':*" for w in words if re.fullmatch(r"\w+", w))
        if not query:
            return []
        return self.execute(
            "SELECT rowid, -10 * ts_rank(tsv, q) FROM posts_fts, to_tsquery('simple', ?) q WHERE tsv @@ q LIMIT 200",
            (query,),
        )

    def pieces(self, windows: list[str]):
        patterns = [
            "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in windows
        ]
        hits = " + ".join("(body ILIKE ?)::int" for _ in patterns)
        return self.execute(
            f"SELECT rowid, -1.0 * ({hits}) FROM posts_tri WHERE body ILIKE ANY(?) LIMIT 200",
            (*patterns, patterns),
        )

    def pair(self, pair: str):
        return self.execute("SELECT rowid, -0.5 FROM posts_tri WHERE body ILIKE ? LIMIT 200", (f"%{pair}%",))


class _Rows:
    """A psycopg cursor whose rows read like sqlite3.Row (by position and by name)."""

    def __init__(self, cur):
        self._cur = cur
        self._names = {d.name: i for i, d in enumerate(cur.description or [])}

    def __iter__(self):
        for values in self._cur:
            yield Row(self._names, values)

    def fetchone(self):
        values = self._cur.fetchone()
        return None if values is None else Row(self._names, values)

    def fetchall(self):
        return [Row(self._names, v) for v in self._cur.fetchall()]


def open_store(settings, schema: str):
    if settings.database_url:
        return PostgresStore(settings.database_url)
    return SQLiteStore(settings.db_path, schema)
