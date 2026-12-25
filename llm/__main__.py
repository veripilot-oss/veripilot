"""python -m llm: let the model fix lint warnings, and keep only what the tool's gate accepts.

    python -m llm --project examples/fifo --out results/llm_fixes --patch results/llm_fixes.patch
    python -m llm --benchmark [--design fifo] [--bug fifo-lint-blkseq]

The model proposes; lint and the testbench decide (llm.fixer.judge). Your files are never edited:
kept fixes are written as copies under --out and as a patch you can review and `git apply`.
Without a key (VERIPILOT_LLM_API_KEY, or a .env file) nothing changes and the run says so.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from llm import client, project


def _merge_results(path: Path, design: str, rows: list) -> None:
    """Put this design's rows into the `autofix` section; rows of other designs stay."""
    from autofix.core import write_section
    old = []
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8")).get("autofix", {}).get("attempts", [])
        except (OSError, ValueError):
            old = []
    write_section(path, [r for r in old if r.get("design") != design] + rows)


def _print_result(res: dict) -> None:
    print(f"[{res['design']}] {res['status']}: rules {res.get('rules_before', [])} -> {res.get('rules_after', [])}"
          + (f", testbench {res['testbench']}" if "testbench" in res else ""))
    for r in res["attempts"]:
        mark = "verified" if r["verified"] else "not verified"
        print(f"  {r['rule']} {r['file']}:{r['line']}  {mark}  {r['note']}")
    for d in res["declined"]:
        print(f"  {d['rule']} {d['file']}:{d['line']}  declined ({d['verdict']}): {d['note']}")


def cli_project(args) -> int:
    from core import load_project
    proj = load_project(args.project, variant=args.variant)
    res = project.fix_project(proj, rules=args.rules, out_dir=args.out, regress=not args.no_regress,
                              require_pass=args.require_pass, max_attempts=args.max_attempts,
                              log_path=args.log, patch_path=args.patch if args.out or args.patch else None)
    _print_result(res)
    if args.results:
        _merge_results(Path(args.results), res["design"], res["attempts"])
    if any(d["verdict"] == "no_llm" for d in res["declined"]):
        print("No reply from the model (no key, network error or timeout). Nothing was changed.")
    return 0 if res["status"] in ("kept", "nothing to fix") else 1


def _benchmark_bugs(design, bug, category=None):
    from benchmarks import loader
    manifest = loader.load_manifest()
    if design and design not in manifest["designs"]:
        raise KeyError(f"unknown benchmark design: {design}")
    bugs = [b for name, e in manifest["designs"].items() if not design or name == design for b in e["bugs"]]
    if category:
        bugs = [b for b in bugs if b["category"] == category]
    if bug:
        bugs = [b for b in bugs if b["bug_id"] == bug]
        if not bugs:
            raise KeyError(f"unknown benchmark bug: {bug}")
    return loader, bugs


def cli_benchmark(args) -> int:
    try:
        loader, bugs = _benchmark_bugs(args.design, args.bug, args.category)
    except KeyError as err:
        print(f"error: {err.args[0]}", file=sys.stderr)
        return 2
    rows = []
    for b in bugs:
        design = b["design"]
        files = loader.load_benchmark(design, b["bug_id"])
        proj = SimpleNamespace(name=design, files=files, editable=list(files))
        t0 = time.time()
        want = b.get("lint_rule")
        rules = args.rules if args.rules or args.all_warnings else ([want] if want else [])  # target rule only
        res = project.fix_project(
            proj, rules=rules, regress=not args.no_regress, max_attempts=args.max_attempts, log_path=args.log,
            lint_impl=lambda f, d=design: loader.lint_project(f, d),
            test_impl=lambda f, d=design: loader.run_project_testbench(f, d))
        cleared = None if not want else want not in res.get("rules_after", res.get("rules_before", []))
        row = {"design": design, "bug_id": b["bug_id"], "category": b["category"], "lint_rule": want,
               "status": res["status"], "target_cleared": cleared, "testbench": res.get("testbench"),
               "verified": sum(1 for r in res["attempts"] if r["verified"]), "attempts": len(res["attempts"]),
               "declined": [d["verdict"] for d in res["declined"]], "seconds": round(time.time() - t0, 1)}
        rows.append(row)
        print(f"{b['bug_id']:36} {row['status']:15} cleared={cleared}  testbench={row['testbench']}  "
              f"declined={row['declined']}  {row['seconds']}s", flush=True)
        if client.quota_hit:
            print(f"Stopped: the model's quota is used up ({client.last_error}). "
                  "Rerun the remaining bugs later; they are NOT counted as failures.", flush=True)
            break
    lint = [r for r in rows if r["lint_rule"]]
    summary = {"model": project.model_name(), "bugs": len(rows), "lint_total": len(lint),
               "lint_cleared": sum(1 for r in lint if r["target_cleared"] and r["status"] == "kept"),
               "no_reply": sum(1 for r in rows if "no_llm" in r["declined"]), "not_run": len(bugs) - len(rows)}
    print(f"lint bugs with the target warning cleared: {summary['lint_cleared']}/{summary['lint_total']} "
          f"(model {summary['model']}, no reply for {summary['no_reply']})")
    out = Path(args.benchmark_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "bugs": rows}, indent=2) + "\n", encoding="utf-8", newline="\n")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m llm", description=__doc__.split("\n")[0])
    ap.add_argument("--project", metavar="PATH", help="a project dir or veripilot.toml (core.load_project)")
    ap.add_argument("--variant", default="buggy", help="project variant to load (default: buggy)")
    ap.add_argument("--benchmark", action="store_true", help="run on the benchmark bugs")
    ap.add_argument("--design", help="with --benchmark: one design")
    ap.add_argument("--bug", help="with --benchmark: one bug id")
    ap.add_argument("--category", choices=["lint", "functional"], help="with --benchmark: only lint or only functional bugs")
    ap.add_argument("--rules", nargs="+", metavar="RULE", help="only these lint rules (default: all)")
    ap.add_argument("--all-warnings", action="store_true", help="with --benchmark: also try warnings other than the bug's own rule")
    ap.add_argument("--out", help="write the kept files here, under <out>/<design>/")
    ap.add_argument("--patch", help="write the kept fixes as one unified diff")
    ap.add_argument("--results", help="merge the fix rows into this results.json (autofix section)")
    ap.add_argument("--log", default=None, help="append every attempt to this JSON-lines fix log")
    ap.add_argument("--no-regress", action="store_true", help="skip the testbench: keep on lint alone, never verified")
    ap.add_argument("--require-pass", action="store_true", help="revert unless the final testbench passes")
    ap.add_argument("--max-attempts", type=int, default=40, help="most model fixes to try (bounds the calls)")
    ap.add_argument("--benchmark-out", default="results/llm_benchmark.json")
    args = ap.parse_args(argv)
    if bool(args.project) == bool(args.benchmark):
        ap.error("give exactly one of --project PATH or --benchmark")
    if args.project and (args.design or args.bug or args.category):
        ap.error("--design, --bug and --category go with --benchmark")
    return cli_benchmark(args) if args.benchmark else cli_project(args)


if __name__ == "__main__":
    sys.exit(main())
