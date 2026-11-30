"""Local read-only MCP tools, with capabilities scoped to this stdio process."""

import argparse
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from src.open_llm_vtuber.mcpp.local_files import LocalFiles, read_roots


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--roots", required=True, type=Path)
    options = parser.parse_args()
    try:
        files = LocalFiles(read_roots(options.roots))
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("Invalid MIO file roots configuration.") from None
    server = FastMCP("mio-read-only-files")

    @server.tool()
    def search_files(query: str, root_id: str | None = None,
                     extensions: list[str] | None = None, mode: str = "both") -> dict:
        """Search names or text in configured roots. Returns opaque session file IDs."""
        return files.search_files(query, root_id, extensions, mode)

    @server.tool()
    def list_files(root_id: str | None = None, extensions: list[str] | None = None,
                   offset: int = 0) -> dict:
        """List eligible documents and inspected folder counts."""
        return files.list_files(root_id, extensions, offset)

    @server.tool()
    def read_file(file_id: str, offset: int = 0, page: int | None = None,
                  limit: int = 12_000) -> dict:
        """Read a search or list result by ID. PDF page numbering starts at 1."""
        return files.read_file(file_id, offset, page, limit)

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
