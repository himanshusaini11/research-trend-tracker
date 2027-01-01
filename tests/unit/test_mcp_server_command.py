"""The command in the README must start a server that offers the tools in the README.

The other MCP tests import the module, which is why they never saw the server that
`python -m` starts: it came up with no tools at all.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

_ROOT = Path(__file__).parent.parent.parent

# The client does not hand over this process's environment, and the server can't start
# without the first two. Port 1 keeps it away from any real database or Redis.
_SERVER_ENV = {
    "POSTGRES_PASSWORD": "unused",
    "JWT_SECRET": "unused",
    "POSTGRES_PORT": "1",
    "REDIS_PORT": "1",
}


def _tools_in_readme() -> list[str]:
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## MCP Tools", 1)[1].split("\n## ", 1)[0]
    assert "python -m app.mcp_server.server" in section
    return re.findall(r"^\| `(\w+)` \|", section, flags=re.MULTILINE)


async def test_readme_command_offers_every_tool_in_the_readme() -> None:
    transport = StdioTransport(
        command=sys.executable,
        args=["-m", "app.mcp_server.server"],
        env=_SERVER_ENV,
        cwd=str(_ROOT),
    )
    async with Client(transport, timeout=30) as client:
        offered = [tool.name for tool in await client.list_tools()]

    assert len(offered) == 7
    assert sorted(offered) == sorted(_tools_in_readme())
