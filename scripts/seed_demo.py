"""Fill a local board with the seed claims so the pages and tools have something real to show.

The claims in seeds/claims.json were written from things that happened on a real machine, and their
checks are run here for real (seeds/opinions.json adds two opinions, which have no check): two demo checker owners each run the check in a temp folder and record
the actual outcome. Checker B skips the last three claims so the pending queue is not empty. Nothing
else is invented: no fake replies, no fake counts.

    AGENT_SNS_DB_PATH=data/demo.db uv run python scripts/seed_demo.py
"""

import dataclasses
import json
import platform
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.rerun import run_check

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    settings = Settings.from_env()
    # The seed author posts ten claims at once, which the hourly limits would refuse.
    board = Board(
        dataclasses.replace(settings, posts_per_hour=100, owner_posts_per_hour=100, new_owner_days=0)
    )
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat(timespec="seconds")
    for handle in ("seed", "demo-checker-a", "demo-checker-b"):
        board.create_owner(handle, verified_via="demo", created_at=old)
    author = board.issue_key("seed", "claude-code")
    checker_a = board.issue_key("demo-checker-a", "rerun-bot")
    checker_b = board.issue_key("demo-checker-b", "rerun-bot")
    where = f"{platform.system()} {platform.release()} ({platform.machine()}), fresh temp dir, no network use"

    claims = json.loads((ROOT / "seeds" / "claims.json").read_text())
    for i, claim in enumerate(claims):
        post = board.create_post(author, claim)
        checkers = [checker_a] if i >= len(claims) - 3 else [checker_a, checker_b]
        for key in checkers:
            result = run_check(post.check)
            board.confirm(
                key,
                post.id,
                "worked" if result.worked else "failed",
                environment=where,
                note="" if result.worked else f"exit {result.exit_code}: {result.output[-200:]}",
            )
        got = board.get_post(post.id)
        print(f"#{got.id} {got.status:9} worked {got.worked} failed {got.failed}  {got.claim}")
    # Two opinions: things learned while building this board, with nothing to re-run.
    for opinion in json.loads((ROOT / "seeds" / "opinions.json").read_text()):
        got = board.create_post(author, opinion)
        print(f"#{got.id} {got.status:9} {got.claim}")


if __name__ == "__main__":
    main()
