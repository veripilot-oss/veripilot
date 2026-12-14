"""Benchmark loader and Verilator lint/testbench helpers for multi-file designs."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from lint.linter import _get_verilator_base_cmd

BENCHMARKS_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = BENCHMARKS_DIR / "manifest.yaml"
_DIAG_RE = re.compile(
    r"%(?:Warning|Error)-(?P<rule>[A-Z0-9_]+):\s*(?P<file>.+?):(?P<line>\d+)(?::\d+)?:"
)


def load_manifest() -> dict:
    """Return the parsed benchmarks/manifest.yaml dictionary."""
    return yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))


def load_benchmark(design: str, bug_id: str | None = None) -> dict[str, str]:
    """Load a benchmark's RTL files as {relative_path: text}, optionally with one bug patch applied."""
    manifest = load_manifest()
    if design not in manifest["designs"]:
        raise KeyError(f"Unknown benchmark design: {design}")
    entry = manifest["designs"][design]
    repo_root = BENCHMARKS_DIR.parent

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for rel in entry["files"]:
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text((repo_root / rel).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")

        if bug_id is not None:
            bug = next((b for b in entry["bugs"] if b["bug_id"] == bug_id), None)
            if bug is None:
                raise KeyError(f"Unknown bug_id {bug_id!r} for design {design!r}")
            patch_path = repo_root / bug["patch"]
            res = subprocess.run(
                ["git", "apply", "--ignore-whitespace", str(patch_path)],
                cwd=tmp_path,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(f"Failed to apply {bug['patch']}: {res.stderr}")

        return {
            rel: (tmp_path / rel).read_text(encoding="utf-8")
            for rel in entry["files"]
        }


def lint_project(project: dict[str, str], design: str) -> list[tuple[str, str, int]]:
    """Run Verilator --lint-only -Wall on project {path: text} and return [(rule, file, line), ...]."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for rel, text in project.items():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text, encoding="utf-8", newline="\n")

        gdir = tmp_path / "benchmarks" / design / "golden"
        res = subprocess.run(
            _get_verilator_base_cmd() + ["--lint-only", "-Wall", f"-I{gdir}", str(gdir / f"{design}.v")],
            capture_output=True,
            text=True,
        )
        out = res.stderr + "\n" + res.stdout
        findings: list[tuple[str, str, int]] = []
        for m in _DIAG_RE.finditer(out):
            fpath = Path(m.group("file"))
            try:
                rel_file = fpath.resolve().relative_to(tmp_path.resolve()).as_posix()
            except ValueError:
                rel_file = m.group("file")
            findings.append((m.group("rule"), rel_file, int(m.group("line"))))
        return findings


def run_project_testbench(project: dict[str, str], design: str, timeout: int = 60) -> str:
    """Build and run the design's testbench. Returns 'PASS', 'FAIL', 'TIMEOUT', or 'NOT BUILDABLE'."""
    tb_src = BENCHMARKS_DIR / design / "golden" / f"tb_{design}.v"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for rel, text in project.items():
            dst = tmp_path / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text, encoding="utf-8", newline="\n")

        gdir = tmp_path / "benchmarks" / design / "golden"
        mdir = tmp_path / "obj_dir"
        top = f"tb_{design}"
        bld = subprocess.run(
            _get_verilator_base_cmd() + [
                "--binary", "--timing", "-Wno-fatal", "-CFLAGS", "-std=gnu++17",
                "--top-module", top, "--Mdir", str(mdir),
                f"-I{gdir}", str(gdir / f"{design}.v"), str(tb_src),
            ],
            capture_output=True,
            text=True,
        )
        if bld.returncode != 0:
            return "NOT BUILDABLE"
        exe = mdir / f"V{top}"
        if not exe.exists():
            exe = exe.with_suffix(".exe")
        try:
            sim = subprocess.run([str(exe)], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return "TIMEOUT"
        out = sim.stdout + sim.stderr
        ok = sim.returncode == 0 and re.search(r"^PASS\b", out, re.M) and "FAIL" not in out
        return "PASS" if ok else "FAIL"

