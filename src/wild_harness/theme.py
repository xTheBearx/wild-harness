"""Colours, the style sheet and a few small widgets shared by the whole window."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
    QStylePainter,
    QToolButton,
    QWidget,
)

C = {
    "bg": "#1b1f24", "panel": "#22272e", "raised": "#2c333b", "line": "#39424c",
    "text": "#dfe5eb", "dim": "#93a0ad", "accent": "#e0a43a", "on_accent": "#1b1f24",
    "editor": "#181c20", "current": "#20262c", "select": "#35506e",
    "added": "#1d3a2c", "removed": "#44262a", "ok": "#5fc08a", "bad": "#e07a7a",
    "keyword": "#7fb2ee", "type": "#5cc7b8", "string": "#d9a273", "comment": "#75828f",
    "number": "#c3a6ea", "special": "#e3cc83",
}  # fmt: skip

STYLE = (
    """
* { color: %(text)s; font-size: 13px; }
QMainWindow, QDialog, QMessageBox { background: %(panel)s; }
#centre { background: %(bg)s; }
QLabel, QCheckBox { background: transparent; }
QLabel[dim="true"] { color: %(dim)s; }
QLabel[strong="true"] { font-weight: 600; }
#bar, #strip { background: %(panel)s; border-bottom: 1px solid %(line)s; }
#status { background: %(panel)s; border-top: 1px solid %(line)s; }
#status QLabel { color: %(dim)s; font-size: 12px; }
#assistant, #files { background: %(panel)s; }
QPushButton, QComboBox { background: %(raised)s; border: 1px solid %(line)s; border-radius: 5px;
  padding: 5px 12px; min-height: 18px; }
QPushButton:hover, QComboBox:hover { border-color: %(dim)s; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, #ask:focus { border-color: %(accent)s; }
QPushButton:pressed { background: %(current)s; }
QPushButton[primary="true"] { background: %(accent)s; color: %(on_accent)s;
  border-color: %(accent)s; font-weight: 600; }
QPushButton:disabled, QPushButton[primary="true"]:disabled, QComboBox:disabled {
  background: %(panel)s; color: %(comment)s; border-color: %(line)s; }
QPushButton:checked { border: 2px solid %(accent)s; padding: 4px 11px; }
QComboBox::drop-down { border: 0; width: 22px; }
QComboBox QAbstractItemView, QMenu { background: %(raised)s; border: 1px solid %(line)s;
  selection-background-color: %(select)s; }
QMenu::item { padding: 6px 20px; } QMenu::item:selected { background: %(select)s; }
QLineEdit, QSpinBox, QDoubleSpinBox { background: %(raised)s; border: 1px solid %(line)s;
  border-radius: 5px; padding: 5px 8px; selection-background-color: %(select)s; }
#maintabs { background: transparent; }
#maintabs::tab { background: transparent; color: %(dim)s; padding: 9px 12px;
  border: 0; border-right: 1px solid %(line)s; border-bottom: 2px solid transparent; }
#maintabs::tab:selected { background: %(bg)s; color: %(text)s;
  border-bottom: 2px solid %(accent)s; }
#maintabs::tab:disabled { color: %(comment)s; }
QMenuBar { background: transparent; }
QMenuBar::item { background: transparent; padding: 5px 9px; border-radius: 4px; }
QMenuBar::item:selected { background: %(raised)s; }
QMenuBar::item:disabled, QMenu::item:disabled { color: %(comment)s; }
QMenu::separator { height: 1px; background: %(line)s; margin: 4px 0; }
QToolBar { background: transparent; border: 0; spacing: 2px; }
QToolBar::separator { background: %(line)s; width: 1px; margin: 5px 5px; }
QToolBar QToolButton { background: transparent; border: 1px solid transparent;
  border-radius: 4px; padding: 4px; }
QToolBar #qt_toolbar_ext_button { padding: 0; }
QToolBar QToolButton:hover { background: %(raised)s; border-color: %(line)s; }
QToolBar QToolButton:pressed { background: %(current)s; }
QToolBar QToolButton:checked { border-color: %(accent)s; }
QTabWidget::pane { border: 0; }
QTabBar { background: %(bg)s; }
QTabBar::tab { background: %(bg)s; color: %(dim)s; padding: 7px 12px;
  border-right: 1px solid %(line)s; }
QTabBar::tab:selected { background: %(editor)s; color: %(text)s; }
QTabBar QToolButton { background: %(raised)s; border: 1px solid %(line)s; }
#close { background: transparent; border: 0; color: %(dim)s; font-size: 15px; padding: 0 4px; }
#close::menu-indicator { image: none; }
#close:hover { color: %(text)s; background: %(raised)s; border-radius: 3px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid %(dim)s; border-radius: 3px; }
QCheckBox::indicator:checked { background: %(accent)s; border-color: %(accent)s; }
QTreeView { background: %(panel)s; border: 0; outline: 0; }
QTreeView::item { padding: 3px 0; }
QTreeView::item:hover { background: %(current)s; }
QTreeView::item:selected { background: %(raised)s; color: %(text)s; }
QPlainTextEdit { background: %(editor)s; border: 0; selection-background-color: %(select)s; }
#ask, #detail { background: %(raised)s; border: 1px solid %(line)s; border-radius: 5px; }
#detail { background: %(editor)s; }
#block { background: transparent; border: 0; selection-background-color: %(select)s; }
#you { background: %(raised)s; border-radius: 6px; }
#changes, #part { background: %(raised)s; border: 1px solid %(line)s; border-radius: 6px; }
#names { background: %(raised)s; border: 1px solid %(line)s; padding: 3px;
  selection-background-color: %(select)s; }
#names::item { padding: 3px 5px; }
#card { background: %(raised)s; border: 1px solid %(accent)s; border-radius: 6px; }
QScrollArea, #log { background: transparent; border: 0; }
QSplitter::handle { background: %(line)s; }
QScrollBar { background: transparent; width: 11px; height: 11px; }
QScrollBar::handle { background: %(line)s; border-radius: 4px; min-height: 28px;
  min-width: 28px; margin: 2px; }
QScrollBar::handle:hover { background: %(comment)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: %(raised)s; color: %(text)s; border: 1px solid %(line)s; }
"""
    % C
)


def apply(app: QApplication) -> None:
    """Make everything dark, including the parts a style sheet does not reach."""
    app.setStyle("Fusion")
    palette, role = QPalette(), QPalette.ColorRole
    for roles, name in (
        ((role.Window, role.Button, role.AlternateBase, role.ToolTipBase), "panel"),
        ((role.Base,), "editor"),
        ((role.Text, role.WindowText, role.ButtonText, role.ToolTipText, role.BrightText), "text"),
        ((role.Highlight,), "select"),
        ((role.HighlightedText,), "text"),
        ((role.PlaceholderText,), "dim"),
        ((role.Link,), "keyword"),
    ):
        for one in roles:
            palette.setColor(one, QColor(C[name]))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)


def app_icon() -> QIcon:
    return QIcon(str(Path(__file__).with_name("icon.svg")))


def code_font() -> QFont:
    font = QFont()
    have = set(QFontDatabase.families())
    wanted = ["Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Liberation Mono"]
    # None of these join characters, so <= and := always show as typed.
    if name := next((f for f in wanted if f in have), None):
        font.setFamily(name)
    else:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPixelSize(13)
    return font


def label(text: str = "", *, dim: bool = False, strong: bool = False) -> QLabel:
    """A label that never treats its text as HTML: much of it comes from websites and files."""
    out = QLabel(text)
    out.setTextFormat(Qt.TextFormat.PlainText)
    out.setProperty("dim", dim)
    out.setProperty("strong", strong)
    return out


def button(text: str, on_click=None, *, primary: bool = False) -> QPushButton:
    out = QPushButton(text)
    out.setProperty("primary", primary)
    out.setAutoDefault(False)
    if on_click:
        out.clicked.connect(lambda *_: on_click())
    return out


def close_button(on_click, tip: str = "Close") -> QToolButton:
    out = QToolButton(objectName="close", text="\u00d7", toolTip=tip)
    out.clicked.connect(lambda *_: on_click())
    return out


def row(*items, margins=(0, 0, 0, 0), spacing=8) -> QHBoxLayout:
    """A horizontal layout; None is a stretch."""
    out = QHBoxLayout()
    out.setContentsMargins(*margins)
    out.setSpacing(spacing)
    for item in items:
        if item is None:
            out.addStretch(1)
        elif isinstance(item, QWidget):
            out.addWidget(item)
        else:
            out.addLayout(item)
    return out


def panel(name: str, layout) -> QFrame:
    out = QFrame(objectName=name)
    out.setLayout(layout)
    return out


class Dot(QWidget):
    """A small status light. The text next to it always says the same thing in words."""

    def __init__(self, color: str = "dim") -> None:
        super().__init__()
        self.color = color
        self.setFixedSize(9, 9)

    def set(self, color: str) -> None:
        self.color = color
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(C[self.color]))
        painter.drawEllipse(1, 1, 7, 7)


class Combo(QComboBox):
    """The style sheet removes the platform's arrow, so draw one. Shortens text that is too long."""

    def __init__(self, elide: Qt.TextElideMode = Qt.TextElideMode.ElideRight) -> None:
        super().__init__()
        self.elide = elide
        self.setMinimumContentsLength(12)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.view().setTextElideMode(elide)

    def showPopup(self) -> None:
        wanted = self.view().sizeHintForColumn(0) + 24
        self.view().setMinimumWidth(min(max(wanted, self.width()), 700))
        super().showPopup()

    def paintEvent(self, _event) -> None:
        painter, option = QStylePainter(self), QStyleOptionComboBox()
        self.initStyleOption(option)
        text = self.currentText() or self.placeholderText()
        option.currentText = self.fontMetrics().elidedText(text, self.elide, self.width() - 42)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(C["dim"]), 1.6))
        x, y = self.width() - 18, self.height() / 2 - 2
        painter.drawPolyline(QPolygonF([QPointF(x, y), QPointF(x + 4, y + 4), QPointF(x + 8, y)]))


_BADGES: dict[str, QIcon] = {}
_BADGE_COLORS = {
    "vhdl": "keyword", "verilog": "type", "tcl": "string", "constraints": "number",
    "python": "special", "c": "bad",
}  # fmt: skip


def badge(suffix: str, language: str) -> QIcon:
    """A file icon showing the file's extension, coloured by language."""
    text = suffix.lstrip(".").upper()[:4]
    if text not in _BADGES:
        pixmap = QPixmap(68, 32)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(C[_BADGE_COLORS.get(language, "dim")]))
        painter.drawRoundedRect(0, 1, 32, 14, 3, 3)
        painter.setPen(QColor(C["editor"]))
        font = QFont()
        font.setPixelSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRect(0, 1, 32, 14), Qt.AlignmentFlag.AlignCenter, text or "-")
        painter.end()
        _BADGES[text] = QIcon(pixmap)
    return _BADGES[text]
