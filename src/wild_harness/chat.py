"""Talks to the AI on a chat page: sends a message, waits for the reply, finds the parts."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .driver import BrowserError, Driver, PageBusy
from .protocol import incomplete
from .sites import Site

LABELS = {"input": "Message box", "send": "Send button", "reply": "Reply text"}


@dataclass
class Reply:
    text: str
    blocks: list[str]


class Chat:
    def __init__(self, site: Site, driver: Driver, ui) -> None:
        self.site = site
        self.driver = driver
        self.ui = ui
        self._baseline: tuple[int, str] = (0, "")
        self._waiting = False  # a message was sent and its reply not yet read
        self._last_send = 0.0
        self._message = ""
        self.introduced = False  # the AI has been given its instructions in this chat

    @property
    def _selectors(self) -> dict:
        s = self.site
        return {k: getattr(s, k) for k in ("input", "send", "reply", "busy", "blocked")}

    async def _call(self, function: str, *args) -> object:
        return await self.driver.call(self.site.frame, function, *args)

    async def _on_site(self) -> bool:
        return urlsplit(await self.driver.url()).hostname in self.site.hosts

    async def _state(self) -> dict | None:
        """What the page shows now, or None while it is loading or on another site."""
        try:
            return await self._call("state", self._selectors) if await self._on_site() else None
        except PageBusy:
            return None

    # --- finding the parts ------------------------------------------------------------

    async def survey(self, redo: bool = False) -> dict:
        """Look for parts not known yet (all parts if redo) and report on each of them."""
        host = urlsplit(await self.driver.url()).hostname or ""
        report = {"host": host, "on_site": host in self.site.hosts, "changed": False}
        report |= {part: "missing" for part in LABELS}
        if not report["on_site"]:
            return report
        try:
            if redo or not (self.site.input and self.site.reply and self.site.send):
                report["changed"] = await self._detect(redo)
            state = await self._call("state", self._selectors)
        except PageBusy:
            return report | {"loading": True}
        for part in ("input", "send"):
            if getattr(self.site, part):
                report[part] = "found" if state[part] else "hidden"
        if self.site.reply:
            report["reply"] = "found" if state["count"] else "waiting"
        return report

    async def _detect(self, redo: bool) -> bool:
        frames = (
            [self.site.frame] if self.site.input and not redo else ["", *await self.driver.frames()]
        )
        for frame in frames:
            try:
                found = await self.driver.call(frame, "detect")
            except (PageBusy, BrowserError):
                continue
            if not found["input"] and not self.site.input:
                continue
            new = {p: s for p, s in found.items() if s and (redo or not getattr(self.site, p))}
            if not new:
                continue
            if "input" in new:
                self.site.frame = frame
            for part, selector in new.items():
                setattr(self.site, part, selector)
            return True
        return False

    async def outline(self, on: bool) -> None:
        marks = {LABELS[p]: getattr(self.site, p) for p in LABELS} if on else {}
        try:
            if await self._on_site():
                await self._call("marks", marks)
        except PageBusy:
            pass

    async def pick(self, part: str) -> bool:
        """Let the user click a part of the page. Returns False if they cancelled."""
        frame, selector = await self._click(part)
        if selector == "cancelled":
            return False
        if part == "reply":
            self.ui.hint("Now click your own latest message, so the two can be told apart")
            frame, selector = await self._click("user")
            if selector == "cancelled":
                return False
        if not selector:
            raise BrowserError(
                "The AI's replies and your messages look the same to the harness here. Send one "
                "more message by hand and pick again, or enter a selector in Settings."
            )
        host = urlsplit(await self.driver.url()).hostname
        if host and host not in self.site.hosts:
            self.site.hosts.append(host)  # the user has just shown that the chat is here
        self.site.frame = frame
        setattr(self.site, part, selector)
        return True

    async def _click(self, kind: str) -> tuple[str, str]:
        frames: list[str] = []
        try:
            while True:
                for frame in ["", *await self.driver.frames()]:
                    try:
                        if frame not in frames:
                            await self.driver.call(frame, "pickStart", kind)
                            frames.append(frame)
                        result = await self.driver.call(frame, "pickResult")
                    except PageBusy:
                        frames = [f for f in frames if f != frame]
                        continue
                    if result is not None:
                        return frame, result
                await asyncio.sleep(0.15)
        finally:
            for frame in frames:
                try:
                    await self.driver.call(frame, "pickStop")
                except (PageBusy, BrowserError):
                    pass

    # --- talking ----------------------------------------------------------------------

    async def ready(self) -> dict:
        """Wait for the message box, giving the user all the time they need to sign in."""
        started, told = time.monotonic(), False
        while True:
            state = await self._state()
            if state and state["input"]:
                return state
            if not told and time.monotonic() - started > 4:
                told = True
                self.ui.hint("Waiting for the message box. Sign in on the Browser tab if needed")
            await asyncio.sleep(0.4)

    async def send(self, text: str) -> None:
        state = await self.ready()
        if self._waiting:
            # The last reply was interrupted; let it settle so it isn't taken for the next one.
            state = await self._settle(state)
        delay = self._last_send + self.site.min_delay - time.monotonic()
        if self.site.submit == "auto" and delay > 0:
            await asyncio.sleep(delay)
        self._baseline = (state["count"], state["text"])
        try:
            if not await self._call("fill", self._selectors, text, self.site.hosts):
                raise PageBusy
            await asyncio.sleep(0.15)
            typed = await self._call("typed", self._selectors)
        except PageBusy:
            raise BrowserError("The page changed while the message was typed. Try again.") from None
        if "".join(typed.split()) != "".join(text.split()):
            raise BrowserError(
                f"The site did not accept the whole message ({len(typed)} of {len(text)} "
                "characters). Lower the longest message in Settings."
            )
        self._waiting, self._message = True, text
        if self.site.submit == "manual":
            self.ui.press_send(True)
            await self.driver.show()
        else:
            await self._press_send()
        self._last_send = time.monotonic()

    async def _press_send(self) -> None:
        for attempt in range(50):  # many sites show or enable the button only after typing
            try:
                if (not self.site.send and attempt < 10) or attempt == 15:
                    await self._find_send()
                    if not self.site.send:
                        await asyncio.sleep(0.2)
                        continue
                if await self._call("send", self._selectors, self.site.hosts):
                    return
            except PageBusy:
                pass
            await asyncio.sleep(0.2)
        raise BrowserError("The send button could not be pressed. Pick it again on the page.")

    async def _find_send(self) -> None:
        found = (await self._call("detect"))["send"]
        if found and found != self.site.send:
            self.site.send = found
            self.ui.found()

    async def _settle(self, state: dict) -> dict:
        since = time.monotonic()
        while time.monotonic() - since < self.site.stable_seconds:
            await asyncio.sleep(0.3)
            now = await self._state() or state
            if (now["count"], now["text"]) != (state["count"], state["text"]) or now["busy"]:
                since = time.monotonic()
            state = now
        return state

    async def wait_reply(self) -> Reply:
        try:
            return await self._wait_reply()
        finally:
            self.ui.press_send(False)

    def _is_mine(self, text: str) -> bool:
        def letters(t: str) -> str:
            return "".join(c for c in t if c.isalnum())

        start = letters(self._message)[:200]
        return len(start) >= 80 and letters(text).startswith(start)

    async def _missed(self) -> Reply | None:
        """Tool calls after the last message that the known reply selector did not catch."""
        try:
            now = await self._call("learn", self._selectors, self._message)
        except PageBusy:
            return None
        if not now.get("calls"):
            return None
        if now["selector"] and now["selector"] != self.site.reply:
            self.site.reply = now["selector"]
            self.ui.found()
        return self._take(now)

    def _take(self, now: dict) -> Reply:
        self._waiting = False
        return Reply(now["text"] or "\n".join(now["calls"]), now["calls"])

    async def _learn_reply(self) -> Reply | None:
        """Find out where replies appear, by watching what follows the message just sent.

        Returns the reply itself if it was found by its tool calls and nothing else.
        """
        last, since = None, time.monotonic()
        while not self.site.reply:  # the regular survey may recognise it first
            await asyncio.sleep(0.3)
            state = await self._state()
            idle = time.monotonic() - since
            if state is None:
                if idle > 20:
                    raise BrowserError("The browser is no longer on the chat page.")
                continue
            try:
                now = await self._call("learn", self._selectors, self._message)
            except PageBusy:
                continue
            if now["sent"]:
                self.ui.press_send(False)
            if now != last or state["busy"]:
                last, since = now, time.monotonic()
                continue
            wait = self.site.stable_seconds * (10 if incomplete(now["text"]) else 1)
            if now["selector"] and idle >= wait:
                self.site.reply = now["selector"]
                self.ui.found()
            elif now.get("calls") and idle >= wait:
                return self._take(now)
            elif (now["text"] and idle >= wait * 3) or (
                idle > self.site.reply_timeout and (now["sent"] or self.site.submit == "auto")
            ):
                raise BrowserError(
                    "The reply could not be found on the page. On the Browser tab, press Pick for "
                    "the reply text. Then read the latest reply."
                )
        return None

    async def _wait_reply(self) -> Reply:
        if not self.site.reply and (reply := await self._learn_reply()):
            return reply
        last = self._baseline
        since = looked = time.monotonic()
        started = False
        while True:
            await asyncio.sleep(0.3)
            idle = time.monotonic() - since
            state = await self._state()
            if state is None:
                if idle > 20:
                    raise BrowserError("The browser is no longer on the chat page.")
                continue
            if state["blocked"]:
                raise BrowserError(
                    "The website is asking for you: a check, an error or a usage limit. Sort it "
                    "out on the Browser tab."
                )
            now = (state["count"], state["text"])
            if now != last or state["busy"]:
                if not started and (now != self._baseline or state["busy"]):
                    started = True
                    self.ui.press_send(False)
                last, since = now, time.monotonic()
            elif now != self._baseline and now[1].strip():
                # An unfinished tool call means the AI is probably still writing.
                wait = self.site.stable_seconds * (10 if incomplete(now[1]) else 1)
                if idle >= wait:
                    try:
                        data = await self._call("read", self._selectors)
                    except PageBusy:
                        continue
                    if "@@tool" not in data["text"] and (missed := await self._missed()):
                        return missed
                    if self._is_mine(data["text"]):
                        raise BrowserError(
                            "The place set for replies holds your own message. On the Browser "
                            "tab, press Pick for the reply text. Then read the latest reply."
                        )
                    self._waiting = False
                    return Reply(**data)
            elif idle > self.site.stable_seconds and time.monotonic() - looked > 3:
                # Nothing where replies should be. A tool call elsewhere shows where they are.
                looked = time.monotonic()
                if missed := await self._missed():
                    return missed
            if idle > self.site.reply_timeout and (started or self.site.submit == "auto"):
                raise BrowserError("No reply arrived. Check the Browser tab.")

    def accept_current(self) -> None:
        """Make the next wait_reply() take whatever reply is on the page now."""
        self._baseline = (-1, "")
