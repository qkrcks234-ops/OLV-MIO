"""Development stdio MCP server for Tavily Search."""

from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import re
from typing import Literal

from dotenv import dotenv_values
import httpx
from mcp.server.fastmcp import Context, FastMCP

from src.open_llm_vtuber.mcpp.web_search import (
    MAX_RESULTS, _safe_query, _url, validate_search_filters,
)

SEARCH_URL = "https://api.tavily.com/search"
KEY_NAME = "MIO_TAVILY_API_KEY"
ENV_FILE = Path(__file__).with_name(".env")
API_FAILURES = {
    401: "authentication",
    429: "rate_limit",
    432: "usage_limit",
    433: "billing_limit",
}


def load_tavily_key():
    value = os.environ.get(KEY_NAME)
    if value is None:
        try:
            value = dotenv_values(ENV_FILE, encoding="utf-8-sig", interpolate=False).get(KEY_NAME)
        except (OSError, UnicodeError):
            return None
    value = (value or "").strip()
    return value if re.fullmatch(r"[!-~]{1,512}", value) else None


async def search_tavily(client, key, query, max_results=MAX_RESULTS, **filters):
    if not key:
        return {"status": "missing_key"}
    if not _safe_query(query) or key in query:
        return {"status": "private"}
    if type(max_results) is not int or not 1 <= max_results <= MAX_RESULTS:
        return {"status": "filters"}
    try:
        options = validate_search_filters(**filters)
    except (TypeError, ValueError):
        return {"status": "filters"}
    payload = {
        "query": query,
        "search_depth": "basic",
        "topic": "general",
        "max_results": max_results,
        "chunks_per_source": 2,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "include_usage": True,
        "safe_search": True,
        "include_published_date": True,
        **options,
    }
    if any(key in payload for key in ("time_range", "start_date", "end_date")):
        payload["filter_by_published_date"] = True
    if key in json.dumps(payload, ensure_ascii=False):
        return {"status": "private"}
    logging.getLogger(__name__).info("Tavily public query: %s", query)
    try:
        response = await client.post(
            SEARCH_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        return {"status": "timeout"}
    except httpx.RequestError:
        return {"status": "failure"}
    if response.status_code != 200:
        status = response.status_code
        return {"status": API_FAILURES.get(status, "server_error" if 500 <= status < 600 else "failure")}
    try:
        value = response.json() if len(response.content) <= 128_000 else None
    except (ValueError, RecursionError):
        return {"status": "invalid_json"}
    if not isinstance(value, dict) or not isinstance(value.get("results"), list):
        return {"status": "invalid"}

    raw_results = value["results"]
    results = []
    seen = set()
    for entry in raw_results[:max_results]:
        if not isinstance(entry, dict):
            continue
        mapped = {}
        for target, field, limit in (
            ("title", "title", 130), ("url", "url", 1500), ("snippet", "content", 360),
            ("published", "published_date", 80),
        ):
            text = entry.get(field)
            if isinstance(text, str) and key not in text:
                if field == "url" and len(text) > limit:
                    continue
                mapped[target] = text[:limit]
        link = _url(mapped.get("url"))
        if link and mapped.get("title") and link[2] not in seen:
            seen.add(link[2])
            mapped["url"] = link[0]
            score = entry.get("score")
            if type(score) in (int, float) and 0 <= score <= 1:
                mapped["score"] = score
            results.append(mapped)

    usage = value.get("usage")
    credits = usage.get("credits") if isinstance(usage, dict) else None
    result = {"status": "invalid"} if raw_results and not results else {"results": results}
    if type(credits) is int and credits >= 0:
        result["usage"] = {"credits": credits}
    return result


@asynccontextmanager
async def lifespan(_server):
    async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
        yield client


server = FastMCP("mio-tavily", lifespan=lifespan)


@server.tool()
async def search(
    query: str, ctx: Context, max_results: int = MAX_RESULTS,
    topic: Literal["general", "news"] = "general",
    time_range: Literal["day", "week", "month", "year"] | None = None,
    start_date: str | None = None, end_date: str | None = None,
    include_domains: list[str] | None = None, exclude_domains: list[str] | None = None,
) -> str:
    """Search public web sources with Tavily and return bounded evidence."""
    result = await search_tavily(
        ctx.request_context.lifespan_context, load_tavily_key(), query, max_results,
        topic=topic, time_range=time_range, start_date=start_date, end_date=end_date,
        include_domains=include_domains, exclude_domains=exclude_domains,
    )
    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    server.run(transport="stdio")

