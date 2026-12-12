"""The optional triage `explanation` is advice only: it never changes a label or a count."""

import json
from pathlib import Path

import pytest

from triage import runner


def _row(label="repeatable"):
    return {"design": "fifo", "test": "tb_fifo", "label": label, "runs": 5, "failures": 5}


def test_explanation_added_and_label_untouched():
    calls = []

    def fake(test, log, files, label, **kw):
        calls.append((test, log, files, label, kw))
        return {"text": "The FIFO read pointer is never reset.", "source": "llm", "note": "advice only"}

    row = runner.add_explanation(_row(), "FAIL at 40ns", {"a.v": "x"}, fake, complete_fn="cf")
    assert row["label"] == "repeatable" and row["failures"] == 5 and row["runs"] == 5
    assert row["explanation"] == {"text": "The FIFO read pointer is never reset.", "source": "llm", "note": "advice only"}
    assert calls == [("tb_fifo", "FAIL at 40ns", {"a.v": "x"}, "repeatable", {"complete_fn": "cf"})]


@pytest.mark.parametrize("result", [None, {}, {"text": ""}, {"text": "   "}, "text", {"text": 3}])
def test_empty_or_bad_result_adds_nothing(result):
    row = runner.add_explanation(_row("flaky"), "", {}, lambda *a, **k: result)
    assert "explanation" not in row and row["label"] == "flaky"


def test_explainer_error_is_swallowed():
    def boom(*a, **k):
        raise RuntimeError("network down")
    row = runner.add_explanation(_row(), "", {}, boom)
    assert row == _row()


def test_passing_row_and_missing_explainer_are_skipped():
    called = []
    assert runner.add_explanation(_row("pass"), "", {}, lambda *a, **k: called.append(1)) == _row("pass")
    assert called == []
    assert runner.add_explanation(_row(), "", {}, None) == _row()


def _stub_triage(monkeypatch, results):
    logs = iter(results)
    monkeypatch.setattr(runner, "verilator_version", lambda: runner.REQUIRED_VERILATOR)
    monkeypatch.setattr(runner, "build_test", lambda *a, **k: Path("sim"))
    monkeypatch.setattr(runner, "run_seed_with_log", lambda *a, **k: next(logs))


def _fake_root(tmp_path):
    ex = tmp_path / "examples" / "d"
    (ex / "golden").mkdir(parents=True)
    (ex / "golden" / "d.v").write_text("module d; endmodule\n", encoding="utf-8")
    (ex / "tb_d.v").write_text("module tb_d; endmodule\n", encoding="utf-8")
    return tmp_path


def test_triage_test_passes_first_failing_log_and_files(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    _stub_triage(monkeypatch, [("pass", "PASS"), ("fail", "FAIL: seed 2"), ("fail", "FAIL: seed 3")])
    seen = {}

    def fake(test, log, files, label, **kw):
        seen.update(test=test, log=log, files=sorted(files), label=label, kw=kw)
        return {"text": "Looks seed dependent.", "source": "rule_based", "note": None}

    row = runner.triage_test("d", seeds=[1, 2, 3], root=root, explain=True, explain_fn=fake, complete_fn="cf")
    assert (row["label"], row["runs"], row["failures"]) == ("flaky", 3, 2)
    assert row["explanation"]["text"] == "Looks seed dependent."
    assert seen == {"test": "tb_d", "log": "FAIL: seed 2", "files": ["examples/d/golden/d.v", "examples/d/tb_d.v"],
                    "label": "flaky", "kw": {"complete_fn": "cf"}}


def test_triage_test_without_explain_never_calls_explainer(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    _stub_triage(monkeypatch, [("fail", "FAIL")] * 2)

    def fake(*a, **k):
        raise AssertionError("must not be called")

    row = runner.triage_test("d", seeds=[1, 2], root=root, explain_fn=fake)
    assert row["label"] == "repeatable" and "explanation" not in row


def test_label_is_the_same_with_and_without_explanation(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    seq = [("fail", "FAIL"), ("pass", "PASS"), ("fail", "FAIL")]
    _stub_triage(monkeypatch, seq)
    plain = runner.triage_test("d", seeds=[1, 2, 3], root=root)
    _stub_triage(monkeypatch, seq)
    explained = runner.triage_test("d", seeds=[1, 2, 3], root=root, explain=True,
                                   explain_fn=lambda *a, **k: {"text": "It is a real bug.", "source": "llm"})
    explained.pop("explanation")
    assert explained == plain


def test_explanation_survives_write_and_merge(tmp_path):
    out = tmp_path / "results.json"
    row = _row()
    row["explanation"] = {"text": "hint", "source": "llm", "note": None}
    runner.write_triage_section(out, [row], "5.034")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["triage"]["labels"][0]["explanation"]["text"] == "hint"
    assert doc["triage"]["labels"][0]["label"] == "repeatable"
