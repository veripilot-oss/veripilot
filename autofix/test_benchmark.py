"""Tests for autofix.benchmark (run_benchmark and the --benchmark / --project flags)."""

import json
from types import SimpleNamespace

import pytest

from autofix import benchmark, core


def _loader(bugs):
    """A fake benchmarks.loader with one design `d` and the given bug dicts."""
    return SimpleNamespace(
        load_manifest=lambda: {"designs": {"d": {"bugs": bugs}, "e": {"bugs": [
            {"bug_id": "e-lint", "category": "lint", "lint_rule": "LATCH", "multi_file": False}]}}},
        load_benchmark=lambda design, bug_id: {"benchmarks/d/a.v": "x", "benchmarks/d/b.v": "y"},
        lint_project=lambda files, design: [],
        run_project_testbench=lambda files, design: "PASS",
    )


LINT = {"bug_id": "d-lint", "category": "lint", "lint_rule": "BLKSEQ", "multi_file": False}
FUNC = {"bug_id": "d-func", "category": "functional", "lint_rule": None, "multi_file": True}


def _result(status, before, after, rules_before, rules_after=None, kept_files=(), verified=True):
    res = {"design": "d", "status": status, "rules_before": rules_before, "fixed_files": {k: "t" for k in kept_files},
           "fixed_lines": {}, "testbench": after, "attempts": []}
    if rules_after is not None:
        res["rules_after"] = rules_after
    if status != "nothing to fix":
        res["attempts"] = [{"rule": "BLKSEQ", "file": "a.v", "line": 3, "before": "", "after": "", "verified": verified,
                            "note": "ok" if verified else "declined", "regression_before": before}]
    return res


def _fix(table):
    def fix(proj, rules, lint_impl=None, test_impl=None):
        assert proj.editable == list(proj.files)  # every benchmark file may be edited
        assert lint_impl(proj.files) == [] and test_impl(proj.files) == "PASS"  # wired to the loader
        return table[proj.name]
    return fix


def test_lint_bug_fixed_when_rule_cleared_and_testbench_passes():
    rep = benchmark.run_benchmark([], loader=_loader([LINT]), designs=["d"],
                                  fix=_fix({"d-lint": _result("kept", "PASS", "PASS", ["BLKSEQ"], [], ["a.v"])}))
    row = rep["bugs"][0]
    assert row["outcome"] == "fixed" and row["target_cleared"] is True  # [] remaining counts as cleared
    assert row["changed_files"] == ["a.v"] and row["testbench_before"] == "PASS"
    assert rep["summary"]["lint_fixed"] == 1 and rep["summary"]["lint_total"] == 1


@pytest.mark.parametrize("res", [
    _result("reverted", "PASS", "PASS", ["BLKSEQ"], ["BLKSEQ"], verified=False),     # fix declined
    _result("kept", "PASS", "FAIL", ["BLKSEQ"], [], ["a.v"]),                        # testbench broke
    _result("kept", "PASS", "PASS", ["BLKSEQ"], ["BLKSEQ"], ["a.v"]),                # rule still there
    _result("nothing to fix", None, "PASS", ["BLKSEQ"]),                             # nothing applied
])
def test_lint_bug_not_fixed(res):
    rep = benchmark.run_benchmark([], loader=_loader([LINT]), designs=["d"], fix=_fix({"d-lint": res}))
    assert rep["bugs"][0]["outcome"] == "not fixed" and rep["summary"]["lint_fixed"] == 0


def test_functional_bug_left_failing_is_the_expected_result():
    res = _result("nothing to fix", None, "FAIL", [])
    rep = benchmark.run_benchmark([], loader=_loader([FUNC]), designs=["d"], fix=_fix({"d-func": res}))
    row = rep["bugs"][0]
    assert row["outcome"] == "still failing" and row["testbench_before"] == "FAIL" and row["target_cleared"] is None
    assert rep["summary"]["functional_still_failing"] == 1 and rep["summary"]["functional_fixed"] == 0


def test_functional_bug_that_passes_after_a_fix_is_reported_as_fixed():
    res = _result("kept", "FAIL", "PASS", ["WIDTHEXPAND"], [], ["a.v"])
    rep = benchmark.run_benchmark([], loader=_loader([FUNC]), designs=["d"], fix=_fix({"d-func": res}))
    assert rep["bugs"][0]["outcome"] == "fixed" and rep["summary"]["functional_fixed"] == 1


def test_declined_attempts_are_listed():
    res = _result("reverted", "PASS", "PASS", ["BLKSEQ"], ["BLKSEQ"], verified=False)
    row = benchmark.run_benchmark([], loader=_loader([LINT]), designs=["d"], fix=_fix({"d-lint": res}))["bugs"][0]
    assert row["declined"] == [{"rule": "BLKSEQ", "file": "a.v", "line": 3, "note": "declined"}]


def test_filters_and_unknown_names():
    table = {"d-lint": _result("nothing to fix", None, "PASS", []), "d-func": _result("nothing to fix", None, "FAIL", []),
             "e-lint": _result("nothing to fix", None, "PASS", [])}
    ld = _loader([LINT, FUNC])
    assert [r["bug_id"] for r in benchmark.run_benchmark([], loader=ld, fix=_fix(table))["bugs"]] == ["d-lint", "d-func", "e-lint"]
    assert [r["bug_id"] for r in benchmark.run_benchmark([], loader=ld, designs=["e"], fix=_fix(table))["bugs"]] == ["e-lint"]
    assert [r["bug_id"] for r in benchmark.run_benchmark([], loader=ld, bug_ids=["d-func"], fix=_fix(table))["bugs"]] == ["d-func"]
    with pytest.raises(KeyError):
        benchmark.run_benchmark([], loader=ld, designs=["nope"], fix=_fix(table))
    with pytest.raises(KeyError):
        benchmark.run_benchmark([], loader=ld, bug_ids=["nope"], fix=_fix(table))


def test_progress_is_called_once_per_bug():
    seen = []
    table = {"d-lint": _result("nothing to fix", None, "PASS", []), "e-lint": _result("nothing to fix", None, "PASS", [])}
    benchmark.run_benchmark([], loader=_loader([LINT]), fix=_fix(table), progress=seen.append)
    assert [r["bug_id"] for r in seen] == ["d-lint", "e-lint"]


def test_cli_rejects_benchmark_with_project(capsys):
    with pytest.raises(SystemExit):
        core.main(["--benchmark", "--project", "x"], rules=[])


def test_cli_unknown_design_exits_2(capsys):
    assert core.main(["--benchmark", "--design", "nope"], rules=[]) == 2
    assert "unknown benchmark design" in capsys.readouterr().out


# ---- real Verilator ------------------------------------------------------------------

def test_real_benchmark_bug_through_the_cli(tmp_path, capsys):
    out = tmp_path / "bench.json"
    code = core.main(["--benchmark", "--bug", "fifo-lint-blkseq", "--benchmark-out", str(out)])
    assert code == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    row = rep["bugs"][0]
    assert row["bug_id"] == "fifo-lint-blkseq" and row["outcome"] == "fixed" and row["testbench_after"] == "PASS"
    assert rep["summary"]["lint_fixed"] == 1


def test_real_project_flag_writes_the_fixed_files(tmp_path, capsys):
    code = core.main(["--project", "examples/fifo", "--no-regress", "--out", str(tmp_path / "fixed"),
                      "--results", str(tmp_path / "results.json")])
    text = capsys.readouterr().out
    assert code == 0 and "fifo:" in text
    doc = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert doc["schema_version"] == 1 and doc["autofix"]["attempts"]
    assert list((tmp_path / "fixed" / "fifo").rglob("*.v"))
