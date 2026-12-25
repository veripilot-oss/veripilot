"""Tests for same-seed flaky detection, failure-rate test ranking, and Harish's UART bugs."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from benchmarks.loader import load_benchmark
from regress import (
    compare_seed_reruns,
    compute_failure_rates,
    detect_flaky,
    detect_flaky_seeds,
    rank_tests,
    runner,
    to_triage_entry,
)
from regress.flaky import main as flaky_main
from regress.ranking import main as ranking_main

REPO_ROOT = Path(__file__).resolve().parent.parent


def _verilator_ok() -> bool:
    try:
        return runner.verilator_version() == runner.REQUIRED_VERILATOR
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        return False


def _uart_files(bug_id: str | None = None) -> dict[str, str]:
    files = load_benchmark("uart", bug_id)
    tb_path = REPO_ROOT / "benchmarks" / "uart" / "golden" / "tb_uart.v"
    files["benchmarks/uart/golden/tb_uart.v"] = tb_path.read_text(encoding="utf-8")
    return files


# ---- same-seed flaky detection ---------------------------------------------------------

def test_compare_seed_reruns_classifications():
    p = compare_seed_reruns(["PASS", "pass", "PASS"])
    assert p["flaky"] is False and p["classification"] == "pass" and p["failures"] == 0

    rep = compare_seed_reruns(["FAIL", "fail", "TIMEOUT"])
    assert rep["flaky"] is False and rep["classification"] == "repeatable" and rep["failures"] == 3

    flk = compare_seed_reruns(["PASS", "FAIL", "PASS"])
    assert flk["flaky"] is True and flk["classification"] == "flaky" and flk["passes"] == 2 and flk["failures"] == 1

    nb = compare_seed_reruns(["NOT BUILDABLE"])
    assert nb["flaky"] is False and nb["build_error"] is True and nb["classification"] == "not_buildable"


def test_detect_flaky_reruns_same_seed_and_compares(tmp_path, monkeypatch):
    seen_seeds = []
    outcomes = iter(["PASS", "FAIL", "PASS"])

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        if "--binary" in cmd:
            mdir = Path(cmd[cmd.index("--Mdir") + 1])
            top = cmd[cmd.index("--top-module") + 1]
            mdir.mkdir(parents=True, exist_ok=True)
            exe_name = f"V{top}.exe" if runner.os.name == "nt" else f"V{top}"
            (mdir / exe_name).write_text("exe", encoding="utf-8", newline="\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        seed_arg = next(a for a in cmd if "+verilator+seed+" in str(a))
        seen_seeds.append(int(str(seed_arg).rsplit("+", 1)[1]))
        verdict = next(outcomes)
        return subprocess.CompletedProcess(cmd, 0, f"{verdict}\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    files = {"rtl/dut.v": "module dut; endmodule\n", "tb/tb_dut.v": "module tb_dut; endmodule\n"}
    cache_dir = tmp_path / "cache"

    res = detect_flaky(files, top="tb_dut", seed=42, reruns=3, cache_dir=cache_dir)
    assert res["seed"] == 42
    assert res["flaky"] is True
    assert res["classification"] == "flaky"
    assert res["statuses"] == ["PASS", "FAIL", "PASS"]
    assert seen_seeds == [42, 42, 42]


def test_detect_flaky_validation_and_multi_seed():
    with pytest.raises(ValueError, match="reruns"):
        detect_flaky({}, reruns=1)

    calls = []

    def stub_runner(_files, _tb=None, *, seed=1, **_kw):
        calls.append(seed)
        if seed == 2 and calls.count(2) == 2:
            return "FAIL"
        return "PASS"

    multi = detect_flaky_seeds({}, seeds=[1, 2], reruns=2, runner_fn=stub_runner)
    assert multi["any_flaky"] is True
    assert multi["flaky_seeds"] == [2]
    assert multi["per_seed"][0]["classification"] == "pass"
    assert multi["per_seed"][1]["classification"] == "flaky"


def test_flaky_cli_returns_nonzero_when_flaky(tmp_path, monkeypatch, capsys):
    ex = tmp_path / "ex"
    ex.mkdir()
    verdicts = iter(["PASS", "FAIL", "PASS"])
    monkeypatch.setattr("regress.flaky.run_one_seed", lambda *a, **kw: next(verdicts))
    rc = flaky_main([str(ex), "--seed", "5", "--reruns", "3", "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["flaky"] is True and out["seed"] == 5


def test_flaky_cli_on_real_example_directory_mocked(tmp_path, monkeypatch, capsys):
    seen_cmds = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        seen_cmds.append(list(cmd))
        if "--binary" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner, "DEFAULT_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    fifo_dir = REPO_ROOT / "examples" / "fifo"
    rc = flaky_main([str(fifo_dir), "--seed", "1", "--reruns", "2", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["classification"] == "pass" and out["runs"] == 2
    assert any("examples/fifo/golden/fifo.v" in str(a) for a in seen_cmds[0])
    assert any("examples/fifo/tb_fifo.v" in str(a) for a in seen_cmds[0])

    triage_row = to_triage_entry(out, design="fifo", test="tb_fifo")
    assert triage_row == {"design": "fifo", "test": "tb_fifo", "label": "pass", "runs": 2, "failures": 0}


@pytest.mark.skipif(not _verilator_ok(), reason="Verilator 5.034 not available")
def test_flaky_cli_on_real_example_directory_verilator(capsys):
    fifo_dir = REPO_ROOT / "examples" / "fifo"
    rc = flaky_main([str(fifo_dir), "--seed", "1", "--reruns", "2", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["classification"] == "pass" and out["statuses"] == ["PASS", "PASS"]


# ---- test ranking by past failure rate -------------------------------------------------

def test_compute_failure_rates_and_rank_tests(tmp_path):
    results_doc = {
        "schema_version": 1,
        "run": {"id": "r1", "started_at": "2026-01-01T00:00:00Z", "verilator_version": "5.034"},
        "regression": {
            "generated_at": "2026-01-01T00:00:00Z",
            "tests": [
                {"design": "uart", "test": "tb_pass", "status": "pass", "seed": 1, "duration_s": 0.1},
                {"design": "uart", "test": "tb_pass", "status": "pass", "seed": 2, "duration_s": 0.1},
                {"design": "uart", "test": "tb_half", "status": "fail", "seed": 1, "duration_s": 0.1},
                {"design": "uart", "test": "tb_half", "status": "pass", "seed": 2, "duration_s": 0.1},
                {"design": "uart", "test": "tb_always", "status": "fail", "seed": 1, "duration_s": 0.1},
                {"design": "uart", "test": "tb_always", "status": "fail", "seed": 2, "duration_s": 0.1},
                {"design": "fifo", "test": "tb_always", "status": "pass", "seed": 1, "duration_s": 0.1},
            ],
        },
    }
    res_file = tmp_path / "results.json"
    res_file.write_text(json.dumps(results_doc), encoding="utf-8", newline="\n")

    rates = compute_failure_rates(res_file, design="uart")
    assert rates["tb_always"]["failure_rate"] == 1.0
    assert rates["tb_half"]["failure_rate"] == 0.5
    assert rates["tb_pass"]["failure_rate"] == 0.0

    # Unseen tests run first in input order, then failing tests by descending failure rate, then passing tests
    ranked = rank_tests(["tb_new_a", "tb_pass", "tb_half", "tb_new_b", "tb_always"], res_file, design="uart")
    assert ranked == ["tb_new_a", "tb_new_b", "tb_always", "tb_half", "tb_pass"]

    # Also supports dict entries
    dict_ranked = rank_tests([{"test": "tb_pass"}, {"test": "tb_always"}], results_doc, design="uart")
    assert [d["test"] for d in dict_ranked] == ["tb_always", "tb_pass"]


def test_ranking_cli(tmp_path, capsys):
    res_file = tmp_path / "results.json"
    res_file.write_text(
        json.dumps({
            "regression": {
                "tests": [
                    {"design": "uart", "test": "t_low", "status": "pass", "seed": 1},
                    {"design": "uart", "test": "t_high", "status": "fail", "seed": 1},
                ]
            }
        }),
        encoding="utf-8",
        newline="\n",
    )
    assert ranking_main(["--results", str(res_file), "--tests", "t_low", "t_high", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["test"] for row in payload] == ["t_high", "t_low"]


# ---- Harish's UART bugs ----------------------------------------------------------------

def test_harish_uart_bugs_runner_mocked(monkeypatch):
    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        if "--binary" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        baud_text = (Path(cwd) / "benchmarks" / "uart" / "golden" / "uart_baud.v").read_text(encoding="utf-8")
        if "CLKS_PER_BIT" in baud_text and "- 2" in baud_text:
            return subprocess.CompletedProcess(cmd, 0, "FAIL: data mismatch\n", "")
        uart_text = (Path(cwd) / "benchmarks" / "uart" / "golden" / "uart.v").read_text(encoding="utf-8")
        if "!baud_en" in uart_text or "~baud_en" in uart_text or "baud_tick" in uart_text and "!" in uart_text:
            return subprocess.CompletedProcess(cmd, 0, "FAIL: data mismatch\n", "")
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    for bug_id in (None, "uart-lint-combdly", "uart-func-baud-offbyone", "uart-multifile-en-inverted"):
        verdict = runner.run_one_seed(
            _uart_files(bug_id),
            "benchmarks/uart/golden/tb_uart.v",
            include_dirs=["benchmarks/uart/golden"],
            top="tb_uart",
            use_cache=False,
        )
        assert verdict in ("PASS", "FAIL")


@pytest.mark.skipif(not _verilator_ok(), reason="Verilator 5.034 not available")
def test_harish_uart_bugs_with_verilator_flaky_and_ranking():
    expected = [
        ("golden", None, "PASS"),
        ("uart-lint-combdly", "uart-lint-combdly", "PASS"),
        ("uart-func-baud-offbyone", "uart-func-baud-offbyone", "FAIL"),
        ("uart-multifile-en-inverted", "uart-multifile-en-inverted", "FAIL"),
    ]
    history = []
    for label, bug_id, want in expected:
        files = _uart_files(bug_id)
        got = runner.run_one_seed(
            files,
            "benchmarks/uart/golden/tb_uart.v",
            include_dirs=["benchmarks/uart/golden"],
            top="tb_uart",
            seed=1,
            use_cache=False,
        )
        assert got == want, f"{label}: expected {want}, got {got}"
        history.append({"design": "uart", "test": label, "status": "pass" if got == "PASS" else "fail", "seed": 1})

        if bug_id == "uart-func-baud-offbyone":
            flk = detect_flaky(
                files,
                "benchmarks/uart/golden/tb_uart.v",
                include_dirs=["benchmarks/uart/golden"],
                top="tb_uart",
                seed=1,
                reruns=2,
            )
            assert flk["classification"] == "repeatable" and flk["flaky"] is False

    ranked = rank_tests(["golden", "uart-lint-combdly", "uart-func-baud-offbyone", "uart-multifile-en-inverted"], history)
    assert set(ranked[:2]) == {"uart-func-baud-offbyone", "uart-multifile-en-inverted"}
