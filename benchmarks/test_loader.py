"""Tests for benchmarks/loader.py and benchmarks/manifest.yaml."""

import pytest

from benchmarks.loader import lint_project, load_benchmark, load_manifest, run_project_testbench

_MANIFEST = load_manifest()
_DESIGNS = list(_MANIFEST["designs"].keys())
_BUGS = [
    (design, bug["bug_id"], bug["category"], bug.get("lint_rule"))
    for design, entry in _MANIFEST["designs"].items()
    for bug in entry["bugs"]
]


@pytest.mark.parametrize("design", _DESIGNS)
def test_golden_design_lints_clean_and_passes(design):
    proj = load_benchmark(design)
    assert set(proj.keys()) == set(_MANIFEST["designs"][design]["files"])
    assert lint_project(proj, design) == []
    assert run_project_testbench(proj, design) == "PASS"


@pytest.mark.parametrize("design,bug_id,category,lint_rule", _BUGS)
def test_bug_patch_matches_manifest_expectation(design, bug_id, category, lint_rule):
    proj = load_benchmark(design, bug_id)
    assert set(proj.keys()) == set(_MANIFEST["designs"][design]["files"])
    if category == "lint":
        warns = lint_project(proj, design)
        assert any(rule == lint_rule for rule, _, _ in warns), (
            f"{bug_id}: expected lint rule {lint_rule}, got {warns}"
        )
        assert run_project_testbench(proj, design) == "PASS"
    else:
        assert lint_rule is None, (
            f"{bug_id}: functional bug should have lint_rule: null, got {lint_rule!r}"
        )
        assert run_project_testbench(proj, design) == "FAIL"
