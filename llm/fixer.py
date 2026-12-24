"""Safe LLM fix: ask for a diff, apply it to a copy, keep it only if it holds.

fix_warning() never writes files and never trusts the model. A fix is
VERIFIED only when the targeted warning is gone, no new warning appears, and
the testbench ends in PASS. It is KEPT AS PROGRESS when lint is clean and the
testbench is no worse than before. Otherwise it is rejected and the original
files are returned. This is the same rule the rule-based autofix uses.

The lint and test steps are passed in, so the same loop runs on mock data,
on one-file examples and on a multi-file project:

    lint_fn(files)  -> [(rule, file, line), ...]       files = {path: text}
    test_fn(files)  -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"

Every attempt is appended to a JSON-lines fix log (prompt, reply, diff,
verdict) when log_path is given. The API key is never logged.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from autofix.core import TB_RANK
from llm import client, context, patch, prompts

LintFn = Callable[[Mapping[str, str]], Sequence[Tuple[str, str, int]]]
TestFn = Callable[[Mapping[str, str]], str]
CompleteFn = Callable[..., Optional[str]]

VERIFIED, PROGRESS, REJECTED = "verified", "progress", "rejected"
NOFIX, NO_LLM, BAD_PATCH, NOT_PRESENT = "nofix", "no_llm", "invalid_patch", "warning_not_present"


@dataclass
class Attempt:
    rule: str
    file: str
    line: int
    verdict: str
    note: str
    verified: bool = False
    kept: bool = False
    diff: str = ""
    files: Dict[str, str] = field(default_factory=dict)  # files after the attempt (originals if not kept)
    changed_files: List[str] = field(default_factory=list)
    tb_before: Optional[str] = None
    tb_after: Optional[str] = None
    tries: int = 0
    source: str = "llm"


def _counts(warnings) -> Counter:
    return Counter((r, f) for r, f, _ in warnings)


def judge(target: Tuple[str, str], before: Counter, after: Counter, tb_before: str, tb_after: str):
    """Return (verdict, note). Mirrors autofix.core._judge for project-level lint."""
    if after[target] >= before[target]:
        return REJECTED, "The targeted warning is still there; reverted."
    new = [k for k, n in after.items() if n > before.get(k, 0)]
    if new:
        return REJECTED, f"The change added a new warning ({new[0][0]} in {new[0][1]}); reverted."
    if tb_after == "NOT BUILDABLE":
        return REJECTED, f"Lint is clean but the design does not build (before: {tb_before}); reverted."
    if TB_RANK[tb_after] < TB_RANK[tb_before]:
        return REJECTED, f"Lint is clean but the testbench got worse ({tb_before} -> {tb_after}); reverted."
    if tb_after == "PASS":
        return VERIFIED, f"Warning gone, nothing new, testbench {tb_before} -> PASS."
    return PROGRESS, (f"Warning gone and nothing new, but the testbench is {tb_after} "
                      f"(before: {tb_before}), so not verified. Kept as progress.")


def exact_lines(files: Mapping[str, str], path: str, line: int, radius: int = 3) -> str:
    """The lines around `line` as quoted text, so indentation can be counted character by character."""
    lines = files[path].splitlines()
    lo, hi = max(1, line - radius), min(len(lines), line + radius)
    return "\n".join(f"{i}: {lines[i - 1]!r}" for i in range(lo, hi + 1))


def _log(path, record: dict) -> None:
    if not path:
        return
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def fix_warning(
    warning: Mapping,
    files: Mapping[str, str],
    allowed: Iterable[str],
    *,
    lint_fn: LintFn,
    test_fn: TestFn,
    complete_fn: CompleteFn = client.complete,
    budget_tokens: int = context.DEFAULT_BUDGET_TOKENS,
    max_tries: int = 2,
    log_path: Optional[str] = None,
    tb_before: Optional[str] = None,
) -> Attempt:
    """Try to fix one lint warning with the model. See the module docstring."""
    files = dict(files)
    allowed = list(allowed)
    rule, wfile, line = warning["rule"], warning["file"], int(warning["line"])
    target = (rule, wfile)
    base = Attempt(rule, wfile, line, REJECTED, "", files=dict(files))

    def done(att: Attempt, record: dict) -> Attempt:
        _log(log_path, {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "rule": rule, "file": wfile, "line": line,
                        "model": os.environ.get("VERIPILOT_LLM_MODEL", "").strip() or client.DEFAULT_MODEL,
                        "verdict": att.verdict, "note": att.note, "verified": att.verified,
                        "tb_before": att.tb_before, "tb_after": att.tb_after, "tries": att.tries,
                        **record})
        return att

    warnings = list(lint_fn(files))
    before = _counts(warnings)
    if before[target] == 0:
        base.verdict, base.note = NOT_PRESENT, f"No {rule} warning in {wfile} to fix."
        return done(base, {})
    tb0 = tb_before if tb_before is not None else test_fn(files)
    base.tb_before = tb0

    others = sorted({l for r, f, l in warnings if (r, f) == target and l != line})
    ctx = context.build_context(wfile, line, files, budget_tokens)
    system, user = prompts.build_fix_prompt({**warning, "other_lines": others}, files, rendered=ctx)
    extra, sent = "", user  # sent: the prompt of the latest model call
    reply = diff = None
    for attempt_no in range(1, max(1, max_tries) + 1):
        base.tries = attempt_no
        sent = user + extra
        reply = complete_fn(sent, system=system)
        if reply is None:
            base.verdict, base.note = NO_LLM, "No reply from the model (no key, network error or timeout)."
            return done(base, {"system": system, "user": sent})
        diff = patch.extract_diff(reply)
        if diff is None:
            base.verdict, base.note = NOFIX, "The model did not propose a diff."
            return done(base, {"system": system, "user": sent, "reply": reply})
        res = patch.apply_patch(diff, files, allowed, hint_line=line)
        if res.ok:
            break
        base.verdict, base.note, base.diff = BAD_PATCH, f"The diff was rejected: {res.error}.", diff
        extra = (f"\n\nYour previous diff was rejected: {res.error}.\n"
                 f"The exact text of {wfile} around line {line}, one line per row, in quotes "
                 f"(count the leading spaces; copy every '-' and context line exactly):\n"
                 f"{exact_lines(files, wfile, line)}\n"
                 f"Reply with a corrected unified diff only, with a real @@ -start,count +start,count @@ header.")
    else:
        return done(base, {"system": system, "user": sent, "reply": reply, "diff": diff})

    new_files = {**files, **res.files}
    after = _counts(lint_fn(new_files))
    tb1 = test_fn(new_files)
    verdict, note = judge(target, before, after, tb0, tb1)
    base.verdict, base.note, base.diff, base.tb_after = verdict, note, diff, tb1
    base.verified = verdict == VERIFIED
    base.kept = verdict in (VERIFIED, PROGRESS)
    if base.kept:
        base.files = new_files
        base.changed_files = sorted(res.files)
    return done(base, {"system": system, "user": sent, "reply": reply, "diff": diff})


def fix_all(
    warnings: Iterable[Mapping],
    files: Mapping[str, str],
    allowed: Iterable[str],
    *,
    lint_fn: LintFn,
    test_fn: TestFn,
    complete_fn: CompleteFn = client.complete,
    **kw,
) -> Tuple[Dict[str, str], List[Attempt]]:
    """Fix warnings one at a time; each kept fix is the base for the next."""
    cur, attempts = dict(files), []
    allowed = list(allowed)
    for w in warnings:
        a = fix_warning(w, cur, allowed, lint_fn=lint_fn, test_fn=test_fn, complete_fn=complete_fn, **kw)
        attempts.append(a)
        if a.kept:
            cur = a.files
    return cur, attempts
