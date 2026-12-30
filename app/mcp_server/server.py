from fastmcp import FastMCP

mcp = FastMCP("research-trend-tracker")

# Import tools after mcp is defined — tools.py reads mcp from this module,
# so Python's partial-load behaviour makes this safe (mcp is already bound).
import app.mcp_server.tools  # noqa: E402, F401

if __name__ == "__main__":
    # `python -m` runs this file under the name "__main__", and tools.py then loads it a
    # second time under its real name. The tools are on that second copy, so run that one.
    from app.mcp_server.server import mcp as mcp_with_tools

    mcp_with_tools.run()
