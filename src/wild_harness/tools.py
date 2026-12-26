"""Built-in tools: files and shell, confined to the project folder where that is possible."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build"}
SECRET_NAMES = [
    ".env*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "id_*", ".npmrc", ".pypirc",
    ".netrc", ".git-credentials", "credentials*", "secrets*",
]  # fmt: skip
SECRET_DIRS = {".git", ".ssh", ".aws", ".azure", ".gnupg"}
MAX_FILE = 5_000_000
MAX_OUTPUT = 1_000_000
MAX_HITS = 200
SEARCH_TIME = 20  # seconds, for a pattern
NUMBERS = {"start", "count", "timeout", "context", "id"}


class ToolError(Exception):
    """A problem to report back to the AI."""


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, str]  # name -> description; a trailing "?" marks an optional one
    run: Callable[..., Awaitable[str]]
    listed: bool = True  # False for one the AI is told about only when it is of use


@dataclass(eq=False)
class Change:
    """What the AI's turn did to one file. None stands for no file."""

    path: Path
    name: str  # the path from the project folder
    before: bytes | None
    after: bytes | None
    folders: list[Path]  # made for a new file
    undone: bool = False
    told: bool = False  # whether the AI knows it as undone

    def switch(self) -> None:
        """Undo the change, or make it again. Raises OSError."""
        data = self.after if self.undone else self.before
        if data is None:
            self.path.unlink(missing_ok=True)
            for folder in self.folders:
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(data)
        self.undone = not self.undone

    def expected(self) -> bool:
        """Whether the file is as it was before or after this change, so nothing newer is lost."""
        now = self.path.read_bytes() if self.path.exists() else None
        return now in (self.before, self.after)


def decode(data: bytes) -> tuple[str, str]:
    """Text and its encoding. Older source files are often Latin-1, not UTF-8."""
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def _lead(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _words(line: str) -> str:
    return " ".join(line.split())


def _spaced(lines: list[str], old: list[str], new: list[str]) -> tuple[str, str] | None:
    """The same edit with as many blank lines between its lines as the file has.

    AIs and chat pages often drop or add blank lines. None if this gives no single place.
    """

    def full(part: list[str]) -> list[int]:
        return [i for i, line in enumerate(part) if line.strip()]

    there, wanted, result = full(lines), full(old), full(new)
    size = len(wanted)
    if size < 2 or wanted[0] or wanted[-1] != len(old) - 1:
        return None
    keys, sought = [_words(lines[i]) for i in there], [_words(old[i]) for i in wanted]
    places = [i for i in range(len(there) - size + 1) if keys[i : i + size] == sought]
    if len(places) != 1:
        return None
    at = there[places[0] : places[0] + size]
    gaps: dict[tuple[str, str, int], int] = {}
    out = [old[0]]
    for a, b, x, y in zip(wanted, wanted[1:], at, at[1:], strict=False):
        if gaps.setdefault((old[a], old[b], b - a), y - x) != y - x:
            return None
        out += [""] * (y - x - 1) + [old[b]]
    if out == old:
        return None
    fresh = new[: result[0] + 1] if result else new
    for a, b in zip(result, result[1:], strict=False):
        fresh += [""] * (gaps.get((new[a], new[b], b - a), b - a) - 1) + [new[b]]
    return "\n".join(out), "\n".join(fresh + (new[result[-1] + 1 :] if result else []))


def fit(text: str, old: str, new: str) -> str | None:
    """Make an edit whose old lines differ from the file only in spaces and tabs.

    Returns the new text, or None if that is not certain. Lines the edit keeps stay as they
    are in the file, and new lines are indented the way the file is.
    """
    lines, wanted = text.split("\n"), old.split("\n")
    if not any(w.strip() for w in wanted):
        return None
    keys, sought, size = [_words(x) for x in lines], [_words(w) for w in wanted], len(wanted)
    places = [i for i in range(len(lines) - size + 1) if keys[i : i + size] == sought]
    if not places and (edit := _spaced(lines, wanted, new.split("\n"))):
        return fit(text, *edit)
    if len(places) != 1:
        return None
    have = lines[places[0] : places[0] + size]
    kept, indents, widths = dict(zip(wanted, have, strict=True)), {}, []
    for w, h in kept.items():
        if w.strip():
            a, b = _lead(w), _lead(h)
            if indents.setdefault(a, b) != b:
                return None  # one indentation stands for two in the file
            for spaces, tabs in ((a, b), (b, a)):
                if spaces and tabs and not spaces.strip(" ") and not tabs.strip("\t"):
                    widths.append(len(spaces) // len(tabs))
    indents.setdefault("", "")
    width = max(widths, default=4) or 4
    tabs = any("\t" in _lead(h) for h in have)

    def indented(line: str) -> str:
        lead = _lead(line)
        if lead not in indents:
            known = max((k for k in indents if lead.startswith(k)), key=len)
            deep = lead[len(known) :].expandtabs(width)
            if tabs:
                deep = "\t" * (len(deep) // width) + " " * (len(deep) % width)
            return indents[known] + deep + line.lstrip()
        return indents[lead] + line.lstrip()

    result = [kept[n] if n in kept else indented(n) if n.strip() else n for n in new.split("\n")]
    return "\n".join(lines[: places[0]] + result + lines[places[0] + size :])


def closest(text: str, old: str) -> str:
    """The part of a file most like the lines looked for, so the AI can copy it."""
    lines, sought = text.split("\n"), [_words(w) for w in old.split("\n")]
    if len(lines) > 20_000 or len(sought) > 60:
        return ""
    keys = [_words(x) for x in lines]

    def score(i: int) -> int:
        return sum(
            bool(k) and k == s for k, s in zip(keys[i : i + len(sought)], sought, strict=False)
        )

    best = max(range(len(lines)), key=score)
    if not score(best):
        return ""
    return "\nThe closest part of the file is:\n" + "\n".join(lines[best : best + len(sought)])


def numbered(name: str, first: int, part: list[str], total: int) -> str:
    return f"{name}, lines {first}-{first + len(part) - 1} of {total}:\n" + "\n".join(part)


def pick_lines(lines: list[str], test: Callable[[str], object], context: int) -> tuple[str, int]:
    """The lines that pass a test, with their numbers and the lines around them."""
    hits = [i for i, line in enumerate(lines) if test(line)]
    out, last, marked = [], -1, set(hits)
    for hit in hits[:MAX_HITS]:
        for i in range(max(hit - context, last + 1), min(hit + context + 1, len(lines))):
            if context and out and i > last + 1:
                out.append("--")
            out.append(f"{i + 1}{':' if i in marked else '-'} {lines[i].rstrip()[:300]}")
            last = i
    return "\n".join(out), len(hits)


def file_filter(patterns: str) -> Callable[[Path], bool]:
    """Match files against patterns such as "*.vhd, rtl/*.v" or "**/*.{vhd,xdc}"."""
    while braces := re.search(r"([^\s,;{}]*)\{([^{}]*)\}([^\s,;{}]*)", patterns):
        each = ",".join(braces[1] + x.strip() + braces[3] for x in braces[2].split(","))
        patterns = patterns[: braces.start()] + each + patterns[braces.end() :]
    wanted = [p.replace("\\", "/").removeprefix("./").casefold()
              for p in re.split(r"[\s,;]+", patterns) if p]  # fmt: skip
    wanted += [p.removeprefix("**/") for p in wanted]

    def test(rel: Path) -> bool:
        names = (rel.name.casefold(), rel.as_posix().casefold())
        return not wanted or any(fnmatch.fnmatchcase(n, p) for n in names for p in wanted)

    return test


def is_secret(rel: Path) -> bool:
    name = rel.name.casefold()
    return any(fnmatch.fnmatchcase(name, p) for p in SECRET_NAMES) or any(
        part.casefold() in SECRET_DIRS for part in rel.parts
    )


def check_args(tool: Tool, args: dict) -> None:
    known = {p.rstrip("?") for p in tool.params}
    missing = [p for p in tool.params if not p.endswith("?") and p not in args]
    unknown = [a for a in args if a not in known]
    if missing or unknown:
        raise ToolError(
            f"{tool.name}: "
            + "; ".join(
                [f"missing argument {m}" for m in missing]
                + [f"unknown argument {u}" for u in unknown]
            )
        )
    for key, value in args.items():
        wanted = int if key in NUMBERS else bool if key == "regex" else str
        if wanted is int and isinstance(value, str) and value.strip().isdigit():
            args[key] = value = int(value)
        elif wanted is bool and str(value).casefold() in ("true", "false", "1", "0"):
            args[key] = str(value).casefold() in ("true", "1")
            continue
        if not isinstance(value, wanted) or isinstance(value, bool):
            raise ToolError(f"{tool.name}: {key} must be a {wanted.__name__}")


class ProjectTools:
    def __init__(self, root: Path, ui) -> None:
        self.root = root.resolve()
        self.ui = ui
        self.changes: dict[Path, Change] = {}  # what this turn has done so far
        self.saved: list[str] = []  # the names of the files saved since it was last cleared

    def take_changes(self) -> list[Change]:
        """The files changed since this was last called."""
        changes, self.changes = self.changes, {}
        return [c for c in changes.values() if c.before != c.after]

    def all(self) -> list[Tool]:
        return [
            Tool("list_files", "List files under a folder.",
                 {"path?": "folder, default the project", "files?": "name patterns, e.g. *.xdc"},
                 self.list_files),
            Tool("read_file", "Read a text file, or part of one.",
                 {"path": "file", "start?": "first line, from 1", "count?": "number of lines"},
                 self.read_file),
            Tool("search_files", "Find lines by text or pattern, ignoring case.",
                 {"text": "raw, what to find", "path?": "folder or file",
                  "files?": "name patterns, e.g. *.vhd, *.v", "context?": "lines around each",
                  "regex?": "true if text is a regular expression"}, self.search_files),
            Tool("edit_file", "Change part of an existing file. The old text must occur just once.",
                 {"path": "file", "old": "raw, whole lines as they are now",
                  "new": "raw, the replacement"}, self.edit_file),
            Tool("write_file", "Create a new file, or replace all of an existing one.",
                 {"path": "file", "content": "raw, the full text"}, self.write_file),
            Tool("run_command", "Run a shell command in the project folder.",
                 {"command": "raw, the command", "timeout?": "seconds, default 120"},
                 self.run_command),
        ]  # fmt: skip

    def _resolve(self, path: str) -> tuple[Path, Path]:
        """Return the real path and its project-relative form, refusing anything outside."""
        if "\0" in path or (os.name == "nt" and ":" in path.removeprefix(self.root.drive)):
            raise ToolError(f"Bad path: {path!r}")
        full = (self.root / path).resolve()  # follows symlinks, so they cannot escape
        if not full.is_relative_to(self.root):
            raise ToolError(f"{path} is outside the project folder.")
        return full, full.relative_to(self.root)

    def _load(self, full: Path, rel: Path) -> str:
        if not full.is_file():
            raise ToolError(
                f"No such file: {rel.as_posix()}. To create a new file, use write_file."
            )
        if full.stat().st_size > MAX_FILE:
            raise ToolError(f"{rel.as_posix()} is too large.")
        data = full.read_bytes()
        if b"\0" in data:
            raise ToolError(f"{rel.as_posix()} is not a text file.")
        return decode(data)[0]

    def _walk(self, start: Path):
        if start.is_file():
            yield start
            return
        for folder, dirs, files in os.walk(start):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                yield Path(folder, name)

    def names(self) -> list[str]:
        """All project files, as paths from the project folder."""
        return [f.relative_to(self.root).as_posix() for f in self._walk(self.root)]

    async def list_files(self, path: str = ".", files: str = "") -> str:
        full, rel = self._resolve(path)
        if not full.is_dir():
            raise ToolError(f"No such folder: {rel.as_posix()}")
        fits = file_filter(files)
        found = (f.relative_to(self.root) for f in self._walk(full))
        names = [f.as_posix() for f in found if fits(f)]
        shown = names[:1000]
        if len(names) > len(shown):
            shown.append(f"... and {len(names) - len(shown)} more")
        return "\n".join(shown) or ("No matches." if files else "(empty)")

    async def content(self, path: str) -> tuple[str, list[str]]:
        """A file's name and lines, for the website. Asks first if it may hold secrets."""
        full, rel = self._resolve(path)
        if is_secret(rel):
            refusal = await self.ui.approve(
                f"Send {rel.as_posix()} to the website? It may hold secrets."
            )
            if refusal:
                raise ToolError(refusal)
        return rel.as_posix(), self._load(full, rel).splitlines()

    async def read_file(self, path: str, start: int = 1, count: int = 0) -> str:
        name, lines = await self.content(path)
        first = max(start, 1)
        part = lines[first - 1 : first - 1 + count] if count > 0 else lines[first - 1 :]
        return numbered(name, first, part, len(lines))

    async def search_files(
        self, text: str, path: str = ".", files: str = "", context: int = 0, regex: bool = False
    ) -> str:
        what = dict(text=text, path=path, files=files, context=context, regex=regex)
        if not regex:
            return await asyncio.to_thread(self.find, **what)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", f"{__package__}.search",
            cwd=Path(__file__).parents[1],  # never the project, whose files could be run then
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )  # fmt: skip
        try:
            request = json.dumps(what | {"root": str(self.root)}).encode()
            out, problem = await asyncio.wait_for(proc.communicate(request), SEARCH_TIME)
        except TimeoutError:
            raise ToolError(
                "The search took too long. Use a simpler pattern, plain text or fewer files."
            ) from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise ToolError(f"The search failed: {_printed(problem)[-300:]}")
        answer = json.loads(out)
        if "error" in answer:
            raise ToolError(answer["error"])
        return answer["found"]

    def find(self, text: str, path: str, files: str, context: int, regex: bool) -> str:
        if not text:
            raise ToolError("text is empty.")
        full, _ = self._resolve(path)
        needle, fits, context = text.casefold(), file_filter(files), min(max(context, 0), 10)
        if regex:
            try:
                # In JSON, \\b stands for a backspace, which nobody looks for in source files.
                test = re.compile(text.replace("\b", r"\b"), re.IGNORECASE).search
            except re.error as e:
                raise ToolError(f"The pattern is not a valid regular expression: {e}") from None
        else:

            def test(line: str) -> bool:
                return needle in line.casefold()

        out, shown, more, others = [], 0, 0, 0
        for file in self._walk(full):
            rel = file.relative_to(self.root)
            if not fits(rel):
                continue
            try:
                real, real_rel = self._resolve(str(rel))
                if is_secret(rel) or is_secret(real_rel):
                    continue
                lines = self._load(real, real_rel).splitlines()
            except (ToolError, OSError):
                continue
            part, count = pick_lines(lines, test, context)
            if count and shown < MAX_HITS:
                out.append(f"{rel.as_posix()}\n{part}")
                shown += min(count, MAX_HITS)
                more += max(count - MAX_HITS, 0)
            elif count:
                more, others = more + count, others + 1
        if more:
            out.append(f"... and {more} more matches, {others} more files. Narrow the search.")
        return "\n\n".join(out) or "No matches."

    async def _save(self, full: Path, rel: Path, before: str | None, after: str) -> str:
        name = rel.as_posix()
        if ".git" in (p.casefold() for p in rel.parts):
            raise ToolError("Files inside .git cannot be changed.")
        if before == after:
            return f"{name} already has that content."
        encoding = "utf-8" if before is None else decode(full.read_bytes())[1]
        try:
            data = after.encode(encoding)
        except UnicodeEncodeError as e:
            raise ToolError(
                f"{name} is stored as Latin-1, which has no {after[e.start]!r}. Use another one."
            ) from None
        verb = "Create" if before is None else "Change"
        refusal = await self.ui.approve(
            f"{verb} {name}?", always_key="edit", change=(full, before or "", after)
        )
        if refusal:
            raise ToolError(refusal)
        # The user may have edited the file while deciding; never overwrite that.
        if (self._load(full, rel) if full.exists() else None) != before:
            raise ToolError(f"{name} changed in the meantime. Read it again.")
        old = full.read_bytes() if full.exists() else None
        folders = [p for p in full.parents if not p.exists()]
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
        first = self.changes.setdefault(full, Change(full, name, old, data, folders))
        first.after = data
        self.saved.append(name)
        return f"{name} saved."

    async def edit_file(self, path: str, old: str, new: str) -> str:
        full, rel = self._resolve(path)
        before = self._load(full, rel)
        crlf = "\r\n" in before
        text = before.replace("\r\n", "\n")
        old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
        found = text.count(old) if old else 0
        after = text.replace(old, new) if found == 1 else None if found else fit(text, old, new)
        if after is None:
            raise ToolError(
                f"@@old occurs {found} times in {rel.as_posix()}; it must occur exactly once. "
                "Copy the text exactly as it is in the file, with more lines if needed."
                + ("" if found else closest(text, old))
            )
        # Mixed line endings would change on lines the edit never touched, so refuse those.
        if crlf and text.replace("\n", "\r\n") != before:
            raise ToolError(f"{rel.as_posix()} mixes line endings; use write_file instead.")
        return await self._save(full, rel, before, after.replace("\n", "\r\n") if crlf else after)

    async def write_file(self, path: str, content: str) -> str:
        full, rel = self._resolve(path)
        if full.is_dir():
            raise ToolError(f"{rel.as_posix()} is a folder.")
        before = self._load(full, rel) if full.exists() else None
        after = content.replace("\r\n", "\n")
        if after and not after.endswith("\n"):
            after += "\n"
        if before and "\r\n" in before:
            after = after.replace("\n", "\r\n")
        return await self._save(full, rel, before, after)

    async def run_command(self, command: str, timeout: int = 120) -> str:
        refusal = await self.ui.approve("Run this command?", command)
        if refusal:
            raise ToolError(refusal)
        return await run_shell(command, self.root, min(max(timeout, 1), 1800))


async def run_shell(command: str, cwd: Path, timeout: float) -> str:
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    out = bytearray()

    async def collect() -> None:
        while part := await proc.stdout.read(65536):
            out.extend(part)
            del out[:-MAX_OUTPUT]  # errors are usually at the end
        await proc.wait()

    try:
        await asyncio.wait_for(collect(), timeout)
    except TimeoutError:
        raise ToolError(
            f"Stopped: still running after {timeout} seconds. Its output so far:\n{_printed(out)}"
        ) from None
    finally:  # also runs when the user presses Ctrl+C
        if proc.returncode is None:
            await _kill_tree(proc)
    return f"Exit code {proc.returncode}\n" + _printed(out)


def _printed(out: bytes | bytearray) -> str:
    try:
        text = out.decode("utf-8")
    except UnicodeDecodeError:  # older Windows programs use the console's own encoding
        text = out.decode("oem" if os.name == "nt" else "latin-1", "replace")
    return tidy(text)


def tidy(text: str) -> str:
    """Leave out what a console does not keep on show: colours, progress and repeated lines."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text).replace("\r\n", "\n")
    lines, times = [], 1
    for line in [*(x.rstrip("\r").rpartition("\r")[2] for x in text.split("\n")), None]:
        if lines and line == lines[-1] and line.strip():
            times += 1
            continue
        if times > 2:
            lines.append(f"[the line above came {times} times]")
        elif times == 2:
            lines.append(lines[-1])
        times = 1
        if line is not None:
            lines.append(line)
    return "\n".join(lines)


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await proc.wait()
