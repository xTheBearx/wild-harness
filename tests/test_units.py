import contextlib
import json
import os
import sys
from pathlib import Path

import pytest
from conftest import FakeUI

from wild_harness.agent import Agent, shares, shorten
from wild_harness.attach import Part, matches, mentioned
from wild_harness.chat import same_answer
from wild_harness.driver import EXTENSION, BrowserError, find_extension, refuse_if_blocked
from wild_harness.mcp_client import McpTools
from wild_harness.protocol import (
    ATTACHED,
    GO_ON,
    IN_PANEL,
    INSTRUCTIONS,
    NOT_SHOWN,
    incomplete,
    is_sample,
    parse,
    parse_reply,
    promises,
    prose,
    unread,
)
from wild_harness.sites import Site, SiteError, load_site, site_names
from wild_harness.tools import Change, ProjectTools, ToolError, check_args, file_filter, fit, tidy
from wild_harness.ui import clean


def test_parse_sections_keep_text_exactly():
    text = '@@tool edit_file\n{"path": "a.py"}\n@@old\n    "x\\n"\n\n@@new\n@@ -1 +1 @@\n@@end\nbye'
    (call,) = parse(text)
    assert not call.error
    assert call.args == {"path": "a.py", "old": '    "x\\n"\n', "new": "@@ -1 +1 @@"}
    assert prose("hi\n" + text) == "hi\n\nbye"


@pytest.mark.parametrize(
    "text",
    [
        '@@tool write_file\n{"path": "a"}\n@@content\nhalf',
        "@@tool x\n{bad}\n@@end",
        "@@tool x\n[1]\n@@end",
        "@@tool x\n@@a\n1\n@@a\n2\n@@end",
    ],
)
def test_bad_calls_carry_an_error_and_no_args(text):
    (call,) = parse(text)
    assert call.error and call.args == {}


def test_incomplete_and_block_preference():
    assert incomplete("@@tool x\n{}") and not incomplete("@@tool x\n{}\n@@end")
    assert [c.name for c in parse_reply("@@tool a\n@@end", ["@@tool b\n@@end"])] == ["b"]
    assert [c.name for c in parse_reply("@@tool a\n@@end", ["code"])] == ["a"]


def test_clean_reveals_hidden_characters():
    assert clean("rm\r\x1b[2Kls\u202e") == "rm<U+000D><U+001B>[2Kls<U+202E>"


def test_sites_round_trip_and_override():
    site = Site(name="w", url="https://ai.example/", input='a[b="c\\"é"]', reply="x")
    path = site.save()
    assert load_site("w") == site
    path.with_name("duck.toml").write_text("max_chars = 9000\n")
    assert load_site("duck").max_chars == 9000 and load_site("duck").submit == "manual"
    assert site_names() == ["duck", "w"]
    for bad in ("../w", "nope"):
        with pytest.raises(SiteError):
            load_site(bad)
    with pytest.raises(SiteError):
        Site(name="w", url="http://ai.example/", input="a", reply="b")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (root / ".env").write_text("TOKEN=abc\n")
    return root


async def test_edit_shows_diff_and_keeps_crlf(project):
    ui = FakeUI([None])
    await ProjectTools(project, ui).edit_file("a.py", "x = 1", "x = 3")
    assert (project / "a.py").read_bytes() == b"x = 3\r\ny = 2\r\n"
    assert "x = 1" in ui.output and "x = 3" in ui.output


async def test_declined_edit_changes_nothing_and_passes_on_the_reason(project):
    tools = ProjectTools(project, FakeUI(["The user said: use z instead"]))
    with pytest.raises(ToolError, match="use z instead"):
        await tools.write_file("a.py", "gone")
    assert (project / "a.py").read_bytes().startswith(b"x = 1")


async def test_session_approval_covers_edits_but_never_commands(project):
    tools = ProjectTools(project, FakeUI(["always", "no"]))
    await tools.write_file("new/b.txt", "1")
    await tools.write_file("new/b.txt", "2")
    assert (project / "new/b.txt").read_text() == "2\n"
    with pytest.raises(ToolError):
        await tools.run_command("echo hi")


async def test_file_changed_while_deciding_is_not_overwritten(project):
    class SlowUI(FakeUI):
        async def approve(self, *args, **kwargs):
            (project / "a.py").write_text("mine")

    with pytest.raises(ToolError, match="meantime"):
        await ProjectTools(project, SlowUI()).write_file("a.py", "theirs")
    assert (project / "a.py").read_text() == "mine"


async def test_paths_outside_project_and_git_are_refused(project, tmp_path):
    (tmp_path / "secret.txt").write_text("needle")
    os.symlink(tmp_path / "secret.txt", project / "link.txt")
    (project / ".git").mkdir()
    tools = ProjectTools(project, FakeUI([]))
    for path in ("../secret.txt", str(tmp_path / "secret.txt"), "link.txt"):
        with pytest.raises(ToolError, match="outside"):
            await tools.read_file(path)
        with pytest.raises(ToolError, match="outside"):
            await tools.write_file(path, "x")
    with pytest.raises(ToolError, match=r"\.git"):
        await tools.write_file(".git/hooks/pre-commit", "x")
    assert await tools.search_files("needle") == "No matches."


async def test_secret_files_need_approval_and_are_not_searched(project):
    tools = ProjectTools(project, FakeUI(["no", None]))
    assert await tools.search_files("TOKEN") == "No matches."
    with pytest.raises(ToolError):
        await tools.read_file(".env")
    assert "TOKEN=abc" in await tools.read_file(".env")


async def test_command_output_and_timeout_kills_children(project):
    tools = ProjectTools(project, FakeUI([None, None]))
    assert "Exit code 3\nhi" in await tools.run_command("echo hi; exit 3")
    with pytest.raises(ToolError, match="still running"):
        await tools.run_command("(sleep 2; touch late) & wait", timeout=1)
    import asyncio

    await asyncio.sleep(1.5)
    assert not (project / "late").exists()


def test_argument_checks(project):
    tool = next(t for t in ProjectTools(project, FakeUI()).all() if t.name == "read_file")
    for args in ({}, {"path": "a", "x": "1"}, {"path": 1}, {"path": "a", "start": True}):
        with pytest.raises(ToolError):
            check_args(tool, args)


async def test_mcp_calls_and_a_broken_server(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO", str(Path(__file__).with_name("mcp_server.py")))
    config = tmp_path / "mcp.json"
    servers = {
        "broken": {"command": "no-such-program-here"},
        "unset": {"command": "${NOT_SET_ANYWHERE}"},
        "demo": {"command": sys.executable, "args": ["${DEMO}"]},
    }
    config.write_text(json.dumps({"mcpServers": servers}))
    ui = FakeUI([None, None, "The user declined this."])
    async with McpTools(config, tmp_path, ui) as mcp:
        assert set(mcp.tools) == {"mcp:demo:add", "mcp:demo:fail"}
        assert '"a"' in mcp.describe("mcp:demo:add")
        assert await mcp.call("mcp:demo:add", {"a": 2, "b": "3"}) == "sum=5"
        with pytest.raises(ToolError):
            await mcp.call("mcp:demo:fail", {})
        with pytest.raises(ToolError, match="declined"):
            await mcp.call("mcp:demo:add", {"a": 1, "b": 1})
    assert "broken is unavailable" in ui.output and "NOT_SET_ANYWHERE" in ui.output


def test_samples_in_the_instructions_are_recognised():
    text = INSTRUCTIONS.format(system="Linux", tools="", request="hi")
    calls = parse(text)
    assert [c.name for c in calls] == ["write_file", "edit_file"]
    assert all(is_sample(c) and not c.error for c in calls)
    assert not is_sample(
        parse('@@tool write_file\n{"path": "example.txt"}\n@@content\nx\n@@end')[0]
    )


@pytest.mark.parametrize(
    "text",
    [
        '  @@tool read_file\n  {"path": "a"}\n  @@end',
        '**@@tool read_file**\n{"path": "a"}\n**@@end**',
        "@@tool read_file\n{\u201cpath\u201d: \u201ca\u201d}\n@@end",
    ],
)
def test_untidy_calls_are_understood(text):
    (call,) = parse(text)
    assert (call.name, call.args, call.error) == ("read_file", {"path": "a"}, "")
    assert prose(f"Reading.\n~~~~\n{text}\n~~~~\nWait.") == "Reading.\n\nWait."


def test_indented_call_keeps_relative_indentation():
    text = (
        '  @@tool write_file\n  {"path": "a"}\n  @@content\n  if x:\n    y\n    @@tool z\n  @@end'
    )
    (call,) = parse(text)
    assert call.args["content"] == "if x:\n  y\n  @@tool z"


async def test_edit_with_other_spaces_and_tabs(tmp_path):
    tools = ProjectTools(tmp_path, FakeUI([None] * 9))
    file = tmp_path / "a.vhd"
    file.write_bytes(b"port (\r\n\tclk   : in bit;  \r\n\td : in bit\r\n);\r\n")
    await tools.edit_file(
        "a.vhd",
        "    clk : in bit;\n    d : in bit",
        "    clk : in bit;\n    en : in bit;\n        x",
    )
    # The kept line is untouched, and new lines are indented with tabs like the rest.
    after = b"port (\r\n\tclk   : in bit;  \r\n\ten : in bit;\r\n\t\tx\r\n);\r\n"
    assert file.read_bytes() == after
    file.write_text("if a:\n    b\nif a:\n\tb\n")
    with pytest.raises(ToolError, match="0 times"):  # fits two places
        await tools.edit_file("a.vhd", "if a:\n  b", "c")
    file.write_text("one\n  two = 2\n  three\n")
    with pytest.raises(ToolError, match="closest part of the file is:\n  two = 2\n  three"):
        await tools.edit_file("a.vhd", "  two = 2\n  tree", "c")


def test_fit_refuses_unclear_indentation():
    assert fit("  a\n    b\n", "a\nb", "a\nc") is None  # the AI dropped the structure
    # Blank lines that the AI or the page dropped or added.
    text = "import os\n\n\nprint(1)\nx = 1\n"
    for gap in ("\n", "\n\n", "\n\n\n\n\n"):
        old = f"import os{gap}print(1)"
        assert fit(text, old, old + "\nprint(2)") == text.replace("x", "print(2)\nx")
    assert fit(text, "import os\n\nprint(1)", "import os\n\nimport re") == (
        "import os\n\nimport re\nx = 1\n"
    )
    assert fit(text, "import os\n\nx = 1", "y") is None
    assert fit("a\n\n\nb\na\n\n\nb\n", "a\nb", "c") is None  # two places
    assert fit("  a\n    b\n", "\ta\n\t\tb", "\ta\n\t\tc\n\t\t\td") == "  a\n    c\n      d\n"


async def test_latin1_files(tmp_path):
    tools = ProjectTools(tmp_path, FakeUI([None]))
    (tmp_path / "z.vhd").write_bytes("-- Z\u00e4hler\nold\n".encode("latin-1"))
    assert "Z\u00e4hler" in await tools.read_file("z.vhd")
    assert "z.vhd\n2: old" in await tools.search_files("old")
    await tools.edit_file("z.vhd", "old", "\u00fc")
    assert (tmp_path / "z.vhd").read_bytes() == "-- Z\u00e4hler\n\u00fc\n".encode("latin-1")
    with pytest.raises(ToolError, match="Latin-1"):
        await tools.edit_file("z.vhd", "\u00fc", "\u2192")
    (tmp_path / "b.bin").write_bytes(b"a\0b")
    with pytest.raises(ToolError, match="not a text file"):
        await tools.read_file("b.bin")


async def test_stopped_command_shows_its_output(tmp_path):
    tools = ProjectTools(tmp_path, FakeUI([None]))
    script = "import time; print('ERROR line 12', flush=True); time.sleep(30)"
    with pytest.raises(ToolError, match="(?s)after 2 seconds.*ERROR line 12"):
        await tools.run_command(f'"{sys.executable}" -c "{script}"', 2)


def test_long_results_keep_the_end_of_command_output():
    text = "start" + "x" * 1000 + "the error"
    assert shorten(text, 300, 7).endswith("the error") and shorten(text, 300, 7)[:5] == "start"
    assert "the error" not in shorten(text, 300) and shorten("ab", 3, 7) == "ab"
    log = "\n".join(f"line {i}" if i != 40 else "ERROR: no clock" for i in range(1, 101))
    cut = shorten(log, 150, 7)
    assert "with errors in line 40." in cut and '{"id": 7, "start": 40, "count": 60}' in cut
    assert shares([10, 500, 300], 400) == [10, 195, 195] and shares([5, 5], 100) == [5, 5]


def test_old_window_setting(tmp_path):
    folder = tmp_path / "home" / "sites"
    folder.mkdir(parents=True)
    (folder / "old.toml").write_text('url = "https://a.example"\nwindow = true\n')
    assert load_site("old").open_in == "edge"
    (folder / "old.toml").write_text('url = "https://a.example"\nwindow = false\n')
    assert load_site("old").open_in == "app"


def test_company_policy_is_explained(monkeypatch):
    class Winreg:
        HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = 1, 2
        value = 0

        @staticmethod
        def OpenKey(root, key):
            assert key == r"SOFTWARE\Policies\Microsoft\Edge"
            if root == 1:
                raise FileNotFoundError
            return contextlib.nullcontext()

        @staticmethod
        def QueryValueEx(_key, name):
            assert name == "RemoteDebuggingAllowed"
            return Winreg.value, 4

    monkeypatch.setitem(sys.modules, "winreg", Winreg)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(BrowserError, match="turned off remote debugging.*Copy and paste"):
        refuse_if_blocked("C:/Edge/msedge.exe")
    Winreg.value = 1
    refuse_if_blocked("C:/Edge/msedge.exe")


def test_extension_is_found_in_the_profile_used_last(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LocalAppData", str(tmp_path))
    data = tmp_path / "Microsoft/Edge/User Data"
    assert find_extension("edge") == ""
    for age, name in enumerate(("Default", "Profile 1")):
        (data / name / "Extensions" / EXTENSION).mkdir(parents=True)
        (data / name / "Preferences").touch()
        os.utime(data / name / "Preferences", (age, age))
    assert find_extension("edge") == "Profile 1"


NAMES = ["rtl/uart.vhd", "sim/uart.vhd", "rtl/counter.vhd", "my docs/a b.txt", "Makefile"]


def test_files_named_in_a_request():
    assert mentioned("Fix @rtl/uart.vhd and counter.vhd.", NAMES) == (
        ["rtl/uart.vhd"], ["rtl/counter.vhd"],
    )  # fmt: skip
    assert mentioned('See @"my docs/a b.txt", @makefile and (@counter.vhd).', NAMES)[0] == [
        "my docs/a b.txt", "Makefile", "rtl/counter.vhd",
    ]  # fmt: skip
    # None of these ask for a file, and a name that fits two files is not guessed at.
    for text in ("always @(posedge clk) x", "@posedge clk", "me@x.com", "uart.vhd", "new.vhd"):
        assert mentioned(text, NAMES) == ([], [])
    for text, problem in (("@uart.vhd", "could be rtl/uart.vhd, sim/"), ("@no.vhd", "no file no")):
        with pytest.raises(ToolError, match=problem):
            mentioned(text, NAMES)
    assert matches("RTL\\Counter.vhd", NAMES) == ["rtl/counter.vhd"]


def test_chosen_lines_are_found_after_an_edit():
    part = Part(Path("a.vhd"), 2, ["b", "c"])
    assert part.title == "a.vhd, lines 2-3" and Part(Path("a.vhd")).title == "a.vhd"
    assert part.find_in(["a", "b", "c"]) == (2, ["b", "c"])
    assert part.find_in(["new", "a", "b", "c"]) == (3, ["b", "c"])  # moved
    assert part.find_in(["a", "B", "c"]) == (2, ["B", "c"])  # changed


async def test_search_with_patterns_files_and_context(project):
    tools = ProjectTools(project, FakeUI())
    (project / "rtl").mkdir()
    (project / "rtl/a.vhd").write_text("one\n  clk <= x;\nthree\nfour\n  CLK  <= y;\nsix\n")
    (project / "rtl/b.v").write_text("clk <= z;\n")
    find = tools.search_files
    assert await find("clk", files="*.vhd") == "rtl/a.vhd\n2:   clk <= x;\n5:   CLK  <= y;"
    around = "rtl/a.vhd\n1- one\n2:   clk <= x;\n3- three\n4- four\n5:   CLK  <= y;\n6- six"
    assert await find("clk", "rtl", "**/*.vhd", 1) == around
    assert await find("one", "rtl/a.vhd", context=1) == "rtl/a.vhd\n1: one\n2-   clk <= x;"
    assert (
        await find(r"\bclk\s{2}<=", files="*.{v,vhd}", regex=True) == "rtl/a.vhd\n5:   CLK  <= y;"
    )
    assert await find("\bclk\b", files="*.v", regex=True) == "rtl/b.v\n1: clk <= z;"  # JSON's \b
    with pytest.raises(ToolError, match="not a valid regular expression"):
        await find("(", regex=True)
    assert await tools.list_files(files="*.v") == "rtl/b.v"
    (project / "many.txt").write_text("hit\n" * 250)
    assert "50 more matches" in await find("hit")
    assert file_filter("")(Path("x")) and not file_filter("*.v")(Path("a.vhd"))


async def test_a_pattern_that_never_ends_is_stopped(project, monkeypatch):
    monkeypatch.setattr("wild_harness.tools.SEARCH_TIME", 2)
    (project / "a.txt").write_text("a" * 60 + "!\n")
    with pytest.raises(ToolError, match="too long"):
        await ProjectTools(project, FakeUI()).search_files("(a+)+$", regex=True)


def test_arguments_are_understood_as_the_ai_writes_them(project):
    tool = next(t for t in ProjectTools(project, None).all() if t.name == "search_files")
    args = {"text": "x", "context": "2", "regex": "true"}
    check_args(tool, args)
    assert args == {"text": "x", "context": 2, "regex": True}
    with pytest.raises(ToolError, match="context must be"):
        check_args(tool, {"text": "x", "context": "few"})
    (call,) = parse('@@tool search_files\n{"text": "clk\\s+<=", "path": "a\\\\b"}\n@@end')
    assert call.args == {"text": "clk\\s+<=", "path": "a\\b"}


def test_output_is_tidied():
    assert tidy("10%\r50%\r100%\r\n\x1b[31mred\x1b[0m\n") == "100%\nred\n"
    assert tidy("a\na\na\nb\nb\n\n\n") == "a\n[the line above came 3 times]\nb\nb\n\n\n"


async def test_changes_can_be_undone_and_made_again(project):
    tools = ProjectTools(project, FakeUI([None] * 4))
    (project / "a.txt").write_bytes(b"one\r\n")
    await tools.edit_file("a.txt", "one", "two")
    await tools.edit_file("a.txt", "two", "three")
    await tools.write_file("new/deep/b.txt", "b")
    changes = tools.take_changes()
    assert [c.path.name for c in changes] == ["a.txt", "b.txt"] and not tools.take_changes()
    assert all(c.expected() for c in changes)
    for c in changes:
        c.switch()
    assert (project / "a.txt").read_bytes() == b"one\r\n" and not (project / "new").exists()
    for c in changes:
        assert c.undone and c.expected()
        c.switch()
    assert (project / "a.txt").read_bytes() == b"three\r\n"
    assert (project / "new/deep/b.txt").read_text() == "b\n"
    (project / "a.txt").write_text("mine")
    assert not changes[0].expected()


class FakeChat:
    def __init__(self, replies, **settings):
        self.site = Site(name="x", url="https://x.example", **settings)
        self.replies, self.sent = list(replies), []
        self.introduced, self.shown, self.switched = True, {}, []

    async def send(self, text):
        assert len(text) <= self.site.max_chars
        self.sent.append(text)

    async def rest(self):
        self.rested = True

    async def wait_reply(self):
        from wild_harness.chat import Reply

        if isinstance(self.replies[0], Reply):
            return self.replies.pop(0)

        return Reply(self.replies.pop(0), [])


class NoMcp:
    tools = {}


async def test_long_output_can_be_looked_into(project):
    run = "@@tool run_command\n@@command\nseq 1 9000; echo ERROR: bad pin; seq 1 9000\n@@end"
    look = '@@tool read_output\n{"id": 1, "text": "bad pin", "context": 1}\n@@end'
    part = '@@tool read_output\n{"id": 1, "start": 9002, "count": 2}\n@@end'
    chat = FakeChat([run, look + "\n" + part, "Done."])
    await Agent(chat, NoMcp(), project, FakeUI([None])).turn("Run it")
    assert "with errors in line 9002" in chat.sent[1] and len(chat.sent[1]) > 10_000
    assert "9001- 9000\n9002: ERROR: bad pin\n9003- 1" in chat.sent[2]
    assert "output 1, lines 9002-9003 of 18003:\nERROR: bad pin\n1" in chat.sent[2]


async def test_files_go_along_with_a_request(project):
    chat, ui = FakeChat(["Ok."] * 5), FakeUI(["no"])
    agent = Agent(chat, NoMcp(), project, ui)
    (project / "a.vhd").write_text("one\ntwo\nthree\n")
    (project / "big.vhd").write_text("line\n" * 5000)
    await agent.turn("Fix @a.vhd")
    assert chat.sent[0] == f"Fix @a.vhd\n\n{ATTACHED}\n\na.vhd, lines 1-3 of 3:\none\ntwo\nthree"
    await agent.turn("Now a.vhd and big.vhd")  # known already, and too big to send unasked
    assert chat.sent[1] == "Now a.vhd and big.vhd"
    (project / "a.vhd").write_text("changed\n")
    chat.switched.append(Change(project / "b", "b", None, b"", [], undone=True))
    await agent.turn("And a.vhd", [Part(project / "a.vhd", 1, ["changed"])])
    assert chat.sent[2].startswith("Note: I undid your changes to b, so")
    assert "before.\n\nAnd a.vhd\n\n" in chat.sent[2] and not chat.switched
    await agent.turn("See @big.vhd")
    assert "The rest of big.vhd did not fit" in chat.sent[3] and len(chat.sent[3]) > 11_000
    (project / ".env").write_text("TOKEN=1")
    with pytest.raises(ToolError, match="Nothing was sent"):
        await agent.turn("Use @.env")
    assert len(chat.sent) == 4 and not agent.sent


@pytest.mark.parametrize(
    "text",
    [
        "I'll check the file first, then make the smallest change to include the current time.",
        "Not yet\u2014I haven\u2019t read the project file. I\u2019ll check it now.",
        "Sure! Let me take a look at the file you attached.",
        "I will now quickly read a.vhd",
        "I'm going to add the reset.",
        "Checking the file now.",
        "Reading cwd_output.py...",
        "Let's look at it first.",
    ],
)
def test_a_reply_that_only_promises(text):
    assert promises(text)


@pytest.mark.parametrize(
    "text",
    [
        "I created pi.py. It prints 3.14.",
        "Done. Let me know if you want more digits.",
        "It is done. I'll add a testbench if you like.",
        "Once you press Allow, I'll make the change.",
        "I'll need the clock's frequency. Which one is it?",
        "Tell me the name and I'll create it.",
        "I'll be happy to help.",
        "Adding a reset fixed the problem.",
        "The process will check the reset first.",
        "I'll add a counter. " + "It counts the clock edges. " * 30,
        "",
    ],
)
def test_a_reply_that_is_finished(text):
    assert not promises(text)


async def test_an_ai_that_only_promises_is_asked_once(project):
    look = '@@tool read_file\n{"path": "a.txt"}\n@@end'
    (project / "a.txt").write_text("hi\n")
    chat, ui = FakeChat(["I'll check it.", look, "Now I'll fix it.", "Done."]), FakeUI()
    await Agent(chat, NoMcp(), project, ui).turn("Fix it")
    assert chat.sent[1] == chat.sent[3] == GO_ON and "hi" in chat.sent[2] and chat.rested
    assert "asked to do it now ok" in ui.output

    chat = FakeChat(["I'll check it."] * 3)
    with pytest.raises(ToolError, match="even when asked again"):
        await Agent(chat, NoMcp(), project, FakeUI()).turn("Fix it")
    assert chat.sent == ["Fix it", GO_ON] and chat.rested

    chat = FakeChat(["", ""])
    with pytest.raises(ToolError, match="answers nothing"):
        await Agent(chat, NoMcp(), project, FakeUI()).turn("Fix it")


def test_text_the_page_did_not_show_is_never_used():
    whole = '@@tool write_file\n{"path": "a"}\n@@content\nx\n@@end'
    text = whole.replace("x\n", "x\n@@cut 340\ny\n") + "\n" + whole
    first, second = parse(text)
    assert "could not be read" in first.error and not first.args
    assert second.args == {"path": "a", "content": "x"} and not second.error
    # With the end missing as well, waiting for more would not help.
    assert not incomplete(text[: text.index("@@end")]) and unread(text) and not unread(whole)
    assert prose("Look:\n@@cut 90").endswith("(The website does not show the rest of this text.)")
    assert parse(whole.replace("x\n", "@@cut it\n"))[0].args["content"] == "@@cut it"


async def test_an_answer_in_a_panel_or_partly_shown_is_asked_for_once(project):
    from wild_harness.chat import Reply

    for reply, message, problem in (
        (Reply("Here it is.", [], panel="entity a is"), IN_PANEL, "Turn that feature off"),
        (Reply("Here:\n@@cut 90", []), NOT_SHOWN, "Ask for smaller changes"),
    ):
        chat = FakeChat([reply, "It was an example."])
        await Agent(chat, NoMcp(), project, FakeUI()).turn("Show me")
        assert chat.sent == ["Show me", message]
        chat = FakeChat([reply, reply])
        with pytest.raises(ToolError, match=problem):
            await Agent(chat, NoMcp(), project, FakeUI()).turn("Show me")


def test_a_saved_place_gets_places_found_since():
    site = load_site("duck")
    places, site.reply = site.reply, "div[data-activeresponse]"
    site.save()
    assert "second-opinion" in places and load_site("duck").reply == places
    site.reply = "main article"
    site.save()
    assert load_site("duck").reply == "main article"


def test_a_touched_up_answer_is_not_a_new_one():
    look, name = '@@tool read_file\n{"path": "a.vhd"}\n@@end', "Second Opinion\n\n"
    assert same_answer(name + look, name + "Gemma 4 31B\n\n" + look)
    assert not same_answer(name + look, name + look.replace("a.vhd", "b.vhd"))
    assert not same_answer("I'll check it.", look) and not same_answer("", look)
    assert same_answer("It prints the folder.", "Gemma 4 31B\nIt prints the folder.")
    assert not same_answer(name + "It prints the folder.", name + "It prints a name.")


def test_debug_log_is_tidy():
    from wild_harness.record import Log, first_sentence

    log = Log()
    log.project = "/work/secret plans"
    log.note(
        "x", "in /work/secret plans/a.py at https://user@host.example/chat/12?t=1, a.b@c.example"
    )
    log.note("x", "same")
    log.note("x", "same", "")
    log.note("x", "same", "words")
    log.website("sid=" + "a1" * 20)
    text = log.text()
    assert "in <project>/a.py at https://" in text and "secret" not in text and "12?" not in text
    assert "a.b@" not in text and "same  (x2)" in text and "words" not in text
    assert "a1a1" not in text and "| words" in log.text(private=True)
    for i in range(400):
        log.website(f"noise {i}")
    assert "same" in log.text() and "noise 1\n" not in log.text()
    error = "@@old occurs 0 times in a.py; it must occur once.\nThe closest part is:\nx = 1"
    assert first_sentence(error) == "@@old occurs 0 times in a.py;"
    log.clear()
    assert log.text() == ""
