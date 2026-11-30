"""Minimal stdio server for protocol, deadline and process-lifetime tests."""

import json
import os
from pathlib import Path
import sys
import time


log, mode, tools = sys.argv[1:]
tools = tools.split(",") if tools else []


def record(**event):
    with Path(log).open("a", encoding="utf-8") as output:
        print(json.dumps(event), file=output)


def definition(name):
    return {"name": name, "inputSchema": {"type": "object", "properties": {}}}


record(pid=os.getpid())
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if "id" not in request:
        continue
    params = request.get("params") or {}
    record(method=method, params=params)
    if method == "initialize":
        if mode == "fail_init":
            print(json.dumps({
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32603, "message": "fixture initialization error"},
            }), flush=True)
            # Remain alive so the caller must clean up on the failure path.
            continue
        if mode == "slow_init":
            time.sleep(5)
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": {"name": "fixture", "version": "1"},
        }
    elif method == "tools/list":
        if mode in {"pagination", "cursor_cycle"}:
            cursor = params.get("cursor")
            result = {
                "tools": [definition(name) for name in (["one"] if cursor is None else ["one", "two"])],
            }
            if cursor is None or mode == "cursor_cycle":
                result["nextCursor"] = "page-2"
        else:
            result = {"tools": [definition(name) for name in tools]}
    elif method == "tools/call":
        name = params["name"]
        if name == "slow":
            time.sleep(5)
        if name == "exit_now":
            sys.exit(0)
        result = {
            "content": [{
                "type": "text",
                "text": json.dumps({"pid": os.getpid(), "name": name, "server": Path(log).stem}),
            }],
        }
    else:
        raise RuntimeError(f"Unexpected fixture request: {method}")
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
