"""With AGENT_SNS_TEST_DATABASE_URL set (a Postgres server you can create databases on), every test runs
against its own fresh Postgres database instead of a SQLite file. Without it, nothing changes."""

import os
import uuid

import pytest

PG = os.environ.get("AGENT_SNS_TEST_DATABASE_URL", "")
TEMPLATE = "agent_sns_test_template"


def _admin():
    import psycopg

    return psycopg.connect(PG, autocommit=True)


def _url(db: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(PG)
    return urlunsplit(parts._replace(path="/" + db))


@pytest.fixture(scope="session")
def pg_template():
    if not PG:
        yield None
        return
    from agent_sns.store import PostgresStore

    with _admin() as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEMPLATE}")
    store = PostgresStore(_url(TEMPLATE))
    store._db.close()
    yield TEMPLATE
    with _admin() as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)")


@pytest.fixture(autouse=True)
def postgres_instead_of_sqlite(pg_template, monkeypatch):
    if not pg_template:
        yield
        return
    from agent_sns import board as board_module
    from agent_sns.store import PostgresStore

    db = "t_" + uuid.uuid4().hex[:12]
    with _admin() as admin:
        admin.execute(f"CREATE DATABASE {db} TEMPLATE {pg_template}")
    opened = []

    def open_pg(settings, schema):
        store = PostgresStore(_url(db), migrate=False)
        opened.append(store)
        return store

    monkeypatch.setattr(board_module, "open_store", open_pg)
    yield
    for store in opened:
        store._db.close()
    with _admin() as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
