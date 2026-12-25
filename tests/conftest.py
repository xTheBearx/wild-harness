import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from wild_harness.sites import Site
from wild_harness.ui import UI

PAGE = Path(__file__).with_name("chat.html").read_bytes()


class FakeUI(UI):
    """Answers prompts from a list and records what was shown."""

    def __init__(self, answers=()):
        super().__init__()
        self.answers = list(answers)
        self.log = []

    async def ask(self, prompt):
        self.log.append(prompt)
        answer = self.answers.pop(0)
        return await answer() if callable(answer) else answer

    def say(self, text, style=""):
        self.log.append(text)

    @property
    def output(self):
        return "\n".join(self.log)


@pytest.fixture(autouse=True)
def harness_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WILD_HARNESS_HOME", str(tmp_path / "home"))


@pytest.fixture
def server():
    """A chat site whose replies come from server.replies; messages land in server.received."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(PAGE, "text/html")

        def do_POST(self):
            text = self.rfile.read(int(self.headers["Content-Length"])).decode()
            self.server.received.append(text)
            self._send(self.server.replies.pop(0).encode(), "text/plain")

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.received, httpd.replies = [], []
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


@pytest.fixture
def browser_settings():
    path = os.environ.get("WILD_HARNESS_BROWSER") or "/opt/pw-browsers/chromium"
    if not Path(path).is_file():
        pytest.skip("set WILD_HARNESS_BROWSER to a Chromium-based browser")
    return {"browser": path, "browser_args": ["--headless=new", "--no-sandbox"]}


@pytest.fixture
def site(server, browser_settings):
    return Site(
        name="fake", url=server.url, input='textarea[name="msg"]', send='button[type="submit"]',
        reply='div[data-role="assistant"]', busy="#stop", submit="auto", min_delay=0,
        stable_seconds=0.6, reply_timeout=8, **browser_settings,
    )  # fmt: skip
