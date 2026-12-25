"""Files and lines that go along with a request, so the AI need not ask to read them."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .tools import ToolError

# "@name" or @"name with spaces", but not an e-mail address or Verilog's @(posedge clk).
_AT = re.compile(r'(?<![\w@])@(?:"([^"\n]+)"|([\w./\\-][^\s"\'`,;()\[\]]*))')
_NAME = re.compile(r"[\w./\\-]*\w\.\w+")
MOST_NAMED = 3


@dataclass
class Part:
    """A file, or some lines of it."""

    path: Path
    start: int = 0  # the first line, from 1; 0 for the whole file
    lines: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        if not self.start:
            return self.path.name
        last = self.start + len(self.lines) - 1
        where = f"line {last}" if last == self.start else f"lines {self.start}-{last}"
        return f"{self.path.name}, {where}"

    def find_in(self, lines: list[str]) -> tuple[int, list[str]]:
        """Where the lines are now, as the file may have changed since they were chosen."""
        size = len(self.lines)
        if not self.start:
            return 1, lines
        if lines[self.start - 1 : self.start - 1 + size] != self.lines:
            places = [i for i in range(len(lines)) if lines[i : i + size] == self.lines]
            if len(places) == 1:
                return places[0] + 1, self.lines
        return self.start, lines[self.start - 1 : self.start - 1 + size]


def matches(name: str, names: list[str]) -> list[str]:
    """Project files with this path, or whose path ends in it."""
    key = name.replace("\\", "/").removeprefix("./").casefold()
    exact = [n for n in names if n.casefold() == key]
    return exact or [n for n in names if n.casefold().endswith("/" + key)]


def mentioned(text: str, names: list[str]) -> tuple[list[str], list[str]]:
    """Files asked for with @, and files whose name is simply in the text."""
    asked, named = [], []
    by_name = defaultdict(list)  # a project can hold tens of thousands of files
    for path in names:
        by_name[path.rpartition("/")[2].casefold()].append(path)

    def find(name: str) -> list[str]:
        last = name.replace("\\", "/").rpartition("/")[2]
        return matches(name, by_name.get(last.casefold(), []))

    def found(match: re.Match) -> str:
        name = match[1] or match[2]
        files = find(name)
        if not files and (short := name.rstrip(".:!?")) != name:
            name, files = short, find(short)
        if len(files) > 1:
            shown = ", ".join(files[:5]) + (", ..." if len(files) > 5 else "")
            raise ToolError(f"@{name} could be {shown}. Type more of its path.")
        if files:
            asked.append(files[0])
        elif match[1] or re.search(r"[./\\]", name):  # others, such as @posedge, are just text
            raise ToolError(f"There is no file {name} in the project.")
        return " "

    for word in _NAME.findall(_AT.sub(found, text)):
        files = find(word)
        if len(files) == 1:
            named.append(files[0])
    asked = list(dict.fromkeys(asked))
    return asked, [n for n in dict.fromkeys(named) if n not in asked][:MOST_NAMED]
