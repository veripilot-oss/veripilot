"""Tests for core/ (project loader). Verilator tests are skipped when it is missing."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import Project, load_project, tomlmini
from lint.linter import _get_verilator_base_cmd
from core.project import order_sources, parse_filelist

REPO = Path(__file__).resolve().parent.parent
EXAMPLES = REPO / "examples"


def _have_verilator():
    try:
        from regress import runner
        return runner.verilator_version() == runner.REQUIRED_VERILATOR
    except Exception:
        return False


needs_verilator = pytest.mark.skipif(not _have_verilator(), reason="needs Verilator 5.034")

PKG = "package uart_pkg;\n  localparam BAUD_DIV = 4;\nendpackage\n"
TX = ('`include "defs.vh"\nmodule uart_tx(input clk, input rst, output reg [`W-1:0] q);\n'
      '  always @(posedge clk) if (rst) q <= 0; else q <= q + uart_pkg::BAUD_DIV;\nendmodule\n')
TOP = ("module uart_top(input clk, input rst, output [`W-1:0] q);\n"
       "  uart_tx u(.clk(clk), .rst(rst), .q(q));\nendmodule\n")
TB = ('`include "defs.vh"\nmodule tb_uart;\n  reg clk=0, rst=1; wire [`W-1:0] q;\n'
      "  uart_top d(.clk(clk), .rst(rst), .q(q));\n  always #5 clk = ~clk;\n"
      '  initial begin #12 rst=0; #100;\n    if (q != 0) $display("PASS"); else $display("FAIL");\n'
      "    $finish; end\nendmodule\n")


@pytest.fixture
def uart(tmp_path):
    """A multi-file project: package, header, defines, testbench; sources listed out of order."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "inc").mkdir()
    (tmp_path / "tb").mkdir()
    (tmp_path / "rtl" / "uart_top.sv").write_text("`include \"defs.vh\"\n" + TOP)
    (tmp_path / "rtl" / "uart_tx.sv").write_text(TX)
    (tmp_path / "rtl" / "uart_pkg.sv").write_text(PKG)
    (tmp_path / "inc" / "defs.vh").write_text("`define W 8\n")
    (tmp_path / "tb" / "tb_uart.sv").write_text(TB)
    (tmp_path / "veripilot.toml").write_text(
        'name = "uart"\ntop = "uart_top"\n'
        'sources = ["rtl/uart_top.sv", "rtl/uart_tx.sv", "rtl/uart_pkg.sv"]\n'
        'include_dirs = ["inc"]\ntestbench = ["tb/tb_uart.sv"]\n\n[defines]\nSIM = true\nDEPTH = 4\n')
    return tmp_path


# ---- manifest reader -------------------------------------------------------------------

def test_tomlmini_subset_matches_real_parser_semantics():
    text = ('# c\nname = "x" # trailing\nn = 3\nflag = true\n'
            'list = [\n  "a",  # one\n  "b#c",\n]\nempty = []\n\n[defines]\nSIM = true\nW = 8\n')
    got = tomlmini._loads_subset(text)
    assert got == {"name": "x", "n": 3, "flag": True, "list": ["a", "b#c"], "empty": [],
                   "defines": {"SIM": True, "W": 8}}
    if tomlmini._toml is not None:
        assert tomlmini._toml.loads(text) == got


def test_tomlmini_rejects_garbage():
    with pytest.raises(ValueError):
        tomlmini._loads_subset("not a line")
    with pytest.raises(ValueError):
        tomlmini._loads_subset("a = [1,\n")


# ---- one-file layout -------------------------------------------------------------------

@pytest.mark.parametrize("name", ["fifo", "spi", "timer"])
def test_one_file_layout_is_a_project_of_one_file(name):
    p = load_project(EXAMPLES / name)
    assert p.sources == p.editable == [f"examples/{name}/buggy/{name}.v"]
    assert p.testbench == [f"examples/{name}/tb_{name}.v"]
    assert list(p.files) == p.sources + p.testbench
    assert (p.top, p.testbench_top) == (name, f"tb_{name}")
    assert p.files[p.sources[0]] == (EXAMPLES / name / "buggy" / f"{name}.v").read_text()


def test_golden_variant_and_alternate_testbench():
    p = load_project(EXAMPLES / "fifo", variant="golden", testbench="tb_fifo_flaky")
    assert p.sources == ["examples/fifo/golden/fifo.v"]
    assert p.testbench == ["examples/fifo/tb_fifo_flaky.v"]
    assert p.testbench_top == "tb_fifo_flaky"


def test_missing_design_is_an_error():
    with pytest.raises(FileNotFoundError):
        load_project(EXAMPLES / "fifo", variant="nope")
    with pytest.raises(FileNotFoundError):
        load_project(EXAMPLES / "does_not_exist")


def test_file_keys_match_the_keys_used_in_results_json():
    doc = json.loads((EXAMPLES / "results.example.json").read_text())
    p = load_project(EXAMPLES / "fifo")
    for section, rows in (("lint", "warnings"), ("autofix", "attempts")):
        for row in doc[section][rows]:
            if row["design"] == "fifo":
                assert row["file"] in p.files


# ---- multi-file manifests --------------------------------------------------------------

def test_manifest_project(uart):
    p = load_project(uart)               # directory holding veripilot.toml
    assert p.name == "uart" and p.top == "uart_top" and p.testbench_top == "tb_uart"
    assert p.repo_root == uart.resolve()
    # the package is moved before uart_tx, the only file that uses it
    assert p.sources == ["rtl/uart_top.sv", "rtl/uart_pkg.sv", "rtl/uart_tx.sv"]
    assert list(p.files) == p.sources + ["inc/defs.vh", "tb/tb_uart.sv"]
    assert p.headers == ["inc/defs.vh"]
    assert p.editable == p.sources + p.headers          # never the testbench
    assert p.testbench == ["tb/tb_uart.sv"]
    assert p.include_dirs == ["inc"]
    assert p.defines == {"SIM": None, "DEPTH": "4"}
    assert p.lint_options()["sources"] == p.sources
    assert load_project(uart / "veripilot.toml").files == p.files


def test_filelist(tmp_path):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "a.v").write_text("module a; endmodule\n")
    (tmp_path / "rtl" / "b.v").write_text("module b; a x(); endmodule\n")
    (tmp_path / "files.f").write_text("// list\n+incdir+rtl\n+define+X=2+Y\nrtl/a.v\nrtl/b.v # b\n")
    (tmp_path / "veripilot.toml").write_text('filelist = "files.f"\ntop = "b"\n')
    p = load_project(tmp_path)
    assert p.sources == ["rtl/a.v", "rtl/b.v"] and p.include_dirs == ["rtl"]
    assert p.defines == {"X": "2", "Y": None}
    assert p.testbench == [] and p.testbench_top is None


def test_filelist_cycle_and_bad_option(tmp_path):
    (tmp_path / "a.f").write_text("-f a.f\n")
    with pytest.raises(ValueError):
        parse_filelist(tmp_path / "a.f")
    (tmp_path / "b.f").write_text("-y lib\n")
    with pytest.raises(ValueError):
        parse_filelist(tmp_path / "b.f")


def test_manifest_errors(tmp_path):
    (tmp_path / "veripilot.toml").write_text('top = "x"\n')
    with pytest.raises(ValueError, match="no sources"):
        load_project(tmp_path)
    (tmp_path / "veripilot.toml").write_text('sources = ["missing.v"]\n')
    with pytest.raises(FileNotFoundError):
        load_project(tmp_path)
    (tmp_path / "veripilot.toml").write_text('sources = ["/etc/passwd"]\n')
    with pytest.raises(ValueError, match="relative"):
        load_project(tmp_path)
    (tmp_path / "veripilot.toml").write_text('sources = ["../x.v"]\n')
    (tmp_path.parent / "x.v").write_text("module x; endmodule\n")
    with pytest.raises(ValueError, match="outside"):
        load_project(tmp_path)


def test_package_ordering():
    t = {"a.sv": "module a; import p::*; endmodule", "p.sv": "package p; endpackage",
         "q.sv": "package q; localparam X = p::Y; endpackage", "z.sv": "module z; endmodule"}
    assert order_sources(t) == ["p.sv", "a.sv", "q.sv", "z.sv"]
    assert order_sources({"x.sv": "// p::Y\nmodule x; endmodule", "p.sv": "package p; endpackage"}) \
        == ["x.sv", "p.sv"]                          # a comment is not a use
    cyc = {"a.sv": "package a; localparam X = b::Y; endpackage",
           "b.sv": "package b; localparam Y = a::X; endpackage"}
    with pytest.raises(ValueError, match="circular"):
        order_sources(cyc)


# ---- write_to --------------------------------------------------------------------------

def test_write_to_writes_every_file_under_its_key(uart, tmp_path_factory):
    p = load_project(uart)
    out = tmp_path_factory.mktemp("scratch")
    w = p.write_to(out)
    for key, text in p.files.items():
        assert (out / key).read_text() == text
        assert w.paths[key] == out / key
    assert (w.sources, w.testbench, w.top, w.testbench_top) == (p.sources, p.testbench, "uart_top", "tb_uart")


def test_write_to_patched_copy_leaves_original_alone(uart, tmp_path_factory):
    p = load_project(uart)
    key = "rtl/uart_tx.sv"
    before = (uart / key).read_text()
    out = tmp_path_factory.mktemp("scratch")
    p.write_to(out, files={key: "// patched\n"})
    assert (out / key).read_text() == "// patched\n"
    assert (uart / key).read_text() == before and p.files[key] == before


def test_write_to_refuses_testbench_and_unknown_files(uart, tmp_path_factory):
    p = load_project(uart)
    out = tmp_path_factory.mktemp("scratch")
    with pytest.raises(ValueError, match="not editable"):
        p.write_to(out, files={"tb/tb_uart.sv": "x"})
    with pytest.raises(ValueError, match="unknown"):
        p.write_to(out, files={"rtl/nope.sv": "x"})


def test_build_args(uart, tmp_path_factory):
    w = load_project(uart).write_to(tmp_path_factory.mktemp("s"))
    args = w.build_args("obj")
    assert args[args.index("--top-module") + 1] == "tb_uart"
    assert "-Iinc" in args and "+define+SIM" in args and "+define+DEPTH=4" in args
    assert args[-4:] == ["rtl/uart_top.sv", "rtl/uart_pkg.sv", "rtl/uart_tx.sv", "tb/tb_uart.sv"]
    no_tb = load_project(EXAMPLES / "fifo").write_to(tmp_path_factory.mktemp("s"))
    no_tb.testbench = []
    with pytest.raises(ValueError):
        no_tb.build_args("obj")


# ---- with Verilator --------------------------------------------------------------------

def _build_and_run(w, mdir):
    res = subprocess.run(list(_get_verilator_base_cmd()) + w.build_args(mdir), cwd=w.dir, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return subprocess.run([str(w.exe(mdir))], cwd=w.dir, capture_output=True, text=True).stdout


@needs_verilator
def test_golden_fifo_builds_from_scratch_dir_and_passes(tmp_path):
    w = load_project(EXAMPLES / "fifo", variant="golden").write_to(tmp_path / "s")
    assert "PASS" in _build_and_run(w, tmp_path / "obj")


@needs_verilator
def test_multi_file_project_builds_and_lints_with_matching_file_keys(uart, tmp_path):
    from lint.project import lint_fn
    p = load_project(uart)
    w = p.write_to(tmp_path / "s")
    assert _build_and_run(w, tmp_path / "obj").splitlines()[0].startswith("PASS")
    for rule, file, line in lint_fn(p.files, **p.lint_options()):
        assert file in p.files and line >= 1


@needs_verilator
def test_lint_file_keys_for_one_file_layout_match_project_keys():
    from lint.project import lint_project
    p = load_project(EXAMPLES / "fifo")
    found = lint_project({"files": p.files, **p.lint_options()})
    assert found and all(f["file"] == p.sources[0] for f in found)


# ---- examples/uart/veripilot.toml: the shipped multi-file project ------------------------------

def _run_files(proj, tmp_path, files=None):
    w = proj.write_to(tmp_path / "src", files=files)
    mdir = tmp_path / "obj"
    cmd = _get_verilator_base_cmd() + w.build_args(mdir)
    assert subprocess.run(cmd, cwd=w.dir, capture_output=True, text=True).returncode == 0
    out = subprocess.run([str(w.exe(mdir))], cwd=w.dir, capture_output=True, text=True).stdout
    return [ln for ln in out.splitlines() if ln.startswith(("PASS", "FAIL"))]


def test_examples_uart_manifest_keys_match_benchmark_manifest():
    import yaml
    proj = load_project(EXAMPLES / "uart")
    assert (proj.name, proj.top, proj.testbench_top) == ("uart", "uart", "tb_uart")
    entry = yaml.safe_load((REPO / "benchmarks" / "manifest.yaml").read_text())["designs"]["uart"]
    assert proj.sources == entry["files"]
    assert proj.testbench == [entry["golden_dir"] + "/tb_uart.v"]
    assert proj.editable == proj.sources  # the testbench is never editable


@needs_verilator
@pytest.mark.skipif(shutil.which("patch") is None, reason="needs the patch tool")
def test_examples_uart_golden_passes_and_functional_patches_fail(tmp_path):
    import yaml
    proj = load_project(EXAMPLES / "uart")
    assert _run_files(proj, tmp_path / "g") == ["PASS"]
    bugs = yaml.safe_load((REPO / "benchmarks" / "manifest.yaml").read_text())["designs"]["uart"]["bugs"]
    for bug in (b for b in bugs if b["category"] == "functional"):
        work = tmp_path / bug["bug_id"]
        for key, text in proj.files.items():
            (work / key).parent.mkdir(parents=True, exist_ok=True)
            (work / key).write_text(text, newline="\n")
        subprocess.run(["patch", "-p1", "-d", str(work), "-i", str(REPO / bug["patch"])], check=True,
                       capture_output=True)
        patched = {k: (work / k).read_text() for k in proj.editable}
        got = _run_files(proj, work / "run", patched)
        assert got and got[0].startswith("FAIL"), (bug["bug_id"], got)
        assert got[0] in bug["expected_failing_test"], (bug["bug_id"], got)
