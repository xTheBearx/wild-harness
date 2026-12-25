"""Adds a new site by having the user click its message box, send button and replies."""

from __future__ import annotations

import asyncio
from importlib.resources import files
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from .browser import BrowserError, ChatPage
from .sites import Site
from .ui import UI

PICKER = files("wild_harness").joinpath("picker.js").read_text(encoding="utf-8")


async def pick(page: Page, what: str) -> tuple[Frame, str]:
    """Wait for one click in any frame of the page; return that frame and the selector."""

    async def one(frame: Frame) -> tuple[Frame, str]:
        await frame.evaluate(PICKER)
        return frame, await frame.evaluate(f"() => window.__wh.{what}()")

    frames = list(page.frames)
    pending = {asyncio.create_task(one(f)) for f in frames}
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.exception():
                    return task.result()
        raise BrowserError("The page changed while waiting for your click. Please start again.")
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for frame in frames:
            try:
                await frame.evaluate("() => window.__whStop?.()")
            except PlaywrightError:
                pass


async def add_site(name: str, url: str, ui: UI, **settings) -> Site:
    # Placeholder selectors: only the browser half of ChatPage is used here.
    draft = Site(name=name, url=url, input="body", reply="body", **settings)
    async with ChatPage(draft, ui) as chat:
        ui.say("A browser window is open. Sign in if needed and open a new chat.")
        await ui.ask("Press Enter here when the message box is visible. ")
        page = chat.context.pages[-1]

        await ui.ask("1/4  Type a word in the message box, do not send it. Then press Enter here. ")
        ui.say("     Now click the message box.", "cyan")
        frame, box = await pick(page, "input")
        ui.say("2/4  Click the send button. (The click is caught, so nothing is sent.)", "cyan")
        _, send = await pick(page, "send")

        ui.say("3/4  Send two short messages by hand, waiting for each reply.")
        await ui.ask("     Press Enter here when both replies are complete. ")
        ui.say("     Click the text of the latest reply.", "cyan")
        await pick(page, "reply")
        ui.say("     Click the text of your own latest message.", "cyan")
        frame, reply = await pick(page, "user")
        if not reply:
            raise BrowserError(
                "Could not tell the replies from your messages on this page. You can write the "
                "site file by hand; see 'Adding a site by hand' in the README."
            )
        ui.say("The replies, as the harness reads them:")
        for text in (await frame.locator(reply).all_inner_texts())[-2:]:
            ui.note("  | " + text[:300].replace("\n", "\n  | "))
        if (await ui.ask("4/4  Is that right? [y/n] ")).lower() not in ("y", "yes"):
            raise BrowserError("Nothing was saved. Run the command again to retry.")

        ui.say("The harness can press send for you. Only allow that if the site's terms permit it.")
        auto = (await ui.ask("     Send automatically? [y/n] ")).lower() in ("y", "yes")
        page_host = urlsplit(page.url).hostname
        site = Site(
            name=name, url=url, input=box, send=send, reply=reply,
            hosts=sorted({page_host, urlsplit(url).hostname}),
            frame="" if frame == page.main_frame else urlsplit(frame.url).hostname or "",
            submit="auto" if auto else "manual", **settings,
        )  # fmt: skip
    ui.say(f"Saved to {site.save()}", "green")
    return site
