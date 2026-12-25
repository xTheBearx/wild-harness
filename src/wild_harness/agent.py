"""The loop: send a message, run the tools the reply asks for, send the results back."""

from __future__ import annotations

import platform
from pathlib import Path

from .mcp_client import McpTools
from .protocol import INSTRUCTIONS, Call, is_sample, parse_reply, prose
from .tools import ProjectTools, Tool, ToolError, check_args

MAX_STEPS = 25


def describe(call: Call) -> str:
    """One line saying what a call did, for the activity list."""
    a = {k: " ".join(str(v).split())[:80] for k, v in call.args.items()}
    return {
        "list_files": f"List {a.get('path', 'project files')}",
        "read_file": f"Read {a.get('path')}",
        "search_files": f'Search for "{a.get("text")}"',
        "edit_file": f"Change {a.get('path')}",
        "write_file": f"Write {a.get('path')}",
        "run_command": f"Run {a.get('command')}",
    }.get(call.name, f"Use {call.name[:80]}")


def shorten(text: str, limit: int, tail: int) -> str:
    """Cut a long result, keeping this much of its end: a command's errors come last."""
    over = len(text) - limit
    if over <= 0:
        return text
    if tail:
        return f"{text[: limit - tail]}\n[cut: {over} characters]\n{text[-tail:]}"
    return f"{text[:limit]}\n[cut: {over} more characters. Ask for a smaller part.]"


class Agent:
    def __init__(self, chat, mcp: McpTools, project: Path, ui) -> None:
        self.chat = chat  # anything with send(text) and wait_reply()
        self.mcp = mcp
        self.ui = ui
        self.project = project
        self.tools = {t.name: t for t in ProjectTools(project, ui).all()}
        if mcp.tools:
            extra = Tool(
                "describe_tool", "Show the arguments of an MCP tool. Use it before calling one.",
                {"name": "full MCP tool name"}, self._describe,
            )  # fmt: skip
            more = Tool("list_mcp_tools", "List all MCP tools.", {}, self._list_mcp)
            self.tools |= {extra.name: extra, more.name: more}

    async def _describe(self, name: str) -> str:
        return self.mcp.describe(name)

    def _mcp_lines(self) -> list[str]:
        lines = []
        for name, (_, tool) in self.mcp.tools.items():
            summary = " ".join((tool.description or "").split())[:120]
            lines.append(f"- {name}: {summary}")
        return lines

    async def _list_mcp(self) -> str:
        return "\n".join(self._mcp_lines())

    def _tool_list(self, limit: int) -> str:
        lines = []
        for t in self.tools.values():
            params = "; ".join(
                f"{p.rstrip('?')} ({'optional, ' if p.endswith('?') else ''}{d})"
                for p, d in t.params.items()
            )
            lines.append(f"- {t.name}: {t.description} Arguments: {params or 'none'}")
        used, hidden = sum(map(len, lines)), 0
        for line in self._mcp_lines():
            used += len(line) + 1
            if used > limit:
                hidden += 1
            else:
                lines.append(line)
        if hidden:
            lines.append(f"- {hidden} more MCP tools; call list_mcp_tools to see them.")
        return "\n".join(lines)

    async def turn(self, request: str) -> None:
        limit = self.chat.site.max_chars
        message = request
        if not self.chat.introduced:
            message = INSTRUCTIONS.format(
                system=platform.system(),
                tools=self._tool_list(limit // 3), request=request,
            )  # fmt: skip
        if len(message) > limit:
            raise ToolError(
                f"That message is too long for this site ({len(message)} of {limit} characters). "
                "Put the text in a file and ask the AI to read it."
            )
        await self.chat.send(message)
        self.chat.introduced = True
        await self.resume()

    async def resume(self) -> None:
        """Read the reply now on the page and carry on from it."""
        step = 0
        while True:
            reply = await self.chat.wait_reply()
            calls = parse_reply(reply.text, reply.blocks)
            if shown := prose(reply.text):
                self.ui.say(shown)
            if not calls:
                return
            step += 1
            if step % MAX_STEPS == 0 and await self.ui.approve(
                f"The AI has used tools {step} times in a row. Keep going?"
            ):
                return
            await self.chat.send(await self._run_all(calls))

    async def _run_all(self, calls: list[Call]) -> str:
        budget = self.chat.site.max_chars - 300
        calls, dropped = calls[:10], calls[10:]
        share = budget // len(calls) - 100
        parts = []
        for number, call in enumerate(calls, 1):
            result = await self._run(call)
            result = shorten(result, share, share * 2 // 3 if call.name == "run_command" else 0)
            parts.append(f"Result {number}, {call.name[:60]}:\n{result}")
        if dropped:
            parts.append(f"{len(dropped)} further calls were not run: at most 10 per reply.")
        parts.append(
            "If the request is now done, say so in a sentence without a tool call. "
            "If not, carry on."
        )
        return "\n\n".join(parts)

    async def _run(self, call: Call) -> str:
        try:
            if call.error:
                raise ToolError(call.error)
            if is_sample(call):
                raise ToolError(
                    "That was the sample from the instructions, so it was not run. Write a call "
                    "for the user's request, with its real file name and text."
                )
            if call.name in self.mcp.tools:
                result = await self.mcp.call(call.name, call.args)
                self.ui.activity(describe(call), result)
                return result
            tool = self.tools.get(call.name)
            if not tool:
                raise ToolError(f"No tool named {call.name}. Tools: {', '.join(self.tools)}")
            check_args(tool, call.args)
            result = await tool.run(**call.args)
            self.ui.activity(describe(call), result)
            return result
        except (ToolError, OSError) as e:
            self.ui.activity(describe(call), str(e), ok=False)
            return f"Error: {e}"
