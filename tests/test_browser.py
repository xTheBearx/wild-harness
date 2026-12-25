"""End-to-end tests against a fake chat site in a real browser."""

import asyncio

import pytest
from conftest import FakeUI

from wild_harness import wizard
from wild_harness.agent import Agent
from wild_harness.browser import BrowserError, ChatPage
from wild_harness.mcp_client import McpTools
from wild_harness.sites import load_site

EDIT = """Changing it.
~~~~
@@tool read_file
{"path": "a.py"}
@@end
@@tool edit_file
{"path": "a.py"}
@@old
    return 1
@@new
    return "<b>2</b>\\n"
@@end
~~~~
"""


async def test_full_turn_edits_a_file(server, site, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.py").write_text("def f():\n    return 1\n")
    server.replies = [EDIT, "All done.", "Second answer."]
    ui = FakeUI(["y"])
    async with McpTools(tmp_path / "none.json", project, ui) as mcp, ChatPage(site, ui) as chat:
        agent = Agent(chat, mcp, project, ui)
        await agent.turn("Make f return 2")
        assert (project / "a.py").read_text() == 'def f():\n    return "<b>2</b>\\n"\n'
        assert "Make f return 2" in server.received[0] and "@@tool" in server.received[0]
        assert "    return 1" in server.received[1] and "a.py saved" in server.received[1]
        assert "All done." in ui.output and "@@tool" not in ui.output
        await agent.turn("And now?")
        assert server.received[2] == "And now?" and "Second answer." in ui.output


async def test_manual_send_waits_for_the_user(server, site):
    site.submit = "manual"
    server.replies = ["Hello."]
    async with ChatPage(site, FakeUI()) as chat:
        await chat.send("hi")
        await asyncio.sleep(1)
        assert server.received == []
        await chat.page.click('button[type="submit"]')
        assert (await chat.wait_reply()).text.strip() == "Hello."


async def test_nothing_is_typed_on_another_host(server, site):
    async with ChatPage(site, FakeUI()) as chat:
        await chat.ready()
        await chat.page.goto(server.url.replace("127.0.0.1", "localhost"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(chat.send("private"), 2)
        assert await chat.page.input_value("textarea") == ""


async def test_cut_off_message_and_missing_reply_are_reported(server, site):
    site.reply_timeout = 1
    async with ChatPage(site, FakeUI()) as chat:
        await chat.ready()
        await chat.page.evaluate(
            "document.querySelector('textarea').addEventListener('input',"
            " e => e.target.value = e.target.value.slice(0, 5))"
        )
        with pytest.raises(BrowserError, match="whole message"):
            await chat.send("longer than five")
        await chat.page.evaluate("document.getElementById('f').onsubmit = () => false")
        await chat.send("hey")
        with pytest.raises(BrowserError, match="No reply"):
            await chat.wait_reply()


async def test_second_window_on_the_same_profile_is_explained(site):
    async with ChatPage(site, FakeUI()) as chat:
        await chat.ready()
        with pytest.raises(BrowserError):
            async with ChatPage(site, FakeUI()):
                pass


async def test_wizard_finds_working_selectors(server, browser_settings, monkeypatch):
    server.replies = ["first", "one\n~~~~\ncode\n~~~~\nlast"]
    pages = []
    real_pick, targets = wizard.pick, iter(
        ["textarea", "button[type=submit]", "[data-role=assistant] pre >> nth=-1",
         "[data-role=user] .body >> nth=-1"]
    )  # fmt: skip

    async def pick(page, what):
        pages[:] = [page]
        waiting = asyncio.create_task(real_pick(page, what))
        await asyncio.sleep(0.5)
        await page.click(next(targets))
        return await waiting

    async def send_two():
        assert server.received == []  # the click on "send" was caught
        for text in ("a", "b"):
            await pages[0].fill("textarea", text)
            await pages[0].click("button[type=submit]")
            await pages[0].wait_for_selector("#stop:not([disabled])", state="attached")
            await pages[0].wait_for_selector("#stop[disabled]", state="attached")
        return ""

    monkeypatch.setattr(wizard, "pick", pick)
    ui = FakeUI(["", "", send_two, "y", "n"])
    await wizard.add_site("mine", server.url, ui, **browser_settings)
    site = load_site("mine")
    assert site.input == 'textarea[name="msg"]' and site.submit == "manual"
    assert site.send == 'button[aria-label="Send"]'
    assert site.reply == 'div[data-role="assistant"]'
    assert "last" in ui.output
