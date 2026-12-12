"""Tests for benchmarks/loader.py."""

from benchmarks.loader import lint_project, load_benchmark, run_project_testbench


def test_golden_fifo_passes():
    proj = load_benchmark("fifo")
    assert len(proj) == 3
    assert lint_project(proj, "fifo") == []
    assert run_project_testbench(proj, "fifo") == "PASS"


def test_lint_bug_warns_and_passes():
    proj = load_benchmark("fifo", "fifo-lint-blkseq")
    warns = lint_project(proj, "fifo")
    assert any(rule == "BLKSEQ" for rule, _, _ in warns)
    assert run_project_testbench(proj, "fifo") == "PASS"


def test_functional_bug_fails():
    proj = load_benchmark("fifo", "fifo-func-full-offbyone")
    assert run_project_testbench(proj, "fifo") == "FAIL"
