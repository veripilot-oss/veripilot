"""Flaky-test detection for VeriPilot by rerunning the same seed and comparing verdicts.

Relation to triage:
- `triage/runner.py` (`triage_test` and #73 `labels_from_regression`) classifies failures
  across *different* seeds from `results.json` (`regression.tests` deduplicates by
  `(design, test, seed)`).
- `regress.flaky.detect_flaky` reruns the *exact same seed* `reruns` times and compares
  verdicts to detect same-seed non-determinism (timeouts near the deadline, unseeded
  DPI/external calls, or host-timing races). Note: Verilator compiles deterministic C++
  for a fixed `+verilator+seed+<N>` and `+verilator+rand+reset+2`, so pure-RTL/Verilog
  `$urandom` flakiness (like `examples/fifo/tb_fifo_flaky.v`) repeats identically on a
  fixed seed and requires varying seeds (`detect_flaky_seeds` or `triage`) to detect.

Consumer output shape (`detect_flaky`):
    {
        "seed": int,
        "runs": int,
        "passes": int,
        "failures": int,
        "flaky": bool,
        "build_error": bool,
        "classification": "pass" | "flaky" | "repeatable" | "not_buildable",
        "statuses": list[str],
    }

Use `to_triage_entry(summary, design=..., test=...)` to map a summary to the
`{"design", "test", "label", "runs", "failures"}` shape used by triage / `results_schema.md`.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import json
from pathlib import Path
import sys
from typing import Any

from regress.runner import run_one_seed


def _normalize_verdict(verdict: str) -> str:
    v = str(verdict).strip().upper()
    if v == "PASS":
        return "pass"
    if v in ("NOT BUILDABLE", "NOT_BUILDABLE"):
        return "not_buildable"
    return "fail"


def compare_seed_reruns(verdicts: Sequence[str]) -> dict[str, Any]:
    """Compare verdicts from rerunning the same seed and classify pass / flaky / repeatable."""
    raw = [str(v) for v in verdicts]
    if not raw:
        raise ValueError("at least one verdict is required")
    normalized = [_normalize_verdict(v) for v in raw]
    if any(v == "not_buildable" for v in normalized):
        return {
            "runs": len(raw),
            "passes": 0,
            "failures": len(raw),
            "flaky": False,
            "build_error": True,
            "classification": "not_buildable",
            "statuses": raw,
        }

    passes = sum(1 for v in normalized if v == "pass")
    failures = len(normalized) - passes
    if failures == 0:
        classification = "pass"
    elif passes == 0:
        classification = "repeatable"
    else:
        classification = "flaky"

    return {
        "runs": len(raw),
        "passes": passes,
        "failures": failures,
        "flaky": classification == "flaky",
        "build_error": False,
        "classification": classification,
        "statuses": raw,
    }


def detect_flaky(
    design_files: Any,
    testbench_files: Any = None,
    *,
    seed: int = 1,
    reruns: int = 3,
    include_dirs: Sequence[str | Path] = (),
    defines: Mapping[str, Any] | Sequence[str] | None = None,
    top: str | None = None,
    timeout: float = 60,
    use_cache: bool = True,
    cache_dir: Path | None = None,
    runner_fn: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """Rerun the exact same seed multiple times and compare verdicts to detect flakiness."""
    if reruns < 2:
        raise ValueError("reruns must be at least 2 to compare same-seed runs")

    exec_fn = runner_fn or run_one_seed
    verdicts: list[str] = []
    for _ in range(reruns):
        verdict = exec_fn(
            design_files,
            testbench_files,
            include_dirs=include_dirs,
            defines=defines,
            top=top,
            seed=seed,
            timeout=timeout,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
        verdicts.append(verdict)
        if _normalize_verdict(verdict) == "not_buildable":
            break

    summary = compare_seed_reruns(verdicts)
    summary["seed"] = seed
    return summary


def detect_flaky_seeds(
    design_files: Any,
    testbench_files: Any = None,
    *,
    seeds: Sequence[int] = (1, 2, 3),
    reruns: int = 3,
    include_dirs: Sequence[str | Path] = (),
    defines: Mapping[str, Any] | Sequence[str] | None = None,
    top: str | None = None,
    timeout: float = 60,
    use_cache: bool = True,
    cache_dir: Path | None = None,
    runner_fn: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """Rerun each seed `reruns` times and report which seeds are non-deterministic."""
    per_seed = [
        detect_flaky(
            design_files,
            testbench_files,
            seed=s,
            reruns=reruns,
            include_dirs=include_dirs,
            defines=defines,
            top=top,
            timeout=timeout,
            use_cache=use_cache,
            cache_dir=cache_dir,
            runner_fn=runner_fn,
        )
        for s in seeds
    ]
    flaky_seeds = [entry["seed"] for entry in per_seed if entry["flaky"]]
    return {
        "any_flaky": bool(flaky_seeds),
        "flaky_seeds": flaky_seeds,
        "per_seed": per_seed,
    }


def to_triage_entry(summary: Mapping[str, Any], *, design: str, test: str) -> dict[str, Any]:
    """Convert a detect_flaky summary into the {design, test, label, runs, failures} triage shape."""
    return {
        "design": design,
        "test": test,
        "label": str(summary.get("classification", "repeatable")),
        "runs": int(summary.get("runs", 0)),
        "failures": int(summary.get("failures", 0)),
    }


def _resolve_cli_target(raw_target: str, *, variant: str = "golden", testbench: str | None = None) -> Any:
    """Resolve CLI target onto a core.Project when it is a manifest or example folder, else a Path."""
    target = Path(raw_target)
    if not target.exists():
        candidate = Path(__file__).resolve().parent.parent / "examples" / raw_target
        if candidate.exists():
            target = candidate

    try:
        from core.project import MANIFEST_NAME, load_project
    except ImportError:
        return target

    if (target.is_file() and target.name == MANIFEST_NAME) or (target.is_dir() and (target / MANIFEST_NAME).is_file()):
        return load_project(target, variant=variant, testbench=testbench)
    if target.is_dir() and (target / variant / f"{target.name}.v").is_file():
        return load_project(target, variant=variant, testbench=testbench)
    return target


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Detect flaky tests by rerunning the same seed")
    p.add_argument("target", help="Design directory, veripilot.toml, or example name")
    p.add_argument("--seed", type=int, default=1, help="Seed to rerun")
    p.add_argument("--reruns", type=int, default=3, help="Number of same-seed reruns (>= 2)")
    p.add_argument("--variant", default="golden", choices=["golden", "buggy"], help="Example layout variant")
    p.add_argument("--top", default=None, help="Top module name")
    p.add_argument("--testbench", action="append", default=[], dest="testbenches", help="Testbench file(s)")
    p.add_argument("--include-dir", action="append", default=[], dest="include_dirs", help="Include directory")
    p.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = p.parse_args(argv)

    tb_opt = args.testbenches[0] if len(args.testbenches) == 1 and "/" not in args.testbenches[0] and not args.testbenches[0].endswith((".v", ".sv")) else None
    target = _resolve_cli_target(args.target, variant=args.variant, testbench=tb_opt)
    tb_arg = None if hasattr(target, "files") else (args.testbenches or None)
    try:
        res = detect_flaky(
            target,
            tb_arg,
            seed=args.seed,
            reruns=args.reruns,
            include_dirs=args.include_dirs,
            top=args.top,
        )
    except (ValueError, FileNotFoundError, RuntimeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"seed={res['seed']} classification={res['classification']} "
            f"failures={res['failures']}/{res['runs']} statuses={res['statuses']}"
        )
    return 1 if res["flaky"] else 0


if __name__ == "__main__":
    sys.exit(main())
