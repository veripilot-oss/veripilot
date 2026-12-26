"""Model-based fix of a whole project, in the same flow and result shape as autofix.core.fix_project.

The model only proposes a diff. The decision to keep it is made by the tool: fixer.judge()
compares the lint warnings and the testbench result before and after, on a copy of the
project. Nothing the model writes can change a verdict, and no file on disk is touched
unless out_dir is given (then only the files that were kept are written, as new copies).

    from core import load_project
    from llm import project
    res = project.fix_project(load_project("examples/fifo"))

The result has the keys of autofix.core.fix_project (design, fixed_lines, attempts,
rules_before, rules_after, fixed_files, testbench, status) plus `declined`: warnings the
model gave no usable diff for (no key, no reply, NOFIX, a diff that did not apply). The
`attempts` rows follow docs/results_schema.md; the model's name is in the `note`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from llm import adapters, client, context, export, fixer

BUILD_BLOCKERS = ("BLKSEQ", "BLKANDNBLK")
NO_REGRESSION_NOTE = "Lint clean for this warning. Regression was not run, so not verified."
_NO_DIFF = {fixer.NOFIX, fixer.NO_LLM, fixer.NOT_PRESENT}


def model_name() -> str:
    return os.environ.get("VERIPILOT_LLM_MODEL", "").strip() or client.DEFAULT_MODEL


def _todo(warnings: Iterable[Tuple[str, str, int]], tried: set, editable: Sequence[str],
          rules: Optional[Iterable[str]]) -> List[Dict]:
    """Next work items: one per (rule, file), build blockers first, editable files only."""
    want = None if rules is None else set(rules)
    seen, items = set(), []
    for rule, file, line in sorted(warnings, key=lambda w: (w[0] not in BUILD_BLOCKERS, w[1], w[2])):
        key = (rule, file)
        if key in seen or key in tried or file not in editable or (want is not None and rule not in want):
            continue
        seen.add(key)
        items.append({"rule": rule, "file": file, "line": line})
    return items


def _fns(proj, lint_impl: Optional[Callable], test_impl: Optional[Callable]):
    """(files, editable, lint_fn, test_fn). Given impls take (files) only, like autofix.core.fix_project."""
    if lint_impl is not None and test_impl is not None:
        return dict(proj.files), list(proj.editable), lint_impl, test_impl
    files, editable, real_lint, real_test = adapters.project_fns(proj)
    return files, editable, lint_impl or real_lint, test_impl or real_test


def _diff_lines(diff: str) -> Tuple[str, str]:
    removed = [l[1:].strip() for l in diff.splitlines() if l.startswith("-") and not l.startswith("---")]
    added = [l[1:].strip() for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
    return "\n".join(removed), "\n".join(added)


def _row(design: str, att: fixer.Attempt, regress: bool, model: str) -> Dict:
    before, after = _diff_lines(att.diff)
    note = att.note if regress or not att.kept else NO_REGRESSION_NOTE
    row = {"design": design, "rule": att.rule, "file": att.file, "line": att.line,
           "before": before, "after": after, "verified": bool(att.verified and regress),
           "note": f"Model ({model}): {note}"}
    if regress:
        row["regression_before"] = att.tb_before
        if att.tb_after is not None:
            row["regression_after"] = att.tb_after
    return row


def fix_project(
    proj,
    complete_fn: Callable[..., Optional[str]] = client.complete,
    rules: Optional[Iterable[str]] = None,
    out_dir=None,
    regress: bool = True,
    require_pass: bool = False,
    lint_impl: Optional[Callable] = None,
    test_impl: Optional[Callable] = None,
    max_attempts: int = 40,
    max_tries: int = 2,
    budget_tokens: int = context.DEFAULT_BUDGET_TOKENS,
    log_path: Optional[str] = None,
    patch_path=None,
) -> Dict:
    """Ask the model to fix the warnings of a project, one (rule, file) at a time.

    proj needs: name, files, editable and, unless lint_impl and test_impl are both given,
    lint_options(), testbench, testbench_top, sources, include_dirs and defines.
    rules limits the work to those rule names (None: every warning; an empty list: none). Each kept fix is the
    base for the next, so a later warning is judged against the already-fixed project.
    With regress off the testbench is not run: fixes are kept when lint is clean and are never
    marked verified. max_attempts bounds the number of model fixes tried (and so the calls).
    """
    regress = regress or require_pass
    model = model_name()
    files0, editable, lint_fn, base_test = _fns(proj, lint_impl, test_impl)
    test_fn = base_test if regress else (lambda files: "FAIL")  # constant: never "worse", never "PASS"
    name = proj.name

    cur = dict(files0)
    warnings = list(lint_fn(cur))
    rules_before = sorted({r for r, _, _ in warnings})
    tb_cur = test_fn(cur)
    attempts: List[fixer.Attempt] = []
    tried: set = set()

    while len(attempts) < max_attempts:
        todo = _todo(warnings, tried, editable, rules)
        if not todo:
            break
        w = todo[0]
        att = fixer.fix_warning(w, cur, editable, lint_fn=lint_fn, test_fn=test_fn, complete_fn=complete_fn,
                                budget_tokens=budget_tokens, max_tries=max_tries, log_path=log_path,
                                tb_before=tb_cur)
        attempts.append(att)
        if att.kept:
            cur, tb_cur = att.files, att.tb_after
            warnings = list(lint_fn(cur))
        else:
            tried.add((w["rule"], w["file"]))

    rows = [_row(name, a, regress, model) for a in attempts if a.diff and a.verdict not in _NO_DIFF]
    declined = [{"rule": a.rule, "file": a.file, "line": a.line, "verdict": a.verdict, "note": a.note}
                for a in attempts if not (a.diff and a.verdict not in _NO_DIFF)]
    kept = [a for a in attempts if a.kept]
    fixed_lines: Dict[str, List[int]] = {}
    for a in kept:
        fixed_lines.setdefault(a.file, []).append(a.line)
    result: Dict = {"design": name, "fixed_lines": {k: sorted(v) for k, v in sorted(fixed_lines.items())},
                    "attempts": rows, "declined": declined, "rules_before": rules_before, "fixed_files": {}}
    if regress:
        result["testbench"] = tb_cur
    if not attempts:
        result["status"] = "nothing to fix"
        return result

    changed = {k: t for k, t in cur.items() if t != files0.get(k)}
    if not changed:
        result.update(status="reverted", rules_after=rules_before)
        return result
    result["rules_after"] = sorted({r for r, _, _ in lint_fn(cur)})
    if require_pass and tb_cur != "PASS":
        result["status"] = "reverted"
        return result
    result["status"] = "kept"
    result["fixed_files"] = changed
    if out_dir is not None:
        base = (Path(out_dir) / name).resolve()
        for key, text in changed.items():
            dest = (base / key).resolve()
            if base != dest and base not in dest.parents:
                raise ValueError(f"file key escapes out_dir: {key!r}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
    if patch_path is not None:
        export.write_patch(files0, cur, patch_path)
    return result
