"""End-to-end tests: the real window, its real browser and a fake chat site."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from wild_harness import window as window_module
from wild_harness.assistant import ChangesCard
from wild_harness.chat import LABELS
from wild_harness.dialogs import AddSite, Settings
from wild_harness.editor import EditorPane, FileEditor
from wild_harness.hdl import HdlSettings
from wild_harness.protocol import ATTACHED
from wild_harness.sites import Site, load_site
from wild_harness.theme import app_icon, apply
from wild_harness.window import MainWindow

EDIT = """Changing it.
~~~~
@@tool read_file
{"path": "a.vhd"}
@@end
@@tool edit_file
{"path": "a.vhd"}
@@old
  q <= d;
@@new
  q <= "<b>" & d;
@@end
~~~~
"""


def spin(seconds=0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)


def until(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        spin()
    raise AssertionError(f"timed out waiting for {check}")


@pytest.fixture(scope="session")
def app():
    app = QApplication.instance() or QApplication([])
    apply(app)
    return app


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.vhd").write_bytes(b"begin\r\n  q <= d;\r\nend;\r\n")
    return root


@pytest.fixture
def make(app, server, project):
    windows = []

    def build(path="", **settings):
        settings = {"submit": "auto", "min_delay": 0, "stable_seconds": 0.6, "busy": "#stop",
                    "reply_timeout": 8} | settings  # fmt: skip
        Site(name="fake", url=server.url + path, **settings).save()
        w = MainWindow(project)
        w.show()
        w.open_site("fake")
        windows.append(w)
        return w

    yield build
    for w in windows:
        for editor in w.editor.editors():
            editor.document().setModified(False)
        w.close()
        w.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    spin(0.1)


def js(w, code):
    out = []
    # Qt returns numbers and text from a page, but not lists.
    w.browser.web.site_page.runJavaScript(
        f"JSON.stringify(eval({json.dumps(code)}))", 0, out.append
    )
    value = until(lambda: out)[0]
    return json.loads(value) if value else None


def log_text(w):
    from wild_harness.assistant import TextBlock

    return "\n".join(b.toPlainText() for b in w.assistant.findChildren(TextBlock))


def teach(w, server):
    """Send one message by hand, as a user does on a new site, so the reply is found."""
    until(lambda: w.report.get("input") == "found")
    server.replies.append("Hello by hand.")
    js(w, "box.value = 'hi'; document.querySelector('[type=submit]').click()")
    until(lambda: w.report.get("reply") == "found")
    server.received.clear()


def test_only_the_chosen_tab_is_on_top(make):
    w = make()
    spin(0.3)
    middle = w.editor.mapTo(w, w.editor.rect().center())
    for show, pane in ((w.show_code, w.editor), (w.show_chat, w.browser), (w.show_code, w.editor)):
        show()
        assert pane.isAncestorOf(w.childAt(middle)) or w.childAt(middle) is pane


def test_detects_parts_and_completes_a_turn(make, server, project):
    w = make()
    until(lambda: w.report.get("input") == "found")
    assert w.assistant.send_button.isEnabled()  # the message box alone is enough
    teach(w, server)
    site = load_site("fake")
    assert site.input == 'textarea[name="msg"]' and site.reply == '[data-role="assistant"]'
    assert site.send == 'button[aria-label="Send message"]'

    server.replies += [EDIT, "All done."]
    w.editor.open(project / "a.vhd")
    w.show_code()  # replies must keep arriving behind the editor
    w.assistant.ask.setPlainText("Wrap q")
    w.assistant.send_button.click()
    until(lambda: w.assistant.approval)
    assert "Wrap q" in server.received[0] and "@@tool" in server.received[0]
    diff = w.editor.diff
    assert (diff.added, diff.removed) == (1, 1) and diff.names == ["1", "-", "+ 2", "3"]
    assert (project / "a.vhd").read_bytes().count(b"<b>") == 0

    w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w))
    assert (project / "a.vhd").read_bytes() == b'begin\r\n  q <= "<b>" & d;\r\nend;\r\n'
    assert "<b>" in w.editor.current().toPlainText() and w.editor.diff is None
    assert "a.vhd saved" in server.received[1] and "@@tool" not in log_text(w)


def test_parts_are_learned_one_after_the_other(make, server, project):
    w = make("?plain&late")
    until(lambda: w.report.get("input") == "found")
    assert w.report["send"] == w.report["reply"] == "missing"
    server.replies += [EDIT, "Second.\n~~~~\ncode\n~~~~\nend"]
    w.send("Wrap q")
    until(lambda: w.assistant.approval)
    site = load_site("fake")
    assert site.send == "button.round" and site.reply == "div.from-it"
    w.assistant.allow_button.click()
    until(lambda: "Second." in log_text(w))
    assert b"<b>" in (project / "a.vhd").read_bytes()


def test_a_page_that_formats_messages_and_starts_slowly(make, server, project):
    w = make("?plain&rich&formatted", busy="")
    until(lambda: w.report.get("input") == "found")
    server.replies += [EDIT, "All done."]
    w.send("Wrap q")
    until(lambda: w.assistant.approval, 20)
    assert load_site("fake").reply == "div.from-it"
    assert "Processing" not in log_text(w)  # not taken for the reply
    w.resize(1000, 480)
    until(lambda: not w.assistant.allow_button.visibleRegion().isEmpty())  # scrolled into view
    w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w), 20)
    for page_text in ("Processing", "TEXT", "tokens", "\u29c9"):
        assert page_text not in log_text(w)
    assert b"<b>" in (project / "a.vhd").read_bytes()


def test_code_that_is_out_of_view_is_read(make, server, project):
    w = make("?lazy")
    until(lambda: w.report.get("input") == "found")
    server.replies += [EDIT, "All done."]
    w.send("Wrap q")
    until(lambda: w.assistant.approval)
    w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w))
    assert "Fake said" not in log_text(w)
    assert b"<b>" in (project / "a.vhd").read_bytes()


@pytest.mark.parametrize("wrong", ["#nothing", "title"])
def test_a_tool_call_shows_where_replies_are(make, server, project, wrong):
    # The saved place for replies is wrong: it matches a heading, or nothing at all.
    w = make("?plain", reply=wrong)
    until(lambda: w.report.get("input") == "found")
    server.replies += [EDIT, "Use @@tool lines, ending in @@end."]
    w.send("Wrap q")
    until(lambda: w.assistant.approval, 15)
    assert load_site("fake").reply == "div.from-it"
    w.assistant.allow_button.click()
    until(lambda: "Use @@tool lines" in log_text(w) and not w._busy)
    assert b"<b>" in (project / "a.vhd").read_bytes()


SAMPLE = """~~~~
@@tool edit_file
{"path": "example.txt"}
@@old
second line
@@new
another line
@@end
~~~~"""


def test_a_copied_sample_is_not_run(make, server, project):
    w = make()
    until(lambda: w.report.get("input") == "found")
    create = '~~~~\n@@tool write_file\n{"path": "pi.py"}\n@@content\nprint(3.14)\n@@end\n~~~~'
    server.replies += [SAMPLE, create, "Done."]
    w.send("Create pi.py")
    until(lambda: w.assistant.approval)  # only the second reply asks for anything
    assert "sample from the instructions" in server.received[1]
    w.assistant.allow_button.click()
    until(lambda: "Done." in log_text(w))
    assert (project / "pi.py").read_text() == "print(3.14)\n"


def test_own_message_is_not_taken_for_a_reply(make, server):
    w = make("?plain", reply="div.turn")
    until(lambda: w.report.get("input") == "found")
    server.replies.append("")
    w.send("Wrap q")
    until(lambda: not w._busy)
    assert len(server.received) == 1  # the samples in it were not run and answered


CREATE = '~~~~\n@@tool write_file\n{"path": "pi.py"}\n@@content\nprint(3.14)\n@@end\n~~~~'


@pytest.mark.parametrize("page", ["", "?plain"])
@pytest.mark.parametrize("wrong", ["body", "div.turn", ".from-me"])
def test_a_place_with_own_messages_is_put_right(make, server, project, page, wrong):
    # The saved place for replies also holds the user's messages, whose samples must not be run.
    w = make(page, reply=wrong, busy="")
    until(lambda: w.report.get("input") == "found")
    server.replies += ["What should it be called?", CREATE, "All done."]
    w.send("Create a file that prints pi")
    until(lambda: "be called?" in log_text(w) and not w._busy, 20)
    if wrong != "div.turn":  # there the newest one is the reply, once the AI has begun
        assert load_site("fake").reply in ('[data-role="assistant"]', "div.from-it")
    w.send("pi.py")
    until(lambda: w.assistant.approval)
    assert w.assistant.approval.title == "Create pi.py?"
    w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w) and not w._busy)
    assert len(server.received) == 3 and "sample from" not in "".join(server.received)
    assert "coding assistant inside" not in log_text(w)


def test_latest_reply_after_a_restart_is_not_my_message(make, server, project):
    w = make(reply=".from-me")
    until(lambda: w.report.get("input") == "found")
    server.replies.append(CREATE)
    w.send("Create a file that prints pi")
    until(lambda: w.assistant.approval)
    w.backend.stop()
    until(lambda: not w._busy)
    chat = w.backend.chat  # as it is after a restart: it does not know what was sent
    chat._sent, chat._message, chat.site.reply = [], "", ".from-me"
    server.replies.append("All done.")
    w.backend.read_again()
    until(lambda: w.assistant.approval)
    assert w.assistant.approval.title == "Create pi.py?"
    assert "coding assistant inside" not in log_text(w)


@pytest.mark.parametrize("page", ["?pauses", "?pauses&plain", "?pauses&stuck"])
def test_a_pause_is_not_the_end_while_the_page_says_so(make, server, page):
    w = make(page, busy="", stable_seconds=0.4)
    until(lambda: w.report.get("input") == "found")
    server.replies += ["The first half is here. The second half came later.", "A second reply."]
    w.send("Tell me")
    until(lambda: "first half" in log_text(w) and not w._busy, 20)
    assert "came later." in log_text(w)
    if "stuck" in page:  # the sign was left on, so it is no longer waited for
        w.send("More")
        until(lambda: "A sec" in log_text(w), 7)


def test_picking_my_own_message_is_refused(make, server):
    w = make("?plain", reply=".from-it")
    until(lambda: w.report.get("input") == "found")
    server.replies.append("First.")
    w.send("Say something")
    until(lambda: "First." in log_text(w) and not w._busy)
    picks = iter([("", "clicked"), ("", "div.from-me")])

    async def click(kind):
        return next(picks)

    w.backend.chat._click = click
    w.browser.parts["reply"][2].click()
    until(lambda: "also holds your own message" in log_text(w))
    assert load_site("fake").reply == ".from-it"


def names(w):
    return [w.tabs.tabText(i) for i in range(w.tabs.count())]


def test_new_chat_opens_a_tab_with_its_own_conversation(make, server):
    w = make()
    teach(w, server)
    server.replies += ["Answer one.", "Answer two.", "Answer three."]
    w.send("first")
    until(lambda: "Answer one." in log_text(w) and not w._busy)
    first = w.browser.web
    w.assistant.reset.click()
    second = w.browser.web
    assert second is not first and w.browser.pages() == [first, second]
    assert w.tabs.page() in w.editor.pages()  # the code stays in front
    assert w.assistant.conversations.currentWidget() is second.conversation
    until(lambda: w.report.get("input") == "found")
    w.show_chat()
    assert w.tabs.page() is second
    w.send("second")
    index = w.tabs.pages().index
    assert not w.tabs.isTabEnabled(index(first))  # no switching while the AI is at work
    assert w.tabs.isTabEnabled(index(second)) and w.tabs.isTabEnabled(0)
    until(lambda: "Answer two." in log_text(w) and not w._busy)
    assert "@@tool" in server.received[1]  # a new chat gets the instructions again

    w.tabs.choose(first)
    assert w.browser.web is first
    assert w.assistant.conversations.currentWidget() is first.conversation
    until(lambda: w.report.get("input") == "found")
    w.send("third")
    until(lambda: "Answer three." in log_text(w) and not w._busy)
    assert server.received[2] == "third"

    w.tabs.closer(first).click()
    assert w.browser.pages() == [second] and w.browser.web is second is w.tabs.page()
    w.tabs.closer(second).click()
    third = w.tabs.page()
    assert w.browser.pages() == [third] and third is not second  # never without a chat
    until(lambda: w.report.get("input") == "found")
    assert "closed" not in log_text(w)


def test_each_browser_tab_has_its_own_website(make, server):
    w = make()
    teach(w, server)
    Site(name="other", url=server.url, submit="auto", min_delay=0, stable_seconds=0.6,
         reply='[data-role="assistant"]').save()  # fmt: skip
    w._list_kinds()
    assert [a.text() for a in w.kinds.actions() if a.text()] == [
        "Code window", "Browser window: duck", "Browser window: fake", "Browser window: other",
        "Debug log",
    ]  # fmt: skip
    first = w.browser.web
    next(a for a in w.kinds.actions() if a.text().endswith("other")).trigger()
    second = w.tabs.page()
    assert w.browser.pages() == [first, second] and w.browser.sites.currentText() == "other"
    assert w.site.name == w.assistant.website.text() == "other"
    until(lambda: w.report.get("input") == "found")
    server.replies += ["From the other one.", "From the first one."]
    w.send("one")
    until(lambda: "From the other one." in log_text(w) and not w._busy)
    w.tabs.choose(first)
    assert w.browser.sites.currentText() == "fake" == w.site.name
    until(lambda: w.report.get("input") == "found")
    w.send("two")
    until(lambda: "From the first one." in log_text(w) and not w._busy)
    assert w.assistant.conversations.currentWidget() is first.conversation

    w.browser.sites.setCurrentIndex(w.browser.sites.findText("other"))
    w.browser.sites.activated.emit(w.browser.sites.currentIndex())
    third = w.tabs.page()
    w.report = {}
    w.backend.surveyed.emit(first.driver, {"input": "found"})  # late news of the old chat
    assert not w.report
    assert w.browser.pages() == [third, second] and third.site_name == "other"
    assert third.conversation is not second.conversation


def test_code_windows_are_named_after_their_file(make, project):
    (project / "b & c.vhd").write_text("x\n")
    w = make()
    pane, chat = w.editor, w.tabs.page
    w.show_code()
    blank = w.tabs.page()
    assert names(w)[0] == "Code" and not w.tabs.closer(blank).isVisibleTo(w.tabs)
    pane.open(project / "a.vhd")
    assert names(w)[0] == "a.vhd" and len(pane.pages()) == 1  # in the empty window
    pane.open(project / "b & c.vhd")
    assert names(w)[:2] == ["a.vhd", "b && c.vhd"]
    pane.open(project / "a.vhd")
    assert w.tabs.page() is pane.current() and pane.current().path.name == "a.vhd"
    pane.current().insertPlainText("x")
    assert names(w)[0] == "a.vhd *"
    pane.current().undo()
    w._list_kinds()
    w.kinds.actions()[0].trigger()
    assert names(w)[:3] == ["a.vhd", "b && c.vhd", "Code"] and w.tabs.page() is pane.pages()[2]
    assert not pane.view() and pane.can_close()
    pane.close_page()
    w.show_chat()
    assert chat() in w.browser.pages()
    pane.show_diff(project / "a.vhd", "a\n", "b\n")
    assert names(w)[:3] == ["a.vhd", "a.vhd (proposed)", "b && c.vhd"]
    assert w.tabs.page() is pane.diff and not w.tabs.closer(pane.diff)
    pane.close_diff()
    assert w.tabs.page().path.name == "a.vhd"
    for _ in range(2):
        pane.close_page()
    assert names(w)[0] == "Code" and w.tabs.page() is pane.pages()[0] and not pane.can_close()


def test_changing_the_project_starts_every_chat_afresh(make, server, tmp_path):
    w = make()
    Site(name="other", url=server.url).save()
    w.add_browser("other")
    w.add_browser("fake")
    old = w.browser.pages()
    w.editor.open(w.project / "a.vhd")
    (new := tmp_path / "next").mkdir()
    w.switch_project(new)
    now = w.browser.pages()
    assert sorted(p.site_name for p in now) == ["fake", "other"] and not set(now) & set(old)
    assert w._chat.site_name == "fake" and w._chat in now and not w.editor.editors()
    assert w.editor.projects.currentText() == str(new.resolve())
    until(lambda: w.report.get("input") == "found" and w.backend.agent.project == new.resolve())


def test_broken_website_file_does_not_stop_the_window(app, project, make):
    from wild_harness.sites import home

    w = make()
    file = home() / "sites" / "fake.toml"
    file.write_text("url = ")
    chat = w._chat
    w.open_site("fake")
    assert w._chat is chat and "fake.toml" in log_text(w)
    w.saved.sync()
    again = MainWindow(project)
    try:
        assert again.site.name == "duck" and "fake.toml" in log_text(again)
    finally:
        again.close()


def test_debug_log_tells_what_happened_without_the_words(make, server, project):
    from wild_harness.record import log

    log.clear()
    (project / "a.vhd").write_text("  q <= d;\n")
    w = make()
    teach(w, server)
    log.clear()
    server.replies += [EDIT, "All done, the secret word is swordfish."]
    js(
        w,
        "console.warn('page says hello', 'https://x.example/a?k=1', 'abcdefghij0123456789klmn')",
    )
    w.send("Please hide the marmalade")
    until(lambda: w.assistant.approval)
    w.assistant.allow.emit(w.assistant.approval)
    until(lambda: "swordfish" in log_text(w) and not w._busy)
    w.show_debug()
    w.show_debug()
    assert names(w).count("Debug log") == 1 and w.tabs.page() is w.debug
    assert w.panes.currentWidget() is w.debug and not w.editor.bar.menus.isEnabled()
    w.debug.describe_page.emit()
    until(lambda: "asked for by the user" in w.debug.view.toPlainText())
    text = w.debug.view.toPlainText()
    for part in ("Wild Harness 0.", "Website fake", "entered by value", "as it should", "read_file",
                 "edit_file: ", "approval asked", "approval allowed", "turn     over", "Last reply",
                 "Message box, in ", "Warning: page says hello https://x.example/..."):  # fmt: skip
        assert part in text, part
    for secret in ("marmalade", "swordfish", "q <= ", str(project), str(Path.home())):
        assert secret not in text, secret
    w.debug.words.setChecked(True)
    text = w.debug.view.toPlainText()
    assert "marmalade" in text and "swordfish" in text and str(project) not in text.split("| ")[0]
    w.debug.words.setChecked(False)
    w.debug.copy.click()
    copied = QApplication.clipboard().text()
    assert "entered by value" in copied and "marmalade" not in copied
    w.tabs.closer(w.debug).click()
    assert w.debug not in w.tabs.pages() and w.tabs.page() in w.editor.pages()


def test_debug_log_describes_the_page_after_a_problem(make, server):
    from wild_harness.record import log

    w = make(reply_timeout=1)
    teach(w, server)
    log.clear()
    js(w, "f.onsubmit = () => false")
    w.send("anyone there")
    until(lambda: "No reply arrived" in log_text(w))
    until(lambda: "after the problem" in log.text())
    text = log.text()
    assert "error    No reply arrived." in text and "Message box, in " in text
    assert "anyone there" not in text and "anyone there" in log.text(private=True)


LONG = "\n".join(f"  x({n}) <= '1';" if n % 5 else "" for n in range(1, 120))
WRITE_LONG = f'~~~~\n@@tool write_file\n{{"path": "long.vhd"}}\n@@content\n{LONG}\n@@end\n~~~~\n'


@pytest.mark.parametrize("mode", ["editor", "panel", "panel&editor"])
def test_code_in_an_editor_or_a_panel_is_read_in_full(make, server, project, mode):
    w = make("?" + mode)
    teach(w, server)
    server.replies += ["Here is the file.\n" + WRITE_LONG + "Tell me what you think.", "Done."]
    w.send("write it")
    until(lambda: w.assistant.approval)
    w.assistant.allow.emit(w.assistant.approval)
    until(lambda: "Done." in log_text(w) and not w._busy)
    assert (project / "long.vhd").read_text() == LONG + "\n"
    assert w.site.reply == '[data-role="assistant"]' and "Here is the file." in log_text(w)
    assert js(w, "document.querySelector('.cm-scroller')?.scrollTop ?? 0") == 0


def test_answer_in_a_panel_without_a_call_is_asked_for_again(make, server):
    w = make("?panel")
    teach(w, server)
    code = (
        "I wrote it for you.\n~~~~\nentity counter is\n  port (clk : in std_logic);\nend;\n~~~~\n"
    )
    server.replies += [code, "It was only an example."]
    w.send("write a counter")
    until(lambda: "only an example" in log_text(w) and not w._busy)
    assert "side panel" in server.received[-1] and "side panel" in log_text(w)
    server.replies += [code.replace("clk", "clock"), code.replace("clk", "ck")]
    w.send("write it again")
    until(lambda: "keeps writing in a side panel" in log_text(w))
    server.replies.append("Four.")  # the panel is still there, but it is old
    until(lambda: not w._busy)
    w.send("what is two plus two")
    until(lambda: "Four." in log_text(w) and not w._busy)
    assert "side panel" not in server.received[-1]


def halves(text):
    return text[: len(text) // 2] + "~~MORE~~" + text[len(text) // 2 :]


def test_the_rest_of_a_cut_off_answer_is_fetched(make, server, project):
    w = make("?more=same")
    teach(w, server)
    server.replies += [
        "Here it is.\n" + halves(WRITE_LONG),
        "One, two~~MORE~~, three~~MORE~~, four.",
    ]
    w.send("write it")
    until(lambda: w.assistant.approval, 20)
    w.assistant.allow.emit(w.assistant.approval)
    until(lambda: "One, two, three, four." in log_text(w) and not w._busy, 20)
    assert (project / "long.vhd").read_text() == LONG + "\n" and js(w, "window.pressed") == 3
    assert not w.assistant._send_card


def test_a_cut_off_answer_that_goes_on_in_a_new_reply(make, server, project):
    w = make("?more=new")
    teach(w, server)
    server.replies += ["It counts up.~~MORE~~It never stops.", halves(WRITE_LONG), "Sorry."]
    w.send("what does it do")
    until(lambda: "It never stops." in log_text(w) and not w._busy)
    assert "It counts up.\nIt never stops." in log_text(w)
    w.send("write it")  # the halves of a call are never put together, as spaces may be lost
    until(lambda: "Sorry." in log_text(w) and not w._busy)
    assert "smaller parts" in server.received[-1] and not (project / "long.vhd").exists()


@pytest.mark.parametrize("settings", [{"submit": "manual"}, {}])
def test_the_user_presses_continue_where_the_harness_may_not(make, server, settings):
    w = make("?more=same&label=Continue", **settings)  # a bare word could mean anything
    teach(w, server)
    server.replies += ["First part,~~MORE~~ second part."]

    def ask(text):
        w.send(text)
        if settings:
            until(lambda: w.assistant._send_card)
            js(w, "document.querySelector('[type=submit]').click()")
        until(lambda: "cut off" in w.assistant._send_card.findChildren(QLabel)[0].text()
              if w.assistant._send_card else False)  # fmt: skip

    ask("go")
    spin(1)
    assert js(w, "window.pressed ?? 0") == 0 and w.tabs.page() is w.browser.web
    js(
        w,
        "[...document.querySelectorAll('button')].find((b) => b.innerText === 'Continue').click()",
    )
    until(lambda: "First part, second part." in log_text(w) and not w._busy)
    assert not w.assistant._send_card
    server.replies += ["Half an~~MORE~~ answer."]
    ask("more")
    w.assistant.stop_button.click()
    until(lambda: "Stopped." in log_text(w) and not w._busy)
    w.assistant.read_again.emit()  # as it is
    until(lambda: "Half an" in log_text(w) and not w._busy)


def test_other_buttons_that_say_continue_are_left_alone(make, server):
    w = make("?more=same&label=Continue with Google")
    teach(w, server)
    server.replies += ["The whole answer.~~MORE~~ Never this."]
    w.send("go")
    until(lambda: "The whole answer." in log_text(w) and not w._busy)
    assert js(w, "window.pressed ?? 0") == 0 and "Never this" not in log_text(w)


def test_launch_message_and_icon(app):
    done = subprocess.run(
        [sys.executable, "-c", "import wild_harness.app as a, sys; "
         "sys.modules['PySide6.QtWidgets'] = None; a.main()"],
        capture_output=True, text=True, timeout=20,
    )  # fmt: skip
    assert done.stdout == "Launching Wild Harness...\n"  # printed before Qt starts loading
    assert not app_icon().pixmap(32, 32).toImage().allGray()


def test_decline_with_a_reason_and_command_approval(make, server, project):
    w = make()
    teach(w, server)
    server.replies += ["~~~~\n@@tool run_command\n@@command\necho hi > out.txt\n@@end\n~~~~", "Ok."]
    w.send("Run it")
    until(lambda: w.assistant.approval)
    assert w.assistant.approval.detail == "echo hi > out.txt" and w.editor.diff is None
    w.assistant.ask.setPlainText("use make instead")
    QTest.keyClick(w.assistant.ask, Qt.Key.Key_Return)
    until(lambda: "Ok." in log_text(w))
    assert "use make instead" in server.received[1] and not (project / "out.txt").exists()


def test_manual_send_and_stop(make, server):
    w = make(submit="manual")
    teach(w, server)
    server.replies += ["Fine.", "late", "Next one."]
    w.send("hello")
    until(lambda: w.assistant._send_card)
    spin(1)
    assert server.received == [] and w.tabs.page() is w.browser.web
    js(w, "document.querySelector('[type=submit]').click()")
    until(lambda: "Fine." in log_text(w) and not w._busy)
    assert w.assistant._send_card is None

    server.delay = 2
    w.send("slow")
    until(lambda: w.assistant._send_card)
    js(w, "document.querySelector('[type=submit]').click()")
    spin(0.8)
    w.assistant.stop_button.click()
    until(lambda: "Stopped." in log_text(w) and not w._busy)
    server.delay = 0
    w.send("again")  # must wait for "late" and not mistake it for the answer
    until(lambda: w.assistant._send_card)
    js(w, "document.querySelector('[type=submit]').click()")
    until(lambda: "Next one." in log_text(w))
    assert "late" not in log_text(w)


def test_pick_by_clicking(make, server):
    w = make("?plain")
    until(lambda: w.report.get("input") == "found")
    server.replies += ["one", "two\n~~~~\ncode\n~~~~\nlast"]
    for _ in range(2):
        js(w, "box.value = 'hi'; document.querySelector('[type=submit]').click()")
        spin(0.8)
    assert w.report["reply"] == "missing"
    w.show_chat()

    def click(selector):
        x, y = js(w, f"(r => [r.x + 8, r.y + 6])([...document.querySelectorAll('{selector}')]"
                     ".at(-1).getBoundingClientRect())")  # fmt: skip
        target = w.browser.web.focusProxy()
        QTest.mouseMove(target, QPoint(int(x), int(y)))
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(int(x), int(y)))

    w.browser.parts["reply"][2].click()
    until(lambda: w._picking == "reply")
    spin(0.5)
    click(".from-it pre")
    until(lambda: "your own" in w.status.text())
    spin(0.5)
    click(".from-me .body")
    until(lambda: not w._picking)
    assert load_site("fake").reply == "div.from-it"

    w.browser.parts["send"][2].click()
    until(lambda: w._picking == "send")
    spin(0.5)
    before = len(server.received)
    click("[type=submit]")
    until(lambda: not w._picking)
    assert len(server.received) == before  # the click was caught

    w.browser.parts["input"][2].click()
    until(lambda: w._picking == "input")
    w.browser.parts["input"][2].click()  # pressing Pick again cancels
    until(lambda: not w._picking)


def test_rich_text_box_and_iframe(make, server):
    w = make("?rich", input="#box", reply='[data-role="assistant"]')
    until(lambda: w.report.get("input") == "found")
    server.replies += ["Rich reply."]
    w.send("line one\n\n  line two")
    until(lambda: "Rich reply." in log_text(w) and not w._busy)
    assert "  line two" in server.received[0]

    Site(name="framed", url=server.url + "framed", submit="auto", min_delay=0, stable_seconds=0.6,
         reply='[data-role="assistant"]').save()  # fmt: skip
    w.open_site("framed")
    until(lambda: w.report.get("input") == "found")
    assert load_site("framed").frame == "localhost"

    Site(name="nested", url=server.url + "nested", submit="auto").save()  # a frame in a frame
    w.open_site("nested")
    until(lambda: w.report.get("input") == "found")
    assert load_site("nested").frame == "localhost"


def test_never_types_on_sign_in_pages_or_other_hosts(make, server):
    w = make("login")
    spin(2.5)
    assert w.report["input"] == "missing" and load_site("fake").input == ""
    w.browser.address.setText(server.url.replace("127.0.0.1", "localhost"))
    w.browser.address.returnPressed.emit()
    until(lambda: not w.report.get("on_site"))
    assert "localhost" in w.assistant.notice.text() and not w.assistant.send_button.isEnabled()


def test_limits_and_missing_replies_are_reported(make, server):
    w = make(blocked="#limit", reply_timeout=1)
    teach(w, server)
    js(w, "box.addEventListener('input', () => box.value = box.value.slice(0, 5))")
    w.send("longer than five")
    until(lambda: "whole message" in log_text(w) and not w._busy)
    w.open_site("fake")
    until(lambda: w.report.get("input") == "found" and w.assistant.send_button.isEnabled())
    js(w, "f.onsubmit = () => { log.innerHTML = '<p id=limit>Limit reached</p>'; return false }")
    w.send("hey")
    until(lambda: "usage limit" in log_text(w))


@pytest.mark.skipif(
    not Path(os.environ.get("WILD_HARNESS_BROWSER") or "/opt/pw-browsers/chromium").is_file(),
    reason="set WILD_HARNESS_BROWSER to Edge, Chrome or Chromium",
)
def test_separate_browser_window(make, server):
    path = os.environ.get("WILD_HARNESS_BROWSER") or "/opt/pw-browsers/chromium"
    w = make(open_in="edge", browser=path, browser_args=["--headless=new", "--no-sandbox"],
             reply='[data-role="assistant"]')  # fmt: skip
    until(lambda: w.report.get("input") == "found", 30)
    server.replies += ["From the other window."]
    w.send("hello")
    until(lambda: "From the other window." in log_text(w) and not w._busy)
    server.replies += ["In a new tab."]
    w.new_chat()
    until(lambda: not w._busy and w.report.get("input") == "found", 20)
    assert len(w.backend.chat.driver._browser.contexts[0].pages) == 2
    w.send("again")
    until(lambda: "In a new tab." in log_text(w))
    assert len(server.received) == 2
    process = w.backend.chat.driver._process
    process.terminate()
    until(lambda: "closed" in log_text(w))


def test_new_chat_never_uses_the_old_tab_while_loading(make, server):
    path = os.environ.get("WILD_HARNESS_BROWSER") or "/opt/pw-browsers/chromium"
    server.go_on.set()
    w = make("slow", open_in="edge", browser=path, browser_args=["--headless=new", "--no-sandbox"],
             reply='[data-role="assistant"]')  # fmt: skip
    until(lambda: w.report.get("input") == "found", 30)
    server.go_on.clear()
    w.new_chat()
    until(lambda: len(w.backend.chat.driver._browser.contexts[0].pages) == 2)
    spin(2)
    assert w.report.get("input") != "found"  # the old tab has a message box, the new one not yet
    server.go_on.set()
    until(lambda: w.report.get("input") == "found", 20)
    server.replies.append("In the new tab.")
    w.send("again")
    until(lambda: "In the new tab." in log_text(w))


def test_separate_window_waits_for_sign_in(make, server):
    """The browser takes no connection while a page waits for a card or PIN."""
    path = os.environ.get("WILD_HARNESS_BROWSER") or "/opt/pw-browsers/chromium"
    w = make("slow", open_in="edge", browser=path, browser_args=["--headless=new", "--no-sandbox"])
    until(lambda: w.backend.chat, 10)  # connected, although the site has not answered yet
    assert w.report.get("input") != "found"
    server.go_on.set()
    until(lambda: w.report.get("input") == "found", 20)
    assert not w.assistant._problem


def test_smart_card_is_asked_for_again(app, project, card_site, monkeypatch):
    from PySide6.QtNetwork import QSsl, QSslCertificate, QSslKey

    from wild_harness import webview

    get, asked, answers = webview.Profiles.get, [], [False, True]

    def with_card(self, name):
        new = name not in self._open
        profile = get(self, name)
        for pem, key in card_site.badge if new else ():
            rsa = QSslKey(key.read_bytes(), QSsl.KeyAlgorithm.Rsa)
            profile.clientCertificateStore().add(QSslCertificate.fromPath(str(pem))[0], rsa)
        return profile

    def choose(_parent, _title, _text, names, *_):
        asked.append(names)
        return names[0], answers.pop(0)

    monkeypatch.setattr(webview.Profiles, "get", with_card)
    monkeypatch.setattr(webview.QInputDialog, "getItem", choose)
    Site(name="work", url=card_site.url).save()
    w = MainWindow(project)
    w.show()
    w.open_site("work")
    try:
        until(lambda: asked and js(w, "document.body.innerText") == "No certificate")
        # Only the certificate meant for signing in is offered, not the e-mail one.
        assert len(asked[0]) == 1 and "DOE.JANE (smart card sign-in)" in asked[0][0]
        talk = w.browser.web.conversation
        w.browser.retry.click()
        until(lambda: w.report.get("input") == "found")
        assert len(asked) == 2 and w.browser.web.conversation is talk
    finally:
        w.close()
        w.deleteLater()


def test_copy_and_paste(make, server, project):
    w = make(open_in="copy")
    clipboard = QApplication.clipboard()
    until(lambda: w.report.get("input") == "found")
    w.send("Change a.vhd")
    until(lambda: w.assistant._copy_card)
    assert "Change a.vhd" in clipboard.text()
    w.assistant.use_button.click()  # nothing new was copied yet
    assert "Copy the AI's reply" in log_text(w) and w._busy
    clipboard.setText(EDIT)  # a reply with a tool call is taken without a click
    until(lambda: w.assistant.approval)
    w.assistant.allow_button.click()
    until(lambda: "Result 2, edit_file" in clipboard.text())
    assert b'"<b>" & d' in (project / "a.vhd").read_bytes()
    clipboard.setText("All done.")
    spin(0.3)
    assert w._busy
    w.assistant.use_button.click()
    until(lambda: not w._busy)
    assert "All done." in log_text(w) and "~~~~" not in log_text(w)
    assert server.received == []


def test_open_in_is_remembered(make):
    w = make(open_in="copy")
    w.browser.place.setCurrentIndex(w.browser.place.findData("app"))
    w._move_site()
    assert load_site("fake").open_in == "app" and w.browser.web
    until(lambda: w.report.get("input") == "found")


# --- editor -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data", [b"a\r\nb\r\n", b"a\nb", b"caf\xe9\n", "é\u00a0x\t\n".encode(), b""]
)
def test_saving_keeps_bytes(app, tmp_path, data):
    path = tmp_path / "x.vhd"
    path.write_bytes(data)
    editor = FileEditor(path)
    editor.save()
    assert path.read_bytes() == data


def test_typing_indents_and_comments(app, tmp_path):
    path = tmp_path / "x.vhd"
    path.write_text("  a <= b;\nc;\n")
    editor = FileEditor(path)
    editor.moveCursor(editor.textCursor().MoveOperation.EndOfLine)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.keyClicks(editor, "x")
    assert editor.toPlainText().split("\n")[1] == "  x"
    editor.selectAll()
    editor.toggle_comment()
    assert editor.toPlainText() == "  -- a <= b;\n  -- x\n-- c;\n"
    editor.selectAll()
    editor.toggle_comment()
    assert editor.toPlainText() == "  a <= b;\n  x\nc;\n"


def test_tabs_unsaved_marks_and_find(app, project):
    pane = EditorPane()
    pane.set_project(project)
    pane.open(project / "a.vhd")
    pane.open(project / "a.vhd")
    editor = pane.current()
    assert pane.tabs.count() == 1
    editor.insertPlainText("x")
    assert pane.tabs.tabText(0) == "a.vhd *"
    (project / "a.vhd").write_bytes(b"changed outside")
    pane.reload_unchanged()
    assert editor.toPlainText().startswith("xbegin")  # unsaved work is kept
    editor.document().setModified(False)
    pane.reload_unchanged()
    assert editor.toPlainText() == "changed outside"
    pane.find_box.setText("OUT")
    pane.find()
    assert editor.textCursor().selectedText() == "out"


def test_menus_do_what_they_say(app, project, monkeypatch):
    pane = EditorPane()
    actions = pane.bar.actions_
    assert not actions["new"].isEnabled() and not actions["find"].isEnabled()
    pane.set_project(project)
    pane.open(project / "a.vhd")
    pane.show()
    editor = pane.current()
    text = lambda: editor.toPlainText()  # noqa: E731
    enabled = lambda: {n for n, a in actions.items() if a.isEnabled()}  # noqa: E731
    assert not enabled() & {"save", "save_all", "undo", "redo", "cut", "copy"}
    editor.go_to(2)
    actions["indent"].trigger()
    assert text() == "begin\n    q <= d;\nend;\n" and enabled() >= {"save", "save_all", "undo"}
    actions["unindent"].trigger()
    actions["comment"].trigger()
    assert text() == "begin\n  -- q <= d;\nend;\n"
    actions["undo"].trigger()
    assert text() == "begin\n  q <= d;\nend;\n" and "redo" in enabled()
    actions["redo"].trigger()
    actions["comment"].trigger()
    editor.selectAll()
    assert enabled() >= {"cut", "copy"}
    actions["copy"].trigger()
    actions["cut"].trigger()
    assert text() == ""
    actions["paste"].trigger()
    assert text() == "begin\n  q <= d;\nend;\n"
    actions["save"].trigger()
    assert (project / "a.vhd").read_bytes() == b"begin\r\n  q <= d;\r\nend;\r\n"
    assert "save" not in enabled()
    actions["wrap"].trigger()
    assert editor.lineWrapMode() == editor.LineWrapMode.WidgetWidth and pane.bar.right_click_menu()
    monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getInt", lambda *a: (3, True))
    actions["goto"].trigger()
    assert editor.textCursor().blockNumber() == 2
    pane.show_diff(project / "a.vhd", "a\n", "b\n")
    assert "find" in enabled() and not enabled() & {"undo", "paste", "indent", "replace", "close"}
    pane.close()


def test_whole_lines_can_be_moved_copied_and_deleted(app, tmp_path):
    path = tmp_path / "x.vhd"
    path.write_text("a\nb\U0001f600\nc")
    editor = FileEditor(path)
    editor.go_to(2)
    editor.moveCursor(editor.textCursor().MoveOperation.EndOfLine)
    spot = lambda: (editor.textCursor().blockNumber(), editor.textCursor().atBlockEnd())  # noqa: E731
    steps = (
        (editor.move_lines_up, "b\U0001f600\na\nc", 0),
        (editor.move_lines_up, "b\U0001f600\na\nc", 0),
        (editor.duplicate_lines, "b\U0001f600\nb\U0001f600\na\nc", 1),
        (editor.move_lines_down, "b\U0001f600\na\nb\U0001f600\nc", 2),
        (editor.move_lines_down, "b\U0001f600\na\nc\nb\U0001f600", 3),
        (editor.move_lines_down, "b\U0001f600\na\nc\nb\U0001f600", 3),
    )
    for act, text, line in steps:
        act()
        assert editor.toPlainText() == text and spot() == (line, True)
    editor.delete_lines()
    assert editor.toPlainText() == "b\U0001f600\na\nc"
    editor.go_to(1)
    editor.delete_lines()
    assert editor.toPlainText() == "a\nc"
    editor.selectAll()
    editor.delete_lines()
    assert editor.toPlainText() == ""
    editor.undo()
    assert editor.toPlainText() == "a\nc"


def test_find_and_replace(app, project):
    pane = EditorPane()
    pane.set_project(project)
    (project / "b.vhd").write_text("clk_en <= clk and CLK;\n-- clk\n")
    pane.open(project / "b.vhd")
    editor = pane.current()
    pane.find_box.setText("clk")
    pane.find()
    assert pane.found.text() == "1 of 4"
    pane.whole_words.setChecked(True)
    pane.find()
    assert pane.found.text() == "1 of 3" and editor.textCursor().selectionStart() == 10
    pane.find_back()
    assert pane.found.text() == "3 of 3"
    pane.replace_box.setText(r"\1clock")
    pane.find()
    pane.replace()
    assert editor.toPlainText() == "clk_en <= \\1clock and CLK;\n-- clk\n"
    assert editor.textCursor().selectedText() == "CLK"
    pane.match_case.setChecked(True)
    pane.replace()  # what is selected is no match any more, so it stays
    assert editor.toPlainText().endswith("CLK;\n-- clk\n") and pane.found.text() == "1 of 1"
    pane.replace_box.setText("ck")
    pane.replace_all()
    assert editor.toPlainText() == "clk_en <= \\1clock and CLK;\n-- ck\n"
    editor.undo()
    pane.match_case.setChecked(False)
    pane.whole_words.setChecked(False)
    pane.replace_box.setText("clk2")
    pane.replace_all()
    assert editor.toPlainText() == "clk2_en <= \\1clock and clk2;\n-- clk2\n"
    assert pane.found.text() == "3 replaced"
    editor.undo()
    assert editor.toPlainText() == "clk_en <= \\1clock and CLK;\n-- clk\n"
    pane.find_box.setText("nothing")
    pane.replace_all()
    assert pane.found.text() == "Not found"


def test_editor_keys(make, project):
    w = make()
    pane = w.editor
    w.show_code()
    pane.open(project / "a.vhd")
    w.activateWindow()
    until(lambda: pane.current().hasFocus())
    editor, key, mod = pane.current(), Qt.Key, Qt.KeyboardModifier
    editor.go_to(2)
    QTest.keyClick(editor, key.Key_D, mod.ControlModifier)
    assert editor.toPlainText() == "begin\n  q <= d;\n  q <= d;\nend;\n"
    QTest.keyClick(editor, key.Key_K, mod.ControlModifier | mod.ShiftModifier)
    QTest.keyClick(editor, key.Key_Up, mod.AltModifier)
    assert editor.toPlainText() == "begin\nend;\n  q <= d;\n"
    QTest.keyClick(editor, key.Key_Z, mod.ControlModifier)
    assert editor.toPlainText() == "begin\n  q <= d;\nend;\n"
    QTest.keyClick(editor, key.Key_H, mod.ControlModifier)
    until(lambda: pane.find_box.hasFocus() and pane.replace_row.isVisible())
    QTest.keyClicks(pane.find_box, "x")
    QTest.keyClick(pane.find_box, key.Key_Z, mod.ControlModifier)
    assert pane.find_box.text() == "" and editor.toPlainText() == "begin\n  q <= d;\nend;\n"
    QTest.keyClick(pane.find_box, key.Key_Escape)
    until(lambda: not pane.find_bar.isVisible() and editor.hasFocus())
    w.assistant.ask.setFocus()
    QTest.keyClick(w.assistant.ask, key.Key_Escape)
    assert w.assistant.ask.hasFocus()
    w.show_chat()
    assert not pane.bar.menus.isEnabled()


def test_unsaved_file_blocks_allow_until_confirmed(make, server, project, monkeypatch):
    w = make()
    teach(w, server)
    server.replies += [EDIT, "Done."]
    w.editor.open(project / "a.vhd")
    w.send("go")
    until(lambda: w.assistant.approval)
    w.editor.editors()[0].insertPlainText("mine ")

    class Cancelled(window_module.QMessageBox):
        def exec(self):
            return 0

    monkeypatch.setattr(window_module, "QMessageBox", Cancelled)
    w.assistant.allow_button.click()
    spin(0.5)
    assert w.assistant.approval and b"<b>" not in (project / "a.vhd").read_bytes()


# --- dialogs ----------------------------------------------------------------------------


def test_add_site_and_settings(app, harness_home):
    dialog = AddSite(None)
    dialog.name.setText("Work Portal")
    dialog.url.setText("http://ai.example")
    dialog._try()
    assert "https" in dialog.problem.text()
    dialog.url.setText("ai.example/chat")
    dialog._try()
    assert load_site("work-portal").url == "https://ai.example/chat"

    settings = Settings(None, load_site("work-portal"))
    settings.auto.setChecked(True)
    settings.mcp.setPlainText("{bad")
    settings._try()
    assert "line 1" in settings.problem.text()
    settings.mcp.setPlainText('{"mcpServers": {}}')
    settings._try()
    assert load_site("work-portal").submit == "auto" and settings.mcp_file.exists()
    assert set(LABELS) <= set(settings.fields)


def test_linking_hcomp_and_checking_an_edit(make, server, project, hcomp):
    w = make()
    until(lambda: "MCP: 0 servers" in w.assistant.servers.text())
    assert "hcomp" not in w.assistant.servers.text()
    settings = Settings(None, w.site)
    settings.hcomp.setText(str(project / "a.vhd"))
    settings._try()
    assert "a.vhd" in settings.problem.text() and not HdlSettings.load().hcomp
    settings.hcomp.setText(str(hcomp))
    settings.standard.setCurrentIndex(0)
    settings._try()
    assert settings.tools_changed and HdlSettings.load() == HdlSettings(str(hcomp), "93")
    w.backend.reload_servers()
    until(lambda: "MCP: 0 servers, hcomp linked" in w.assistant.servers.text())

    teach(w, server)
    server.replies += [EDIT.replace('q <= "<b>" & d;', "BAD <= d;"), "All done."]
    w.assistant.ask.setPlainText("Wrap q")
    w.assistant.send_button.click()
    until(lambda: w.assistant.approval)
    w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w))
    assert "- run_test: Simulate" in server.received[0]
    assert "a.vhd saved." in server.received[1]
    assert "1 error in a.vhd.\na.vhd:2:3: BAD is not declared" in server.received[1]
    assert "Check a.vhd: 1 error in a.vhd." in log_text(w)

    hcomp.unlink()
    w.backend.reload_servers()
    until(lambda: "VHDL and Verilog are not checked: There is no program at" in log_text(w))


TWO_FILES = (
    EDIT
    + """~~~~
@@tool write_file
{"path": "tb/a_tb.vhd"}
@@content
entity a_tb is
end entity;
@@end
~~~~
"""
)


def test_undo_what_the_ai_changed(make, server, project, monkeypatch):
    w = make()
    teach(w, server)
    server.replies += [TWO_FILES, "All done.", "I see.", "Fine."]
    file, new = project / "a.vhd", project / "tb/a_tb.vhd"
    was = file.read_bytes()
    w.editor.open(file)
    editor = w.editor.current()
    w.send("Wrap q")
    for name in ("a.vhd", "a_tb.vhd"):
        until(lambda name=name: w.assistant.approval and name in w.assistant.approval.title)
        w.assistant.allow_button.click()
    until(lambda: "All done." in log_text(w) and not w._busy)
    (card,) = w.findChildren(ChangesCard)
    assert [n.toPlainText() for n, _ in card.rows] == ["a.vhd", "tb/a_tb.vhd (new)"]
    now = file.read_bytes()

    # Ctrl+Z reaches back past the AI's change, and Ctrl+Y brings it back.
    editor.undo()
    assert editor.encoded() == was and editor.dirty
    editor.redo()
    assert editor.encoded() == now and not editor.dirty

    card.every.click()
    assert file.read_bytes() == was and not new.parent.exists()
    assert editor.toPlainText() == was.decode().replace("\r\n", "\n") and not editor.dirty
    assert card.every.text() == "Redo all" and "(undone)" in card.rows[0][0].toPlainText()

    server.received.clear()
    w.send("Try again")
    until(lambda: "I see." in log_text(w) and not w._busy)
    note = "Note: I undid your changes to a.vhd, tb/a_tb.vhd, so they are as they were before."
    assert server.received == [f"{note}\n\nTry again"]

    # Work from after the change is never lost without a question.
    card.rows[0][1].click()
    assert file.read_bytes() == now
    file.write_text("mine")
    asked, answers = [], [False, True]
    monkeypatch.setattr(w.editor, "confirm", lambda text, yes: asked.append(text) or answers.pop(0))
    card.rows[0][1].click()
    assert file.read_text() == "mine" and "a.vhd changed again" in asked[0]
    card.rows[0][1].click()
    assert file.read_bytes() == was
    # Put back and undone again since the last message, so there is nothing new to say.
    server.received.clear()
    w.send("Go on")
    until(lambda: "Fine." in log_text(w) and not w._busy)
    assert server.received == ["Go on"]


def test_send_lines_and_files_along(make, server, project):
    (project / "pins").mkdir()
    (project / "pins/top.xdc").write_text("# pins\n")
    (project / ".env").write_text("TOKEN=1\n")
    w = make()
    teach(w, server)
    server.replies += ["Got both.", "Got it."]
    w.editor.open(project / "a.vhd")
    editor, ask = w.editor.current(), w.assistant.ask
    cursor = editor.textCursor()
    cursor.setPosition(8)  # inside line 2
    cursor.movePosition(cursor.MoveOperation.NextCharacter, cursor.MoveMode.KeepAnchor, 3)
    editor.setTextCursor(cursor)
    w.editor.ask_about()
    assert [p.title for p in w.assistant.parts] == ["a.vhd, line 2"]
    w.editor.ask_about()  # the same lines are not added twice
    assert len(w.assistant.parts) == 1

    ask.insertPlainText("Explain with @to")
    popup = ask.completer.popup()
    until(popup.isVisible)
    QTest.keyClick(popup, Qt.Key.Key_Return)
    assert ask.toPlainText() == "Explain with @pins/top.xdc " and not server.received
    w.assistant.send_button.click()
    until(lambda: "Got both." in log_text(w) and not w._busy)
    assert server.received[0].endswith(
        f"Explain with @pins/top.xdc\n\n{ATTACHED}\n\na.vhd, lines 2-2 of 3:\n  q <= d;"
        "\n\npins/top.xdc, lines 1-1 of 1:\n# pins"
    )
    assert not w.assistant.parts and not ask.toPlainText()
    assert "Attached a.vhd, lines 2-2 of 3" in log_text(w)

    # A file that may hold secrets is asked about. Refusing gives the request back.
    server.received.clear()
    w.editor.open(project / ".env")
    w.editor.ask_about()
    ask.setPlainText("Use this")
    w.assistant.send_button.click()
    until(lambda: w.assistant.approval)
    assert "secrets" in w.assistant.approval.title
    w.assistant.decline.emit(w.assistant.approval, "")
    until(lambda: not w._busy and ask.toPlainText() == "Use this")
    assert [p.path.name for p in w.assistant.parts] == [".env"] and not server.received


@pytest.mark.parametrize(
    "new", ["a\nX\nY\nc\nd\n", "a\nd\n", "", "a\nb\nc\nd\ne", "0\na\nb\nc\nd\n"]
)
def test_changes_from_disk_can_be_undone(app, tmp_path, new):
    path = tmp_path / "a.txt"
    path.write_text("a\nb\nc\nd\n")
    editor = FileEditor(path)
    assert not editor.document().isUndoAvailable()
    editor.moveCursor(QTextCursor.MoveOperation.End)
    editor.insertPlainText("mine\n")
    editor.save()
    path.write_text(new)
    editor.load()
    assert editor.toPlainText() == new and not editor.dirty
    editor.undo()
    assert editor.toPlainText() == "a\nb\nc\nd\nmine\n" and editor.dirty
    editor.undo()
    assert editor.toPlainText() == "a\nb\nc\nd\n"


LOOK = '~~~~\n@@tool read_file\n{"path": "a.vhd"}\n@@end\n~~~~\n'


@pytest.mark.parametrize("kind", ["card", "again"])
def test_another_answer_on_the_page_is_used(make, server, project, kind):
    w = make()
    teach(w, server)
    place = load_site("fake").reply
    server.replies += ["It holds a register.", LOOK, "Now I know."]
    w.send("What is in a.vhd?")
    until(lambda: "a register." in log_text(w) and not w._busy)
    js(w, f"void another('{kind}')")
    until(lambda: "Now I know." in log_text(w) and not w._busy)
    assert "Found another answer on the page. If the page offers" in log_text(w)
    assert server.received[1] == f"({kind})" and "q <= d;" in server.received[2]
    spin(2.5)
    assert len(server.received) == 3 and load_site("fake").reply == place  # used once


def test_another_answer_instead_of_pressing_send(make, server, project):
    w = make(submit="manual")
    teach(w, server)
    press = "document.querySelector('[type=submit]').click()"
    server.replies += ["I'll check the file first.", LOOK, "Now I know."]
    w.send("What is in a.vhd?")
    until(lambda: js(w, "box.value").startswith("You are"))
    until(lambda: w.assistant._send_card)
    js(w, press)
    until(lambda: "no tool call" in js(w, "box.value"))
    assert "asked to do it now" in log_text(w)
    js(w, "void another('card')")
    until(lambda: "Result 1" in js(w, "box.value"))
    assert "Found another answer on the page. If the page offers" in log_text(w)
    js(w, "keep()")
    spin(2.5)
    assert "Result 1" in js(w, "box.value") and "press send" in w.status.text()
    js(w, press)
    until(lambda: "Now I know." in log_text(w) and not w._busy)
    assert log_text(w).count("Found another answer") == 1


def test_another_conversation_is_left_alone(make, server, project):
    w = make()
    teach(w, server)
    server.replies += ["It holds a register."]
    w.send("What is in a.vhd?")
    until(lambda: "a register." in log_text(w) and not w._busy)
    js(w, f"void elsewhere({json.dumps(EDIT)})")
    spin(4)
    assert not w._busy and not w.assistant.approval and len(server.received) == 1


SPACED = """Creating it.
~~~~
@@tool write_file
{"path": "b.py"}
@@content
import os

print(1)


def f():
    a = 1

    return a
@@end
@@tool edit_file
{"path": "b.py"}
@@old
import os

print(1)
@@new
import os
import time

print(2)
@@end
~~~~
"""


@pytest.mark.parametrize("page", ["?lines", "?lines=empty", "?lines=br", "?lines&plain"])
def test_blank_lines_in_code_are_kept(make, server, project, page):
    w = make(page)
    if "plain" not in page:
        teach(w, server)
    until(lambda: w.report.get("input") == "found")
    server.replies += [SPACED, "All done."]
    w.send("Make b.py")
    until(lambda: w.assistant.approval)
    w.assistant.always.emit(w.assistant.approval)
    until(lambda: "All done." in log_text(w) and not w._busy)
    end = "\n\ndef f():\n    a = 1\n\n    return a\n"
    assert (project / "b.py").read_text() == "import os\nimport time\n\nprint(2)\n" + end


def test_an_answer_of_only_buttons_is_empty(make, server, project):
    w = make("?actions")
    teach(w, server)
    server.replies += ["", LOOK, "Yes"]
    w.send("What is in a.vhd?")
    until(lambda: "Yes" in log_text(w) and not w._busy)
    assert "It gave an empty answer, so it is asked" in log_text(w)
    assert "2nd Opinion" not in log_text(w) and "no tool call" in server.received[1]


def test_message_box_is_found_in_the_panel_around_it(make, server):
    w = make(input="#f", send='[type="submit"]')
    until(lambda: load_site("fake").input == 'textarea[name="msg"]')
    server.replies += ["Fine."]
    w.send("Hello")
    until(lambda: server.received)
    assert "The user's request:\nHello" in server.received[0]


def test_message_box_that_takes_only_real_input(make, server):
    w = make("?trusted")
    until(lambda: w.report.get("input") == "found")
    server.replies += ["Fine."]
    w.send("Hello")
    until(lambda: server.received)
    assert "The user's request:\nHello" in server.received[0]


def test_an_answer_in_a_draft_field_is_read(make, server, project):
    w = make("?draft&actions")
    teach(w, server)
    server.replies += [LOOK, "It is a register."]
    w.send("What is in a.vhd?")
    until(lambda: "It is a register." in log_text(w) and not w._busy)
    assert "Result 1, read_file" in server.received[1] and "2nd Opinion" not in log_text(w)
