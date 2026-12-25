"""Runs one search in a process of its own, because a badly made pattern can take for ever.

Python cannot interrupt a pattern, and the whole window would stand still meanwhile.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .tools import ProjectTools, ToolError


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    try:
        answer = {"found": ProjectTools(Path(request.pop("root")), None).find(**request)}
    except ToolError as e:
        answer = {"error": str(e)}
    sys.stdout.buffer.write(json.dumps(answer).encode())


if __name__ == "__main__":
    main()
