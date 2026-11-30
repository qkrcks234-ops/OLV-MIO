import asyncio
import ctypes
from ctypes import wintypes
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import WebSocketDisconnect

from run_mio_dev import DEFAULT_MCP_CONFIG
from src.open_llm_vtuber.mcpp.mcp_client import MCPClient
from src.open_llm_vtuber.mcpp.server_registry import ServerRegistry
from src.open_llm_vtuber.mcpp.tool_adapter import ToolAdapter
from src.open_llm_vtuber.mcpp.tool_executor import ToolExecutor
from src.open_llm_vtuber.mcpp.tool_manager import ToolManager
from src.open_llm_vtuber.routes import init_client_ws_route
from src.open_llm_vtuber.service_context import ServiceContext
from src.open_llm_vtuber.websocket_handler import WebSocketHandler


FIXTURE = Path(__file__).with_name("mcp_stdio_fixture.py").resolve()


def process_running(pid):
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class RegistryTests(unittest.TestCase):
    def test_development_config_does_not_depend_on_working_directory(self):
        cwd = Path.cwd()
        with TemporaryDirectory() as temp:
            try:
                os.chdir(temp)
                registry = ServerRegistry(DEFAULT_MCP_CONFIG)
            finally:
                os.chdir(cwd)
        self.assertEqual(registry.config_path, DEFAULT_MCP_CONFIG)
        self.assertEqual(set(registry.servers), {"mio_test", "mio_test_secondary", "mio_files", "mio_web"})
        for server in registry.servers.values():
            if sys.platform == "win32" and Path(sys.prefix) != Path(sys.base_prefix):
                self.assertEqual(server.command, sys._base_executable)
                self.assertEqual(server.env["__PYVENV_LAUNCHER__"], sys.executable)
            else:
                self.assertEqual(server.command, sys.executable)
            if server.name == "mio_web":
                self.assertEqual(server.args, ["-B", "dev_mcp_tavily.py"])
                self.assertTrue((Path(server.cwd) / server.args[1]).is_file())
                self.assertEqual(server.allowed_tools, {"search"})
                continue
            self.assertTrue((Path(server.cwd) / server.args[1]).is_file())
            expected = {"search_files", "list_files", "read_file"} if server.name == "mio_files" else {"get_test_status"}
            self.assertEqual(server.allowed_tools, expected)

    def test_timeout_values_use_seconds_and_omission_uses_sdk_default(self):
        self.assertEqual(ServerRegistry._timeout({"timeout": 1.25}, "timeout", "test"), timedelta(seconds=1.25))
        self.assertIsNone(ServerRegistry._timeout({}, "timeout", "test"))
        self.assertEqual(
            ServerRegistry(DEFAULT_MCP_CONFIG).get_server("mio_test").connect_timeout,
            timedelta(seconds=10),
        )

    def test_invalid_json_timeout_values_are_rejected(self):
        for key in ("timeout", "connect_timeout"):
            for value in (0, -1, float("nan"), float("inf"), float("-inf"), "3", "bad", True, None):
                with self.subTest(key=key, value=value):
                    with TemporaryDirectory() as temp:
                        path = Path(temp) / "servers.json"
                        data = {"mcp_servers": {"test": {"command": "$python", "args": [], key: value}}}
                        path.write_text(json.dumps(data), encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, key):
                            ServerRegistry(path)


class MCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.logs = {}

    def server(self, name, mode="normal", tools=("get_test_status",), **options):
        log = self.folder / f"{name}.jsonl"
        self.logs[name] = log
        return {
            "command": "$python",
            "args": ["-B", str(FIXTURE), str(log), mode, ",".join(tools)],
            "connect_timeout": 5,
            "timeout": 2,
            **options,
        }

    def client(self, servers):
        path = self.folder / "servers.json"
        path.write_text(json.dumps({"mcp_servers": servers}), encoding="utf-8")
        client = MCPClient(ServerRegistry(path))
        self.addAsyncCleanup(client.aclose)
        return client

    def events(self, name):
        return [json.loads(line) for line in self.logs[name].read_text(encoding="utf-8").splitlines()]

    def assert_stopped(self, name):
        for event in self.events(name):
            if "pid" in event:
                self.assertFalse(process_running(event["pid"]), f"Process still active: {event['pid']}")

    async def wait_for_method(self, name, method):
        async def check():
            while not self.logs[name].exists() or not any(
                event.get("method") == method for event in self.events(name)
            ):
                await asyncio.sleep(0.01)
        await asyncio.wait_for(check(), 3)

    async def test_single_server_discovers_once_and_reuses_session_across_tasks(self):
        client = self.client({"alpha": self.server("alpha", tools=("one", "two"))})
        one, other_list = await asyncio.gather(client.list_tools("alpha"), client.list_tools("alpha"))
        self.assertEqual([tool.name for tool in one], ["one", "two"])
        self.assertEqual(other_list, one)
        session = client.active_sessions["alpha"]
        pids = []
        for name in ("one", "two", "one"):
            result = await asyncio.create_task(client.call_tool("alpha", name, {}))
            payload = json.loads(result["content_items"][0]["text"])
            self.assertEqual(payload["name"], name)
            self.assertIs(client.active_sessions["alpha"], session)
            pids.append(payload["pid"])
        self.assertEqual(len(set(pids)), 1)
        self.assertEqual([event.get("method") for event in self.events("alpha")].count("tools/list"), 1)
        await asyncio.gather(client.aclose(), client.aclose())
        await client.aclose()
        self.assertEqual(client.active_sessions, {})
        self.assert_stopped("alpha")

    async def test_two_servers_with_same_tool_name_route_to_original(self):
        client = self.client({name: self.server(name) for name in ("alpha", "beta")})
        _, openai, claude, raw = await ToolAdapter(client).get_tools(["alpha", "beta"])
        expected = {"alpha__get_test_status", "beta__get_test_status"}
        self.assertEqual({item["function"]["name"] for item in openai}, expected)
        self.assertEqual({item["name"] for item in claude}, expected)
        self.assertEqual(set(client.active_sessions), {"alpha", "beta"})
        executor = ToolExecutor(client, ToolManager(openai, claude, raw))
        for name in ("alpha", "beta"):
            error, text, *_ = await executor.run_single_tool(f"{name}__get_test_status", "tool-id", {})
            self.assertFalse(error)
            self.assertEqual(json.loads(text)["server"], name)
            self.assertEqual(self.events(name)[-1]["params"]["name"], "get_test_status")
        self.assertTrue((await executor.run_single_tool("get_test_status", "wrong", {}))[0])
        with self.assertRaises(ValueError):
            await client.call_tool("alpha", "missing", {})
        await client.aclose()
        for name in ("alpha", "beta"):
            self.assert_stopped(name)

    async def test_ambiguous_aliases_are_removed_instead_of_silently_shadowed(self):
        client = self.client({
            "a": self.server("a", tools=("b__same", "valid", "wrong.tool")),
            "a__b": self.server("a__b", tools=("same",)),
        })
        _, openai, _, raw = await ToolAdapter(client).get_tools(["a", "a__b"])
        self.assertEqual(set(raw), {"a__valid"})
        self.assertEqual(openai[0]["function"]["name"], "a__valid")

    async def test_pagination_cursor_deduplication_and_empty_cache(self):
        client = self.client({
            "pages": self.server("pages", mode="pagination"),
            "empty": self.server("empty", tools=()),
        })
        self.assertEqual([tool.name for tool in await client.list_tools("pages")], ["one", "two"])
        await client.list_tools("pages")
        pages = [event["params"] for event in self.events("pages") if event.get("method") == "tools/list"]
        self.assertEqual(pages, [{}, {"cursor": "page-2"}])
        for _ in range(2):
            self.assertEqual(await client.list_tools("empty"), [])
        self.assertEqual([event.get("method") for event in self.events("empty")].count("tools/list"), 1)

    async def test_catalog_failure_isolated_and_initialization_releases_process(self):
        client = self.client({
            "good": self.server("good"),
            "broken": self.server("broken", mode="fail_init"),
            "cycle": self.server("cycle", mode="cursor_cycle"),
        })
        _, _, _, raw = await ToolAdapter(client).get_tools(["good", "broken", "cycle"])
        self.assertEqual(set(raw), {"good__get_test_status"})
        self.assertEqual(set(client.active_sessions), {"good"})
        self.assert_stopped("broken")
        self.assert_stopped("cycle")

    async def test_connect_timeout_does_not_depend_on_tool_timeout(self):
        client = self.client({"slow": self.server("slow", mode="slow_init", connect_timeout=1, timeout=4)})
        with self.assertRaisesRegex(TimeoutError, "connection"):
            await client.list_tools("slow")
        self.assertEqual(client.active_sessions, {})
        self.assert_stopped("slow")

    async def test_call_timeout_releases_process_and_next_request_reconnects(self):
        client = self.client({"alpha": self.server("alpha", tools=("slow", "one"), timeout=0.25)})
        await client.list_tools("alpha")
        with self.assertRaisesRegex(TimeoutError, "tool"):
            await client.call_tool("alpha", "slow", {})
        self.assertEqual(client.active_sessions, {})
        self.assert_stopped("alpha")
        await client.call_tool("alpha", "one", {})
        self.assertEqual(len([event for event in self.events("alpha") if "pid" in event]), 2)

    async def test_unexpected_process_exit_unblocks_a_call_without_a_timeout(self):
        client = self.client({"alpha": self.server("alpha", tools=("exit_now",))})
        client.server_registery.servers["alpha"].timeout = None
        with self.assertRaises(ConnectionError):
            await asyncio.wait_for(client.call_tool("alpha", "exit_now", {}), 4)
        self.assert_stopped("alpha")

    async def test_cancelling_a_running_tool_reaps_only_its_server(self):
        client = self.client({
            "alpha": self.server("alpha", tools=("slow",)),
            "beta": self.server("beta"),
        })
        await asyncio.gather(client.list_tools("alpha"), client.list_tools("beta"))
        beta = client.active_sessions["beta"]
        call = asyncio.create_task(client.call_tool("alpha", "slow", {}))
        await self.wait_for_method("alpha", "tools/call")
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.assert_stopped("alpha")
        self.assertIs(client.active_sessions["beta"], beta)

    async def test_cancelling_initialization_reaps_started_process(self):
        client = self.client({"alpha": self.server("alpha", mode="slow_init")})
        pending = asyncio.create_task(client.list_tools("alpha"))
        await self.wait_for_method("alpha", "initialize")
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assert_stopped("alpha")
        self.assertEqual(client.active_sessions, {})

    async def test_socket_contexts_share_only_the_registry(self):
        registry = ServerRegistry(DEFAULT_MCP_CONFIG)
        contexts = (ServiceContext(DEFAULT_MCP_CONFIG), ServiceContext(DEFAULT_MCP_CONFIG))
        for uid, context in enumerate(contexts):
            context.client_uid = str(uid)
            context.mcp_server_registery = registry
            self.addAsyncCleanup(context.close)
        await asyncio.gather(*(c._init_mcp_components(True, ["mio_test"]) for c in contexts))
        a, b = (c.mcp_client for c in contexts)
        self.assertIsNot(a.active_sessions["mio_test"], b.active_sessions["mio_test"])
        await contexts[0].close()
        self.assertFalse(a.active_sessions)
        self.assertIn("mio_test", b.active_sessions)

    async def _websocket_close(self, code):
        client = self.client({"alpha": self.server("alpha", tools=("slow",))})
        await client.list_tools("alpha")
        context = ServiceContext()
        context.mcp_client = client
        handler = WebSocketHandler(ServiceContext())
        handler._init_service_context = AsyncMock(return_value=context)
        handler._send_initial_messages = AsyncMock()
        socket = AsyncMock()

        async def disconnect():
            uid = next(iter(handler.client_contexts))
            handler.current_conversation_tasks[uid] = asyncio.create_task(client.call_tool("alpha", "slow", {}))
            await self.wait_for_method("alpha", "tools/call")
            raise WebSocketDisconnect(code)

        socket.receive_json.side_effect = disconnect
        with patch("src.open_llm_vtuber.routes.WebSocketHandler", return_value=handler):
            router = init_client_ws_route(ServiceContext())
        await router.routes[0].endpoint(socket)
        self.assertEqual(handler.client_contexts, {})
        self.assertEqual(handler.current_conversation_tasks, {})
        self.assertEqual(client.active_sessions, {})
        self.assert_stopped("alpha")

    async def test_websocket_normal_close_reaps_session(self):
        await self._websocket_close(1000)

    async def test_websocket_abnormal_close_reaps_session(self):
        await self._websocket_close(1006)
