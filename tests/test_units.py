import json
import os
import sys
from pathlib import Path

import pytest
from conftest import FakeUI

from wild_harness.mcp_client import McpTools
from wild_harness.protocol import INSTRUCTIONS, incomplete, is_sample, parse, parse_reply, prose
from wild_harness.sites import Site, SiteError, load_site, site_names
from wild_harness.tools import ProjectTools, ToolError, check_args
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
