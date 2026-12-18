"""Turn the kept fixes into something a person can use: a patch file, or (opt in) the files on disk.

The fixer works on in-memory copies and never touches the repo. These helpers take the
original files and the repaired files it returned:

    final, attempts = fixer.fix_all(...)
    export.write_patch(files, final, "results/llm_fixes.patch")   # review it, then `git apply`

`combined_patch` is a plain unified diff (a/<path> and b/<path>), so `git apply` and
`patch -p1` both accept it. `apply_to_dir` writes the repaired files, but only when the
files on disk still match the originals, and only for paths inside the root.
"""

from __future__ import annotations

import difflib
import os
from pathlib import Path, PurePosixPath
from typing import Dict, List, Mapping, Optional


def changed_paths(original: Mapping[str, str], final: Mapping[str, str]) -> List[str]:
    """Paths whose text differs, in a stable order."""
    return sorted(k for k in final if k in original and original[k] != final[k])


def combined_patch(original: Mapping[str, str], final: Mapping[str, str]) -> str:
    """One unified diff covering every changed file. Empty string if nothing changed."""
    out: List[str] = []
    for key in changed_paths(original, final):
        old = original[key].splitlines(keepends=True)
        new = final[key].splitlines(keepends=True)
        # a file without a final newline needs a marker line, or git apply rejects the hunk
        for seq in (old, new):
            if seq and not seq[-1].endswith(("\n", "\r")):
                seq[-1] += "\n\\ No newline at end of file\n"
        out.extend(difflib.unified_diff(old, new, f"a/{key}", f"b/{key}"))
    return "".join(out)


def write_patch(original: Mapping[str, str], final: Mapping[str, str], path) -> Optional[Path]:
    """Write the combined patch to `path`. Returns the path, or None when nothing changed."""
    text = combined_patch(original, final)
    if not text:
        return None
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8", newline="")
    return dest


def _safe_target(root: Path, key: str) -> Path:
    p = PurePosixPath(key)
    if not key or "\\" in key or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"unsafe path: {key!r}")
    target = (root / key).resolve()
    if os.path.commonpath([str(root.resolve()), str(target)]) != str(root.resolve()):
        raise ValueError(f"path escapes the root: {key!r}")
    return target


def apply_to_dir(original: Mapping[str, str], final: Mapping[str, str], root) -> Dict[str, str]:
    """Write the repaired files under `root`. Checks every file before writing any.

    Refuses (ValueError) if any changed file is missing on disk or no longer matches the
    original text, so a fix is never written over someone's newer edits. A write that
    fails part way (disk full, permissions) can still leave earlier files changed. Returns
    {path: "written"} for the files written.
    """
    root = Path(root)
    keys = changed_paths(original, final)
    targets = {}
    for key in keys:
        target = _safe_target(root, key)
        if not target.is_file():
            raise ValueError(f"{key} is not on disk under {root}")
        with open(target, encoding="utf-8", newline="") as fh:
            if fh.read() != original[key]:
                raise ValueError(f"{key} changed on disk since the fix was made; not overwritten")
        targets[key] = target
    for key, target in targets.items():
        with open(target, "w", encoding="utf-8", newline="") as fh:
            fh.write(final[key])
    return {k: "written" for k in keys}
