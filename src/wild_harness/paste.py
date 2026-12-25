"""Copy and paste: the user carries messages to the website and replies back.

It needs no control of the browser, so it works with any sign-in and any company policy.
"""

from __future__ import annotations

import asyncio

from .chat import LABELS, Chat, Reply
from .driver import Driver
from .sites import Site


class PasteDriver(Driver):
    def __init__(self, site: Site) -> None:
        self.site = site

    async def new_tab(self) -> None:
        pass


class PasteChat(Chat):
    async def survey(self, redo: bool = False) -> dict:
        host = self.site.hosts[0]
        return {"host": host, "on_site": True, "changed": False} | dict.fromkeys(LABELS, "found")

    async def sketch(self) -> str:
        return "The user carries the messages, so there is no page."

    async def rest(self) -> None:
        pass

    async def outline(self, on: bool) -> None:
        pass

    async def send(self, text: str) -> None:
        self.ui.copy(text)

    async def wait_reply(self) -> Reply:
        self._copied = asyncio.get_running_loop().create_future()
        self.ui.want_copied(True)
        try:
            return Reply(await self._copied, [])
        finally:
            self.ui.want_copied(False)

    def take(self, text: str) -> None:
        """The user copied the AI's reply."""
        if not self._copied.done():
            self._copied.set_result(text)
