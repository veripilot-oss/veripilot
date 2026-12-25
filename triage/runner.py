"""Triage tool: rerun failing tests across several seeds and classify them as
repeatable (fails on all seeds) or flaky (passes on some seeds, fails on others).

Writes results into the `triage` section of results/results.json.

Usage:
    python -m triage.runner fifo --seeds 1 2 3 4 5
    python -m triage.runner fifo --test tb_fifo_flaky --seeds 1 2 3 4 5
    python -m triage.runner fifo --variant buggy --seeds 1 2 3 4 5
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REQUIRED_VERILATOR = "5.034"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _tool_cmd(name: str) -> list[str]:
    """Resolve a tool across Linux and Windows MSYS2/native environments."""
    found = shutil.which(name)
    if found and found.endswith((".exe", ".bat", ".cmd")):
        return [found]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        candidate = os.path.join(d.strip('"'), name)
        if os.path.isfile(candidate):
            if os.name == "nt":
                return [shutil.which("perl") or "perl", candidate]
            return [candidate]
    return [shutil.which("perl") or "perl", name] if os.name == "nt" else [name]


def verilator_version() -> str:
    out = subprocess.run(
        _tool_cmd("verilator") + ["--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    m = re.search(r"Verilator\s+([\d.]+)", out)
    if not m:
        raise RuntimeError(f"cannot parse Verilator version from: {out!r}")
    return m.group(1)


def build_test(
    design: str,
    test_name: str,
    variant: str,
    root: Path,
    mdir: Path,
) -> Path:
    """Build the target RTL and testbench with Verilator."""
    ex = root / "examples" / design
    rtl = ex / variant / f"{design}.v"
    tb = ex / f"{test_name}.v"

    # Allow standalone testbench if rtl does not exist
    sources = []
    if rtl.exists():
        sources.append(str(rtl))
    if tb.exists():
        sources.append(str(tb))
    else:
        raise FileNotFoundError(f"Testbench not found: {tb}")

    top = test_name
    cmd = _tool_cmd("verilator") + [
        "--binary",
        "--timing",
        "-Wno-fatal",
        "-CFLAGS",
        "-std=gnu++17",
        "--top-module",
        top,
        "--Mdir",
        str(mdir),
    ] + sources

    res = subprocess.run(cmd, cwd=ex, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"Verilator build failed for {design} ({test_name}, variant={variant}):\n"
            f"{res.stderr or res.stdout}"
        )
    exe = mdir / (f"V{top}.exe" if os.name == "nt" else f"V{top}")
    return exe


def classify_output(returncode: int, output: str) -> str:
    """'pass' only on a clean exit 0, a PASS keyword and no FAIL keyword."""
    if returncode == 0 and re.search(r"^PASS\b", output, re.M) and "FAIL" not in output:
        return "pass"
    return "fail"


def run_seed_with_log(
    exe: Path,
    seed: int,
    cwd: Path,
    timeout: float = 300,
) -> tuple[str, str]:
    """Run one seed; return ("pass" | "fail", simulator output)."""
    try:
        res = subprocess.run(
            [str(exe), f"+verilator+seed+{seed}", "+verilator+rand+reset+2"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = res.stdout + res.stderr
        return classify_output(res.returncode, out), out
    except subprocess.TimeoutExpired:
        return "fail", f"timeout after {timeout}s"


def run_single_seed(
    exe: Path,
    seed: int,
    cwd: Path,
    timeout: float = 300,
) -> str:
    """Execute simulator executable with random seed parameters."""
    return run_seed_with_log(exe, seed, cwd, timeout)[0]


def _default_explain_fn():
    """triage.explain.explain_failure if that package is present, else None."""
    try:
        from triage.explain import explain_failure
    except ImportError:
        return None
    return explain_failure


def add_explanation(entry: dict, log_text: str, files: dict, explain_fn=None, **kwargs) -> dict:
    """Attach an optional plain-language `explanation` to a failing triage row.

    The explanation is advice only: label, runs and failures are never changed, and any
    error from the explainer is swallowed (the row is then returned without one).
    kwargs (e.g. complete_fn) are passed through to explain_fn.
    """
    if entry.get("label") not in ("flaky", "repeatable") or explain_fn is None:
        return entry
    try:
        res = explain_fn(entry["test"], log_text, files, entry["label"], **kwargs)
    except Exception:  # noqa: BLE001 - a broken explainer must not break triage
        return entry
    if isinstance(res, dict) and isinstance(res.get("text"), str) and res["text"].strip():
        entry["explanation"] = {
            "text": res["text"],
            "source": res.get("source"),
            "note": res.get("note"),
        }
    return entry


def classify_triage(runs: int, failures: int) -> str:
    """Assign label based on rerun failure count:
    - all failed -> 'repeatable'
    - mixed passes and failures -> 'flaky'
    - no failures -> 'pass'
    """
    if failures == 0:
        return "pass"
    if failures == runs:
        return "repeatable"
    return "flaky"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_triage_section(out_path: Path, new_labels: list[dict], version: str) -> dict:
    """Update only the `triage` section of results/results.json preserving other keys."""
    doc = {}
    if out_path.exists():
        try:
            doc = json.loads(out_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            raise RuntimeError(f"Cannot update corrupt {out_path}: {err}") from err
    now = _now()
    doc.setdefault("schema_version", 1)
    doc.setdefault(
        "run",
        {
            "id": now.replace(":", "-") + "-local",
            "started_at": now,
            "verilator_version": version,
        },
    )

    existing_labels = doc.get("triage", {}).get("labels", [])
    merged_map = {}
    for item in existing_labels:
        merged_map[(item.get("design"), item.get("test"))] = item
    for item in new_labels:
        key = (item.get("design"), item.get("test"))
        if item.get("label") == "pass":
            # The schema lists failing tests only (flaky or repeatable). A test that now
            # passes is not written, and a stale entry from an earlier failure is removed.
            merged_map.pop(key, None)
        else:
            merged_map[key] = item

    doc["triage"] = {
        "generated_at": now,
        "labels": list(merged_map.values()),
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out_path)
    return doc


def triage_test(
    design: str,
    test_name: str | None = None,
    variant: str = "golden",
    seeds: list[int] | None = None,
    out_path: Path | None = None,
    root: Path = REPO_ROOT,
    explain: bool = False,
    explain_fn=None,
    complete_fn=None,
) -> dict:
    """Rerun test across seeds, determine flaky vs repeatable, and record to results.json."""
    if seeds is None:
        seeds = [1, 2, 3, 4, 5]
    if test_name is None:
        test_name = f"tb_{design}"

    version = verilator_version()
    if version != REQUIRED_VERILATOR:
        raise RuntimeError(f"Verilator {REQUIRED_VERILATOR} required, found {version}")

    with tempfile.TemporaryDirectory(prefix="veripilot_triage_") as tmp:
        mdir = Path(tmp) / "obj_dir"
        exe = build_test(design, test_name, variant, root, mdir)
        ex_dir = root / "examples" / design

        runs_logs = [run_seed_with_log(exe, s, ex_dir) for s in seeds]
    results = [r for r, _ in runs_logs]
    fail_log = next((log for r, log in runs_logs if r == "fail"), "")

    runs = len(results)
    failures = sum(1 for r in results if r == "fail")
    label = classify_triage(runs, failures)

    triage_entry = {
        "design": design,
        "test": test_name,
        "label": label,
        "runs": runs,
        "failures": failures,
    }

    if explain:
        files = project_files(design, root, variant)
        kwargs = {"complete_fn": complete_fn} if complete_fn is not None else {}
        add_explanation(triage_entry, fail_log, files, explain_fn or _default_explain_fn(), **kwargs)

    if out_path:
        write_triage_section(out_path, [triage_entry], version)

    return triage_entry


def labels_from_regression(tests: list[dict]) -> list[dict]:
    """Classify failures from the regression reruns already in results.json.

    tests: rows of the `regression` section ({design, test, seed, status, ...}), as
    regress.runner writes them for one-file and multi-file designs alike. A row for the
    same (design, test, seed) seen later replaces an earlier one. Returns one triage row per
    (design, test) that failed at least once: `repeatable` if every seed failed, `flaky` if
    only some did. Tests that never failed are not returned (the schema lists failures only).
    """
    latest: dict = {}
    for t in tests:
        if not isinstance(t, dict) or not t.get("design") or not t.get("test"):
            continue
        latest[(t["design"], t["test"], t.get("seed"))] = t.get("status")
    groups: dict = {}
    for (design, test, _seed), status in latest.items():
        g = groups.setdefault((design, test), [0, 0])
        g[0] += 1
        g[1] += status != "pass"
    rows = []
    for (design, test), (runs, failures) in sorted(groups.items()):
        label = classify_triage(runs, failures)
        if label != "pass":
            rows.append({"design": design, "test": test, "label": label,
                         "runs": runs, "failures": failures})
    return rows


def _seed_summary(tests: list[dict], design: str, test: str) -> str:
    """A short log for the explainer when only per-seed results are known."""
    lines = [f"seed {t.get('seed')}: {str(t.get('status', '?')).upper()}"
             for t in tests if t.get("design") == design and t.get("test") == test]
    return "\n".join(lines)


def project_files(design: str, root: Path = REPO_ROOT, variant: str = "buggy") -> dict:
    """{repo-relative key: text} of a design via core.project.load_project, or {} if it cannot load.

    Works for examples/<design> in the one-file layout and for any folder with a veripilot.toml,
    so the suggestion sees every file of a multi-file design under its full key.
    """
    try:
        from core.project import load_project
        return dict(load_project(Path(root) / "examples" / design, variant=variant,
                                 repo_root=Path(root)).files)
    except Exception as err:  # a bad project must not crash triage; KeyboardInterrupt still stops it
        print(f"warning: triage: cannot load files of {design} ({variant}): "
              f"{type(err).__module__}.{type(err).__name__}: {err}", file=sys.stderr)
        return {}


def triage_from_results(
    results_path: Path,
    *,
    explain: bool = False,
    explain_fn=None,
    complete_fn=None,
    files_for=None,
    write: bool = True,
    variant: str = "buggy",
) -> list[dict]:
    """Label failures from the `regression` section of results_path and write the `triage` section.

    No simulator is run. files_for(design) -> {key: text} supplies files for the optional
    suggestion (default: project_files of `variant`, the variant the results came from). The suggestion never changes a label or a count.
    """
    path = Path(results_path)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise RuntimeError(f"Cannot read {path}: {err}") from err
    tests = (doc.get("regression") or {}).get("tests") or []
    rows = labels_from_regression(tests)
    if explain:
        fn = explain_fn or _default_explain_fn()
        files_for = files_for or (lambda d: project_files(d, variant=variant))
        kwargs = {"complete_fn": complete_fn} if complete_fn is not None else {}
        for row in rows:
            add_explanation(row, _seed_summary(tests, row["design"], row["test"]),
                            files_for(row["design"]), fn, **kwargs)
    if write:
        version = (doc.get("run") or {}).get("verilator_version") or REQUIRED_VERILATOR
        tested = {(t.get("design"), t.get("test")) for t in tests if isinstance(t, dict)}
        passing = [{"design": d, "test": t, "label": "pass"} for d, t in tested
                   if not any(r["design"] == d and r["test"] == t for r in rows)]
        write_triage_section(path, rows + passing, version)
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("design", nargs="?", default="fifo", help="Target design name (e.g. fifo, spi, timer)")
    p.add_argument("--test", default=None, help="Specific testbench module/file name")
    p.add_argument("--variant", default=None, choices=["golden", "buggy"],
                   help="RTL variant (default: golden; with --from-results: buggy)")
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5], help="Random seeds to evaluate")
    p.add_argument("--explain", action="store_true",
                   help="Add an optional plain-language suggestion (advice only; never changes the label)")
    p.add_argument("--from-results", type=Path, default=None, metavar="RESULTS_JSON",
                   help="Label failures from the regression reruns already in this results.json (no rebuild)")
    p.add_argument("--out", type=Path, default=REPO_ROOT / "results" / "results.json", help="Path to results.json")

    args = p.parse_args(argv)
    if args.from_results is not None:
        try:
            rows = triage_from_results(args.from_results, explain=args.explain,
                                       variant=args.variant or "buggy")
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        for r in rows:
            print(f"[{r['design']}:{r['test']}] label={r['label']} ({r['failures']}/{r['runs']} seeds failed)")
        print(f"updated triage section in {args.from_results} ({len(rows)} failing tests)")
        return 0
    try:
        res = triage_test(
            design=args.design,
            test_name=args.test,
            variant=args.variant or "golden",
            seeds=args.seeds,
            out_path=args.out,
            explain=args.explain,
        )
    except (RuntimeError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    print(
        f"[{res['design']}:{res['test']}] label={res['label']} "
        f"({res['failures']}/{res['runs']} failures across seeds {args.seeds})"
    )
    print(f"updated triage section in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
