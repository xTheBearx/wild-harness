"""The tab bar at the top of the window."""

from __future__ import annotations

import html
from collections.abc import Iterable

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QTabBar, QWidget

from .theme import close_button
from .ui import clean


class Tabs(QTabBar):
    """One tab for each page: a file, a proposed change or a chat with a website."""

    chosen = Signal(object)  # the page that is in front now

    def __init__(self) -> None:
        super().__init__(objectName="maintabs")
        self.setDrawBase(False)
        self.setExpanding(False)
        self.setMovable(True)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self._used: list[QWidget] = []  # the one used last is at the end
        self.currentChanged.connect(self._changed)

    def pages(self) -> list[QWidget]:
        return [self.tabData(i) for i in range(self.count())]

    def page(self) -> QWidget | None:
        """The page in front."""
        return self.tabData(self.currentIndex()) if self.count() else None

    def add(self, page: QWidget, name: str, on_close=None, after: QWidget | None = None) -> None:
        """Add a tab without going to it."""
        pages = self.pages()
        blocker = QSignalBlocker(self)
        index = self.insertTab(pages.index(after) + 1 if after in pages else len(pages), "")
        self.setTabData(index, page)
        if on_close:
            close = close_button(lambda: on_close(page))
            self.setTabButton(index, QTabBar.ButtonPosition.RightSide, close)
        blocker.unblock()
        self.name(page, name)

    def name(self, page: QWidget, name: str, tip: str = "") -> None:
        index, name = self.pages().index(page), clean(name)
        short = name if len(name) <= 28 else name[:27] + "\u2026"
        self.setTabText(index, short.replace("&", "&&"))
        self.setTabToolTip(index, html.escape(clean(tip or name)))

    def set_icon(self, page: QWidget, icon: QIcon) -> None:
        self.setTabIcon(self.pages().index(page), icon)

    def closer(self, page: QWidget) -> QWidget | None:
        return self.tabButton(self.pages().index(page), QTabBar.ButtonPosition.RightSide)

    def choose(self, page: QWidget) -> None:
        self.setCurrentIndex(self.pages().index(page))

    def latest(self, pages: Iterable[QWidget]) -> QWidget | None:
        """The one of these that was used last."""
        pages = list(pages)
        used = [p for p in self._used if p in pages]
        return used[-1] if used else pages[-1] if pages else None

    def remove(self, page: QWidget) -> None:
        """Go to another page first if this one is in front."""
        blocker = QSignalBlocker(self)
        self.removeTab(self.pages().index(page))
        blocker.unblock()
        self._used = [p for p in self._used if p is not page]

    def lock(self, locked: Iterable[QWidget]) -> None:
        """Keep these pages from being chosen or closed, and only these."""
        locked = list(locked)
        for index, page in enumerate(self.pages()):
            self.setTabEnabled(index, page not in locked)
            if close := self.closer(page):
                close.setEnabled(page not in locked)

    def _changed(self, _index: int) -> None:
        if page := self.page():
            self._used = [p for p in self._used if p is not page] + [page]
            self.chosen.emit(page)

    def tabSizeHint(self, index: int) -> QSize:
        size = super().tabSizeHint(index)
        return QSize(min(size.width(), 260), size.height())
