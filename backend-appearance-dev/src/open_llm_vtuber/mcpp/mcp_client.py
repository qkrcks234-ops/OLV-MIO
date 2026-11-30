"""MCP stdio connections scoped to one WebSocket session."""

import asyncio
from dataclasses import dataclass, field
from math import inf
from typing import Any, Callable

import anyio
from loguru import logger
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from .server_registry import ServerRegistry
from .types import MCPServer


class _ToolsPageRequest(types.ClientRequest):
    def model_dump(self, **kwargs):
        """Serialize the 1.6.0 cursor under params, where servers expect it."""
        payload = super().model_dump(**kwargs)
        payload["params"] = {"cursor": payload.pop("cursor")}
        return payload


@dataclass
class _Connection:
    requests: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    cancel_scope: anyio.CancelScope | None = None
    failure: Exception | None = None
    active: asyncio.Future | None = None

    def stop(self, reason: Exception) -> None:
        if self.failure is None:
            self.failure = reason
            self.requests.put_nowait(None)
        if self.cancel_scope:
            self.cancel_scope.cancel()


class MCPClient:
    """One owner task per server keeps SDK scopes in their entry task."""

    def __init__(
        self,
        server_registery: ServerRegistry,
        send_text: Callable = None,
        client_uid: str = None,
    ) -> None:
        self.server_registery = server_registery
        self._connections: dict[str, _Connection] = {}
        self.active_sessions: dict[str, ClientSession] = {}
        self._closed = False

    async def _list_all_tools(self, session: ClientSession, server: MCPServer) -> dict[str, types.Tool]:
        found = {}
        cursors = set()
        response = await session.list_tools()
        while True:
            for tool in response.tools:
                if server.allowed_tools is None or tool.name in server.allowed_tools:
                    found.setdefault(tool.name, tool)
            cursor = response.nextCursor
            if not cursor:
                return found
            if cursor in cursors:
                raise ValueError(f"MCP server {server.name} repeated a tools/list cursor")
            cursors.add(cursor)
            # SDK 1.6.0 list_tools() has no cursor argument. Use the public
            # request API with the cursor in params as specified on the wire.
            response = await session.send_request(
                _ToolsPageRequest(
                    types.ListToolsRequest(method="tools/list", cursor=cursor)
                ),
                types.ListToolsResult,
            )

    async def _forward_messages(self, connection, incoming, send) -> None:
        async with incoming, send:
            async for message in incoming:
                await send.send(message)
        connection.stop(ConnectionError("MCP server closed its stdout"))

    async def _serve(self, session, server, connection, connect_deadline) -> None:
        if connection.failure:
            return
        with anyio.CancelScope(deadline=connect_deadline) as initializing:
            connection.cancel_scope = initializing
            await session.initialize()
            tools = await self._list_all_tools(session, server)
        connection.cancel_scope = None
        if initializing.cancel_called and not connection.failure:
            connection.stop(TimeoutError(f"MCP connection timed out: {server.name}"))
        if connection.failure:
            return

        self.active_sessions[server.name] = session
        logger.info("MCP connected to {} with {} tools", server.name, len(tools))
        while not connection.failure:
            request = await connection.requests.get()
            if request is None:
                return
            tool_name, args, future = request
            if future.done():
                continue
            connection.active = future
            if tool_name is None:
                future.set_result(list(tools.values()))
                continue
            if tool_name not in tools:
                future.set_exception(ValueError(f"MCP tool unavailable: {server.name}/{tool_name}"))
                continue
            deadline = (
                anyio.current_time() + server.timeout.total_seconds()
                if server.timeout else inf
            )
            # SDK 1.6.0 only has a session-wide read timeout. Bound the full
            # tool RPC here independently of the startup deadline.
            with anyio.CancelScope(deadline=deadline) as calling:
                connection.cancel_scope = calling
                response = await session.call_tool(tool_name, args)
            connection.cancel_scope = None
            if calling.cancel_called and not connection.failure:
                connection.stop(TimeoutError(f"MCP tool timed out: {server.name}/{tool_name}"))
            if not connection.failure and not future.done():
                future.set_result(response)

    async def _run_server(self, server: MCPServer, connection: _Connection) -> None:
        connect_deadline = (
            anyio.current_time() + server.connect_timeout.total_seconds()
            if server.connect_timeout else inf
        )
        try:
            params = StdioServerParameters(
                command=server.command, args=server.args, env=server.env, cwd=server.cwd
            )
            with anyio.CancelScope(deadline=connect_deadline) as opening:
                connection.cancel_scope = opening
                if connection.failure:
                    return
                async with stdio_client(params) as (incoming, outgoing):
                    # Keep the startup budget, but leave stdio cleanup outside it.
                    opening.deadline = inf
                    connection.cancel_scope = None
                    send, receive = anyio.create_memory_object_stream(0)
                    async with anyio.create_task_group() as transport:
                        transport.start_soon(self._forward_messages, connection, incoming, send)
                        try:
                            async with ClientSession(receive, outgoing) as session:
                                await self._serve(session, server, connection, connect_deadline)
                        finally:
                            transport.cancel_scope.cancel()
            if opening.cancel_called and not connection.failure:
                connection.stop(TimeoutError(f"MCP connection timed out: {server.name}"))
        except Exception as exc:
            logger.warning("MCP session {} failed: {}", server.name, exc)
            if not connection.failure:
                connection.failure = ConnectionError(f"MCP session failed: {server.name}")
                connection.failure.__cause__ = exc
        finally:
            connection.cancel_scope = None
            self.active_sessions.pop(server.name, None)
            self._connections.pop(server.name, None)
            failure = connection.failure or ConnectionError(f"MCP session closed: {server.name}")
            if connection.active is not None and not connection.active.done():
                connection.active.set_exception(failure)
            while not connection.requests.empty():
                pending = connection.requests.get_nowait()
                if pending is not None and not pending[2].done():
                    pending[2].set_exception(failure)

    async def _request(self, server_name: str, tool_name: str | None = None, args=None):
        server = self.server_registery.get_server(server_name)
        if server is None:
            raise ValueError(f"Unknown MCP server: {server_name}")
        while not self._closed:
            connection = self._connections.get(server_name)
            if connection is None:
                connection = self._connections[server_name] = _Connection()
                connection.task = asyncio.create_task(self._run_server(server, connection))
            if not connection.failure:
                break
            await asyncio.shield(connection.task)
        else:
            raise ConnectionError("MCP client is closed")

        result = asyncio.get_running_loop().create_future()
        connection.requests.put_nowait((tool_name, args, result))
        try:
            return await asyncio.shield(result)
        except asyncio.CancelledError:
            if result.done() and not result.cancelled():
                result.exception()
            else:
                result.cancel()
            connection.stop(ConnectionError(f"MCP request cancelled: {server_name}"))
            await asyncio.shield(connection.task)
            raise

    async def list_tools(self, server_name: str) -> list[types.Tool]:
        return await self._request(server_name)

    async def call_tool(
        self, server_name: str, tool_name: str, tool_args: dict[str, Any]
    ) -> dict[str, Any]:
        response = await self._request(server_name, tool_name, tool_args)
        if response.isError:
            error_text = (
                response.content[0].text
                if response.content and hasattr(response.content[0], "text")
                else "Unknown server error"
            )
            logger.error(f"MCPC: Error calling tool '{tool_name}': {error_text}")
            # Return error information within the standard structure
            return {
                "metadata": getattr(response, "metadata", {}),
                "content_items": [{"type": "error", "text": error_text}],
            }

        content_items = []
        if response.content:
            for item in response.content:
                item_dict = {"type": getattr(item, "type", "text")}
                # Extract available attributes from content item
                for attr in [
                    "text",
                    "data",
                    "mimeType",
                    "url",
                    "altText",
                ]:  # Added url and altText
                    if (
                        hasattr(item, attr) and getattr(item, attr) is not None
                    ):  # Check for None
                        item_dict[attr] = getattr(item, attr)
                content_items.append(item_dict)
        else:
            logger.warning(
                f"MCPC: Tool '{tool_name}' returned no content. Returning empty content_items."
            )
            content_items.append(
                {"type": "text", "text": ""}
            )  # Ensure content_items is not empty

        result = {
            "metadata": getattr(response, "metadata", {}),
            "content_items": content_items,
        }
        return result

    async def aclose(self) -> None:
        self._closed = True
        connections = list(self._connections.values())
        for connection in connections:
            connection.stop(ConnectionError("MCP client is closed"))
        if connections:
            await asyncio.shield(asyncio.gather(*(item.task for item in connections)))

    async def __aenter__(self) -> "MCPClient":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.aclose()
