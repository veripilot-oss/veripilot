"""Pick which project files go into the prompt, and trim them to a budget.

The warning's file always goes first. Then come files it depends on (modules
it instantiates, `include files, imported packages), then files that depend
on it, then the rest. A file that does not fit is cut to its module header
(the ports), or left out. The patch applier still sees the full files, so
trimming only limits what the model reads.

Token count is estimated as characters / 4. Standard library only.
"""

from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional, Tuple

DEFAULT_BUDGET_TOKENS = 6000
WINDOW = 60  # lines either side of the warning when its file is too big
HEADER_MAX_LINES = 40

_KEYWORDS = {
    "module", "if", "else", "for", "while", "case", "casex", "casez", "begin", "end", "always",
    "assign", "initial", "function", "task", "generate", "genvar", "wire", "reg", "logic",
    "input", "output", "inout", "parameter", "localparam", "return", "default", "posedge",
    "negedge", "and", "or", "not", "nand", "nor", "xor", "xnor", "buf", "integer", "assert",
}
_MODULE = re.compile(r"^\s*(?:module|interface|package)\s+(\w+)", re.M)
_INSTANCE = re.compile(r"^\s*(\w+)\s*(?:#\s*\([^;]*?\)\s*)?\w+\s*\(", re.M)
_INCLUDE = re.compile(r'`include\s+"([^"]+)"')
_IMPORT = re.compile(r"\b(\w+)::")


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _numbered(lines: List[str], first: int, last: int) -> str:
    width = len(str(len(lines))) if lines else 1
    return "\n".join(f"{i:>{width}}| {lines[i - 1]}" for i in range(first, last + 1))


def defined(text: str) -> List[str]:
    return _MODULE.findall(text)


def uses(text: str) -> set:
    """Names of modules, packages and include files this text refers to."""
    names = {m for m in _INSTANCE.findall(text) if m not in _KEYWORDS}
    names |= set(_IMPORT.findall(text))
    names |= {i.replace("\\", "/").split("/")[-1] for i in _INCLUDE.findall(text)}
    return names


def order_files(warning_file: str, files: Mapping[str, str]) -> List[str]:
    """Warning file, then its dependencies, then its dependents, then the rest."""
    defs = {p: set(defined(t)) | {p.replace("\\", "/").split("/")[-1]} for p, t in files.items()}
    deps = {p: uses(t) for p, t in files.items()}
    mine = deps[warning_file]
    mydefs = defs[warning_file]
    first = [p for p in files if p != warning_file and defs[p] & mine]
    second = [p for p in files if p != warning_file and p not in first and deps[p] & mydefs]
    rest = [p for p in files if p != warning_file and p not in first and p not in second]
    return [warning_file] + first + second + rest


def _header(text: str) -> Tuple[int, int]:
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines, 1) if re.match(r"\s*(module|interface|package)\b", l)), 1)
    end = start
    for i in range(start, min(len(lines), start + HEADER_MAX_LINES - 1) + 1):
        end = i
        if ");" in lines[i - 1] or lines[i - 1].strip().startswith("endpackage"):
            break
    return start, end


def build_context(warning_file: str, line: int, files: Mapping[str, str],
                  budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> Dict[str, str]:
    """Return {path: numbered text} for the files that fit in the budget."""
    if warning_file not in files:
        raise ValueError(f"warning file {warning_file!r} is not among the project files")
    out: Dict[str, str] = {}
    left = budget_tokens
    for path in order_files(warning_file, files):
        text = files[path]
        lines = text.splitlines()
        whole = _numbered(lines, 1, len(lines)) if lines else ""
        if estimate_tokens(whole) <= left:
            out[path] = whole
            left -= estimate_tokens(whole)
            continue
        if path == warning_file:
            lo, hi = max(1, line - WINDOW), min(len(lines), line + WINDOW)
            cut = _numbered(lines, lo, hi)
            note = f"(showing lines {lo}-{hi} of {len(lines)})\n"
            out[path] = note + cut
            left -= estimate_tokens(note + cut)
            continue
        first, last = _header(text)
        head = f"(only the module header, lines {first}-{last} of {len(lines)})\n" + _numbered(lines, first, last)
        if estimate_tokens(head) <= left:
            out[path] = head
            left -= estimate_tokens(head)
    return out
