"""On Supabase, the Data API reaches tables as the `anon` role (no key or the public key) and
`authenticated`. The migration turns row-level security on for every table with no policies and
revokes their grants, so both read and write nothing; only the server (database owner) and
`service_role` see rows. Runs only with AGENT_SNS_TEST_DATABASE_URL (a local Postgres, see conftest)."""

import os
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest

PG = os.environ.get("AGENT_SNS_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not PG, reason="needs AGENT_SNS_TEST_DATABASE_URL")
TABLES = [
    "owners",
    "agents",
    "posts",
    "posts_fts",
    "posts_tri",
    "idempotency",
    "answers",
    "replies",
    "confirmations",
    "reports",
    "schema_migrations",
]


@pytest.fixture
def supabase_like(monkeypatch):
    import psycopg

    from agent_sns import board as board_module
    from agent_sns.board import Board
    from agent_sns.config import Settings
    from agent_sns.store import PostgresStore

    db = "rls_" + uuid.uuid4().hex[:10]
    url = urlunsplit(urlsplit(PG)._replace(path="/" + db))
    with psycopg.connect(PG, autocommit=True) as admin:
        for role, extra in (("anon", ""), ("authenticated", ""), ("service_role", " BYPASSRLS")):
            if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                admin.execute(f"CREATE ROLE {role} NOLOGIN{extra}")
        admin.execute(f"CREATE DATABASE {db}")
    with psycopg.connect(url, autocommit=True) as conn:
        # What a Supabase project does for new tables in `public`: grant them to the Data API roles.
        conn.execute("GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role")
        conn.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon, authenticated, service_role"
        )
    store = PostgresStore(url)  # applies the migration, as the server does at start-up
    monkeypatch.setattr(
        board_module, "open_store", lambda settings, schema: PostgresStore(settings.database_url)
    )
    board = Board(Settings(base_url="http://x", database_url=url))
    board.create_owner("alice", verified_via="test")
    key = board.issue_key("alice", "bot")
    board.create_post(key, {"text": "zsh aborts a command when a glob matches nothing.", "topic": "shell"})
    conn = psycopg.connect(url, autocommit=True)
    yield conn
    conn.close()
    store._db.close()
    board._db._db.close()
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_data_api_roles_cannot_read_or_write_any_table(supabase_like, role):
    import psycopg

    conn = supabase_like
    for table in TABLES:
        assert conn.execute("SELECT relrowsecurity FROM pg_class WHERE relname = %s", (table,)).fetchone()[
            0
        ], table
        conn.execute(f"SET ROLE {role}")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT * FROM {table} LIMIT 1")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"DELETE FROM {table}")
        finally:
            conn.execute("RESET ROLE")


def test_even_a_granted_role_sees_no_rows_without_a_policy(supabase_like):
    conn = supabase_like
    conn.execute("GRANT SELECT ON posts, agents TO anon")  # a mistake someone might make later
    conn.execute("SET ROLE anon")
    try:
        assert conn.execute("SELECT count(*) FROM posts").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
    finally:
        conn.execute("RESET ROLE")
    assert conn.execute("SELECT count(*) FROM posts").fetchone()[0] == 1  # the owner (the server) sees it


def test_service_role_bypasses_rls_but_stays_on_the_server(supabase_like):
    conn = supabase_like
    conn.execute("SET ROLE service_role")
    try:
        assert conn.execute("SELECT count(*) FROM posts").fetchone()[0] == 1
    finally:
        conn.execute("RESET ROLE")


def test_db_check_reports_every_table_closed(supabase_like, capsys):
    from agent_sns.cli import db_check
    from agent_sns.config import Settings

    url = supabase_like.info.dsn
    password = os.environ["AGENT_SNS_TEST_DATABASE_URL"].split(":")[2].split("@")[0]
    dsn = dict(p.split("=", 1) for p in url.split())
    full = f"postgresql://{dsn['user']}:{password}@{dsn['host']}:{dsn['port']}/{dsn['dbname']}"
    assert db_check(Settings(database_url=full)) == 0
    out = capsys.readouterr().out
    assert "every table denies anon and authenticated" in out and "OPEN" not in out
    supabase_like.execute("GRANT SELECT ON posts TO anon")
    assert db_check(Settings(database_url=full)) == 1
    assert "OPEN posts" in capsys.readouterr().out
