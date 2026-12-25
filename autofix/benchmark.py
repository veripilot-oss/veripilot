"""Run the safe-fix loop over the multi-file benchmark bugs, and over any project.

run_benchmark(rules) applies autofix.core.fix_project to every bug in benchmarks/manifest.yaml
and reports, per bug, whether the injected warning was cleared and the testbench passes.

    lint bug        expected: fixed. The target rule is gone and the testbench PASSES.
    functional bug  expected: still failing. A lint-rule fixer does not repair behaviour, so a
                    functional bug is a check that the loop leaves wrong behaviour alone and
                    never claims a fix the testbench does not confirm.

CLI (via python -m autofix):

    python -m autofix --benchmark [--design fifo] [--bug fifo-lint-latch] [--out results/benchmark.json]
    python -m autofix --project examples/uart [--out results/autofix] [--results results/results.json]
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace


def _row(entry, bug, res, seconds):
    attempts = res["attempts"]
    before = attempts[0].get("regression_before") if attempts else res.get("testbench")
    after = res.get("testbench")
    # "nothing to fix" has no rules_after: nothing changed, so the rules are the ones found first
    remaining = res["rules_after"] if "rules_after" in res else res["rules_before"]
    want = bug.get("lint_rule")
    cleared = None if not want else want not in remaining
    kept = res["status"] == "kept"
    if bug["category"] == "lint":
        outcome = "fixed" if (kept and cleared and after == "PASS") else "not fixed"
    else:
        outcome = "fixed" if (kept and after == "PASS") else "still failing"
    return {
        "design": bug["design"], "bug_id": bug["bug_id"], "category": bug["category"],
        "multi_file": bool(bug.get("multi_file")), "lint_rule": want,
        "status": res["status"], "target_cleared": cleared,
        "testbench_before": before, "testbench_after": after,
        "remaining_rules": remaining,
        "changed_files": sorted(res.get("fixed_files", {})),
        "attempts": len(attempts), "verified": sum(1 for a in attempts if a["verified"]),
        "declined": [{"rule": a["rule"], "file": a["file"], "line": a["line"], "note": a["note"]}
                     for a in attempts if not a["verified"]],
        "outcome": outcome, "seconds": round(seconds, 1),
    }


def summarize(rows):
    lint = [r for r in rows if r["category"] == "lint"]
    func = [r for r in rows if r["category"] != "lint"]
    return {
        "bugs": len(rows),
        "lint_total": len(lint),
        "lint_fixed": sum(r["outcome"] == "fixed" for r in lint),
        "functional_total": len(func),
        "functional_still_failing": sum(r["outcome"] == "still failing" for r in func),
        "functional_fixed": sum(r["outcome"] == "fixed" for r in func),
        "seconds": round(sum(r["seconds"] for r in rows), 1),
    }


def run_benchmark(rules, designs=None, bug_ids=None, loader=None, fix=None, progress=None):
    """Run fix_project over benchmark bugs. Returns {"summary": {...}, "bugs": [row, ...]}.

    designs / bug_ids: optional lists to restrict the run. loader: module with load_manifest,
    load_benchmark, lint_project and run_project_testbench (default benchmarks.loader).
    fix: replaces autofix.core.fix_project (for tests). progress(row) is called after each bug.
    """
    if loader is None:
        from benchmarks import loader
    if fix is None:
        from autofix.core import fix_project as fix
    manifest = loader.load_manifest()["designs"]
    known_designs = set(manifest)
    known_bugs = {b["bug_id"] for e in manifest.values() for b in e["bugs"]}
    for name in designs or []:
        if name not in known_designs:
            raise KeyError(f"unknown benchmark design: {name}")
    for name in bug_ids or []:
        if name not in known_bugs:
            raise KeyError(f"unknown bug id: {name}")
    rows = []
    for design, entry in manifest.items():
        if designs and design not in designs:
            continue
        for bug in entry["bugs"]:
            if bug_ids and bug["bug_id"] not in bug_ids:
                continue
            t0 = time.time()
            files = loader.load_benchmark(design, bug["bug_id"])
            proj = SimpleNamespace(name=bug["bug_id"], files=files, editable=list(files))
            res = fix(proj, rules,
                      lint_impl=lambda f, d=design: loader.lint_project(f, d),
                      test_impl=lambda f, d=design: loader.run_project_testbench(f, d))
            row = _row(entry, {**bug, "design": design}, res, time.time() - t0)
            rows.append(row)
            if progress:
                progress(row)
    return {"summary": summarize(rows), "bugs": rows}


def _format(row):
    cleared = {True: "cleared", False: "NOT cleared", None: "-"}[row["target_cleared"]]
    return (f"{row['bug_id']:<36} {row['category']:<10} {row['outcome']:<13} "
            f"{row['status']:<15} rule {cleared:<11} tb {row['testbench_before']} -> {row['testbench_after']}"
            f"  {row['seconds']}s")


def cli_benchmark(args, rules):
    """Handle `python -m autofix --benchmark`. Returns the exit code."""
    designs = [args.design] if args.design else None
    bug_ids = [args.bug] if args.bug else None
    try:
        report = run_benchmark(rules, designs, bug_ids, progress=lambda r: print(_format(r), flush=True))
    except KeyError as err:
        print(f"error: {err.args[0]}")
        return 2
    s = report["summary"]
    print(f"\n{s['lint_fixed']}/{s['lint_total']} lint bugs fixed (rule cleared, testbench PASS); "
          f"{s['functional_still_failing']}/{s['functional_total']} functional bugs left failing "
          f"(expected); {s['functional_fixed']} functional fixed; {s['seconds']}s")
    out = Path(args.benchmark_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out}")
    return 0 if s["lint_fixed"] == s["lint_total"] else 1


def cli_project(args, rules):
    """Handle `python -m autofix --project PATH`. Returns the exit code."""
    from autofix.core import fix_project, write_section
    from core.project import load_project

    proj = load_project(args.project)
    res = fix_project(proj, rules, out_dir=args.out, regress=not args.no_regress,
                      require_pass=args.require_pass)
    tb = f", testbench {res['testbench']}" if "testbench" in res else ""
    print(f"{res['design']}: {res['status']}, fixed lines {res['fixed_lines']}{tb}")
    if res["fixed_files"]:
        print(f"wrote {len(res['fixed_files'])} fixed file(s) under {Path(args.out) / res['design']}")
    if args.results:
        write_section(args.results, res["attempts"])
        print(f"wrote autofix section to {args.results}")
    return 0 if res["status"] in ("kept", "nothing to fix") else 1
