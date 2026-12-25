"""The Debug tab: shows the debug log, for the user to look through and copy."""

from __future__ import annotations

import platform
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import MISSING, fields
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed
from pathlib import Path

import PySide6
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWebEngineCore import qWebEngineChromiumVersion
from PySide6.QtWidgets import QApplication, QCheckBox, QPlainTextEdit, QVBoxLayout, QWidget

from .record import log
from .sites import Site
from .theme import button, code_font, label, panel, row
from .ui import clean


def version() -> str:
    """The version, with the commit if the program runs from a checkout."""
    try:
        number = installed("wild-harness")
    except PackageNotFoundError:
        number = "(not installed)"
    folder = Path(__file__).parents[2]
    if not (folder / ".git").exists():
        return number
    try:
        done = subprocess.run(
            ["git", "log", "-1", "--format=%h of %cs"], cwd=folder, capture_output=True, text=True,
            timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return number
    return f"{number}, commit {done.stdout.strip()}" if done.stdout else number


def describe_site(site: Site) -> str:
    """The settings of a website that differ from the usual ones."""
    out = []
    for f in fields(Site):
        value = getattr(site, f.name)
        usual = f.default if f.default_factory is MISSING else f.default_factory()
        if f.name == "name" or value == usual:
            continue
        if f.name == "auth_servers":
            value = "(set)"
        elif f.name == "browser":
            value = Path(value).name
        out.append(f"  {f.name} = {value}")
    return log.tidy("\n".join([f"Website {site.name}", *out]))


class DebugPane(QWidget):
    describe_page = Signal()  # the user wants the page in use described in the log

    def __init__(self, sites: Callable[[], Iterable[Site]]) -> None:
        super().__init__(objectName="centre")
        self._sites = sites
        self._version = ""
        self._seen = -1  # how far the log was when it was last shown
        self.words = QCheckBox("Include messages, replies and code")
        self.words.toggled.connect(self.refresh)
        self.copy = button("Copy", self._copy, primary=True)
        self.view = QPlainTextEdit(readOnly=True)
        self.view.setFont(code_font())
        self.view.document().setDocumentMargin(12)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        hint = label(
            "What the program did and what it found on the websites, to help find out what went "
            "wrong. Nothing here is sent anywhere. Look it through before you paste it somewhere: "
            "it can name your websites and tools.",
            dim=True,
        )
        hint.setWordWrap(True)
        words = QVBoxLayout()
        words.setContentsMargins(12, 8, 12, 0)
        words.addWidget(hint)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        bar = row(self.copy, button("Describe page now", self.describe_page.emit),
                  button("Clear", log.clear), self.words, None, margins=(12, 8, 10, 8))  # fmt: skip
        layout.addWidget(panel("strip", bar))
        layout.addLayout(words)
        layout.addWidget(self.view, 1)
        self._timer = QTimer(self, interval=500)
        self._timer.timeout.connect(self._look)

    def start(self) -> None:
        self._version = self._version or version()
        self._timer.start()
        self.refresh()

    def stop(self) -> None:
        self._timer.stop()

    def text(self) -> str:
        """The log, headed by what is needed to make sense of it."""
        head = [
            f"Wild Harness {self._version}",
            f"{platform.platform()}, Python {platform.python_version()}, PySide "
            f"{PySide6.__version__}, Chromium {qWebEngineChromiumVersion()}, {sys.platform}",
            *(describe_site(s) for s in self._sites()),
        ]
        return clean("\n".join([*head, "", log.text(self.words.isChecked())]))

    def _look(self) -> None:
        # Leave the text alone while the user is selecting some of it.
        if log.changes != self._seen and not self.view.textCursor().hasSelection():
            self.refresh()

    def refresh(self) -> None:
        self._seen = log.changes
        bar = self.view.verticalScrollBar()
        at_end, at = bar.value() == bar.maximum(), bar.value()
        self.view.setPlainText(self.text())
        bar.setValue(bar.maximum() if at_end else at)

    def _copy(self) -> None:
        self.refresh()
        QApplication.clipboard().setText(self.view.toPlainText())
        self.copy.setText("Copied")
        QTimer.singleShot(1500, self.copy, lambda: self.copy.setText("Copy"))
