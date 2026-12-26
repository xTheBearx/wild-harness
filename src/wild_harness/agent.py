"""The loop: send a message, run the tools the reply asks for, send the results back."""

from __future__ import annotations

import asyncio
import itertools
import platform
import re
from pathlib import Path

from .attach import Part, mentioned
from .chat import Reply
from .hdl import Hdl, HdlSettings, Look
from .mcp_client import McpTools
from .protocol import (
    ATTACHED,
    CLOSING,
    GO_ON,
    IN_PANEL,
    INSTRUCTIONS,
    NOT_SHOWN,
    Call,
    is_sample,
    parse_reply,
    promises,
    prose,
    unread,
)
from .record import first_sentence, note
from .tools import ProjectTools, Tool, ToolError, check_args, is_secret, numbered, pick_lines

MAX_STEPS = 25
KEPT = 10  # long results the AI can still look into
NOTE = 330  # room for what is said about a cut result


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
        "read_output": f'Search earlier output for "{a["text"]}"'
        if a.get("text")
        else "Read more of the output",
        "check_hdl": f"Check {a.get('files', 'all VHDL and Verilog files')}",
        "run_test": f"Simulate {a.get('top')}",
    }.get(call.name, f"Use {call.name[:80]}")


def shares(sizes: list[int], room: int) -> list[int]:
    """Divide the room so that long items get what short ones leave over."""
    out, left = [0] * len(sizes), max(room, 0)
    for rank, i in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        out[i] = min(sizes[i], left // (len(sizes) - rank))
        left -= out[i]
    return out


def shorten(text: str, limit: int, kept: int = 0) -> str:
    """Cut a long result. One kept under a number also shows its end, where errors come."""
    over = len(text) - limit
    if over <= 0:
        return text
    if not kept:
        return f"{text[:limit]}\n[cut: {over} more characters. Ask for a smaller part.]"
    tail = limit * 2 // 3
    head, cut = text[: limit - tail], text[limit - tail : len(text) - tail]
    first = head.count("\n") + 1
    bad = [str(n) for n, line in enumerate(cut.split("\n"), first)
           if re.search(r"\b(error|fatal|failed)\b", line, re.IGNORECASE)]  # fmt: skip
    note = f"cut: lines {first}-{first + cut.count(chr(10))}"
    if bad:
        note += f", with errors in line {', '.join(bad[:5])}{'...' if len(bad) > 5 else ''}"
    return (
        f"{head}\n[{note}. To see them, use the tool read_output with "
        f'{{"id": {kept}, "start": {bad[0] if bad else first}, "count": 60}}, or search them with '
        f'{{"id": {kept}, "text": "error"}}]\n{text[len(text) - tail :]}'
    )


class Agent:
    def __init__(
        self, chat, mcp: McpTools, project: Path, ui, hdl: HdlSettings | None = None
    ) -> None:
        self.chat = chat  # anything with send(text) and wait_reply()
        self.mcp = mcp
        self.ui = ui
        self.project = project
        self.files = ProjectTools(project, ui)
        self.tools = {t.name: t for t in self.files.all()}
        self.tools["read_output"] = Tool(
            "read_output", "See or search a result that was cut.",
            {"id": "its number", "start?": "first line", "count?": "number of lines",
             "text?": "text to find", "context?": "lines around each"},
            self._read_output, listed=False,
        )  # fmt: skip
        self.sent = False  # whether the request being worked on has reached the website
        self._outputs: dict[int, str] = {}
        self._numbers = itertools.count(1)
        self._showing: dict[str, str] = {}
        self.hdl = Hdl(hdl, self.files, ui, self._keep) if hdl else None
        if self.hdl:
            self.tools |= {t.name: t for t in self.hdl.tools()}
        if mcp.tools:
            extra = Tool(
                "describe_tool", "Show the arguments of an MCP tool. Use it before calling one.",
                {"name": "full MCP tool name"}, self._describe,
            )  # fmt: skip
            more = Tool("list_mcp_tools", "List all MCP tools.", {}, self._list_mcp)
            self.tools |= {extra.name: extra, more.name: more}

    def _keep(self, text: str) -> int:
        """Put a long result away for read_output. Returns its number."""
        number = next(self._numbers)
        self._outputs[number] = text
        self._outputs.pop(number - KEPT, None)
        return number

    async def _describe(self, name: str) -> str:
        return self.mcp.describe(name)

    def _mcp_lines(self) -> list[str]:
        lines = []
        for name, (_, tool) in self.mcp.tools.items():
            summary = " ".join((tool.description or "").split())[:120]
            lines.append(f"- {name}: {summary}")
        return lines

    async def _read_output(
        self, id: int, start: int = 1, count: int = 0, text: str = "", context: int = 2
    ) -> str:
        if id not in self._outputs:
            raise ToolError(f"Output {id} is no longer kept. Run the command again.")
        lines = self._outputs[id].split("\n")
        if text:
            found, hits = pick_lines(lines, lambda s: text.casefold() in s.casefold(), context)
            return f"{hits} matches in {len(lines)} lines:\n{found}" if hits else "No matches."
        first = max(start, 1)
        part = lines[first - 1 : first - 1 + count] if count > 0 else lines[first - 1 :]
        return numbered(f"output {id}", first, part, len(lines))

    async def _list_mcp(self) -> str:
        return "\n".join(self._mcp_lines())

    def _tool_list(self, limit: int) -> str:
        lines = []
        for t in self.tools.values():
            if not t.listed:
                continue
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

    async def _attached(self, request: str, parts: list[Part], room: int) -> str:
        """The files and lines that go with a request, as far as there is room for them."""
        self._showing = {}
        asked, named = mentioned(request, await asyncio.to_thread(self.files.names))
        chosen = [(p, True) for p in parts] + [(Part(self.project / n), True) for n in asked]
        chosen += [(Part(self.project / n), False) for n in named]
        items, whole = [], set()
        for part, wanted in chosen:
            path = part.path.resolve()
            if path in whole:
                continue
            inside = path.is_relative_to(self.files.root)
            if not wanted and not (inside and not is_secret(path.relative_to(self.files.root))):
                continue  # only a name in the text, so nobody asked to send it
            try:
                name, lines = await self.files.content(str(path))
            except (ToolError, OSError) as e:
                if wanted:
                    raise ToolError(f"Nothing was sent. {e}") from e
                continue
            if not part.start:
                whole.add(path)
            first, some = part.find_in(lines)
            text = "\n".join(some)
            if not wanted and self.chat.shown.get(name) == text:
                continue  # the AI has seen it like this
            items.append((name, first, some, len(lines), wanted, text))
        room -= 100 * len(items)
        out = []
        for item, share in zip(items, shares([len(i[5]) for i in items], room), strict=True):
            name, first, some, total, wanted, text = item
            if len(text) > share:
                if not wanted:
                    continue  # the AI can read the part it needs
                kept = text[: share + 1].rpartition("\n")[0]
                some = kept.split("\n") if kept else []
            if some or not total:
                out.append(numbered(name, first, some, total))
                last = first + len(some) - 1
                part = "" if len(some) == total else f", lines {first}-{last} of {total}"
                self.ui.activity(f"Attached {name}{part}", f"{len(some)} lines")
            if len(text) > share:
                out.append(f"The rest of {name} did not fit. Read what you need of it.")
            elif len(some) == total:
                self._showing[name] = text
        return "\n\n".join(out)

    def _notes(self) -> list[str]:
        """What the user did to the AI's changes since the last request."""
        news = [c for c in self.chat.switched if c.undone != c.told]
        undone = ", ".join(c.name for c in news if c.undone)
        back = ", ".join(c.name for c in news if not c.undone)
        out = []
        if undone:
            out.append(f"Note: I undid your changes to {undone}, so they are as they were before.")
        if back:
            out.append(f"Note: I put your changes to {back} back.")
        return out

    async def turn(self, request: str, parts: list[Part] | None = None) -> None:
        self.sent = False
        limit = self.chat.site.max_chars
        message = "\n\n".join([*self._notes(), request])
        if not self.chat.introduced:
            message = INSTRUCTIONS.format(
                system=platform.system(),
                tools=self._tool_list(limit // 3), request=message,
            )  # fmt: skip
        if len(message) > limit:
            raise ToolError(
                f"That message is too long for this site ({len(message)} of {limit} characters). "
                "Put the text in a file and ask the AI to read it."
            )
        if attached := await self._attached(request, parts or [], limit - len(message) - 100):
            message += f"\n\n{ATTACHED}\n\n{attached}"
        await self.chat.send(message)
        self.sent = self.chat.introduced = True
        self.chat.shown |= self._showing
        for change in self.chat.switched:
            change.told = change.undone
        self.chat.switched.clear()
        await self.resume()

    async def resume(self, reply: Reply | None = None) -> None:
        """Carry on from this reply, or from the one that is on the page or on its way."""
        step, asked = 0, False
        may_ask = not reply  # an answer the user got on the page is taken as it is
        while True:
            reply = reply or await self.chat.wait_reply()
            calls = parse_reply(reply.text, reply.blocks)
            asked_for = ", ".join(c.name[:60] + " (unreadable)" * bool(c.error) for c in calls)
            note("turn", f"step {step + 1}: the reply asks for {asked_for or 'no tool'}")
            if reply.other:
                found = "Found another answer on the page"
                if calls:  # the results have to go to the AI that asked for them
                    found += ". If the page offers to continue with that answer, press that now"
                self.ui.activity(found, reply.text)
            if shown := prose(reply.text):
                self.ui.say(shown)
            what, message = ("", "") if calls else self._stuck(reply, shown)
            if message:
                note("turn", f"the AI {what}")
            if message and may_ask:
                self.ui.activity(f"It {what}, so it is asked to do it now", message)
                may_ask, asked, reply = False, True, None
                await self.chat.send(message)
                continue
            if not calls:
                await self.chat.rest()
                if asked and message:
                    raise ToolError(self._gave_up(message, shown))
                return
            may_ask, asked, reply = True, False, None
            step += 1
            if step % MAX_STEPS == 0 and await self.ui.approve(
                f"The AI has used tools {step} times in a row. Keep going?"
            ):
                return
            await self.chat.send(await self._run_all(calls))

    @staticmethod
    def _stuck(reply: Reply, shown: str) -> tuple[str, str]:
        """What is wrong with a reply without a tool call that seems to need one, and what to
        tell the AI. Both are empty if nothing is."""
        if reply.panel:
            return "put its answer in a side panel of the website", IN_PANEL
        if any(map(unread, (reply.text, *reply.blocks))):
            return "wrote text that the website does not show in full", NOT_SHOWN
        if not shown:
            return "gave an empty answer", GO_ON
        if promises(shown):
            return "only said what it will do", GO_ON
        return "", ""

    @staticmethod
    def _gave_up(message: str, shown: str) -> str:
        if message == IN_PANEL:
            return (
                "The AI keeps writing in a side panel of the website, and nothing there reaches "
                "your project. Turn that feature off on the website (it may be called canvas or "
                "artifacts), or try again in a new chat."
            )
        if message == NOT_SHOWN:
            return "The website does not show all of the AI's text. Ask for smaller changes."
        what = "says what it will do, but does not do it" if shown else "answers nothing"
        return (
            f"The AI {what}, even when asked again. Try again in a new chat, or choose a stronger "
            "model on the website."
        )

    async def _run_all(self, calls: list[Call]) -> str:
        calls, dropped = calls[:10], calls[10:]
        before = await self._look_before(calls)
        self.files.saved.clear()
        results = [await self._run(call) for call in calls]
        checked = await self._check_saved(before)
        *room, for_check = shares(
            [len(r) for r in (*results, checked)],
            self.chat.site.max_chars - 300 - (100 + NOTE) * (len(calls) + bool(checked)),
        )
        parts = []
        for number, (call, result, share) in enumerate(zip(calls, results, room, strict=True), 1):
            kept = 0
            if len(result) > share and (call.name == "run_command" or call.name in self.mcp.tools):
                kept = self._keep(result)
            parts.append(f"Result {number}, {call.name[:60]}:\n{shorten(result, share, kept)}")
        if checked:
            parts.append(f"Compile check of what you changed:\n{shorten(checked, for_check)}")
        if dropped:
            parts.append(f"{len(dropped)} further calls were not run: at most 10 per reply.")
        parts.append(CLOSING)
        return "\n\n".join(parts)

    async def _look_before(self, calls: list[Call]) -> Look | None:
        """What is wrong with the HDL files that these calls are about to change, to tell new
        errors in other files from old ones."""
        if not (self.hdl and self.hdl.settings.check_edits):
            return None
        names = []
        for call in calls:
            path = call.args.get("path")
            if call.name in ("edit_file", "write_file") and isinstance(path, str):
                try:
                    names.append(self.files._resolve(path)[1].as_posix())
                except (ToolError, OSError):
                    pass  # the call will say so
        names = [n for n in dict.fromkeys(names) if self.hdl.is_hdl(n)]
        try:
            return await self.hdl.look(names) if names else None
        except (ToolError, OSError):
            return None

    async def _check_saved(self, before: Look | None) -> str:
        """Compile the HDL files that were just changed. Empty if there are none."""
        if not (self.hdl and self.hdl.settings.check_edits):
            return ""
        names = [n for n in dict.fromkeys(self.files.saved) if self.hdl.is_hdl(n)]
        if not names:
            return ""
        what = f"Check {', '.join(names)}"
        try:
            text, errors = self.hdl.report(names, await self.hdl.look(names, before), before)
        except (ToolError, OSError) as e:
            note("tool", f"changed files not checked: {first_sentence(str(e))}")
            self.ui.activity(what, str(e), ok=False)
            return f"It could not be done. {e}"
        note("tool", f"changed files checked: {errors} errors", text)
        self.ui.activity(
            what if errors else f"{what}: {text.partition('.')[0]}", text, ok=not errors
        )
        return text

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
                note("tool", f"MCP {call.name}: {len(result)} characters")
                self.ui.activity(describe(call), result)
                return result
            tool = self.tools.get(call.name)
            if not tool:
                raise ToolError(f"No tool named {call.name}. Tools: {', '.join(self.tools)}")
            check_args(tool, call.args)
            result = await tool.run(**call.args)
            note("tool", f"{call.name}: {len(result)} characters", f"{call.args}")
            passed = call.name != "run_test" or result.startswith("PASSED")
            done = ": passed" if call.name == "run_test" and passed else ""
            self.ui.activity(describe(call) + done, result, ok=passed)
            return result
        except (ToolError, OSError) as e:
            self._note_failure(call, e)
            self.ui.activity(describe(call), str(e), ok=False)
            return f"Error: {e}"

    def _note_failure(self, call: Call, e: Exception) -> None:
        if call.name in self.mcp.tools or not isinstance(e, ToolError):
            why = type(e).__name__  # not the program's own words
        else:
            why = first_sentence(str(e))
            for key, value in call.args.items():
                if isinstance(value, str) and value.strip():
                    why = why.replace(value, f"<{key}>")
        note("tool", f"{call.name[:60]} failed: {why}", f"{e}\n{call.args}")
