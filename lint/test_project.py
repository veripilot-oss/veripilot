"""Tests for lint/project.py (whole-project lint)."""

from pathlib import Path

import pytest

from autofix import core
from lint import project as lp

needs_verilator = pytest.mark.skipif(not core.have_verilator(), reason="needs verilator")


def test_build_command_passes_sources_includes_defines_and_top():
    proj = {
        "files": {"rtl/top.v": "", "rtl/sub.sv": "", "inc/defs.vh": "", "README.md": ""},
        "include_dirs": ["inc/"],
        "defines": {"WIDTH": "8", "SIM": None},
        "top": "top",
    }
    args = lp.build_command(proj)
    assert args[:2] == ["--lint-only", "-Wall"]
    assert "-Iinc" in args
    assert "+define+WIDTH=8" in args and "+define+SIM" in args
    assert args[args.index("--top-module") + 1] == "top"
    # only .v/.sv files are compiled; headers are found through -I
    assert args[-2:] == ["rtl/sub.sv", "rtl/top.v"]
    assert "inc/defs.vh" not in args


def test_build_command_explicit_sources_and_define_list():
    proj = {"files": {"a.v": "", "b.v": ""}, "sources": ["b.v"], "defines": ["X"]}
    args = lp.build_command(proj)
    assert args[-1] == "b.v" and "a.v" not in args and "+define+X" in args


@pytest.mark.parametrize("key", ["/abs/x.v", "../x.v", "a\\b.v", "a/../b.v", ""])
def test_bad_file_keys_are_rejected(key):
    with pytest.raises(ValueError):
        lp.build_command({"files": {key: ""}})


def test_unknown_source_is_rejected():
    with pytest.raises(ValueError):
        lp.build_command({"files": {"a.v": ""}, "sources": ["missing.v"]})


def test_parse_output_maps_paths_to_file_keys(tmp_path):
    files = {"rtl/top.v": "", "rtl/sub.v": ""}
    abs_sub = (tmp_path / "rtl" / "sub.v").as_posix()
    out = "\n".join([
        "%Warning-UNUSEDSIGNAL: rtl/top.v:4:10: Signal is not used: 'x'",
        "                      : ... note",
        f"%Warning-WIDTHTRUNC: {abs_sub}:7:3: Operator ASSIGN expects 4 bits",
        "%Error: ./rtl/top.v:9:1: syntax error, unexpected endmodule",
        "%Warning-DECLFILENAME: other/lib.v:1:8: Filename 'lib' does not match",
        "%Error: Exiting due to 1 error(s)",
    ])
    got = lp.parse_output(out, files, tmp_path)
    assert got == [
        {"rule": "UNUSEDSIGNAL", "file": "rtl/top.v", "line": 4, "severity": "warning",
         "message": "Signal is not used: 'x'"},
        {"rule": "WIDTHTRUNC", "file": "rtl/sub.v", "line": 7, "severity": "warning",
         "message": "Operator ASSIGN expects 4 bits"},
        {"rule": "ERROR", "file": "rtl/top.v", "line": 9, "severity": "error",
         "message": "syntax error, unexpected endmodule"},
        {"rule": "DECLFILENAME", "file": None, "line": 1, "severity": "warning",
         "message": "Filename 'lib' does not match"},
    ]


def test_lint_fn_returns_plain_tuples_and_drops_unknown_files(monkeypatch):
    seen = {}

    def fake(project):
        seen.update(project)
        return [
            {"rule": "A", "file": "x.v", "line": 1, "severity": "warning", "message": ""},
            {"rule": "B", "file": None, "line": 2, "severity": "warning", "message": ""},
        ]
    monkeypatch.setattr(lp, "lint_project", fake)
    assert lp.lint_fn({"x.v": "t"}, top="x") == [("A", "x.v", 1)]
    assert seen == {"files": {"x.v": "t"}, "top": "x"}


SUB = """module sub (input wire [7:0] a, output wire [3:0] y);
    wire unused_w;
    assign y = a;
endmodule
"""
TOP = """`include "defs.vh"
module top (input wire [7:0] d, output wire [3:0] q);
    sub u_sub (.a(d), .y(q));
endmodule
"""


@needs_verilator
def test_real_run_over_two_files_with_include_dir():
    files = {"rtl/top.v": TOP, "rtl/sub.v": SUB, "inc/defs.vh": "`define WIDTH 8\n"}
    found = lp.lint_project({"files": files, "include_dirs": ["inc"], "top": "top"})
    assert found, "expected warnings from sub.v"
    assert {f["file"] for f in found} <= set(files)
    keyed = {(f["rule"], f["file"], f["line"]) for f in found}
    assert ("WIDTHTRUNC", "rtl/sub.v", 3) in keyed
    assert any(r == "UNUSEDSIGNAL" and f == "rtl/sub.v" for r, f, _ in keyed)
    assert not any(f["severity"] == "error" for f in found)   # the include was found
    assert set(lp.lint_fn(files, include_dirs=["inc"], top="top")) == keyed


@needs_verilator
def test_real_run_on_example_design_matches_single_file_lint():
    root = Path(__file__).resolve().parent.parent
    src = root / "examples" / "fifo" / "buggy" / "fifo.v"
    if not src.exists():
        pytest.skip("fifo example missing")
    key = "examples/fifo/buggy/fifo.v"
    got = lp.lint_fn({key: src.read_text(encoding="utf-8")})
    assert got and all(f == key for _, f, _ in got)
    assert {(r, ln) for r, _, ln in got} == set(core.lint(src))
