"""The browser inside the window, and the prompts it needs for signing in."""

from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QDateTime, QObject, Qt, QUrl, Signal
from PySide6.QtWebEngineCore import (
    QWebEngineLoadingInfo,
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineWebAuthUxRequest,
)  # fmt: skip
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QInputDialog, QLineEdit, QMessageBox, QVBoxLayout
from shiboken6 import delete

from .driver import Driver, PageBusy, TabClosed, script, unpack
from .record import log
from .sites import home

WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value  # apart from the page's own scripts


# What a certificate may be used for, as object ids in their stored form.
LIMITED = bytes.fromhex("0603551d25")  # only for the uses it lists
SIGN_IN = bytes.fromhex("06082b06010505070302"), bytes.fromhex("0604551d2500")  # sites, anything
SMART_CARD = bytes.fromhex("060a2b060104018237140202")  # signing in to Windows


def sign_in_choices(certificates: list) -> list[tuple[str, object]]:
    """The certificates that can sign someone in, best first, each with a line describing it.

    Work badges also hold certificates for signing and encrypting e-mail, under the same name.
    """
    now, choices = QDateTime.currentDateTime(), []
    for c in certificates:
        data = bytes(c.toDer().data())
        card, expired = SMART_CARD in data, c.expiryDate() < now
        usable = card or LIMITED not in data or any(use in data for use in SIGN_IN)
        text = (
            f"{c.subjectDisplayName()}{' (smart card sign-in)' if card else ''}, issued by "
            f"{c.issuerDisplayName()}, {'EXPIRED' if expired else 'valid until'} "
            f"{c.expiryDate().toString('yyyy-MM-dd')}"
        )
        choices.append((not usable, expired, not card, text, c))
    if any(not c[0] for c in choices):
        choices = [c for c in choices if not c[0]]
    choices.sort(key=lambda c: c[:3])
    return [(f"{i}. {c[3]}", c[4]) for i, c in enumerate(choices, 1)]


class Page(QWebEnginePage):
    """A page that can ask for client certificates, security keys and new windows."""

    def __init__(self, profile: QWebEngineProfile, view: QWebEngineView) -> None:
        super().__init__(profile, view)
        self.view = view
        self.selectClientCertificate.connect(self._certificate)
        self.webAuthUxRequested.connect(self._security_key)
        self.loadingChanged.connect(self._loading)
        self.renderProcessTerminated.connect(
            lambda how, code: log.note("load", f"the page's process ended: {how.name}, {code}")
        )

    def javaScriptConsoleMessage(self, level, message: str, line: int, source: str) -> None:
        log.website(f"{level.name.removesuffix('MessageLevel')}: {message}")
        super().javaScriptConsoleMessage(level, message, line, source)

    def _loading(self, info) -> None:
        if info.status() != QWebEngineLoadingInfo.LoadStatus.LoadStartedStatus:
            name = info.status().name.removeprefix("Load").removesuffix("Status").lower()
            code = f", {info.errorCode()} {info.errorString()}".rstrip()
            log.note("load", f"{info.url().host() or 'an empty page'}: {name}{code}")

    def createWindow(self, _kind) -> QWebEnginePage:
        """Sign-in pages often open a second window; show it as a dialog."""
        dialog = QDialog(self.view.window(), objectName="popup")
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
        choices = dict(sign_in_choices(selection.certificates()))
        text = (
            f"{selection.host().host()} asks for your smart card or certificate.\n"
            "Windows may then ask for your PIN, in a window that can open behind this one.\n\n"
            "If you cancel, press Retry card on the browser tab to be asked again."
        )
        name, ok = QInputDialog.getItem(
            self.view, "Sign in with a certificate", text, list(choices), 0, False
        )
        log.note(
            "sign-in", f"{len(choices)} certificates offered, {'one' if ok else 'none'} chosen"
        )
        if ok and name:
            selection.select(choices[name])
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
                'The security key could not be used. Try again, or set "Open in" to Separate '
                "Edge window."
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

    def __init__(self, site_name: str, profile: QWebEngineProfile, url: str) -> None:
        super().__init__()
        self.site_name = site_name
        self.site_page: Page | None = None
        self.driver = EmbeddedDriver(self)
        self.open(profile, url)

    def open(self, profile: QWebEngineProfile, url: str) -> None:
        self.site_page = Page(profile, self)
        self.setPage(self.site_page)
        self.site_page.load(QUrl(url))

    def drop_page(self) -> None:
        page, self.site_page = self.site_page, None
        if page:
            delete(page)

    def dispose(self) -> None:
        self.drop_page()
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

    def renew(self, name: str) -> QWebEngineProfile:
        """Start the site's profile afresh, once all its pages are gone.

        The browser remembers which certificate was chosen, and also that none was: without
        this, someone who cancelled or had no card in is not asked again. Saved sign-ins stay.
        """
        if name in self._open:
            delete(self._open.pop(name))
        return self.get(name)

    def dispose(self) -> None:
        """Every page must be gone before this, or the sign-in may not be saved."""
        for profile in self._open.values():
            delete(profile)
        self._open.clear()


def inner_frames(frame) -> list:
    return [f for child in frame.children() for f in (child, *inner_frames(child))]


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
            reply([f.url().host() for f in inner_frames(page.mainFrame()) if f.url().host()])

        return await self._ask(work)

    async def call(self, frame: str, function: str, *args) -> object:
        code = script(function, args)

        def work(page, reply) -> None:
            where = page.mainFrame()
            if frame:
                where = next((f for f in inner_frames(where) if f.url().host() == frame), None)
                if where is None:
                    reply(PageBusy())
                    return
            where.runJavaScript(code, WORLD, reply)

        return unpack(await self._ask(work))
