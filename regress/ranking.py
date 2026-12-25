"""Rank regression tests by past failure rate from results.json history."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import sys
from typing import Any


def load_history(source: Path | str | Mapping[str, Any] | Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Load historical regression rows from a results.json path, parsed doc, or list of rows."""
    if source is None:
        return []
    if isinstance(source, (str, Path)):
        p = Path(source)
        if not p.exists():
            return []
        data = json.loads(p.read_text(encoding="utf-8"))
        return load_history(data)
    if isinstance(source, Mapping):
        if "regression" in source and isinstance(source["regression"], Mapping):
            rows = source["regression"].get("tests") or []
            return [dict(r) for r in rows]
        rows = source.get("tests") or []
        return [dict(r) for r in rows]
    return [dict(r) for r in source]


def _is_fail_status(status: Any) -> bool:
    s = str(status).strip().lower()
    return s in ("fail", "timeout", "not buildable", "not_buildable", "error")


def compute_failure_rates(
    history: Path | str | Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    design: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute per-test failure rate stats: runs, failures, passes, failure_rate, last_status."""
    rows = load_history(history)
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        if design is not None and row.get("design") != design:
            continue
        test_name = row.get("test")
        if not test_name:
            continue
        key = str(test_name)
        entry = stats.setdefault(
            key,
            {"runs": 0, "failures": 0, "passes": 0, "failure_rate": 0.0, "last_status": None},
        )
        entry["runs"] += 1
        failed = _is_fail_status(row.get("status", ""))
        if failed:
            entry["failures"] += 1
        else:
            entry["passes"] += 1
        entry["last_status"] = str(row.get("status", "")).lower()
        entry["failure_rate"] = round(entry["failures"] / entry["runs"], 6)
    return stats


def _test_key(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping):
        for k in ("test", "name", "bug_id"):
            if item.get(k):
                return str(item[k])
    return str(item)


def rank_tests(
    tests: Sequence[Any],
    history: Path | str | Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    *,
    design: str | None = None,
) -> list[Any]:
    """Order tests unseen-first, then highest past failure rate first, breaking ties by failure count then input order."""
    rates = compute_failure_rates(history, design=design)

    def _sort_key(idx_and_item: tuple[int, Any]) -> tuple[int, float, int, int]:
        idx, item = idx_and_item
        name = _test_key(item)
        info = rates.get(name)
        if not info:
            return (0, 0.0, 0, idx)
        return (1, -info["failure_rate"], -info["failures"], idx)

    return [item for _, item in sorted(enumerate(tests), key=_sort_key)]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rank tests by past failure rate")
    p.add_argument("--results", type=Path, default=Path("results/results.json"), help="Path to results.json")
    p.add_argument("--design", default=None, help="Optional design filter")
    p.add_argument("--tests", nargs="+", required=True, help="Test names to rank")
    p.add_argument("--json", action="store_true", dest="as_json", help="Print JSON with failure rates")
    args = p.parse_args(argv)

    history = load_history(args.results)
    rates = compute_failure_rates(history, design=args.design)
    ranked = rank_tests(args.tests, history, design=args.design)
    if args.as_json:
        payload = [
            {
                "test": t,
                "failure_rate": rates.get(t, {}).get("failure_rate", 0.0),
                "failures": rates.get(t, {}).get("failures", 0),
                "runs": rates.get(t, {}).get("runs", 0),
            }
            for t in ranked
        ]
        print(json.dumps(payload, indent=2))
    else:
        for t in ranked:
            info = rates.get(t, {})
            print(f"{t} rate={info.get('failure_rate', 0.0):.2f} ({info.get('failures', 0)}/{info.get('runs', 0)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
