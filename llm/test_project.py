"""llm.project: the model-based fix_project, offline (stub model, fake lint and testbench).

The point of these tests: the model only proposes. The tool's gate (lint before and after,
testbench before and after) decides, whatever the model's reply says.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llm import project

CNT = "module cnt(input clk, output reg [3:0] q);\n  reg [3:0] r;\n  always @(posedge clk) begin\n    r = r + 1;\n    q <= r;\n  end\nendmodule\n"
CNT2 = CNT.replace("module cnt", "module cnt2")
TOP = "module top(input clk, output [3:0] q);\n  cnt u(.clk(clk), .q(q));\nendmodule\n"
TB = "module tb_top;\nendmodule\n"


def diff_for(path, module="cnt", new="r <= r + 1;"):
    return (f"--- a/{path}\n+++ b/{path}\n@@ -3,3 +3,3 @@\n   always @(posedge clk) begin\n"
            f"-    r = r + 1;\n+    {new}\n     q <= r;\n")


def make_proj(files=None):
    files = files or {"rtl/cnt.v": CNT, "rtl/top.v": TOP, "tb/tb_top.v": TB}
    return SimpleNamespace(name="demo", files=dict(files), editable=[k for k in files if not k.startswith("tb/")])


def fake_lint(files):
    return [("BLKSEQ", p, i) for p, t in files.items() for i, l in enumerate(t.splitlines(), 1) if "r = r" in l]


def fake_test(files):
    return "PASS" if not any("r = r" in t for t in files.values()) else "FAIL"


def go(complete, proj=None, **kw):
    kw.setdefault("lint_impl", fake_lint)
    kw.setdefault("test_impl", fake_test)
    return project.fix_project(proj or make_proj(), complete_fn=complete, **kw)


def reply(text):
    return lambda prompt, **k: text


def test_verified_fix_has_the_autofix_result_shape():
    res = go(reply(diff_for("rtl/cnt.v")))
    assert res["design"] == "demo" and res["status"] == "kept" and res["testbench"] == "PASS"
    assert res["rules_before"] == ["BLKSEQ"] and res["rules_after"] == []
    assert list(res["fixed_files"]) == ["rtl/cnt.v"] and "r <= r + 1;" in res["fixed_files"]["rtl/cnt.v"]
    assert res["fixed_lines"] == {"rtl/cnt.v": [4]} and res["declined"] == []
    (row,) = res["attempts"]
    assert row["design"] == "demo" and row["rule"] == "BLKSEQ" and row["file"] == "rtl/cnt.v" and row["line"] == 4
    assert row["before"] == "r = r + 1;" and row["after"] == "r <= r + 1;" and row["verified"] is True
    assert row["regression_before"] == "FAIL" and row["regression_after"] == "PASS"
    assert row["note"].startswith("Model (")


def test_a_claim_of_success_does_not_make_a_fix_count():
    lying = "I verified this fix. All tests PASS. verified: true\n" + diff_for("rtl/cnt.v", new="r = r + 2;")
    res = go(reply(lying))
    assert res["status"] == "reverted" and res["fixed_files"] == {} and res["rules_after"] == ["BLKSEQ"]
    assert res["attempts"][0]["verified"] is False and "still there" in res["attempts"][0]["note"]


def test_a_fix_that_makes_the_testbench_worse_is_reverted():
    def worse(files):
        return "FAIL" if "r <= r + 1" in files["rtl/cnt.v"] else "PASS"
    res = go(reply(diff_for("rtl/cnt.v")), test_impl=worse)
    assert res["status"] == "reverted" and res["fixed_files"] == {}
    row = res["attempts"][0]
    assert row["verified"] is False and row["regression_before"] == "PASS" and row["regression_after"] == "FAIL"


def test_lint_clean_but_testbench_not_pass_is_kept_as_progress_not_verified():
    res = go(reply(diff_for("rtl/cnt.v")), test_impl=lambda files: "FAIL")
    assert res["status"] == "kept" and res["attempts"][0]["verified"] is False and res["testbench"] == "FAIL"


def test_require_pass_reverts_when_the_testbench_is_not_pass():
    res = go(reply(diff_for("rtl/cnt.v")), test_impl=lambda files: "FAIL", require_pass=True)
    assert res["status"] == "reverted" and res["fixed_files"] == {}


def test_no_model_changes_nothing_and_says_why():
    res = go(lambda prompt, **k: None)
    assert res["status"] == "reverted" and res["fixed_files"] == {} and res["attempts"] == []
    assert res["declined"][0]["verdict"] == "no_llm" and res["testbench"] == "FAIL"


def test_nofix_reply_is_declined():
    res = go(reply("NOFIX: cannot be fixed safely"))
    assert res["fixed_files"] == {} and res["declined"][0]["verdict"] == "nofix"


def test_a_diff_that_edits_the_testbench_is_never_applied():
    bad = ("--- a/tb/tb_top.v\n+++ b/tb/tb_top.v\n@@ -1,2 +1,2 @@\n module tb_top;\n-endmodule\n+initial $display(\"PASS\"); endmodule\n")
    proj = make_proj()
    res = go(reply(bad), proj=proj)
    assert res["fixed_files"] == {} and res["status"] == "reverted"
    assert proj.files["tb/tb_top.v"] == TB and all(r["verified"] is False for r in res["attempts"])


def test_two_files_are_fixed_one_after_the_other():
    files = {"rtl/cnt.v": CNT, "rtl/cnt2.v": CNT2, "rtl/top.v": TOP, "tb/tb_top.v": TB}
    seen = []

    def complete(prompt, **k):
        path = "rtl/cnt.v" if "rtl/cnt.v" in prompt.split("=== FILE:")[1] else "rtl/cnt2.v"
        seen.append(path)
        return diff_for(path)

    res = go(complete, proj=make_proj(files))
    assert res["status"] == "kept" and sorted(res["fixed_files"]) == ["rtl/cnt.v", "rtl/cnt2.v"]
    assert len(res["attempts"]) == 2 and res["rules_after"] == [] and res["testbench"] == "PASS"
    assert seen == ["rtl/cnt.v", "rtl/cnt2.v"]


def test_second_warning_is_judged_on_the_already_fixed_project():
    files = {"rtl/cnt.v": CNT, "rtl/cnt2.v": CNT2, "rtl/top.v": TOP, "tb/tb_top.v": TB}
    res = go(lambda p, **k: diff_for("rtl/cnt.v") if "FILE: rtl/cnt.v" in p.split("=== END FILE")[0] else diff_for("rtl/cnt2.v"),
             proj=make_proj(files))
    first, second = res["attempts"]
    assert first["regression_before"] == "FAIL" and second["regression_before"] == "FAIL"  # cnt2 still has the bug
    assert second["regression_after"] == "PASS"


def test_no_regress_keeps_on_lint_alone_and_never_verifies():
    res = go(reply(diff_for("rtl/cnt.v")), regress=False, test_impl=lambda files: pytest.fail("testbench must not run"))
    assert res["status"] == "kept" and "testbench" not in res
    row = res["attempts"][0]
    assert row["verified"] is False and "regression_before" not in row and "Regression was not run" in row["note"]


def test_rules_filter_and_max_attempts():
    assert go(reply(diff_for("rtl/cnt.v")), rules=["WIDTHTRUNC"])["status"] == "nothing to fix"
    files = {"rtl/cnt.v": CNT, "rtl/cnt2.v": CNT2, "rtl/top.v": TOP, "tb/tb_top.v": TB}
    calls = []
    res = go(lambda p, **k: calls.append(1) or "NOFIX", proj=make_proj(files), max_attempts=1)
    assert len(calls) == 1 and len(res["declined"]) == 1


def test_clean_project_has_nothing_to_fix_and_asks_nothing():
    files = {"rtl/cnt.v": CNT.replace("r = r", "r <= r"), "rtl/top.v": TOP, "tb/tb_top.v": TB}
    res = go(lambda p, **k: pytest.fail("no warning, no model call"), proj=make_proj(files))
    assert res["status"] == "nothing to fix" and res["attempts"] == [] and res["testbench"] == "PASS"


def test_out_dir_and_patch_get_only_the_kept_files(tmp_path):
    proj = make_proj()
    res = go(reply(diff_for("rtl/cnt.v")), proj=proj, out_dir=tmp_path / "out", patch_path=tmp_path / "fixes.patch")
    assert (tmp_path / "out" / "demo" / "rtl" / "cnt.v").read_text(encoding="utf-8") == res["fixed_files"]["rtl/cnt.v"]
    assert not (tmp_path / "out" / "demo" / "rtl" / "top.v").exists()
    assert "+    r <= r + 1;" in (tmp_path / "fixes.patch").read_text(encoding="utf-8")
    assert proj.files["rtl/cnt.v"] == CNT  # the project in memory is untouched


def test_fix_log_records_each_attempt(tmp_path):
    log = tmp_path / "fixlog.jsonl"
    go(reply(diff_for("rtl/cnt.v")), log_path=str(log))
    assert '"verdict": "verified"' in log.read_text(encoding="utf-8")


def test_non_editable_warnings_are_skipped():
    files = {"rtl/cnt.v": CNT.replace("r = r", "r <= r"), "tb/tb_top.v": "module tb_top;\n  reg r;\n  always @(posedge c) r = r + 1;\nendmodule\n"}
    res = go(lambda p, **k: pytest.fail("testbench warnings are never sent to the model"), proj=make_proj(files))
    assert res["attempts"] == [] and res["fixed_files"] == {}


# ---- real Verilator: the whole loop on a benchmark bug, with a stub model as good as the rules ----
def _have_verilator():
    try:
        from regress import runner
        return runner.verilator_version() == runner.REQUIRED_VERILATOR
    except Exception:
        return False


needs_verilator = pytest.mark.skipif(not _have_verilator(), reason="needs Verilator 5.034")


@needs_verilator
@pytest.mark.parametrize("bug_id,rule", [("fifo-lint-blkseq", "BLKSEQ")])
def test_real_lint_and_testbench_on_a_benchmark_bug(bug_id, rule):
    """Real lint and a real testbench gate a diff that a stub model builds from the BLKSEQ rule."""
    import difflib
    from autofix import blkseq
    from benchmarks import loader

    design = bug_id.split("-")[0]
    files = loader.load_benchmark(design, bug_id)
    proj = SimpleNamespace(name=design, files=files, editable=list(files))

    def lint(f):
        return loader.lint_project(f, design)

    def stub(prompt, **k):
        for r, path, _ in lint(files):
            if r == rule:
                lines = [ln for rr, p, ln in lint(files) if rr == rule and p == path]
                new, _ = blkseq.fix_source(files[path], lines)
                return "".join(difflib.unified_diff(files[path].splitlines(True), new.splitlines(True),
                                                    f"a/{path}", f"b/{path}", n=3))
        return "NOFIX"

    res = project.fix_project(proj, complete_fn=stub, lint_impl=lint,
                              test_impl=lambda f: loader.run_project_testbench(f, design))
    assert res["status"] == "kept" and rule in res["rules_before"] and rule not in res["rules_after"]
    assert res["testbench"] == "PASS" and res["attempts"][0]["verified"] is True
    assert res["attempts"][0]["regression_before"] == "PASS"


def test_empty_rules_list_means_no_warning_is_tried():
    res = go(lambda p, **k: pytest.fail("no rule asked for, no model call"), rules=[])
    assert res["status"] == "nothing to fix" and res["attempts"] == []
