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
    sec = _func("fixLogSection")
    assert 'folded("System prompt", r.system)' in sec
    assert 'folded("User prompt", r.user)' in sec
    assert sec.count("folded(") == 3   # reply, system and user
    fold = _func("folded")
    assert 'el("details"' in fold and "open" not in fold


def test_fix_log_shows_verdict_changed_files_and_diff():
    sec = _func("fixLogSection")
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
