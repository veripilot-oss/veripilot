"""Tests for autofix.core.fix_project (whole-project fixing, any number of files)."""

from types import SimpleNamespace

import pytest

from autofix import blkseq, core
from core import load_project

NL = chr(10)


class _Rule:
    """Tiny rule: replaces the word BAD with GOOD on flagged lines."""
    RULES = {"X"}
    CLEARED_RULES = {"X"}

    @staticmethod
    def fix_source(text, lines):
        src = text.split(NL)
        done = []
        for n in lines:
            if "BAD" in src[n - 1]:
                src[n - 1] = src[n - 1].replace("BAD", "GOOD")
                done.append(n)
        return NL.join(src), done


def _proj(files, editable):
    return SimpleNamespace(name="d", files=files, editable=editable)


def _lint(files):
    """Flags X on every line containing BAD, in every file (testbenches included)."""
    return [("X", key, i + 1) for key, text in files.items()
            for i, ln in enumerate(text.split(NL)) if "BAD" in ln]


def _tests(*results):
    seq = list(results)
    return lambda files: seq.pop(0)


def _two_files():
    return {"rtl/a.v": NL.join(["a", "BAD", "c", ""]),
            "rtl/b.v": NL.join(["x", "y", "BAD", ""]),
            "tb/tb.v": NL.join(["BAD in a testbench", ""])}


def test_fixes_the_right_files_with_their_keys():
    proj = _proj(_two_files(), ["rtl/a.v", "rtl/b.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("FAIL", "PASS", "PASS"))
    assert res["status"] == "kept"
    assert set(res["fixed_files"]) == {"rtl/a.v", "rtl/b.v"}
    assert res["fixed_lines"] == {"rtl/a.v": [2], "rtl/b.v": [3]}
    assert {(r["file"], r["line"]) for r in res["attempts"]} == {("rtl/a.v", 2), ("rtl/b.v", 3)}
    assert all(r["verified"] for r in res["attempts"])
    assert "GOOD" in res["fixed_files"]["rtl/b.v"]


def test_a_testbench_is_never_changed():
    proj = _proj(_two_files(), ["rtl/a.v", "rtl/b.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("PASS", "PASS", "PASS"))
    assert "tb/tb.v" not in res["fixed_files"]
    assert all(r["file"] != "tb/tb.v" for r in res["attempts"])


def test_a_bad_fix_in_one_file_is_reverted_alone():
    proj = _proj(_two_files(), ["rtl/a.v", "rtl/b.v"])
    # baseline PASS, fix in a.v keeps PASS, fix in b.v makes the testbench FAIL
    res = core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("PASS", "PASS", "FAIL"))
    assert set(res["fixed_files"]) == {"rtl/a.v"}
    by_file = {r["file"]: r for r in res["attempts"]}
    assert by_file["rtl/a.v"]["verified"] is True
    assert by_file["rtl/b.v"]["verified"] is False
    assert "worse" in by_file["rtl/b.v"]["note"]
    assert res["status"] == "kept"


def test_everything_reverted_when_no_fix_is_kept():
    proj = _proj({"rtl/a.v": NL.join(["a", "BAD", ""])}, ["rtl/a.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("PASS", "NOT BUILDABLE"))
    assert res["status"] == "reverted"
    assert res["fixed_files"] == {}
    assert res["rules_after"] == ["X"]


def test_nothing_to_fix():
    proj = _proj({"rtl/a.v": "ok" + NL}, ["rtl/a.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("PASS"))
    assert res["status"] == "nothing to fix" and res["attempts"] == []


def test_lint_that_does_not_clear_skips_the_testbench():
    def stuck(files):                      # the warning never goes away
        return [("X", "rtl/a.v", 2)]
    proj = _proj({"rtl/a.v": NL.join(["a", "BAD", ""])}, ["rtl/a.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=stuck, test_impl=_tests("PASS"))   # one call only
    assert res["status"] == "reverted"
    assert "regression_after" not in res["attempts"][0]


def test_no_regress_keeps_a_lint_clean_fix_but_never_verifies_it():
    proj = _proj(_two_files(), ["rtl/a.v", "rtl/b.v"])
    res = core.fix_project(proj, [_Rule], regress=False, lint_impl=_lint)    # a test call would raise
    assert res["status"] == "kept"
    assert not any(r["verified"] for r in res["attempts"])
    assert "testbench" not in res


def test_require_pass_is_strict():
    proj = _proj({"rtl/a.v": NL.join(["a", "BAD", ""])}, ["rtl/a.v"])
    res = core.fix_project(proj, [_Rule], require_pass=True, lint_impl=_lint,
                           test_impl=_tests("NOT BUILDABLE", "FAIL"))
    assert res["status"] == "reverted" and res["fixed_files"] == {}


def test_out_dir_gets_changed_files_under_their_keys(tmp_path):
    proj = _proj(_two_files(), ["rtl/a.v", "rtl/b.v"])
    core.fix_project(proj, [_Rule], out_dir=tmp_path, lint_impl=_lint,
                     test_impl=_tests("PASS", "PASS", "PASS"))
    assert "GOOD" in (tmp_path / "d" / "rtl" / "a.v").read_text()
    assert "GOOD" in (tmp_path / "d" / "rtl" / "b.v").read_text()
    assert not (tmp_path / "d" / "tb").exists()


def test_lines_are_re_read_after_an_earlier_file_is_fixed():
    files = {"rtl/a.v": NL.join(["BAD", ""]), "rtl/b.v": NL.join(["x", "BAD", "y", ""])}

    def shifting(fs):                      # b.v's warning moves up once a.v is fixed
        out = [("X", "rtl/a.v", 1)] if "BAD" in fs["rtl/a.v"] else []
        if "BAD" in fs["rtl/b.v"]:
            out.append(("X", "rtl/b.v", 3 if "BAD" in fs["rtl/a.v"] else 2))
        return out
    proj = _proj(files, ["rtl/a.v", "rtl/b.v"])
    res = core.fix_project(proj, [_Rule], lint_impl=shifting, test_impl=_tests("PASS", "PASS", "PASS"))
    assert set(res["fixed_files"]) == {"rtl/a.v", "rtl/b.v"}


@pytest.mark.parametrize("key", ["../evil.v", "/abs/evil.v"])
def test_a_key_that_escapes_out_dir_is_refused(tmp_path, key):
    proj = _proj({key: NL.join(["BAD", ""])}, [key])
    with pytest.raises(ValueError):
        core.fix_project(proj, [_Rule], out_dir=tmp_path / "o", lint_impl=_lint,
                         test_impl=_tests("PASS", "PASS"))
    assert not (tmp_path / "evil.v").exists()


def test_input_project_is_not_modified():
    files = _two_files()
    proj = _proj(files, ["rtl/a.v", "rtl/b.v"])
    core.fix_project(proj, [_Rule], lint_impl=_lint, test_impl=_tests("PASS", "PASS", "PASS"))
    assert files == _two_files()


# ---- with Verilator: a real two-file project ----------------------------------------------

CNT = ("module cnt(input clk, input rst, output reg [3:0] q = 4'd0);\n"
       "  always @(posedge clk) q = q + 4'd1;\nendmodule\n")
TOP = ("module top(input clk, input rst, output [3:0] q);\n"
       "  cnt u(.clk(clk), .rst(rst), .q(q));\nendmodule\n")
TB = ("module tb_top;\n  reg clk = 0, rst = 1; wire [3:0] q;\n  top d(.clk(clk), .rst(rst), .q(q));\n"
      "  always #5 clk = ~clk;\n  initial begin #12 rst = 0; #100;\n"
      '    if (q != 0) $display("PASS"); else $display("FAIL");\n    $finish; end\nendmodule\n')

needs_verilator = pytest.mark.skipif(not core.have_verilator(), reason="needs verilator")


@needs_verilator
def test_real_two_file_project_gets_its_fix_in_the_right_file(tmp_path):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "tb").mkdir()
    (tmp_path / "rtl" / "cnt.v").write_text(CNT, newline=NL)
    (tmp_path / "rtl" / "top.v").write_text(TOP, newline=NL)
    (tmp_path / "tb" / "tb_top.v").write_text(TB, newline=NL)
    (tmp_path / "veripilot.toml").write_text(
        'name = "cnt2"\ntop = "top"\nsources = ["rtl/top.v", "rtl/cnt.v"]\n'
        'testbench = ["tb/tb_top.v"]\n')
    proj = load_project(tmp_path)
    cnt_key = next(k for k in proj.files if k.endswith("rtl/cnt.v"))

    res = core.fix_project(proj, [blkseq], out_dir=tmp_path / "out")
    assert res["status"] == "kept", res
    assert set(res["fixed_files"]) == {cnt_key}
    assert "q <= q + 4'd1;" in res["fixed_files"][cnt_key]
    assert res["fixed_lines"][cnt_key] == [2]
    assert res["testbench"] == "PASS"
    assert all(r["file"] == cnt_key and r["verified"] for r in res["attempts"])
    assert all(ln >= 1 for ln in res["fixed_lines"][cnt_key])
