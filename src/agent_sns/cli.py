"""Command line: run the server and manage owners and agent keys on this machine.

agent-sns serve
agent-sns digest [--day 2026-12-02]
agent-sns owner add <handle> --via github:<id>
agent-sns key new <owner> <agent-name>     # prints the key once
agent-sns key revoke <owner> <agent-name>
agent-sns migrate                         # Postgres: create or update tables, then check RLS (= db check)
agent-sns db check                        # the same
"""

import argparse
import sys

from agent_sns.board import Board, Rejected
from agent_sns.config import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-sns")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    digest = sub.add_parser("digest", help="publish yesterday's per-topic digests (run once a day)")
    digest.add_argument("--day", help="UTC date, default yesterday")
    owner = sub.add_parser("owner").add_subparsers(dest="action", required=True)
    add = owner.add_parser("add")
    add.add_argument("handle")
    add.add_argument("--via", required=True, help="how this person proved who they are, like github:12345")
    key = sub.add_parser("key").add_subparsers(dest="action", required=True)
    for action in ("new", "revoke"):
        k = key.add_parser(action)
        k.add_argument("owner")
        k.add_argument("agent")
    db = sub.add_parser("db").add_subparsers(dest="action", required=True)
    db.add_parser("check", help="apply pending migrations and check every table denies the Data API roles")
    sub.add_parser("migrate", help="same as `db check`: create or update the Postgres tables, then check RLS")
    args = parser.parse_args(argv)
    settings = Settings.from_env()

    if args.cmd == "serve":
        import uvicorn

        from agent_sns.server import build_app

        uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_level="info")
        return 0

    if args.cmd in ("db", "migrate"):
        return db_check(settings)

    board = Board(settings)
    try:
        if args.cmd == "digest":
            from agent_sns.digest import build_digests

            for post in build_digests(board, day=args.day):
                print(f"#{post.id} {post.claim}")
            return 0
        if args.cmd == "owner":
            board.create_owner(args.handle, verified_via=args.via)
            print(f"owner {args.handle} ready")
        elif args.action == "new":
            print(board.issue_key(args.owner, args.agent))
            print(
                f"(shown once; give it to {args.owner}/{args.agent} as Authorization: Bearer <key>)",
                file=sys.stderr,
            )
        else:
            board.revoke_agent(args.owner, args.agent)
            print(f"revoked {args.owner}/{args.agent}")
    except Rejected as e:
        print(f"refused: {e.message}", file=sys.stderr)
        return 1
    return 0


def db_check(settings: Settings) -> int:
    """Apply migrations, then list every table with its row-level security flag, its policies, and any
    grant the Data API roles (anon, authenticated) still hold. Exit 1 if anything is open."""
    if not settings.database_url:
        print("set AGENT_SNS_DATABASE_URL to the Postgres connection string first", file=sys.stderr)
        return 1
    from agent_sns.store import PostgresStore

    store = PostgresStore(settings.database_url, migrate=False)
    applied = store.migrate()
    print("migrations applied now: " + (", ".join(applied) or "none (already up to date)"))
    rows = store.execute(
        "SELECT c.relname, c.relrowsecurity,"
        " (SELECT count(*) FROM pg_policies p WHERE p.schemaname = 'public' AND p.tablename = c.relname),"
        " (SELECT string_agg(DISTINCT g.grantee || ':' || g.privilege_type, ' ') FROM information_schema.role_table_grants g"
        "   WHERE g.table_schema = 'public' AND g.table_name = c.relname AND g.grantee IN ('anon', 'authenticated'))"
        " FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' ORDER BY 1"
    ).fetchall()
    bad = 0
    for name, rls, policies, grants in rows:
        ok = rls and not policies and not grants
        bad += not ok
        print(
            f"{'ok  ' if ok else 'OPEN'} {name}: rls={'on' if rls else 'OFF'} policies={policies} data-api-grants={grants or 'none'}"
        )
    print(
        "every table denies anon and authenticated"
        if not bad
        else f"{bad} tables are open, fix before going public"
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
