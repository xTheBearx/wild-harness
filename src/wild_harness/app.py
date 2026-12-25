"""Starts the program."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from .sites import SiteError, load_site, site_names


def browser_flags() -> str:
    """Allow Windows sign-in (Kerberos/NTLM) to the hosts the user listed for each site."""
    servers = []
    for name in site_names():
        try:
            servers.append(load_site(name).auth_servers)
        except SiteError:
            pass  # the window reports a broken site file when it is opened
    listed = ",".join(s for s in servers if s)
    return f"--auth-server-allowlist={listed}" if listed else ""


def show_crash(kind, value, trace) -> None:
    traceback.print_exception(kind, value, trace)
    box = QMessageBox(QMessageBox.Icon.Critical, "Wild Harness", f"{kind.__name__}: {value}")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setDetailedText("".join(traceback.format_exception(kind, value, trace)))
    box.exec()


def main() -> None:
    parser = argparse.ArgumentParser(prog="wild-harness")
    parser.add_argument("project", nargs="?", type=Path, help="project folder to open")
    args = parser.parse_args()

    # Qt's browser reads its flags once, when it starts.
    flags = f"{os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')} {browser_flags()}".strip()
    if flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags

    from .theme import apply
    from .window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Wild Harness")
    apply(app)
    sys.excepthook = show_crash
    window = MainWindow(args.project)
    window.show()
    code = app.exec()
    del window
    sys.exit(code)
