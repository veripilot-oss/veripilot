"""Parse and apply an LLM-written unified diff, with validation.

apply_patch() never writes to disk. It returns the new text of every file
the diff changes, or an error. The caller (the safe-fix loop) writes the
files to a scratch copy, then re-lints and re-runs the testbench.

A diff is rejected if it names a file outside the allowed set, creates or
deletes a file, has a hunk whose context does not match the file, changes
nothing, or is larger than the limits. Line numbers in hunk headers are
only hints: models often get them wrong, so a hunk is located by matching
its context, nearest to the stated line. Wrong indentation is tolerated when the
lines match uniquely otherwise; the replacement is re-indented to the file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

MAX_HUNKS = 20
MAX_CHANGED_LINES = 60

_FENCE = re.compile(r"```[A-Za-z]*\n(.*?)```", re.S)
_HUNK = re.compile(r"^@@(?: -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@)?")


class PatchError(ValueError):
    pass


@dataclass
class Hunk:
    start: Optional[int]  # 1-based line in the old file (a hint); None if the header had no numbers
    old: List[str] = field(default_factory=list)
    new: List[str] = field(default_factory=list)
    removed: int = 0
    added: int = 0


@dataclass
class FilePatch:
    path: str
    hunks: List[Hunk] = field(default_factory=list)


@dataclass
class PatchResult:
    ok: bool
    files: Dict[str, str] = field(default_factory=dict)  # changed files, new text
    error: str = ""
    changed_lines: int = 0


def extract_diff(reply: Optional[str]) -> Optional[str]:
    """Pull the diff out of a model reply; None for empty or NOFIX."""
    if not reply or not reply.strip():
        return None
    text = reply.strip()
    if text.upper().startswith("NOFIX") and "@@" not in text:
        return None
    m = _FENCE.search(text)
    if m:
        text = m.group(1)
    if "@@" not in text:
        return None
    return text.strip("\n") + "\n"


def _clean_path(raw: str) -> str:
    raw = raw.strip().split("\t")[0].strip()
    if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
    for prefix in ("a/", "b/"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
    return raw.replace("\\", "/")


def parse_diff(diff: str) -> List[FilePatch]:
    patches: List[FilePatch] = []
    cur: Optional[FilePatch] = None
    hunk: Optional[Hunk] = None
    pending_old: Optional[str] = None
    lines = diff.splitlines()
    for i, line in enumerate(lines):
        # inside a hunk, "--- x" is the removal of a "-- x" line unless a "+++ " header follows
        if line.startswith("--- ") and (hunk is None or lines[i + 1:i + 2][:1] and lines[i + 1].startswith("+++ ")):
            pending_old = line[4:]
            hunk = None
            continue
        if line.startswith("+++ ") and pending_old is not None:
            new_raw, old_raw = line[4:], pending_old
            pending_old = None
            if "/dev/null" in (new_raw, old_raw):
                raise PatchError("creating or deleting files is not allowed")
            old_p, new_p = _clean_path(old_raw), _clean_path(new_raw)
            if old_p != new_p:
                raise PatchError(f"renames are not allowed ({old_p} -> {new_p})")
            cur = FilePatch(new_p)
            patches.append(cur)
            hunk = None
            continue
        m = _HUNK.match(line)
        if m:
            if cur is None:
                raise PatchError("hunk before any file header")
            hunk = Hunk(int(m.group(1)) if m.group(1) else None)
            cur.hunks.append(hunk)
            continue
        if hunk is None:
            continue  # prose or "diff --git" / "index" lines before a hunk
        if line.startswith("\\") or line.startswith("*** "):
            continue  # "\ No newline at end of file" and stray model footers
        tag, body = (line[:1], line[1:]) if line else (" ", "")
        if tag == " ":
            hunk.old.append(body)
            hunk.new.append(body)
        elif tag == "-":
            hunk.old.append(body)
            hunk.removed += 1
        elif tag == "+":
            hunk.new.append(body)
            hunk.added += 1
        else:
            raise PatchError(f"unexpected line in hunk: {line[:40]!r}")
    if not patches:
        raise PatchError("no file headers found")
    return patches


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _locate(lines: List[str], old: List[str], hint: Optional[int], floor: int) -> Tuple[int, int]:
    """Return (index, indent_shift): where `old` matches `lines`, nearest the hint.

    First an exact match (trailing blanks ignored). If there is none, a match that
    ignores leading whitespace, accepted only when it is unique: models often copy
    the right lines with the wrong indentation. indent_shift is then how many spaces
    the file's indentation differs from the diff's (0 for an exact match), so the
    caller can re-indent the replacement. Tabs are never matched loosely.
    """
    n = len(old)
    for loose in (False, True):
        norm = [s.strip() if loose else s.rstrip() for s in old]
        found = []
        for i in range(floor, len(lines) - n + 1):
            if [s.strip() if loose else s.rstrip() for s in lines[i:i + n]] == norm:
                found.append(i)
        if not found:
            continue
        if loose:
            if len(found) > 1 or any("\t" in s[:len(s) - len(s.lstrip())] for s in lines[found[0]:found[0] + n]):
                break
            i = found[0]
            first = next((k for k, s in enumerate(old) if s.strip()), 0)
            return i, _indent(lines[i + first]) - _indent(old[first])
        best, best_dist, tie = -1, None, False
        for i in found:
            dist = abs(i - (hint - 1)) if hint else 0
            if best_dist is None or dist < best_dist:
                best, best_dist, tie = i, dist, False
            elif dist == best_dist:
                tie = True
        if tie:
            raise PatchError("hunk context is ambiguous")
        return best, 0
    raise PatchError("hunk context does not match the file")


def _shift(line: str, by: int) -> str:
    if not by or not line.strip():
        return line
    if by > 0:
        return " " * by + line
    return " " * max(0, _indent(line) + by) + line.lstrip(" ")


def _apply(diff: str, files: Dict[str, str], allowed: Iterable[str],
           hint_line: Optional[int] = None) -> PatchResult:
    """Validate and apply diff. files: {path: text}; allowed: paths it may change.

    hint_line is used to place a hunk whose header has no line numbers (models often
    write a bare "@@"); without it such a hunk must match exactly one place.
    """
    allowed_set = set(allowed)
    try:
        patches = parse_diff(diff)
        if sum(len(p.hunks) for p in patches) > MAX_HUNKS:
            raise PatchError("too many hunks")
        out: Dict[str, str] = {}
        changed = 0
        seen = set()
        for fp in patches:
            if fp.path in seen:
                raise PatchError(f"file listed twice: {fp.path}")
            seen.add(fp.path)
            if fp.path not in allowed_set or fp.path not in files:
                raise PatchError(f"file not allowed: {fp.path}")
            if not fp.hunks:
                raise PatchError(f"no hunks for {fp.path}")
            text = files[fp.path]
            eol = "\r\n" if "\r\n" in text else "\n"
            trailing = text.endswith(("\n", "\r\n"))
            lines = text.splitlines()
            floor = 0
            for h in fp.hunks:
                if not h.old:
                    raise PatchError("a hunk with no context or removed lines cannot be placed")
                i, shift = _locate(lines, h.old, h.start or hint_line, floor)
                h.new = [_shift(x, shift) for x in h.new]
                lines[i:i + len(h.old)] = h.new
                floor = i + len(h.new)
                changed += h.removed + h.added
            new_text = eol.join(lines) + (eol if trailing else "")
            if new_text != text:
                out[fp.path] = new_text
        if not out:
            raise PatchError("the diff changes nothing")
        if changed > MAX_CHANGED_LINES:
            raise PatchError("diff is too large")
        return PatchResult(True, out, "", changed)
    except PatchError as exc:
        return PatchResult(False, {}, str(exc))


# The prompt shows files with a "12| " line-number prefix. Models sometimes copy it into the
# diff, so every context and changed line then starts with "12| " and nothing matches.
_NUMBERED = re.compile(r"^([ +-]) *\d+\|(?: |$)")


def strip_line_numbers(diff: str) -> Optional[str]:
    """Remove copied "12| " prefixes from diff body lines. None if the diff is not numbered."""
    body = [l for l in diff.splitlines()
            if l[:1] in (" ", "+", "-") and not l.startswith(("--- ", "+++ ")) and l.strip(" +-")]
    hits = sum(1 for l in body if _NUMBERED.match(l))
    if hits < 2 or hits < 0.8 * len(body):
        return None
    out = [_NUMBERED.sub(lambda m: m.group(1), l) if not l.startswith(("--- ", "+++ ")) else l
           for l in diff.splitlines()]
    return "\n".join(out) + "\n"


def apply_patch(diff: str, files: Dict[str, str], allowed: Iterable[str],
                hint_line: Optional[int] = None) -> PatchResult:
    """Apply diff (see _apply). If it fails and the diff carries copied line numbers,
    strip them and try once more; the original error is returned if that fails too."""
    res = _apply(diff, files, allowed, hint_line)
    if res.ok:
        return res
    cleaned = strip_line_numbers(diff)
    if cleaned is not None:
        again = _apply(cleaned, files, allowed, hint_line)
        if again.ok:
            return again
    return res
