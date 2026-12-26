"""Connects to the MCP servers listed in mcp.json and offers their tools to the AI."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import AsyncExitStack
from pathlib import Path

import httpx2
from mcp import Client, StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from .sites import home
from .tools import ToolError

CONNECT_TIMEOUT = 60
CALL_TIMEOUT = 300


def _expand(value: str) -> str:
    """Replace ${NAME} with an environment variable, so secrets can stay out of the file."""

    def lookup(match: re.Match) -> str:
        if match[1] not in os.environ:
            raise ValueError(f"environment variable {match[1]} is not set")
        return os.environ[match[1]]

    return re.sub(r"\$\{(\w+)\}", lookup, value)


class McpTools:
    def __init__(self, config: Path, project: Path, ui, hcomp: str = "") -> None:
        self.config = config
        self.hcomp = hcomp  # the program of hdl-compile, if it has a server
        self.project = project
        self.ui = ui
        self.tools: dict[str, tuple[Client, object]] = {}
        self.connected = 0
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> McpTools:
        servers = {}
        if self.config.exists():
            try:
                servers = json.loads(self.config.read_text(encoding="utf-8")).get("mcpServers", {})
            except (json.JSONDecodeError, AttributeError) as e:
                self.ui.error(f"{self.config} is not a valid MCP config: {e}")
        if self.hcomp and "hcomp" not in servers:
            servers = servers | {"hcomp": {"command": self.hcomp, "args": ["mcp"]}}
        for name, spec in servers.items():
            try:
                await self._connect(name, spec)
            except Exception as e:  # one broken server must not stop the others
                while isinstance(e, ExceptionGroup):
                    e = e.exceptions[0]
                self.ui.error(f"MCP server {name} is unavailable: {type(e).__name__}: {e}")
        if self.hcomp:  # check_hdl does the same, stays in the project, and need not ask
            self.tools.pop("mcp:hcomp:analyze", None)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    async def _connect(self, name: str, spec: dict) -> None:
        async with AsyncExitStack() as stack:
            if "url" in spec:
                headers = {k: _expand(v) for k, v in spec.get("headers", {}).items()}
                http = await stack.enter_async_context(
                    httpx2.AsyncClient(headers=headers, timeout=CALL_TIMEOUT)
                )
                transport = streamable_http_client(_expand(spec["url"]), http_client=http)
            else:
                logs = home() / "logs"
                logs.mkdir(parents=True, exist_ok=True)
                log_name = re.sub(r"[^\w-]", "_", name)
                log = stack.enter_context(open(logs / f"mcp-{log_name}.log", "w", encoding="utf-8"))
                params = StdioServerParameters(
                    command=_expand(spec["command"]),
                    args=[_expand(a) for a in spec.get("args", [])],
                    env={k: _expand(v) for k, v in spec.get("env", {}).items()} or None,
                    cwd=spec.get("cwd", str(self.project)),
                )
                transport = stdio_client(params, errlog=log)
            found = {}
            async with asyncio.timeout(CONNECT_TIMEOUT):
                client = await stack.enter_async_context(
                    Client(transport, read_timeout_seconds=CALL_TIMEOUT)
                )
                cursor = None
                while True:
                    page = await client.list_tools(cursor=cursor)
                    for tool in page.tools:
                        found[f"mcp:{name}:{tool.name}"] = (client, tool)
                    cursor = page.next_cursor
                    if not cursor:
                        break
            self.tools |= found
            self._stack.push_async_exit(stack.pop_all())
        self.connected += 1

    def describe(self, name: str) -> str:
        if name not in self.tools:
            raise ToolError(f"No MCP tool named {name}.")
        tool = self.tools[name][1]
        return f"{name}\n{tool.description or ''}\nArguments: {json.dumps(tool.input_schema)}"

    async def call(self, name: str, args: dict) -> str:
        client, tool = self.tools[name]
        detail = json.dumps(args, indent=2, ensure_ascii=False)
        refusal = await self.ui.approve(f"Call {name}?", detail, name)
        if refusal:
            raise ToolError(refusal)
        # Raw @@sections arrive as text; give the server the type its schema asks for.
        for key, prop in tool.input_schema.get("properties", {}).items():
            wanted = prop.get("type") if isinstance(prop, dict) else None
            if isinstance(args.get(key), str) and wanted not in (None, "string"):
                try:
                    args[key] = json.loads(args[key])
                except json.JSONDecodeError:
                    pass
        try:
            result = await client.call_tool(tool.name, args)
        except Exception as e:
            raise ToolError(f"{name} failed: {type(e).__name__}: {e}") from e
        parts = [
            c.text if c.type == "text" else f"[{c.type} content, not shown]" for c in result.content
        ]
        text = "\n".join(parts) or json.dumps(result.structured_content) or "(no output)"
        if result.is_error:
            raise ToolError(text)
        return text
