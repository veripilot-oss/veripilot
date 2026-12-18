"""Regression runner: compile and run single- or multi-file RTL projects with Verilator.

Supports:
- Example benchmarks: ``python -m regress.runner fifo --seeds 1 2 3`` or ``--seed 1``
- Single-seed verdict API for safe-fix loops: ``test_fn(files, ...)`` and ``run_one_seed(...)``
  returning ``"PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"``
- Sarang's ``Project`` contract (``files``, ``top``, ``include_dirs``, ``defines``, ``testbench``)
- Content-addressed build caching and parallel multi-seed execution
- Unified ``results/results.json`` updates matching ``docs/results_schema.md``
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import heapq
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

REQUIRED_VERILATOR = "5.034"
REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_SUFFIXES = (".v", ".sv")
HEADER_SUFFIXES = (".vh", ".svh")
SKIP_DIRS = {"obj_dir", ".git", "__pycache__", "annotated"}
DEFAULT_CACHE_DIR = Path(tempfile.gettempdir()) / "veripilot_sim_cache"
MAX_CACHE_ENTRIES = 64

_PKG_DECL_RE = re.compile(r"^\s*package\s+([A-Za-z_]\w*)\s*;", re.M)
_PKG_IMPORT_RE = re.compile(r"\bimport\s+([A-Za-z_]\w*)\s*::")
_TB_NAME_RE = re.compile(r"^(?:tb_.*|.*_tb)$", re.I)

_BUILD_LOCKS_GUARD = threading.Lock()
_BUILD_LOCKS: dict[str, threading.Lock] = {}
_LAST_BUILD_STATE = threading.local()


def get_last_build_error() -> str:
    """Return compiler output from the most recent failed Verilator build on this thread."""
    return getattr(_LAST_BUILD_STATE, "error", "")


def _set_last_build_error(msg: str) -> None:
    _LAST_BUILD_STATE.error = msg


def _get_build_lock(key: str) -> threading.Lock:
    with _BUILD_LOCKS_GUARD:
        lock = _BUILD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BUILD_LOCKS[key] = lock
        return lock


def _tool_cmd(name: str) -> list[str]:
    """Resolve a Verilator tool. On native Windows the scripts are Perl files."""
    if name == "verilator":
        try:
            from lint.linter import _get_verilator_base_cmd
            return list(_get_verilator_base_cmd())
        except ImportError:
            pass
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
    out = subprocess.run(_tool_cmd("verilator") + ["--version"],
                         capture_output=True, text=True, check=True).stdout
    m = re.search(r"Verilator\s+([\d.]+)", out)
    if not m:
        raise RuntimeError(f"cannot parse Verilator version from: {out!r}")
    return m.group(1)


def _check_key(key: str) -> str:
    """Validate that key is a clean repo-relative forward-slash path."""
    p = PurePosixPath(key)
    if "\\" in key or p.is_absolute() or ".." in p.parts or not key or key != p.as_posix():
        raise ValueError(f"file key must be a relative forward-slash path: {key!r}")
    return key


def _proj_get(project: Any, key: str, default: Any = None) -> Any:
    if isinstance(project, Mapping):
        return project.get(key, default)
    return getattr(project, key, default)


def _is_project_obj(obj: Any) -> bool:
    if isinstance(obj, Mapping):
        if "files" in obj:
            return True
        if "root" in obj and isinstance(obj["root"], (str, Path)):
            return not str(obj["root"]).endswith(SOURCE_SUFFIXES)
        return False
    return any(hasattr(obj, attr) for attr in ("files", "top", "testbench_top", "include_dirs", "defines", "testbench"))


def _normalize_defines(defines: Mapping[str, Any] | Sequence[str] | None) -> list[tuple[str, str | None]]:
    """Return sorted (NAME, VALUE_OR_NONE) tuples from dict or sequence defines."""
    if not defines:
        return []
    items: dict[str, str | None] = {}
    if isinstance(defines, Mapping):
        for k, v in defines.items():
            if v is False:
                continue
            items[str(k)] = None if (v is None or v is True) else str(v)
    else:
        for entry in defines:
            s = str(entry).strip()
            if s.startswith("-D"):
                s = s[2:]
            elif s.startswith("+define+"):
                s = s[len("+define+"):]
            if "=" in s:
                k, v = s.split("=", 1)
                items[k] = v
            elif s:
                items[s] = None
    return sorted(items.items())


def _define_flags(defines: Mapping[str, Any] | Sequence[str] | None) -> list[str]:
    flags = []
    for name, value in _normalize_defines(defines):
        flags.append(f"+define+{name}" if value is None else f"+define+{name}={value}")
    return flags


def _is_testbench_path(path_str: str) -> bool:
    return bool(_TB_NAME_RE.match(PurePosixPath(path_str).stem))


def _strip_comments(text: str) -> str:
    text = re.sub(r"//[^\n]*", "", text)
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def order_sources(
    paths: Sequence[str],
    contents: Mapping[str, str] | None = None,
    testbench_paths: Sequence[str] = (),
) -> list[str]:
    """Order Verilog/SystemVerilog files: packages (topological) -> design -> testbench."""
    tb_set = set(testbench_paths)
    seen: set[str] = set()
    unique: list[str] = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            unique.append(p)

    design_candidates = [p for p in unique if p not in tb_set]
    tb_candidates = [p for p in unique if p in tb_set]

    pkg_defs: dict[str, str] = {}
    pkg_files: set[str] = set()
    clean_texts: dict[str, str] = {}
    for p in design_candidates:
        txt = (contents or {}).get(p, "")
        clean = _strip_comments(txt)
        clean_texts[p] = clean
        decls = _PKG_DECL_RE.findall(clean)
        if decls:
            pkg_files.add(p)
            for pkg_name in decls:
                pkg_defs[pkg_name] = p
        elif PurePosixPath(p).stem.lower().endswith("_pkg") or PurePosixPath(p).name.lower() == "pkg.sv":
            pkg_files.add(p)

    pkg_list = sorted(pkg_files)
    non_pkg_design = [p for p in design_candidates if p not in pkg_files]
    if not tb_candidates:
        non_pkg_rtls = [p for p in non_pkg_design if not _is_testbench_path(p)]
        inferred_tbs = [p for p in non_pkg_design if _is_testbench_path(p)]
    else:
        non_pkg_rtls = non_pkg_design
        inferred_tbs = tb_candidates

    # Topological sort among package files (tie-break alphabetically)
    if len(pkg_list) > 1:
        deps: dict[str, set[str]] = {p: set() for p in pkg_list}
        rdeps: dict[str, list[str]] = {p: [] for p in pkg_list}
        for p in pkg_list:
            for imp in _PKG_IMPORT_RE.findall(clean_texts[p]):
                provider = pkg_defs.get(imp)
                if provider and provider != p and provider not in deps[p]:
                    deps[p].add(provider)
                    rdeps[provider].append(p)
        indegree = {p: len(deps[p]) for p in pkg_list}
        heap = [p for p, deg in indegree.items() if deg == 0]
        heapq.heapify(heap)
        ordered_pkgs: list[str] = []
        while heap:
            cur = heapq.heappop(heap)
            ordered_pkgs.append(cur)
            for nxt in sorted(rdeps[cur]):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    heapq.heappush(heap, nxt)
        for p in pkg_list:
            if p not in ordered_pkgs:
                ordered_pkgs.append(p)
    else:
        ordered_pkgs = pkg_list

    return ordered_pkgs + non_pkg_rtls + inferred_tbs


def _exe_name(top: str | None, ordered_sources: Sequence[str]) -> str:
    mod = top or (PurePosixPath(ordered_sources[-1]).stem if ordered_sources else "top")
    return f"V{mod}.exe" if os.name == "nt" else f"V{mod}"


def _find_built_exe(mdir: Path, top: str | None, ordered_sources: Sequence[str]) -> Path:
    expected = mdir / _exe_name(top, ordered_sources)
    if expected.exists():
        return expected
    if os.name == "nt":
        candidates = sorted(mdir.glob("V*.exe"))
    else:
        candidates = sorted(p for p in mdir.glob("V*") if p.is_file() and os.access(p, os.X_OK))
    return candidates[0] if candidates else expected


def _compute_build_hash(
    verilator_cmd: Sequence[str],
    ordered_sources: Sequence[str],
    include_dirs: Sequence[str],
    defines: Sequence[tuple[str, str | None]],
    top: str | None,
    file_hashes: Mapping[str, str],
) -> str:
    h = hashlib.sha256()
    payload = {
        "cmd": list(verilator_cmd),
        "sources": list(ordered_sources),
        "include_dirs": list(include_dirs),
        "defines": list(defines),
        "top": top,
        "files": sorted(file_hashes.items()),
    }
    h.update(json.dumps(payload, sort_keys=True).encode("utf-8"))
    return h.hexdigest()


def _prune_cache(cache_dir: Path, max_entries: int = MAX_CACHE_ENTRIES) -> None:
    try:
        entries = [p for p in cache_dir.iterdir() if p.is_dir()]
        if len(entries) <= max_entries:
            return
        entries.sort(key=lambda p: p.stat().st_mtime)
        for old in entries[: len(entries) - max_entries]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


def clear_build_cache(cache_dir: Path | None = None) -> None:
    """Remove cached compiled Verilator binaries."""
    target = cache_dir or DEFAULT_CACHE_DIR
    shutil.rmtree(target, ignore_errors=True)


def _compile_or_fetch_exe(
    *,
    ordered_sources: list[str],
    include_dirs: list[str],
    defines: Mapping[str, Any] | Sequence[str] | None,
    top: str | None,
    build_cwd: Path,
    file_hashes: Mapping[str, str],
    use_cache: bool,
    cache_dir: Path,
    extra_verilator_flags: Sequence[str] = (),
) -> tuple[Path | None, Path | None]:
    """Return (exe_path, mdir_to_clean). Returns (None, None) on compile failure.

    When caching is enabled and a real binary is produced, the single executable is
    stored in cache_dir and obj_dir is always cleaned up before returning.
    """
    verilator_cmd = _tool_cmd("verilator")
    norm_defines = _normalize_defines(defines)
    cache_key = _compute_build_hash(
        verilator_cmd,
        ordered_sources,
        include_dirs,
        norm_defines,
        top,
        file_hashes,
    )
    entry_dir = cache_dir / cache_key

    def _compile() -> tuple[Path | None, Path | None]:
        mdir = Path(tempfile.mkdtemp(prefix="veripilot_obj_"))
        cmd = verilator_cmd + [
            "--binary",
            "--timing",
            "-Wno-fatal",
            "-CFLAGS",
            "-std=gnu++17",
            *extra_verilator_flags,
        ]
        for inc in include_dirs:
            cmd.append(f"-I{inc}")
        safe_defines, file_defines = [], []
        for flag in _define_flags(defines):
            if any(ch in flag for ch in ("'", '"', " ", "\t")):
                file_defines.append(flag)
            else:
                safe_defines.append(flag)
        cmd.extend(safe_defines)
        if file_defines:
            mdir.mkdir(parents=True, exist_ok=True)
            vc_file = mdir / "defines.vc"
            vc_file.write_text("\n".join(file_defines) + "\n", encoding="utf-8", newline="\n")
            cmd.extend(["-f", str(vc_file)])
        if top:
            cmd.extend(["--top-module", top])
        cmd.extend(["--Mdir", str(mdir)])
        cmd.extend(ordered_sources)

        _set_last_build_error("")
        res = subprocess.run(cmd, cwd=build_cwd, capture_output=True, text=True)
        if res.returncode != 0:
            err_text = (res.stderr or "") + ("\n" + res.stdout if res.stdout else "")
            _set_last_build_error(err_text.strip())
            shutil.rmtree(mdir, ignore_errors=True)
            return None, None

        exe = _find_built_exe(mdir, top, ordered_sources)
        if use_cache and exe.is_file():
            entry_dir.mkdir(parents=True, exist_ok=True)
            cached_exe = entry_dir / exe.name
            tmp_exe = entry_dir / f"{exe.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            shutil.copy2(exe, tmp_exe)
            os.replace(tmp_exe, cached_exe)
            shutil.rmtree(mdir, ignore_errors=True)
            _prune_cache(cache_dir)
            return cached_exe, None

        return exe, mdir

    if not use_cache:
        return _compile()

    lock = _get_build_lock(cache_key)
    with lock:
        if entry_dir.is_dir():
            cached = sorted(p for p in entry_dir.iterdir() if p.is_file() and not p.name.endswith(".tmp"))
            if cached:
                _set_last_build_error("")
                try:
                    os.utime(entry_dir, None)
                except OSError:
                    pass
                return cached[0], None
        return _compile()


def _try_load_core_project(path: Path, variant: str = "golden", testbench: str | None = None):
    """Return a core.Project when path is a veripilot.toml, manifest dir, or example dir; else None."""
    try:
        from core.project import MANIFEST_NAME, load_project
    except ImportError:
        return None
    p = Path(path)
    if p.is_file() and p.name == MANIFEST_NAME:
        return load_project(p, variant=variant, testbench=testbench)
    if p.is_dir() and (p / MANIFEST_NAME).is_file():
        return load_project(p, variant=variant, testbench=testbench)
    if p.is_dir() and (p / variant / f"{p.name}.v").is_file():
        return load_project(p, variant=variant, testbench=testbench)
    return None


def _build_flags_from_written(written: Any, mdir: Path, extra_verilator_flags: Sequence[str] = ()) -> list[str]:
    """Convert Written.build_args(mdir) to Verilator flags, putting quoted/spaced defines into a -f .vc file."""
    raw_args = list(written.build_args(mdir))
    n_prefix = 2  # "--binary", "--timing"
    args = raw_args[:n_prefix] + list(extra_verilator_flags)
    file_defines: list[str] = []
    for flag in raw_args[n_prefix:]:
        if str(flag).startswith("+define+") and any(ch in str(flag) for ch in ("'", '"', " ", "\t")):
            file_defines.append(str(flag))
        else:
            args.append(str(flag))
    if file_defines:
        mdir.mkdir(parents=True, exist_ok=True)
        vc_file = mdir / "defines.vc"
        vc_file.write_text("\n".join(file_defines) + "\n", encoding="utf-8", newline="\n")
        args = args[:n_prefix + len(extra_verilator_flags)] + ["-f", str(vc_file)] + args[n_prefix + len(extra_verilator_flags):]
    return args


def _compile_or_fetch_written_exe(
    *,
    proj: Any,
    use_cache: bool,
    cache_dir: Path,
    extra_verilator_flags: Sequence[str] = (),
) -> tuple[Path | None, Path | None, Path, tempfile.TemporaryDirectory | None]:
    """Stage a core.Project via Project.write_to and build via Written.build_args (with build cache)."""
    stage_tmp = tempfile.TemporaryDirectory(prefix="veripilot_stage_")
    work = Path(stage_tmp.name)
    written = proj.write_to(work)
    verilator_cmd = _tool_cmd("verilator")
    file_hashes = {k: hashlib.sha256(txt.encode("utf-8")).hexdigest() for k, txt in proj.files.items()}
    norm_defines = _normalize_defines(written.defines)
    ordered_all = list(written.sources) + list(written.testbench)
    cache_key = _compute_build_hash(
        verilator_cmd,
        ordered_all,
        list(written.include_dirs),
        norm_defines,
        written.testbench_top,
        file_hashes,
    )
    entry_dir = cache_dir / cache_key

    def _compile() -> tuple[Path | None, Path | None]:
        mdir = Path(tempfile.mkdtemp(prefix="veripilot_obj_"))
        cmd = verilator_cmd + _build_flags_from_written(written, mdir, extra_verilator_flags)
        _set_last_build_error("")
        res = subprocess.run(cmd, cwd=written.dir, capture_output=True, text=True)
        if res.returncode != 0:
            err_text = (res.stderr or "") + ("\n" + res.stdout if res.stdout else "")
            _set_last_build_error(err_text.strip())
            shutil.rmtree(mdir, ignore_errors=True)
            return None, None

        expected = written.exe(mdir)
        exe = expected if expected.exists() else _find_built_exe(mdir, written.testbench_top, ordered_all)
        if use_cache and exe.is_file():
            entry_dir.mkdir(parents=True, exist_ok=True)
            cached_exe = entry_dir / exe.name
            tmp_exe = entry_dir / f"{exe.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            shutil.copy2(exe, tmp_exe)
            os.replace(tmp_exe, cached_exe)
            shutil.rmtree(mdir, ignore_errors=True)
            _prune_cache(cache_dir)
            return cached_exe, None

        return exe, mdir

    if not use_cache:
        exe, mdir = _compile()
    else:
        lock = _get_build_lock(cache_key)
        with lock:
            if entry_dir.is_dir():
                cached = sorted(p for p in entry_dir.iterdir() if p.is_file() and not p.name.endswith(".tmp"))
                if cached:
                    _set_last_build_error("")
                    try:
                        os.utime(entry_dir, None)
                    except OSError:
                        pass
                    exe, mdir = cached[0], None
                else:
                    exe, mdir = _compile()
            else:
                exe, mdir = _compile()

    if exe is None:
        stage_tmp.cleanup()
        return None, None, work, None
    return exe, mdir, written.dir, stage_tmp


def _prepare_spec(
    design_files: Any,
    testbench_files: Any = None,
    include_dirs: Sequence[str | Path] = (),
    defines: Mapping[str, Any] | Sequence[str] | None = None,
    top: str | None = None,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Normalize directory, veripilot.toml, file list, dict[str, str], or Project object into build inputs."""
    if isinstance(design_files, (str, Path)):
        loaded = _try_load_core_project(Path(design_files), variant="buggy")
        if loaded is not None:
            design_files = loaded

    if _is_project_obj(design_files):
        proj = design_files
        if (
            callable(getattr(proj, "write_to", None))
            and testbench_files is None
            and not include_dirs
            and defines is None
            and top is None
            and sources is None
        ):
            return {
                "mode": "core_project",
                "project": proj,
                "sources": list(proj.sources) + list(proj.testbench),
                "include_dirs": list(proj.include_dirs),
                "defines": dict(proj.defines),
                "top": proj.testbench_top or proj.top,
            }
        files_val = _proj_get(proj, "files")
        sim_top = _proj_get(proj, "testbench_top")
        if sim_top is None:
            sim_top = _proj_get(proj, "top")
        top = top if top is not None else sim_top
        include_dirs = include_dirs or (_proj_get(proj, "include_dirs") or ())
        defines = defines if defines is not None else _proj_get(proj, "defines")
        testbench_files = testbench_files if testbench_files is not None else _proj_get(proj, "testbench")
        sources = sources if sources is not None else _proj_get(proj, "sources")
        if files_val is not None:
            design_files = files_val
        elif _proj_get(proj, "root") is not None:
            design_files = _proj_get(proj, "root")

    # Handle in-memory dict {"rtl/cnt.v": "<text>", ...}
    if isinstance(design_files, Mapping):
        staged_files: dict[str, str] = {}
        for k, v in design_files.items():
            _check_key(str(k))
            staged_files[str(k)] = v

        tb_keys: list[str] = []
        extra_disk_tbs: list[Path] = []
        tb_items = (
            [testbench_files] if isinstance(testbench_files, (str, Path))
            else list(testbench_files) if testbench_files else []
        )
        for tb in tb_items:
            tb_str = str(tb).replace("\\", "/")
            if tb_str in staged_files:
                tb_keys.append(tb_str)
            else:
                tb_path = Path(tb)
                if tb_path.is_file():
                    extra_disk_tbs.append(tb_path.resolve())
                elif not tb_str.endswith(SOURCE_SUFFIXES) and "/" not in tb_str and top is None:
                    top = tb_str
                else:
                    raise FileNotFoundError(f"Testbench not found in files or on disk: {tb}")

        if sources is not None:
            src_list = []
            for s in sources:
                _check_key(str(s))
                if s not in staged_files:
                    raise ValueError(f"source {s!r} is not in files")
                src_list.append(str(s))
            for tb_k in tb_keys:
                if tb_k not in src_list:
                    src_list.append(tb_k)
        else:
            all_v = sorted(k for k in staged_files if k.endswith(SOURCE_SUFFIXES))
            src_list = order_sources(all_v, staged_files, tb_keys)

        for tb_p in extra_disk_tbs:
            key = tb_p.name
            # Avoid colliding with staged file names
            if key in staged_files and staged_files[key] != tb_p.read_text(encoding="utf-8"):
                key = f"_tb_{key}"
            staged_files[key] = tb_p.read_text(encoding="utf-8")
            src_list.append(key)

        norm_inc = [_check_key(str(d).rstrip("/")) for d in (include_dirs or ())]
        return {
            "mode": "staged",
            "files": staged_files,
            "sources": src_list,
            "include_dirs": norm_inc,
            "defines": defines,
            "top": top,
        }

    # Handle directory path on disk
    if isinstance(design_files, (str, Path)) and Path(design_files).is_dir():
        root_dir = Path(design_files).resolve()
        discovered: list[Path] = []
        header_dirs: set[Path] = set()
        for p in sorted(root_dir.rglob("*")):
            if any(part in SKIP_DIRS for part in p.relative_to(root_dir).parts):
                continue
            if p.is_file() and p.suffix.lower() in SOURCE_SUFFIXES:
                discovered.append(p)
            elif p.is_file() and p.suffix.lower() in HEADER_SUFFIXES:
                header_dirs.add(p.parent)

        tb_items = (
            [testbench_files] if isinstance(testbench_files, (str, Path))
            else list(testbench_files) if testbench_files else []
        )
        tb_resolved: list[Path] = []
        for tb in tb_items:
            p = Path(tb)
            cand = p if p.is_absolute() else (root_dir / p)
            if cand.is_file():
                tb_resolved.append(cand.resolve())
            elif p.is_file():
                tb_resolved.append(p.resolve())
            elif "/" not in str(tb) and not str(tb).endswith(SOURCE_SUFFIXES) and top is None:
                top = str(tb)
            else:
                raise FileNotFoundError(f"Testbench not found: {tb}")

        all_paths = discovered + [p for p in tb_resolved if p not in discovered]
        rel_contents: dict[str, str] = {}
        rel_keys: list[str] = []
        key_to_abs: dict[str, str] = {}
        for p in all_paths:
            try:
                key = p.relative_to(root_dir).as_posix()
            except ValueError:
                key = p.as_posix()
            rel_keys.append(key)
            key_to_abs[key] = str(p)
            rel_contents[key] = p.read_text(encoding="utf-8", errors="replace")

        tb_keys = []
        for p in tb_resolved:
            try:
                tb_keys.append(p.relative_to(root_dir).as_posix())
            except ValueError:
                tb_keys.append(p.as_posix())

        ordered_keys = order_sources(rel_keys, rel_contents, tb_keys)
        resolved_inc = [
            str((Path(d) if Path(d).is_absolute() else (root_dir / d)).resolve())
            for d in (include_dirs or ())
        ]
        if not include_dirs and header_dirs:
            resolved_inc = sorted(str(h.resolve()) for h in header_dirs)

        return {
            "mode": "disk",
            "cwd": root_dir,
            "sources": [key_to_abs[k] for k in ordered_keys],
            "include_dirs": resolved_inc,
            "defines": defines,
            "top": top,
            "file_hashes": {
                key_to_abs[k]: hashlib.sha256(rel_contents[k].encode("utf-8")).hexdigest()
                for k in ordered_keys
            },
            "header_dirs": resolved_inc,
        }

    # Handle explicit file or list/sequence of files
    if isinstance(design_files, (str, Path)):
        raw_design = [Path(design_files)]
    elif isinstance(design_files, Sequence):
        raw_design = [Path(p) for p in design_files]
    else:
        raise TypeError(f"Unsupported project/design input: {type(design_files)!r}")

    tb_items = (
        [testbench_files] if isinstance(testbench_files, (str, Path))
        else list(testbench_files) if testbench_files else []
    )
    design_abs = [p.resolve() for p in raw_design]
    tb_abs: list[Path] = []
    for tb in tb_items:
        p = Path(tb)
        if p.is_file():
            tb_abs.append(p.resolve())
        elif "/" not in str(tb) and not str(tb).endswith(SOURCE_SUFFIXES) and top is None:
            top = str(tb)
        else:
            raise FileNotFoundError(f"Testbench not found: {tb}")

    for f in design_abs + tb_abs:
        if not f.is_file():
            raise FileNotFoundError(f"Source file not found: {f}")

    # Put package files first (topologically) while keeping caller order for other files.
    all_abs: list[Path] = []
    for f in design_abs + tb_abs:
        if f not in all_abs:
            all_abs.append(f)

    rel_contents = {str(f): f.read_text(encoding="utf-8", errors="replace") for f in all_abs}
    ordered_srcs = order_sources(
        [str(f) for f in all_abs],
        rel_contents,
        [str(f) for f in tb_abs],
    )

    resolved_inc = [str(Path(d).resolve()) for d in (include_dirs or ())]
    common_cwd = Path(os.path.commonpath([str(f.parent) for f in all_abs])) if all_abs else REPO_ROOT
    file_hashes = {
        k: hashlib.sha256(rel_contents[k].encode("utf-8")).hexdigest()
        for k in ordered_srcs
    }
    return {
        "mode": "disk",
        "cwd": common_cwd,
        "sources": ordered_srcs,
        "include_dirs": resolved_inc,
        "defines": defines,
        "top": top,
        "file_hashes": file_hashes,
        "header_dirs": resolved_inc,
    }


def _hash_header_dirs(header_dirs: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for d in header_dirs:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.suffix.lower() in HEADER_SUFFIXES + SOURCE_SUFFIXES:
                out[str(f.resolve())] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def _prepare_and_build(
    spec: dict[str, Any],
    *,
    use_cache: bool,
    cache_dir: Path,
    extra_verilator_flags: Sequence[str] = (),
) -> tuple[Path | None, Path | None, Path, tempfile.TemporaryDirectory | None]:
    """Compile or retrieve cached binary. Returns (exe, mdir_to_clean, run_cwd, stage_tmp)."""
    if spec["mode"] == "core_project":
        return _compile_or_fetch_written_exe(
            proj=spec["project"],
            use_cache=use_cache,
            cache_dir=cache_dir,
            extra_verilator_flags=extra_verilator_flags,
        )

    if spec["mode"] == "staged":
        stage_tmp = tempfile.TemporaryDirectory(prefix="veripilot_stage_")
        work = Path(stage_tmp.name)
        files = spec["files"]
        file_hashes: dict[str, str] = {}
        for key, text in files.items():
            dest = work / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
            file_hashes[key] = hashlib.sha256(text.encode("utf-8")).hexdigest()

        exe, mdir = _compile_or_fetch_exe(
            ordered_sources=spec["sources"],
            include_dirs=spec["include_dirs"],
            defines=spec["defines"],
            top=spec["top"],
            build_cwd=work,
            file_hashes=file_hashes,
            use_cache=use_cache,
            cache_dir=cache_dir,
            extra_verilator_flags=extra_verilator_flags,
        )
        if exe is None:
            stage_tmp.cleanup()
            return None, None, work, None
        return exe, mdir, work, stage_tmp

    # disk mode
    all_hashes = dict(spec["file_hashes"])
    all_hashes.update(_hash_header_dirs(spec.get("header_dirs", ())))
    exe, mdir = _compile_or_fetch_exe(
        ordered_sources=spec["sources"],
        include_dirs=spec["include_dirs"],
        defines=spec["defines"],
        top=spec["top"],
        build_cwd=spec["cwd"],
        file_hashes=all_hashes,
        use_cache=use_cache,
        cache_dir=cache_dir,
        extra_verilator_flags=extra_verilator_flags,
    )
    return exe, mdir, spec["cwd"], None


def _execute_verdict(exe: Path, seed: int, cwd: Path, timeout: float) -> str:
    try:
        res = subprocess.run(
            [str(exe), f"+verilator+seed+{seed}", "+verilator+rand+reset+2"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    out = res.stdout + res.stderr
    return "PASS" if classify(res.returncode, out) == "pass" else "FAIL"


def _run_spec_verdict(
    spec: dict[str, Any],
    *,
    seed: int,
    timeout: float,
    use_cache: bool,
    cache_dir: Path | None,
) -> str:
    exe, mdir, run_cwd, stage_tmp = _prepare_and_build(
        spec,
        use_cache=use_cache,
        cache_dir=cache_dir or DEFAULT_CACHE_DIR,
    )
    try:
        if exe is None:
            return "NOT BUILDABLE"
        return _execute_verdict(exe, seed, run_cwd, timeout)
    finally:
        if mdir is not None:
            shutil.rmtree(mdir, ignore_errors=True)
        if stage_tmp is not None:
            stage_tmp.cleanup()


def run_one_seed(
    design_files: str | Path | Sequence[str | Path] | Mapping[str, Any] | Any,
    testbench_files: str | Path | Sequence[str | Path] | None = None,
    *,
    include_dirs: Sequence[str | Path] = (),
    defines: Mapping[str, Any] | Sequence[str] | None = None,
    top: str | None = None,
    seed: int = 1,
    timeout: float = 60,
    use_cache: bool = True,
    cache_dir: Path | None = None,
) -> str:
    """Compile and run one seed on a directory, file list, dict, or Project object.

    Returns strictly one of: "PASS", "FAIL", "TIMEOUT", "NOT BUILDABLE".
    Does not depend on working directory and cleans up all obj_dir build artifacts.
    """
    spec = _prepare_spec(
        design_files,
        testbench_files=testbench_files,
        include_dirs=include_dirs,
        defines=defines,
        top=top,
    )
    return _run_spec_verdict(
        spec,
        seed=seed,
        timeout=timeout,
        use_cache=use_cache,
        cache_dir=cache_dir,
    )


def test_fn(
    files: Mapping[str, str],
    *,
    testbench: str | Path | Sequence[str | Path] | None = None,
    top: str | None = None,
    include_dirs: Sequence[str] = (),
    defines: Mapping[str, Any] | Sequence[str] | None = None,
    sources: Sequence[str] | None = None,
    seed: int = 1,
    timeout: float = 60,
    use_cache: bool = True,
) -> str:
    """Surya's safe-fix loop runner: evaluate in-memory project files for one seed.

    Contract:
      files = {"rtl/cnt.v": "<text>", ...}  # repo-relative forward-slash paths
      test_fn(files) -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"
    """
    spec = _prepare_spec(
        files,
        testbench_files=testbench,
        include_dirs=include_dirs,
        defines=defines,
        top=top,
        sources=sources,
    )
    return _run_spec_verdict(
        spec,
        seed=seed,
        timeout=timeout,
        use_cache=use_cache,
        cache_dir=DEFAULT_CACHE_DIR,
    )


def build(design: str, root: Path, mdir: Path, *, variant: str = "golden") -> Path:
    """Compile a project (example or veripilot.toml manifest) with its testbench via load_project."""
    from core import load_project

    cand = Path(design)
    if cand.exists():
        target = cand
        proj_repo_root = root if (root.resolve() == target.resolve() or root.resolve() in target.resolve().parents) else None
        proj = load_project(target, variant=variant, repo_root=proj_repo_root)
    else:
        ex = root / "examples" / design
        proj = load_project(ex, variant=variant, repo_root=root)

    with tempfile.TemporaryDirectory(prefix="veripilot_build_src_") as stage_dir:
        written = proj.write_to(Path(stage_dir))
        cmd = _tool_cmd("verilator") + _build_flags_from_written(written, mdir)
        res = subprocess.run(cmd, cwd=written.dir, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Verilator build failed for {design}:\n{res.stderr or res.stdout}")
        return written.exe(mdir)


def classify(returncode: int, output: str) -> str:
    """'pass' only on a clean exit, a PASS line and no line starting with FAIL."""
    if (returncode == 0 and re.search(r"^PASS\b", output, re.M)
            and not re.search(r"^\s*FAIL\b", output, re.M)):
        return "pass"
    return "fail"


def run_seed(
    design: str,
    exe: Path,
    seed: int,
    cwd: Path,
    timeout: float = 300,
    test_name: str | None = None,
) -> dict:
    start = time.perf_counter()
    try:
        res = subprocess.run(
            [str(exe), f"+verilator+seed+{seed}", "+verilator+rand+reset+2"],
            cwd=cwd, capture_output=True, text=True, timeout=timeout)
        status = classify(res.returncode, res.stdout + res.stderr)
    except subprocess.TimeoutExpired:
        status = "fail"
    return {
        "design": design,
        "test": test_name or f"tb_{design}",
        "status": status,
        "seed": seed,
        "duration_s": round(time.perf_counter() - start, 3),
    }


def _run_seeds(
    design: str,
    exe: Path,
    seeds: Sequence[int],
    cwd: Path,
    *,
    timeout: float = 300,
    parallel: bool = True,
    max_workers: int | None = None,
    test_name: str | None = None,
) -> list[dict]:
    seed_list = list(seeds)
    if not parallel or len(seed_list) <= 1:
        return [run_seed(design, exe, s, cwd, timeout=timeout, test_name=test_name) for s in seed_list]

    workers = min(len(seed_list), max_workers or os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(run_seed, design, exe, s, cwd, timeout, test_name)
            for s in seed_list
        ]
        return [f.result() for f in futures]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_section(out_path: Path, tests: list[dict], version: str) -> dict:
    """Update only the `regression` section, keeping everything else.

    Rows are merged by (design, test, seed): a new row replaces an old row with
    the same key, other rows stay. So running fifo, then spi, keeps both.
    """
    doc = {}
    if out_path.exists():
        doc = json.loads(out_path.read_text(encoding="utf-8"))
    now = _now()
    doc.setdefault("schema_version", 1)
    doc.setdefault("run", {"id": now.replace(":", "-") + "-local",
                           "started_at": now, "verilator_version": version})
    old = doc.get("regression", {}).get("tests", [])
    merged = {(t["design"], t["test"], t["seed"]): t for t in old}
    merged.update({(t["design"], t["test"], t["seed"]): t for t in tests})
    doc["regression"] = {"generated_at": now, "tests": list(merged.values())}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(out_path)
    return doc


def run(
    design: str,
    seeds: Sequence[int] | None = None,
    out_path: Path | None = None,
    root: Path = REPO_ROOT,
    *,
    seed: int | None = None,
    parallel: bool = True,
    max_workers: int | None = None,
) -> list[dict]:
    """Run regression on an example design for one or more seeds."""
    version = verilator_version()
    if version != REQUIRED_VERILATOR:
        raise RuntimeError(f"Verilator {REQUIRED_VERILATOR} required, found {version}")
    if seed is not None:
        seed_list = [seed]
    elif seeds is not None:
        seed_list = list(seeds)
    else:
        seed_list = [1]

    cand = Path(design)
    if cand.exists():
        design_label = cand.parent.name if cand.name == "veripilot.toml" else cand.name
        run_cwd = cand.parent if cand.is_file() else cand
    else:
        design_label = str(design)
        run_cwd = root / "examples" / design

    with tempfile.TemporaryDirectory(prefix="veripilot_regress_") as tmp:
        exe = build(design, root, Path(tmp) / "obj_dir")
        tests = _run_seeds(
            design_label,
            exe,
            seed_list,
            run_cwd,
            parallel=parallel,
            max_workers=max_workers,
        )
    if out_path is not None:
        write_section(out_path, tests, version)
    return tests


def run_project(
    project: Any,
    seeds: Sequence[int] | None = None,
    out_path: Path | None = None,
    *,
    seed: int | None = None,
    design_name: str | None = None,
    test_name: str | None = None,
    timeout: float = 300,
    parallel: bool = True,
    max_workers: int | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = None,
) -> list[dict]:
    """Run regression on a multi-file Project (or directory) for one or more seeds."""
    version = verilator_version()
    if version != REQUIRED_VERILATOR:
        raise RuntimeError(f"Verilator {REQUIRED_VERILATOR} required, found {version}")

    if seed is not None:
        seed_list = [seed]
    elif seeds is not None:
        seed_list = list(seeds)
    else:
        seed_list = [1]

    spec = _prepare_spec(project)
    top = spec.get("top")
    tb_opt = _proj_get(project, "testbench")
    if design_name is None:
        design_name = (
            _proj_get(project, "name")
            or _proj_get(project, "design")
            or (Path(project).parent.name if isinstance(project, (str, Path)) and Path(project).name == "veripilot.toml" else None)
            or (Path(project).name if isinstance(project, (str, Path)) else None)
            or top
            or "project"
        )
    if test_name is None:
        if _proj_get(project, "testbench_top"):
            test_name = str(_proj_get(project, "testbench_top"))
        elif isinstance(tb_opt, (str, Path)):
            test_name = PurePosixPath(str(tb_opt).replace("\\", "/")).stem
        elif isinstance(tb_opt, Sequence) and not isinstance(tb_opt, (str, bytes)) and len(tb_opt) > 0:
            test_name = PurePosixPath(str(tb_opt[0]).replace("\\", "/")).stem
        else:
            test_name = top or f"tb_{design_name}"

    exe, mdir, run_cwd, stage_tmp = _prepare_and_build(
        spec,
        use_cache=use_cache,
        cache_dir=cache_dir or DEFAULT_CACHE_DIR,
    )
    try:
        if exe is None:
            raise RuntimeError(f"Verilator build failed for project {design_name}")
        tests = _run_seeds(
            str(design_name),
            exe,
            seed_list,
            run_cwd,
            timeout=timeout,
            parallel=parallel,
            max_workers=max_workers,
            test_name=str(test_name),
        )
    finally:
        if mdir is not None:
            shutil.rmtree(mdir, ignore_errors=True)
        if stage_tmp is not None:
            stage_tmp.cleanup()

    if out_path is not None:
        write_section(out_path, tests, version)
    return tests


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("design", nargs="?", default="fifo")
    p.add_argument("--seed", type=int, default=None, help="Run a single random seed")
    p.add_argument("--seeds", type=int, nargs="+", default=[1], help="Run one or more random seeds")
    p.add_argument("--variant", default="golden", choices=["golden", "buggy"], help="Example layout variant")
    p.add_argument("--project-dir", type=Path, default=None, help="Run regression on a multi-file project directory or veripilot.toml")
    p.add_argument("--top", default=None, help="Top module name for --project-dir")
    p.add_argument("--include-dir", action="append", default=[], dest="include_dirs", help="Include directory (-I)")
    p.add_argument("--define", action="append", default=[], dest="defines", help="Preprocessor define (NAME or NAME=VAL)")
    p.add_argument("--testbench", action="append", default=[], dest="testbenches", help="Testbench file(s)")
    p.add_argument("--no-parallel", action="store_true", help="Disable parallel seed execution")
    p.add_argument("--out", type=Path, default=REPO_ROOT / "results" / "results.json")
    args = p.parse_args(argv)
    try:
        if args.project_dir is not None:
            loaded = _try_load_core_project(args.project_dir, variant=args.variant)
            if loaded is not None and not (args.top or args.include_dirs or args.defines or args.testbenches):
                tests = run_project(
                    loaded,
                    seeds=args.seeds,
                    seed=args.seed,
                    out_path=args.out,
                    parallel=not args.no_parallel,
                )
            else:
                proj = {
                    "root": args.project_dir,
                    "name": args.project_dir.parent.name if args.project_dir.name == "veripilot.toml" else args.project_dir.name,
                    "top": args.top,
                    "include_dirs": args.include_dirs,
                    "defines": args.defines,
                    "testbench": args.testbenches or None,
                }
                tests = run_project(
                    proj,
                    seeds=args.seeds,
                    seed=args.seed,
                    out_path=args.out,
                    parallel=not args.no_parallel,
                )
        elif Path(args.design).exists():
            loaded = _try_load_core_project(Path(args.design), variant=args.variant)
            proj_arg: Any = loaded if loaded is not None else Path(args.design)
            tests = run_project(
                proj_arg,
                seeds=args.seeds,
                seed=args.seed,
                out_path=args.out,
                parallel=not args.no_parallel,
            )
        else:
            tests = run(
                args.design,
                seeds=args.seeds,
                seed=args.seed,
                out_path=args.out,
                parallel=not args.no_parallel,
            )
    except (RuntimeError, FileNotFoundError, OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    for t in tests:
        print(f"{t['test']} seed={t['seed']} {t['status']} {t['duration_s']}s")
    print(f"wrote {args.out}")
    return 0 if all(t["status"] == "pass" for t in tests) else 1


if __name__ == "__main__":
    sys.exit(main())
