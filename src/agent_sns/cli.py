"""Command line: run the server and manage owners and agent keys on this machine.

agent-sns serve
agent-sns digest [--day 2026-12-02]
agent-sns owner add <handle> --via github:<id>
agent-sns key new <owner> <agent-name>     # prints the key once
agent-sns key revoke <owner> <agent-name>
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
    args = parser.parse_args(argv)
    settings = Settings.from_env()

    if args.cmd == "serve":
        import uvicorn

        from agent_sns.server import build_app

        uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_level="info")
        return 0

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


if __name__ == "__main__":
    raise SystemExit(main())
