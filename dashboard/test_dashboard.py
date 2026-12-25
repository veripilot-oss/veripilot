"""Static checks on the dashboard (no browser or Node needed)."""

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
JS = (HERE / "app.js").read_text(encoding="utf-8")
HTML = (HERE / "index.html").read_text(encoding="utf-8")

VERDICTS = ["verified", "progress", "rejected", "nofix", "no_llm", "invalid_patch", "warning_not_present"]


def _func(name):
    start = JS.index("function " + name)
    return JS[start:JS.index("\n}\n", start)]


def test_every_fix_log_verdict_has_a_label():
    block = JS[JS.index("const FIX_VERDICTS"):JS.index("let fixLog")]
    assert re.findall(r"^\s{2}(\w+): \{", block, re.M) == VERDICTS


def test_prompts_are_folded_away_by_default():
    # system and user prompts are only shown inside a closed <details>
    sec = _func("fixCards")
    assert 'folded("System prompt", r.system)' in sec
    assert 'folded("User prompt", r.user)' in sec
    assert sec.count("folded(") == 3   # reply, system and user
    fold = _func("folded")
    assert 'el("details"' in fold and "open" not in fold


def test_fix_log_shows_verdict_changed_files_and_diff():
    sec = _func("fixCards")
    for needle in ("FIX_VERDICTS[r.verdict]", "changedFiles(r.diff)", "diffView(r.diff)",
                   "r.tb_before", "r.tb_after", "r.note"):
        assert needle in sec


def test_suggestion_is_advice_only():
    fn = _func("triageMeaning")
    assert '"suggestion"' in fn
    assert not re.search(r"x\.label\s*=[^=]", fn)   # never assigns the label
    # the verdict, pipeline, score and triage summary never read the explanation
    for name in ("verdictText", "scoreBlock", "stageInfo", "triageCell"):
        assert "explanation" not in _func(name), name


def test_no_html_injection():
    assert "innerHTML" not in JS and "insertAdjacentHTML" not in JS


def test_fix_log_input_exists():
    assert 'id="fixlog"' in HTML and 'getElementById("fixlog")' in JS


def test_per_design_health_uses_the_same_weights_and_penalties_as_health_score():
    from health import score
    m = re.search(r"const HEALTH_WEIGHTS = \{([^}]*)\}", JS)
    js_weights = {k: float(v) for k, v in re.findall(r"(\w+): ([\d.]+)", m.group(1))}
    assert js_weights == score.WEIGHTS
    assert f"ERROR_PENALTY = {score.ERROR_PENALTY:g}" in JS
    assert f"WARNING_PENALTY = {score.WARNING_PENALTY:g}" in JS


def test_overall_health_is_still_shown_as_written():
    # the page-level score block reads doc.health and never calls the per-design formula
    assert "designHealth" not in _func("scoreBlock")
    assert "h.score" in _func("scoreBlock")


def test_design_row_has_health_pass_fail_seed_history_and_fix_log():
    sec = _func("designsSection")
    assert '["Health", healthCell]' in sec and '"Health"' in sec
    assert "designStatus(doc, d)" in _func("testsCell")
    panel = _func("detailPanel")
    assert 'block("Seed history", seedHistory(r))' in panel
    assert 'block("Fix log", fixCards(mine))' in panel


def test_files_are_shown_as_full_repo_relative_keys():
    # lint rows, autofix rows and fix-log cards print the file key as stored, never a basename
    for name in ("detailPanel", "fixCards"):
        body = _func(name)
        assert "split(\"/\")" not in body and ".pop()" not in body
    assert "`${x.file}:${x.line}`" in _func("detailPanel")
    assert 'r.file || "?"' in _func("fixCards")


def test_lint_without_warnings_list_is_not_measured_like_health_score():
    from health import score
    # Python: lint with no `warnings` is skipped, so only regression counts
    doc = {"lint": {"verilator_version": "5.034"},
           "regression": {"tests": [{"design": "fifo", "test": "t", "status": "pass"},
                                    {"design": "fifo", "test": "t", "status": "fail"}]}}
    assert score.compute_health(doc)["score"] == 50.0
    # JS: the same guard, so it does not count lint as 100
    fn = _func("designHealth")
    assert "Array.isArray(doc.lint.warnings)" in fn


def test_fix_log_record_with_unknown_key_goes_to_unassigned():
    fn = _func("designOfFix")
    assert "return null" in fn or "? m[1] : null" in fn       # unknown key -> null
    sec = _func("designsSection")
    assert "designOfFix(doc, r) === null" in sec and '"Unassigned"' in sec
    assert "fixCards(loose)" in sec
