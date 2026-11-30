"""Read-only stdio server for testing the MIO development backend."""

import argparse

from mcp.server.fastmcp import FastMCP


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=["mio-test", "mio-test-secondary"])
    options = parser.parse_args()
    server = FastMCP(options.name)

    @server.tool(description=f"Read the current status of the {options.name} test server only.")
    def get_test_status() -> dict[str, str]:
        return {"status": "ok", "server": options.name}

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
