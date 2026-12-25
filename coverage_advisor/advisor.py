#!/usr/bin/env python3
"""Coverage Advisor for VeriPilot.

Builds designs with Verilator --coverage, executes testbenches, parses
line and toggle coverage from verilator_coverage annotations, and generates
standardized JSON reports.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List


def is_declaration_line(code: str) -> bool:
    """Return True if a line is a declaration or structural definition rather than an executable statement/branch."""
    stripped = code.strip()
    if not stripped or stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
        return True

    # Declaration keywords at start of line
    decl_patterns = [
        r"^(?:input|output|inout)\b",
        r"^(?:wire|reg|integer|real|time)\b",
        r"^(?:parameter|localparam)\b",
        r"^(?:module|endmodule)\b",
        r"^(?:`default_nettype|`timescale|`include|`define|`ifdef|`ifndef|`endif)\b",
    ]
    for pat in decl_patterns:
        if re.search(pat, stripped):
            return True

    # Port list lines (e.g. "input wire reset," or "[7:0] data_in,")
    if re.match(r"^(?:input|output|inout|wire|reg|\w+)?\s*(?:\[[^\]]+\])?\s*\w+\s*[,;)]", stripped):
        if any(kw in stripped for kw in ["input", "output", "inout", "wire", "reg", "parameter", "localparam"]):
            return True

    return False


def _find_annotated_file(
    annotated_dir: Path,
    source_file: Path,
    rel_key: str | None = None,
) -> Path | None:
    """Locate the Verilator-annotated file corresponding to a source file."""
    candidates_to_check: list[Path] = []
    if rel_key:
        candidates_to_check.append(annotated_dir / rel_key)
        candidates_to_check.append(annotated_dir / PurePosixPath(rel_key).name)
    candidates_to_check.append(annotated_dir / source_file.name)
    for cand in candidates_to_check:
        if cand.is_file():
            return cand
    glob_hits = sorted(annotated_dir.glob(f"*{source_file.name}*"))
    return glob_hits[0] if glob_hits else None


def _parse_annotated_counts(
    annotated_file: Path,
    rel_file_path: str,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Parse one Verilator-annotated file into (covered_points, total_points, uncovered)."""
    uncovered: list[dict[str, Any]] = []
    total_points = 0
    covered_points = 0

    # Pattern for verilator annotation lines:
    # Example format:
    # %000000   wire foo;  (0 hits)
    # %000005   wire baz;  (5 hits, below annotate-min)
    # ~000005   wire qux;  (5 hits, split/partial line)
    #  000010   wire bar;  (10 hits)
    #  ######   uncovered branch/statement
    line_num = 0
    with open(annotated_file, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line_num += 1
            match = re.match(r"^\s*([%#~]?\d+|######)\s+(.*)$", line)
            if match:
                prefix = match.group(1).strip()
                code_text = match.group(2).strip()

                # Check if it's a declaration/port definition that shouldn't be counted as an uncovered statement/branch gap
                is_decl = is_declaration_line(code_text)

                hits = 0 if prefix == "######" else int(prefix.lstrip("%#~"))
                if hits == 0:
                    if not is_decl:
                        total_points += 1
                        uncovered.append({
                            "file": rel_file_path,
                            "line": line_num,
                            "kind": "line_or_branch",
                            "code": code_text
                        })
                else:
                    total_points += 1
                    covered_points += 1

    return covered_points, total_points, uncovered


def parse_annotated_coverage(annotated_dir: Path, source_file: Path, repo_root: Path | None = None) -> tuple[float, list[dict[str, Any]]]:
    """Parse Verilator annotated coverage file to extract coverage stats and uncovered lines.
    
    Filters out port declarations and structural keywords so only actual statement
    and branch lines are reported as uncovered.
    Uses repo-root-relative path for the 'file' field.
    """
    annotated_file = _find_annotated_file(annotated_dir, source_file)
    if annotated_file is None:
        return 0.0, []

    # Compute relative file path to repo root if possible
    if repo_root:
        try:
            rel_file_path = source_file.resolve().relative_to(repo_root.resolve()).as_posix()
        except Exception:
            rel_file_path = source_file.as_posix()
    else:
        rel_file_path = source_file.as_posix()

    covered_points, total_points, uncovered = _parse_annotated_counts(annotated_file, rel_file_path)
    percent = (covered_points / total_points * 100.0) if total_points > 0 else 100.0
    return round(percent, 2), uncovered


def parse_multi_file_coverage(
    annotated_dir: Path,
    source_files: Sequence[Path | str] | Mapping[str, Path | str],
    repo_root: Path | None = None,
) -> tuple[float, list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Parse Verilator annotated coverage across multiple design files.

    Returns (overall_percent, uncovered_items, per_file_summary), where every entry
    in uncovered_items carries its repo-relative forward-slash ``file`` path.
    """
    if isinstance(source_files, Mapping):
        entries = [(str(k).replace("\\", "/"), Path(v)) for k, v in source_files.items()]
    else:
        entries = []
        for item in source_files:
            p = Path(item)
            if repo_root:
                try:
                    rel = p.resolve().relative_to(repo_root.resolve()).as_posix()
                except Exception:
                    rel = p.as_posix()
            else:
                rel = p.as_posix()
            entries.append((rel, p))

    total_covered = 0
    total_points = 0
    all_uncovered: list[dict[str, Any]] = []
    per_file: dict[str, dict[str, Any]] = {}

    for rel_key, src_path in entries:
        ann = _find_annotated_file(annotated_dir, src_path, rel_key=rel_key)
        if ann is None:
            per_file[rel_key] = {
                "covered_percent": 0.0,
                "uncovered_count": 0,
                "covered_bins": 0,
                "total_bins": 0,
                "uncovered": [],
            }
            continue
        cov_pts, pts, uncov = _parse_annotated_counts(ann, rel_key)
        total_covered += cov_pts
        total_points += pts
        all_uncovered.extend(uncov)
        pct = round((cov_pts / pts * 100.0) if pts > 0 else 100.0, 2)
        per_file[rel_key] = {
            "covered_percent": pct,
            "uncovered_count": len(uncov),
            "covered_bins": cov_pts,
            "total_bins": pts,
            "uncovered": uncov,
        }

    overall_pct = round((total_covered / total_points * 100.0) if total_points > 0 else 100.0, 2)
    return overall_pct, all_uncovered, per_file


def _parse_cov_meta(meta: str) -> dict[str, str]:
    """Decode Verilator coverage.dat metadata string (`\\x01k\\x02v` pairs)."""
    out: dict[str, str] = {}
    for part in meta.split("\x01"):
        if not part:
            continue
        if "\x02" in part:
            k, v = part.split("\x02", 1)
            out[k] = v
    return out


def _map_cov_file_key(
    raw_file: str,
    known_keys: Sequence[str],
    repo_root: Path | None,
) -> str | None:
    """Map a Verilator coverage.dat filename to the matching repo-relative results.json key."""
    norm = raw_file.strip().replace("\\", "/")
    if norm.startswith("./"):
        norm = norm[2:]
    if norm in known_keys:
        return norm
    if repo_root is not None:
        try:
            rel = Path(raw_file).resolve().relative_to(repo_root.resolve()).as_posix()
            if rel in known_keys or not known_keys:
                return rel
        except (ValueError, OSError):
            pass
    base = PurePosixPath(norm).name
    matches = [k for k in known_keys if PurePosixPath(k).name == base]
    if len(matches) == 1:
        return matches[0]
    return None if known_keys else norm


def parse_coverage_dat(
    coverage_dat: Path,
    source_files: Sequence[str] | Mapping[str, Any] | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Parse Verilator raw coverage.dat bins and group uncovered bins by results.json file key.

    Note: ``coverage.dat`` contains all Verilator coverage bins (``v_line``, ``v_branch``,
    ``v_toggle``, etc.), so ``total_bins`` here can differ from ``parse_multi_file_coverage``
    (which counts annotated source lines after ``is_declaration_line`` filtering).
    """
    known_keys: list[str] = (
        [str(k).replace("\\", "/") for k in source_files.keys()]
        if isinstance(source_files, Mapping)
        else [str(k).replace("\\", "/") for k in (source_files or ())]
    )
    per_file: dict[str, dict[str, Any]] = {
        k: {
            "covered_bins": 0,
            "total_bins": 0,
            "covered_percent": 100.0,
            "uncovered_count": 0,
            "uncovered_bins": [],
        }
        for k in known_keys
    }
    uncovered_bins: list[dict[str, Any]] = []
    by_kind: dict[str, dict[str, int]] = {}
    total_bins = 0
    covered_bins = 0

    if not coverage_dat.is_file():
        return {
            "total_bins": 0,
            "covered_bins": 0,
            "covered_percent": 100.0,
            "uncovered_bins": [],
            "uncovered_by_file": {k: [] for k in known_keys},
            "files": per_file,
            "by_kind": by_kind,
        }

    rec_re = re.compile(r"^C\s+'([^']*)'\s+(\d+)\s*$")
    for raw in coverage_dat.read_text(encoding="utf-8", errors="replace").splitlines():
        m = rec_re.match(raw.strip())
        if not m:
            continue
        meta = _parse_cov_meta(m.group(1))
        hits = int(m.group(2))
        raw_file = meta.get("f", "")
        if not raw_file:
            continue
        file_key = _map_cov_file_key(raw_file, known_keys, repo_root)
        if file_key is None:
            continue

        entry = per_file.setdefault(
            file_key,
            {
                "covered_bins": 0,
                "total_bins": 0,
                "covered_percent": 100.0,
                "uncovered_count": 0,
                "uncovered_bins": [],
            },
        )
        bin_kind = meta.get("t") or meta.get("page", "").split("/", 1)[0] or "line"
        kind_entry = by_kind.setdefault(bin_kind, {"covered": 0, "total": 0})
        kind_entry["total"] += 1
        entry["total_bins"] += 1
        total_bins += 1
        if hits > 0:
            kind_entry["covered"] += 1
            entry["covered_bins"] += 1
            covered_bins += 1
        else:
            line_no = int(meta["l"]) if meta.get("l", "").isdigit() else 0
            item = {
                "file": file_key,
                "line": line_no,
                "kind": bin_kind,
                "hits": hits,
                "page": meta.get("page", ""),
                "hier": meta.get("h", ""),
                "comment": meta.get("o", ""),
            }
            entry["uncovered_bins"].append(item)
            entry["uncovered_count"] += 1
            uncovered_bins.append(item)

    for info in per_file.values():
        tot = info["total_bins"]
        info["covered_percent"] = round((info["covered_bins"] / tot * 100.0) if tot > 0 else 100.0, 2)

    overall_pct = round((covered_bins / total_bins * 100.0) if total_bins > 0 else 100.0, 2)
    return {
        "total_bins": total_bins,
        "covered_bins": covered_bins,
        "covered_percent": overall_pct,
        "uncovered_bins": uncovered_bins,
        "uncovered_by_file": {k: list(v["uncovered_bins"]) for k, v in per_file.items()},
        "files": per_file,
        "by_kind": by_kind,
    }


def _resolve_tool_cmd(tool_name: str) -> list[str]:
    """Resolve a tool executable (e.g. 'verilator' or 'verilator_coverage') across Linux and Windows.
    On Windows native Python, shutil.which('verilator') returns None because the Perl script
    has no .exe extension. Scans PATH for an extensionless script and runs it with Perl.
    """
    if tool_name == "verilator":
        try:
            from lint.linter import _get_verilator_base_cmd
            return list(_get_verilator_base_cmd())
        except ImportError:
            pass
    # 1. Standard which lookup (works on Linux or Windows when .exe/.bat exists)
    found = shutil.which(tool_name)
    if found and (found.endswith(".exe") or found.endswith(".bat") or found.endswith(".cmd")):
        return [found]

    # 2. Scan PATH for extensionless file or perl script
    path_dirs = os.environ.get("PATH", "").split(os.pathsep)
    for d in path_dirs:
        d = d.strip('"')
        candidate = os.path.join(d, tool_name)
        if os.path.isfile(candidate):
            if sys.platform.startswith("win") or os.name == "nt":
                perl = shutil.which("perl") or "perl"
                return [perl, candidate]
            return [candidate]

    # 3. Fallbacks
    if sys.platform.startswith("win") or os.name == "nt":
        perl = shutil.which("perl") or "perl"
        return [perl, tool_name]
    return [tool_name]


def run_design_coverage(design_name: str, root_dir: Path) -> dict[str, Any]:
    """Build, execute, and analyze coverage for a given example design."""
    example_dir = root_dir / "examples" / design_name
    golden_dir = example_dir / "golden"
    golden_rtl = golden_dir / f"{design_name}.v"
    tb_file = example_dir / f"tb_{design_name}.v"

    if not golden_rtl.exists() or not tb_file.exists():
        raise FileNotFoundError(f"Missing RTL or testbench for design '{design_name}' at {example_dir}")

    obj_dir = example_dir / "obj_dir"
    annotate_dir = example_dir / "annotated"
    coverage_dat = example_dir / "coverage.dat"

    # Clean previous artifacts
    if obj_dir.exists():
        shutil.rmtree(obj_dir)
    if annotate_dir.exists():
        shutil.rmtree(annotate_dir)
    if coverage_dat.exists():
        coverage_dat.unlink()

    top_module = f"tb_{design_name}"

    # 1. Compile with Verilator including -CFLAGS -std=gnu++17
    verilator_bin = _resolve_tool_cmd("verilator")
    build_cmd = verilator_bin + [
        "--binary",
        "--timing",
        "--coverage",
        "-Wno-fatal",
        "-CFLAGS",
        "-std=gnu++17",
        "--top-module",
        top_module,
        "--Mdir",
        str(obj_dir),
        str(golden_rtl),
        str(tb_file)
    ]
    res_build = subprocess.run(build_cmd, cwd=example_dir, capture_output=True, text=True)
    if res_build.returncode != 0:
        err_msg = res_build.stderr.strip() or res_build.stdout.strip()
        raise RuntimeError(f"Verilator build failed for {design_name} (code {res_build.returncode}):\n{err_msg}")

    # 2. Run simulation binary
    exe_name = f"V{top_module}"
    if os.name == "nt" or sys.platform.startswith("win"):
        exe_path = obj_dir / f"{exe_name}.exe"
    else:
        exe_path = obj_dir / exe_name

    res_sim = subprocess.run([str(exe_path)], cwd=example_dir, capture_output=True, text=True)
    if res_sim.returncode != 0:
        err_msg = res_sim.stderr.strip() or res_sim.stdout.strip()
        raise RuntimeError(f"Simulation execution failed for {design_name} (code {res_sim.returncode}):\n{err_msg}")

    # 3. Annotate coverage
    annotate_dir.mkdir(parents=True, exist_ok=True)
    cov_bin = _resolve_tool_cmd("verilator_coverage")
    cov_cmd = cov_bin + [
        "--annotate",
        str(annotate_dir),
        "--annotate-all",
        "--annotate-min",
        "1",
        str(coverage_dat)
    ]
    res_cov = subprocess.run(cov_cmd, cwd=example_dir, capture_output=True, text=True)
    if res_cov.returncode != 0:
        err_msg = res_cov.stderr.strip() or res_cov.stdout.strip()
        raise RuntimeError(f"verilator_coverage failed for {design_name} (code {res_cov.returncode}):\n{err_msg}")

    # 4. Parse annotated coverage with relative paths and declaration filtering
    covered_pct, uncovered = parse_annotated_coverage(annotate_dir, golden_rtl, repo_root=root_dir)

    # Clean up non-tracked artifacts
    if obj_dir.exists():
        shutil.rmtree(obj_dir)
    if annotate_dir.exists():
        shutil.rmtree(annotate_dir)
    if coverage_dat.exists():
        coverage_dat.unlink()

    return {
        "name": design_name,
        "covered_percent": covered_pct,
        "uncovered": uncovered
    }


def _proj_get(project: Any, key: str, default: Any = None) -> Any:
    if isinstance(project, Mapping):
        return project.get(key, default)
    return getattr(project, key, default)


def _try_load_project(target: Any, variant: str | None = None) -> tuple[Any, str | None]:
    """Load target with core.load_project when it is a veripilot.toml, manifest dir, or example dir.

    Coverage is measured against the working ``golden`` variant by default when ``target``
    is an ``examples/<name>`` directory (falling back to ``buggy`` only if ``golden`` is
    absent), unless ``variant`` is explicitly requested. Returns ``(project_or_none, variant_label)``.
    """
    if not isinstance(target, (str, Path)):
        return None, None
    try:
        from core.project import MANIFEST_NAME, load_project
    except ImportError:
        return None, None
    p = Path(target)
    if (p.is_file() and p.name == MANIFEST_NAME) or (p.is_dir() and (p / MANIFEST_NAME).is_file()):
        return load_project(p), "manifest"
    if p.is_dir() and ((p / "golden" / f"{p.name}.v").is_file() or (p / "buggy" / f"{p.name}.v").is_file()):
        chosen = variant or ("golden" if (p / "golden" / f"{p.name}.v").is_file() else "buggy")
        return load_project(p, variant=chosen), chosen
    return None, None


def _infer_project_variant(project: Any, explicit_variant: str | None = None) -> str:
    if explicit_variant:
        return explicit_variant
    manifest = getattr(project, "manifest", None)
    if manifest is not None:
        return "manifest"
    sources = _proj_get(project, "sources") or ()
    for s in sources:
        norm = str(s).replace("\\", "/")
        if "/golden/" in norm:
            return "golden"
        if "/buggy/" in norm:
            return "buggy"
    return "project" if hasattr(project, "write_to") else "dict"


def run_project_coverage(
    project: Any,
    name: str | None = None,
    *,
    seed: int | None = None,
    timeout: float = 300,
    variant: str | None = None,
) -> dict[str, Any]:
    """Build, run with coverage, and report per-file uncovered lines and bins for a multi-file Project.

    Supports core.Project objects (loaded via core.load_project), a veripilot.toml/directory path,
    or Project dicts (``files``, ``top``, ``include_dirs``, ``defines``, ``testbench``, optional ``sources``).
    When passed an ``examples/<name>`` directory, coverage defaults to the ``golden`` variant
    (pass ``variant="buggy"`` to override) and reports ``"variant"`` in the returned summary.
    """
    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from regress.runner import (
        _define_flags,
        _exe_name,
        _is_testbench_path,
        _prepare_spec,
    )

    loaded, loaded_variant = _try_load_project(project, variant=variant)
    if loaded is not None:
        project = loaded
    report_variant = _infer_project_variant(project, loaded_variant or variant)

    verilator_bin = _resolve_tool_cmd("verilator")
    cov_bin = _resolve_tool_cmd("verilator_coverage")

    # Fast path for core.Project: use Project.write_to and Written.build_args directly
    if callable(getattr(project, "write_to", None)):
        design_name = name or project.name or project.top or "project"
        with tempfile.TemporaryDirectory(prefix="veripilot_cov_") as tmp:
            work = Path(tmp)
            obj_dir = work / "obj_dir"
            annotate_dir = work / "annotated"
            annotate_dir.mkdir(parents=True, exist_ok=True)
            written = project.write_to(work)
            # Written.build_args(obj_dir) starts with ["--binary", "--timing", ...];
            # insert "--coverage" immediately after "--binary" and guard that contract.
            build_args = list(written.build_args(obj_dir))
            if not build_args or build_args[0] != "--binary":
                raise ValueError(f"Expected Written.build_args to start with '--binary', got {build_args[:2]!r}")
            cmd = verilator_bin + [build_args[0], "--coverage"] + build_args[1:]
            res_build = subprocess.run(cmd, cwd=written.dir, capture_output=True, text=True, timeout=timeout)
            if res_build.returncode != 0:
                err_msg = res_build.stderr.strip() or res_build.stdout.strip()
                raise RuntimeError(f"Verilator build failed for {design_name} (code {res_build.returncode}):\n{err_msg}")

            exe_path = written.exe(obj_dir)
            if not exe_path.exists() and not (os.name == "nt"):
                alt = obj_dir / f"V{written.testbench_top}"
                if alt.exists():
                    exe_path = alt
            sim_cmd = [str(exe_path)]
            if seed is not None:
                sim_cmd.extend([f"+verilator+seed+{seed}", "+verilator+rand+reset+2"])
            res_sim = subprocess.run(sim_cmd, cwd=written.dir, capture_output=True, text=True, timeout=timeout)
            if res_sim.returncode != 0:
                err_msg = res_sim.stderr.strip() or res_sim.stdout.strip()
                raise RuntimeError(f"Simulation execution failed for {design_name} (code {res_sim.returncode}):\n{err_msg}")

            coverage_dat = written.dir / "coverage.dat"
            cov_cmd = cov_bin + [
                "--annotate", str(annotate_dir), "--annotate-all", "--annotate-min", "1", str(coverage_dat),
            ]
            res_cov = subprocess.run(cov_cmd, cwd=written.dir, capture_output=True, text=True, timeout=timeout)
            if res_cov.returncode != 0:
                err_msg = res_cov.stderr.strip() or res_cov.stdout.strip()
                raise RuntimeError(f"verilator_coverage failed for {design_name} (code {res_cov.returncode}):\n{err_msg}")

            design_source_map = {k: written.paths[k] for k in written.sources}
            covered_pct, uncovered, per_file = parse_multi_file_coverage(
                annotate_dir, design_source_map, repo_root=None,
            )
            dat_summary = parse_coverage_dat(coverage_dat, design_source_map, repo_root=written.dir)
            uncovered_by_file = {k: list(v.get("uncovered", [])) for k, v in per_file.items()}
            return {
                "name": str(design_name),
                "variant": report_variant,
                "covered_percent": covered_pct,
                "uncovered": uncovered,
                "uncovered_by_file": uncovered_by_file,
                "files": per_file,
                "bins": dat_summary,
            }

    spec = _prepare_spec(project)
    tb_raw = _proj_get(project, "testbench")
    tb_list = (
        [tb_raw] if isinstance(tb_raw, (str, Path))
        else list(tb_raw) if tb_raw else []
    )
    tb_keys = {str(x).replace("\\", "/") for x in tb_list}

    design_name = (
        name
        or _proj_get(project, "name")
        or _proj_get(project, "design")
        or (Path(project).name if isinstance(project, (str, Path)) else None)
        or spec.get("top")
        or "project"
    )

    verilator_bin = _resolve_tool_cmd("verilator")
    cov_bin = _resolve_tool_cmd("verilator_coverage")

    with tempfile.TemporaryDirectory(prefix="veripilot_cov_") as tmp:
        work = Path(tmp)
        obj_dir = work / "obj_dir"
        annotate_dir = work / "annotated"
        annotate_dir.mkdir(parents=True, exist_ok=True)

        if spec["mode"] == "staged":
            files = spec["files"]
            for key, text in files.items():
                dest = work / key
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8", newline="\n")
            build_cwd = work
            design_source_map = {
                s: work / s
                for s in spec["sources"]
                if s not in tb_keys and (tb_keys or not _is_testbench_path(s))
            }
        else:
            build_cwd = spec["cwd"]
            design_source_map = {}
            for s in spec["sources"]:
                sp = Path(s)
                try:
                    rel = sp.resolve().relative_to(build_cwd.resolve()).as_posix()
                except (ValueError, OSError):
                    rel = sp.as_posix()
                if rel not in tb_keys and str(sp) not in tb_keys and (tb_keys or not _is_testbench_path(rel)):
                    design_source_map[rel] = sp

        if not design_source_map:
            design_source_map = {
                (s if spec["mode"] == "staged" else Path(s).as_posix()): (work / s if spec["mode"] == "staged" else Path(s))
                for s in spec["sources"]
            }

        coverage_dat = build_cwd / "coverage.dat"
        if spec["mode"] == "disk" and coverage_dat.exists():
            coverage_dat.unlink()

        cmd = verilator_bin + [
            "--binary",
            "--timing",
            "--coverage",
            "-Wno-fatal",
            "-CFLAGS",
            "-std=gnu++17",
        ]
        for inc in spec["include_dirs"]:
            cmd.append(f"-I{inc}")
        cmd.extend(_define_flags(spec["defines"]))
        if spec["top"]:
            cmd.extend(["--top-module", spec["top"]])
        cmd.extend(["--Mdir", str(obj_dir)])
        cmd.extend(spec["sources"])

        try:
            res_build = subprocess.run(cmd, cwd=build_cwd, capture_output=True, text=True, timeout=timeout)
            if res_build.returncode != 0:
                err_msg = res_build.stderr.strip() or res_build.stdout.strip()
                raise RuntimeError(f"Verilator build failed for {design_name} (code {res_build.returncode}):\n{err_msg}")

            exe_path = obj_dir / _exe_name(spec["top"], spec["sources"])
            if not exe_path.exists() and os.name == "nt":
                exe_path = exe_path.with_suffix(".exe")
            sim_cmd = [str(exe_path)]
            if seed is not None:
                sim_cmd.extend([f"+verilator+seed+{seed}", "+verilator+rand+reset+2"])
            res_sim = subprocess.run(sim_cmd, cwd=build_cwd, capture_output=True, text=True, timeout=timeout)
            if res_sim.returncode != 0:
                err_msg = res_sim.stderr.strip() or res_sim.stdout.strip()
                raise RuntimeError(f"Simulation execution failed for {design_name} (code {res_sim.returncode}):\n{err_msg}")

            cov_cmd = cov_bin + [
                "--annotate",
                str(annotate_dir),
                "--annotate-all",
                "--annotate-min",
                "1",
                str(coverage_dat),
            ]
            res_cov = subprocess.run(cov_cmd, cwd=build_cwd, capture_output=True, text=True, timeout=timeout)
            if res_cov.returncode != 0:
                err_msg = res_cov.stderr.strip() or res_cov.stdout.strip()
                raise RuntimeError(f"verilator_coverage failed for {design_name} (code {res_cov.returncode}):\n{err_msg}")

            covered_pct, uncovered, per_file = parse_multi_file_coverage(
                annotate_dir,
                design_source_map,
                repo_root=None if spec["mode"] == "staged" else build_cwd,
            )
            dat_summary = parse_coverage_dat(
                coverage_dat,
                design_source_map,
                repo_root=build_cwd if spec["mode"] == "disk" else work,
            )
            uncovered_by_file = {k: list(v.get("uncovered", [])) for k, v in per_file.items()}
            return {
                "name": str(design_name),
                "variant": report_variant,
                "covered_percent": covered_pct,
                "uncovered": uncovered,
                "uncovered_by_file": uncovered_by_file,
                "files": per_file,
                "bins": dat_summary,
            }
        finally:
            if spec["mode"] == "disk" and coverage_dat.exists():
                coverage_dat.unlink()


def update_results_json(coverage_summary: dict[str, Any], results_path: Path) -> None:
    """Update or create results/results.json with the coverage section according to results_schema.md.
    
    Adheres to the writers' rules:
    - Writes only its own section ('coverage') and leaves other sections untouched.
    - If the file exists but is corrupt / not valid JSON / not a dict, raises RuntimeError.
    - Generates UTC ISO 8601 timestamp ending in 'Z'.
    - Formats coverage designs as flat list with 'design', 'line_percent', and 'toggle_percent'.
    """
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if results_path.exists():
        try:
            with open(results_path, "r", encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as e:
            raise RuntimeError(f"Cannot update corrupt {results_path}: {e}")
        if not isinstance(doc, dict):
            raise RuntimeError(f"Cannot update corrupt {results_path}: expected JSON object at top level")
    else:
        doc = {}

    if "schema_version" not in doc:
        doc["schema_version"] = 1

    if "run" not in doc:
        doc["run"] = {
            "id": f"{now_iso}-local",
            "started_at": now_iso,
            "verilator_version": "5.034"
        }

    designs_list = []
    for d_name, rep in sorted(coverage_summary.items()):
        designs_list.append({
            "design": d_name,
            "line_percent": rep.get("covered_percent", 0.0),
            "toggle_percent": None
        })

    doc["coverage"] = {
        "generated_at": now_iso,
        "designs": designs_list
    }

    results_path.parent.mkdir(parents=True, exist_ok=True)
    with open(results_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(description="VeriPilot Coverage Advisor")
    parser.add_argument("designs", nargs="*", default=["fifo", "spi", "timer"], help="Design names or project/veripilot.toml paths")
    parser.add_argument("--out-dir", default="coverage_advisor/reports", help="Output directory for JSON reports")
    parser.add_argument("--results-json", default="results/results.json", help="Path to unified results.json")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    out_dir = root / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = {}
    had_error = False
    for d in args.designs:
        print(f"[*] Running coverage analysis on {d}...")
        try:
            cand = Path(d)
            if cand.exists():
                report = run_project_coverage(cand)
            else:
                report = run_design_coverage(d, root)
            report_name = report.get("name", d)
            summary[report_name] = report
            out_file = out_dir / f"{report_name}_coverage.json"
            with open(out_file, "w", encoding="utf-8", newline="\n") as f:
                json.dump(report, f, indent=2)
            print(f"[+] {report_name}: {report['covered_percent']}% covered ({len(report['uncovered'])} uncovered points) -> {out_file}")
        except Exception as e:
            had_error = True
            print(f"[-] Error evaluating {d}: {e}")

    # Emit to unified results.json if we gathered coverage for at least one design
    if summary:
        results_file = root / args.results_json
        try:
            update_results_json(summary, results_file)
            print(f"[+] Updated coverage section in {results_file}")
        except RuntimeError as e:
            print(f"[-] Error writing {results_file}: {e}")
            return 2

    return 1 if had_error else 0


if __name__ == "__main__":
    sys.exit(main())

