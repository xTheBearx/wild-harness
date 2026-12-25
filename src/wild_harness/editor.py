"""The Code editor tab: project files, open files and proposed changes."""

from __future__ import annotations

import difflib
import re
from pathlib import Path

from PySide6.QtCore import QDir, QFileInfo, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QIcon,
    QKeySequence,
    QPainter,
    QShortcut,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)  # fmt: skip
from PySide6.QtWidgets import (
    QFileIconProvider,
    QFileSystemModel,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QTabBar,
    QTabWidget,
    QTextEdit,
    QTreeView,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from .attach import Part
from .highlight import Highlighter, language_for
from .theme import C, badge, button, close_button, code_font, label, panel, row
from .tools import decode
from .ui import clean

MAX_SIZE = 10_000_000


class Gutter(QWidget):
    def __init__(self, view: CodeView) -> None:
        super().__init__(view)
        self.view = view

    def paintEvent(self, event) -> None:
        view, painter = self.view, QPainter(self)
        painter.fillRect(event.rect(), QColor(C["editor"]))
        painter.setFont(view.font())
        painter.setPen(QColor(C["comment"]))
        block = view.firstVisibleBlock()
        height = view.fontMetrics().height()
        while block.isValid():
            top = view.blockBoundingGeometry(block).translated(view.contentOffset()).top()
            if top > event.rect().bottom():
                break
            area = QRect(0, int(top), self.width() - 14, height)
            painter.drawText(area, Qt.AlignmentFlag.AlignRight, view.line_name(block.blockNumber()))
            block = block.next()


class CodeView(QPlainTextEdit):
    """A text area with line numbers and highlighting."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.language = language_for(path)
        self.setFont(code_font())
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.gutter = Gutter(self)
        self.highlighter = Highlighter(self.document(), self.language)
        self.blockCountChanged.connect(self._fit)
        self.updateRequest.connect(self._scrolled)
        self._fit()

    def line_name(self, index: int) -> str:
        return str(index + 1)

    def _fit(self) -> None:
        digits = max(4, len(str(self.blockCount())) + 1)
        width = self.fontMetrics().horizontalAdvance("0") * digits + 22
        self.setViewportMargins(width, 0, 0, 0)
        area = self.contentsRect()
        self.gutter.setGeometry(area.left(), area.top(), width, area.height())

    def _scrolled(self, rect, dy: int) -> None:
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def tint(self, lines: dict[int, str]) -> None:
        """Colour whole lines."""
        out = []
        for index, color in lines.items():
            extra = QTextEdit.ExtraSelection()
            extra.format.setBackground(QColor(C[color]))
            extra.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            extra.cursor = QTextCursor(self.document().findBlockByNumber(index))
            out.append(extra)
        self.setExtraSelections(out)


class FileEditor(CodeView):
    """One open file. Encoding and line endings are kept as they were."""

    asked_about = Signal()

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.encoding, self.newline, self.disk = "utf-8", "\n", b""
        self.cursorPositionChanged.connect(self._mark_line)
        self._opened = False
        self.load()

    def load(self) -> None:
        """Read the file, keeping the cursor and scroll position. Raises OSError."""
        data = self.path.read_bytes()
        if len(data) > MAX_SIZE:
            raise OSError("The file is too large to open here.")
        if b"\0" in data:
            raise OSError("This is not a text file.")
        text, self.encoding = decode(data)
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.disk = data
        spot = self.textCursor().position()
        scroll = self.verticalScrollBar().value()
        self._show(text.replace("\r\n", "\n"))
        cursor = self.textCursor()
        cursor.setPosition(min(spot, self.document().characterCount() - 1))
        self.setTextCursor(cursor)
        self.verticalScrollBar().setValue(scroll)
        self.document().setModified(False)
        self._mark_line()

    def _show(self, text: str) -> None:
        """Replace only the lines that differ, so that Ctrl+Z can bring the old ones back."""
        old, new = self.document().toRawText().split("\u2029"), text.split("\n")
        if self._opened and old != new:
            most = min(len(old), len(new)) - 1
            top = next((i for i in range(most) if old[i] != new[i]), most)
            most -= top
            end = next((i for i in range(most) if old[-1 - i] != new[-1 - i]), most)
            cursor = QTextCursor(self.document().findBlockByNumber(top))
            last = self.document().findBlockByNumber(len(old) - end - 1)
            keep = QTextCursor.MoveMode.KeepAnchor
            cursor.setPosition(last.position() + last.length() - 1, keep)
            cursor.insertText("\n".join(new[top : len(new) - end]))
        if not self._opened or self.document().toRawText().split("\u2029") != new:
            self.setPlainText(text)
        self._opened = True

    def part(self) -> Part:
        """The selected lines, or the whole file if nothing is selected."""
        if not self.textCursor().hasSelection():
            return Part(self.path)
        return Part(self.path, self._selected_blocks()[0] + 1, self._selected_lines())

    def contextMenuEvent(self, event) -> None:
        menu = self.createStandardContextMenu(event.pos())
        menu.addSeparator()
        what = "these lines" if self.textCursor().hasSelection() else "this file"
        menu.addAction(f"Ask the assistant about {what}\tCtrl+L", self.asked_about.emit)
        menu.exec(event.globalPos())
        menu.deleteLater()

    def encoded(self) -> bytes:
        # toPlainText() would turn no-break spaces into spaces; toRawText() keeps them.
        text = self.document().toRawText().replace("\u2029", "\n")
        return text.replace("\n", self.newline).encode(self.encoding)

    def save(self) -> None:
        """Raises OSError or UnicodeEncodeError."""
        data = self.encoded()
        self.path.write_bytes(data)
        self.disk = data
        self.document().setModified(False)

    @property
    def dirty(self) -> bool:
        return self.document().isModified()

    def _mark_line(self) -> None:
        self.tint({self.textCursor().blockNumber(): "current"})

    def keyPressEvent(self, event) -> None:
        cursor = self.textCursor()
        tab = "\t" if self.language.key == "make" else " " * self.language.indent
        if event.key() == Qt.Key.Key_Tab and cursor.hasSelection():
            self._each_line(lambda line: tab + line if line else line)
        elif event.key() == Qt.Key.Key_Tab:
            self.insertPlainText(tab)
        elif event.key() == Qt.Key.Key_Backtab:
            self._each_line(lambda s: re.sub(rf"^(\t| {{1,{self.language.indent}}})", "", s))
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            before = cursor.block().text()[: cursor.positionInBlock()]
            super().keyPressEvent(event)
            self.insertPlainText(re.match(r"[ \t]*", before)[0])
        else:
            super().keyPressEvent(event)

    def toggle_comment(self) -> None:
        mark = self.language.comment
        if not mark:
            return
        lines = [s for s in self._selected_lines() if s.strip()]
        if lines and all(s.lstrip().startswith(mark) for s in lines):
            self._each_line(lambda s: re.sub(rf"^(\s*){re.escape(mark)} ?", r"\1", s))
        else:
            self._each_line(lambda s: re.sub(r"^(\s*)(?=\S)", rf"\g<1>{mark} ", s))

    def _selected_blocks(self) -> tuple[int, int]:
        cursor = self.textCursor()
        document = self.document()
        first = document.findBlock(cursor.selectionStart())
        last = document.findBlock(max(cursor.selectionStart(), cursor.selectionEnd() - 1))
        return first.blockNumber(), last.blockNumber()

    def _selected_lines(self) -> list[str]:
        first, last = self._selected_blocks()
        return [self.document().findBlockByNumber(i).text() for i in range(first, last + 1)]

    def _each_line(self, change) -> None:
        first, last = self._selected_blocks()
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        for i in range(first, last + 1):
            block = self.document().findBlockByNumber(i)
            new = change(block.text())
            if new != block.text():
                cursor.setPosition(block.position())
                cursor.movePosition(
                    QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor
                )
                cursor.insertText(new)
        cursor.endEditBlock()


class DiffView(CodeView):
    """A proposed change: the whole file with removed and added lines coloured."""

    def __init__(self, path: Path, before: str, after: str) -> None:
        self.names: list[str] = []
        super().__init__(path)
        self.setReadOnly(True)
        old, new = before.splitlines(), after.splitlines()
        lines, tints = [], {}
        self.added = self.removed = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, old, new, autojunk=False
        ).get_opcodes():
            if tag != "equal":
                for line in old[i1:i2]:
                    tints[len(lines)] = "removed"
                    lines.append(line)
                    self.names.append("-")
                self.removed += i2 - i1
                self.added += j2 - j1
            for j in range(j1, j2):
                if tag != "equal":
                    tints[len(lines)] = "added"
                lines.append(new[j])
                self.names.append(("+ " if tag != "equal" else "") + str(j + 1))
        self.setPlainText("\n".join(clean(s) for s in lines))
        self.tint(tints)
        if tints:
            self.setTextCursor(QTextCursor(self.document().findBlockByNumber(min(tints))))

    def line_name(self, index: int) -> str:
        return self.names[index] if index < len(self.names) else ""

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.centerCursor()


class Icons(QFileIconProvider):
    def icon(self, info):
        if isinstance(info, QFileInfo) and not info.isDir():
            path = Path(info.fileName())
            return badge(path.suffix, language_for(path).key)
        return QIcon()  # folders have an arrow already


class EditorPane(QWidget):
    changed = Signal()  # the current file, its position or its saved state changed
    attach = Signal(object)  # a Part to send along with the next request

    def __init__(self) -> None:
        super().__init__()
        self.root: Path | None = None
        self.diff: DiffView | None = None

        self.model = QFileSystemModel(self)
        self.model.setIconProvider(Icons())
        self.model.setFilter(
            QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot | QDir.Filter.AllDirs
        )
        self.tree = QTreeView()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(34, 16))
        self.tree.setIndentation(14)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.activated.connect(self._open_index)
        self.tree.clicked.connect(self._open_index)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.setMovable(True)
        self.tabs.setIconSize(QSize(34, 16))
        self.tabs.currentChanged.connect(lambda *_: self.changed.emit())

        self.find_box = QLineEdit()
        self.find_box.setPlaceholderText("Find")
        self.find_box.returnPressed.connect(self.find)
        self.find_bar = panel(
            "strip",
            row(
                self.find_box,
                button("Next", self.find),
                button("Previous", lambda: self.find(back=True)),
                button("Close", self._hide_find),
                margins=(10, 6, 10, 6),
            ),
        )
        self.find_bar.hide()

        files = QVBoxLayout()
        files.setContentsMargins(8, 10, 0, 0)
        files.addWidget(label("Project files", dim=True))
        files.addWidget(self.tree)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self.find_bar)
        right.addWidget(self.tabs, 1)
        side = QWidget()
        side.setLayout(right)
        splitter = QSplitter()
        splitter.setHandleWidth(1)
        splitter.addWidget(panel("files", files))
        splitter.addWidget(side)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([215, 800])
        outer = row(splitter)
        self.setLayout(outer)

        for keys, action in (
            (QKeySequence.StandardKey.Save, self.save),
            ("Ctrl+Shift+S", self.save_all),
            (QKeySequence.StandardKey.Find, self._show_find),
            ("F3", self.find),
            ("Shift+F3", lambda: self.find(back=True)),
            ("Ctrl+/", self._comment),
            ("Ctrl+L", self._ask_about),
            ("Ctrl+W", lambda: self.close_tab(self.tabs.currentIndex())),
        ):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

    # --- project ----------------------------------------------------------------------

    def set_project(self, root: Path) -> None:
        self.root = root
        self.model.setRootPath(str(root))
        self.tree.setModel(self.model)
        self.tree.setRootIndex(self.model.index(str(root)))
        for column in range(1, self.model.columnCount()):
            self.tree.hideColumn(column)

    def _open_index(self, index) -> None:
        if not self.model.isDir(index):
            self.open(Path(self.model.filePath(index)))

    def _menu(self, point) -> None:
        if not self.root:
            return
        index = self.tree.indexAt(point)
        chosen = Path(self.model.filePath(index)) if index.isValid() else self.root
        folder = chosen if chosen.is_dir() else chosen.parent
        menu = QMenu(self)
        if folder is not chosen:
            menu.addAction("Send along with the request", lambda: self.attach.emit(Part(chosen)))
            menu.addSeparator()
        for text, make in (("New file...", self._new_file), ("New folder...", self._new_folder)):
            action = QAction(text, menu)
            action.triggered.connect(lambda _=False, make=make: make(folder))
            menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def _ask_name(self, title: str, folder: Path) -> Path | None:
        name, ok = QInputDialog.getText(self, title, "Name:")
        name = name.strip()
        if not ok or not name:
            return None
        path = folder / name
        if path.name != name or path.exists():
            self.warn(f"{name} cannot be created: it exists already or is not a plain name.")
            return None
        return path

    def _new_file(self, folder: Path) -> None:
        if path := self._ask_name("New file", folder):
            try:
                path.touch(exist_ok=False)
            except OSError as e:
                self.warn(str(e))
            else:
                self.open(path)

    def _new_folder(self, folder: Path) -> None:
        if path := self._ask_name("New folder", folder):
            try:
                path.mkdir()
            except OSError as e:
                self.warn(str(e))

    # --- files ------------------------------------------------------------------------

    def warn(self, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, "Wild Harness", text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def editors(self) -> list[FileEditor]:
        tabs = (self.tabs.widget(i) for i in range(self.tabs.count()))
        return [t for t in tabs if isinstance(t, FileEditor)]

    def current(self) -> FileEditor | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, FileEditor) else None

    def editor_for(self, path: Path) -> FileEditor | None:
        return next((e for e in self.editors() if e.path == path), None)

    def open(self, path: Path) -> None:
        path = path.resolve()
        editor = self.editor_for(path)
        if not editor:
            try:
                editor = FileEditor(path)
            except OSError as e:
                self.warn(f"{path.name}: {e}")
                return
            index = self.tabs.addTab(editor, badge(path.suffix, editor.language.key), "")
            self.tabs.setTabToolTip(index, str(path).replace("<", "&lt;"))
            close = close_button(lambda: self.close_tab(self.tabs.indexOf(editor)))
            self.tabs.tabBar().setTabButton(index, QTabBar.ButtonPosition.RightSide, close)
            editor.document().modificationChanged.connect(lambda *_: self._title(editor))
            editor.cursorPositionChanged.connect(self.changed.emit)
            editor.asked_about.connect(self._ask_about)
            self._title(editor)
        self.tabs.setCurrentWidget(editor)
        editor.setFocus()

    def _title(self, editor: FileEditor) -> None:
        name = editor.path.name.replace("&", "&&")
        self.tabs.setTabText(self.tabs.indexOf(editor), name + (" *" if editor.dirty else ""))
        self.changed.emit()

    def save(self, editor: FileEditor | None = None) -> bool:
        editor = editor or self.current()
        if not editor:
            return True
        try:
            on_disk = editor.path.read_bytes() if editor.path.exists() else None
            if on_disk not in (None, editor.disk) and not self.confirm(
                f"{editor.path.name} was changed outside the editor. Overwrite it?", "Overwrite"
            ):
                return False
            editor.save()
        except (OSError, UnicodeEncodeError) as e:
            self.warn(f"{editor.path.name} was not saved: {e}")
            return False
        return True

    def save_all(self) -> bool:
        return all([self.save(e) for e in self.editors() if e.dirty])

    def confirm(self, text: str, yes: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "Wild Harness", text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        accept = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is accept

    def settle_unsaved(self, why: str) -> bool:
        """Offer to save changed files. Returns False if the user cancels."""
        dirty = [e for e in self.editors() if e.dirty]
        if not dirty:
            return True
        names = ", ".join(e.path.name for e in dirty)
        box = QMessageBox(
            QMessageBox.Icon.Question, "Wild Harness", f"Save changes to {names}?", parent=self
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setInformativeText(why)
        kinds = QMessageBox.StandardButton
        box.setStandardButtons(kinds.Save | kinds.Discard | kinds.Cancel)
        choice = box.exec()
        if choice == kinds.Save:
            return self.save_all()
        return choice == kinds.Discard

    def close_tab(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is None or widget is self.diff:
            return  # a proposed change closes when it is answered
        if widget.dirty and not self.confirm(
            f"Close {widget.path.name} and lose its unsaved changes?", "Close without saving"
        ):
            return
        self.tabs.removeTab(index)
        widget.deleteLater()

    def close_all(self) -> None:
        for editor in self.editors():
            self.tabs.removeTab(self.tabs.indexOf(editor))
            editor.deleteLater()

    def reload_unchanged(self) -> None:
        """Show what is on disk now, except in files with unsaved changes."""
        for editor in self.editors():
            try:
                if not editor.dirty and editor.path.read_bytes() != editor.disk:
                    editor.load()
            except OSError:
                pass  # deleted; keep showing the text so it can be saved again

    def show_disk(self, path: Path) -> None:
        """Show a file as it is on disk, dropping unsaved changes. Close it if it is gone."""
        if editor := self.editor_for(path):
            editor.document().setModified(False)
            if path.exists():
                self.reload_unchanged()
            else:
                self.close_tab(self.tabs.indexOf(editor))

    # --- proposed changes -------------------------------------------------------------

    def show_diff(self, path: Path, before: str, after: str) -> DiffView:
        self.close_diff()
        self.diff = DiffView(path, before, after)
        editor = self.editor_for(path)
        index = self.tabs.indexOf(editor) + 1 if editor else self.tabs.count()
        name = clean(path.name).replace("&", "&&")
        icon = badge(path.suffix, self.diff.language.key)
        self.tabs.insertTab(index, self.diff, icon, f"{name} (proposed)")
        self.tabs.setCurrentWidget(self.diff)
        return self.diff

    def close_diff(self) -> None:
        if self.diff:
            self.tabs.removeTab(self.tabs.indexOf(self.diff))
            self.diff.deleteLater()
            self.diff = None

    # --- find -------------------------------------------------------------------------

    def _show_find(self) -> None:
        self.find_bar.show()
        editor = self.tabs.currentWidget()
        if editor and "\u2029" not in (text := editor.textCursor().selectedText()) and text:
            self.find_box.setText(text)
        self.find_box.setFocus()
        self.find_box.selectAll()

    def _hide_find(self) -> None:
        self.find_bar.hide()
        if editor := self.tabs.currentWidget():
            editor.setFocus()

    def find(self, back: bool = False) -> None:
        editor, text = self.tabs.currentWidget(), self.find_box.text()
        if not editor or not text:
            return
        flags = QTextDocument.FindFlag.FindBackward if back else QTextDocument.FindFlag(0)
        if not editor.find(text, flags):  # wrap around
            cursor = editor.textCursor()
            move = QTextCursor.MoveOperation
            editor.moveCursor(move.End if back else move.Start)
            if not editor.find(text, flags):
                editor.setTextCursor(cursor)

    def _ask_about(self) -> None:
        if editor := self.current():
            self.attach.emit(editor.part())

    def _comment(self) -> None:
        if editor := self.current():
            editor.toggle_comment()
