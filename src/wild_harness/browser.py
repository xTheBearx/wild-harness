"""Drives a chat website in the user's own browser.

The browser is started as a normal program with its own profile folder, so Windows sign-in,
smart cards, security keys and Windows Hello work as they do in everyday use. The harness
then attaches to it to type messages and read replies. It never handles credentials.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright

from .protocol import incomplete
from .sites import Site
from .ui import UI


class BrowserError(Exception):
    pass


@dataclass
class Reply:
    text: str
    blocks: list[str]


_READ_REPLY = """el => ({
  text: el.innerText,
  blocks: [...el.querySelectorAll('pre')]
    .filter(p => !p.parentElement.closest('pre')).map(p => p.innerText),
})"""


def find_browser(choice: str) -> str:
    choice = os.environ.get("WILD_HARNESS_BROWSER") or choice
    if choice not in ("auto", "edge", "chrome"):
        if Path(choice).is_file():
            return choice
        raise BrowserError(f"Browser not found: {choice}")
    if sys.platform == "win32":
        roots = [
            os.environ[v]
            for v in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")
            if v in os.environ
        ]
        paths = {
            "edge": [Path(r, "Microsoft/Edge/Application/msedge.exe") for r in roots],
            "chrome": [Path(r, "Google/Chrome/Application/chrome.exe") for r in roots],
        }
    elif sys.platform == "darwin":
        apps = Path("/Applications")
        paths = {
            "edge": [apps / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
            "chrome": [apps / "Google Chrome.app/Contents/MacOS/Google Chrome"],
        }
    else:
        names = {
            "edge": ["microsoft-edge", "microsoft-edge-stable"],
            "chrome": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
        }
        paths = {k: [Path(p) for n in v if (p := shutil.which(n))] for k, v in names.items()}
    # Edge first: on Windows it passes the Windows work account on without extra setup.
    for kind in ("edge", "chrome") if choice == "auto" else (choice,):
        for path in paths[kind]:
            if path.is_file():
                return str(path)
    raise BrowserError("Edge or Chrome was not found. Set WILD_HARNESS_BROWSER to its path.")


def start_browser(site: Site, *extra: str) -> subprocess.Popen:
    site.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    command = [
        find_browser(site.browser),
        f"--user-data-dir={site.profile.resolve()}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        *([f"--auth-server-allowlist={site.auth_servers}"] if site.auth_servers else []),
        *site.browser_args,
        *extra,
        site.url,
    ]
    # Its own process group, so Ctrl+C in the terminal does not close the browser.
    group = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    return subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **group,
    )  # fmt: skip


class ChatPage:
    def __init__(self, site: Site, ui: UI) -> None:
        self.site = site
        self.ui = ui
        self.page: Page | None = None
        self._baseline: tuple[int, str] = (0, "")
        self._waiting = False  # a message was sent and its reply not yet read
        self._last_send = 0.0

    async def __aenter__(self) -> ChatPage:
        port_file = self.site.profile / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        # Port 0 lets the browser pick a free port, reachable only from this computer.
        self._proc = start_browser(self.site, "--remote-debugging-port=0")
        self._playwright = None
        try:
            endpoint = await self._endpoint(port_file)
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.connect_over_cdp(endpoint)
            self.context = self._browser.contexts[0]
        except BaseException:
            await self._shutdown()
            raise
        return self

    async def _endpoint(self, port_file: Path) -> str:
        for _ in range(300):
            if port_file.exists():
                lines = port_file.read_text().split()
                if len(lines) == 2:
                    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
            if self._proc.poll() is not None:
                raise BrowserError(
                    "The browser closed straight away. If a window from an earlier run is "
                    "still open for this site, close it and try again."
                )
            await asyncio.sleep(0.1)
        raise BrowserError(
            "The browser did not allow a connection. A work policy may block remote debugging."
        )

    async def __aexit__(self, *exc) -> None:
        try:
            session = await self._browser.new_browser_cdp_session()
            await session.send("Browser.close")  # a clean exit saves the sign-in
        except PlaywrightError:
            pass
        await self._shutdown()

    async def _shutdown(self) -> None:
        try:
            await asyncio.to_thread(self._proc.wait, 10)
        except subprocess.TimeoutExpired:
            self._proc.terminate()
        if self._playwright:
            await self._playwright.stop()

    # --- finding the chat -------------------------------------------------------------

    def _chat_frame(self, page: Page) -> Page | Frame | None:
        """The page or iframe holding the chat, only if it is on an allowed host."""
        if urlsplit(page.url).hostname not in self.site.hosts:
            return None
        if not self.site.frame:
            return page
        return next((f for f in page.frames if urlsplit(f.url).hostname == self.site.frame), None)

    async def _find(self) -> Page | Frame | None:
        for page in reversed(self.context.pages):
            root = self._chat_frame(page)
            try:
                if root and await root.locator(self.site.input).first.is_visible():
                    self.page = page
                    return root
            except PlaywrightError:
                continue  # the page is navigating
        return None

    async def ready(self) -> Page | Frame:
        """Wait for the message box, giving the user all the time they need to sign in."""
        started, told = time.monotonic(), False
        while True:
            if root := await self._find():
                return root
            if self._proc.poll() is not None or not self._browser.is_connected():
                raise BrowserError("The browser was closed. Start wild-harness again.")
            if not told and time.monotonic() - started > 5:
                told = True
                self.ui.note(
                    "Waiting for the message box. Sign in or dismiss any notice in the browser "
                    "window; the harness continues by itself. Ctrl+C to stop waiting."
                )
            await asyncio.sleep(0.5)

    async def new_chat(self) -> None:
        await self.ready()
        await self.page.goto(self.site.url)
        await self.ready()
        self._waiting = False

    # --- talking ----------------------------------------------------------------------

    async def _snapshot(self, root: Page | Frame) -> tuple[int, str]:
        replies = root.locator(self.site.reply)
        count = await replies.count()
        return count, (await replies.nth(count - 1).inner_text()) if count else ""

    async def _shown(self, root: Page | Frame, selector: str) -> bool:
        if not selector:
            return False
        found = root.locator(selector)
        for i in range(await found.count()):
            if await found.nth(i).is_visible() and await found.nth(i).is_enabled():
                return True
        return False

    async def send(self, text: str) -> None:
        root = await self.ready()
        if self._waiting:
            # The last reply was interrupted; let it settle so it isn't taken for the next one.
            await self._settle(root)
        delay = self._last_send + self.site.min_delay - time.monotonic()
        if self.site.submit == "auto" and delay > 0:
            await asyncio.sleep(delay)
        self._baseline = await self._snapshot(root)
        box = root.locator(self.site.input).first
        await box.fill(text)
        typed = await box.evaluate("el => 'value' in el ? el.value : el.innerText")
        if "".join(typed.split()) != "".join(text.split()):
            raise BrowserError(
                f"The site did not accept the whole message ({len(typed)} of {len(text)} "
                "characters). Lower max_chars in the site's settings."
            )
        self._waiting = True
        if self.site.submit == "manual":
            await self.page.bring_to_front()
            self.ui.say("The message is in the browser. Press send there to continue.", "cyan")
        elif self.site.send:
            await root.locator(self.site.send).first.click(timeout=15000)
        else:
            await box.press("Enter")
        self._last_send = time.monotonic()

    async def _settle(self, root: Page | Frame) -> None:
        last, since = None, time.monotonic()
        while time.monotonic() - since < self.site.stable_seconds:
            now = await self._snapshot(root)
            if now != last or await self._shown(root, self.site.busy):
                last, since = now, time.monotonic()
            await asyncio.sleep(0.3)

    async def wait_reply(self) -> Reply:
        last = self._baseline
        since = time.monotonic()
        started = False
        while True:
            await asyncio.sleep(0.3)
            root = self._chat_frame(self.page)
            if self.page.is_closed() or not self._browser.is_connected():
                raise BrowserError("The browser tab was closed.")
            if root is None:
                raise BrowserError("The browser left the chat page. Go back, then type /read.")
            try:
                if await self._shown(root, self.site.blocked):
                    raise BrowserError(
                        "The site is asking for you (a check or a usage limit). Sort it out in "
                        "the browser window, then type /read once a reply is there."
                    )
                now = await self._snapshot(root)
                busy = await self._shown(root, self.site.busy)
            except PlaywrightError:
                continue  # redrawn while being read; try again
            idle = time.monotonic() - since
            if now != last or busy:
                started = started or now != self._baseline
                last, since = now, time.monotonic()
            elif started and now[1].strip():
                # An unfinished tool call means the AI is probably still writing.
                wait = self.site.stable_seconds * (10 if incomplete(now[1]) else 1)
                if idle >= wait:
                    return await self._read(root)
            elif idle > self.site.reply_timeout and (started or self.site.submit == "auto"):
                raise BrowserError(
                    "No reply arrived. Check the browser window, then type /read to read the "
                    "latest reply, or send your message again."
                )

    async def _read(self, root: Page | Frame) -> Reply:
        data = await root.locator(self.site.reply).last.evaluate(_READ_REPLY)
        self._waiting = False
        return Reply(**data)

    def accept_current(self) -> None:
        """Make the next wait_reply() take whatever reply is on the page (for /read)."""
        self._baseline = (-1, "")
