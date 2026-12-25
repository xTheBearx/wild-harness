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
from shiboken6 import delete, isValid

from .driver import BrowserError, Driver, PageBusy, script, unpack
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


class WebPane(QWebEngineView):
    """The built-in browser. Each website keeps its sign-in in its own profile."""

    def __init__(self) -> None:
        super().__init__()
        self._profiles: dict[str, QWebEngineProfile] = {}
        self.site_page: Page | None = None

    def open_site(self, name: str, url: str) -> None:
        self.close_site()
        if name not in self._profiles:
            folder = home() / "web" / name
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            profile = QWebEngineProfile(name)
            profile.setPersistentStoragePath(str(folder))
            profile.setCachePath(str(folder / "cache"))
            self._profiles[name] = profile
        self.site_page = Page(self._profiles[name], self)
        self.setPage(self.site_page)
        self.site_page.load(QUrl(url))

    def close_site(self) -> None:
        if self.site_page:
            old, self.site_page = self.site_page, None
            self.setPage(QWebEnginePage(self))  # deletes the old page, which this view owns
            if isValid(old):
                delete(old)

    def dispose(self) -> None:
        """Pages must be gone before their profiles, or the sign-in may not be saved."""
        self.site_page = None
        delete(self.page())
        for profile in self._profiles.values():
            delete(profile)
        self._profiles.clear()


class EmbeddedDriver(QObject, Driver):
    """Lets the background thread use the built-in browser, which lives in the main thread."""

    _run = Signal(object)

    def __init__(self, pane: WebPane) -> None:
        QObject.__init__(self)
        self.pane = pane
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
            if self.pane.site_page is None:
                reply(BrowserError("The browser is closed."))
                return
            try:
                work(self.pane.site_page, reply)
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

    async def goto(self, url: str) -> None:
        def work(page, reply) -> None:
            page.load(QUrl(url))
            reply(None)

        await self._ask(work)
        await asyncio.sleep(0.5)  # let the old page go before anyone looks for the message box
