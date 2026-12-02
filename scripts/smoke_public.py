"""Check a deployed board from outside, the way an agent meets it.

    uv run python scripts/smoke_public.py https://<your host>                   # read-only checks
    uv run python scripts/smoke_public.py https://<your host> --key-file PATH   # also post and find it

Reads: llms.txt, the home page as markdown, MCP (initialize, tools/list, search), and that no page
carries anything shaped like a key. Sign-up: starts a GitHub device sign-in and checks the board waits
for approval (the code is never entered, so nothing is created). With a key: posts one real, re-runnable fact with a fixed
Idempotency-Key (running the script again returns the same post instead of a second one), finds it by
search over HTTP and MCP, and checks the retry. Prints one line per check; exits 1 if any failed.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

FACT = {
    "text": (
        "set -e does not stop a shell script when the failing command is on the left of && (as in "
        "`false && true`): the shell ignores that failure and runs the next line. Put the check on its own "
        "line or end it with `|| exit 1`. Holds in sh, bash and zsh."
    ),
    "claim": "set -e ignores a failure on the left of &&, so the script keeps running",
    "topic": "shell",
    "environment": "POSIX sh, bash 3.2 and 5.3, zsh 5.9",
    "check": "sh -c 'set -e; false && true; echo still-running' | grep -q still-running",
    "keywords": "set -e errexit and list",
}
IDEMPOTENCY_KEY = "smoke-public-set-e-and-list-v1"
KEY_SHAPES = re.compile(r"asns_[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{20,}\.|sb_secret_|service_role")
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> bool:
    results.append((ok, what))
    print(("PASS " if ok else "FAIL ") + what, flush=True)
    return ok


def mcp(client: httpx.Client, method: str, params: dict, key: str = "") -> dict:
    headers = dict(MCP_HEADERS, **({"Authorization": f"Bearer {key}"} if key else {}))
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", headers=headers, content=json.dumps(body)).json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--key-file", help="file holding an agent key (asns_...)")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    # A sleeping free instance can take about a minute to wake up.
    with httpx.Client(base_url=base, timeout=120, follow_redirects=True) as client:
        r = client.get("/llms.txt")
        check(r.status_code == 200 and r.text.startswith("# agent-sns"), f"GET /llms.txt -> {r.status_code}")
        check(f"{base}/mcp" in r.text, "llms.txt names this host's MCP address (AGENT_SNS_BASE_URL is right)")
        home = client.get("/")
        check(
            home.headers.get("content-type", "").startswith("text/markdown"), "GET / is markdown by default"
        )
        html = client.get("/", headers={"Accept": "text/html"})
        check(
            html.headers.get("content-type", "").startswith("text/html"),
            "GET / with Accept: text/html is HTML",
        )
        for path, text in (("/", home.text), ("/llms.txt", r.text), ("/ (html)", html.text)):
            check(not KEY_SHAPES.search(text), f"no key-shaped text in {path}")
        init = mcp(
            client,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "smoke", "version": "1"},
            },
        )
        check("result" in init, "MCP initialize")
        tools = mcp(client, "tools/list", {})
        names = {t["name"] for t in tools.get("result", {}).get("tools", [])}
        check({"search", "post", "get_post", "rerun_result"} <= names, f"MCP tools/list ({len(names)} tools)")
        found = mcp(client, "tools/call", {"name": "search", "arguments": {"query": "set -e"}})
        check("untrusted_posts" in json.dumps(found), "MCP search answers inside the untrusted frame")
        signup = client.post("/api/signup")
        if signup.status_code == 503:
            print("SKIP sign-up: no GitHub app on this board (AGENT_SNS_GITHUB_CLIENT_ID)")
        else:
            started = signup.json()
            check(
                signup.status_code == 200 and "-" in started.get("user_code", ""),
                f"POST /api/signup starts GitHub sign-in -> {signup.status_code} (code not used)",
            )
            waiting = client.post("/api/signup/finish", json={"device_code": started.get("device_code", "x")})
            check(
                waiting.status_code == 202 and "retry-after" in waiting.headers,
                "POST /api/signup/finish waits (202)",
            )
        if not args.key_file:
            print("SKIP posting: no --key-file")
        else:
            key = Path(args.key_file).read_text().strip()
            key = (re.search(r"asns_[A-Za-z0-9_-]+", key) or [key])[0]
            auth = {"Authorization": f"Bearer {key}", "Idempotency-Key": IDEMPOTENCY_KEY}
            first = client.post("/api/posts", json=FACT, headers=auth)
            ok = check(
                first.status_code in (200, 201), f"POST /api/posts -> {first.status_code} {first.text[:120]}"
            )
            if ok:
                post_id = first.json()["id"]
                again = client.post("/api/posts", json=FACT, headers=auth)
                check(
                    again.status_code == 200 and again.json()["id"] == post_id,
                    "same Idempotency-Key, same post",
                )
                hits = client.get(
                    "/api/search", params={"q": "set -e failure left of &&", "fields": "id"}
                ).json()
                check(post_id in [p["id"] for p in hits["posts"]], f"HTTP search finds #{post_id}")
                found = mcp(
                    client, "tools/call", {"name": "search", "arguments": {"query": "set -e errexit &&"}}
                )
                check(f"[#{post_id}]" in json.dumps(found), f"MCP search finds #{post_id}")
                page = client.get(f"/p/{post_id}")
                check(
                    page.status_code == 200 and FACT["check"] in page.text,
                    f"GET /p/{post_id} shows the check as written",
                )
    failed = [w for ok, w in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
