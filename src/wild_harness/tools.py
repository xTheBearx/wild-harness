"""Built-in tools: files and shell, confined to the project folder where that is possible."""

from __future__ import annotations

import asyncio
import fnmatch
import os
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


class ToolError(Exception):
    """A problem to report back to the AI."""


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, str]  # name -> description; a trailing "?" marks an optional one
    run: Callable[..., Awaitable[str]]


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
        wanted = int if key in ("start", "count", "timeout") else str
        if not isinstance(value, wanted) or isinstance(value, bool):
            raise ToolError(f"{tool.name}: {key} must be a {wanted.__name__}")


class ProjectTools:
    def __init__(self, root: Path, ui) -> None:
        self.root = root.resolve()
        self.ui = ui

    def all(self) -> list[Tool]:
        return [
            Tool("list_files", "List files under a folder.",
                 {"path?": "folder, default the project"}, self.list_files),
            Tool("read_file", "Read a text file, or part of one.",
                 {"path": "file", "start?": "first line, from 1", "count?": "number of lines"},
                 self.read_file),
            Tool("search_files", "Find lines containing exact text, ignoring case.",
                 {"text": "text to find", "path?": "folder or file"}, self.search_files),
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
        try:
            return full.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError(f"{rel.as_posix()} is not UTF-8 text.") from None

    def _walk(self, start: Path):
        if start.is_file():
            yield start
            return
        for folder, dirs, files in os.walk(start):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                yield Path(folder, name)

    async def list_files(self, path: str = ".") -> str:
        full, rel = self._resolve(path)
        if not full.is_dir():
            raise ToolError(f"No such folder: {rel.as_posix()}")
        names = [f.relative_to(self.root).as_posix() for f in self._walk(full)]
        shown = names[:1000]
        if len(names) > len(shown):
            shown.append(f"... and {len(names) - len(shown)} more")
        return "\n".join(shown) or "(empty)"

    async def read_file(self, path: str, start: int = 1, count: int = 0) -> str:
        full, rel = self._resolve(path)
        if is_secret(rel):
            refusal = await self.ui.approve(
                f"Send {rel.as_posix()} to the website? It may hold secrets."
            )
            if refusal:
                raise ToolError(refusal)
        lines = self._load(full, rel).splitlines()
        first = max(start, 1)
        part = lines[first - 1 : first - 1 + count] if count > 0 else lines[first - 1 :]
        last = first + len(part) - 1
        return f"{rel.as_posix()}, lines {first}-{last} of {len(lines)}:\n" + "\n".join(part)

    async def search_files(self, text: str, path: str = ".") -> str:
        if not text:
            raise ToolError("text is empty.")
        full, _ = self._resolve(path)
        needle, hits = text.casefold(), []
        for file in self._walk(full):
            rel = file.relative_to(self.root)
            try:
                real, real_rel = self._resolve(str(rel))
                if is_secret(rel) or is_secret(real_rel):
                    continue
                body = self._load(real, real_rel)
            except (ToolError, OSError):
                continue
            for number, line in enumerate(body.splitlines(), 1):
                if needle in line.casefold():
                    hits.append(f"{rel.as_posix()}:{number}: {line.strip()[:200]}")
                    if len(hits) >= 200:
                        return "\n".join([*hits, "... stopped at 200 matches"])
        return "\n".join(hits) or "No matches."

    async def _save(self, full: Path, rel: Path, before: str | None, after: str) -> str:
        name = rel.as_posix()
        if ".git" in (p.casefold() for p in rel.parts):
            raise ToolError("Files inside .git cannot be changed.")
        if before == after:
            return f"{name} already has that content."
        verb = "Create" if before is None else "Change"
        refusal = await self.ui.approve(
            f"{verb} {name}?", always_key="edit", change=(full, before or "", after)
        )
        if refusal:
            raise ToolError(refusal)
        # The user may have edited the file while deciding; never overwrite that.
        if (self._load(full, rel) if full.exists() else None) != before:
            raise ToolError(f"{name} changed in the meantime. Read it again.")
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(after.encode("utf-8"))
        return f"{name} saved."

    async def edit_file(self, path: str, old: str, new: str) -> str:
        full, rel = self._resolve(path)
        before = self._load(full, rel)
        crlf = "\r\n" in before
        text = before.replace("\r\n", "\n")
        old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
        found = text.count(old) if old else 0
        if found != 1:
            raise ToolError(
                f"@@old occurs {found} times in {rel.as_posix()}; it must occur exactly once. "
                "Read the file again and copy the text exactly, with more lines if needed."
            )
        after = text.replace(old, new)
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
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        raise ToolError(f"Stopped: still running after {timeout} seconds.") from None
    finally:  # also runs when the user presses Ctrl+C
        if proc.returncode is None:
            await _kill_tree(proc)
    return f"Exit code {proc.returncode}\n" + out.decode("utf-8", "replace")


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
