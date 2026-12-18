"""Tests for the regression runner (single-file, multi-file, Project, caching, parallel seeds)."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from regress import runner

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from test_results_schema import validate  # noqa: E402


def test_classify():
    assert runner.classify(0, "PASS\n") == "pass"
    assert runner.classify(0, "") == "fail"                       # no PASS line
    assert runner.classify(1, "PASS\n") == "fail"                 # bad exit
    assert runner.classify(0, "FAIL: x\nPASS\n") == "fail"        # FAIL line seen
    assert runner.classify(0, "PASS\nno FAILURE here, FAIL mid-line\n") == "pass"


def test_write_section_keeps_other_sections(tmp_path):
    out = tmp_path / "results.json"
    out.write_text(json.dumps({
        "schema_version": 1,
        "run": {"id": "r", "started_at": "2026-01-01T00:00:00Z", "verilator_version": "5.034"},
        "coverage": {"generated_at": "2026-01-01T00:00:00Z", "designs": []},
    }))
    tests = [{"design": "fifo", "test": "tb_fifo", "status": "pass", "seed": 1, "duration_s": 0.1}]
    doc = runner.write_section(out, tests, "5.034")
    assert doc["coverage"]["designs"] == []
    assert doc["run"]["id"] == "r"
    assert json.loads(out.read_text())["regression"]["tests"] == tests
    assert validate(doc) == []


def test_write_section_merges_designs(tmp_path):
    out = tmp_path / "results.json"
    row = lambda d, seed, st: {"design": d, "test": f"tb_{d}", "status": st, "seed": seed, "duration_s": 0.1}
    runner.write_section(out, [row("fifo", 1, "pass")], "5.034")
    runner.write_section(out, [row("spi", 1, "pass"), row("fifo", 1, "fail")], "5.034")
    tests = json.loads(out.read_text())["regression"]["tests"]
    assert {(t["design"], t["seed"]): t["status"] for t in tests} == {
        ("fifo", 1): "fail", ("spi", 1): "pass"}


def test_main_reports_broken_verilator(monkeypatch, capsys):
    def boom():
        raise subprocess.CalledProcessError(1, "verilator")
    monkeypatch.setattr(runner, "verilator_version", boom)
    assert runner.main(["fifo"]) == 2
    assert "error" in capsys.readouterr().err


def test_write_section_creates_valid_file(tmp_path):
    out = tmp_path / "sub" / "results.json"
    runner.write_section(out, [], "5.034")
    assert validate(json.loads(out.read_text())) == []


@pytest.mark.parametrize("bad_key", ["/abs/x.v", "../x.v", "a\\b.v", "a/../b.v", ""])
def test_test_fn_rejects_bad_file_keys(bad_key):
    with pytest.raises(ValueError):
        runner.test_fn({bad_key: "module x; endmodule\n"})


def test_order_sources_puts_packages_before_modules_and_testbench_last():
    files = {
        "rtl/top.sv": "import b_pkg::*; module top; endmodule\n",
        "rtl/b_pkg.sv": "import a_pkg::*; package b_pkg; endpackage\n",
        "rtl/a_pkg.sv": "package a_pkg; endpackage\n",
        "tb/tb_top.sv": "module tb_top; endmodule\n",
    }
    ordered = runner.order_sources(sorted(files.keys()), files, ["tb/tb_top.sv"])
    assert ordered == ["rtl/a_pkg.sv", "rtl/b_pkg.sv", "rtl/top.sv", "tb/tb_top.sv"]


@pytest.mark.parametrize(
    "build_rc,sim_rc,sim_out,raise_timeout,expected",
    [
        (1, 0, "", False, "NOT BUILDABLE"),
        (0, 0, "PASS\n", False, "PASS"),
        (0, 0, "FAIL: mismatch\n", False, "FAIL"),
        (0, 1, "PASS\n", False, "FAIL"),
        (0, 0, "", True, "TIMEOUT"),
    ],
)
def test_test_fn_verdicts(monkeypatch, build_rc, sim_rc, sim_out, raise_timeout, expected):
    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        if any("--binary" in str(a) for a in cmd):
            return subprocess.CompletedProcess(cmd, build_rc, stdout="", stderr="")
        if raise_timeout:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, sim_rc, stdout=sim_out, stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    files = {
        "rtl/cnt.v": "module cnt; endmodule\n",
        "tb/tb_cnt.v": "module tb_cnt; endmodule\n",
    }
    got = runner.test_fn(files, top="tb_cnt", use_cache=False)
    assert got == expected


def test_quoted_define_uses_vc_file_and_records_build_error(monkeypatch):
    seen_cmds = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="%Error: mock syntax error")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    files = {"rtl/cnt.v": "module cnt; endmodule\n", "tb/tb_cnt.v": "module tb_cnt; endmodule\n"}
    verdict = runner.test_fn(files, top="tb_cnt", defines={"TEST_IN": "8'h5A"}, use_cache=False)
    assert verdict == "NOT BUILDABLE"
    assert "-f" in seen_cmds[0]
    assert "mock syntax error" in runner.get_last_build_error()


def test_run_one_seed_directory_is_cwd_independent_and_cleans_obj_dir(tmp_path, monkeypatch):
    proj_dir = tmp_path / "proj"
    (proj_dir / "rtl").mkdir(parents=True)
    (proj_dir / "inc").mkdir()
    (proj_dir / "tb").mkdir()
    (proj_dir / "rtl" / "defs_pkg.sv").write_text("package defs_pkg; endpackage\n", encoding="utf-8")
    (proj_dir / "rtl" / "top.sv").write_text("`include \"hdr.vh\"\nmodule top; endmodule\n", encoding="utf-8")
    (proj_dir / "inc" / "hdr.vh").write_text("`define OK 1\n", encoding="utf-8")
    (proj_dir / "tb" / "tb_top.sv").write_text("module tb_top; endmodule\n", encoding="utf-8")

    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)

    seen_cmds = []
    mdirs = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        seen_cmds.append((list(cmd), cwd))
        if "--binary" in cmd:
            mdir = Path(cmd[cmd.index("--Mdir") + 1])
            mdirs.append(mdir)
            mdir.mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    verdict = runner.run_one_seed(
        proj_dir,
        defines={"WIDTH": "8", "SIM": None},
        top="tb_top",
        seed=5,
        use_cache=False,
    )
    assert verdict == "PASS"
    build_cmd, build_cwd = seen_cmds[0]
    sim_cmd, _ = seen_cmds[1]
    assert Path(build_cwd) == proj_dir.resolve()
    assert any(str(a).startswith("-I") and "inc" in str(a) for a in build_cmd)
    assert "+define+WIDTH=8" in build_cmd and "+define+SIM" in build_cmd
    assert build_cmd[build_cmd.index("--top-module") + 1] == "tb_top"
    # Packages first, design next, testbench last; headers excluded
    src_args = build_cmd[build_cmd.index("--Mdir") + 2:]
    assert [Path(s).name for s in src_args] == ["defs_pkg.sv", "top.sv", "tb_top.sv"]
    assert "+verilator+seed+5" in sim_cmd
    # No obj_dir left in project, cwd, or temp build dir
    assert not (proj_dir / "obj_dir").exists()
    assert not (other_dir / "obj_dir").exists()
    assert all(not m.exists() for m in mdirs)


def test_run_one_seed_file_list_and_project_object(tmp_path, monkeypatch):
    rtl1 = tmp_path / "pkg.sv"
    rtl2 = tmp_path / "dut.v"
    tb = tmp_path / "tb_dut.v"
    inc = tmp_path / "inc"
    inc.mkdir()
    for p in (rtl1, rtl2, tb):
        p.write_text("// stub\n", encoding="utf-8")
    rtl1.write_text("package pkg; endpackage\n", encoding="utf-8")

    cmds = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        cmds.append(list(cmd))
        if "--binary" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    # Pass design files with dut before pkg to verify package-first ordering
    res = runner.run_one_seed(
        [rtl2, rtl1],
        tb,
        include_dirs=[inc],
        defines=["FAST=1"],
        top="tb_dut",
        use_cache=False,
    )
    assert res == "PASS"
    src_args = cmds[0][cmds[0].index("--Mdir") + 2:]
    assert [Path(s).name for s in src_args] == ["pkg.sv", "dut.v", "tb_dut.v"]
    assert "+define+FAST=1" in cmds[0]

    # Test Sarang's Project object (attribute access with separate top and testbench_top)
    cmds.clear()
    proj = SimpleNamespace(
        files={
            "rtl/dut.v": "module dut; endmodule\n",
            "inc/cfg.vh": "`define X 1\n",
            "tb/tb_dut.v": "module tb_dut; endmodule\n",
        },
        sources=["rtl/dut.v"],
        top="dut",
        testbench_top="tb_dut",
        include_dirs=["inc"],
        defines={"X": "2", "SIM": True},
        testbench=["tb/tb_dut.v"],
    )
    assert runner.run_one_seed(proj, seed=3, use_cache=False) == "PASS"
    assert "-Iinc" in cmds[0]
    assert "+define+X=2" in cmds[0] and "+define+SIM" in cmds[0]
    assert cmds[0][cmds[0].index("--top-module") + 1] == "tb_dut"
    assert "+verilator+seed+3" in cmds[1]


def test_build_cache_reuses_unchanged_binary_and_invalidates_on_change(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    compile_count = 0
    sim_count = 0

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        nonlocal compile_count, sim_count
        if "--binary" in cmd:
            compile_count += 1
            mdir = Path(cmd[cmd.index("--Mdir") + 1])
            top = cmd[cmd.index("--top-module") + 1]
            mdir.mkdir(parents=True, exist_ok=True)
            exe_name = f"V{top}.exe" if runner.os.name == "nt" else f"V{top}"
            (mdir / exe_name).write_text("fake binary", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        sim_count += 1
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    files = {"rtl/a.v": "module a; endmodule\n", "tb/tb_a.v": "module tb_a; endmodule\n"}

    assert runner.run_one_seed(files, top="tb_a", seed=1, use_cache=True, cache_dir=cache_dir) == "PASS"
    assert runner.run_one_seed(files, top="tb_a", seed=2, use_cache=True, cache_dir=cache_dir) == "PASS"
    assert compile_count == 1
    assert sim_count == 2

    # Edit file text -> cache misses and recompiles once
    files_v2 = dict(files)
    files_v2["rtl/a.v"] = "module a; wire x; endmodule\n"
    assert runner.run_one_seed(files_v2, top="tb_a", seed=1, use_cache=True, cache_dir=cache_dir) == "PASS"
    assert compile_count == 2
    assert sim_count == 3


def test_run_project_parallel_seeds_and_optional_single_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "verilator_version", lambda: runner.REQUIRED_VERILATOR)
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        nonlocal active, peak
        if "--binary" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            runner.time.sleep(0.03)
            seed_arg = next(a for a in cmd if "+verilator+seed+" in str(a))
            seed = int(str(seed_arg).rsplit("+", 1)[1])
            out = "FAIL\n" if seed == 2 else "PASS\n"
            return subprocess.CompletedProcess(cmd, 0, out, "")
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    proj = {
        "name": "uart",
        "files": {"rtl/uart.v": "module uart; endmodule\n", "tb/tb_uart.v": "module tb_uart; endmodule\n"},
        "top": "tb_uart",
        "include_dirs": [],
        "defines": {},
        "testbench": "tb/tb_uart.v",
    }
    out_file = tmp_path / "results.json"
    rows = runner.run_project(proj, seeds=[1, 2, 3, 4], out_path=out_file, parallel=True, use_cache=False)
    assert [r["seed"] for r in rows] == [1, 2, 3, 4]
    assert [r["status"] for r in rows] == ["pass", "fail", "pass", "pass"]
    assert peak >= 2
    doc = json.loads(out_file.read_text(encoding="utf-8"))
    assert validate(doc) == []

    # Optional single seed argument on run()
    monkeypatch.setattr(runner, "build", lambda d, r, m: Path("Vtb_fifo"))
    rows_single = runner.run("fifo", seed=7, out_path=out_file, root=tmp_path)
    assert len(rows_single) == 1 and rows_single[0]["seed"] == 7

    # CLI --seed and --no-parallel
    assert runner.main(["fifo", "--seed", "9", "--no-parallel", "--out", str(out_file)]) == 0
    doc2 = json.loads(out_file.read_text(encoding="utf-8"))
    assert any(t["seed"] == 9 and t["status"] == "pass" for t in doc2["regression"]["tests"])


def _verilator_ok():
    try:
        return runner.verilator_version() == runner.REQUIRED_VERILATOR
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        return False


@pytest.mark.skipif(not _verilator_ok(), reason="Verilator 5.034 not available")
def test_fifo_end_to_end(tmp_path):
    out = tmp_path / "results.json"
    tests = runner.run("fifo", [1, 2], out)
    assert [t["seed"] for t in tests] == [1, 2]
    assert all(t["status"] == "pass" for t in tests)
    doc = json.loads(out.read_text())
    assert validate(doc) == []
    assert doc["run"]["verilator_version"] == "5.034"


@pytest.mark.skipif(not _verilator_ok(), reason="Verilator 5.034 not available")
def test_multifile_project_with_pkg_include_and_define_end_to_end(tmp_path):
    files = {
        "inc/defs.vh": "`define EXPECTED_VAL 8'h5A\n",
        "rtl/types_pkg.sv": "package types_pkg;\n  typedef logic [7:0] byte_t;\nendpackage\n",
        "rtl/sub.sv": (
            "import types_pkg::*;\n"
            "module sub(input byte_t d, output byte_t q);\n"
            "  assign q = d;\n"
            "endmodule\n"
        ),
        "rtl/top.sv": (
            "`include \"defs.vh\"\n"
            "import types_pkg::*;\n"
            "module top(input byte_t d, output byte_t q);\n"
            "  sub u_sub(.d(d), .q(q));\n"
            "endmodule\n"
        ),
        "tb/tb_top.sv": (
            "`include \"defs.vh\"\n"
            "module tb_top;\n"
            "  reg [7:0] d = `TEST_IN;\n"
            "  wire [7:0] q;\n"
            "  top dut(.d(d), .q(q));\n"
            "  initial begin\n"
            "    #1;\n"
            "    if (q === `EXPECTED_VAL) $display(\"PASS\");\n"
            "    else $display(\"FAIL: got %h\", q);\n"
            "    $finish;\n"
            "  end\n"
            "endmodule\n"
        ),
    }
    got_pass = runner.test_fn(
        files,
        testbench="tb/tb_top.sv",
        top="tb_top",
        include_dirs=["inc"],
        defines={"TEST_IN": "90"},
    )
    assert got_pass == "PASS", (
        f"expected PASS, got {got_pass!r}; build output:\n{runner.get_last_build_error()}"
    )
    got_fail = runner.test_fn(
        files,
        testbench="tb/tb_top.sv",
        top="tb_top",
        include_dirs=["inc"],
        defines={"TEST_IN": "0"},
    )
    assert got_fail == "FAIL", (
        f"expected FAIL, got {got_fail!r}; build output:\n{runner.get_last_build_error()}"
    )


def _make_uart_manifest_fixture(root: Path) -> Path:
    """Create a multi-file UART fixture matching core/test_project.py with veripilot.toml."""
    (root / "rtl").mkdir(parents=True, exist_ok=True)
    (root / "inc").mkdir(parents=True, exist_ok=True)
    (root / "tb").mkdir(parents=True, exist_ok=True)
    (root / "rtl" / "uart_pkg.sv").write_text(
        "package uart_pkg;\n  localparam BAUD_DIV = 4;\nendpackage\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "rtl" / "uart_tx.sv").write_text(
        '`include "defs.vh"\n'
        "module uart_tx(input clk, input rst, output reg [`W-1:0] q);\n"
        "  always @(posedge clk) if (rst) q <= 0; else q <= q + uart_pkg::BAUD_DIV;\n"
        "endmodule\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "rtl" / "uart_top.sv").write_text(
        '`include "defs.vh"\n'
        "module uart_top(input clk, input rst, output [`W-1:0] q);\n"
        "  uart_tx u(.clk(clk), .rst(rst), .q(q));\n"
        "endmodule\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "inc" / "defs.vh").write_text("`define W 8\n", encoding="utf-8", newline="\n")
    (root / "tb" / "tb_uart.sv").write_text(
        '`include "defs.vh"\n'
        "module tb_uart;\n"
        "  reg clk=0, rst=1; wire [`W-1:0] q;\n"
        "  uart_top d(.clk(clk), .rst(rst), .q(q));\n"
        "  always #5 clk = ~clk;\n"
        "  initial begin\n"
        "    #12 rst=0; #100;\n"
        '    if (q != 0) $display("PASS"); else $display("FAIL");\n'
        "    $finish;\n"
        "  end\n"
        "endmodule\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "veripilot.toml").write_text(
        'name = "uart"\n'
        'top = "uart_top"\n'
        'sources = ["rtl/uart_top.sv", "rtl/uart_tx.sv", "rtl/uart_pkg.sv"]\n'
        'include_dirs = ["inc"]\n'
        'testbench = ["tb/tb_uart.sv"]\n\n'
        "[defines]\n"
        "SIM = true\n"
        "DEPTH = 4\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def test_build_uses_load_project_and_written_build_args(tmp_path, monkeypatch):
    from lint.linter import _get_verilator_base_cmd

    seen = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        seen.append((list(cmd), Path(cwd)))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    mdir = tmp_path / "obj_dir"
    exe = runner.build("fifo", runner.REPO_ROOT, mdir)
    assert exe.name.startswith("Vtb_fifo")
    assert len(seen) == 1
    cmd, cwd = seen[0]
    base = list(_get_verilator_base_cmd())
    assert cmd[:len(base)] == base
    assert "--top-module" in cmd and cmd[cmd.index("--top-module") + 1] == "tb_fifo"
    assert "examples/fifo/golden/fifo.v" in cmd and "examples/fifo/tb_fifo.v" in cmd
    assert (cwd / "examples/fifo/golden/fifo.v").as_posix().endswith("examples/fifo/golden/fifo.v")


def test_run_project_with_core_load_project_uart_manifest(tmp_path, monkeypatch):
    from core import load_project

    uart_dir = _make_uart_manifest_fixture(tmp_path / "uart")
    monkeypatch.setattr(runner, "verilator_version", lambda: runner.REQUIRED_VERILATOR)

    seen_cmds = []
    mdirs = []

    def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
        seen_cmds.append(list(cmd))
        if "--binary" in cmd:
            mdir = Path(cmd[cmd.index("--Mdir") + 1])
            mdirs.append(mdir)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    proj = load_project(uart_dir)
    out_file = tmp_path / "results.json"
    rows = runner.run_project(proj, seeds=[1, 2], out_path=out_file, use_cache=False)

    assert [(r["design"], r["test"], r["seed"], r["status"]) for r in rows] == [
        ("uart", "tb_uart", 1, "pass"),
        ("uart", "tb_uart", 2, "pass"),
    ]
    doc = json.loads(out_file.read_text(encoding="utf-8"))
    assert validate(doc) == []

    build_cmd = seen_cmds[0]
    assert "-Iinc" in build_cmd
    assert "+define+SIM" in build_cmd and "+define+DEPTH=4" in build_cmd
    assert build_cmd[build_cmd.index("--top-module") + 1] == "tb_uart"
    # Written.build_args preserves compile order (uart_pkg moved before uart_tx) and ends with testbench
    assert build_cmd[-4:] == ["rtl/uart_top.sv", "rtl/uart_pkg.sv", "rtl/uart_tx.sv", "tb/tb_uart.sv"]
    assert all(not m.exists() for m in mdirs)

    # Passing manifest directory directly to run_one_seed and CLI main() also uses load_project
    assert runner.run_one_seed(uart_dir, seed=3, use_cache=False) == "PASS"
    assert runner.main([str(uart_dir), "--seeds", "4", "--out", str(out_file)]) == 0


@pytest.mark.skipif(not _verilator_ok(), reason="Verilator 5.034 not available")
def test_core_load_project_fifo_and_uart_end_to_end(tmp_path):
    from core import load_project

    uart_dir = _make_uart_manifest_fixture(tmp_path / "uart")
    uart_proj = load_project(uart_dir)
    out = tmp_path / "results.json"

    uart_rows = runner.run_project(uart_proj, seeds=[1, 2], out_path=out, use_cache=False)
    assert [(r["design"], r["test"], r["status"]) for r in uart_rows] == [
        ("uart", "tb_uart", "pass"),
        ("uart", "tb_uart", "pass"),
    ]

    fifo_proj = load_project(runner.REPO_ROOT / "examples" / "fifo", variant="golden")
    assert runner.run_one_seed(fifo_proj, seed=1, use_cache=False) == "PASS"
    assert validate(json.loads(out.read_text(encoding="utf-8"))) == []
