"""Pull the useful facts out of a failing simulator log, and split a model reply into parts.

Standard library only; nothing here calls a model. parse_failure() reads what the
testbench printed (the first FAIL line, any time, got/expected values and any
file:line the log names). split_reply() turns "Likely cause: ... Where to look: ..."
into a dict, and returns None when the reply is not in that shape.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

MAX_LOCATIONS = 5

_FAIL = re.compile(r"^\s*FAIL\b[:\s-]*(.*)$", re.M | re.I)
_VERILATOR = re.compile(r"^%(?:Error|Warning)[^:\n]*:\s*((?:[A-Za-z]:)?[^\s:]+?\.s?v):(\d+)", re.M)
_LOCATION = re.compile(r"((?:[A-Za-z]:)?[\w./\\-]+\.s?v):(\d+)")
_TIME = re.compile(r"(?:\bat\b|@)\s*(?:time\s*)?(\d+)\s*(fs|ps|ns|us|ms|s)?\b", re.I)
_GOT = re.compile(r"\b(?:got|actual|read)\b\s*[=:]?\s*([0-9a-zA-Z_'.]+)", re.I)
_EXPECTED = re.compile(r"\b(?:expected|exp|wanted?)\b\s*[=:]?\s*([0-9a-zA-Z_'.]+)", re.I)
_TIMEOUT = re.compile(r"\btime-?out\b", re.I)

LABELS = ("Likely cause", "Where to look", "Check next")
_LABEL_LINE = re.compile(r"^\s*(?:[-*]\s*)?\**\s*(" + "|".join(LABELS) + r")\s*\**\s*:\s*\**\s*(.*)$", re.I)


def _clean(value: str) -> str:
    return value.strip().rstrip(".,;:)")


def parse_failure(log_text: Optional[str]) -> Dict[str, object]:
    """Facts from the log: check, time, got, expected, locations, kind.

    kind is "fail" (a FAIL line was printed), "error" (a simulator error with a
    file and line), "timeout", or "no output". Missing facts are None.
    """
    log = log_text or ""
    out: Dict[str, object] = {"kind": "no output", "check": None, "time": None,
                              "got": None, "expected": None, "locations": []}
    if not log.strip():
        return out

    fail = _FAIL.search(log)
    verr = _VERILATOR.search(log)
    if fail:
        out["kind"] = "fail"
        out["check"] = fail.group(1).strip() or None
    elif verr:
        out["kind"] = "error"
        out["check"] = verr.group(0).strip()
    elif _TIMEOUT.search(log):
        out["kind"] = "timeout"
    else:
        out["kind"] = "no failure line"

    source = fail.group(0) if fail else (verr.group(0) if verr else log)
    for key, rx in (("got", _GOT), ("expected", _EXPECTED)):
        m = rx.search(source)
        if m:
            out[key] = _clean(m.group(1))
    t = _TIME.search(log)
    if t:
        out["time"] = t.group(1) + (t.group(2) or "")

    seen: List[Dict[str, object]] = []
    for rx in (_VERILATOR, _LOCATION):
        for m in rx.finditer(log):
            item = {"file": m.group(1).replace("\\", "/"), "line": int(m.group(2))}
            if item not in seen:
                seen.append(item)
    out["locations"] = seen[:MAX_LOCATIONS]
    return out


def summarize(facts: Dict[str, object]) -> str:
    """One short block for the prompt. Only facts that were found are listed."""
    lines = [f"Kind: {facts['kind']}"]
    for key, name in (("check", "First failing check"), ("time", "Simulation time"),
                      ("got", "Got"), ("expected", "Expected")):
        if facts.get(key):
            lines.append(f"{name}: {facts[key]}")
    locs = facts.get("locations") or []
    if locs:
        lines.append("Places the log names: " + ", ".join(f"{l['file']}:{l['line']}" for l in locs))
    return "\n".join(lines)


def split_reply(reply: str) -> Optional[Dict[str, str]]:
    """Split "Likely cause: ..." style text into a dict, or None if it is not in that shape.

    Needs at least the "Likely cause" part. Continuation lines belong to the label above them.
    """
    parts: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for raw in (reply or "").splitlines():
        m = _LABEL_LINE.match(raw)
        if m:
            current = next(l for l in LABELS if l.lower() == m.group(1).lower())
            parts[current] = [m.group(2).strip()]
        elif current is not None and raw.strip():
            parts[current].append(raw.strip())
    fields = {k: " ".join(v).strip() for k, v in parts.items() if " ".join(v).strip()}
    return fields if "Likely cause" in fields else None


_PATH = re.compile(r"(?:[A-Za-z]:)?[\w./\\-]*[\w.-]+\.s?v(?=:\d)")
_NOISE = re.compile(r"^\s*-\s*Verilator:")


def localize(text: str, files) -> str:
    """Replace file paths in log text by the project's own file key (else the bare file name).

    A simulator log holds absolute paths of the machine it ran on. The model needs the
    project-relative name, and must not see the user's folders.
    """
    keys = list(files)

    def one(m: "re.Match[str]") -> str:
        name = m.group(0).replace("\\", "/").rsplit("/", 1)[-1]
        hit = [k for k in keys if k.replace("\\", "/").rsplit("/", 1)[-1] == name]
        return hit[0] if len(hit) == 1 else name

    return _PATH.sub(one, text)


def clean_log(text: Optional[str], files) -> str:
    """The log without simulator noise lines and with paths localized."""
    kept = [l for l in (text or "").splitlines() if not _NOISE.match(l)]
    return localize("\n".join(kept), files)
