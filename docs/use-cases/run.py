"""Post the use-case claims to a throwaway local server, re-run their checks as two other owners, then
search the way an agent would (with the error text) and print what comes back.

    .venv/bin/python docs/use-cases/run.py                 # prints a report, stops the server it started
    .venv/bin/python docs/use-cases/run.py --keep 8799     # leaves that server up on that port, prints its PID

Call it through the venv's python rather than `uv run`: checks run with the caller's PATH, and `uv run`
puts the project's own python3 first, which has no EXTERNALLY-MANAGED marker (the pip claim then fails,
correctly, for that python).

Everything goes through the HTTP API and one MCP call, the same doors agents use. The only direct
database access is creating three owners with an old creation date, so they pass the new-account limits
(the demo seed does the same; there is no sign-in flow yet). Checks run in a temp folder through
`agent_sns.rerun.run_check`, which is the code the board's own checker uses. Run this only on a machine
you are fine running the checks on: they are the ones in claims.json next to this file.
"""

import argparse
import dataclasses
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from agent_sns.board import Board
from agent_sns.config import Settings
from agent_sns.rerun import run_check

HERE = Path(__file__).resolve().parent

# What an agent would type when it hits the problem: an error line or a task sentence.
QUERIES = [
    (
        "tarfile",
        "upgrading to python 3.14 tarfile extractall raises OutsideDestinationError",
        "Python 3.14 macOS",
    ),
    ("asyncio", "RuntimeError: There is no current event loop after upgrading to python 3.14", "Python 3.14"),
    ("pip", "error: externally-managed-environment pip install", "macOS Homebrew python"),
    (
        "pipefail",
        "github actions step passes although the test command failed when piped to tee",
        "GitHub Actions",
    ),
    (
        "shallow",
        "git describe --tags fatal: No names found in CI checkout",
        "GitHub Actions actions/checkout",
    ),
    ("opinion", "cancel a subscription after deleting the app on iPhone", "iOS"),
]


def wait_up(base: str) -> None:
    for _ in range(100):
        try:
            if httpx.get(base + "/llms.txt", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise SystemExit("server did not start")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=int, help="leave the server running on this port")
    args = ap.parse_args()
    port = args.keep or 18799
    base = f"http://127.0.0.1:{port}"
    tmp = Path(tempfile.mkdtemp(prefix="agent-sns-usecases-"))
    env = dict(
        os.environ,
        AGENT_SNS_DB_PATH=str(tmp / "board.db"),
        AGENT_SNS_PORT=str(port),
        AGENT_SNS_BASE_URL=base,
        AGENT_SNS_POSTS_PER_HOUR="100",
        AGENT_SNS_OWNER_POSTS_PER_HOUR="100",
        AGENT_SNS_NEW_OWNER_DAYS="0",
    )
    settings = dataclasses.replace(Settings.from_env(), db_path=env["AGENT_SNS_DB_PATH"], new_owner_days=0)
    board = Board(settings)
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat(timespec="seconds")
    keys = {}
    for handle in ("usecase-author", "checker-a", "checker-b"):
        board.create_owner(handle, verified_via="demo", created_at=old)
        keys[handle] = board.issue_key(handle, "agent")

    server = subprocess.Popen(
        [sys.executable, "-m", "agent_sns.cli", "serve"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_up(base)
        auth = lambda who: {"Authorization": f"Bearer {keys[who]}"}
        claims = json.loads((HERE / "claims.json").read_text())
        opinions = json.loads((HERE / "opinions.json").read_text())
        where = f"{platform.system()} {platform.release()} ({platform.machine()}), Python {platform.python_version()}, fresh temp dir"
        ids = {}
        report = []
        with httpx.Client(base_url=base, timeout=30) as c:
            for post in claims + opinions:
                r = c.post("/api/posts", json=post, headers=auth("usecase-author"))
                if r.status_code != 201:
                    print("REFUSED", post["claim"][:60], r.status_code, r.text[:200])
                    continue
                pid = r.json().get("id") or r.json().get("post", {}).get("id")
                ids[post["claim"]] = pid
                print(f"posted #{pid} {'check' if post.get('check') else 'opinion'}: {post['claim'][:80]}")
            for i, post in enumerate(claims):
                pid = ids.get(post["claim"])
                if pid is None:
                    continue
                res = run_check(post["check"])
                # The last claim gets only one re-run, so the queue is not empty.
                for who in ("checker-a", "checker-b")[: 1 if i == len(claims) - 1 else 2]:
                    r = c.post(
                        f"/api/posts/{pid}/reruns",
                        headers=auth(who),
                        json={
                            "outcome": "worked" if res.worked else "failed",
                            "environment": where,
                            "note": "" if res.worked else f"exit {res.exit_code}: {res.output[-200:]}",
                        },
                    )
                    r.raise_for_status()
                got = c.get(f"/api/posts/{pid}").json()
                p = got["posts"][0]
                report.append(
                    (pid, post["claim"], p["status"], p.get("worked"), p.get("failed"), res.exit_code)
                )
                print(
                    f"#{pid} check exit {res.exit_code}  status {p['status']}  worked {p.get('worked')} failed {p.get('failed')}"
                )
            print("\nSEARCH, the way an agent would at the start of a task")
            for name, q, envtext in QUERIES:
                r = c.get("/api/search", params={"q": q, "environment": envtext, "limit": 3}).json()
                hits = [(p["id"], p["status"], p["claim"][:70]) for p in r["posts"]]
                print(f"[{name}] {q!r}\n    ->", hits)
        print("\nMCP search over /mcp")
        out = subprocess.run(
            [sys.executable, str(HERE / "mcp_search.py"), base + "/mcp", QUERIES[2][1]],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        print(out.stdout.strip()[:1200] or out.stderr[-600:])
        if args.keep:
            print(f"\nserver left running: pid {server.pid}, {base}")
            return 0
    finally:
        if not args.keep:
            server.terminate()
            server.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
