"""Starts the program."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

# Qt takes a moment to load, so it is imported only after the launch message is printed.


def browser_flags() -> str:
    """Allow Windows sign-in (Kerberos/NTLM) to the hosts the user listed for each site."""
    from .sites import SiteError, load_site, site_names

    servers = []
    for name in site_names():
        try:
            servers.append(load_site(name).auth_servers)
        except SiteError:
            pass  # the window reports a broken site file when it is opened
    listed = ",".join(s for s in servers if s)
    return f"--auth-server-allowlist={listed}" if listed else ""


def show_crash(kind, value, trace) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox

    from .record import note

    traceback.print_exception(kind, value, trace)
    note("error", "".join(traceback.format_tb(trace)) + kind.__name__, str(value))
    box = QMessageBox(QMessageBox.Icon.Critical, "Wild Harness", f"{kind.__name__}: {value}")
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setDetailedText("".join(traceback.format_exception(kind, value, trace)))
    box.exec()


def main() -> None:
    parser = argparse.ArgumentParser(prog="wild-harness")
    parser.add_argument("project", nargs="?", type=Path, help="project folder to open")
    args = parser.parse_args()
    print("Launching Wild Harness...", flush=True)

    # Qt's browser reads its flags once, when it starts.
    flags = f"{os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')} {browser_flags()}".strip()
    if flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags
    if sys.platform == "win32":
        import ctypes

        # Without its own id, the taskbar shows Python's icon.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WildHarness")

    from PySide6.QtWidgets import QApplication

    from .theme import app_icon, apply
    from .window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Wild Harness")
    app.setWindowIcon(app_icon())
    apply(app)
    sys.excepthook = show_crash
    window = MainWindow(args.project)
    window.show()
    code = app.exec()
    del window
    sys.exit(code)
