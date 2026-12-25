"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path

from playwright.async_api import Error as PlaywrightError

from .agent import Agent
from .browser import BrowserError, ChatPage, start_browser
from .mcp_client import McpTools
from .sites import SiteError, home, load_site, site_names
from .tools import ToolError
from .ui import UI
from .wizard import add_site

HELP = """\
/new    start a new conversation
/read   read the latest reply on the page and continue from it
/tools  list the tools the AI can use
/exit   close the browser and quit
Ctrl+C stops the AI's current turn."""


async def interruptible(work) -> None:
    """Run one turn; Ctrl+C stops the turn and not the program."""
    loop, task = asyncio.get_running_loop(), asyncio.ensure_future(work)
    previous = signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(task.cancel))
    try:
        # Wake regularly: on Windows a signal is only noticed when Python code runs.
        while not task.done():
            await asyncio.wait({task}, timeout=0.25)
        await task
    finally:
        signal.signal(signal.SIGINT, previous)


async def chat(site_name: str, project: Path, mcp_config: Path, ui: UI) -> None:
    site = load_site(site_name)
    async with McpTools(mcp_config, project, ui) as mcp, ChatPage(site, ui) as page:
        agent = Agent(page, mcp, project, ui)
        ui.say(f"{site.url} working in {project}", "bold")
        ui.note(
            "The AI can read this folder, and what it reads is sent to the site. /help for help"
        )
        while True:
            try:
                text = await ui.ask("\nyou> ")
            except (EOFError, KeyboardInterrupt):
                return
            try:
                if not text:
                    continue
                elif text == "/exit":
                    return
                elif text == "/help":
                    ui.say(HELP)
                elif text == "/tools":
                    ui.say("\n".join([*agent.tools, *mcp.tools]))
                elif text == "/new":
                    await interruptible(agent.new_chat())
                elif text == "/read":
                    await interruptible(page.ready())
                    page.accept_current()
                    await interruptible(agent.resume())
                elif text.startswith("/") and " " not in text:
                    ui.error(f"Unknown command {text}. Try /help")
                else:
                    await interruptible(agent.turn(text))
            except asyncio.CancelledError:
                ui.note("\nStopped.")
            except (BrowserError, ToolError) as e:
                ui.error(str(e))
            except PlaywrightError as e:
                ui.error(f"Browser problem: {e.message.splitlines()[0]}")


def login(site_name: str, ui: UI) -> None:
    site = load_site(site_name)
    proc = start_browser(site)
    ui.say("Sign in in the browser window, then close the window. Nothing is attached to it.")
    try:
        proc.wait()
    except KeyboardInterrupt:
        ui.note("Left open. Close the window before starting a chat.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="wild-harness", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("chat", help="work on a project with a site's AI")
    p.add_argument("site", nargs="?", default="duck")
    p.add_argument("--project", type=Path, default=Path("."), help="default: this folder")
    p.add_argument("--mcp-config", type=Path, default=home() / "mcp.json")
    p = commands.add_parser("add", help="add a site by clicking its parts")
    p.add_argument("name")
    p.add_argument("url")
    p.add_argument("--browser", default="auto", help="auto, edge, chrome or a path")
    p.add_argument("--auth-servers", default="", help='Windows sign-in hosts, "*.corp.example"')
    p = commands.add_parser("login", help="open a site's browser profile just to sign in")
    p.add_argument("site")
    commands.add_parser("sites", help="list known sites")
    args = parser.parse_args()

    ui = UI()
    try:
        if args.command == "chat":
            if not args.project.is_dir():
                parser.error(f"no such folder: {args.project}")
            asyncio.run(chat(args.site, args.project.resolve(), args.mcp_config, ui))
        elif args.command == "add":
            settings = {"browser": args.browser, "auth_servers": args.auth_servers}
            asyncio.run(add_site(args.name, args.url, ui, **settings))
        elif args.command == "login":
            login(args.site, ui)
        else:
            for name in site_names():
                site = load_site(name)
                ui.say(f"{name:<16} {site.url}  (send: {site.submit})")
    except (SiteError, BrowserError, PlaywrightError) as e:
        ui.error(str(e))
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
