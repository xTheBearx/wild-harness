"""Checks and simulates VHDL and Verilog with hcomp, the program of hdl-compile.

The user has hcomp and says in Settings where it is. Here are the files that belong together
found, and what hcomp says is put into few words: a website takes only short messages.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .record import note
from .sites import home
from .tools import Tool, ToolError, _kill_tree, decode, file_filter, is_secret, tidy

VHDL = {".vhd", ".vhdl", ".vht"}
VERILOG = {".v", ".sv"}
HEADERS = {".vh", ".svh"}
STANDARDS = {"93": "VHDL-93", "02": "VHDL-2002", "08": "VHDL-2008", "19": "VHDL-2019"}
# Folders in which FPGA tools keep what they made from the sources.
MADE = (".cache", ".gen", ".hw", ".ip_user_files", ".runs", ".sim", "incremental_db", "xsim.dir")
CHECK_TIME = 30
RUN_TIME = 60
LONGEST_COMMAND = 30_000  # Windows takes 32,767 characters
MANY_ERRORS = 1000  # a run with so many is ended

UNITS = {"fs": 1, "ps": 10**3, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15, "sec": 10**15}


@dataclass
class HdlSettings:
    hcomp: str = ""  # where the program is; "" for none
    standard: str = "08"
    check_edits: bool = True

    @staticmethod
    def file() -> Path:
        return home() / "hdl.json"

    @classmethod
    def load(cls) -> HdlSettings:
        try:
            data = json.loads(cls.file().read_text(encoding="utf-8"))
            known = {k: v for k, v in data.items() if type(v) is type(getattr(cls(), k, None))}
        except (OSError, ValueError, AttributeError):
            return cls()
        settings = cls(**known)
        if settings.standard not in STANDARDS:
            settings.standard = cls.standard
        return settings

    def save(self) -> None:
        self.file().parent.mkdir(parents=True, exist_ok=True)
        self.file().write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


def _ask(path: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [path, *args], capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )  # fmt: skip


def program_version(path: str) -> str:
    """What the program calls itself. Raises ValueError if it is not hcomp."""
    program = Path(path)
    if not program.is_absolute() or not program.is_file():
        raise ValueError(f"There is no program at {path}.")
    try:
        said = _ask(path, "--version").stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"{program.name} could not be started: {e}.") from e
    if not said.startswith("hdl-compile "):
        raise ValueError(f"{program.name} is not hcomp, the program of hdl-compile.")
    return said.split("\n")[0]


def has_server(path: str) -> bool:
    """Whether it can also be an MCP server, as versions after 0.1.5 can."""
    try:
        return _ask(path, "mcp", "--help").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --- which files belong together ------------------------------------------------------


@dataclass(eq=False)
class Source:
    name: str  # the path from the project folder
    vhdl: bool
    units: set[str] = field(default_factory=set)  # entities, packages, modules ... it declares
    tops: set[str] = field(default_factory=set)  # those of them that can be simulated
    parts: set[str] = field(default_factory=set)  # those it has a body or an architecture of
    words: set[str] = field(default_factory=set)
    members: set[tuple[str, str]] = field(default_factory=set)  # (library, unit) it names
    includes: set[str] = field(default_factory=set)  # "" for one that a macro names


_VHDL_NOISE = re.compile(r'"(?:[^"\n]|"")*"|--[^\n]*|/\*.*?\*/', re.DOTALL)
_VERILOG_NOISE = re.compile(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_VHDL_UNIT = re.compile(
    r"\b(?:entity|package|context|configuration)\s+(?!body\b)(\w+)\s+(?:is|of)\b"
)
_VHDL_PART = re.compile(r"\b(?:architecture\s+\w+\s+of|package\s+body)\s+(\w+)\s+is\b")
_VERILOG_UNIT = re.compile(
    r"(?<!virtual )\b(?:module|macromodule|interface|package|program|primitive)\s+"
    r"(?:automatic\s+|static\s+)?(?!class\b)(\w+)"
)
_INCLUDE = re.compile(r'`include\s*(?:"([^"\n]+)")?')


def without_noise(text: str, vhdl: bool, strings: bool = False) -> str:
    """The code without comments and (unless asked for) strings, each line where it was."""
    noise = _VHDL_NOISE if vhdl else _VERILOG_NOISE
    return noise.sub(
        lambda m: m[0] if strings and m[0][0] == '"' else " " + "\n" * m[0].count("\n"), text
    )


def read_source(name: str, text: str) -> Source:
    vhdl = Path(name).suffix.lower() in VHDL
    code = without_noise(text, vhdl).casefold()
    source = Source(name, vhdl, words=set(re.findall(r"\w+", code)))
    if vhdl:
        source.units = set(_VHDL_UNIT.findall(code))
        source.tops = set(re.findall(r"\b(?:entity|configuration)\s+(\w+)\s+(?:is|of)\b", code))
        source.parts = set(_VHDL_PART.findall(code))
        lists = re.findall(r"\blibrary\s+([\w\s,]+);", code)
        libraries = {n for x in lists for n in re.split(r"[\s,]+", x)} - {"ieee", "std", ""}
        pairs = re.findall(r"\b(\w+)\s*\.\s*(\w+)", code)
        source.members = {p for p in pairs if p[0] in libraries | {"work"}}
    else:
        source.units = set(_VERILOG_UNIT.findall(code))
        source.tops = set(re.findall(r"\bmodule\s+(?:automatic\s+|static\s+)?(\w+)", code))
        kept = without_noise(text, vhdl, strings=True)
        source.includes = {x.replace("\\", "/") for x in _INCLUDE.findall(kept)}
    return source


def _near(name: str, other: str) -> int:
    """How many folders two files have in common, less those between them."""
    a, b = name.split("/")[:-1], other.split("/")[:-1]
    same = len(os.path.commonprefix([a, b]))
    return 3 * same - len(a) - len(b)


@dataclass
class Together:
    """Files to be given to hcomp at once."""

    libraries: list[tuple[str, list[str]]]  # that of the first file asked for is the last
    folders: list[str]  # with files to include
    names: set[str]  # all of them, included ones too


class Index:
    """The HDL files of the project, and what each declares and names."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sources: dict[str, Source] = {}
        self._read: dict[str, tuple[tuple[int, int], Source]] = {}
        self._units: dict[str, list[Source]] = {}
        self._parts: dict[str, list[Source]] = {}

    def refresh(self, names: Iterable[str]) -> None:
        """Read the files that changed since the last time."""
        read = {}
        for name in names:
            path = Path(name)
            if path.suffix.lower() not in VHDL | VERILOG | HEADERS:
                continue
            if any(p.lower().endswith(MADE) for p in path.parts[:-1]):
                continue
            try:
                full = self.root / path
                if full.is_symlink() and not full.resolve().is_relative_to(self.root):
                    continue
                info = full.stat()
                stamp = (info.st_mtime_ns, info.st_size)
                if (old := self._read.get(name)) and old[0] == stamp:
                    read[name] = old
                elif info.st_size < 5_000_000:
                    text = decode(full.read_bytes())[0]
                    read[name] = (stamp, read_source(name, text))
            except OSError:
                continue
        self.fill({name: source for name, (_, source) in read.items()})
        self._read = read

    def fill(self, sources: dict[str, Source]) -> None:
        self.sources = sources
        units, parts = defaultdict(list), defaultdict(list)
        for source in sources.values():
            for unit in source.units:
                units[unit].append(source)
            for unit in source.parts:
                parts[unit].append(source)
        self._units, self._parts = dict(units), dict(parts)

    def _nearest(self, unit: str, name: str) -> Source | None:
        """The file that declares the unit: of copies, the one closest to the file that asks."""
        found = self._units.get(unit, [])
        return max(found, key=lambda s: (_near(s.name, name), s.name), default=None)

    def declaring(self, unit: str) -> Source | None:
        """The file with this entity or module."""
        source = self._nearest(unit.casefold(), "")
        return source if source and unit.casefold() in source.tops else None

    def _included(self, source: Source) -> list[tuple[Source | None, str]]:
        """The files a file includes, each with the folder its name starts from."""
        out = []
        for wanted in source.includes:
            wanted = os.path.normpath(wanted).replace("\\", "/")
            fits = [n for n in self.sources if n == wanted or n.endswith("/" + wanted)]
            if fits:
                name = max(fits, key=lambda n: (_near(n, source.name), n))
                out.append((self.sources[name], name[: -len(wanted)].rstrip("/") or "."))
        return out

    def foreign(self, names: Iterable[str]) -> str:
        """An included file that hcomp would read, though the AI may not see it unasked."""
        for name in names:
            source = self.sources[name]
            known = {file.name for file, _ in self._included(source)}
            for wanted in source.includes:
                if not wanted:
                    return f"{name} includes a file that a macro names"
                for start in (self.root, (self.root / name).parent):
                    file = Path(os.path.normpath(start / wanted))
                    if not file.is_file():
                        continue
                    if not file.resolve().is_relative_to(self.root):
                        return f"{name} includes {wanted}, which is outside the project folder"
                    inside = file.relative_to(self.root)
                    if inside.as_posix() not in known and is_secret(inside):
                        return f"{name} includes {wanted}, which may hold secrets"
        return ""

    def users(self, names: Iterable[str]) -> list[str]:
        """The files that use what these declare."""
        out = []
        for name in names:
            if not (source := self.sources.get(name)):
                continue
            declared = source.units | source.parts
            for other in self.sources.values():
                uses = any(self._nearest(u, other.name) is source for u in declared & other.words)
                bodies = (source.parts - source.units) & other.units
                if other is not source and (
                    uses or bodies or any(s is source for s, _ in self._included(other))
                ):
                    out.append(other.name)
        return list(dict.fromkeys(out))

    def together(self, names: list[str]) -> Together:
        """These files with every file they need."""
        first = names[0]
        chosen: dict[str, Source] = {}
        found: dict[str, Source] = {}
        included: set[str] = set()
        folders: dict[str, None] = {}
        waiting = [self.sources[n] for n in names if n in self.sources]
        for source in waiting:
            for unit in source.units:
                chosen.setdefault(unit, source)
        while waiting:
            source = waiting.pop(0)
            if source.name in found:
                continue
            found[source.name] = source
            for file, folder in self._included(source):
                folders[folder] = None
                included.add(file.name)
                waiting.append(file)
            for unit in sorted(source.words & (self._units.keys() | self._parts.keys())):
                if unit not in chosen and (near := self._nearest(unit, first)):
                    chosen[unit] = near
                main = chosen.get(unit)
                if main and main.name not in found:
                    waiting.append(main)
                bodies = [s for s in self._parts.get(unit, []) if s is main or unit not in s.units]
                close = max(
                    (_near(s.name, main.name if main else first) for s in bodies), default=0
                )
                waiting += [
                    s for s in bodies if _near(s.name, main.name if main else first) == close
                ]
        used = [s for s in found.values() if s.name not in included
                and Path(s.name).suffix.lower() not in HEADERS]  # fmt: skip
        used.sort(key=lambda s: not s.vhdl and "package" not in s.words)
        placed = self._placed(used)
        last = min(placed.get(first, ["work"]), key=lambda x: x != "work")
        libraries = defaultdict(list)
        for source in used:
            for library in placed[source.name]:
                libraries[library].append(source.name)
        order = sorted(libraries, key=lambda x: (x == last, x == "work", x))
        return Together([(x, libraries[x]) for x in order], list(folders), set(found))

    @staticmethod
    def _placed(sources: list[Source]) -> dict[str, list[str]]:
        """The libraries of each file: those it is named in, else work."""
        places: dict[str, set[str]] = defaultdict(set)
        units = defaultdict(list)
        for source in sources:
            for unit in source.units | source.parts:
                units[unit].append(source)
        waiting = [(s, lib) for x in sources for lib, u in x.members if lib != "work"
                   for s in units[u]]  # fmt: skip

        def place() -> None:
            while waiting:
                source, library = waiting.pop()
                if library in places[source.name]:
                    continue
                places[source.name].add(library)
                for lib, unit in source.members:  # work is the library a file itself is in
                    if lib == "work":
                        waiting.extend((s, library) for s in units[unit])

        place()
        waiting += [(s, "work") for s in sources if not places[s.name]]
        place()
        return {name: sorted(libs) for name, libs in places.items()}


# --- errors of the compiler -----------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    file: str
    line: int
    column: int
    error: bool  # not a warning
    text: str


@dataclass
class Look:
    """What a compilation of some files found."""

    files: list[str]  # those asked for and those that use them
    problems: list[Problem]


_NO_LIBRARY = re.compile(r"library (\w+) is not found")
_NO_MODULE = re.compile(r"(\S+) is not a module, an interface or a program that the files declare")
_FOLLOWS = re.compile(r"is not declared|is not a library or a package|is not a package of")


def unclear(problems: list[Problem]) -> tuple[list[Problem], list[Problem], list[str]]:
    """Set apart what may only come from a library that is not in the project, such as the
    vendor's. Returns the plain problems, the unclear ones, and the names that are missing."""
    libraries = defaultdict(set)
    for p in problems:
        if found := _NO_LIBRARY.fullmatch(p.text):
            libraries[p.file].add(found[1])
    plain, doubt, missing = [], [], set()
    for p in problems:
        if module := _NO_MODULE.fullmatch(p.text):
            missing.add(f"module {module[1]}")
        elif p.file in libraries and (_NO_LIBRARY.fullmatch(p.text) or _FOLLOWS.search(p.text)):
            missing |= {f"library {x}" for x in libraries[p.file]}
        else:
            plain.append(p)
            continue
        doubt.append(p)
    return plain, doubt, sorted(missing)


def listed(problems: list[Problem], line_of: Callable[[str, int], str], limit: int = 12) -> str:
    """One line for each kind of problem in a file, and the source line under it."""
    groups: dict[tuple, list[Problem]] = defaultdict(list)
    for p in sorted(problems, key=lambda p: (not p.error, p.file, p.line)):
        groups[p.file, p.error, p.text].append(p)
    out = []
    for (file, error, text), same in list(groups.items())[:limit]:
        lines = list(dict.fromkeys(p.line for p in same))
        also = f" (also in line {', '.join(map(str, lines[1:8]))})" if lines[1:] else ""
        kind = "" if error else "warning: "
        out.append(f"{file}:{same[0].line}:{same[0].column}: {kind}{text}{also}")
        if source := line_of(file, same[0].line).strip():
            out.append(f"    {source[:110]}")
    if len(groups) > limit:
        out.append(f"... and {len(groups) - limit} more kinds of problems")
    return "\n".join(out)


def count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


# --- what a run says ------------------------------------------------------------------


def femto(text: str) -> int:
    """A time such as "1.5 us" in femtoseconds."""
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-z]+)", text.strip().lower())
    if not found or found[2] not in UNITS:
        raise ValueError(text)
    whole, _, part = found[1].partition(".")
    unit = UNITS[found[2]]
    return int(whole) * unit + int(part or 0) * unit // 10 ** len(part)


def readable(fs: int) -> str:
    """Femtoseconds as a time with the largest unit that leaves a short number."""
    name = next((n for n in ("s", "ms", "us", "ns", "ps") if fs and fs >= UNITS[n]), "fs")
    number = f"{fs / UNITS[name]:.6f}".rstrip("0").rstrip(".") if fs else "0"
    return f"{number} {name if fs else 'ns'}"


@dataclass
class Said:
    """A report of the design while it ran."""

    kind: str  # note, warning, error or failure
    file: str
    line: int
    text: str
    at: int | None = None  # in femtoseconds
    scope: str = ""

    def __str__(self) -> str:
        when = "" if self.at is None else f"{readable(self.at)}, "
        return f"{when}{self.file}:{self.line}: {self.text or 'the assertion failed'}"


_VHDL_SAID = re.compile(
    r"(.+?):(\d+):\d+:@([\d.]+\s*[munpf]?s):\(\w+ (note|warning|error|failure)\): ?(.*)"
)
_VERILOG_SAID = re.compile(r"(ERROR|FATAL|WARNING|INFO): (.+?):(\d+): ?(.*)")
_VERILOG_TIME = re.compile(r"\s+Time: (\d+)\s+Scope: (\S+)\s*")
_FINISHED = re.compile(r"simulation (?:finished|stopped) @(\S+)(?: with status \d+)?")
_STOPPED = re.compile(r"(?:ghdl:info: )?simulation stopped by --stop-time @(.+)")
_CALLED = re.compile(r".+:\d+: \$(?:finish|stop) called at (\d+) \((\d+)(\w+)\)")
_BROKE = re.compile(r"(?:ghdl:error|hcomp(?: sim)?): (?:error: )?(.*)")
_CHATTER = re.compile(
    r"  instance: /.*|\*\* VVP Stop.*|> \*\* Continue \*\*|\*\* Flushing output.*"
    r"|\*\* Current simulation time.*"
)
_KINDS = {"ERROR": "error", "FATAL": "failure", "WARNING": "warning", "INFO": "note"}
_FAIL_WORD = re.compile(
    r"\b(?:FAIL|FAILED|FAILURE|MISMATCH)\b|(?<![\w-])ERROR\s*[:!]|^\W*(?i:error|fail\w*|mismatch)\b"
)
_FAIL_NONE = re.compile(
    r"\b(?:0|no|zero|without)\s+(?:\w+\s+)?(?:fail\w*|errors?|mismatch\w*)"
    r"|\b(?:fail\w*|errors?|mismatch\w*)(?:\s+\w+)?\s*[:=]\s*0\b",
    re.IGNORECASE,
)
_THE_END = re.compile(
    r"\b(?:end of|end)\s+(?:the\s+)?(?:simulation|sim|test\w*)\b"
    r"|\b(?:simulation|sim|tests?|testbench|all)\b.*\b(?:done|over|ended|finished|completed?|passed)\b",
    re.IGNORECASE,
)


class Transcript:
    """Reads what a run prints, line by line, and keeps what matters of it."""

    def __init__(self, unit_of: Callable[[str], int] = lambda _: UNITS["s"]) -> None:
        self.unit_of = unit_of  # of the times that Verilog prints for a file, in femtoseconds
        self.counts = dict.fromkeys(("note", "warning", "error", "failure"), 0)
        self.errors: list[Said] = []
        self.last: Said | None = None  # the last error
        self.log: list[str] = []  # all of it but the times
        self.printed: list[str] = []
        self.claims: list[str] = []  # printed lines that speak of a failure
        self.library = 0  # warnings of the IEEE packages
        self.broke: list[str] = []
        self.end: int | None = None
        self.stopped = False  # by the time to stop
        self._open: Said | None = None  # its time is on the next line

    def take(self, line: str) -> bool:
        """Returns whether to go on."""
        line = line.rstrip()
        if self._open and (found := _VERILOG_TIME.fullmatch(line)):
            self._open.at = int(found[1]) * self.unit_of(self._open.file)
            self._open.scope, self._open = found[2], None
        elif found := _VHDL_SAID.fullmatch(line):
            self._add(Said(found[4], found[1], int(found[2]), found[5], femto(found[3])))
        elif found := _VERILOG_SAID.fullmatch(line):
            self._open = Said(_KINDS[found[1]], found[2], int(found[3]), found[4])
            self._add(self._open)
        elif found := _FINISHED.fullmatch(line):
            self.end = femto(found[1])
        elif found := _STOPPED.fullmatch(line):
            self.end, self.stopped = femto(found[1]), True
        elif found := _CALLED.fullmatch(line):
            self.end = int(found[1]) * int(found[2]) * UNITS.get(found[3], 1)
        elif found := _BROKE.fullmatch(line):
            if found[1] not in ("simulation failed", "assertion failed"):
                self.broke.append(found[1])
        elif line.strip() and not _CHATTER.fullmatch(line):
            self._print(line)
        return self.counts["error"] + self.counts["failure"] < MANY_ERRORS

    def _add(self, said: Said) -> None:
        if re.search(r"[/\\]src[/\\]ieee", said.file) and said.kind in ("note", "warning"):
            self.library += 1
            return
        said.file = said.file.replace("\\", "/")
        self.counts[said.kind] += 1
        if said.kind in ("error", "failure"):
            self.last = said
            self.log.append(str(said))
            if len(self.errors) < 20:
                self.errors.append(said)
        else:
            self._print("warning: " * (said.kind == "warning") + said.text)

    def _print(self, line: str) -> None:
        line = line[:200]
        self.log.append(line)
        self.printed.append(line)
        if len(self.claims) < 20 and _FAIL_WORD.search(line) and not _FAIL_NONE.search(line):
            self.claims.append(line)
        for lines in (self.log, self.printed):
            if len(lines) > 3000:
                del lines[500:1500]

    def only_the_end(self) -> bool:
        """Whether the one failure is how the bench ends itself, as in "report "end of test"
        severity failure"."""
        return (
            len(self.errors) == self.counts["failure"] == 1
            and not self.claims
            and bool(_THE_END.search(self.errors[0].text))
            and not _FAIL_WORD.search(self.errors[0].text)
        )


def shown_lines(lines: list[str], limit: int = 14) -> str:
    if len(lines) > limit + 1:
        cut = len(lines) - limit
        lines = [*lines[: limit // 2], f"[{cut} more lines]", *lines[-(limit - limit // 2) :]]
    return "\n".join(f"  {x}" for x in lines)


# --- why a value is what it is --------------------------------------------------------

_VHDL_WORDS = set(
    """assert report severity error failure warning note if elsif then else and or not xor nand nor
    xnor when to downto others is in out true false integer image unsigned signed std_logic_vector
    to_integer to_unsigned to_signed to_hstring to_string time now resize rising_edge falling_edge
    abs mod rem sll srl natural""".split()
)
_VHDL_ALARM = re.compile(
    r"\bassert\s*\(?\s*false\b[^;]*?\bseverity\s+(?:error|failure)\b"
    r"|\breport\b[^;]*?\bseverity\s+(?:error|failure)\b"
)
_VERILOG_ALARM = re.compile(
    r"\$(?:error|fatal)\b|`uvm_(?:error|fatal)\b|\$display\w*\s*\(\s*\"([^\"]*)"
)
_BRANCH = re.compile(r"(?<!\bend )\b(?:els)?if\b")
_START = re.compile(r"\b(?:process|procedure|function|initial|always\w*|task)\b")
_CHECK_CALL = re.compile(
    r"(?<!procedure )(?<!function )(?<!task )\b(?:check|affirm|expect|verify)\w*\s*\("
)
_TOP_LEVEL = r"\b(?:initial|always\w*|assign|task|function|endmodule|generate)\b"
_VHDL_BLOCK = re.compile(
    r"(?<!end )(?<!postponed )\b(process|procedure|function)\b(?:(?<!process)\s+(\w+))?"
)
_VERILOG_BLOCK = re.compile(
    r"\b(initial|always\w*|task|function)\b(?:(?<=task|tion)\s+(?:automatic\s+)?[^;(]*?(\w+)\s*[;(])?"
)
_CONDITION = re.compile(r"\bassert\b(.*?)(?:\breport\b|\bseverity\b|$)", re.I | re.S)


@dataclass(frozen=True)
class Check:
    line: int  # of the check
    runs: int  # the line that has run if the check was made


def checks_in(text: str, vhdl: bool) -> list[Check]:
    """The places where a bench compares something. An alarm that no condition leads to, such as
    a time limit, is none of them: it is not meant to run."""
    code = without_noise(text, vhdl, strings=True)
    if vhdl:
        code = without_noise(code, vhdl).lower()

    def line(at: int) -> int:
        return code.count("\n", 0, at) + 1

    found = {}
    for m in re.finditer(r"\bassert\b(?:\s+property\b)?", code):
        if not re.match(r"\s*\(?\s*(?:false|0)\b", code[m.end() :]) and "property" not in m[0]:
            if not vhdl or re.search(r"\bseverity\s+(?:note|warning)\b",
                                     code[m.end() :].partition(";")[0]) is None:  # fmt: skip
                found[line(m.start())] = line(m.start())
    for m in _CHECK_CALL.finditer(code):
        found[line(m.start())] = line(m.start())
    for m in (_VHDL_ALARM if vhdl else _VERILOG_ALARM).finditer(code):
        if not vhdl and m[1] is not None and not _FAIL_WORD.search(m[1]):
            continue
        statement = max(code.rfind(";", 0, m.start()), 0)
        if "assert" in code[statement : m.start()]:
            continue  # it belongs to an assertion that is there already
        start = max((x.start() for x in _START.finditer(code, 0, m.start())), default=0)
        branch = max((x.start() for x in _BRANCH.finditer(code, start, m.start())), default=None)
        if branch is not None:
            found[line(m.start())] = line(branch)
    return [Check(a, b) for a, b in sorted(found.items())]


def _has_body(code: str, at: int) -> bool:
    """Whether a VHDL subprogram whose head is here is more than declared."""
    depth = 0
    for m in re.compile(r"[();]|\bis\b").finditer(code, at):
        depth += {"(": 1, ")": -1}.get(m[0], 0)
        if not depth and m[0] in (";", "is"):
            return m[0] == "is"
    return False


def _blocks(code: str, vhdl: bool) -> list[tuple[int, int, str]]:
    """The processes and subprograms of a file: first line, last line, and name of a subprogram."""
    out = []
    for m in (_VHDL_BLOCK if vhdl else _VERILOG_BLOCK).finditer(code):
        kind, name = m[1], m[2] or ""
        if vhdl:
            end = re.compile(rf"\bend(?:\s+postponed)?(?:\s+{kind}\b|\s+{name or kind}\s*;|\s*;)")
            if name and not _has_body(code, m.end()):
                continue
        else:
            end = re.compile(rf"\bend{kind}\b" if name else _TOP_LEVEL)
        last = end.search(code, m.end())
        first, stop = (code.count("\n", 0, at) + 1
                       for at in (m.start(), last.start() if last else len(code)))  # fmt: skip
        out.append((first, stop, name))
    return out


def unfinished(text: str, vhdl: bool, line: int, ran: dict[int, int]) -> bool:
    """Whether a line never ran because its process stopped before it, and not because it is in a
    branch that was not taken: then later lines did run. ran has how often each line with a
    statement ran."""
    code = without_noise(text, vhdl)
    code = code.lower() if vhdl else code
    blocks = _blocks(code, vhdl)
    lines = code.split("\n")

    def look(line: int, depth: int) -> bool:
        around = [b for b in blocks if b[0] <= line <= b[1]]
        if not around:
            return False
        first, last, name = min(around, key=lambda b: b[1] - b[0])
        if any(times for n, times in ran.items() if line < n <= last):
            return False
        if not name:
            return True
        calls = [n for n in ran if not first <= n <= last
                 and re.search(rf"\b{name}\b", lines[n - 1])]  # fmt: skip
        return depth < 5 and any(look(n, depth + 1) for n in calls)

    return look(line, 0)


def named_in_check(text: str, line: int, vhdl: bool) -> list[str]:
    """The names in the condition of the check at this line, in their order."""
    code = without_noise(text, vhdl)
    start = sum(len(x) + 1 for x in code.split("\n")[: line - 1])
    statement = code[start:].partition(";")[0]
    if vhdl:
        found = _CONDITION.search(statement)
        if found and not re.fullmatch(r"\W*false\W*", found[1], re.I):
            part = found[1]
        else:
            code = code[: start + len(statement)]
            before = re.findall(r"\bif\b(.*?)\bthen\b", code, re.I | re.S)
            part = before[-1] if before else ""
    else:
        end = start + (statement.find("$") if "$" in statement else len(statement))
        before = [*re.finditer(r"\b(?:if|assert)\b", code[:end])]
        part = code[before[-1].end() : end] if before else ""
    part = re.sub(r"\d*'\w+|\$\w+|'.'", " ", part)
    names = re.findall(r"(?<![\w.'])[A-Za-z_]\w*", part)
    if vhdl:
        names = [n.lower() for n in names]
    return list(dict.fromkeys(n for n in names if n not in _VHDL_WORDS))


def signals_of(text: str, vhdl: bool) -> list[str]:
    """The signals a test bench declares."""
    code = without_noise(text, vhdl)
    if vhdl:
        lists = re.findall(r"\bsignal\s+([\w\s,]+?)\s*:", code, re.IGNORECASE)
    else:
        lists = re.findall(
            r"\b(?:reg|wire|logic|bit)\b(?:\s+signed)?(?:\s*\[[^\]]*\])*([^;()]*);", code
        )
    firsts = (re.match(r"\s*([A-Za-z_]\w*)", x) for part in lists for x in part.split(","))
    return list(dict.fromkeys(m[1] for m in firsts if m))


def value_text(value: dict) -> str:
    bits, text = value.get("bits") or "", value.get("text") or ""
    if len(bits) < 2 or set(bits) - {"0", "1"}:
        return bits if 0 < len(bits) <= 64 else text
    number = int(bits, 2)
    if len(bits) <= 16:
        return f"{number} ({bits})"
    return f"{number}" if number < 10 else f"{number} (0x{number:x})" if len(bits) <= 64 else text


def _names(statement: str, node: dict) -> bool:
    """Whether a statement names the signal. The one given for a loop's step may be another."""
    name = node["signal"].rpartition(".")[2].partition("[")[0]
    return bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", statement, re.IGNORECASE))


def cause(answer: dict, margin: int = 0) -> str:
    """The answer of "hcomp writes chain" in a few lines. The time asked for may be off by the
    margin."""
    top = answer["at"]
    nodes = sorted(answer.get("nodes", []), key=lambda n: n["steps_back"])
    out, rest = [], []
    for node in nodes:
        write = node.get("write") or {}
        statement = write.get("statement") or {}
        what = f"{node['signal']} = {value_text(node['value'])} since {node['since_text']}"
        if node["steps_back"] > 1 and len(out) > 1:
            rest.append(f"{node['signal'].rpartition('.')[2]} = {value_text(node['value'])}")
        elif statement.get("file") and _names(statement.get("text") or "", node):
            place = f"{statement['file']}:{statement['line']}".replace("\\", "/")
            code = " ".join(statement["text"].split())[:100]
            out.append(f"{'  ' * node['steps_back']}{what}, set in {place}: {code}")
        elif not node["steps_back"]:
            out.append(what)
    before = top.get("before")
    if before and femto(top["time_text"]) - femto(top["since_text"]) <= 2 * margin:
        out.insert(1, f"  (it changed just then; before that it was {value_text(before['value'])})")
    if rest:
        out.append(f"    with {', '.join(rest[:8])}")
    return "\n".join(out)


# --- the tools ------------------------------------------------------------------------


class Hdl:
    """hcomp on the files of one project."""

    def __init__(self, settings: HdlSettings, files, ui, keep: Callable[[str], int]) -> None:
        self.settings = settings
        self.keep = keep  # puts a text away for the tool read_output
        self.files = files  # ProjectTools
        self.root: Path = files.root
        self.ui = ui
        self.index = Index(self.root)

    def tools(self) -> list[Tool]:
        by_itself = " Files you change are checked by themselves." * self.settings.check_edits
        return [
            Tool("check_hdl", f"Find the compile errors of VHDL and Verilog files.{by_itself}",
                 {"files?": "name patterns, default all"}, self.check),
            Tool("run_test", "Simulate a VHDL or Verilog test bench and say whether it passed, "
                 "or its first errors and which lines led to them. The bench must check the "
                 "results itself (assert, $error) and end by itself.",
                 {"top": "its entity or module", "stop_time?": "such as 10us",
                  "generics?": "such as WIDTH=8, DEPTH=16", "timeout?": "seconds, default 60"},
                 self.run_test),
        ]  # fmt: skip

    # --- running hcomp ----------------------------------------------------------------

    async def _hcomp(
        self, args: list[str], timeout: float, take: Callable[[str], bool]
    ) -> tuple[int | None, bool]:
        """Run it and pass on its lines. Returns its exit code (None if it was ended), and whether
        the time ran out."""
        if sum(len(a) + 3 for a in args) > LONGEST_COMMAND:
            raise ToolError("Too many files belong to this for one command.")
        try:
            proc = await asyncio.create_subprocess_exec(
                self.settings.hcomp, *args,
                cwd=self.root,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )  # fmt: skip
        except OSError as e:
            raise ToolError(
                f"hcomp could not be started: {e}. Its place is set in Settings."
            ) from e

        async def collect() -> None:
            rest = b""
            while part := await proc.stdout.read(65536):
                *lines, rest = (rest + part).split(b"\n")
                rest = rest[-10_000:]
                for line in lines:
                    if not take(line.decode("utf-8", "replace")):
                        return
            if rest:
                take(rest.decode("utf-8", "replace"))
            await proc.wait()

        late, code = False, None
        try:
            await asyncio.wait_for(collect(), timeout)
            code = proc.returncode
        except TimeoutError:
            late = True
        finally:
            if proc.returncode is None:
                await _kill_tree(proc)
        return code, late

    @staticmethod
    def _file_args(together: Together) -> list[str]:
        out = [a for folder in together.folders for a in ("-I", folder)]
        for library, names in together.libraries:
            out += ["--work", library, *(f"./{n}" if n.startswith("-") else n for n in names)]
        return out

    async def _refresh(self) -> None:
        def work() -> None:
            self.index.refresh(self.files.names())

        await asyncio.to_thread(work)

    def _text(self, name: str) -> str:
        return decode((self.root / name).read_bytes())[0]

    async def _analyze(self, together: Together) -> list[Problem]:
        if why := self.index.foreign(together.names):
            raise ToolError(f"Not checked: {why}.")
        started = time.monotonic()
        said: list[str] = []
        with tempfile.TemporaryDirectory(prefix="wild-harness-") as folder:
            answer = Path(folder, "answer.json")
            args = ["analyze", "--std", self.settings.standard, "--json", str(answer)]
            _, late = await self._hcomp(
                args + self._file_args(together), CHECK_TIME, lambda x: said.append(x) or True
            )
            if late:
                raise ToolError(f"The check took more than {CHECK_TIME} seconds.")
            try:
                data = json.loads(answer.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise ToolError(f"hcomp gave no answer: {tidy(chr(10).join(said))[:500]}") from None
        out = []
        for d in data.get("diagnostics", []):
            name = os.path.relpath(self.root / d["file"], self.root).replace("\\", "/")
            if name in self.index.sources:  # nothing of other files goes to the website
                place = d.get("line") or 1, d.get("column") or 1
                is_error = d.get("severity") != "warning"
                out.append(Problem(name, *place, is_error, d.get("message", "")))
        spent = time.monotonic() - started
        note("tool", f"hcomp analyzed {count(len(together.names), 'file')} in {spent:.1f} s")
        return out

    def _line(self, name: str, line: int) -> str:
        try:
            return self._text(name).split("\n")[line - 1]
        except (OSError, IndexError):
            return ""

    # --- checking ---------------------------------------------------------------------

    @staticmethod
    def is_hdl(name: str) -> bool:
        return Path(name).suffix.lower() in VHDL | VERILOG | HEADERS

    async def look(
        self, names: list[str], before: Look | None = None, users: bool = True
    ) -> Look | None:
        """The problems of these files and, if asked, of those that use them or did before. None
        if there is nothing to compile, as with a file to include that no file includes."""
        await self._refresh()
        names = [n for n in names if n in self.index.sources]
        if not names:
            return None
        others = self.index.users(names) if users else []
        others += [n for n in (before.files if before else []) if n in self.index.sources]
        files = list(dict.fromkeys(names + others))
        together = self.index.together(files)
        return Look(files, await self._analyze(together)) if together.libraries else None

    def report(
        self, names: list[str], look: Look | None, before: Look | None = None
    ) -> tuple[str, int]:
        """What to say of these files, and the number of errors. Of other files, only errors that
        were not there before are told."""
        what = ", ".join(names) if len(names) < 6 else f"{len(names)} files"
        if look is None:
            return f"Nothing to compile in {what}: no other file includes it.", 0
        plain, doubt, missing = unclear(look.problems)
        known = {(p.file, p.text) for p in before.problems} if before else set()
        own = [p for p in plain if p.file in names]
        others = [p for p in plain if p.error and p.file not in names
                  and (p.file, p.text) not in known]  # fmt: skip
        errors = sum(p.error for p in own)
        out = [f"{count(errors, 'error') if errors else 'No errors'} in {what}."]
        if own:
            out.append(listed(own, self._line))
        if others:
            new = "" if before is None else "new "
            out.append(f"{count(len(others), new + 'error')} in files that belong to it:")
            out.append(listed(others, self._line, 6))
        doubt = [p for p in doubt if p.file in names]
        if doubt:
            out.append(
                f"Not in the project: {', '.join(missing)}. If it belongs to the FPGA vendor or to "
                "another library, ignore what follows from it:\n" + listed(doubt, self._line, 5)
            )
        return "\n".join(out), errors + len(others)

    async def check(self, files: str = "") -> str:
        """The tool check_hdl."""
        await self._refresh()
        fits = file_filter(files)
        names = [n for n in self.index.sources if fits(Path(n))]
        if not names:
            raise ToolError("No VHDL or Verilog files fit that." if files else "There are none.")
        if look := await self.look(names, users=False):
            look.problems = [p for p in look.problems if p.file in names]
        return self.report(names, look)[0]

    # --- simulating -------------------------------------------------------------------

    def _benches(self) -> str:
        names = sorted({u for s in self.index.sources.values() for u in s.tops
                        if re.search(r"(^|_)(tb|test|bench|testbench)(_|$)", u)})  # fmt: skip
        return f" Test benches here: {', '.join(names[:12])}." if names else ""

    async def run_test(
        self, top: str, stop_time: str = "", generics: str = "", timeout: int = RUN_TIME
    ) -> str:
        """The tool run_test."""
        await self._refresh()
        top = top.strip()
        bench = self.index.declaring(top)
        if not re.fullmatch(r"\w+", top) or not bench:
            raise ToolError(f"No entity or module is named {top}.{self._benches()}")
        text = self._text(bench.name)
        args = self._run_args(top, bench, text, stop_time, generics)
        together = self.index.together([bench.name])
        plain, _, missing = unclear(await self._analyze(together))
        if errors := [p for p in plain if p.error]:
            raise ToolError(
                f"NOT RUN: {count(len(errors), 'error')} in the files of {top}.\n"
                + listed(errors, self._line)
            )
        if missing:
            raise ToolError(
                f"NOT RUN: {top} needs what is not in the project: {', '.join(missing)}."
            )
        opens = self._opens(together)
        detail = "Files: " + ", ".join(n for _, names in together.libraries for n in names)
        if opens:
            detail += "\n\nIt opens files itself and can write them:\n" + "\n".join(opens)
        refusal = await self.ui.approve(f"Simulate {top}?", detail, "" if opens else "run_test")
        if refusal:
            raise ToolError(refusal)

        def unit_of(name: str) -> int:
            own = time_unit(self._text(name)) if name in self.index.sources else None
            return own or time_unit(text) or UNITS["s"]

        files = self._file_args(together)
        run = Transcript(unit_of)
        timeout = min(max(timeout, 1), 1800)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="wild-harness-") as folder:
            record = str(Path(folder, "coverage"))
            more = ["--coverage=statement", "--coverage-db", record]
            code, late = await self._hcomp([*args, *more, *files], timeout, run.take)
            spent = time.monotonic() - started
            ran = await self._lines_run(record) if not late else {}
        verdict, told = self._verdict(
            top, bench, together, run, code, late, timeout, stop_time, ran
        )
        note("tool", f"simulation: {verdict}, {spent:.1f} s, {run.counts}")
        first = run.errors[0] if run.errors else None
        if verdict == "FAILED" and first and first.at is not None and spent < 20:
            try:
                if why := await self._why(first, top, bench, args, files, unit_of):
                    told += f"\n{why}"
            except (ToolError, OSError, ValueError, KeyError, TypeError) as e:
                note("tool", f"no cause found: {type(e).__name__}")
        return told

    def _run_args(
        self, top: str, bench: Source, text: str, stop_time: str, generics: str
    ) -> list[str]:
        args = ["sim", "--std", self.settings.standard if bench.vhdl else "1800-2017", "--top", top]
        if stop_time:
            try:
                femto(stop_time)
            except ValueError:
                raise ToolError("stop_time must be a time with its unit, such as 10us.") from None
            args += ["--stop-time", stop_time.replace(" ", "")]
        for pair in filter(None, re.split(r"[,;\s]+", generics)):
            name, equals, value = pair.partition("=")
            if not equals or not re.fullmatch(r"\w+", name) or not value:
                raise ToolError("generics must look like WIDTH=8, DEPTH=16.")
            if name.casefold() not in read_source(bench.name, text).words:
                raise ToolError(f"{top} has no generic or parameter named {name}.")
            args += ["-g", f"{name}={value}"]
        return args

    def _opens(self, together: Together) -> list[str]:
        """The places where a design opens files, which it then can write."""
        out = []
        for name in sorted(together.names):
            text = self._text(name)
            vhdl = Path(name).suffix.lower() in VHDL
            code = without_noise(text, vhdl)
            pattern = (
                r"\bfile_open\b|\bfile\s+\w+\s*:[^;]*\b(?:is|open)\b"
                if vhdl
                else r"\$fopen\b|\$writemem\w*|\$dumpfile\b|\$system\b|``"
            )
            for found in re.finditer(pattern, code, re.IGNORECASE):
                line = code.count("\n", 0, found.start()) + 1
                source = text.split("\n")[line - 1].strip()
                # The usual file of a waveform, in the project folder, is no reason to ask.
                if not re.search(r'\$dumpfile\s*\(\s*"[\w-]+\.(?:vcd|fst|lxt)"\s*\)', source):
                    out.append(f"{name}:{line}: {source[:100]}")
        return out[:8]

    async def _lines_run(self, record: str) -> dict[tuple[str, int], int]:
        """How often each line with a statement ran."""
        out: dict[tuple[str, int], int] = {}
        if not Path(record).is_file():
            return out
        answer = Path(f"{record}.info")
        await self._hcomp(["coverage", "export", "--lcov", str(answer), record], 20, lambda _: True)
        name = ""
        text = answer.read_text(encoding="utf-8", errors="replace") if answer.is_file() else ""
        for line in text.splitlines():
            kind, _, value = line.partition(":")
            if kind == "SF":
                name = os.path.relpath(self.root / value, self.root).replace("\\", "/")
            elif kind == "DA":
                number, times = map(int, value.split(",")[:2])
                out[name, number] = out.get((name, number), 0) + times
        return out

    def _missed(self, bench: Source, checks: list[Check], ran: dict[tuple[str, int], int]) -> tuple:
        """The checks of a bench that never ran: those it did not get to, and those in a branch
        that was not taken."""
        text = self._text(bench.name)
        lines = {n: times for (name, n), times in ran.items() if name == bench.name}
        waiting, skipped = [], []
        for check in checks:
            if lines.get(check.runs) == 0:
                code = self._line(bench.name, check.line).strip()[:100]
                shown = f"{bench.name}:{check.line}: {code}"
                late = unfinished(text, bench.vhdl, check.runs, lines)
                (waiting if late else skipped).append(shown)
        if len(skipped) == len(checks):
            waiting, skipped = skipped, []
        return waiting, skipped

    def _verdict(
        self, top: str, bench: Source, together: Together, run: Transcript, code: int | None,
        late: bool, timeout: int, stop_time: str, ran: dict[tuple[str, int], int],
    ) -> tuple[str, str]:  # fmt: skip
        """What to call a run, and all there is to say of it."""
        ended = run.only_the_end()
        errors = 0 if ended else run.counts["error"] + run.counts["failure"]
        when = "" if run.end is None else f" at {readable(run.end)}"
        # A run of Verilog does not say that the time to stop ended it.
        stopped = run.stopped or bool(stop_time and run.end is None and not bench.vhdl)
        checks = checks_in(self._text(bench.name), bench.vhdl)
        others = [n for n in sorted(together.names) if n != bench.name
                  and checks_in(self._text(n), Path(n).suffix.lower() in VHDL)]  # fmt: skip
        waiting, skipped = self._missed(bench, checks, ran)
        finish = "std.env.finish" if bench.vhdl else "$finish"
        some = f"{len(waiting)} of its {len(checks)} checks"
        some = some if len(waiting) < len(checks) else "its checks"
        never = f"{some} never ran:\n{shown_lines(waiting, 6)}"
        most = 8  # printed lines to show
        out = []
        if errors:
            verdict = "FAILED"
            many = " (ended because of so many)" if errors >= MANY_ERRORS else ""
            out.append(f"{count(errors, 'error')} in {top}{many}. The first:")
            out += [f"  {e}" for e in run.errors[:4]]
            if errors > 4:
                out.append(f"  ... and {errors - 4} more, the last: {run.last}")
            if late:
                out.append(f"It was still running after {timeout} seconds and was ended.")
        elif run.claims:
            verdict = "FAILED"
            out.append(f"{top} reported no error, but printed:\n{shown_lines(run.claims, 6)}")
        elif run.broke and not ended and run.broke[0].startswith("not supported"):
            verdict = "NOT RUN"
            out.append(f"hcomp cannot simulate {top}: {run.broke[0]}. That is no error in it.")
            if found := re.search(r"the object (\w+) is not elaborated here", run.broke[0]):
                out.append(
                    f"If {found[1]} is a parameter of a procedure that uses it as the index of a "
                    "signal it assigns to, copy it to a variable of the procedure and use that."
                )
        elif run.broke and not ended:
            verdict = "FAILED"
            out.append(f"the run of {top} broke off: {'; '.join(run.broke[:3])}")
        elif code and not ended:
            verdict = "FAILED"
            out.append(f"the run of {top} ended with exit code {code}.")
        elif late:
            verdict = "NOT FINISHED"
            out.append(
                f"{top} was still running after {timeout} seconds, with no error so far. A clock "
                f"that never stops keeps a run going: end the bench with {finish}, or give a "
                "stop_time."
            )
        elif stopped:
            verdict = "NOT FINISHED"
            out.append(f"no error in {top} until the stop_time ended it{when}.")
            if waiting:
                out.append(never[0].upper() + never[1:])
        elif not checks and not others:
            verdict = "NO CHECKS"
            out.append(
                f"{top} ran to its end{when}, but it has no assertion or error report, so this "
                "proves nothing."
            )
        elif waiting:
            verdict = "INCOMPLETE"
            out.append(
                f"no error in {top}, but {never}\nIt may have waited for something that never came."
            )
        else:
            verdict = "PASSED"
            out.append(f"{top} ran to its end{when} with no errors.")
            most = 6
            if not checks:
                out.append(f"It checks nothing itself, but these do: {', '.join(others[:4])}.")
            elif skipped:
                out.append(
                    f"{len(skipped)} of its {len(checks)} checks did not run, as they are in a "
                    f"branch that was not taken:\n{shown_lines(skipped, 3)}"
                )
            elif ran:
                many = "Its check" if len(checks) == 1 else f"All {len(checks)} of its checks"
                out.append(f"{many} ran.")
        if ended:
            out.append(f'It ended itself with severity failure ("{run.errors[0].text[:80]}"); '
                       f"{finish} is the clean way.")  # fmt: skip
        if run.counts["warning"]:
            out.append(f"It gave {count(run.counts['warning'], 'warning')}.")
        if run.printed and not run.claims:
            out.append(f"It printed:\n{shown_lines(run.printed, most)}")
        if errors > 4 or len(run.printed) > most:
            out.append(
                f'Its whole output: read_output with {{"id": {self.keep(chr(10).join(run.log))}}}'
            )
        return verdict, f"{verdict}: " + "\n".join(out)

    async def _why(
        self, first: Said, top: str, bench: Source, args: list[str], files: list[str],
        unit_of: Callable[[str], int],
    ) -> str:  # fmt: skip
        """Run again up to the first error, and see which statements led to what was checked."""
        scope, source = first.scope or top, self.index.sources.get(first.file)
        names = []
        if source and (source is bench or first.scope):
            names = named_in_check(self._text(source.name), first.line, source.vhdl)
        # Verilog prints the time in whole units, so it may be off by half of one.
        margin = 0 if bench.vhdl else unit_of(first.file) // 2
        at = first.at + margin
        if "--stop-time" in args:
            place = args.index("--stop-time")
            args = args[:place] + args[place + 2 :]
        with tempfile.TemporaryDirectory(prefix="wild-harness-") as folder:
            record = str(Path(folder, "writes"))
            more = ["--stop-time", f"{max(at, 1)}fs", "--writes", record]
            await self._hcomp([*args, *more, *files], RUN_TIME, lambda _: True)

            async def ask(name: str) -> dict | None:
                said: list[str] = []
                path = f"{scope}.{name}"
                question = ["writes", "chain", record, "--time", f"{at}fs", "--depth", "2"]
                question += ["--signal", path.lower() if bench.vhdl else path]
                await self._hcomp(question, 10, lambda x: said.append(x) or True)
                try:
                    return json.loads("\n".join(said))
                except ValueError:
                    return None  # it is not a signal

            out = []
            for name in names[:8]:
                if len(out) < 3 and (answer := await ask(name)):
                    out.append(cause(answer, margin))
            if out:
                return "What led to the first one:\n" + "\n".join(out)
            values = []
            if scope == top:  # the check is in a procedure, so show what the bench sees
                for name in signals_of(self._text(bench.name), bench.vhdl)[:12]:
                    if answer := await ask(name):
                        values.append(f"{name} = {value_text(answer['at']['value'])}")
            return f"Signals of {top} at that time: {', '.join(values)}" if values else ""


def time_unit(text: str) -> int | None:
    """The unit of the times in a Verilog file, in femtoseconds."""
    found = re.search(r"^[ \t]*`timescale\s+(\d+)\s*(\w+)", text, re.MULTILINE)
    found = found or re.search(r"\btimeunit\s+(\d+)\s*(\w+)", text)
    return int(found[1]) * UNITS[found[2]] if found and found[2] in UNITS else None
