"""The icons, and the menus and buttons above the code."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QAction, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QMenu, QMenuBar, QSizePolicy, QToolBar, QToolButton, QWidget

from .theme import C, label, row

# Drawn as lines in a square of 24 by 24.
ICONS = {
    "new": "M13 3H6v18h12V8zM13 3v5h5M12 11.5v6M9 14.5h6",
    "save": "M4 4h13l3 3v13H4zM8 4v5h7V4M7 20v-7h10v7",
    "undo": "M8 5L4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-4",
    "redo": "M16 5l4 4-4 4M20 9H10a5.5 5.5 0 0 0 0 11h4",
    "cut": "M7 4l9.5 12M17 4L7.5 16M6 21a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z"
    "M18 21a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
    "copy": "M9 8h11v13H9zM16 8V3H4v13h5",
    "paste": "M8 5H5v16h14V5h-3M8 3h8v4H8zM9 12h6M9 16h6",
    "find": "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM15.5 15.500L21 21",
    "replace": "M4 8h13M14 4l4 4-4 4M20 16H7M10 12l-4 4 4 4",
    "indent": "M4 5h16M12 10h8M12 14h8M4 19h16M4 9l4 3-4 3",
    "unindent": "M4 5h16M12 10h8M12 14h8M4 19h16M8 9l-4 3 4 3",
    "comment": "M4 5h16v11h-9l-4 4v-4H4zM8 9h8M8 12h5",
    "back": "M10 5l-7 7 7 7M3 12h18",
    "reload": "M20 12a8 8 0 1 1-2.500-5.800M20 3v5h-5",
    "more": "M6 5l7 7-7 7M13 5l7 7-7 7",
    "wrap": "M4 5h16M4 12h13a3.5 3.5 0 0 1 0 7h-5M15 16l-3 3 3 3M4 19h4",
}


def icon(name: str) -> QIcon:
    out = QIcon()
    for mode, color in ((QIcon.Mode.Normal, "text"), (QIcon.Mode.Disabled, "comment")):
        for scale in (1, 2, 3):
            pixmap = QPixmap(18 * scale, 18 * scale)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            QSvgRenderer(
                QByteArray(
                    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path '
                    f'd="{ICONS[name]}" fill="none" stroke="{C[color]}" stroke-width="1.7" '
                    'stroke-linecap="round" stroke-linejoin="round"/></svg>'.encode()
                )
            ).render(painter)
            painter.end()
            pixmap.setDevicePixelRatio(scale)
            out.addPixmap(pixmap, mode)
    return out


class Entry(NamedTuple):
    name: str
    text: str
    keys: str
    act: Callable[[], object]
    needs: str  # what must be true for it to be of use; see EditBar.refresh


# The text areas handle these keys themselves, each for the one that is being typed in.
OWN_KEYS = {"undo", "redo", "cut", "copy", "paste", "all"}
BUTTONS = (
    "new save - undo redo - cut copy paste - find replace - indent unindent comment - wrap"
).split()
RIGHT_CLICK = (
    "undo redo - cut copy paste all - comment indent unindent - duplicate up down delete - "
    "find goto - ask"
).split()


class EditBar(QFrame):
    """The menus and buttons. The same actions are in the menu of a right click."""

    def __init__(self, pane: QWidget) -> None:
        super().__init__(objectName="strip")
        self.pane = pane
        self.actions_: dict[str, QAction] = {}
        self.needs: dict[str, str] = {}
        self.menus = QMenuBar()
        self.menus.setNativeMenuBar(False)
        self.menus.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        on = pane.on
        for title, entries in (
            ("&File", (
                Entry("new", "New file...", "Ctrl+N", pane.new_file, "project"),
                Entry("folder", "New folder...", "", pane.new_folder, "project"),
                None,
                Entry("save", "Save", "Ctrl+S", pane.save, "unsaved"),
                Entry("save_all", "Save all", "Ctrl+Shift+S", pane.save_all, "any unsaved"),
                None,
                Entry("close", "Close", "Ctrl+W", pane.close_page, "closable"),
            )),
            ("&Edit", (
                Entry("undo", "Undo", "Ctrl+Z", on("undo"), "undo"),
                Entry("redo", "Redo", "Ctrl+Y", on("redo"), "redo"),
                None,
                Entry("cut", "Cut", "Ctrl+X", on("cut"), "selected in file"),
                Entry("copy", "Copy", "Ctrl+C", on("copy"), "selected"),
                Entry("paste", "Paste", "Ctrl+V", on("paste"), "file"),
                Entry("all", "Select all", "Ctrl+A", on("selectAll"), "tab"),
                None,
                Entry("wrap", "Wrap long lines", "Alt+Z", pane.toggle_wrap, "tab"),
                None,
                Entry("ask", "Ask the assistant about this", "Ctrl+L", pane.ask_about, "file"),
            )),
            ("&Search", (
                Entry("find", "Find...", "Ctrl+F", pane.show_find, "tab"),
                Entry("replace", "Replace...", "Ctrl+H", pane.show_replace, "file"),
                Entry("next", "Find next", "F3", pane.find, "tab"),
                Entry("previous", "Find previous", "Shift+F3", pane.find_back, "tab"),
                None,
                Entry("goto", "Go to line...", "Ctrl+G", pane.go_to_line, "tab"),
            )),
            ("&Lines", (
                Entry("indent", "Indent", "Ctrl+]", on("indent"), "file"),
                Entry("unindent", "Unindent", "Ctrl+[", on("unindent"), "file"),
                Entry("comment", "Comment or uncomment", "Ctrl+/", on("toggle_comment"),
                      "comments"),
                None,
                Entry("duplicate", "Duplicate", "Ctrl+D", on("duplicate_lines"), "file"),
                Entry("up", "Move up", "Alt+Up", on("move_lines_up"), "file"),
                Entry("down", "Move down", "Alt+Down", on("move_lines_down"), "file"),
                Entry("delete", "Delete lines", "Ctrl+Shift+K", on("delete_lines"), "file"),
            )),
        ):  # fmt: skip
            menu = self.menus.addMenu(title)
            for entry in entries:
                if entry:
                    menu.addAction(self._action(entry))
                else:
                    menu.addSeparator()
        self.actions_["wrap"].setCheckable(True)

        self.buttons = QToolBar()
        self.buttons.setIconSize(QSize(18, 18))
        for name in BUTTONS:
            if name == "-":
                self.buttons.addSeparator()
            else:
                self.actions_[name].setIcon(icon(name))
                self.buttons.addAction(self.actions_[name])
        more = self.buttons.findChild(QToolButton, "qt_toolbar_ext_button")
        more.setIcon(icon("more"))  # shown when the window is too narrow for all buttons
        more.setIconSize(QSize(12, 12))
        self.setLayout(
            row(
                self.menus, self.buttons, label("Project", dim=True), pane.projects, pane.browse,
                margins=(6, 3, 10, 3),
            )
        )  # fmt: skip
        self.layout().setStretch(1, 1)
        self.refresh()

    def _action(self, entry: Entry) -> QAction:
        action = QAction(entry.text, self)
        action.triggered.connect(lambda *_: entry.act())
        action.setIconVisibleInMenu(False)
        name = entry.text.rstrip(".")
        action.setToolTip(f"{name} ({entry.keys})" if entry.keys else name)
        if entry.keys:
            action.setShortcut(QKeySequence(entry.keys))
        if entry.name in OWN_KEYS:  # the keys are only shown
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        else:
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.pane.addAction(action)
        self.actions_[entry.name], self.needs[entry.name] = action, entry.needs
        return action

    def refresh(self) -> None:
        """Grey out what cannot be done now."""
        pane, tab, file = self.pane, self.pane.view(), self.pane.current()
        selected = bool(tab and tab.textCursor().hasSelection())
        can = {
            "project": pane.root is not None,
            "tab": tab is not None,
            "file": file is not None,
            "closable": pane.can_close(),
            "unsaved": bool(file and file.dirty),
            "any unsaved": any(e.dirty for e in pane.editors()),
            "undo": bool(file and file.document().isUndoAvailable()),
            "redo": bool(file and file.document().isRedoAvailable()),
            "selected": selected,
            "selected in file": bool(file and selected),
            "comments": bool(file and file.language.comment),
        }
        for name, action in self.actions_.items():
            action.setEnabled(can[self.needs[name]])

    def right_click_menu(self) -> QMenu:
        menu = QMenu(self)
        for name in RIGHT_CLICK:
            if name == "-":
                menu.addSeparator()
            else:
                menu.addAction(self.actions_[name])
        return menu
