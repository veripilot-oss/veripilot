"""Glue between llm.fixer and the current one-file example layout.

examples/<name>/buggy/<name>.v plus examples/<name>/tb_<name>.v. The project
is a dict with one entry, keyed by the repo-relative path. When the multi-file
loader exists, only lint_fn and test_fn need replacing; llm.fixer stays as is.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Tuple

from autofix import core


def example_project(name: str, examples_dir: str = "examples") -> Tuple[Dict[str, str], str]:
    """Return ({repo path: text}, repo path) for examples/<name>/buggy/<name>.v."""
    src = Path(examples_dir) / name / "buggy" / f"{name}.v"
    key = core._repo_path(src)
    return {key: src.read_text(encoding="utf-8")}, key


def example_fns(name: str, key: str, examples_dir: str = "examples", workdir: str = ""):
    """Return (lint_fn, test_fn) that run real Verilator on the one-file example.

    Without workdir every call works in a temporary folder that is removed afterwards.
    """
    def run_in_work(fn):
        if workdir:
            return fn(Path(workdir))
        with tempfile.TemporaryDirectory(prefix="vp_llm_") as tmp:
            return fn(Path(tmp))

    def lint_fn(files):
        text = files[key]
        return run_in_work(lambda work: [(rule, key, line) for rule, line in core.lint_text(text, work / "lint", name)])

    def test_fn(files):
        return run_in_work(lambda work: core._tb_of(files[key], name, examples_dir, work / "tb"))

    return lint_fn, test_fn


def project_fns(proj, *, lint_impl: Optional[Callable] = None, test_impl: Optional[Callable] = None):
    """Connect a core.Project (any number of files) to the fixer.

    Returns (files, allowed, lint_fn, test_fn):
      files    {key: text} for every file in the project, testbench included
      allowed  proj.editable: design sources and headers, never a testbench
      lint_fn  files -> [(rule, file, line)], via lint.project.lint_fn and proj.lint_options()
      test_fn  files -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE", via regress.runner.test_fn

    proj needs these attributes: files, editable, sources, testbench, testbench_top,
    include_dirs, defines and lint_options(). lint_impl and test_impl default to the real
    functions and can be replaced, for example by test doubles.
    """
    if lint_impl is None:
        from lint.project import lint_fn as lint_impl
    if test_impl is None:
        from regress.runner import test_fn as test_impl
    lint_opts = proj.lint_options()
    testbench = list(proj.testbench)
    sources = list(proj.sources)
    include_dirs = list(proj.include_dirs)
    defines = dict(proj.defines)
    top = proj.testbench_top

    def lint_fn(files):
        return lint_impl(files, **lint_opts)

    def test_fn(files):
        return test_impl(files, testbench=testbench, top=top, include_dirs=include_dirs,
                         defines=defines, sources=sources)

    return dict(proj.files), list(proj.editable), lint_fn, test_fn


def todo_from_lint(warnings, first=("BLKSEQ", "BLKANDNBLK")) -> List[Dict]:
    """One work item per rule, from lint_fn output [(rule, file, line)].

    Build-blocking rules go first (a fix that leaves the build broken is rejected), then
    the rest by line. Each item is the first occurrence; the fixer lists the other lines.
    """
    seen, todo = set(), []
    for rule, file, line in sorted(warnings, key=lambda w: (w[0] not in first, w[1], w[2])):
        if rule not in seen:
            seen.add(rule)
            todo.append({"rule": rule, "file": file, "line": line})
    return todo
