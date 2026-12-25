"""The Code editor tab: project files, open files and proposed changes."""

from __future__ import annotations

import difflib
import re
from pathlib import Path

from PySide6.QtCore import QDir, QFileInfo, QRect, QRegularExpression, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QIcon,
    QPainter,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)  # fmt: skip
from PySide6.QtWidgets import (
    QCheckBox,
    QFileIconProvider,
    QFileSystemModel,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QTreeView,
    QVBoxLayout,
    QWidget,
)  # fmt: skip

from .attach import Part
from .highlight import Highlighter, language_for
from .menus import EditBar
from .tabs import Tabs
from .theme import C, Combo, badge, button, code_font, label, panel, row
from .tools import decode
from .ui import clean

MAX_SIZE = 10_000_000
KEEP = QTextCursor.MoveMode.KeepAnchor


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

    def go_to(self, line: int) -> None:
        """Lines count from 1."""
        self.setTextCursor(QTextCursor(self.document().findBlockByNumber(line - 1)))
        self.centerCursor()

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
            cursor.setPosition(last.position() + last.length() - 1, KEEP)
            cursor.insertText("\n".join(new[top : len(new) - end]))
        if not self._opened or self.document().toRawText().split("\u2029") != new:
            self.setPlainText(text)
        self._opened = True

    def part(self) -> Part:
        """The selected lines, or the whole file if nothing is selected."""
        if not self.textCursor().hasSelection():
            return Part(self.path)
        return Part(self.path, self._selected_blocks()[0] + 1, self._selected_lines())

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
        if event.key() == Qt.Key.Key_Tab and cursor.hasSelection():
            self.indent()
        elif event.key() == Qt.Key.Key_Tab:
            self.insertPlainText(self._tab())
        elif event.key() == Qt.Key.Key_Backtab:
            self.unindent()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers():
            before = cursor.block().text()[: cursor.positionInBlock()]
            super().keyPressEvent(event)
            self.insertPlainText(re.match(r"[ \t]*", before)[0])
        else:
            super().keyPressEvent(event)

    def _tab(self) -> str:
        return "\t" if self.language.key == "make" else " " * self.language.indent

    def indent(self) -> None:
        self._each_line(lambda line: self._tab() + line if line else line)

    def unindent(self) -> None:
        self._each_line(lambda s: re.sub(rf"^(\t| {{1,{self.language.indent}}})", "", s))

    def duplicate_lines(self) -> None:
        """Put a copy below the selected lines, and select the same part of it."""
        lines, last = self._selected_lines(), self._selected_blocks()[1]
        self._put(last, last, [self.document().findBlockByNumber(last).text(), *lines], lines)

    def move_lines_up(self) -> None:
        first, last = self._selected_blocks()
        if first:
            above = self.document().findBlockByNumber(first - 1).text()
            self._put(first - 1, last, [*self._selected_lines(), above], [above], back=True)

    def move_lines_down(self) -> None:
        first, last = self._selected_blocks()
        if last + 1 < self.blockCount():
            below = self.document().findBlockByNumber(last + 1).text()
            self._put(first, last + 1, [below, *self._selected_lines()], [below])

    def delete_lines(self) -> None:
        first, last = self._selected_blocks()
        cursor = self._lines(first, last)
        if last + 1 < self.blockCount():
            cursor.movePosition(QTextCursor.MoveOperation.NextBlock, KEEP)
        elif first:
            end = cursor.position()
            cursor.setPosition(cursor.selectionStart() - 1)
            cursor.setPosition(end, KEEP)
        cursor.removeSelectedText()

    def _lines(self, first: int, last: int) -> QTextCursor:
        """A cursor that selects whole lines, without the end of the last one."""
        cursor = QTextCursor(self.document().findBlockByNumber(first))
        block = self.document().findBlockByNumber(last)
        cursor.setPosition(block.position() + block.length() - 1, KEEP)
        return cursor

    def _put(self, first: int, last: int, lines: list, moved: list, back: bool = False) -> None:
        """Replace lines, and move the selection by the size of the lines in `moved`."""
        cursor = self.textCursor()
        spots = cursor.anchor(), cursor.position()
        # Qt counts some characters as two.
        step = sum(len(s.encode("utf-16-le")) // 2 + 1 for s in moved) * (-1 if back else 1)
        self._lines(first, last).insertText("\n".join(lines))
        end = self.document().characterCount() - 1
        cursor = self.textCursor()
        cursor.setPosition(min(spots[0] + step, end))
        cursor.setPosition(min(spots[1] + step, end), KEEP)
        self.setTextCursor(cursor)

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
                self._lines(i, i).insertText(new)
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


class Blank(QWidget):
    """A code window with no file in it yet."""

    def __init__(self) -> None:
        super().__init__()
        self.words = label(dim=True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.words, alignment=Qt.AlignmentFlag.AlignCenter)


class EditorPane(QWidget):
    """The code windows: each has a tab of its own, and they share the file list and buttons."""

    changed = Signal()  # the current file, its position or its saved state changed
    attach = Signal(object)  # a Part to send along with the next request

    def __init__(self, tabs: Tabs | None = None) -> None:
        super().__init__()
        self.root: Path | None = None
        self.diff: DiffView | None = None
        self.wrap = False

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

        self.projects = Combo(Qt.TextElideMode.ElideLeft)  # the end of a path says most
        self.projects.setPlaceholderText("Choose a project folder")
        self.browse = button("Browse...")

        self.tabs = tabs or Tabs()
        self.tabs.chosen.connect(self._chosen)
        self.views = QStackedWidget()

        self.find_box, self.replace_box = QLineEdit(), QLineEdit()
        self.find_box.setPlaceholderText("Find")
        self.find_box.returnPressed.connect(self.find)
        self.find_box.textEdited.connect(lambda *_: self.found.setText(""))
        self.replace_box.setPlaceholderText("Replace with")
        self.replace_box.returnPressed.connect(self.replace)
        self.found = label(dim=True)
        self.found.setMinimumWidth(80)
        self.match_case, self.whole_words = QCheckBox("Match case"), QCheckBox("Whole words")
        self.replace_row = QWidget()
        self.replace_row.setLayout(
            row(
                self.replace_box,
                button("Replace", self.replace),
                button("Replace all", self.replace_all),
            )
        )
        bars = QVBoxLayout()
        bars.setContentsMargins(10, 6, 10, 6)
        bars.addLayout(
            row(
                self.find_box, self.found, button("Previous", self.find_back),
                button("Next", self.find), button("Close", self.hide_find),
            )
        )  # fmt: skip
        options = row(self.match_case, self.whole_words, self.replace_row, None, spacing=14)
        options.setStretch(2, 1000)
        bars.addLayout(options)
        self.find_bar = panel("strip", bars)
        self.find_bar.hide()

        files = QVBoxLayout()
        files.setContentsMargins(8, 10, 0, 0)
        files.addWidget(label("Project files", dim=True))
        files.addWidget(self.tree)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self.find_bar)
        right.addWidget(self.views, 1)
        side = QWidget()
        side.setLayout(right)
        splitter = QSplitter()
        splitter.setHandleWidth(1)
        splitter.addWidget(panel("files", files))
        splitter.addWidget(side)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([215, 800])
        self.bar = EditBar(self)
        self.changed.connect(self._refresh)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.bar)
        outer.addWidget(splitter, 1)
        self.new_window()

    # --- project ----------------------------------------------------------------------

    def set_project(self, root: Path) -> None:
        self.root = root
        self.bar.refresh()
        self._tidy()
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
        for text, make in (("New file...", self.new_file), ("New folder...", self.new_folder)):
            action = QAction(text, menu)
            action.triggered.connect(lambda _=False, make=make: make(folder))
            menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def _ask_name(self, title: str, folder: Path) -> Path | None:
        where = "the project folder" if folder == self.root else folder.name
        name, ok = QInputDialog.getText(self, title, f"Name, in {where}:")
        name = name.strip()
        if not ok or not name:
            return None
        path = folder / name
        if path.name != name or path.exists():
            self.warn(f"{name} cannot be created: it exists already or is not a plain name.")
            return None
        return path

    def _folder(self) -> Path:
        """Where a new file goes: next to the one that is open."""
        editor = self.current()
        return editor.path.parent if editor else self.root

    def new_file(self, folder: Path | None = None) -> None:
        if path := self._ask_name("New file", folder or self._folder()):
            try:
                path.touch(exist_ok=False)
            except OSError as e:
                self.warn(str(e))
            else:
                self.open(path)

    def new_folder(self, folder: Path | None = None) -> None:
        if path := self._ask_name("New folder", folder or self._folder()):
            try:
                path.mkdir()
            except OSError as e:
                self.warn(str(e))

    # --- files ------------------------------------------------------------------------

    def warn(self, text: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, "Wild Harness", text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.exec()

    def pages(self) -> list[QWidget]:
        """The code windows, in the order of their tabs."""
        return [p for p in self.tabs.pages() if self.views.indexOf(p) >= 0]

    def editors(self) -> list[FileEditor]:
        return [p for p in self.pages() if isinstance(p, FileEditor)]

    def view(self) -> CodeView | None:
        """The file or proposed change in the code window used last."""
        page = self.views.currentWidget()
        return page if isinstance(page, CodeView) else None

    def current(self) -> FileEditor | None:
        page = self.view()
        return page if isinstance(page, FileEditor) else None

    def _chosen(self, page: QWidget) -> None:
        if self.views.indexOf(page) >= 0:
            self.views.setCurrentWidget(page)
            self.changed.emit()

    def _add(self, page: QWidget, name: str, on_close, after: QWidget | None = None) -> None:
        self.views.addWidget(page)
        pages = self.pages()
        self.tabs.add(page, name, on_close, after or (pages[-1] if pages else None))
        self._tidy()

    def _remove(self, page: QWidget) -> None:
        """Close a code window. There is always one left."""
        if self.pages() == [page]:
            self.new_window()
        rest = self.tabs.latest(p for p in self.pages() if p is not page)
        if self.tabs.page() is page:
            self.tabs.choose(rest)
        elif self.views.currentWidget() is page:
            self.views.setCurrentWidget(rest)
        self.tabs.remove(page)
        self.views.removeWidget(page)
        page.deleteLater()
        self._tidy()
        self.changed.emit()

    def _tidy(self) -> None:
        for page in (pages := self.pages()):
            if isinstance(page, Blank):
                self.tabs.closer(page).setVisible(len(pages) > 1)
                page.words.setText(
                    "Click a file in the list to open it here."
                    if self.root
                    else "Choose a project folder above."
                )

    def new_window(self) -> Blank:
        """Add an empty code window. The next file that is opened there goes into it."""
        page = Blank()
        self._add(page, "Code", self.close_page)
        return page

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
            here = self.views.currentWidget()
            self._add(editor, path.name, self.close_page, here)
            self.tabs.set_icon(editor, badge(path.suffix, editor.language.key))
            editor.document().modificationChanged.connect(lambda *_: self._title(editor))
            editor.cursorPositionChanged.connect(self.changed.emit)
            editor.selectionChanged.connect(self.bar.refresh)
            editor.document().undoAvailable.connect(lambda *_: self.bar.refresh())
            editor.document().redoAvailable.connect(lambda *_: self.bar.refresh())
            editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            editor.customContextMenuRequested.connect(lambda at: self._right_click(editor, at))
            self._wrap(editor)
            self._title(editor)
            self.tabs.choose(editor)
            if isinstance(here, Blank):
                self._remove(here)
        self.tabs.choose(editor)
        editor.setFocus()

    def _title(self, editor: FileEditor) -> None:
        self.tabs.name(editor, editor.path.name + (" *" if editor.dirty else ""), str(editor.path))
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

    def can_close(self) -> bool:
        page = self.views.currentWidget()
        return page is not self.diff and (len(self.pages()) > 1 or not isinstance(page, Blank))

    def close_page(self, page: QWidget | None = None) -> None:
        page = page or self.views.currentWidget()
        if page is self.diff:
            return  # a proposed change closes when it is answered
        if (
            isinstance(page, FileEditor)
            and page.dirty
            and not self.confirm(
                f"Close {page.path.name} and lose its unsaved changes?", "Close without saving"
            )
        ):
            return
        self._remove(page)

    def close_all(self) -> None:
        for page in self.pages():
            self._remove(page)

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
                self._remove(editor)

    # --- proposed changes -------------------------------------------------------------

    def show_diff(self, path: Path, before: str, after: str) -> DiffView:
        self.close_diff()
        self.diff = DiffView(path, before, after)
        self.diff.selectionChanged.connect(self.bar.refresh)
        self._wrap(self.diff)
        self._add(self.diff, f"{path.name} (proposed)", None, self.editor_for(path))
        self.tabs.set_icon(self.diff, badge(path.suffix, self.diff.language.key))
        self.tabs.choose(self.diff)
        return self.diff

    def close_diff(self) -> None:
        if diff := self.diff:
            if self.tabs.page() is diff and (editor := self.editor_for(diff.path)):
                self.tabs.choose(editor)
            self.diff = None
            self._remove(diff)

    # --- editing ----------------------------------------------------------------------

    def on(self, name: str):
        """A function that does something with the file that is open."""

        def act() -> None:
            tab = self.view()
            if hasattr(tab, name):
                getattr(tab, name)()
                tab.setFocus()

        return act

    def _refresh(self) -> None:
        self.bar.refresh()
        self.replace_row.setEnabled(self.current() is not None)

    def _right_click(self, editor: FileEditor, at) -> None:
        menu = self.bar.right_click_menu()
        menu.exec(editor.viewport().mapToGlobal(at))
        menu.deleteLater()

    def _wrap(self, view: CodeView) -> None:
        modes = QPlainTextEdit.LineWrapMode
        view.setLineWrapMode(modes.WidgetWidth if self.wrap else modes.NoWrap)

    def toggle_wrap(self) -> None:
        self.wrap = not self.wrap
        self.bar.actions_["wrap"].setChecked(self.wrap)
        for page in self.pages():
            if isinstance(page, CodeView):
                self._wrap(page)

    def go_to_line(self) -> None:
        if tab := self.view():
            now, last = tab.textCursor().blockNumber() + 1, tab.blockCount()
            line, ok = QInputDialog.getInt(self, "Go to line", f"Line, 1 to {last}:", now, 1, last)
            if ok:
                tab.go_to(line)
                tab.setFocus()

    def ask_about(self) -> None:
        if editor := self.current():
            self.attach.emit(editor.part())

    # --- find and replace -------------------------------------------------------------

    def show_find(self, replace: bool = False) -> None:
        self.find_bar.show()
        self.replace_row.setVisible(replace)
        self.found.setText("")
        tab = self.view()
        if tab and "\u2029" not in (text := tab.textCursor().selectedText()) and text:
            self.find_box.setText(text)
        self.find_box.setFocus()
        self.find_box.selectAll()

    def show_replace(self) -> None:
        self.show_find(replace=True)

    def hide_find(self) -> None:
        self.find_bar.hide()
        if tab := self.view():
            tab.setFocus()

    def _sought(self) -> QRegularExpression:
        # Qt's own search for whole words finds clk in clk_en.
        text = QRegularExpression.escape(self.find_box.text())
        options = QRegularExpression.PatternOption
        flags = options.UseUnicodePropertiesOption
        if not self.match_case.isChecked():
            flags |= options.CaseInsensitiveOption
        if self.whole_words.isChecked():
            text = rf"(?<!\w){text}(?!\w)"
        return QRegularExpression(text, flags)

    def _flags(self) -> QTextDocument.FindFlag:
        """Qt goes by this, whatever the expression says."""
        case = self.match_case.isChecked()
        return QTextDocument.FindFlag.FindCaseSensitively if case else QTextDocument.FindFlag(0)

    def find(self, back: bool = False) -> None:
        tab = self.view()
        if not tab or not self.find_box.text():
            return
        sought, flags = self._sought(), self._flags()
        if back:
            flags |= QTextDocument.FindFlag.FindBackward
        if not tab.find(sought, flags):  # wrap around
            cursor = tab.textCursor()
            move = QTextCursor.MoveOperation
            tab.moveCursor(move.End if back else move.Start)
            if not tab.find(sought, flags):
                tab.setTextCursor(cursor)
                self.found.setText("Not found")
                return
        self._count(tab, sought)

    def find_back(self) -> None:
        self.find(back=True)

    def _count(self, tab: CodeView, sought: QRegularExpression) -> None:
        """Show which one of how many is selected."""
        here, total, number = tab.textCursor().selectionStart(), 0, 0
        matches = sought.globalMatch(tab.document().toRawText())
        while matches.hasNext() and total < 9999:
            total += 1
            if matches.next().capturedStart() == here:
                number = total
        more = "+" if matches.hasNext() else ""
        self.found.setText(f"{number or '?'} of {total}{more}")

    def replace(self) -> None:
        """Replace the match that is selected, and go to the next one."""
        editor = self.current()
        if not editor or not self.find_box.text():
            return
        cursor = editor.textCursor()
        match = editor.document().find(self._sought(), cursor.selectionStart(), self._flags())
        places = (cursor.selectionStart(), cursor.selectionEnd())
        if cursor.hasSelection() and places == (match.selectionStart(), match.selectionEnd()):
            cursor.insertText(self.replace_box.text())
        self.find()

    def replace_all(self) -> None:
        editor = self.current()
        if not editor or not self.find_box.text():
            return
        sought, new, count = self._sought(), self.replace_box.text(), 0
        whole = QTextCursor(editor.document())
        whole.beginEditBlock()  # one Ctrl+Z takes all of it back
        flags = self._flags()
        match = editor.document().find(sought, 0, flags)
        while not match.isNull():
            match.insertText(new)
            count += 1
            match = editor.document().find(sought, match.position(), flags)
        whole.endEditBlock()
        self.found.setText(f"{count} replaced" if count else "Not found")
