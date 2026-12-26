"""Offline tests for the richer explanation: log parsing, file ordering, reply splitting.

The model is always a stub. Nothing here needs a key, a network or Verilator.
"""

import pytest

from triage.explain import explain_failure, parse, pick_anchor

TB = "module tb_fifo;\n  fifo dut();\n  initial $display(\"FAIL: data mismatch at 3: got 0f\");\nendmodule\n"
DUT = "module fifo(input clk);\n  reg [3:0] wr_ptr;\nendmodule\n"
OTHER = "module unrelated;\nendmodule\n"
FILES = {"rtl/other.v": OTHER, "rtl/fifo.v": DUT, "tb/tb_fifo.v": TB}
STRUCTURED = ("Likely cause: the write pointer is possibly never reset.\n"
              "Where to look: rtl/fifo.v line 2, wr_ptr.\n"
              "Check next: print wr_ptr after reset.")


# ---- parse_failure ----
def test_parse_fail_line_with_values():
    f = parse.parse_failure("noise\nFAIL: data mismatch at 3: got 0f, expected 1a\n")
    assert f["kind"] == "fail" and f["check"] == "data mismatch at 3: got 0f, expected 1a"
    assert f["got"] == "0f" and f["expected"] == "1a"


def test_parse_time_and_locations():
    log = "%Error: rtl/fifo.v:12:5: Assertion failed at 40 ns\nFAIL: reset\n"
    f = parse.parse_failure(log)
    assert f["kind"] == "fail" and f["check"] == "reset"
    assert f["time"] == "40ns"
    assert {"file": "rtl/fifo.v", "line": 12} in f["locations"]


def test_parse_simulator_error_without_fail_line():
    f = parse.parse_failure("%Error: tb/tb_fifo.v:7: Assertion failed\n")
    assert f["kind"] == "error" and f["locations"][0] == {"file": "tb/tb_fifo.v", "line": 7}


@pytest.mark.parametrize("log,kind", [("", "no output"), (None, "no output"), ("   \n", "no output"),
                                      ("simulation timeout", "timeout"), ("just text", "no failure line")])
def test_parse_other_kinds(log, kind):
    f = parse.parse_failure(log)
    assert f["kind"] == kind and f["locations"] == [] and f["check"] is None


def test_parse_locations_are_capped_and_unique():
    log = "\n".join(f"x a{i}.v:{i}" for i in range(20)) + "\nx a1.v:1\n"
    locs = parse.parse_failure(log)["locations"]
    assert len(locs) == parse.MAX_LOCATIONS and len({(l["file"], l["line"]) for l in locs}) == len(locs)


def test_summarize_lists_only_found_facts():
    text = parse.summarize(parse.parse_failure("FAIL: reset\n"))
    assert "First failing check: reset" in text and "Got" not in text and "Places" not in text


# ---- split_reply ----
def test_split_reply_three_parts():
    got = parse.split_reply(STRUCTURED)
    assert got == {"Likely cause": "the write pointer is possibly never reset.",
                   "Where to look": "rtl/fifo.v line 2, wr_ptr.", "Check next": "print wr_ptr after reset."}


def test_split_reply_handles_bold_bullets_and_continuations():
    got = parse.split_reply("- **Likely cause**: first part\n  second part\n* Where to look: rtl/a.v")
    assert got == {"Likely cause": "first part second part", "Where to look": "rtl/a.v"}


@pytest.mark.parametrize("reply", ["The count likely stops at 15.", "", "Where to look: rtl/a.v", None])
def test_split_reply_none_when_not_in_shape(reply):
    assert parse.split_reply(reply) is None


# ---- pick_anchor ----
def test_anchor_prefers_file_named_in_log():
    assert pick_anchor(FILES, [{"file": "rtl/fifo.v", "line": 2}]) == ("rtl/fifo.v", 2)


def test_anchor_matches_by_file_name_when_paths_differ():
    assert pick_anchor(FILES, [{"file": "fifo.v", "line": 9}]) == ("rtl/fifo.v", 9)


def test_anchor_falls_back_to_testbench_then_first():
    assert pick_anchor(FILES, []) == ("tb/tb_fifo.v", 1)
    assert pick_anchor({"a.v": "x", "b.v": "y"}, []) == ("a.v", 1)


# ---- explain_failure ----
def _run(log, files=FILES, reply=STRUCTURED, **kw):
    seen = {}

    def complete(prompt, **k):
        seen["prompt"], seen["system"] = prompt, k.get("system")
        return reply

    return explain_failure("tb_fifo", log, files, "repeatable", complete, **kw), seen


def test_prompt_carries_facts_log_and_label():
    out, seen = _run("FAIL: data mismatch at 3: got 0f, expected 1a\n")
    p = seen["prompt"]
    assert "First failing check: data mismatch" in p and "Got: 0f" in p and "Expected: 1a" in p
    assert "FAIL: data mismatch at 3" in p and "repeatable" in p
    assert "Likely cause" in seen["system"] and "Where to look" in seen["system"]


def test_structured_reply_gets_fields_and_keeps_text():
    out, _ = _run("FAIL: reset\n")
    assert out["text"] == STRUCTURED and out["source"] == "llm" and "suggestion" in out["note"].lower()
    assert out["fields"]["Where to look"].startswith("rtl/fifo.v")


def test_plain_reply_still_works_without_fields():
    out, _ = _run("FAIL: x\n", reply="  The count likely stops at 15.  ")
    assert out["text"] == "The count likely stops at 15." and "fields" not in out


def test_file_the_log_names_comes_first():
    _, seen = _run("%Error: rtl/fifo.v:2: bad\nFAIL: x\n")
    p = seen["prompt"]
    assert p.index("=== FILE: rtl/fifo.v") < p.index("=== FILE: tb/tb_fifo.v")


def test_testbench_first_when_log_names_nothing():
    _, seen = _run("FAIL: x\n")
    p = seen["prompt"]
    assert p.index("=== FILE: tb/tb_fifo.v") < p.index("=== FILE: rtl/other.v")


def test_dependency_ranked_before_unrelated_file():
    _, seen = _run("FAIL: x\n")
    p = seen["prompt"]
    assert p.index("=== FILE: rtl/fifo.v") < p.index("=== FILE: rtl/other.v")


def test_small_budget_trims_instead_of_dropping_the_anchor():
    big = {"tb/tb_big.v": "module tb_big;\n" + "  // pad\n" * 400 + "endmodule\n", "rtl/dut.v": DUT}
    _, seen = _run("FAIL: x\n", files=big, budget_tokens=200)
    assert "=== FILE: tb/tb_big.v" in seen["prompt"] and "showing lines" in seen["prompt"]


@pytest.mark.parametrize("reply", [None, "", "   \n"])
def test_empty_or_missing_reply_is_none(reply):
    assert _run("FAIL: x\n", reply=reply)[0] is None


def test_no_files_and_no_log_still_ask_the_model():
    out, seen = _run("", files={}, reply="Likely cause: unknown.")
    assert out["text"] == "Likely cause: unknown." and "(no output)" in seen["prompt"]
    assert "(none fit the budget)" in seen["prompt"]


def test_rate_limit_style_none_from_client_gives_none():
    assert explain_failure("t", "FAIL: x", FILES, "flaky", lambda p, **k: None) is None


# ---- paths and noise in real simulator logs ----
REAL = ("FAIL: data mismatch at 3: got 0f\n"
        "- C:/Users/Dell/work/repo/benchmarks/fifo/golden\\tb_fifo.v:40: Verilog $finish\n"
        "- Verilator: cpu 0.000 s on 1 threads; alloced 6 MB\n")


def test_localize_swaps_absolute_paths_for_project_keys():
    out = parse.localize(REAL, {"tb/tb_fifo.v": TB})
    assert "tb/tb_fifo.v:40" in out and "Dell" not in out and "C:" not in out


def test_localize_uses_bare_name_when_not_a_project_file_or_ambiguous():
    assert parse.localize("/home/u/x/other.v:3: e", {"a/tb_fifo.v": TB}) == "other.v:3: e"
    assert parse.localize("/h/tb_fifo.v:3: e", {"a/tb_fifo.v": TB, "b/tb_fifo.v": TB}) == "tb_fifo.v:3: e"


def test_clean_log_drops_simulator_noise():
    assert "Verilator: cpu" not in parse.clean_log(REAL, {})


def test_windows_drive_path_is_parsed_as_one_location():
    f = parse.parse_failure("- C:/Users/x/rtl/fifo.v:12: Verilog $finish\n")
    assert f["locations"] == [{"file": "C:/Users/x/rtl/fifo.v", "line": 12}]


def test_prompt_never_contains_the_local_folder():
    _, seen = _run(REAL)
    assert "Dell" not in seen["prompt"] and "C:/" not in seen["prompt"]
    assert "tb/tb_fifo.v:40" in seen["prompt"] and "Verilator: cpu" not in seen["prompt"]
    assert seen["prompt"].index("=== FILE: tb/tb_fifo.v") < seen["prompt"].index("=== FILE: rtl/other.v")
