import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(os, "geteuid") and os.geteuid() == 0:
    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")  # Chromium refuses root otherwise

PAGE = Path(__file__).with_name("chat.html").read_bytes()


class FakeUI:
    """Stands in for the backend: answers approvals from a list and records what was shown.
    An answer is None to allow, or the message for the AI."""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.log = []
        self.always = set()

    async def approve(self, title, detail="", always_key="", change=None):
        if always_key in self.always:
            return None
        self.log += [title, detail, *(str(c) for c in change or ())]
        answer = self.answers.pop(0)
        if answer == "always":
            assert always_key
            self.always.add(always_key)
            return None
        return answer

    def say(self, text):
        self.log.append(text)

    error = hint = say

    def activity(self, text, result, ok=True):
        self.log.append(f"{text} {'ok' if ok else 'failed'}")

    def press_send(self, wanted):
        self.log.append(f"press_send={wanted}")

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
            if self.path.startswith("/framed"):
                port = self.server.server_port
                self._send(f'<iframe width=700 height=400 src="http://localhost:{port}/">'.encode(),
                           "text/html")  # fmt: skip
            elif self.path.startswith("/login"):
                self._send(b"<textarea></textarea><input type=password>", "text/html")
            else:
                self._send(PAGE, "text/html")

        def do_POST(self):
            text = self.rfile.read(int(self.headers["Content-Length"])).decode()
            self.server.received.append(text)
            time.sleep(self.server.delay)
            self._send(self.server.replies.pop(0).encode(), "text/plain")

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.received, httpd.replies, httpd.delay = [], [], 0
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
