"""End-to-end tests for llm.fixer, llm.context and the explain module.

Lint and simulation are replaced by small fakes, and the model by a stub, so
the whole loop runs offline.
"""

from __future__ import annotations

import json

from llm import context, fixer
from triage.explain import explain_failure

DESIGN = "module cnt(input clk, output reg [3:0] q);\n  reg [3:0] r;\n  always @(posedge clk) begin\n    r = r + 1;\n    q <= r;\n  end\nendmodule\n"
HELPER = "module helper(input a, output b);\n  assign b = a;\nendmodule\n"
TOP = "module top(input clk, output [3:0] q);\n  cnt u(.clk(clk), .q(q));\nendmodule\n"
FILES = {"rtl/cnt.v": DESIGN, "rtl/helper.v": HELPER, "rtl/top.v": TOP}
WARN = {"rule": "BLKSEQ", "file": "rtl/cnt.v", "line": 4, "message": "blocking in clocked block"}

GOOD = "--- a/rtl/cnt.v\n+++ b/rtl/cnt.v\n@@ -3,3 +3,3 @@\n   always @(posedge clk) begin\n-    r = r + 1;\n+    r <= r + 1;\n     q <= r;\n"


def fake_lint(files):
    out = []
    for path, text in files.items():
        for i, line in enumerate(text.splitlines(), 1):
            if "r = r" in line:
                out.append(("BLKSEQ", path, i))
            if "WIDTHTRUNC_BAIT" in line:
                out.append(("WIDTHTRUNC", path, i))
    return out


def fake_test(result_when_fixed="PASS"):
    def run(files):
        return "FAIL" if "r = r + 1" in files["rtl/cnt.v"] else result_when_fixed
    return run


def reply(text):
    return lambda prompt, **kw: text


def run(complete, test=None, **kw):
    return fixer.fix_warning(WARN, FILES, list(FILES), lint_fn=fake_lint,
                             test_fn=test or fake_test(), complete_fn=complete, **kw)


def test_verified_fix(tmp_path):
    log = tmp_path / "fixlog.jsonl"
    a = run(reply("```diff\n" + GOOD + "```"), log_path=str(log))
    assert a.verdict == fixer.VERIFIED and a.verified and a.kept
    assert a.tb_before == "FAIL" and a.tb_after == "PASS"
    assert "r <= r + 1;" in a.files["rtl/cnt.v"] and a.changed_files == ["rtl/cnt.v"]
    assert a.files["rtl/top.v"] == TOP
    rec = json.loads(log.read_text().splitlines()[-1])
    assert rec["verdict"] == "verified" and "BLKSEQ" in rec["user"] and rec["diff"].startswith("--- a/")


def test_progress_when_testbench_not_pass():
    a = run(reply(GOOD), test=fake_test("FAIL"))
    assert a.verdict == fixer.PROGRESS and a.kept and not a.verified


def test_rejected_when_warning_remains_and_originals_returned():
    keep_bug = GOOD.replace("+    r <= r + 1;", "+    r = r + 2;").replace("-    r = r + 1;", "-    r = r + 1;")
    a = run(reply(keep_bug))
    assert a.verdict == fixer.REJECTED and not a.kept and a.files == FILES


def test_rejected_when_new_warning_appears():
    bait = GOOD.replace("+    r <= r + 1;", "+    r <= r + 1; // WIDTHTRUNC_BAIT")
    a = run(reply(bait))
    assert a.verdict == fixer.REJECTED and "new warning" in a.note and a.files == FILES


def test_rejected_when_testbench_gets_worse():
    seq = iter(["PASS", "FAIL"])
    a = run(reply(GOOD), test=lambda f: next(seq))
    assert a.verdict == fixer.REJECTED and "worse" in a.note


def test_rejected_when_not_buildable_after():
    seq = iter(["FAIL", "NOT BUILDABLE"])
    a = run(reply(GOOD), test=lambda f: next(seq))
    assert a.verdict == fixer.REJECTED and "does not build" in a.note


def test_no_llm_and_nofix_and_no_diff():
    assert run(lambda p, **k: None).verdict == fixer.NO_LLM
    assert run(reply("NOFIX")).verdict == fixer.NOFIX
    assert run(reply("sorry, I cannot")).verdict == fixer.NOFIX


def test_bad_patch_gets_one_retry_with_the_error():
    prompts_seen = []

    def complete(prompt, **kw):
        prompts_seen.append(prompt)
        return GOOD.replace("r = r + 1;", "r = r + 7;") if len(prompts_seen) == 1 else GOOD

    a = run(complete)
    assert a.verified and a.tries == 2
    assert "previous diff was rejected" in prompts_seen[1]


def test_bad_patch_twice_is_invalid():
    a = run(reply("--- a/rtl/nope.v\n+++ b/rtl/nope.v\n@@ -1,1 +1,1 @@\n-x\n+y\n"))
    assert a.verdict == fixer.BAD_PATCH and a.tries == 2 and a.files == FILES


def test_patch_cannot_touch_unallowed_file():
    d = GOOD.replace("rtl/cnt.v", "rtl/top.v")
    a = fixer.fix_warning(WARN, FILES, ["rtl/cnt.v"], lint_fn=fake_lint, test_fn=fake_test(),
                          complete_fn=reply(d))
    assert a.verdict == fixer.BAD_PATCH and "not allowed" in a.note


def test_warning_not_present_makes_no_model_call():
    called = []
    a = fixer.fix_warning({**WARN, "rule": "LATCH"}, FILES, list(FILES), lint_fn=fake_lint,
                          test_fn=fake_test(), complete_fn=lambda p, **k: called.append(p))
    assert a.verdict == fixer.NOT_PRESENT and not called


def test_fix_all_chains_kept_fixes():
    two = {"a.v": "r = r + 1\n", "b.v": "r = r + 1\n"}

    def lint(files):
        return [("BLKSEQ", p, 1) for p, t in files.items() if "r = r" in t]

    def test(files):
        return "PASS" if not lint(files) else "FAIL"

    def complete(prompt, **kw):
        name = "a.v" if "file:    a.v" in prompt else "b.v"
        return f"--- {name}\n+++ {name}\n@@ -1,1 +1,1 @@\n-r = r + 1\n+r <= r + 1\n"

    ws = [{"rule": "BLKSEQ", "file": n, "line": 1} for n in two]
    final, atts = fixer.fix_all(ws, two, list(two), lint_fn=lint, test_fn=test, complete_fn=complete)
    assert [a.verdict for a in atts] == [fixer.PROGRESS, fixer.VERIFIED]
    assert all("<=" in t for t in final.values())


# ---- context ----
def test_context_orders_dependencies_before_unrelated_files():
    order = context.order_files("rtl/top.v", FILES)
    assert order[0] == "rtl/top.v" and order[1] == "rtl/cnt.v" and order[-1] == "rtl/helper.v"


def test_context_dependents_come_after_dependencies():
    assert context.order_files("rtl/cnt.v", FILES)[1] == "rtl/top.v"


def test_context_trims_to_budget_and_keeps_warning_file():
    big = {"w.v": "module w;\n" + "".join(f"  wire x{i};\n" for i in range(400)) + "endmodule\n",
           "o.v": "module o(input a,\n  output b);\n" + "".join(f"  wire y{i};\n" for i in range(400)) + "endmodule\n"}
    ctx = context.build_context("w.v", 200, big, budget_tokens=600)
    assert "w.v" in ctx and "showing lines 140-260" in ctx["w.v"]
    assert "\n200|" in ctx["w.v"]
    assert "o.v" not in ctx or "only the module header" in ctx["o.v"]
    assert sum(context.estimate_tokens(t) for t in ctx.values()) <= 900


def test_context_small_project_sends_everything_numbered():
    ctx = context.build_context("rtl/cnt.v", 4, FILES)
    assert set(ctx) == set(FILES) and "4|     r = r + 1;" in ctx["rtl/cnt.v"]


# ---- explain ----
def test_explain_returns_labelled_suggestion_and_none_without_llm():
    seen = {}

    def complete(prompt, **kw):
        seen["p"], seen["s"] = prompt, kw.get("system")
        return "  The count likely stops at 15.  "

    out = explain_failure("tb_cnt", "line1\nFAIL: expected 16\n", {"rtl/cnt.v": DESIGN}, "repeatable", complete)
    assert out["text"] == "The count likely stops at 15." and out["source"] == "llm"
    assert "suggestion" in out["note"].lower()
    assert "FAIL: expected 16" in seen["p"] and "repeatable" in seen["p"]
    assert explain_failure("t", "x", {}, "flaky", lambda p, **k: None) is None


# ---- a rejected diff gets the exact lines back, so the model can fix its indentation ----
def test_rejected_diff_gets_the_exact_lines_on_the_retry():
    wrong = GOOD.replace("-    r = r + 1;", "-    r = r + 2;")  # model misquoted the removed line (wrong indentation alone is now repaired)
    prompts = []

    def complete(prompt, **kw):
        prompts.append(prompt)
        return wrong if len(prompts) == 1 else GOOD

    a = run(complete)
    assert len(prompts) == 2 and a.tries == 2 and a.verdict == fixer.VERIFIED
    assert "'    r = r + 1;'" in prompts[1] and "4: " in prompts[1] and "rejected" in prompts[1]
    assert "'    r = r + 1;'" not in prompts[0]


def test_exact_lines_quotes_the_text_with_its_indentation():
    out = fixer.exact_lines(FILES, "rtl/cnt.v", 4, radius=1)
    assert out.splitlines() == ["3: '  always @(posedge clk) begin'", "4: '    r = r + 1;'", "5: '    q <= r;'"]
