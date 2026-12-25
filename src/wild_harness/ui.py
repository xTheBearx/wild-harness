"""Terminal input and output."""

from __future__ import annotations

import re

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import FormattedText
from rich.console import Console
from rich.text import Text

# Control characters and direction overrides could disguise what the user is approving.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


def clean(text: str) -> str:
    return _UNSAFE.sub(lambda m: f"<U+{ord(m[0]):04X}>", text)


class UI:
    def __init__(self) -> None:
        self.console = Console(highlight=False)
        self._session: PromptSession | None = None
        self._always: set[str] = set()

    async def ask(self, prompt: str) -> str:
        self._session = self._session or PromptSession()
        return (await self._session.prompt_async(FormattedText([("bold", prompt)]))).strip()

    def say(self, text: str, style: str = "") -> None:
        self.console.print(Text(clean(text), style=style))

    def note(self, text: str) -> None:
        self.say(text, "dim")

    def error(self, text: str) -> None:
        self.say(text, "red")

    def diff(self, text: str) -> None:
        for line in text.splitlines():
            style = {"+": "green", "-": "red", "@": "cyan"}.get(line[:1], "")
            self.say(line, style)

    async def approve(self, title: str, detail: str = "", always_key: str = "") -> str | None:
        """Return None if approved, else the message to give the AI."""
        self.say(f"\n{title}", "bold yellow")
        if detail:
            self.diff(detail)
        if always_key and always_key in self._always:
            self.note("(allowed for this session)")
            return None
        options = "y = yes, a = yes for this session, n = no" if always_key else "y = yes, n = no"
        try:
            answer = await self.ask(f"Allow? [{options}, or type what to do instead] ")
        except (EOFError, KeyboardInterrupt):
            answer = "n"
        if answer.lower() in ("y", "yes"):
            return None
        if always_key and answer.lower() == "a":
            self._always.add(always_key)
            return None
        if answer.lower() in ("", "n", "no", "a"):
            return "The user declined this."
        return f"The user declined this and said: {answer}"
