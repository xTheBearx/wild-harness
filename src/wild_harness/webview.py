"""The browser inside the window, and the prompts it needs for signing in."""

from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineWebAuthUxRequest,
)  # fmt: skip
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QInputDialog, QLineEdit, QMessageBox, QVBoxLayout
from shiboken6 import delete

from .driver import Driver, PageBusy, TabClosed, script, unpack
from .sites import home

WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value  # apart from the page's own scripts


class Page(QWebEnginePage):
    """A page that can ask for client certificates, security keys and new windows."""

    def __init__(self, profile: QWebEngineProfile, view: QWebEngineView) -> None:
        super().__init__(profile, view)
        self.view = view
        self.selectClientCertificate.connect(self._certificate)
        self.webAuthUxRequested.connect(self._security_key)

    def createWindow(self, _kind) -> QWebEnginePage:
        """Sign-in pages often open a second window; show it as a dialog."""
        dialog = QDialog(self.view.window())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.resize(720, 720)
        view = QWebEngineView(dialog)
        page = Page(self.profile(), view)
        view.setPage(page)
        page.titleChanged.connect(dialog.setWindowTitle)
        page.windowCloseRequested.connect(dialog.close)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        dialog.show()
        return page

    def _certificate(self, selection) -> None:
        certificates = selection.certificates()
        names = [
            f"{i + 1}. {c.subjectDisplayName()}, issued by {c.issuerDisplayName()}, "
            f"until {c.expiryDate().toString('yyyy-MM-dd')}"
            for i, c in enumerate(certificates)
        ]
        host = selection.host().host()
        name, ok = QInputDialog.getItem(
            self.view, "Choose a certificate", f"{host} asks for a certificate:", names, 0, False
        )
        if ok and name:
            selection.select(certificates[names.index(name)])
        else:
            selection.selectNone()

    def _security_key(self, request: QWebEngineWebAuthUxRequest) -> None:
        self._key_box: QMessageBox | None = None
        request.stateChanged.connect(lambda state: self._key_step(request, state))
        self._key_step(request, request.state())

    def _key_step(self, request: QWebEngineWebAuthUxRequest, state) -> None:
        states = QWebEngineWebAuthUxRequest.WebAuthUxState
        site = request.relyingPartyId()
        if self._key_box:
            box, self._key_box = self._key_box, None
            box.done(0)
        if state == states.SelectAccount:
            name, ok = QInputDialog.getItem(
                self.view, "Sign in", f"Account for {site}:", request.userNames(), 0, False
            )
            request.setSelectedAccount(name) if ok else request.cancel()
        elif state == states.CollectPin:
            reasons = QWebEngineWebAuthUxRequest.PinEntryReason
            info = request.pinRequest()
            prompt = {
                reasons.Set: "Choose a PIN for your security key",
                reasons.Change: "Choose a new PIN for your security key",
            }.get(info.reason, "Enter your security key's PIN")
            if info.error != QWebEngineWebAuthUxRequest.PinEntryError.NoError:
                prompt += f"\nThat PIN was not accepted. Attempts left: {info.remainingAttempts}"
            pin, ok = QInputDialog.getText(
                self.view, site, prompt + ":", QLineEdit.EchoMode.Password
            )
            request.setPin(pin) if ok else request.cancel()
        elif state in (states.FinishTokenCollection, states.RequestFailed):
            failed = state == states.RequestFailed
            text = (
                "The security key could not be used. Try again, or use a separate window "
                "(Open in Edge instead)."
                if failed
                else f"Touch your security key to sign in to {site}."
            )
            buttons = QMessageBox.StandardButton
            self._key_box = box = QMessageBox(self.view)
            box.setWindowTitle("Security key")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(text)
            box.setStandardButtons(buttons.Retry | buttons.Cancel if failed else buttons.Cancel)

            def done(result: int) -> None:
                if result == buttons.Retry:
                    request.retry()
                elif result == buttons.Cancel:
                    request.cancel()

            box.finished.connect(done)
            box.open()


class WebTab(QWebEngineView):
    """One tab of the built-in browser, holding one chat."""

    def __init__(self, profile: QWebEngineProfile, url: str) -> None:
        super().__init__()
        self.site_page: Page | None = Page(profile, self)
        self.setPage(self.site_page)
        self.driver = EmbeddedDriver(self)
        self.site_page.load(QUrl(url))

    def dispose(self) -> None:
        page, self.site_page = self.site_page, None
        if page:
            delete(page)
        self.deleteLater()


class Profiles:
    """Each website keeps its sign-in in its own profile, shared by its tabs."""

    def __init__(self) -> None:
        self._open: dict[str, QWebEngineProfile] = {}

    def get(self, name: str) -> QWebEngineProfile:
        if name not in self._open:
            folder = home() / "web" / name
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            profile = QWebEngineProfile(name)
            profile.setPersistentStoragePath(str(folder))
            profile.setCachePath(str(folder / "cache"))
            self._open[name] = profile
        return self._open[name]

    def dispose(self) -> None:
        """Every page must be gone before this, or the sign-in may not be saved."""
        for profile in self._open.values():
            delete(profile)
        self._open.clear()


class EmbeddedDriver(QObject, Driver):
    """Lets the background thread use the built-in browser, which lives in the main thread."""

    _run = Signal(object)

    def __init__(self, tab: WebTab) -> None:
        QObject.__init__(self)
        self.tab = tab
        self._run.connect(lambda work: work(), Qt.ConnectionType.QueuedConnection)
        self._main = threading.get_ident()

    async def _ask(self, work) -> object:
        """Run work(reply) in the main thread and wait for it to call reply(value)."""
        assert threading.get_ident() != self._main
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def reply(value: object) -> None:
            def settle() -> None:
                if not future.done():
                    future.set_result(value)

            try:
                loop.call_soon_threadsafe(settle)
            except RuntimeError:
                pass  # the program is closing

        def guarded() -> None:
            if self.tab.site_page is None:
                reply(TabClosed())
                return
            try:
                work(self.tab.site_page, reply)
            except RuntimeError:  # the page went away
                reply(PageBusy())

        self._run.emit(guarded)
        try:
            value = await asyncio.wait_for(future, 10)
        except TimeoutError:
            raise PageBusy from None  # the page moved on before answering
        if isinstance(value, Exception):
            raise value
        return value

    async def url(self) -> str:
        return await self._ask(lambda page, reply: reply(page.url().toString()))

    async def frames(self) -> list[str]:
        def work(page, reply) -> None:
            reply([f.url().host() for f in page.mainFrame().children() if f.url().host()])

        return await self._ask(work)

    async def call(self, frame: str, function: str, *args) -> object:
        code = script(function, args)

        def work(page, reply) -> None:
            where = page.mainFrame()
            if frame:
                where = next((f for f in where.children() if f.url().host() == frame), None)
                if where is None:
                    reply(PageBusy())
                    return
            where.runJavaScript(code, WORLD, reply)

        return unpack(await self._ask(work))
