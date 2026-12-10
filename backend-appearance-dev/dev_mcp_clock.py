"""Read the current time in Seoul through the development MCP registry."""

from datetime import datetime, timedelta, timezone

from mcp.server.fastmcp import FastMCP


# Current South Korea standard time is UTC+09:00 with no daylight saving time.
SEOUL = timezone(timedelta(hours=9), "Asia/Seoul")
server = FastMCP("mio-clock")


@server.tool(description="Read the current date and time in Asia/Seoul.")
def get_current_time() -> dict[str, str]:
    return {"timezone": SEOUL.tzname(None), "datetime": datetime.now(SEOUL).isoformat(timespec="seconds")}


if __name__ == "__main__":
    server.run(transport="stdio")
