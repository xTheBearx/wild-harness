import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(os, "geteuid") and os.geteuid() == 0:
    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")  # Chromium refuses root otherwise

# The test sites use a certificate made for the tests.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--ignore-certificate-errors")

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

    def press_send(self, wanted, name=""):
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
            port = self.server.server_port
            if self.path.startswith(("/framed", "/nested")):
                inner = "framed" if self.path.startswith("/nested") else ""
                host = "127.0.0.1" if inner else "localhost"
                src = f"http://{host}:{port}/{inner}"
                self._send(f'<iframe width=750 height=450 src="{src}">'.encode(), "text/html")
            elif self.path.startswith("/slow"):
                self.server.go_on.wait(40)  # like a page waiting for a smart card's PIN
                self._send(PAGE, "text/html")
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
    httpd.go_on = threading.Event()
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.go_on.set()
    httpd.shutdown()


@pytest.fixture
def card_site(tmp_path):
    """A site that signs people in by certificate, and the certificates of a work badge."""
    if not shutil.which("openssl"):
        pytest.skip("needs openssl")

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)

    def issue(name, subject, *lines):
        (tmp_path / "ext").write_text("\n".join(lines))
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key",
                "-out", "csr", "-subj", subject)  # fmt: skip
        openssl("x509", "-req", "-in", "csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "30", "-extfile", "ext",
                "-out", f"{name}.pem")  # fmt: skip

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key",
            "-out", "ca.pem", "-subj", "/CN=Test CA")  # fmt: skip
    issue("server", "/CN=localhost", "subjectAltName=DNS:localhost")
    issue("mail", "/CN=DOE.JANE", "extendedKeyUsage=emailProtection")
    issue("card", "/CN=DOE.JANE", "extendedKeyUsage=clientAuth,1.3.6.1.4.1.311.20.2.2")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGE if self.connection.getpeercert() else b"<h1>No certificate</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        def finish_request(self, request, address):
            try:
                request = context.wrap_socket(request, server_side=True)
                super().finish_request(request, address)
                request.unwrap()
            except OSError:
                pass  # the browser hung up, to ask the user

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    context.load_verify_locations(tmp_path / "ca.pem")
    context.verify_mode = ssl.CERT_OPTIONAL
    httpd = Server(("127.0.0.1", 0), Handler)
    httpd.url = f"https://localhost:{httpd.server_port}/"
    httpd.badge = [(tmp_path / f"{n}.pem", tmp_path / f"{n}.key") for n in ("mail", "card")]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (root / ".env").write_text("TOKEN=abc\n")
    return root


@pytest.fixture
def hcomp(tmp_path):
    """A stand-in for hcomp. Its folder holds what it says."""
    folder = tmp_path / "hcomp folder"
    folder.mkdir()
    script = Path(__file__).with_name("fake_hcomp.py")
    if os.name == "nt":
        program = folder / "hcomp.cmd"
        program.write_text(f'@"{sys.executable}" "{script}" "%~dp0." %*\n')
    else:
        program = folder / "hcomp"
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "{folder}" "$@"\n')
        program.chmod(0o755)
    return program
