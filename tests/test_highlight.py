from pathlib import Path

import pytest

from wild_harness.highlight import LANGUAGES, language_for


def colors(name, *lines):
    """Return {text: colour} for the coloured parts of some lines."""
    language, state, out = language_for(Path(name)), -1, {}
    for line in lines:
        spans, state = language.spans(line, state)
        out |= {line[a : a + n].strip(): color for a, n, color in spans}
    return out


@pytest.mark.parametrize(
    "file, name",
    [
        ("a.vhd", "VHDL"), ("A.VHDL", "VHDL"), ("a.v", "Verilog"), ("a.svh", "SystemVerilog"),
        ("a.tcl", "Tcl"), ("a.do", "ModelSim DO"), ("a.xdc", "Constraints"),
        ("a.qsf", "Constraints"), ("a.ucf", "UCF constraints"), ("a.py", "Python"),
        ("a.c", "C"), ("a.h", "C"), ("a.cpp", "C++"), ("a.json", "JSON"), ("a.xpr", "XML"),
        ("Makefile", "Makefile"), ("modelsim.ini", "INI"), ("a.mif", "Memory contents"),
        ("a.yml", "YAML"), ("notes", "Plain text"),
    ],
)  # fmt: skip
def test_file_types(file, name):
    assert language_for(Path(file)).name == name


def test_vhdl():
    c = colors("a.vhd", "Signal a : STD_LOGIC := '1'; -- \"x\"", 'if clk\'event and v = x"FF" then')
    assert c["Signal"] == c["then"] == "keyword" and c["STD_LOGIC"] == "type"
    assert c["'1'"] == c['x"FF"'] == "string" and c['-- "x"'] == "comment"
    assert c["'event"] == "special"
    assert colors("a.vhd", 'report "a -- b";')['"a -- b"'] == "string"


def test_verilog():
    c = colors("a.sv", "always_ff @(posedge clk) q <= 8'hFF; // x", "`include $display")
    assert c["always_ff"] == "keyword" and c["8'hFF"] == "number" and c["// x"] == "comment"
    assert c["`include"] == c["$display"] == "special"


def test_blocks_run_over_lines():
    c = colors("a.c", "int a; /* one", "two", "end */ int b = 0x1F;")
    assert c["/* "] == "comment" if "/* " in c else c["two"] == "comment"
    assert c["int"] == "type" and c["0x1F"] == "number"
    c = colors("a.py", 'x = """a', "def", '""" + str(1)')
    assert c["def"] == "string" and c["str"] == "type"


def test_tcl_family():
    c = colors("a.do", "vsim -voptargs=+acc work.tb ;# go", "run $T; set x {#notcomment}")
    assert c["vsim"] == c["run"] == "type" and c["-voptargs"] == c["$T"] == "special"
    assert c["# go"] == "comment" and c["set"] == "keyword" and "#notcomment" not in c
    c = colors("a.xdc", "set_property PACKAGE_PIN E3 [get_ports clk]", "# note")
    assert c["set_property"] == c["get_ports"] == "type" and c["# note"] == "comment"


def test_other_files():
    assert colors("a.json", '{"k": "v", "n": 1}') == {
        '"k"': "keyword", '"v"': "string", '"n"': "keyword", "1": "number",
    }  # fmt: skip
    c = colors("a.xpr", '<File Path="a.vhd"> <!-- x', "y --> </File>")
    assert c["<File"] == "keyword" and c["Path"] == "special" and c['"a.vhd"'] == "string"
    c = colors("a.coe", "memory_radix=16; note", "00 FF")
    assert c["00"] == "number"
    c = colors("Makefile", "all: $(OBJ) # x")
    assert c["all"] == "type" and c["$(OBJ)"] == "special" and c["# x"] == "comment"


def test_no_language_hangs_or_overlaps():
    line = "a'b\"c`$#--//*;[{<!-- 'x' 12'hz \\ é 😀 " * 40
    for language in LANGUAGES:
        for state in range(-1, len(language.blocks)):
            spans, _ = language.spans(line, state)
            end = 0
            for start, length, _ in spans:
                assert start >= end
                end = start + length
