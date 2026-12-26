"""lint/linter.py on multi-file projects (veripilot.toml), through core.project.load_project.

Until examples/uart has its manifest, a temporary UART-like fixture is used, plus the real
multi-file UART from benchmarks/uart/golden copied under a temporary examples/ folder.
"""

import json
import shutil
from pathlib import Path

import pytest

from autofix import core as _core
from core.project import load_project
from lint.linter import (build_lint_section, find_repo_root, lint_design, lint_project_findings, run_all_lint,
                         write_lint_section)

REPO = Path(__file__).resolve().parent.parent
needs_verilator = pytest.mark.skipif(not _core.have_verilator(), reason="needs verilator")

PKG = "package uart_pkg;\n  localparam BAUD_DIV = 4;\nendpackage\n"
# line 4: an 8-bit target gets a 4-bit literal -> WIDTHEXPAND in rtl/uart_tx.sv at line 4
TX = ('`include "defs.vh"\n'
      "module uart_tx(input clk, input rst, output reg [`W-1:0] q);\n"
      "  always @(posedge clk)\n"
      "    if (rst) q <= 4'd0; else q <= q + uart_pkg::BAUD_DIV[`W-1:0];\n"
      "endmodule\n")
TOP = ('`include "defs.vh"\n'
       "module uart_top(input clk, input rst, output [`W-1:0] q);\n"
       "  uart_tx u(.clk(clk), .rst(rst), .q(q));\n"
       "endmodule\n")
TB = ("module tb_uart;\n  reg clk = 0, rst = 1;\n  wire [7:0] q;\n"
      "  uart_top d(.clk(clk), .rst(rst), .q(q));\nendmodule\n")
MANIFEST = ('name = "uart"\ntop = "uart_top"\n'
            'sources = ["rtl/uart_top.sv", "rtl/uart_tx.sv", "rtl/uart_pkg.sv"]\n'
            'include_dirs = ["inc"]\ntestbench = ["tb/tb_uart.sv"]\n\n[defines]\nSIM = true\n')


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def examples(tmp_path):
    """tmp/examples/uart (manifest, 3 sources, a header, a testbench) and a copy of fifo."""
    (tmp_path / ".git").mkdir()  # tmp_path is the repo root of this fixture
    ex = tmp_path / "examples"
    u = ex / "uart"
    _write(u / "rtl" / "uart_top.sv", TOP)
    _write(u / "rtl" / "uart_tx.sv", TX)
    _write(u / "rtl" / "uart_pkg.sv", PKG)
    _write(u / "inc" / "defs.vh", "`define W 8\n")
    _write(u / "tb" / "tb_uart.sv", TB)
    _write(u / "veripilot.toml", MANIFEST)
    _write(u / "bugs.yaml", "bugs:\n  - id: 1\n    rule: WIDTHEXPAND\n    file: rtl/uart_tx.sv\n    line: 4\n"
                            "  - id: 2\n    rule: WIDTHEXPAND\n    file: rtl/uart_top.sv\n    line: 4\n")
    shutil.copytree(REPO / "examples" / "fifo", ex / "fifo",
                    ignore=shutil.ignore_patterns("obj_dir", "*.vcd", "__pycache__"))
    return ex


@needs_verilator
def test_multifile_warning_maps_to_its_file_and_line(examples):
    res = lint_design("uart", examples)
    hits = [f for f in res["findings"] if f["rule"] == "WIDTHEXPAND"]
    assert hits, res["findings"]
    f = hits[0]
    assert f["key"] == "examples/uart/rtl/uart_tx.sv"       # repo-relative project key
    assert f["file"] == "rtl/uart_tx.sv"                      # relative to the design folder
    assert f["line"] == 4                                     # 1-based, the line of the literal
    # ground truth with a file: bug 1 matches, bug 2 (same rule and line, other file) does not
    assert f["matched_bug_id"] == 1
    assert res["detected"] == 1 and res["missed_bug_ids"] == [2]
    # nothing from the testbench (not linted) and no unknown files
    assert all(x["key"].startswith("examples/uart/rtl/") or x["key"].startswith("examples/uart/inc/")
               for x in res["findings"])


@needs_verilator
def test_header_and_defines_reach_verilator(examples):
    # `W comes from inc/defs.vh through include_dirs; without it this would be a syntax error
    res = lint_design("uart", examples)
    assert not any(f["severity"] == "error" for f in res["findings"]), res["findings"]


@needs_verilator
def test_one_and_multi_file_designs_share_one_run(examples, tmp_path):
    data = run_all_lint(str(examples), str(tmp_path / "lint.json"))
    assert [d["name"] for d in data["designs"]] == ["fifo", "uart"]
    written = json.loads((tmp_path / "lint.json").read_text(encoding="utf-8"))
    # lint.json keeps its old fields: no internal `key`
    for d in written["designs"]:
        for f in d["findings"]:
            assert set(f) == {"rule", "file", "line", "severity", "message", "matched_bug_id"}
    fifo = next(d for d in written["designs"] if d["name"] == "fifo")
    assert {f["file"] for f in fifo["findings"]} == {"buggy/fifo.v"}

    doc = write_lint_section(tmp_path / "results.json", data, str(examples))
    assert doc["schema_version"] == 1
    files = {w["file"] for w in doc["lint"]["warnings"]}
    assert "examples/fifo/buggy/fifo.v" in files
    assert "examples/uart/rtl/uart_tx.sv" in files
    assert all("\\" not in f and not f.startswith("/") for f in files)
    assert set(doc["lint"]["warnings"][0]) == {"design", "rule", "file", "line", "severity",
                                               "message", "matched_bug_id"}


def test_build_lint_section_prefers_the_project_key():
    data = {"designs": [{"name": "uart", "findings": [
        {"rule": "X", "file": "rtl/a.sv", "key": "examples/uart/rtl/a.sv", "line": 3,
         "severity": "warning", "message": "m", "matched_bug_id": None}]}]}
    w = build_lint_section(data)["warnings"][0]
    assert w["file"] == "examples/uart/rtl/a.sv" and "key" not in w


@needs_verilator
def test_real_multifile_uart_from_benchmarks(tmp_path):
    golden = REPO / "benchmarks" / "uart" / "golden"
    if not golden.is_dir():
        pytest.skip("benchmarks/uart missing")
    u = tmp_path / "examples" / "uart"
    for f in golden.glob("*.v"):
        _write(u / "rtl" / f.name, f.read_text(encoding="utf-8"))
    # plant a width bug in uart_tx.v at a known line
    tx = (u / "rtl" / "uart_tx.v").read_text(encoding="utf-8").split("\n")
    n = next(i for i, ln in enumerate(tx) if "bit_idx   <= 3'd0;" in ln)
    tx[n] = tx[n].replace("3'd0", "2'd0")
    _write(u / "rtl" / "uart_tx.v", "\n".join(tx))
    _write(u / "veripilot.toml", 'name = "uart"\ntop = "uart"\n'
           'sources = ["rtl/uart.v", "rtl/uart_baud.v", "rtl/uart_tx.v"]\n'
           'testbench = ["rtl/tb_uart.v"]\n')
    proj = load_project(u)
    assert len(proj.sources) == 3
    found = lint_project_findings(proj)
    keys = {f["key"] for f in found}
    assert keys <= set(proj.sources), keys
    # outside the repo, keys are relative to the manifest folder (core.project rule)
    assert ("WIDTHEXPAND", "rtl/uart_tx.v", n + 1) in {(f["rule"], f["key"], f["line"]) for f in found}


def test_repo_root_is_found_from_git_not_guessed(tmp_path):
    # examples two levels below the repo: the old guess (examples_dir.parent) would be wrong
    (tmp_path / ".git").mkdir()
    deep = tmp_path / "work" / "examples" / "uart"
    deep.mkdir(parents=True)
    assert find_repo_root(deep) == tmp_path.resolve()


def test_no_repo_root_is_a_clear_error(tmp_path):
    if any((d / ".git").exists() for d in (tmp_path, *tmp_path.resolve().parents)):
        pytest.skip("the temp folder is itself inside a git repo")
    d = tmp_path / "examples" / "uart"
    _write(d / "veripilot.toml", MANIFEST)
    with pytest.raises(ValueError, match="cannot find the repo root") as err:
        lint_design("uart", tmp_path / "examples")
    assert str(d.resolve()) in str(err.value)      # the error names the design folder


class _Stop(Exception):
    """Ends lint_design right after load_project was called."""


def test_explicit_repo_root_is_used(tmp_path, monkeypatch):
    import core.project as CP
    seen = {}

    def stop(*a, **k):
        seen.update(k)
        raise _Stop

    monkeypatch.setattr(CP, "load_project", stop)
    d = tmp_path / "examples" / "uart"
    _write(d / "veripilot.toml", MANIFEST)
    with pytest.raises(_Stop):
        lint_design("uart", tmp_path / "examples", repo_root=tmp_path)
    assert seen["repo_root"] == tmp_path
