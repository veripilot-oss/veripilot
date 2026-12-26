"""Tests for llm/prompts.py and llm/patch.py. Offline."""

from __future__ import annotations

import pytest

from llm import patch, prompts

A = "module a(input clk, output reg q);\n  reg [3:0] r;\n  always @(posedge clk) begin\n    r = r + 1;\n    q <= r[0];\n  end\nendmodule\n"
B = "module b(input x, output y);\n  assign y = x;\nendmodule\n"
FILES = {"src/a.v": A, "src/b.v": B}

GOOD = """--- a/src/a.v
+++ b/src/a.v
@@ -3,3 +3,3 @@
   always @(posedge clk) begin
-    r = r + 1;
+    r <= r + 1;
     q <= r[0];
"""


# ---- prompts ----
def test_prompt_lists_warning_file_first_and_numbers_lines():
    system, user = prompts.build_fix_prompt(
        {"rule": "BLKSEQ", "file": "src/b.v", "line": 2, "message": "blocking"}, FILES)
    assert "unified diff" in system and "NOFIX" in system
    assert user.index("FILE: src/b.v") < user.index("FILE: src/a.v")
    assert "BLKSEQ" in user and "line:    2" in user
    assert "4|     r = r + 1;" in user


def test_prompt_single_file_is_a_list_of_one():
    _, user = prompts.build_fix_prompt({"rule": "X", "file": "src/b.v", "line": 1}, {"src/b.v": B})
    assert user.count("=== FILE:") == 1 and "(none)" in user


def test_prompt_rejects_missing_warning_file():
    with pytest.raises(ValueError):
        prompts.build_fix_prompt({"rule": "X", "file": "nope.v", "line": 1}, FILES)


# ---- extract_diff ----
def test_extract_diff_from_fence_and_nofix():
    assert patch.extract_diff("Here:\n```diff\n" + GOOD + "```\n").startswith("--- a/src/a.v")
    assert patch.extract_diff("NOFIX") is None
    assert patch.extract_diff("") is None and patch.extract_diff(None) is None
    assert patch.extract_diff("I cannot do that") is None


# ---- apply ----
def test_apply_good_patch():
    r = patch.apply_patch(GOOD, FILES, FILES)
    assert r.ok and list(r.files) == ["src/a.v"]
    assert "r <= r + 1;" in r.files["src/a.v"] and r.files["src/a.v"].endswith("endmodule\n")
    assert r.changed_lines == 2


def test_wrong_line_number_hint_still_applies():
    r = patch.apply_patch(GOOD.replace("-3,3 +3,3", "-90,3 +90,3"), FILES, FILES)
    assert r.ok


def test_context_mismatch_rejected():
    r = patch.apply_patch(GOOD.replace("r = r + 1;", "r = r + 99;"), FILES, FILES)
    assert not r.ok and "context" in r.error


def test_file_outside_allowed_rejected():
    r = patch.apply_patch(GOOD, FILES, allowed=["src/b.v"])
    assert not r.ok and "not allowed" in r.error


def test_unknown_file_and_path_tricks_rejected():
    d = GOOD.replace("src/a.v", "../secret.v")
    assert not patch.apply_patch(d, FILES, FILES).ok
    d = GOOD.replace("src/a.v", "src/new.v")
    assert not patch.apply_patch(d, FILES, ["src/new.v"]).ok


def test_create_delete_rename_rejected():
    created = "--- /dev/null\n+++ b/src/c.v\n@@ -0,0 +1 @@\n+module c; endmodule\n"
    assert "creating" in patch.apply_patch(created, FILES, FILES).error
    renamed = GOOD.replace("+++ b/src/a.v", "+++ b/src/z.v")
    assert "renames" in patch.apply_patch(renamed, FILES, FILES).error


def test_no_op_and_garbage_rejected():
    noop = GOOD.replace("+    r <= r + 1;", " " + "    r = r + 1;").replace("-    r = r + 1;\n", "")
    assert not patch.apply_patch(noop, FILES, FILES).ok
    assert not patch.apply_patch("hello world", FILES, FILES).ok


def test_ambiguous_context_rejected():
    twice = "module t;\n  x = 1;\n  y = 2;\n  x = 1;\n  y = 2;\nendmodule\n"
    d = "--- t.v\n+++ t.v\n@@ -1,1 +1,1 @@\n-  x = 1;\n+  x <= 1;\n"
    # equal distance from line 3 -> ambiguous
    d = d.replace("-1,1 +1,1", "-3,1 +3,1")
    r = patch.apply_patch(d, {"t.v": twice}, ["t.v"])
    assert not r.ok and "ambiguous" in r.error


def test_multi_file_patch_and_all_or_nothing():
    d = GOOD + "--- a/src/b.v\n+++ b/src/b.v\n@@ -2,1 +2,1 @@\n-  assign y = x;\n+  assign y = ~x;\n"
    r = patch.apply_patch(d, FILES, FILES)
    assert r.ok and set(r.files) == {"src/a.v", "src/b.v"}
    bad = d.replace("assign y = x;", "assign y = nothing;")
    r = patch.apply_patch(bad, FILES, FILES)
    assert not r.ok and r.files == {}


def test_too_large_rejected():
    body = "".join(f"-  l{i}\n+  m{i}\n" for i in range(40))
    old = "".join(f"  l{i}\n" for i in range(40))
    d = f"--- big.v\n+++ big.v\n@@ -1,40 +1,40 @@\n{body}"
    r = patch.apply_patch(d, {"big.v": old}, ["big.v"])
    assert not r.ok and "too large" in r.error


def test_crlf_and_blank_context_preserved():
    text = "a\r\n\r\nb\r\n"
    d = "--- f.v\n+++ f.v\n@@ -1,3 +1,3 @@\n a\n\n-b\n+c\n"
    r = patch.apply_patch(d, {"f.v": text}, ["f.v"])
    assert r.ok and r.files["f.v"] == "a\r\n\r\nc\r\n"


def test_bare_at_at_header_uses_unique_match_or_hint():
    bare = GOOD.replace("@@ -3,3 +3,3 @@", "@@")
    assert patch.apply_patch(bare, FILES, FILES).ok
    twice = "module t;\n  x = 1;\n  y = 2;\n  x = 1;\n  y = 2;\nendmodule\n"
    d = "--- t.v\n+++ t.v\n@@\n-  x = 1;\n+  x <= 1;\n"
    assert not patch.apply_patch(d, {"t.v": twice}, ["t.v"]).ok
    r = patch.apply_patch(d, {"t.v": twice}, ["t.v"], hint_line=4)
    assert r.ok and r.files["t.v"].splitlines()[3] == "  x <= 1;"


def test_stray_footer_line_is_ignored():
    assert patch.apply_patch(GOOD + "*** End of File ***\n", FILES, FILES).ok


# ---- copied line-number prefixes ("12| ") ----

NUM_FILES = {"rtl/top.v": "module top;\n  wire a;\n  sub u (\n    .x(a)\n  );\nendmodule\n"}


def test_diff_with_copied_line_numbers_still_applies():
    diff = (
        "--- a/rtl/top.v\n+++ b/rtl/top.v\n@@\n"
        " 2|   wire a;\n"
        " 3|   sub u (\n"
        "-4|     .x(a)\n"
        "+4|     .x(a),\n"
        "+5|     .y()\n"
        " 5|   );\n"
        "*** End of File ***\n"
    )
    res = patch.apply_patch(diff, NUM_FILES, ["rtl/top.v"], hint_line=3)
    assert res.ok, res.error
    assert res.files["rtl/top.v"] == "module top;\n  wire a;\n  sub u (\n    .x(a),\n    .y()\n  );\nendmodule\n"


def test_numbered_diff_with_one_digit_numbers_and_blank_lines():
    files = {"a.v": "line one\n\nline three\n"}
    diff = "--- a/a.v\n+++ b/a.v\n@@\n 1| line one\n 2| \n-3| line three\n+3| line 3\n"
    assert patch.apply_patch(diff, files, ["a.v"]).files["a.v"] == "line one\n\nline 3\n"


def test_plain_diff_is_not_treated_as_numbered():
    assert patch.strip_line_numbers("--- a/a.v\n+++ b/a.v\n@@\n-x\n+y\n") is None
    # code that merely starts with digits and a pipe is left alone
    diff = "--- a/a.v\n+++ b/a.v\n@@\n 1|x\n-a\n+b\n z\n w\n"
    assert patch.strip_line_numbers(diff) is None


def test_bad_numbered_diff_returns_the_original_error():
    diff = "--- a/rtl/top.v\n+++ b/rtl/top.v\n@@\n 2| nothing like this\n-3| nor this\n+3| x\n"
    res = patch.apply_patch(diff, NUM_FILES, ["rtl/top.v"])
    assert not res.ok and "match" in res.error


def test_removed_line_starting_with_two_dashes_is_not_a_file_header():
    from llm import patch

    diff = "--- a/a.v\n+++ b/a.v\n@@ -1,3 +1,2 @@\n x\n--- old note\n y\n"
    res = patch.apply_patch(diff, {"a.v": "x\n-- old note\ny\n"}, ["a.v"])
    assert res.ok, res.error
    assert res.files["a.v"] == "x\ny\n"


def test_second_file_header_after_a_hunk_is_still_found():
    from llm import patch

    diff = ("--- a/a.v\n+++ b/a.v\n@@ -1 +1 @@\n-x\n+X\n"
            "--- a/b.v\n+++ b/b.v\n@@ -1 +1 @@\n-y\n+Y\n")
    res = patch.apply_patch(diff, {"a.v": "x\n", "b.v": "y\n"}, ["a.v", "b.v"])
    assert res.ok, res.error
    assert res.files == {"a.v": "X\n", "b.v": "Y\n"}


def test_wrong_indentation_is_repaired_when_the_lines_match_uniquely():
    files = {"a.v": "module a;\n    always @(*) begin\n        x = 1;\n        y = 2;\n    end\nendmodule\n"}
    diff = "--- a.v\n+++ a.v\n@@\n-      x = 1;\n+      x = 3;\n"  # 6 spaces instead of 8
    r = patch.apply_patch(diff, files, ["a.v"])
    assert r.ok and "        x = 3;\n" in r.files["a.v"] and "        y = 2;" in r.files["a.v"]


def test_wrong_indentation_with_two_possible_places_is_still_rejected():
    files = {"a.v": "    x = 1;\n        x = 1;\n"}
    diff = "--- a.v\n+++ a.v\n@@\n- x = 1;\n+ x = 2;\n"
    assert not patch.apply_patch(diff, files, ["a.v"]).ok


def test_different_text_is_not_matched_loosely():
    files = {"a.v": "    x = 1;\n"}
    diff = "--- a.v\n+++ a.v\n@@\n-  x = 9;\n+  x = 2;\n"
    r = patch.apply_patch(diff, files, ["a.v"])
    assert not r.ok and "does not match" in r.error
