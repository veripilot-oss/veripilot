"""Triage from the regression reruns in results.json (no rebuild), for one- and multi-file designs."""

import json

import pytest

from triage import runner


def _t(design, test, seed, status):
    return {"design": design, "test": test, "seed": seed, "status": status, "duration_s": 0.1}


def test_all_seeds_failing_is_repeatable_some_is_flaky_none_is_dropped():
    tests = [_t("uart", "tb_uart", s, "fail") for s in (1, 2, 3)]
    tests += [_t("fifo", "tb_fifo", 1, "pass"), _t("fifo", "tb_fifo", 2, "fail"), _t("fifo", "tb_fifo", 3, "pass")]
    tests += [_t("spi", "tb_spi", s, "pass") for s in (1, 2)]
    assert runner.labels_from_regression(tests) == [
        {"design": "fifo", "test": "tb_fifo", "label": "flaky", "runs": 3, "failures": 1},
        {"design": "uart", "test": "tb_uart", "label": "repeatable", "runs": 3, "failures": 3},
    ]


def test_a_rerun_of_the_same_seed_replaces_the_old_row():
    tests = [_t("uart", "tb_uart", 1, "fail"), _t("uart", "tb_uart", 2, "fail"), _t("uart", "tb_uart", 1, "pass")]
    assert runner.labels_from_regression(tests) == [
        {"design": "uart", "test": "tb_uart", "label": "flaky", "runs": 2, "failures": 1}]


def test_tests_are_separate_and_bad_rows_are_ignored():
    tests = [_t("uart", "tb_uart", 1, "fail"), _t("uart", "tb_uart_rx", 1, "pass"), {"seed": 1}, "junk"]
    rows = runner.labels_from_regression(tests)
    assert [(r["test"], r["label"]) for r in rows] == [("tb_uart", "repeatable")]


def test_timeout_counts_as_a_failure():
    rows = runner.labels_from_regression([_t("d", "tb_d", 1, "timeout"), _t("d", "tb_d", 2, "pass")])
    assert rows[0]["label"] == "flaky"


MULTI = {"examples/uart/rtl/uart.v": "module uart; endmodule\n",
         "examples/uart/rtl/uart_tx.v": "module uart_tx; endmodule\n",
         "examples/uart/tb/tb_uart.v": "module tb_uart; endmodule\n"}


def _results(tmp_path, tests, triage=None):
    doc = {"schema_version": 1,
           "run": {"id": "r", "started_at": "2026-12-20T00:00:00Z", "verilator_version": "5.034"},
           "regression": {"generated_at": "2026-12-20T00:00:00Z", "tests": tests}}
    if triage is not None:
        doc["triage"] = {"generated_at": "2026-12-20T00:00:00Z", "labels": triage}
    p = tmp_path / "results.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_triage_from_results_writes_only_the_triage_section(tmp_path):
    tests = [_t("uart", "tb_uart", s, st) for s, st in ((1, "fail"), (2, "pass"), (3, "fail"))]
    stale = [{"design": "spi", "test": "tb_spi", "label": "repeatable"}]
    p = _results(tmp_path, tests + [_t("spi", "tb_spi", 1, "pass")], stale)
    before = json.loads(p.read_text(encoding="utf-8"))
    rows = runner.triage_from_results(p)
    after = json.loads(p.read_text(encoding="utf-8"))
    assert rows == [{"design": "uart", "test": "tb_uart", "label": "flaky", "runs": 3, "failures": 2}]
    assert after["schema_version"] == 1 and after["run"] == before["run"]
    assert after["regression"] == before["regression"]
    # spi now passes on every seed, so its stale failure label is removed
    assert after["triage"]["labels"] == rows


def test_suggestion_gets_multifile_keys_and_never_changes_the_label(tmp_path):
    tests = [_t("uart", "tb_uart", s, "fail") for s in (1, 2)]
    p = _results(tmp_path, tests)
    seen = {}

    def fake(test, log, files, label, **kw):
        seen.update(test=test, log=log, keys=sorted(files), label=label, kw=kw)
        return {"text": "uart_tx never leaves IDLE.", "source": "llm", "note": "advice"}

    rows = runner.triage_from_results(p, explain=True, explain_fn=fake, complete_fn="cf",
                                      files_for=lambda d: MULTI if d == "uart" else {})
    assert seen == {"test": "tb_uart", "log": "seed 1: FAIL\nseed 2: FAIL", "keys": sorted(MULTI),
                    "label": "repeatable", "kw": {"complete_fn": "cf"}}
    row = json.loads(p.read_text(encoding="utf-8"))["triage"]["labels"][0]
    assert (row["label"], row["runs"], row["failures"]) == ("repeatable", 2, 2)
    assert row["explanation"]["text"] == "uart_tx never leaves IDLE."


def test_broken_explainer_still_writes_labels(tmp_path):
    p = _results(tmp_path, [_t("uart", "tb_uart", 1, "fail")])

    def boom(*a, **k):
        raise RuntimeError("no network")

    rows = runner.triage_from_results(p, explain=True, explain_fn=boom, files_for=lambda d: MULTI)
    assert rows[0]["label"] == "repeatable" and "explanation" not in rows[0]


def test_missing_or_corrupt_results_is_an_error(tmp_path):
    with pytest.raises(RuntimeError):
        runner.triage_from_results(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError):
        runner.triage_from_results(bad)


def test_project_files_uses_load_project_keys(tmp_path):
    u = tmp_path / "examples" / "uart"
    (u / "rtl").mkdir(parents=True)
    (u / "rtl" / "uart.v").write_text("module uart; endmodule\n", encoding="utf-8")
    (u / "rtl" / "uart_tx.v").write_text("module uart_tx; endmodule\n", encoding="utf-8")
    (u / "veripilot.toml").write_text('name = "uart"\ntop = "uart"\nsources = ["rtl/uart.v", "rtl/uart_tx.v"]\n',
                                      encoding="utf-8")
    files = runner.project_files("uart", tmp_path)
    assert sorted(files) == ["examples/uart/rtl/uart.v", "examples/uart/rtl/uart_tx.v"]
    assert runner.project_files("missing", tmp_path) == {}


def test_cli_from_results(tmp_path, capsys):
    p = _results(tmp_path, [_t("uart", "tb_uart", 1, "fail"), _t("uart", "tb_uart", 2, "pass")])
    assert runner.main(["--from-results", str(p)]) == 0
    assert "label=flaky" in capsys.readouterr().out
    assert json.loads(p.read_text(encoding="utf-8"))["triage"]["labels"][0]["label"] == "flaky"


def _capture_files(seen):
    def fake(test, log, files, label, **kw):
        seen["files"] = dict(files)
        return {"text": "x", "source": "llm", "note": "advice"}
    return fake


def test_variant_is_passed_through_to_the_files_triage_reads(tmp_path):
    from core.project import load_project
    p = _results(tmp_path, [_t("fifo", "tb_fifo", 1, "fail")])
    seen = {}
    runner.triage_from_results(p, explain=True, explain_fn=_capture_files(seen), variant="golden")
    golden = dict(load_project(runner.REPO_ROOT / "examples" / "fifo", variant="golden",
                               repo_root=runner.REPO_ROOT).files)
    assert seen["files"] == golden
    assert all("/golden/" in k for k in seen["files"] if k.endswith("fifo.v") and "tb_" not in k)


def test_any_load_error_falls_back_and_is_logged(tmp_path, monkeypatch, capsys):
    import core.project as cp

    def bad(*a, **k):
        raise KeyError("top")

    monkeypatch.setattr(cp, "load_project", bad)
    p = _results(tmp_path, [_t("uart", "tb_uart", 1, "fail")])
    seen = {}
    rows = runner.triage_from_results(p, explain=True, explain_fn=_capture_files(seen))
    assert rows[0]["label"] == "repeatable" and seen["files"] == {}
    err = capsys.readouterr().err
    assert "uart" in err and "KeyError" in err and "top" in err


def test_keyboard_interrupt_is_not_swallowed(monkeypatch):
    import core.project as cp

    def stop(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(cp, "load_project", stop)
    with pytest.raises(KeyboardInterrupt):
        runner.project_files("uart")
