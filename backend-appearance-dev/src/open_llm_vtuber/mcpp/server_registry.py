"""MCP Server Manager for Open-LLM-Vtuber."""

import shutil
import json
import math
import sys
from datetime import timedelta

from pathlib import Path
from typing import Dict, Optional, Union, Any
from loguru import logger

from .types import MCPServer
from .utils.path import validate_file

DEFAULT_CONFIG_PATH = "mcp_servers.json"


class ServerRegistry:
    """MCP Server Manager for managing server files."""

    def __init__(self, config_path: str | Path = DEFAULT_CONFIG_PATH) -> None:
        """Initialize the MCP Server Manager."""
        try:
            config_path = validate_file(config_path, ".json")
        except ValueError:
            logger.error(
                f"MCPSR: File '{config_path}' does not exist, or is not a json file."
            )
            raise ValueError(
                f"MCPSR: File '{config_path}' does not exist, or is not a json file."
            )

        self.config_path = config_path.resolve()
        self.config: Dict[str, Union[str, dict]] = json.loads(
            self.config_path.read_text(encoding="utf-8"),
            object_pairs_hook=self._unique_keys,
        )
        logger.info("MCP server registry: {}", self.config_path)

        self.servers: Dict[str, MCPServer] = {}

        self.npx_available = self._detect_runtime("npx")
        self.uvx_available = self._detect_runtime("uvx")
        self.node_available = self._detect_runtime("node")

        self.load_servers()

    def _detect_runtime(self, target: str) -> bool:
        """Check if a runtime is available in the system PATH."""
        founded = shutil.which(target)
        return True if founded else False

    @staticmethod
    def _unique_keys(pairs):
        values = {}
        for key, value in pairs:
            if key in values:
                raise ValueError(f"Duplicate MCP configuration key: {key}")
            values[key] = value
        return values

    @staticmethod
    def _timeout(details: dict, key: str, server: str) -> timedelta | None:
        if key not in details:
            return None
        value = details[key]
        if type(value) in (int, float) and value > 0:
            try:
                if math.isfinite(value):
                    duration = timedelta(seconds=value)
                    if duration > timedelta(0):
                        return duration
            except OverflowError:
                pass
        raise ValueError(f"{server}.{key} must be a finite positive number of seconds")

    def load_servers(self) -> None:
        """Load servers from the config file."""
        servers_config: Dict[str, Dict[str, Any]] = self.config.get("mcp_servers", {})
        if not isinstance(servers_config, dict):
            raise ValueError("mcp_servers must be an object")
        if servers_config == {}:
            logger.warning("MCPSR: No servers found in the config file.")
            return

        for server_name, server_details in servers_config.items():
            if not isinstance(server_details, dict) or "command" not in server_details or "args" not in server_details:
                raise ValueError(f"Invalid command or args for MCP server {server_name}")
            command = server_details["command"]
            args = server_details["args"]
            env = server_details.get("env")
            cwd = server_details.get("cwd", ".")
            allowed_tools = server_details.get("allowed_tools")
            timeout = self._timeout(server_details, "timeout", server_name)
            connect_timeout = self._timeout(server_details, "connect_timeout", server_name)
            if not isinstance(command, str) or not command.strip() or "\0" in command:
                raise ValueError(f"Invalid command for MCP server {server_name}")
            if not isinstance(args, list) or any(not isinstance(arg, str) or "\0" in arg for arg in args):
                raise ValueError(f"Invalid args for MCP server {server_name}")
            if env is not None and (
                not isinstance(env, dict)
                or any(not key or "=" in key or "\0" in key or not isinstance(value, str) or "\0" in value
                       for key, value in env.items())
            ):
                raise ValueError(f"Invalid environment for MCP server {server_name}")
            if not isinstance(cwd, str) or not cwd or "\0" in cwd:
                raise ValueError(f"Invalid working directory for MCP server {server_name}")
            cwd = (self.config_path.parent / cwd).resolve()
            if not cwd.is_dir():
                raise ValueError(f"MCP working directory does not exist: {cwd}")
            if allowed_tools is not None and (
                not isinstance(allowed_tools, list)
                or any(not isinstance(name, str) or not name for name in allowed_tools)
            ):
                raise ValueError(f"Invalid allowed_tools for MCP server {server_name}")
            if command == "$python":
                command = sys.executable
                base_python = getattr(sys, "_base_executable", None)
                if sys.platform == "win32" and base_python and Path(sys.prefix) != Path(sys.base_prefix):
                    # Spawn CPython directly so terminating it releases the stdio
                    # pipes. The redirector normally sets this venv marker itself.
                    command = base_python
                    env = {**(env or {}), "__PYVENV_LAUNCHER__": sys.executable}
            elif "/" in command or "\\" in command:
                command = str((self.config_path.parent / command).resolve())
                if not Path(command).is_file():
                    raise ValueError(f"MCP executable does not exist: {command}")
            if command == "npx":
                if not self.npx_available:
                    logger.warning(
                        f"MCPSR: npx is not available. Cannot load server '{server_name}'."
                    )
                    continue
            elif command == "uvx":
                if not self.uvx_available:
                    logger.warning(
                        f"MCPSR: uvx is not available. Cannot load server '{server_name}'."
                    )
                    continue

            elif command == "node":
                if not self.node_available:
                    logger.warning(
                        f"MCPSR: node is not available. Cannot load server '{server_name}'."
                    )
                    continue

            self.servers[server_name] = MCPServer(
                name=server_name,
                command=command,
                args=args,
                env=env,
                cwd=str(cwd),
                timeout=timeout,
                connect_timeout=connect_timeout,
                allowed_tools=None if allowed_tools is None else frozenset(allowed_tools),
            )
            logger.debug(f"MCPSR: Loaded server: '{server_name}'.")

    def remove_server(self, server_name: str) -> None:
        """Remove a server from the available servers."""
        try:
            self.servers.pop(server_name)
            logger.info(f"MCPSR: Removed server: {server_name}")
        except KeyError:
            logger.warning(f"MCPSR: Server '{server_name}' not found. Cannot remove.")

    def get_server(self, server_name: str) -> Optional[MCPServer]:
        """Get the server by name."""
        return self.servers.get(server_name, None)
