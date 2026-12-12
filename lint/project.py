"""Lint a whole project in one Verilator run.

A project is a dict:

    {
        "files": {"rtl/top.v": "<text>", "rtl/sub.v": "<text>", "inc/defs.vh": "<text>"},
        "top": "top",                        # optional, passed as --top-module
        "include_dirs": ["inc"],             # optional, repo-relative, passed as -I<dir>
        "defines": {"WIDTH": "8", "SIM": None},  # optional, passed as +define+NAME[=VALUE]
        "sources": ["rtl/top.v", "rtl/sub.v"],   # optional; default: every .v/.sv file
    }

`files` keys are repo-relative paths with forward slashes. The texts are written to a
temporary directory under those same paths and Verilator is run from that directory with
relative paths, so every warning can be mapped back to the key it came from. The files on
disk are never touched.

lint_project(project) -> [{"rule", "file", "line", "severity", "message"}, ...]
lint_fn(files, **project_options) -> [(rule, file, line), ...]   # what the safe-fix loop calls

`file` is always a key of `files`. A diagnostic Verilator reports against a file that is
not in `files` (or with no file at all) gets file None in lint_project and is left out
of lint_fn.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from lint.linter import _get_verilator_base_cmd

SOURCE_SUFFIXES = (".v", ".sv")

# %Warning-WIDTHTRUNC: rtl/top.v:12:5: Operator ASSIGN ...
# %Error: rtl/top.v:3:1: syntax error, unexpected ...
# %Error-BLKANDNBLK: rtl/top.v:9:9: Unsupported ...
DIAG = re.compile(
    r"^%(?P<sev>Warning|Error)(?:-(?P<rule>[A-Z0-9_]+))?:\s*"
    r"(?P<file>(?:[A-Za-z]:)?[^:\n]+):(?P<line>\d+)(?::\d+)?:\s*(?P<msg>.*)$",
    re.M,
)


def _check_key(key: str) -> str:
    """Reject keys that are not plain relative forward-slash paths (they could escape the sandbox)."""
    p = PurePosixPath(key)
    if "\\" in key or p.is_absolute() or ".." in p.parts or not key or key != p.as_posix():
        raise ValueError(f"file key must be a relative forward-slash path: {key!r}")
    return key


def build_command(project: dict) -> list[str]:
    """Verilator arguments (after the executable) for one lint run over the project."""
    files = project["files"]
    for k in files:
        _check_key(k)
    sources = project.get("sources")
    if sources is None:
        sources = sorted(k for k in files if k.endswith(SOURCE_SUFFIXES))
    for s in sources:
        if s not in files:
            raise ValueError(f"source {s!r} is not in files")
    args = ["--lint-only", "-Wall"]
    for d in project.get("include_dirs") or []:
        args.append("-I" + _check_key(d.rstrip("/")))
    defines = project.get("defines") or {}
    if isinstance(defines, (list, tuple)):
        defines = {d: None for d in defines}
    for name, value in defines.items():
        args.append(f"+define+{name}" if value is None else f"+define+{name}={value}")
    if project.get("top"):
        args += ["--top-module", project["top"]]
    return args + list(sources)


def _to_key(raw: str, files: dict, workdir: Path) -> str | None:
    path = raw.strip().replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    if path in files:
        return path
    root = workdir.resolve().as_posix().rstrip("/") + "/"
    try:
        resolved = Path(raw.strip()).resolve().as_posix()
    except OSError:
        return None
    if resolved.lower().startswith(root.lower()):
        rel = resolved[len(root):]
        return rel if rel in files else None
    return None


def parse_output(text: str, files: dict, workdir: Path) -> list[dict]:
    """Turn Verilator output into finding dicts whose `file` is a key of files (or None)."""
    out = []
    for m in DIAG.finditer(text):
        sev = "error" if m.group("sev") == "Error" else "warning"
        out.append({
            "rule": m.group("rule") or ("ERROR" if sev == "error" else "WARNING"),
            "file": _to_key(m.group("file"), files, workdir),
            "line": int(m.group("line")),
            "severity": sev,
            "message": m.group("msg").strip(),
        })
    return out


def lint_project(project: dict, timeout: float = 120) -> list[dict]:
    """Run `verilator --lint-only -Wall` once over every design file of the project."""
    files = project["files"]
    args = build_command(project)
    with tempfile.TemporaryDirectory(prefix="veripilot_lint_") as tmp:
        work = Path(tmp)
        for key, text in files.items():
            dest = work / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
        res = subprocess.run(_get_verilator_base_cmd() + args, cwd=work,
                             capture_output=True, text=True, timeout=timeout)
        return parse_output(res.stderr + "\n" + res.stdout, files, work)


def lint_fn(files: dict, **options) -> list[tuple[str, str, int]]:
    """Plain (rule, file, line) tuples for the safe-fix loop. options: top, include_dirs, defines, sources."""
    return [(f["rule"], f["file"], f["line"])
            for f in lint_project({"files": files, **options}) if f["file"] is not None]
