"""Runs page.js in a browser. The window's built-in browser has its own driver in webview.py;
the one here opens the site in a separate Edge or Chrome window.

That browser is started as a normal program with its own profile folder, so Windows sign-in,
smart cards, security keys and Windows Hello work as they do in everyday use.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from .sites import Site, home

LIBRARY = files("wild_harness").joinpath("page.js").read_text(encoding="utf-8")


class BrowserError(Exception):
    """A problem the user has to deal with."""


class TabClosed(BrowserError):
    """The tab was closed in this window, so there is nothing to report."""


class PageBusy(Exception):
    """The page is loading or moving; try again in a moment."""


def script(call: str, args: tuple) -> str:
    """JavaScript that loads page.js if needed, calls one function and returns JSON."""
    # "<" is escaped only out of caution; json.dumps output is otherwise valid JavaScript.
    arguments = ", ".join(json.dumps(a).replace("<", "\\u003c") for a in args)
    return (
        "(() => { try {\n" + LIBRARY + f"\nreturn JSON.stringify({{ok: window.__wh.{call}"
        f"({arguments})}}); }} catch (e) {{ return JSON.stringify({{error: String(e)}}); }} }})()"
    )


def unpack(raw: object) -> object:
    if not isinstance(raw, str):
        raise PageBusy
    data = json.loads(raw)
    if "error" in data:
        raise BrowserError(f"The page could not be used: {data['error']}")
    return data.get("ok")


class Driver:
    """What Chat needs from a browser. A frame is named by its host; "" is the page itself."""

    async def url(self) -> str:
        raise NotImplementedError

    async def frames(self) -> list[str]:
        raise NotImplementedError

    async def call(self, frame: str, function: str, *args) -> object:
        raise NotImplementedError

    async def show(self) -> None:
        pass

    async def close(self) -> None:
        pass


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


class WindowDriver(Driver):
    """A separate Edge or Chrome window."""

    def __init__(self, site: Site) -> None:
        self.site = site
        self._playwright = self._browser = self._process = None

    async def start(self) -> None:
        profile = home() / "profiles" / self.site.name
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        port_file = profile / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        servers = self.site.auth_servers
        command = [
            find_browser(self.site.browser),
            f"--user-data-dir={profile.resolve()}",
            # Port 0 lets the browser pick a free port, reachable only from this computer.
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
            # Keep replies coming while the window is behind this one.
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling",
            *([f"--auth-server-allowlist={servers}"] if servers else []),
            *self.site.browser_args,
            self.site.url,
        ]
        nothing = subprocess.DEVNULL
        self._process = subprocess.Popen(command, stdin=nothing, stdout=nothing, stderr=nothing)
        try:
            endpoint = await self._endpoint(port_file)
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.connect_over_cdp(endpoint)
        except PlaywrightError as e:
            await self.close()
            raise BrowserError(f"Could not connect to the browser: {e.message}") from e
        except BaseException:
            await self.close()
            raise

    async def _endpoint(self, port_file: Path) -> str:
        for _ in range(300):
            if port_file.exists():
                lines = port_file.read_text().split()
                if len(lines) == 2:
                    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
            if self._process.poll() is not None:
                raise BrowserError(
                    "The browser closed straight away. If a window from an earlier run is "
                    "still open for this site, close it and try again."
                )
            await asyncio.sleep(0.1)
        raise BrowserError(
            "The browser did not allow a connection. A work policy may block remote debugging."
        )

    def _page(self):
        if self._process.poll() is not None or not self._browser.is_connected():
            raise BrowserError("The browser window was closed.")
        pages = self._browser.contexts[0].pages
        # Sign-in can leave extra tabs, so prefer one on the chat's own host.
        for page in reversed(pages):
            if urlsplit(page.url).hostname in self.site.hosts:
                return page
        if not pages:
            raise BrowserError("The browser tab was closed.")
        return pages[-1]

    async def url(self) -> str:
        return self._page().url

    async def frames(self) -> list[str]:
        page = self._page()
        hosts = (urlsplit(f.url).hostname for f in page.frames if f != page.main_frame)
        return [h for h in hosts if h]

    async def call(self, frame: str, function: str, *args) -> object:
        page = self._page()
        where = page.main_frame
        if frame:
            where = next((f for f in page.frames if urlsplit(f.url).hostname == frame), None)
            if where is None:
                raise PageBusy
        try:
            raw = await asyncio.wait_for(where.evaluate(script(function, args)), 10)
        except (PlaywrightError, TimeoutError):
            raise PageBusy from None
        return unpack(raw)

    async def new_tab(self) -> None:
        """Open the site in a new tab, which then becomes the one in use."""
        url = self.site.url
        self._page()  # raises if the window is gone
        try:
            await (await self._browser.contexts[0].new_page()).goto(url)
        except PlaywrightError as e:
            raise BrowserError(f"Could not open {url}: {e.message.splitlines()[0]}") from e

    async def show(self) -> None:
        try:
            await self._page().bring_to_front()
        except PlaywrightError:
            pass

    async def close(self) -> None:
        if self._browser:
            try:
                session = await self._browser.new_browser_cdp_session()
                await session.send("Browser.close")  # a clean exit saves the sign-in
            except PlaywrightError:
                pass
        elif self._process:
            self._process.terminate()
        if self._process:
            try:
                await asyncio.to_thread(self._process.wait, 10)
            except subprocess.TimeoutExpired:
                self._process.kill()
        if self._playwright:
            await self._playwright.stop()
        self._browser = self._playwright = None
