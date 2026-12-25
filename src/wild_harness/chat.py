"""Talks to the AI on a chat page: sends a message, waits for the reply, finds the parts."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from .driver import BrowserError, Driver, PageBusy
from .protocol import OWN_TEXT, incomplete, parse, unread
from .record import note
from .sites import BUILTIN, Site
from .tools import Change

LABELS = {"input": "Message box", "send": "Send button", "reply": "Reply text"}


def letters(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


def same_answer(old: str, new: str) -> bool:
    """Whether a page only touched up an answer. Duck.ai, for one, adds the name of the AI when
    the user chooses to continue with its answer."""
    calls = parse(old)
    if calls or parse(new):
        return calls == parse(new)
    lines = [[letters(line) for line in text.split("\n") if letters(line)] for text in (old, new)]
    return SequenceMatcher(None, *lines, autojunk=False).ratio() > 0.5


@dataclass
class Reply:
    text: str
    blocks: list[str]
    other: bool = False  # not the answer to the last message, but one the user got on the page
    panel: str = ""  # what the AI put next to the chat, in a canvas or the like


class Chat:
    def __init__(self, site: Site, driver: Driver, ui) -> None:
        self.site = site
        self.driver = driver
        self.ui = ui
        self._baseline: tuple[int, str] = (0, "")
        self._waiting = False  # a message was sent and its reply not yet read
        self._last_send = 0.0
        self._message = ""
        self._sent: list[str] = []  # the start of each message sent in this chat
        self._resting: str | None = None  # the last reply once the turn is over, else None
        self._late: tuple[dict, float] | None = None  # such an answer, and since when it is there
        self._as_is = False  # the user wants the reply that is there, even if it is cut off
        self._told = False  # the user was asked to press the page's button for the rest
        self.introduced = False  # the AI has been given its instructions in this chat
        self.shown: dict[str, str] = {}  # attached files, as the AI last got them whole
        self.switched: list[Change] = []  # undone or made again since the last request
        self._noted: dict[str, object] = {}  # what the debug log says of the page by now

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
            state = await self._call("state", self._selectors) if await self._on_site() else None
        except PageBusy:
            state = None
        self._note_state(state)
        return state

    # --- the debug log ----------------------------------------------------------------

    def note(self, text: str, private: str = "") -> None:
        note("chat", f"{self.site.name}: {text}", private)

    def _note_change(self, about: str, now: object, text: str) -> None:
        if self._noted.get(about) != now:
            self._noted[about] = now
            self.note(text)

    def _note_state(self, state: dict | None) -> None:
        if state is None:
            self._note_change("page", None, "the page is loading or on another site")
            return
        on = [k for k in ("input", "send", "sendable", "busy", "blocked", "empty") if state.get(k)]
        signs = state.get("signs", [])
        self._note_change(
            "page",
            (state["count"], bool(state["text"]), on, signs),
            f"page has {', '.join(on) or 'nothing'}; {state['count']} replies, the last with "
            f"{len(state['text'])} characters" + (f"; signs of writing: {signs}" if signs else ""),
        )

    async def sketch(self) -> str:
        """How the page is built, without its text."""
        frames = [f for f in await self.driver.frames() if f != self.site.frame]
        text = await self._call("sketch", self._selectors, self._message)
        host = urlsplit(await self.driver.url()).hostname
        where = f"on {host}" + (f", in the frame {self.site.frame}" if self.site.frame else "")
        return f"{where}{f', other frames: {frames}' if frames else ''}\n{text}"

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
        if state["field"]:  # the saved place is the panel around the message box
            self.site.input, report["changed"] = state["field"], True
        for part in ("input", "send"):
            if getattr(self.site, part):
                report[part] = "found" if state[part] else "hidden"
        if self.site.reply:
            report["reply"] = "found" if state["count"] else "waiting"
        for part, name in LABELS.items():
            place = getattr(self.site, part)
            self._note_change(
                part, (report[part], place), f"{name} {report[part]}: {place or 'no place known'}"
            )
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
        if part == "reply":
            try:
                chosen = self._selectors | {"reply": selector}
                text = (await self.driver.call(frame, "state", chosen))["text"]
            except PageBusy:
                text = ""
            if self._is_mine(text):
                raise BrowserError(
                    "That place also holds your own message. Pick again: click inside the AI's "
                    "reply first, then your own message in the chat (not its title)."
                )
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
                self.ui.hint("Waiting for the message box. Sign in on the browser tab if needed")
            await asyncio.sleep(0.4)

    async def rest(self) -> None:
        """The turn is over: remember what the page shows, so that later() finds what is new."""
        self._late = None
        try:
            self._resting = await self._call("settle", self._selectors, self._message)
        except PageBusy:
            self._resting = None

    async def later(self) -> Reply | None:
        """Another finished answer that the user got on the page after the turn, such as a
        second opinion or a new try. It is None as long as there is none."""
        if self._resting is None:
            return None
        state = await self._state()
        now = state and await self._call("later", self._selectors, self._message)
        if (
            not now
            or not now["text"].strip()
            or state["busy"]
            or same_answer(self._resting, now["text"])
        ):
            self._late = None
        elif not self._late or self._late[0] != now:
            self._late = (now, time.monotonic())
        elif time.monotonic() - self._late[1] >= self._pause(state, now["text"]):
            if unread(now["text"]):
                now = await self._read()
            await self.rest()
            if not self._is_mine(now["text"]):
                return Reply(now["text"], now["blocks"], other=True)
        return None

    async def send(self, text: str) -> None:
        self._resting = None
        state = await self.ready()
        if self._waiting:
            # The last reply was interrupted; let it settle so it isn't taken for the next one.
            state = await self._settle(state)
        delay = self._last_send + self.site.min_delay - time.monotonic()
        if self.site.submit == "auto" and delay > 0:
            await asyncio.sleep(delay)
        self._baseline = (state["count"], state["text"])
        self.note(f"typing {len(text)} characters in {text.count(chr(10)) + 1} lines", text)
        try:
            typed = await self._fill(text)
        except PageBusy:
            raise BrowserError("The page changed while the message was typed. Try again.") from None
        if "".join(typed.split()) != "".join(text.split()):
            if not typed.strip():
                raise BrowserError(
                    "No text arrived in the message box. On the browser tab, press Pick next to "
                    "Message box and click where you would type."
                )
            raise BrowserError(
                f"The site did not accept the whole message ({len(typed)} of {len(text)} "
                "characters). Lower the longest message in Settings."
            )
        self._waiting, self._message = True, text
        self._sent.append(letters(text)[:200])
        if self.site.submit == "manual":
            self.ui.press_send(True)
            await self.driver.show()
        else:
            await self._press_send()
        self._last_send = time.monotonic()

    async def _fill(self, text: str) -> str:
        """Put the text in the message box. Returns what the box then holds."""
        page, hosts = self._selectors, self.site.hosts
        lines, ways = [x.strip() for x in text.split("\n") if x.strip()], []
        while True:
            how = await self._call("select", page, hosts)
            if not how:
                raise PageBusy
            if how in ways:  # it did not work, so try another way
                how = "paste" if how == "type" else "type"
            ways.append(how)
            if how == "paste":
                await asyncio.sleep(0.3)  # editors notice only after a while what is selected
            if not await self._call("fill", page, text, hosts, how):
                raise PageBusy
            await asyncio.sleep(0.2)
            typed = await self._call("typed", page)
            there = [x.strip() for x in typed.split("\n") if x.strip()]
            good = there == lines
            self.note(
                f"entered by {how}: the box holds {len(typed)} characters, "
                + ("as it should" if good else f"in {len(there)} lines for {len(lines)}"),
                "" if good else typed,
            )
            if good or len(ways) == 2:
                return typed

    async def _press_send(self) -> None:
        for attempt in range(50):  # many sites show or enable the button only after typing
            try:
                if (not self.site.send and attempt < 10) or attempt == 15:
                    await self._find_send()
                    if not self.site.send:
                        await asyncio.sleep(0.2)
                        continue
                if await self._call("send", self._selectors, self.site.hosts):
                    self.note(f"pressed {self.site.send or 'Enter'} at try {attempt + 1}")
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
        started, self._told = time.monotonic(), False
        try:
            reply = await self._wait_reply()
            reply.other = await self._unsent()
            self.note(
                f"reply of {len(reply.text)} characters and {len(reply.blocks)} code blocks after "
                f"{time.monotonic() - started:.0f} s" + (", not to the message" * reply.other),
                "\n--- code block ---\n".join([reply.text, *reply.blocks]),
            )
            return reply
        finally:
            self._as_is = False
            self.ui.press_send(False)

    async def _unsent(self) -> bool:
        """Whether the last message still waits in the message box for the user to send it."""
        if self.site.submit != "manual" or not self._message:
            return False
        try:
            typed = await self._call("typed", self._selectors)
        except PageBusy:
            return False
        return letters(typed) == letters(self._message)

    async def _touched_up(self, now: tuple[int, str]) -> bool:
        """Whether this is still the old reply, and the message has yet to be sent."""
        count, text = self._baseline
        return now[0] == count and same_answer(text, now[1]) and await self._unsent()

    def _is_mine(self, text: str) -> bool:
        """Whether text read from the page holds a message of the user's, not just a reply."""
        found, last = letters(text), letters(self._message)
        starts = [s for s in self._sent if len(s) >= 80] + [letters(t) for t in OWN_TEXT]
        return any(s in found for s in starts) or (len(last) >= 20 and found == last)

    def _pause(self, state: dict, text: str) -> float:
        """How long the text must stay the same before the reply is taken as finished."""
        if state.get("more"):  # the page offers to continue, so it has stopped
            return self.site.stable_seconds
        if state["writing"]:  # the page says so, but such signs can also be left on
            return self.site.stable_seconds * 20
        # An unfinished tool call means the AI is probably still writing, and the user's own
        # words mean that it has probably not begun.
        early = incomplete(text) or letters(text) == letters(self._message)
        return self.site.stable_seconds * (10 if early else 1)

    # --- reading a reply --------------------------------------------------------------

    async def _read(self) -> dict:
        """The last reply in full. Code editors draw only the lines in view, so those are
        scrolled through first."""
        for step in range(600):
            if not await self._call("unroll", self._selectors, self._message, step == 0):
                break
            await asyncio.sleep(0.1)
        return await self._call("read", self._selectors, self._message)

    async def _continued(self, state: dict, heads: list[tuple[int, dict]]) -> bool:
        """Get the rest of an answer that was cut off. Returns whether it was asked for."""
        if len(heads) >= 20:
            return False
        heads.append((state["count"], await self._read()))
        # A bare "Continue" can also mean that the user agrees to something.
        clear = " " in state["more"] or incomplete(state["text"])
        if self.site.submit == "auto" and clear:
            await asyncio.sleep(max(0, self._last_send + self.site.min_delay - time.monotonic()))
            if await self._call("pressMore", self._selectors, self.site.hosts):
                self._last_send = time.monotonic()
                self.note(f'the answer was cut off, so "{state["more"]}" was pressed')
                return True
        self.note(f'the answer was cut off, and the user is asked to press "{state["more"]}"')
        self._told = True
        self.ui.press_send(True, state["more"])
        await self.driver.show()
        return True

    def _joined(self, count: int, data: dict, heads: list[tuple[int, dict]]) -> dict:
        """The whole answer, also if the page put the rest in a reply of its own."""
        for number, head in reversed(heads):
            if count == number or letters(data["text"]).startswith(letters(head["text"])[:200]):
                continue  # it is in the same reply
            if incomplete(head["text"]):
                return head  # the two halves of a call may not fit, so the AI has to repeat it
            data = {
                "text": f"{head['text']}\n{data['text']}",
                "blocks": head["blocks"] + data["blocks"],
                "panel": data.get("panel") or head.get("panel", ""),
            }
        return data

    async def _find_place(self) -> bool:
        """Replace a place for replies that turned out to hold the user's own messages."""
        known = [BUILTIN.get(self.site.name, {}).get("reply", "")]
        known.append((await self._call("detect"))["reply"])
        for place in known:
            if not place or place == self.site.reply:
                continue
            state = await self._call("state", self._selectors | {"reply": place})
            if state["count"] and not self._is_mine(state["text"]):
                self.note(f"replies are in {place}, as {self.site.reply} holds the user's message")
                self.site.reply = place
                self.ui.found()
                # Don't take a reply to an earlier message for the answer.
                new = await self._call("answered", self._selectors, self._message)
                self._baseline = (state["count"], state["text"]) if new is False else (-1, "")
                return True
        return False

    async def _missed(self) -> Reply | None:
        """Tool calls after the last message that the known reply selector did not catch."""
        try:
            now = await self._call("learn", self._selectors, self._message)
        except PageBusy:
            return None
        now["calls"] = [c for c in now.get("calls", []) if not self._is_mine(c)]
        if not now["calls"]:
            return None
        if self._is_mine(now["text"]):
            now |= {"selector": "", "text": ""}
        if now["selector"] and now["selector"] != self.site.reply:
            self.site.reply = now["selector"]
            self.ui.found()
        return self._take(now)

    def _take(self, now: dict) -> Reply:
        self.note(f"reply found by its {len(now['calls'])} tool calls")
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
            if self._is_mine(now["text"]):  # the page shows the message twice; no reply yet
                now = now | {"selector": "", "text": ""}
            wait = self._pause(state, now["text"])
            if now["selector"] and idle >= wait:
                self.site.reply = now["selector"]
                self.ui.found()
            elif now.get("calls") and idle >= wait:
                return self._take(now)
            elif (now["text"] and idle >= wait * 3) or (
                idle > self.site.reply_timeout and (now["sent"] or self.site.submit == "auto")
            ):
                raise BrowserError(
                    "The reply could not be found on the page. On the browser tab, press Pick for "
                    "the reply text. Then read the latest reply."
                )
        return None

    async def _wait_reply(self, again: bool = False) -> Reply:
        if not self.site.reply:
            if reply := await self._learn_reply():
                return reply
            if again:
                self._baseline = (-1, "")
        last, beside = self._baseline, None
        since = looked = time.monotonic()
        started = False
        heads: list[tuple[int, dict]] = []  # what there was each time the answer was cut off
        cut = None  # what the page showed when the rest was asked for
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
                    "out on the browser tab."
                )
            now = (state["count"], state["text"])
            if not started and now != self._baseline and await self._touched_up(now):
                self._baseline = last = now
            if now != last or state["busy"] or state.get("beside", 0) != beside:
                if not started and (now != self._baseline or state["busy"]):
                    started = True
                    self.ui.press_send(False)
                if self._told and (now != last or state["busy"]):
                    self._told = False
                    self.ui.press_send(False)
                last, beside, since = now, state.get("beside", 0), time.monotonic()
            elif now == cut and (self._told or idle < 20):
                continue  # the rest has yet to come
            elif now != self._baseline and now[1].strip():
                if idle >= self._pause(state, now[1]):
                    try:
                        if state["writing"]:
                            await self._call("ignoreSigns")
                        if state.get("more") and not self._as_is and now != cut:
                            if await self._continued(state, heads):
                                cut, since = now, time.monotonic()
                                continue
                        data = self._joined(now[0], await self._read(), heads)
                    except PageBusy:
                        continue
                    if self._is_mine(data["text"]):
                        try:
                            found = not again and await self._find_place()
                        except PageBusy:
                            continue
                        if again or not (found or self._message):
                            raise BrowserError(
                                "The place set for replies holds your own message. On the Browser "
                                "tab, press Pick for the reply text. Then read the latest reply."
                            )
                        if not found:
                            self.note("the place for replies holds the user's message")
                            self.site.reply = ""  # learn it as on a new website
                        return await self._wait_reply(again=True)
                    if "@@tool" not in data["text"]:
                        if "@@tool" in data.get("panel", ""):
                            data["blocks"] = [data.pop("panel")]
                        elif missed := await self._missed():
                            return missed
                    self._waiting = False
                    return Reply(**data)
            elif now != self._baseline and state["empty"] and idle >= self._pause(state, "") * 3:
                # There are only buttons: those for a finished reply, or one that opens a panel.
                try:
                    data = await self._read()
                except PageBusy:
                    continue
                if missed := await self._missed():
                    return missed
                self._waiting = False
                return Reply(**data)
            elif idle > self.site.stable_seconds and time.monotonic() - looked > 3:
                # Nothing where replies should be. A tool call elsewhere shows where they are.
                looked = time.monotonic()
                if missed := await self._missed():
                    return missed
                try:
                    if not again and not state["count"] and await self._find_place():
                        return await self._wait_reply(again=True)
                except PageBusy:
                    continue
            if idle > self.site.reply_timeout and (started or self.site.submit == "auto"):
                raise BrowserError("No reply arrived. Check the browser tab.")

    def accept_current(self) -> None:
        """Make the next wait_reply() take whatever reply is on the page now."""
        self._as_is = True
        self._baseline = (-1, "")
