"""Site definitions: where a chat website keeps its message box, replies and so on."""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit


class SiteError(Exception):
    pass


def home() -> Path:
    return Path(os.environ.get("WILD_HARNESS_HOME") or Path.home() / ".wild-harness")


PLACES = {
    "app": "This window",
    "edge": "Separate Edge window",
    "extension": "My everyday Edge",
    "copy": "Copy and paste",
}


@dataclass
class Site:
    name: str
    url: str
    input: str = ""  # CSS selector of the message box; empty until found
    reply: str = ""  # CSS selector matching every AI reply, and nothing else
    send: str = ""  # send button; empty means press Enter
    busy: str = ""  # visible and enabled only while a reply is being written
    blocked: str = ""  # visible when the site wants a human (CAPTCHA, limit reached)
    hosts: list[str] = field(default_factory=list)  # hosts messages may be typed into
    frame: str = ""  # host of the iframe holding the chat, if there is one
    submit: str = "manual"  # "manual": you press send. "auto": the harness does
    max_chars: int = 12000  # longest message the site accepts
    min_delay: float = 2.0  # seconds between automatic messages
    stable_seconds: float = 3.0  # a reply is finished after this long unchanged
    reply_timeout: float = 180.0  # give up after this long with no progress
    open_in: str = "app"  # where the website is used, one of PLACES
    browser: str = "auto"  # auto, edge, chrome, or a path to a Chromium-based browser
    browser_args: list[str] = field(default_factory=list)
    auth_servers: str = ""  # hosts allowed Windows sign-in (Kerberos/NTLM), e.g. "*.corp.example"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", self.name):
            raise SiteError("Names use lowercase letters, digits, - and _ only")
        parts = urlsplit(self.url)
        local = parts.hostname in ("localhost", "127.0.0.1")
        if not parts.hostname or not (
            parts.scheme == "https" or (local and parts.scheme == "http")
        ):
            raise SiteError("The address must start with https://")
        if self.submit not in ("manual", "auto"):
            raise SiteError(f'{self.name}: submit must be "manual" or "auto"')
        if self.open_in not in PLACES:
            raise SiteError(f"{self.name}: open_in must be one of {', '.join(PLACES)}")
        if self.max_chars < 6000:
            raise SiteError(f"{self.name}: max_chars must be at least 6000 to fit the instructions")
        self.hosts = self.hosts or [parts.hostname]

    def save(self) -> Path:
        path = home() / "sites" / f"{self.name}.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        # JSON strings, numbers and flat lists are also valid TOML values.
        lines = [
            f"{f.name} = {json.dumps(getattr(self, f.name), ensure_ascii=False)}\n"
            for f in fields(self)
            if f.name != "name"
        ]
        path.write_text("".join(lines), encoding="utf-8")
        return path


BUILTIN = {
    # Selectors read from duck.ai's page on 2026-12-25. Its terms prohibit "automated
    # querying", so you press Ask yourself: submit stays "manual".
    "duck": dict(
        url="https://duck.ai/",
        hosts=["duck.ai", "duckduckgo.com"],
        input='textarea[name="user-prompt"]',
        send='form:has(textarea[name="user-prompt"]) button[type="submit"]',
        reply='div[data-activeresponse], [data-testid="second-opinion-message"]',
        busy='button[aria-label="Stop generating"]',
        blocked='[data-testid^="anomaly-modal"], [data-testid="chat-input-error-messaging"]',
    ),
}


def site_names() -> list[str]:
    return sorted({*BUILTIN, *(p.stem for p in (home() / "sites").glob("*.toml"))})


def load_site(name: str) -> Site:
    """Load a site. A file in ~/.wild-harness/sites overrides built-in values one by one."""
    data = dict(BUILTIN.get(name, {}))
    path = home() / "sites" / f"{name}.toml"
    if name in site_names() and path.exists():
        try:
            data |= tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise SiteError(f"{path}: {e}") from e
    built_in = BUILTIN.get(name, {}).get("reply", "")
    if data.get("reply") in built_in.split(", "):  # saved when fewer places were known
        data["reply"] = built_in
    if data.pop("window", False):  # as saved by earlier versions
        data.setdefault("open_in", "edge")
    if not data:
        raise SiteError(f"No site named {name!r}. Known sites: {', '.join(site_names())}")
    try:
        return Site(name=name, **data)
    except TypeError as e:
        raise SiteError(f"{path}: missing or unknown setting ({e})") from e
