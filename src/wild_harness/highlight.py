"""Syntax highlighting for FPGA projects.

Each language is one regular expression whose named groups are colours. It is matched left
to right, so a comment marker inside a string stays a string, and the reverse.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat

from .theme import C


@dataclass
class Language:
    key: str
    name: str
    suffixes: str  # file name endings, separated by spaces
    comment: str = ""  # what starts a line comment, for Ctrl+/
    indent: int = 4
    rules: list[tuple[str, str]] = field(default_factory=list)  # (colour, pattern), in order
    blocks: list[tuple[str, str, str]] = field(default_factory=list)  # (colour, start, end)
    words: dict[str, str] = field(default_factory=dict)  # colour -> words
    word: str = r"[A-Za-z_]\w*"
    ignore_case: bool = False

    def __post_init__(self) -> None:
        self.lookup = {
            (w.lower() if self.ignore_case else w): color
            for color, words in self.words.items()
            for w in words.split()
        }
        parts = [f"(?P<b{i}>{start})" for i, (_, start, _) in enumerate(self.blocks)]
        parts += [f"(?P<r{i}>{pattern})" for i, (_, pattern) in enumerate(self.rules)]
        parts.append(f"(?P<word>{self.word})")
        self.pattern = re.compile("|".join(parts), re.IGNORECASE if self.ignore_case else 0)
        self.ends = [re.compile(end) for _, _, end in self.blocks]

    def spans(self, text: str, state: int) -> tuple[list[tuple[int, int, str]], int]:
        """Return (start, length, colour) spans and the block still open at the end (or -1)."""
        out, position = [], 0
        while True:
            if state >= 0:  # inside a block that began earlier
                end = self.ends[state].search(text, position)
                stop = end.end() if end else len(text)
                out.append((position, stop - position, self.blocks[state][0]))
                if not end:
                    return out, state
                position, state = stop, -1
            match = self.pattern.search(text, position)
            if not match:
                return out, -1
            kind, start, stop = match.lastgroup, match.start(), match.end()
            if kind.startswith("b"):
                index = int(kind[1:])
                out.append((start, stop - start, self.blocks[index][0]))
                state = index
            elif kind.startswith("r"):
                out.append((start, stop - start, self.rules[int(kind[1:])][0]))
            else:
                word = match[0].lower() if self.ignore_case else match[0]
                if color := self.lookup.get(word):
                    out.append((start, stop - start, color))
            position = stop if stop > start else stop + 1


STRING = ("string", r'"(?:[^"\\]|\\.)*"?')
C_BLOCK = ("comment", r"/\*", r"\*/")
C_NUMBER = ("number", r"\b(?:0[xX][\da-fA-F']+|0[bB][01']+|\d[\d']*(?:\.\d*)?(?:[eE][+-]?\d+)?)\w*")

VERILOG = """always always_comb always_ff always_latch and assert assign assume automatic before begin
 bind bins break buf case casex casez class clocking config const constraint continue cover
 covergroup coverpoint cross deassign default defparam disable dist do edge else end endcase
 endclass endclocking endconfig endfunction endgenerate endgroup endinterface endmodule endpackage
 endprimitive endprogram endproperty endsequence endspecify endtable endtask export extends extern
 final for force foreach forever fork function generate genvar if iff import initial inside
 instance interface join join_any join_none local localparam modport module nand negedge new nor not
 or package parameter posedge primitive priority program property protected pull0 pull1 rand randc
 randcase release repeat return sequence solve specify static super table task this throughout
 timeprecision timeunit typedef unique unique0 until virtual wait while with within xnor xor null"""
VERILOG_TYPES = """bit byte chandle enum event inout input int integer logic longint output packed
 real realtime ref reg shortint shortreal signed string struct supply0 supply1 tagged time tri tri0
 tri1 triand trior trireg type union unsigned uwire var void wand wire wor"""
CPP = """alignas alignof asm auto break case catch class concept const const_cast consteval constexpr
 constinit continue co_await co_return co_yield decltype default delete do dynamic_cast else enum
 explicit export extern false final for friend goto if inline mutable namespace new noexcept nullptr
 operator override private protected public register reinterpret_cast requires restrict return sizeof
 static static_assert static_cast struct switch template this thread_local throw true try typedef
 typeid typename union using virtual volatile while NULL"""
CPP_TYPES = """bool char char8_t char16_t char32_t double float int long short signed unsigned void
 wchar_t size_t ssize_t ptrdiff_t int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t
 intptr_t uintptr_t u8 u16 u32 u64 s8 s16 s32 s64 _Bool"""
TCL = """after append apply array break catch cd close concat continue dict else elseif eof error eval
 exec exit expr file finally flush for foreach format gets glob global if incr info join lappend
 lassign lindex linsert list llength load lrange lreplace lsearch lset lsort namespace on open
 package proc puts pwd read regexp regsub rename return scan seek set socket source split string
 subst switch then throw time trap try unset update uplevel upvar variable vwait while"""
MODELSIM = """add bp configure coverage delete describe do echo examine force log mem noforce onbreak
 onerror onfinish property quietly quit radix restart resume run search transcript vcd vcom vcover
 vdel vdir view vlib vlog vmap vopt vsim wave when write"""
VENDOR = """add_files all_clocks all_inputs all_outputs all_registers assign_package_pin
 close_design close_project connect_bd_intf_net connect_bd_net create_bd_cell create_bd_design
 create_bd_port create_clock create_fileset create_generated_clock create_ip create_project
 create_pblock current_design current_instance current_project derive_clock_uncertainty
 derive_pll_clocks execute_flow execute_module generate_target get_bd_cells get_cells get_clocks
 get_files get_filesets get_hw_devices get_ips get_iobanks get_nets get_nodes get_package_pins
 get_pblocks get_pins get_ports get_property get_registers get_runs group_path import_files
 launch_runs open_hw_manager open_project open_run opt_design phys_opt_design place_design
 post_message project_close project_new program_hw_devices read_checkpoint read_ip read_verilog
 read_vhdl read_xdc report_clocks report_drc report_power report_timing report_timing_summary
 report_utilization resize_pblock route_design set_bus_skew set_clock_groups set_clock_latency
 set_clock_uncertainty set_disable_timing set_false_path set_global_assignment set_input_delay
 set_input_jitter set_instance_assignment set_io set_load set_location_assignment set_max_delay
 set_min_delay set_multicycle_path set_operating_conditions set_output_delay set_parameter
 set_property set_units synth_design synth_ip update_compile_order wait_on_run write_bitstream
 write_checkpoint write_hwdef write_verilog write_vhdl"""


def _tcl(key: str, name: str, suffixes: str) -> Language:
    return Language(
        key, name, suffixes, "#", 2,
        rules=[
            ("comment", r"^\s*#.*|(?<=;)\s*#.*"),
            STRING,
            ("special", r"\$(?:\{[^}]*\}|[\w:]+)"),
            ("special", r"(?<=[\s\[{])-[A-Za-z_]\w*"),
            ("number", r"(?<![\w.])(?:0x[\da-fA-F]+|\d+(?:\.\d+)?)(?![\w.])"),
        ],
        words={"keyword": TCL, "type": MODELSIM + VENDOR},
    )  # fmt: skip


LANGUAGES = [
    Language(
        "vhdl", "VHDL", ".vhd .vhdl .vht .vho", "--", 2,
        rules=[
            ("comment", r"--.*"),
            ("string", r'\b\d*[us]?[box]"[^"]*"?|"(?:[^"]|"")*"?'),
            # A quote after a name is an attribute (clk'event), not a character.
            ("string", r"(?<![\w)\]])'[^']'"),
            ("special", r"(?<=[\w)\]])'[a-z_]\w*"),
            ("number", r"\b\d[\d_]*(?:#[\da-f_.]+#|\.\d[\d_]*)?(?:e[+-]?\d+)?\b"),
        ],
        blocks=[C_BLOCK],
        words={
            "keyword": """abs access after alias all and architecture array assert assume
 assume_guarantee attribute begin block body buffer bus case component configuration constant
 context cover default disconnect downto else elsif end entity exit fairness file for force function
 generate generic group guarded if impure in inertial inout is label library linkage literal loop
 map mod nand new next nor not null of on open or others out package parameter port postponed
 procedure process property protected pure range record register reject release rem report restrict
 return rol ror select sequence severity signal shared sla sll sra srl strong subtype then to
 transport type unaffected units until use variable vmode vprop vunit wait when while with xnor
 xor""",
            "type": """bit bit_vector boolean character ieee integer line natural numeric_std
 numeric_std_unsigned positive real sfixed signed std std_logic std_logic_1164 std_logic_textio
 std_logic_vector std_ulogic std_ulogic_vector string text textio time ufixed unsigned work
 delay_length math_real""",
            "special": "rising_edge falling_edge to_integer to_unsigned to_signed resize true false",
        },
        ignore_case=True,
    ),
    *(
        Language(
            "verilog", name, suffixes, "//", 2,
            rules=[
                ("comment", r"//.*"),
                STRING,
                ("special", r"`\w+|\$\w+"),
                ("number", r"(?:\b\d[\d_]*)?'[sS]?[bodhBODH]\s*[\da-fA-FxXzZ?_]+|'[01xXzZ]\b"),
                ("number", r"\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?(?:[munpf]?s)?\b"),
            ],
            blocks=[C_BLOCK],
            words={"keyword": VERILOG, "type": VERILOG_TYPES},
        )
        for name, suffixes in (("Verilog", ".v .vh .vo"), ("SystemVerilog", ".sv .svh .svp"))
    ),
    _tcl("tcl", "Tcl", ".tcl .tk"),
    _tcl("tcl", "ModelSim DO", ".do"),
    _tcl("constraints", "Constraints", ".xdc .sdc .fdc .pdc .pcf .qsf .qpf .lpf"),
    Language(
        "constraints", "UCF constraints", ".ucf .ncf", "#", 2,
        rules=[("comment", r"#.*"), STRING, ("number", r"\b\d+(?:\.\d+)?\b")],
        words={"keyword": """net inst timespec timegrp pin area_group config loc iostandard period
 offset in out before after slew drive pullup pulldown keep tnm tnm_net high low ns ps mhz from to
 tig fast slow diff_term""", "type": "lvcmos33 lvcmos25 lvcmos18 lvcmos15 lvttl lvds_25 lvds_33"},
        ignore_case=True,
    ),
    Language(
        "python", "Python", ".py .pyw .pyi", "#",
        rules=[
            ("comment", r"#.*"),
            ("string", r"""[rRbBfFuU]{0,2}(?:"(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?)"""),
            ("special", r"^\s*@[\w.]+"),
            ("number", r"\b(?:0[xX][\da-fA-F_]+|0[bB][01_]+|\d[\d_]*(?:\.\d*)?(?:[eE][+-]?\d+)?j?)"),
        ],
        blocks=[
            ("string", r'[rRbBfFuU]{0,2}"""', r'(?<!\\)"""'),
            ("string", r"[rRbBfFuU]{0,2}'''", r"(?<!\\)'''"),
        ],
        words={
            "keyword": """False None True and as assert async await break case class continue def del
 elif else except finally for from global if import in is lambda match nonlocal not or pass raise
 return try while with yield""",
            "type": """bool bytearray bytes complex dict float frozenset int list object set str tuple
 type Exception""",
            "special": """self cls print len range open enumerate zip map filter sorted super isinstance
 getattr setattr hasattr min max sum abs any all input repr""",
        },
    ),
    *(
        Language(
            "c", name, suffixes, "//",
            rules=[
                ("comment", r"//.*"),
                ("special", r"^\s*#\s*\w+(?:\s*<[^>]*>)?"),
                ("string", r"""(?:u8|[uUL])?(?:"(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)+')"""),
                C_NUMBER,
            ],
            blocks=[C_BLOCK],
            words={"keyword": CPP, "type": CPP_TYPES},
        )
        for name, suffixes in (("C", ".c .h"), ("C++", ".cpp .cc .cxx .hpp .hh .hxx .ino"))
    ),
    Language(
        "json", "JSON", ".json .bd .hwh_json", "", 2,
        rules=[
            ("keyword", r'"(?:[^"\\]|\\.)*"(?=\s*:)'), STRING,
            ("number", r"-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"),
        ],
        words={"special": "true false null"},
    ),
    Language(
        "xml", "XML", ".xml .xpr .xci .hwh .xsd .html .htm .svg", "", 2,
        rules=[
            ("keyword", r"</?[\w:.-]+|/?>|\?>|<\?[\w-]+"),
            ("special", r"[\w:.-]+(?=\s*=\s*[\"'])"),
            ("string", r"""(?<==)\s*(?:"[^"]*"?|'[^']*'?)"""),
        ],
        blocks=[("comment", r"<!--", r"-->")],
    ),
    Language(
        "yaml", "YAML", ".yaml .yml .core", "#", 2,
        rules=[
            ("comment", r"(?:^|(?<=\s))#.*"),
            ("keyword", r"(?:^|(?<=[\s-]))[\w./-]+(?=\s*:(?:\s|$))"),
            ("string", r"""\"(?:[^"\\]|\\.)*"?|'[^']*'?"""),
            ("number", r"(?<![\w.-])-?\d+(?:\.\d+)?(?![\w.])"),
        ],
        words={"special": "true false null yes no on off"},
    ),
    Language(
        "ini", "INI", ".ini .toml .cfg .mpf", "#",
        rules=[
            ("comment", r"^\s*[#;].*|(?<=\s)#.*"),
            ("special", r"^\s*\[+[^\]]*\]+"),
            ("keyword", r"^\s*[\w.-]+(?=\s*=)"),
            STRING,
            ("number", r"\b\d+(?:\.\d+)?\b"),
        ],
    ),
    Language(
        "make", "Makefile", "makefile gnumakefile .mk .mak", "#",
        rules=[
            ("comment", r"(?<!\\)#.*"),
            ("special", r"\$[({][^)}]*[)}]|\$[@<^*?%$]"),
            ("type", r"^[^\s:=#][^:=#]*(?=:(?!=))"),
            STRING,
        ],
        words={"keyword": """ifeq ifneq ifdef ifndef else endif include define endef export unexport
 override vpath"""},
    ),
    Language(
        "memory", "Memory contents", ".mem .hex .coe .mif", "",
        rules=[
            ("comment", r"//.*|--.*|;.*(?=$)(?<!;)|^\s*;.*"),
            ("special", r"@[\da-fA-F]+|[\da-fA-F]+(?=\s*:)"),
            ("number", r"\b[\da-fA-FxXzZ_]+\b"),
        ],
        word=r"[A-Za-z_]{3,}",
    ),
]  # fmt: skip
PLAIN = Language("text", "Plain text", ".txt .md .log .rpt")


def language_for(path: Path) -> Language:
    name = path.name.lower()
    for language in LANGUAGES:
        for ending in language.suffixes.split():
            if name.endswith(ending) if ending.startswith(".") else name == ending:
                return language
    return PLAIN


class Highlighter(QSyntaxHighlighter):
    def __init__(self, document, language: Language) -> None:
        super().__init__(document)
        self.language = language
        self.formats = {}
        for name in ("keyword", "type", "string", "comment", "number", "special"):
            self.formats[name] = QTextCharFormat()
            self.formats[name].setForeground(QColor(C[name]))
        self.formats["comment"].setFontItalic(True)

    def highlightBlock(self, text: str) -> None:
        if len(text) > 5000:  # generated one-line files would make typing slow
            return
        spans, state = self.language.spans(text, self.previousBlockState())
        # Qt counts UTF-16 units; Python counts characters.
        wide = any(ord(c) > 0xFFFF for c in text)
        for start, length, color in spans:
            if wide:
                end = len(text[: start + length].encode("utf-16-le")) // 2
                start = len(text[:start].encode("utf-16-le")) // 2
                length = end - start
            self.setFormat(start, length, self.formats[color])
        self.setCurrentBlockState(state)
