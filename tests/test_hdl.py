"""Checking and simulating. Most tests use a stand-in for hcomp. Those at the end need the real
one, and run if the environment variable HCOMP says where it is."""

import json
import os
import sys

import pytest
from conftest import FakeUI
from test_units import FakeChat, NoMcp

from wild_harness.agent import Agent
from wild_harness.hdl import (
    Hdl,
    HdlSettings,
    Index,
    Problem,
    Transcript,
    checks_in,
    femto,
    has_server,
    named_in_check,
    program_version,
    read_source,
    readable,
    unclear,
    unfinished,
)
from wild_harness.mcp_client import McpTools
from wild_harness.tools import ProjectTools, ToolError


def calls(hcomp, command):
    said = (hcomp.parent / "calls.txt").read_text().splitlines()
    return [c for c in map(json.loads, said) if c[0] == command]


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def index(root, files):
    write(root, files)
    out = Index(root)
    out.refresh(ProjectTools(root, None).names())
    return out


# --- which files belong together ------------------------------------------------------


def test_a_bench_brings_the_files_it_needs(project):
    files = {
        "rtl/pkg.vhd": "package p is end package;",
        "rtl/pkg_body.vhd": "package body p is end package body;",
        "rtl/sub.vhd": "use work.p.all; entity Sub is end; architecture a of sub is begin end;",
        "old/sub.vhd": "entity sub is end; architecture a of sub is begin end;",
        "rtl/top.vhd": "entity top is end; architecture a of top is begin u: entity work.SUB; end;",
        "rtl/other.vhd": '-- uses top\nentity other is end; -- "top"',
        "rtl/tb/top_tb.vhd": "entity top_tb is end; architecture a of top_tb is\n"
        "begin dut: entity work.top; end;",
        "proj.gen/sub.vhd": "entity sub is end;",
    }
    found = index(project, files)
    assert "proj.gen/sub.vhd" not in found.sources
    ((library, names),) = found.together(["rtl/tb/top_tb.vhd"]).libraries
    assert library == "work" and set(names) == {
        "rtl/pkg.vhd", "rtl/pkg_body.vhd", "rtl/sub.vhd", "rtl/top.vhd", "rtl/tb/top_tb.vhd",
    }  # fmt: skip
    assert found.users(["rtl/sub.vhd"]) == ["rtl/top.vhd"] and found.users(["old/sub.vhd"]) == []
    assert found.declaring("TOP_tb").name == "rtl/tb/top_tb.vhd"
    assert found.declaring("p") is None and found.declaring("nope") is None


def test_libraries_and_included_files(project):
    files = {
        "lib/things.vhd": "package things is end; -- the start\nlibrary ieee;",
        "lib/deep.vhd": "use work.things.all; package deep is end;",
        "tb.vhd": "library my, ieee; use my.deep.all; entity tb is end;",
        "inc/defs.vh": "`define W 4",
        "v/a.v": '`include "defs.vh"\n// `include "gone.vh"\nmodule a; endmodule',
        "v/tb.sv": "import q::*; module v_tb; a u(); endmodule",
        "v/q.sv": "package q; endpackage",
    }
    found = index(project, files)
    libraries = found.together(["tb.vhd"]).libraries
    assert [name for name, _ in libraries] == ["my", "work"] and libraries[1][1] == ["tb.vhd"]
    assert set(libraries[0][1]) == {"lib/deep.vhd", "lib/things.vhd"}
    both = found.together(["v/tb.sv"])
    assert both.folders == ["inc"] and both.libraries[0][1][0] == "v/q.sv"
    assert set(both.libraries[0][1]) == {"v/tb.sv", "v/a.v", "v/q.sv"}
    assert found.users(["inc/defs.vh"]) == ["v/a.v"] and not found.foreign(both.names)


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ('`include ".env"', "may hold secrets"),
        ('  x `include "../outside.txt"', "outside the project"),
        ('`define F "a.vh"\n`include `F', "a macro names"),
    ],
)
async def test_included_files_cannot_be_used_to_look_elsewhere(project, hcomp, line, why):
    (project.parent / "outside.txt").write_text("private")
    write(project, {".env": "TOKEN=1", "a.v": f"{line}\nmodule a; endmodule"})
    hdl = Hdl(HdlSettings(str(hcomp)), ProjectTools(project, FakeUI()), FakeUI(), None)
    with pytest.raises(ToolError, match=why):
        await hdl.check()


# --- reading what hcomp says ----------------------------------------------------------


def test_times():
    assert femto("1.5us") == 1_500_000_000 and femto("30 ns") == 30_000_000
    assert [readable(femto(x)) for x in ("0 ns", "1500 ps", "70670 ns", "2 sec")] == [
        "0 ns", "1.5 ns", "70.67 us", "2 s",
    ]  # fmt: skip


def test_missing_libraries_are_set_apart():
    def problem(file, text):
        return Problem(file, 1, 1, True, text)

    found = [
        problem("a.vhd", "library unisim is not found"),
        problem("a.vhd", "bufg is not declared in unisim"),
        problem("a.vhd", "expected ;"),
        problem("b.vhd", "x is not declared"),
        problem("c.v", "BUFG is not a module, an interface or a program that the files declare"),
    ]
    plain, doubt, missing = unclear(found)
    assert [p.text for p in plain] == ["expected ;", "x is not declared"] and len(doubt) == 3
    assert missing == ["library unisim", "module BUFG"]


def transcript(text):
    run = Transcript(lambda name: femto("1 ns"))
    for line in text.split("\n"):
        run.take(line)
    return run


def test_what_a_run_says():
    run = transcript(
        '../../src/ieee2008/n.vhdl:1:7:@0ms:(assertion warning): NUMERIC_STD."=": metavalue\n'
        "tb.vhd:5:3:@10ns:(report note): starting\n"
        "tb.vhd:17:7:@30ns:(assertion error): q is 2, expected 1\n"
        "simulation finished @220ns"
    )
    assert [str(e) for e in run.errors] == ["30 ns, tb.vhd:17: q is 2, expected 1"]
    assert run.printed == ["starting"] and run.library == 1 and run.end == femto("220 ns")
    run = transcript(
        "ERROR: tb.v:11: n is 2\n       Time: 30  Scope: tb.u\nERROR: tb.v:12:\n"
        "       Time: 31  Scope: tb\ntb.v:14: $finish called at 50000 (1ps)"
    )
    assert [str(e) for e in run.errors] == [
        "30 ns, tb.v:11: n is 2", "31 ns, tb.v:12: the assertion failed",
    ]  # fmt: skip
    assert run.errors[0].scope == "tb.u" and run.end == femto("50 ns") and not run.printed


@pytest.mark.parametrize(
    ("line", "claims"),
    [
        ("TEST FAILED", 1), ("ERROR: q is 2", 1), ("Error in step 3", 1), ("mismatch at 4", 1),
        ("0 errors, 0 FAILED", 0), ("no errors", 0), ("Errors: 0", 0), ("PASS", 0),
        ("the ERROR response is expected", 0), ("AHB-ERROR-RESP: ok", 0),
    ],
)  # fmt: skip
def test_printed_failures(line, claims):
    assert len(transcript(line).claims) == claims


def test_a_bench_that_ends_itself_with_a_failure():
    line = "tb.vhd:9:3:@1us:(assertion failure): "
    assert transcript(line + "End of simulation").only_the_end()
    assert transcript(line + "Simulation finished OK").only_the_end()
    assert not transcript(line + "timeout").only_the_end()
    assert not transcript(line + "test finished, FAILED").only_the_end()
    assert not transcript(f"{line}stop\n{line}end of test").only_the_end()


VHDL_BENCH = """architecture a of tb is
  procedure check_equal(a, b : integer) is begin
    if a /= b then
      report "differs" severity error;
    end if;
  end procedure;
begin
  process begin  -- a time limit
    wait for 1 ms;
    report "timeout" severity failure;
  end process;
  process begin
    wait for 1 ns;
    if wide then
      assert q = x"0F" report "assert w = 1" severity error;
    end if;
    wait until done = '1';
    assert (n = 1)
      report "n" severity error;
    check_equal(n, 2);
    assert false report "over" severity note;
    wait;
  end process;
end;
"""


def test_checks_that_never_ran():
    assert [(c.line, c.runs) for c in checks_in(VHDL_BENCH, True)] == [
        (4, 3), (15, 15), (18, 18), (20, 20),
    ]  # fmt: skip
    stuck = {3: 0, 4: 0, 9: 1, 10: 0, 13: 1, 14: 1, 15: 0, 17: 1, 18: 0, 20: 0, 21: 0, 22: 0}
    assert not unfinished(VHDL_BENCH, True, 15, stuck)  # only not wanted
    assert all(unfinished(VHDL_BENCH, True, n, stuck) for n in (3, 18, 20))
    ended = stuck | {18: 1, 20: 1, 21: 1, 22: 1}
    assert not unfinished(VHDL_BENCH, True, 3, ended)
    bench = (
        "module tb;\ninitial begin #9000; $display(\"FAIL: timeout\"); $fatal; end\n"
        "initial begin\n  @(posedge done);\n  if (n !== 1)\n    $error(\"n\");\n"
        "  assert (n == 1) else $error(\"m\");\n  if (n > 2) $display(\"n is high\");\n"
        "  $finish;\nend\nendmodule"
    )  # fmt: skip
    assert [(c.line, c.runs) for c in checks_in(bench, False)] == [(6, 5), (7, 7)]
    assert unfinished(bench, False, 5, {2: 1, 4: 1, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0})


def test_names_in_a_check():
    text = 'if A = 1 and b(2) then\n  report "x is y" severity error;\nend if;\n'
    text += "assert unsigned(Q) = to_unsigned(i, 4)\n  report integer'image(z) severity error;"
    assert named_in_check(text, 2, True) == ["a", "b"]
    assert named_in_check(text, 4, True) == ["q", "i"]
    text = 'if (n !== 4\'d3 && u.k)\n  $error("%0d", z);\nassert (a == b) else $fatal(1, c);'
    assert named_in_check(text, 2, False) == ["n", "u"]
    assert named_in_check(text, 3, False) == ["a", "b"]


# --- the AI's edits -------------------------------------------------------------------


def edit(name, old, new):
    return f'@@tool edit_file\n{{"path": "{name}"}}\n@@old\n{old}\n@@new\n{new}\n@@end\n'


async def ask(project, hcomp, replies, answers=("always",), **settings):
    chat, ui = FakeChat([*replies, "Done."]), FakeUI(answers)
    agent = Agent(chat, NoMcp(), project, ui, HdlSettings(str(hcomp), **settings))
    await agent.turn("Do it")
    return chat.sent[1:], ui


TWO = {
    "a.vhd": "entity a is end;\n-- one\n-- two",
    "top.vhd": "entity top is end;\narchitecture x of top is begin u: entity work.a; end;\nBAD_OLD",
}


async def test_errors_come_with_the_result_of_an_edit(project, hcomp):
    write(project, TWO)
    calls_ = edit("a.vhd", "-- one", "BAD_NEW") + edit("a.vhd", "-- two", "x")
    (sent,), ui = await ask(project, hcomp, [calls_])
    assert "Result 2, edit_file:\na.vhd saved." in sent
    assert "Compile check of what you changed:\n1 error in a.vhd.\n" in sent
    assert "a.vhd:2:1: BAD_NEW is not declared\n    BAD_NEW\n" in sent
    assert "BAD_OLD" not in sent  # it was there before
    assert "Check a.vhd" in ui.output and len(calls(hcomp, "analyze")) == 2


async def test_new_errors_in_other_files_are_told(project, hcomp):
    write(project, TWO | {"free.txt": "1"})
    hidden = edit("top.vhd", "BAD_OLD", "-- fine") + edit("a.vhd", "-- one", "-- 1")
    sent, _ = await ask(project, hcomp, [hidden, edit("a.vhd", "entity a", "entity b")])
    assert "No errors in top.vhd, a.vhd." in sent[0]
    assert "No errors in a.vhd." in sent[1]
    assert [c for c in calls(hcomp, "analyze")[-1] if c.endswith("vhd")] == ["a.vhd", "top.vhd"]


async def test_an_edit_does_not_depend_on_the_check(project, hcomp):
    write(project, TWO | {"defs.vh": "// 1", "notes.txt": "1"})
    (hcomp.parent / "broken").touch()
    (sent,), _ = await ask(project, hcomp, [edit("a.vhd", "-- one", "-- 1")])
    assert "a.vhd saved." in sent and "It could not be done. hcomp gave no answer" in sent
    (hcomp.parent / "broken").unlink()
    (sent,), _ = await ask(project, hcomp, [edit("defs.vh", "// 1", "// 2")])
    assert "Nothing to compile in defs.vh: no other file includes it." in sent
    (sent,), _ = await ask(project, hcomp, [edit("notes.txt", "1", "2")])
    assert "Compile check" not in sent
    (sent,), _ = await ask(project, hcomp, [edit("a.vhd", "-- 1", "BAD")], check_edits=False)
    assert "Compile check" not in sent
    (sent,), _ = await ask(project, hcomp, [edit("a.vhd", "BAD", "BAD2")], answers=["no"])
    assert "Compile check" not in sent
    (sent,), _ = await ask(project, project / "gone", [edit("a.vhd", "BAD", "-- 1")])
    assert "a.vhd saved." in sent and "could not be started" in sent


async def test_check_hdl_needs_no_approval(project, hcomp):
    write(project, TWO | {"x.vhd": "library unisim;\nBAD_X"})
    check = '@@tool check_hdl\n{"files": "%s"}\n@@end'
    sent, _ = await ask(project, hcomp, [check % "a.vhd", check % "*.vhd", check % "z*"], ())
    assert "No errors in a.vhd." in sent[0]
    assert "2 errors in a.vhd, top.vhd, x.vhd." not in sent[0]
    assert "top.vhd:3:1: BAD_OLD is not declared" in sent[1]
    assert "Not in the project: library unisim." in sent[1]
    assert "Error: No VHDL or Verilog files fit that." in sent[2]


# --- test benches ---------------------------------------------------------------------

BENCH = """entity tb is
  generic (WIDTH : integer := 8);
end entity;
architecture a of tb is
begin
  process begin
    wait until done = '1';
    assert q = 1 report "q is wrong" severity error;
    wait;
  end process;
end architecture;
"""
RUN = '@@tool run_test\n{"top": "tb"}\n@@end'
FAILED = "0\n" + "".join(
    f"tb.vhd:8:5:@{n}ns:(assertion error): q is {n}\n" for n in range(10, 100, 10)
)


def says(hcomp, sim, cover=None):
    (hcomp.parent / "sim.txt").write_text(sim)
    if cover:
        lines = "".join(f"DA:{line},{times}\n" for line, times in cover.items())
        (hcomp.parent / "cover.info").write_text(f"TN:\nSF:tb.vhd\n{lines}end_of_record\n")


async def simulate(project, hcomp, sim, cover=None, bench=BENCH, run=RUN):
    write(project, {"tb.vhd": bench})
    says(hcomp, sim, cover)
    (sent,), ui = await ask(project, hcomp, [run], [None])
    return sent.partition("\n")[2].rpartition("\n\n")[0], ui


async def test_a_failed_run_in_few_words(project, hcomp):
    when = {"time_text": "10 ns", "since_text": "10 ns", "signal": "tb.q"}
    write_ = {"statement": {"file": "rtl/dut.vhd", "line": 4, "text": "q <=  q + 2;"}}
    value, was = {"bits": "10", "text": "2"}, {"value": {"bits": "00", "text": "0"}}
    node = {"signal": "tb.q", "value": value, "since_text": "10 ns", "steps_back": 0}
    answer = {"at": when | {"value": value, "before": was}, "nodes": [node | {"write": write_}]}
    (hcomp.parent / "chain.json").write_text(json.dumps(answer))
    told, ui = await simulate(project, hcomp, FAILED)
    assert told == (
        "FAILED: 9 errors in tb. The first:\n"
        "  10 ns, tb.vhd:8: q is 10\n  20 ns, tb.vhd:8: q is 20\n  30 ns, tb.vhd:8: q is 30\n"
        "  40 ns, tb.vhd:8: q is 40\n  ... and 5 more, the last: 90 ns, tb.vhd:8: q is 90\n"
        'Its whole output: read_output with {"id": 1}\n'
        "What led to the first one:\n"
        "tb.q = 2 (10) since 10 ns, set in rtl/dut.vhd:4: q <= q + 2;\n"
        "  (it changed just then; before that it was 0 (00))"
    )
    assert "Simulate tb?" in ui.output and "Files: tb.vhd" in ui.output
    assert calls(hcomp, "sim")[1][5:7] == ["--stop-time", "10000000fs"]


async def test_a_run_only_passes_if_its_checks_ran(project, hcomp):
    done = "0\ntb.vhd:9:5:@40ns:(report note): done\nsimulation finished @40ns\n"
    told, _ = await simulate(project, hcomp, done, {7: 1, 8: 1, 9: 1})
    assert told.startswith("PASSED: tb ran to its end at 40 ns with no errors.\nIts check ran.")
    told, ui = await simulate(project, hcomp, "0\n", {7: 1, 8: 0, 9: 0})
    assert told.startswith("INCOMPLETE: no error in tb, but its checks never ran:\n  tb.vhd:8:")
    assert "Simulate tb" in ui.output and "passed" not in ui.output
    told, _ = await simulate(project, hcomp, "0\n", bench=BENCH.replace("assert", "-- assert"))
    assert told.startswith("NO CHECKS: tb ran to its end, but")
    told, _ = await simulate(project, hcomp, "0\nsimulation stopped by --stop-time @5ns\n")
    assert told.startswith("NOT FINISHED: no error in tb until the stop_time ended it at 5 ns.")
    told, _ = await simulate(project, hcomp, "0\nTEST FAILED\n", {8: 1})
    assert told.startswith("FAILED: tb reported no error, but printed:\n  TEST FAILED")
    told, _ = await simulate(project, hcomp, "3\nhcomp: not supported: this\n")
    assert told.startswith("NOT RUN: hcomp cannot simulate tb: not supported: this.")
    lacks = "3\nhcomp: not supported: the object ch is not elaborated here\n"
    told, _ = await simulate(project, hcomp, lacks)
    assert "If ch is a parameter of a procedure" in told and "copy it to a variable" in told
    told, _ = await simulate(project, hcomp, "1\nghdl:error: index out of bounds\n")
    assert told == "FAILED: the run of tb broke off: index out of bounds"
    hang = '@@tool run_test\n{"top": "tb", "timeout": 1}\n@@end'
    told, _ = await simulate(project, hcomp, "hang\n", run=hang)
    assert told.startswith("NOT FINISHED: tb was still running after 1 seconds")


async def test_what_a_run_is_given(project, hcomp):
    args = '@@tool run_test\n{"top": "TB", "stop_time": "10 us", "generics": "WIDTH=4"}\n@@end'
    await simulate(project, hcomp, "0\n", run=args)
    (sim,) = calls(hcomp, "sim")
    assert sim[:9] == [
        "sim", "--std", "08", "--top", "TB", "--stop-time", "10us", "-g", "WIDTH=4",
    ]  # fmt: skip
    for bad, why in (
        ('"top": "x"', "No entity or module is named x. Test benches here: tb."),
        ('"top": "tb", "generics": "DEPTH=4"', "no generic or parameter named DEPTH"),
        ('"top": "tb", "stop_time": "10"', "a time with its unit"),
    ):
        (sent,), _ = await ask(project, hcomp, [f"@@tool run_test\n{{{bad}}}\n@@end"], ())
        assert why in sent
    write(project, {"tb.vhd": BENCH + "BAD"})
    (sent,), _ = await ask(project, hcomp, [RUN], ())
    assert "NOT RUN: 1 error in the files of tb.\ntb.vhd:12:1: BAD is not declared" in sent


async def test_a_run_that_can_write_files_always_asks(project, hcomp):
    write(project, {"tb.vhd": BENCH})
    says(hcomp, "0\n", {8: 1})
    sent, ui = await ask(project, hcomp, [RUN, RUN], ["always"])
    assert len(sent) == 2 and ui.output.count("Simulate tb?") == 1
    write(project, {"tb.vhd": BENCH.replace("begin\n  process", "file f : text\n  is out;begin\n")})
    _, ui = await ask(project, hcomp, [RUN, RUN], [None, None])
    assert ui.output.count("It opens files itself and can write them:\ntb.vhd:5: file f") == 2


# --- linking the program --------------------------------------------------------------


async def test_linking(project, hcomp, tmp_path):
    assert HdlSettings.load() == HdlSettings() and not HdlSettings.load().hcomp
    HdlSettings(str(hcomp), "93", False).save()
    assert HdlSettings.load() == HdlSettings(str(hcomp), "93", False)
    HdlSettings.file().write_text('{"hcomp": 5, "standard": "77", "new": 1}')
    assert HdlSettings.load() == HdlSettings()
    assert program_version(str(hcomp)) == "hdl-compile 0.0.0 (fake)"
    other = tmp_path / "other"
    other.write_text("")
    for bad in ("hcomp", str(tmp_path / "gone"), str(other), sys.executable):
        with pytest.raises(ValueError):
            program_version(bad)
    assert not has_server(str(hcomp))
    (hcomp.parent / "server").touch()
    assert has_server(str(hcomp))
    async with McpTools(tmp_path / "none.json", project, FakeUI(), str(hcomp)) as mcp:
        assert set(mcp.tools) == {"mcp:hcomp:add", "mcp:hcomp:fail"} and mcp.connected == 1


def test_only_a_linked_program_is_offered(project, hcomp):
    assert "check_hdl" not in Agent(FakeChat([]), NoMcp(), project, FakeUI()).tools
    agent = Agent(FakeChat([]), NoMcp(), project, FakeUI(), HdlSettings(str(hcomp)))
    assert "- check_hdl:" in agent._tool_list(4000) and "- run_test:" in agent._tool_list(4000)


# --- with the real program ------------------------------------------------------------

real = pytest.mark.skipif(not os.environ.get("HCOMP"), reason="HCOMP is not set")
COUNTER = """library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all;
entity counter is
  port (clk, rst : in std_logic; q : out unsigned(3 downto 0));
end entity;
architecture rtl of counter is
  signal count : unsigned(3 downto 0);
begin
  process (clk) begin
    if rising_edge(clk) then
      if rst = '1' then count <= (others => '0');
      else
        count <= count + 2;
      end if;
    end if;
  end process;
  q <= count;
end architecture;
"""
COUNTER_BENCH = """library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all;
entity counter_tb is end entity;
architecture sim of counter_tb is
  signal clk : std_logic := '0'; signal rst : std_logic := '1'; signal q : unsigned(3 downto 0);
begin
  dut : entity work.counter port map (clk, rst, q);
  clk <= not clk after 5 ns;
  process begin
    wait for 22 ns; rst <= '0';
    for i in 1 to 3 loop
      wait until falling_edge(clk);
      assert q = i report "q is " & integer'image(to_integer(q)) severity error;
    end loop;
    std.env.finish;
  end process;
end architecture;
"""
VERILOG = {
    "count.v": "module count(input clk, output reg [3:0] n);\n  initial n = 0;\n"
    "  always @(posedge clk) n <= n + 2;\nendmodule\n",
    "count_tb.v": "`timescale 1ns/1ps\nmodule count_tb;\n  reg clk = 0; wire [3:0] n;\n"
    "  count dut(clk, n);\n  always #5 clk = ~clk;\n  initial begin\n    #12;\n"
    '    if (n !== 1)\n      $error("n is %0d", n);\n    $finish;\n  end\nendmodule\n',
}


async def real_run(project, top):
    run = f'@@tool run_test\n{{"top": "{top}"}}\n@@end'
    (sent,), _ = await ask(project, os.environ["HCOMP"], [run], [None])
    return sent


@real
async def test_real_vhdl(project):
    write(project, {"rtl/counter.vhd": COUNTER, "tb/counter_tb.vhd": COUNTER_BENCH})
    sent = await real_run(project, "counter_tb")
    assert (
        "FAILED: 3 errors in counter_tb. The first:\n  30 ns, tb/counter_tb.vhd:12: q is 2" in sent
    )
    assert "rtl/counter.vhd:12: count <= count + 2;" in sent
    fix = edit("rtl/counter.vhd", "count + 2", "count + 1")
    sent, _ = await ask(project, os.environ["HCOMP"], [fix])
    assert "No errors in rtl/counter.vhd." in sent[0]
    sent = await real_run(project, "counter_tb")
    assert "PASSED: counter_tb ran to its end at 50 ns with no errors.\nIts check ran." in sent
    broken = edit("rtl/counter.vhd", "count + 1", "cont + 1")
    sent, _ = await ask(project, os.environ["HCOMP"], [broken])
    assert "rtl/counter.vhd:12:18: cont is not declared" in sent[0]


@real
async def test_real_verilog(project):
    write(project, VERILOG)
    sent = await real_run(project, "count_tb")
    assert "FAILED: 1 error in count_tb. The first:\n  12 ns, count_tb.v:9: n is 2" in sent
    assert "count_tb.n = 2 (0010) since 5 ns, set in count.v:3: n <= n + 2;" in sent


@real
async def test_real_bench_that_waits_for_ever(project):
    write(
        project,
        {
            "tb.vhd": BENCH.replace(
                "begin\n  p", "  signal done : bit; signal q : integer := 1;\nbegin\n  p", 1
            )
        },
    )
    assert "INCOMPLETE: no error in tb, but its checks never ran:" in await real_run(project, "tb")


def test_source_reading():
    text = "configuration c of e is end; package body b is end; package g is new x; -- entity n is"
    source = read_source("a.vhd", text)
    assert source.units == {"c", "g"} and source.parts == {"b"} and source.tops == {"c"}
    source = read_source("a.sv", "virtual interface i; module automatic m; interface class k;")
    assert source.units == {"m"} and source.tops == {"m"}
