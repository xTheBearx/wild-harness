"""The background thread: runs the AI's turn, MCP servers and the browser logic.

The window calls the public methods; answers come back as Qt signals.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import threading
import traceback
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .agent import Agent
from .attach import Part
from .chat import Chat
from .driver import (
    BrowserError,
    Driver,
    PageBusy,
    TabClosed,
    WindowDriver,
)
from .hdl import HdlSettings, has_server, program_version
from .mcp_client import McpTools
from .paste import PasteChat, PasteDriver
from .record import first_sentence, note
from .sites import Site, home
from .tools import Change, ToolError


@dataclass
class Approval:
    id: int
    title: str
    detail: str
    can_always: bool
    change: tuple[Path, str, str] | None  # file, text before, text after


class Backend(QObject):
    said = Signal(str)  # text from the AI
    did = Signal(str, str, bool)  # what a tool did, its result, whether it worked
    failed = Signal(str, bool)  # a problem, and whether reading the reply again may help
    hinted = Signal(str)  # what the harness is waiting for
    asked = Signal(object)  # an Approval
    answered = Signal()  # the open approval is settled
    send_wanted = Signal(bool, str)  # the user must press send, or this button, on the page or not
    working = Signal(bool)
    surveyed = Signal(object, object)  # a Driver, and what is known of its page: Chat.survey
    picking = Signal(str)  # the part being picked, or ""
    copied = Signal(str)  # a message for the user to paste into the website
    copied_wanted = Signal(bool)  # the user must copy the reply, or no longer has to
    site_changed = Signal(object)  # a Site with newly found parts
    servers = Signal(str)
    listed = Signal(object)  # the project's files, for the @ suggestions
    changed = Signal(object)  # the turn is over and changed these files, a list of Change
    unsent = Signal(str, object)  # a request that did not reach the website, and its parts

    def __init__(self) -> None:
        super().__init__()
        self.chat: Chat | None = None
        self.agent: Agent | None = None
        self.mcp: McpTools | None = None
        self.show_outlines = True
        self._ids = itertools.count(1)
        self._always: set[str] = set()
        self._pending: tuple[int, asyncio.Future] | None = None
        self._turn: asyncio.Task | None = None
        self._pick: asyncio.Task | None = None
        self._watch: asyncio.Task | None = None
        self._chats: dict[Driver, Chat] = {}  # one for each browser tab
        self._opening: tuple[asyncio.Task, Driver] | None = None
        self._mcp_task: asyncio.Task | None = None
        self._mcp_stop = asyncio.Event()
        self._lock = asyncio.Lock()
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="harness", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _submit(self, work: Coroutine) -> None:
        asyncio.run_coroutine_threadsafe(self._report(work), self.loop)

    async def _report(self, work: Coroutine) -> None:
        try:
            await work
        except (BrowserError, ToolError) as e:
            self._fail(str(e))
        except PageBusy:
            self._fail("The page is still loading. Try again in a moment.")
        except Exception as e:  # nothing may fail silently in a background thread
            note("error", "".join(traceback.format_tb(e.__traceback__)) + type(e).__name__)
            self._fail(f"Unexpected problem: {type(e).__name__}: {e}")

    def _fail(self, text: str, can_read: bool = False) -> None:
        note("error", first_sentence(text), text)
        self.failed.emit(text, can_read)

    # --- called from the window -------------------------------------------------------

    def set_project(self, project: Path) -> None:
        self._submit(self._set_project(project))

    def reload_servers(self) -> None:
        if self.agent:
            self._submit(self._set_project(self.agent.project))

    def set_site(self, site: Site | None, driver: Driver | None) -> None:
        """Use the chat in one tab. The chats in other tabs stay as they are."""
        self._submit(self._set_site(copy.deepcopy(site), driver))

    def update_site(self, site: Site) -> None:
        """Use changed settings without reopening the page."""
        self._submit(self._update_site(copy.deepcopy(site)))

    def forget(self, driver: Driver) -> None:
        """A tab was closed."""
        self._submit(self._forget(driver))

    def send(self, text: str, parts: list[Part] | None = None) -> None:
        sent = []

        async def work() -> None:
            try:
                await self.agent.turn(text, parts)
            finally:
                sent.append(self.agent.sent)

        async def whole() -> None:
            try:
                await self._start(work)
            finally:
                if not any(sent):
                    self.unsent.emit(text, parts or [])

        self._submit(whole())

    def list_files(self) -> None:
        async def work() -> None:
            if agent := self.agent:
                self.listed.emit(await asyncio.to_thread(agent.files.names))

        self._submit(work())

    def switched(self, changes: list[Change]) -> None:
        """Changes were undone or made again, which the AI is told with the next request."""

        def work() -> None:
            if self.chat:
                self.chat.switched += [c for c in changes if c not in self.chat.switched]

        self.loop.call_soon_threadsafe(work)

    def read_again(self) -> None:
        async def resume() -> None:
            self.chat.accept_current()
            await self.agent.resume()

        self._submit(self._start(resume))

    def new_window_tab(self) -> None:
        async def work() -> None:
            driver = self.chat.driver
            await driver.new_tab()
            self.chat = self._chats[driver] = type(self.chat)(self.chat.site, driver, self)
            self.agent.chat = self.chat
            await self._watch_chat()

        self._submit(self._start(work))

    def use_copied(self, text: str) -> None:
        self.loop.call_soon_threadsafe(lambda: self.chat.take(text))

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(lambda: self._turn and self._turn.cancel())

    def answer(self, approval_id: int, refusal: str | None) -> None:
        self.loop.call_soon_threadsafe(self._settle, approval_id, refusal)

    def always_allow(self, approval: Approval) -> None:
        def work() -> None:
            if self._pending and self._pending[0] == approval.id:
                self._always.add(self._pending_key)
                self._settle(approval.id, None)

        self.loop.call_soon_threadsafe(work)

    def pick(self, part: str) -> None:
        self._submit(self._start_pick(part))

    def cancel_pick(self) -> None:
        self.loop.call_soon_threadsafe(lambda: self._pick and self._pick.cancel())

    def detect_again(self) -> None:
        self._submit(self._survey(redo=True))

    def describe_page(self) -> None:
        self._submit(self._describe_page("asked for by the user"))

    def set_outlines(self, on: bool) -> None:
        self.show_outlines = on

    def close(self) -> None:
        future = asyncio.run_coroutine_threadsafe(self._close(), self.loop)
        try:
            future.result(20)
        except Exception:  # closing must always succeed; there is nobody left to tell
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(5)

    # --- called by the agent and chat, in the background thread -----------------------

    def say(self, text: str) -> None:
        self.said.emit(text)

    def activity(self, text: str, result: str, ok: bool = True) -> None:
        self.did.emit(text, result, ok)

    def error(self, text: str) -> None:
        self._fail(text)

    def hint(self, text: str) -> None:
        note("status", text)
        self.hinted.emit(text)

    def press_send(self, wanted: bool, name: str = "") -> None:
        self.send_wanted.emit(wanted, name)

    def copy(self, text: str) -> None:
        self.copied.emit(text)

    def want_copied(self, wanted: bool) -> None:
        self.copied_wanted.emit(wanted)

    def found(self) -> None:
        self.site_changed.emit(copy.deepcopy(self.chat.site))

    async def approve(
        self, title: str, detail: str = "", always_key: str = "", change: tuple | None = None
    ) -> str | None:
        """Ask the user. Returns None if allowed, else the message for the AI."""
        if always_key and always_key in self._always:
            return None
        approval = Approval(next(self._ids), title, detail, bool(always_key), change)
        future = self.loop.create_future()
        self._pending, self._pending_key = (approval.id, future), always_key
        self.asked.emit(approval)
        note("approval", "asked", f"{title}\n{detail}")
        try:
            refusal = await future
            note("approval", "declined" if refusal else "allowed", refusal or "")
            return refusal
        finally:
            self._pending = None
            self.answered.emit()

    def _settle(self, approval_id: int, refusal: str | None) -> None:
        # The id makes sure a late click never answers a newer question.
        if self._pending and self._pending[0] == approval_id and not self._pending[1].done():
            self._pending[1].set_result(refusal)

    # --- work in the background thread ------------------------------------------------

    async def _set_project(self, project: Path) -> None:
        async with self._lock:
            await self._stop_servers()
            hdl, version, server = await asyncio.to_thread(self._find_hcomp)
            ready = self.loop.create_future()
            self._mcp_stop = asyncio.Event()
            self._mcp_task = asyncio.create_task(
                self._serve(project, self._mcp_stop, ready, server)
            )
            self.servers.emit("MCP: connecting")
            self.mcp = await ready
            count = self.mcp.connected
            linked = ", hcomp linked" if hdl else ""
            self.servers.emit(f"MCP: {count} server{'' if count == 1 else 's'}{linked}")
            note("start", f"project opened, {count} MCP servers with {len(self.mcp.tools)} tools, "
                 f"{version or 'no hcomp'}")  # fmt: skip
            self._always.clear()
            self.agent = Agent(self.chat, self.mcp, project, self, hdl)

    def _find_hcomp(self) -> tuple[HdlSettings | None, str, str]:
        """The settings if there is a program to use, its version, and its path if it is also an
        MCP server."""
        settings = HdlSettings.load()
        if not settings.hcomp:
            return None, "", ""
        try:
            version = program_version(settings.hcomp)
        except ValueError as e:
            self.error(f"VHDL and Verilog are not checked: {e} See HDL tools in Settings.")
            return None, "", ""
        return settings, version, settings.hcomp if has_server(settings.hcomp) else ""

    async def _serve(
        self, project: Path, stop: asyncio.Event, ready: asyncio.Future, hcomp: str
    ) -> None:
        # MCP connections must be opened and closed by the same task.
        async with McpTools(home() / "mcp.json", project, self, hcomp) as mcp:
            ready.set_result(mcp)
            await stop.wait()

    async def _stop_servers(self) -> None:
        if self._mcp_task:
            self._mcp_stop.set()
            await asyncio.wait({self._mcp_task}, timeout=10)
            self._mcp_task = self.mcp = None

    async def _set_site(self, site: Site | None, driver: Driver | None) -> None:
        if self._opening:
            await self._cancel(self._opening[0])  # it may be waiting for the user
        async with self._lock:
            await self._cancel(self._watch)
            self.chat = None
            if site is None or driver is None:
                return
            if driver not in self._chats:
                if site.open_in == "extension":
                    self.hint("Press Allow in your browser to connect")
                self._opening = (asyncio.current_task(), driver)
                try:
                    await driver.start()
                finally:
                    self._opening = None
                kind = PasteChat if isinstance(driver, PasteDriver) else Chat
                self._chats[driver] = kind(site, driver, self)
            self.chat = self._chats[driver]
            self.chat.site = site  # another tab may have learned more about it
            self.chat.note(f"now in use, open in {site.open_in}")
            await self._watch_chat()

    async def _forget(self, driver: Driver) -> None:
        if self._opening and self._opening[1] is driver:
            await self._cancel(self._opening[0])
        async with self._lock:
            if chat := self._chats.pop(driver, None):
                if chat is self.chat:
                    await self._cancel(self._watch)
                    self.chat = None
                await driver.close()

    async def _watch_chat(self) -> None:
        await self._cancel(self._watch)
        self._watch = asyncio.create_task(self._watching(self.chat))

    async def _update_site(self, site: Site) -> None:
        async with self._lock:
            if self.chat and self.chat.site.name == site.name:
                self.chat.site = site
                if isinstance(self.chat.driver, WindowDriver):
                    self.chat.driver.site = site

    async def _watching(self, chat: Chat) -> None:
        """Keep the "found" lights and outlines up to date."""
        while True:
            try:
                await self._survey(chat=chat)
                if not self._turn and (reply := await chat.later()):
                    self._submit(self._start(lambda reply=reply: self.agent.resume(reply)))
            except PageBusy:
                pass
            except TabClosed:
                return
            except BrowserError as e:
                self._fail(str(e))
                self.surveyed.emit(chat.driver, {"closed": True})
                return
            await asyncio.sleep(1)

    async def _survey(self, redo: bool = False, chat: Chat | None = None) -> None:
        chat = chat or self.chat
        if not chat or self._pick:
            return
        report = await chat.survey(redo)
        if report["changed"]:
            self.site_changed.emit(copy.deepcopy(chat.site))
        await chat.outline(self.show_outlines)
        self.surveyed.emit(chat.driver, report)

    async def _start(self, work) -> None:
        if self._turn:
            return
        self._turn = asyncio.current_task()
        self.working.emit(True)
        problem = ""
        try:
            async with self._lock:  # a change of tab, site or project comes first
                pass
            if not self.agent or not self.chat:
                raise BrowserError("The website is not ready yet.")
            self.agent.chat = self.chat
            await work()
        except asyncio.CancelledError:
            problem = "after Stop"
            self._fail("Stopped.", True)
        except BrowserError as e:
            problem = "after the problem"
            self._fail(str(e), True)
        except ToolError:
            problem = "after the problem"
            raise
        finally:
            self._turn = None
            note("turn", "over")
            if problem:
                self._submit(self._describe_page(problem))
            if self.agent and (changes := self.agent.files.take_changes()):
                self.changed.emit(changes)
            self.working.emit(False)

    async def _describe_page(self, why: str) -> None:
        """Put in the debug log how the page is built."""
        if not (chat := self.chat):
            return
        try:
            text = await asyncio.wait_for(chat.sketch(), 8)
        except (BrowserError, PageBusy, TimeoutError) as e:
            text = f"not possible: {type(e).__name__}"
        note("page", f"{chat.site.name}, {why}: {text}")

    async def _start_pick(self, part: str) -> None:
        if self._pick or not self.chat:
            return
        self._pick = asyncio.current_task()
        self.picking.emit(part)
        try:
            await self.chat.driver.show()
            if await self.chat.pick(part):
                self.chat.note(f"the user picked {part}: {getattr(self.chat.site, part)}")
                self.site_changed.emit(copy.deepcopy(self.chat.site))
        except asyncio.CancelledError:
            pass
        finally:
            self._pick = None
            self.picking.emit("")

    async def _cancel(self, task: asyncio.Task | None) -> None:
        if task and not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=5)

    async def _close(self) -> None:
        for task in (self._turn, self._pick):
            await self._cancel(task)
        await self._set_site(None, None)
        await asyncio.gather(*(self._forget(d) for d in list(self._chats)))
        await self._stop_servers()
