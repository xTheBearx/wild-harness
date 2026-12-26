"""Stands in for hcomp. The folder of the program holds what it should say:

sim.txt      printed by a simulation; its first line is the exit code
cover.info   the lines that ran
chain.json   what led to a value
"""

import json
import re
import runpy
import sys
import time
from pathlib import Path

HERE = Path(sys.argv[1])
ARGS = sys.argv[2:]


def after(option):
    return ARGS[ARGS.index(option) + 1]


def text(name):
    file = HERE / name
    return file.read_text(encoding="utf-8") if file.exists() else ""


with open(HERE / "calls.txt", "a", encoding="utf-8") as calls:
    calls.write(json.dumps(ARGS) + "\n")
if ARGS == ["--version"]:
    print("hdl-compile 0.0.0 (fake)")
elif ARGS[0] == "mcp" and (HERE / "server").exists():
    if ARGS[1:] != ["--help"]:
        runpy.run_path(str(Path(__file__).with_name("mcp_server.py")), run_name="__main__")
elif ARGS[0] == "analyze" and not (HERE / "broken").exists():
    found = []
    for name in (a for a in ARGS if re.search(r"\.s?vhd?$", a)):
        for number, line in enumerate(Path(name).read_text(encoding="utf-8").split("\n"), 1):
            for m in re.finditer(r"BAD\w*|library (?:unisim)|NOPORT", line):
                what = f"{m[0]} is not declared"
                if m[0].startswith("library"):
                    what = f"{m[0]} is not found"
                found.append({"file": name, "line": number, "column": m.start() + 1,
                              "severity": "error", "message": what})  # fmt: skip
    Path(after("--json")).write_text(json.dumps({"diagnostics": found}), encoding="utf-8")
elif ARGS[0] == "sim":
    code, _, said = text("sim.txt").partition("\n")
    print(said, end="", flush=True)
    if code == "hang":
        time.sleep(60)
    if "--coverage-db" in ARGS:
        Path(after("--coverage-db")).write_text("x")
    sys.exit(int(code or 0))
elif ARGS[:2] == ["coverage", "export"]:
    Path(after("--lcov")).write_text(text("cover.info"), encoding="utf-8")
elif ARGS[:2] == ["writes", "chain"] and after("--signal") in text("chain.json"):
    print(text("chain.json"))
else:
    print(f"hcomp: {ARGS[0]} is not a command")
    sys.exit(1)
