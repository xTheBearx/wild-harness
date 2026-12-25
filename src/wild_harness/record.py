"""The debug log: what the program did and saw, to find out why a website does not work.

It stays in memory, and nothing sends it anywhere: the user copies it from the Debug tab. What the
user, the AI or a file says is kept apart, and shown only if the user asks for that.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

LONGEST = 100_000  # characters that can still be pasted into a chat
_ADDRESS = re.compile(r"\b(https?|wss?|blob:https?|file)://([^\s/?#\"'<>)]*)[^\s\"'<>)]*", re.I)
_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Long runs of letters and digits, as in keys and session numbers.
_SECRET = re.compile(r"(?=[\w+/=.~-]*\d)(?=[\w+/=.~-]*[A-Za-z])[\w+/=.~-]{24,}")


def first_sentence(text: str) -> str:
    """The program's own words in an error. What follows can hold lines of a file."""
    return re.split(r"(?<=[.;:])\s|\n", text.strip(), maxsplit=1)[0][:200]


@dataclass
class Event:
    kind: str
    text: str
    private: str = ""
    at: float = field(default_factory=time.time)
    count: int = 1


class Log:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._own: deque[Event] = deque(maxlen=1500)
        self._websites: deque[Event] = deque(maxlen=150)  # apart, as some write all the time
        self.changes = 0
        self.project = ""

    def note(self, kind: str, text: str, private: str = "") -> None:
        """Add a line. Anything that the user, the AI or a file says must go in private."""
        event = Event(kind, self.tidy(text), private[:12000])
        with self._lock:
            events = self._websites if kind == "website" else self._own
            last = events[-1] if events else None
            if last and (last.kind, last.text, last.private) == (kind, event.text, event.private):
                last.count += 1
                last.at = event.at
            else:
                events.append(event)
            self.changes += 1

    def website(self, text: str) -> None:
        """Add what a website wrote in its console. It can hold anything."""
        text = _SECRET.sub("<left out>", self.tidy(" ".join(text.split())[:600]))
        self.note("website", text[:200])

    def tidy(self, text: str) -> str:
        """Leave out names of folders and people, and all of an address but its host."""
        for folder, name in ((self.project, "<project>"), (str(Path.home()), "~")):
            if len(folder) > 3:
                for form in {folder, folder.replace("\\", "/"), folder.replace("\\", "\\\\")}:
                    text = re.sub(re.escape(form), lambda _, name=name: name, text, flags=re.I)
        return _MAIL.sub("<e-mail>", _ADDRESS.sub(r"\1://\2/...", text))

    def clear(self) -> None:
        with self._lock:
            self._own.clear()
            self._websites.clear()
            self.changes += 1

    def text(self, private: bool = False) -> str:
        with self._lock:
            events = sorted([*self._own, *self._websites], key=lambda e: e.at)
            out, size = [], 0
            for e in reversed(events):
                when = time.strftime("%H:%M:%S", time.localtime(e.at)) + f".{int(e.at * 10) % 10}"
                times = f"  (x{e.count})" if e.count > 1 else ""
                lines = f"{e.text}{times}".split("\n")
                if private and e.private:
                    lines += [f"| {line}" for line in e.private.split("\n")]
                entry = f"{when}  {e.kind:<8} " + "\n    ".join(lines)
                size += len(entry) + 1
                if size > LONGEST and out:
                    out.append("(earlier lines left out)")
                    break
                out.append(entry)
        return "\n".join(reversed(out))


log = Log()
note = log.note
