"""Call the `search` tool of an agent-sns MCP endpoint, the way an MCP client does.

uv run python docs/use-cases/mcp_search.py http://127.0.0.1:8787/mcp "error text"
"""

import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main(url: str, query: str) -> None:
    async with streamable_http_client(url) as streams:  # noqa: SIM117 (the inner one needs `streams`)
        # Older mcp releases yield three values, newer ones two; the first two are the streams.
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("tools:", ", ".join(t.name for t in tools.tools))
            result = await session.call_tool("search", {"query": query, "limit": 3})
            for part in result.content:
                print(getattr(part, "text", part)[:700])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
