"""The main window."""

from __future__ import annotations

import html
import re
from pathlib import Path

from PySide6.QtCore import QEvent, QSettings, QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStackedLayout,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)  # fmt: skip
from shiboken6 import delete

from .assistant import AssistantPanel, ChangesCard
from .backend import Approval, Backend
from .chat import LABELS
from .dialogs import AddSite, Settings
from .editor import EditorPane
from .sites import PLACES, Site, SiteError, home, load_site, site_names
from .theme import Combo, Dot, app_icon, button, close_button, label, panel, row
from .tools import Change
from .ui import clean
from .webview import Profiles, WebTab

EDITOR, BROWSER = 0, 1
STATES = {
    "found": ("ok", "Found"),
    "waiting": ("ok", "No reply yet"),
    "hidden": ("accent", "Not on the page now"),
    "missing": ("accent", "Not found"),
}
# Normal on the way to the first reply: these parts show up one after the other.
LATER = {
    ("send", "missing"): ("dim", "Shows after typing"),
    ("send", "hidden"): ("dim", "Shows after typing"),
    ("reply", "missing"): ("dim", "After first message"),
}


ELSEWHERE = {
    "edge": "This website is open in its own Edge window.\n\n"
    "Sign in there, and keep that window open. Everything else works the same from here.",
    "extension": "This website is open in your everyday browser.\n\n"
    "Press Allow there to connect. That gives this program access to the whole browser,\n"
    "with everything you are signed in to. It uses only this website's tab.",
    "copy": "You carry the messages: paste each one into the AI's chat, then copy its reply.\n\n"
    "Open the website in any browser and start a new chat there. Then type your request here.",
}


class BrowserPane(QWidget):
    """The website's tabs, with the strip that shows which of its parts are known."""

    def __init__(self) -> None:
        super().__init__()
        self.profiles = Profiles()
        self.bar = QTabBar()
        self.bar.setDrawBase(False)
        self.bar.setExpanding(False)
        self.bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.plus = QToolButton(objectName="close", text="+", toolTip="New chat in a new tab")
        self.tab_row = QWidget(objectName="tabrow")
        self.tab_row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)  # the editor is behind it
        self.tab_row.setLayout(row(self.bar, self.plus, None, spacing=6))
        self.address = QLineEdit()
        self.address.returnPressed.connect(self._go)
        keep = self.address.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # so "Open in" stays where it is
        self.address.setSizePolicy(keep)
        self.place = Combo()
        for key, name in PLACES.items():
            self.place.addItem(name, key)
        self.retry = button("Retry card")
        self.back = button("Back", lambda: self.web and self.web.back())
        self.reload = button("Reload", lambda: self.web and self.web.reload())
        self.detect = button("Detect again")
        self.outlines = button("Outlines")
        self.outlines.setCheckable(True)
        self.outlines.setChecked(True)
        self.parts = {}
        strip = []
        for part, name in LABELS.items():
            light, state, pick = Dot(), label("Looking", dim=True), button("Pick")
            pick.setCheckable(True)
            self.parts[part] = (light, state, pick)
            strip.append(row(light, label(name, strong=True), state, pick, spacing=7))
        self.elsewhere = label(dim=True)
        self.elsewhere.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.visit = button("Open the website")
        away = QWidget(objectName="centre")
        away.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)  # the editor is behind it
        column = QVBoxLayout(away)
        column.addStretch(1)
        column.addWidget(self.elsewhere)
        column.addWidget(self.visit, alignment=Qt.AlignmentFlag.AlignCenter)
        column.addStretch(1)
        views = QWidget()
        self.views = QStackedLayout(views)
        self.stack = QStackedLayout()
        self.stack.addWidget(views)
        self.stack.addWidget(away)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.tab_row)
        layout.addWidget(
            panel("strip", row(self.back, self.reload, self.retry, self.address,
                               label("Open in", dim=True), self.place, margins=(10, 8, 10, 8)))
        )  # fmt: skip
        self.strip = panel("strip", row(*strip, None, self.outlines, self.detect,
                                        margins=(12, 8, 12, 8), spacing=20))  # fmt: skip
        layout.addWidget(self.strip)
        layout.addLayout(self.stack, 1)

    @property
    def web(self) -> WebTab | None:
        return self.views.currentWidget()

    def add_tab(self, name: str, url: str, on_close) -> WebTab:
        """Open a tab and show it, without announcing the change."""
        tab = WebTab(self.profiles.get(name), url)
        self.views.addWidget(tab)
        blocker = QSignalBlocker(self.bar)
        index = self.bar.addTab("New chat")
        close = close_button(lambda: on_close(tab), "Close this chat")
        self.bar.setTabButton(index, QTabBar.ButtonPosition.RightSide, close)
        self.bar.setCurrentIndex(index)
        blocker.unblock()
        tab.titleChanged.connect(lambda title: self._title(tab, title))
        tab.iconChanged.connect(lambda icon: self.bar.setTabIcon(self.views.indexOf(tab), icon))
        tab.urlChanged.connect(lambda _url: self.show_address())
        self.show_tab()
        return tab

    def remove_tab(self, tab: WebTab) -> None:
        blocker = QSignalBlocker(self.bar)
        self.bar.removeTab(self.views.indexOf(tab))
        self.views.removeWidget(tab)
        blocker.unblock()
        tab.dispose()
        self.show_tab()

    def tabs(self) -> list[WebTab]:
        return [self.views.widget(i) for i in range(self.views.count())]

    def show_tab(self) -> None:
        self.views.setCurrentIndex(self.bar.currentIndex())
        self.show_address()

    def _title(self, tab: WebTab, title: str) -> None:
        index = self.views.indexOf(tab)
        title = clean(title)
        short = title if len(title) <= 28 else title[:27] + "\u2026"
        self.bar.setTabText(index, short.replace("&", "&&"))
        self.bar.setTabToolTip(index, html.escape(title))

    def _go(self) -> None:
        if self.web:
            self.web.load(QUrl.fromUserInput(self.address.text().strip()))

    def show_address(self) -> None:
        self.address.setText(self.web.url().toDisplayString() if self.web else "")
        self.address.setCursorPosition(0)

    def set_place(self, place: str) -> None:
        here = place == "app"
        self.place.setCurrentIndex(self.place.findData(place))
        self.stack.setCurrentIndex(0 if here else 1)
        self.elsewhere.setText(ELSEWHERE.get(place, ""))
        self.visit.setVisible(place == "copy")
        self.strip.setVisible(place != "copy")
        self.tab_row.setVisible(here)
        self.retry.setVisible(place != "copy")
        self.retry.setText("Retry card" if here else "Reopen")
        self.retry.setToolTip(
            "Ask for your smart card or certificate again" if here else "Connect to it again"
        )
        for widget in (self.back, self.reload, self.address):
            widget.setVisible(here)

    def retry_card(self, site: Site) -> None:
        """Open the site's tabs again so that the browser asks for a certificate again."""
        tabs = self.tabs()
        urls = [
            t.url().toString() if t.url().host() in site.hosts and t.title() else site.url
            for t in tabs
        ]
        for popup in self.window().findChildren(QDialog, "popup"):
            delete(popup)
        for tab in tabs:
            tab.drop_page()
        profile = self.profiles.renew(site.name)
        for tab, url in zip(tabs, urls, strict=True):
            tab.open(profile, url)

    def show_report(self, report: dict) -> None:
        for part, (light, state, _) in self.parts.items():
            color, text = LATER.get((part, report[part])) or STATES[report[part]]
            light.set(color)
            state.setText(text)

    def show_picking(self, picking: str) -> None:
        for part, (_, _, pick) in self.parts.items():
            pick.setChecked(part == picking)
            pick.setText("Picking... Esc to cancel" if part == picking else "Pick")
            pick.setEnabled(not picking or part == picking)


class MainWindow(QMainWindow):
    def __init__(self, project: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Wild Harness")
        self.setWindowIcon(app_icon())
        self.saved = QSettings(str(home() / "window.ini"), QSettings.Format.IniFormat)
        self.project: Path | None = None
        self.site: Site | None = None
        self.report: dict = {}
        self._picking = ""
        self._busy = False
        self._away_talk = None  # the conversation when the site is not in this window
        self._copied = ""  # the message the user is to paste into the website

        self.backend = Backend()
        self.editor = EditorPane()
        self.browser = BrowserPane()
        self.assistant = AssistantPanel()
        self._build()
        self._connect()

        if geometry := self.saved.value("geometry"):
            self.restoreGeometry(geometry)
        else:
            self.resize(1360, 820)
        if project is None and (last := self.recent()):
            project = Path(last[0])
        if project and project.is_dir():
            self.open_project(project)
        self._fill_projects()
        self._fill_sites()
        wanted = self.saved.value("site", "duck")
        self.open_site(wanted if wanted in site_names() else "duck")
        self.assistant.ask.setFocus()

    # --- layout -----------------------------------------------------------------------

    def _build(self) -> None:
        self.projects = Combo()
        self.projects.setMinimumWidth(230)
        self.projects.setPlaceholderText("Choose a project folder")
        self.browse = button("Browse...", self.browse_project)
        self.sites = Combo()
        self.sites.setMinimumWidth(170)
        self.add = button("Add website...", self.add_site)
        self.settings = button("Settings", self.open_settings)
        bar = row(
            label("Project", dim=True), self.projects, self.browse, label("  "),
            label("Website", dim=True), self.sites, self.add, None, self.settings,
            margins=(14, 9, 14, 9),
        )  # fmt: skip

        self.tabs = QTabBar(objectName="maintabs")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.addTab("Code editor")
        self.tabs.addTab("Browser")
        # Both panes stay "visible", one covering the other. A browser that is really hidden
        # stops drawing, and many chat sites then stop writing their reply.
        self.panes = QStackedLayout()
        self.panes.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.editor.setObjectName("centre")
        self.editor.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.panes.addWidget(self.editor)
        self.panes.addWidget(self.browser)
        left = QWidget(objectName="centre")
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.tabs)
        column.addLayout(self.panes, 1)
        self.editor.raise_()  # the last one added starts on top

        splitter = QSplitter()
        splitter.setHandleWidth(1)
        splitter.addWidget(left)
        splitter.addWidget(self.assistant)
        splitter.setStretchFactor(0, 1)
        splitter.setCollapsible(0, False)
        splitter.setSizes([1030, 330])

        self.light = Dot()
        self.status = label("Ready")
        self.place = label()
        root = QWidget(objectName="centre")
        whole = QVBoxLayout(root)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        whole.addWidget(panel("bar", bar))
        whole.addWidget(splitter, 1)
        whole.addWidget(
            panel("status", row(self.light, self.status, None, self.place, margins=(14, 5, 14, 5)))
        )
        self.setCentralWidget(root)

    def _connect(self) -> None:
        self.tabs.currentChanged.connect(self._tab)
        self.projects.activated.connect(lambda i: self.switch_project(self.projects.itemData(i)))
        self.sites.activated.connect(lambda i: self.open_site(self.sites.itemText(i)))
        self.editor.changed.connect(self._show_place)
        self.editor.attach.connect(self.assistant.add_part)

        browser, backend, panel_ = self.browser, self.backend, self.assistant
        browser.bar.currentChanged.connect(self._tab_changed)
        browser.plus.clicked.connect(self.new_chat)
        browser.place.activated.connect(self._move_site)
        browser.retry.clicked.connect(self._retry)
        browser.visit.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.site.url)))
        browser.detect.clicked.connect(backend.detect_again)
        browser.outlines.toggled.connect(backend.set_outlines)
        for part, (_, _, pick) in browser.parts.items():
            pick.clicked.connect(lambda _=False, part=part: self._pick(part))

        panel_.send.connect(self.send)
        panel_.stop.connect(backend.stop)
        panel_.switch.connect(self._undo)
        panel_.ask.naming.connect(backend.list_files)
        panel_.new_chat.connect(self.new_chat)
        panel_.read_again.connect(self._read_again)
        panel_.allow.connect(self._allow)
        panel_.always.connect(self._always)
        panel_.decline.connect(self._decline)
        panel_.use_copied.connect(lambda: self._use_copied(True))
        panel_.copy_again.connect(lambda: self._copy(self._copied))

        backend.said.connect(panel_.add_said)
        backend.did.connect(self._did)
        backend.failed.connect(panel_.add_problem)
        backend.changed.connect(panel_.add_changes)
        backend.listed.connect(panel_.ask.set_names)
        backend.unsent.connect(self._unsent)
        backend.hinted.connect(self._say)
        backend.asked.connect(self._asked)
        backend.answered.connect(self._answered)
        backend.send_wanted.connect(self._press_send)
        backend.copied.connect(self._copy)
        backend.copied_wanted.connect(self._want_copied)
        backend.working.connect(self._working)
        backend.surveyed.connect(self._surveyed)
        backend.picking.connect(self._picking_changed)
        backend.site_changed.connect(self._site_found)
        backend.servers.connect(panel_.servers.setText)

        cancel = QShortcut(QKeySequence("Escape"), self)
        cancel.activated.connect(self._escape)

    def _escape(self) -> None:
        if self._picking:
            self.backend.cancel_pick()
        elif self.editor.find_bar.isAncestorOf(QApplication.focusWidget()):
            self.editor.hide_find()

    def _tab(self, index: int) -> None:
        self.panes.setCurrentIndex(index)
        self.editor.bar.menus.setEnabled(index == EDITOR)  # so Alt+F does not reach it
        self._show_place()

    def _say(self, text: str, color: str = "accent") -> None:
        self.status.setText(text)
        self.light.set(color)

    def _show_place(self) -> None:
        editor = self.editor.current()
        if self.tabs.currentIndex() == BROWSER or not editor:
            self.place.setText("")
            return
        cursor = editor.textCursor()
        ending = "CRLF" if editor.newline == "\r\n" else "LF"
        self.place.setText(
            f"Ln {cursor.blockNumber() + 1}, Col {cursor.positionInBlock() + 1}     "
            f"{editor.language.name}     {editor.encoding.upper()}     {ending}"
        )

    # --- project and website ----------------------------------------------------------

    def recent(self) -> list[str]:
        value = self.saved.value("projects") or []
        value = [value] if isinstance(value, str) else value
        return [p for p in value if Path(p).is_dir()]

    def _fill_projects(self) -> None:
        self.projects.clear()
        for path in self.recent():
            self.projects.addItem(path, Path(path))
        self.projects.setCurrentIndex(
            self.projects.findText(str(self.project)) if self.project else -1
        )

    def browse_project(self) -> None:
        start = str(self.project or Path.home())
        if folder := QFileDialog.getExistingDirectory(self, "Choose a project folder", start):
            self.switch_project(Path(folder))

    def switch_project(self, folder: Path) -> None:
        folder = folder.resolve()
        if folder != self.project and self.editor.settle_unsaved("The project is about to change."):
            self.editor.close_all()
            self.open_project(folder)
            if self.site:
                self.open_site(self.site.name)  # the old conversation is about the old project
        self._fill_projects()

    def open_project(self, folder: Path) -> None:
        self.project = folder.resolve()
        text = str(self.project)
        self.saved.setValue("projects", [text, *(p for p in self.recent() if p != text)][:10])
        self.editor.set_project(self.project)
        self.backend.set_project(self.project)
        self._fill_projects()
        self._check()

    def _fill_sites(self) -> None:
        self.sites.clear()
        self.sites.addItems(site_names())

    def open_site(self, name: str) -> None:
        try:
            self.site = load_site(name)
        except SiteError as e:
            self.assistant.add_problem(str(e), False)
            return
        self.saved.setValue("site", name)
        self.sites.setCurrentText(name)
        for tab in self.browser.tabs():
            self._drop_tab(tab)
        if self._away_talk:
            self.assistant.close_conversation(self._away_talk)
            self._away_talk = None
        self.browser.set_place(self.site.open_in)
        if self.site.open_in != "app":
            self._away_talk = self.assistant.open_conversation()
            self.report = {}
            self.backend.set_site(self.site, None)
            self._check()
        else:
            self._add_tab()

    # --- browser tabs: each one is a chat with its own conversation -------------------

    def new_chat(self) -> None:
        if self._busy or not self.site:
            return
        if self.site.open_in != "app":
            self.assistant.close_conversation(self._away_talk)
            self._away_talk = self.assistant.open_conversation()
            self._working(True)
            self.backend.new_window_tab()
        else:
            self._add_tab()

    def _add_tab(self) -> None:
        tab = self.browser.add_tab(self.site.name, self.site.url, self.close_chat)
        tab.conversation = self.assistant.open_conversation()
        self._tab_changed()

    def _tab_changed(self, _index: int = 0) -> None:
        self.browser.show_tab()
        if tab := self.browser.web:
            self.assistant.show_conversation(tab.conversation)
            self.report = {}
            self.backend.set_site(self.site, tab.driver)
            self._check()

    def close_chat(self, tab: WebTab) -> None:
        if self._busy:
            return
        current = tab is self.browser.web
        self._drop_tab(tab)
        if not self.browser.tabs():
            self._add_tab()
        elif current:
            self._tab_changed()

    def _drop_tab(self, tab: WebTab) -> None:
        self.backend.forget(tab.driver)
        self.assistant.close_conversation(tab.conversation)
        self.browser.remove_tab(tab)

    def add_site(self) -> None:
        dialog = AddSite(self)
        if dialog.exec():
            self._fill_sites()
            self.open_site(dialog.site.name)
            self.tabs.setCurrentIndex(BROWSER)

    def open_settings(self) -> None:
        if not self.site:
            return
        dialog = Settings(self, self.site)
        if dialog.exec():
            moved = dialog.site.url != self.site.url
            self.site = dialog.site
            if moved:
                self.open_site(self.site.name)
            else:
                self.backend.update_site(self.site)
            if dialog.mcp_changed:
                self.backend.reload_servers()

    def _move_site(self) -> None:
        place = self.browser.place.currentData()
        if self.site and place != self.site.open_in:
            self.site.open_in = place
            self.site.save()
            self.open_site(self.site.name)

    def _retry(self) -> None:
        if not self.site:
            return
        if self.site.open_in == "app":
            self.browser.retry_card(self.site)
            self._tab_changed()
        else:
            self.open_site(self.site.name)

    def _site_found(self, site: Site) -> None:
        if self.site and site.name == self.site.name:
            self.site = site
            site.save()

    def _surveyed(self, report: dict) -> None:
        if report.get("closed"):
            self.report = {}
        elif not report.get("loading"):
            self.report = report
            self.browser.show_report(report)
        self._check()

    def _check(self) -> None:
        """Say what is still needed before a request can be sent."""
        problem, r = "", self.report
        if not self.project:
            problem = "Choose a project folder first."
        elif not r:
            problem = "Waiting for the website."
        elif not r["on_site"]:
            problem = (
                f"The browser is on {r['host'] or 'an empty page'}. If you are signing in, carry "
                "on there. If this is the chat page, press Pick for the message box."
            )
            if self.site.open_in == "app" and r["host"].endswith("microsoftonline.com"):
                problem += (
                    ' For a work account, set "Open in" on the Browser tab to Separate Edge '
                    "window: this window cannot show that the PC is your company's."
                )
        elif r["input"] != "found":
            problem = (
                "The message box was not found. Sign in on the Browser tab if needed, or press "
                "Pick there and click the box."
            )
        self.assistant.set_problem(problem)
        if not self._busy and not self._picking:
            self._say("Setup needed" if problem else "Ready", "accent" if problem else "ok")

    # --- picking ----------------------------------------------------------------------

    def _pick(self, part: str) -> None:
        if self._picking:
            self.backend.cancel_pick()
        else:
            self.backend.pick(part)

    def _picking_changed(self, part: str) -> None:
        self._picking = part
        self.browser.show_picking(part)
        if part:
            what = {"input": "message box", "send": "send button", "reply": "latest reply"}[part]
            self._say(f"Click the {what} on the page. The click is caught, so nothing is sent")
        else:
            self._check()

    # --- the AI's turn ----------------------------------------------------------------

    def send(self, text: str) -> None:
        if not self.editor.settle_unsaved("The AI works on the files as they are on disk."):
            return
        self.assistant.ask.clear()
        self.assistant.add_you(text)
        self._working(True)  # at once, so the tab cannot be changed before the turn starts
        self.backend.send(text, self.assistant.take_parts())

    def _unsent(self, text: str, parts: list) -> None:
        """Give a request back that did not reach the website."""
        if not self.assistant.ask.toPlainText():
            self.assistant.ask.setPlainText(text)
        for part in parts:
            self.assistant.add_part(part)

    def _read_again(self) -> None:
        if not self._busy:
            self._working(True)
            self.backend.read_again()

    def _working(self, busy: bool) -> None:
        self._busy = busy
        self.assistant.set_busy(busy)
        for widget in (self.projects, self.browse, self.sites, self.add, self.settings,
                       self.browser.place, self.browser.retry, self.browser.tab_row):  # fmt: skip
            widget.setEnabled(not busy)
        self.editor.reload_unchanged()
        if busy:
            self._say("Waiting for the AI")
        else:
            self._check()

    def _did(self, text: str, result: str, ok: bool) -> None:
        self.assistant.add_did(text, result, ok)
        self.editor.reload_unchanged()

    def _asked(self, approval: Approval) -> None:
        summary = ""
        if approval.change:
            view = self.editor.show_diff(*approval.change)
            summary = f"{view.added} added, {view.removed} removed. Shown in the editor."
            self.tabs.setCurrentIndex(EDITOR)
        self.assistant.show_approval(approval, summary)
        self._say("Waiting for your approval")

    def _answered(self) -> None:
        self.editor.close_diff()
        self.assistant.close_approval()
        self._say("Waiting for the AI")

    def _may_replace(self, approval: Approval) -> bool:
        """Check that allowing a change would not lose unsaved work in the editor."""
        editor = self.editor.editor_for(approval.change[0]) if approval.change else None
        if not editor or not editor.dirty:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Wild Harness")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"You have unsaved changes in {editor.path.name}.")
        box.setInformativeText("Allowing this change discards them.")
        discard = box.addButton("Discard mine and allow", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not discard:
            return False
        editor.document().setModified(False)
        return True

    def _allow(self, approval: Approval) -> None:
        if self._may_replace(approval):
            self.backend.answer(approval.id, None)

    def _always(self, approval: Approval) -> None:
        if self._may_replace(approval):
            self.backend.always_allow(approval)

    def _decline(self, approval: Approval, reason: str) -> None:
        text = f"The user declined this and said: {reason}" if reason else "The user declined this."
        self.backend.answer(approval.id, text)

    def _newer(self, change: Change) -> bool:
        """Whether a file has work in it from after this change."""
        editor = self.editor.editor_for(change.path)
        return not change.expected() or bool(editor and editor.dirty)

    def _undo(self, card: ChangesCard, changes: list[Change]) -> None:
        """Undo what the AI did to some files, or do it again."""
        redo, done = changes[0].undone, []
        verb = "Redo" if redo else "Undo"
        try:
            newer = ", ".join(c.name for c in changes if self._newer(c))
            if newer and not self.editor.confirm(
                f"{newer} changed again after this. {verb} anyway and lose what is newer?",
                f"{verb} anyway",
            ):
                return
            # Backwards, so that a folder made for new files is empty when the first one goes.
            for change in changes if redo else reversed(changes):
                change.switch()
                done.append(change)
                self.editor.show_disk(change.path)
        except OSError as e:
            self.editor.warn(str(e))
        card.refresh()
        self.backend.switched([c for c in changes if c in done])

    def _press_send(self, wanted: bool) -> None:
        self.assistant.show_press_send(wanted)
        if wanted:
            self.tabs.setCurrentIndex(BROWSER)
            self._say("Waiting for you to press send on the page")
        else:
            self._say("Waiting for the AI")

    # --- copy and paste ---------------------------------------------------------------

    def _copy(self, text: str) -> None:
        self._copied = text
        QGuiApplication.clipboard().setText(text)

    def _want_copied(self, wanted: bool) -> None:
        self.assistant.show_copied(wanted)
        changed = QGuiApplication.clipboard().dataChanged
        if wanted:
            self._say("Waiting for you to copy the AI's reply")
            changed.connect(self._clipboard_changed)
        else:
            changed.disconnect(self._clipboard_changed)

    def _clipboard_changed(self) -> None:
        # A finished tool call can only be the reply. Anything else waits for the button.
        text = QGuiApplication.clipboard().text()
        if "@@tool" in text and re.search(r"(?m)^\W*@@end", text):
            self._use_copied(False)

    def _use_copied(self, asked: bool) -> None:
        text = QGuiApplication.clipboard().text()
        own, found = ("".join(t.split()) for t in (self._copied, text))
        if found and not (own and own[:200] in found):
            self.backend.use_copied(text)
        elif asked:
            self.assistant.add_problem("Copy the AI's reply on the website first.", False)

    # --- window -----------------------------------------------------------------------

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.editor.reload_unchanged()

    def closeEvent(self, event) -> None:
        if not self.editor.settle_unsaved("Wild Harness is about to close."):
            event.ignore()
            return
        self.saved.setValue("geometry", self.saveGeometry())
        self.saved.sync()
        self.backend.close()
        for tab in self.browser.tabs():
            self.browser.remove_tab(tab)
        self.browser.profiles.dispose()
        event.accept()
