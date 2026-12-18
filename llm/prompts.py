"""Prompt builder for LLM autofix. Templates live in llm/prompts/*.txt.

The project is a list of files, so one file and many files use the same
path. The file that holds the warning is listed first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional, Tuple

_DIR = Path(__file__).resolve().parent / "prompts"


def _template(name: str) -> str:
    return (_DIR / name).read_text(encoding="utf-8")


def number_lines(text: str) -> str:
    lines = text.splitlines()
    width = len(str(len(lines))) if lines else 1
    return "\n".join(f"{i:>{width}}| {line}" for i, line in enumerate(lines, 1))


def build_fix_prompt(warning: Mapping, files: Mapping[str, str],
                     rendered: Optional[Mapping[str, str]] = None) -> Tuple[str, str]:
    """Return (system, user) text for one warning.

    warning: needs rule, file, line; message and other_lines (more lines with the
             same warning in this file) are optional.
    files:   {repo-relative path: text}. The warning's file must be included.
    rendered: optional {path: already numbered text} that replaces the full
             numbered file (used by llm.context to fit a token budget).
    """
    wfile = warning["file"]
    if wfile not in files:
        raise ValueError(f"warning file {wfile!r} is not among the project files")
    order = [wfile] + [p for p in files if p != wfile]
    blocks = [f"=== FILE: {p} ===\n{(rendered or {}).get(p) or number_lines(files[p])}\n=== END FILE ===" for p in order]
    user = _template("autofix_user.txt").format(
        rule=warning["rule"],
        file=wfile,
        line=warning["line"],
        message=warning.get("message") or "(none)",
        others=", ".join(str(n) for n in warning.get("other_lines", [])) or "none",
        files="\n\n".join(blocks),
    )
    return _template("autofix_system.txt").strip(), user
