"""Read a veripilot.toml.

Uses tomllib (Python 3.11+) or tomli when one is installed. Python 3.10 has neither
in its standard library, so a small reader for the subset the manifest needs is
the fallback: `key = value` lines, `[table]` headers, strings, integers, booleans,
and (multi-line) arrays of those, with `#` comments.
"""

from __future__ import annotations

import re

try:  # pragma: no cover - depends on the interpreter
    import tomllib as _toml
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as _toml
    except ModuleNotFoundError:
        _toml = None


def loads(text: str) -> dict:
    if _toml is not None:
        return _toml.loads(text)
    return _loads_subset(text)


_KEY = re.compile(r'^([A-Za-z0-9_\-]+|"[^"]*")\s*=\s*(.*)$', re.S)
_TABLE = re.compile(r"^\[([A-Za-z0-9_\-\.]+)\]$")


def _strip_comment(line: str) -> str:
    out, quote = [], None
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


def _scalar(tok: str):
    tok = tok.strip()
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
        body = tok[1:-1]
        if tok[0] == '"':
            body = body.replace('\\"', '"').replace("\\\\", "\\")
        return body
    if tok == "true":
        return True
    if tok == "false":
        return False
    try:
        return int(tok.replace("_", ""))
    except ValueError:
        raise ValueError(f"unsupported TOML value: {tok!r}") from None


def _split_array(body: str) -> list[str]:
    items, cur, quote = [], [], None
    for ch in body:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur.append(ch)
        elif ch == ",":
            items.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    items.append("".join(cur))
    return [i for i in (s.strip() for s in items) if i]


def _value(raw: str):
    raw = raw.strip()
    if raw.startswith("["):
        if not raw.endswith("]"):
            raise ValueError(f"unterminated array: {raw!r}")
        return [_scalar(t) for t in _split_array(raw[1:-1])]
    return _scalar(raw)


def _loads_subset(text: str) -> dict:
    doc: dict = {}
    table = doc
    pending = None  # (key, accumulated text) while an array spans lines
    for n, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw)
        if pending:
            pending = (pending[0], pending[1] + " " + line)
            if line.endswith("]"):
                table[pending[0]] = _value(pending[1])
                pending = None
            continue
        if not line:
            continue
        m = _TABLE.match(line)
        if m:
            table = doc
            for part in m.group(1).split("."):
                table = table.setdefault(part, {})
            continue
        m = _KEY.match(line)
        if not m:
            raise ValueError(f"line {n}: cannot parse {raw!r}")
        key = m.group(1).strip('"')
        val = m.group(2).strip()
        if val.startswith("[") and not val.endswith("]"):
            pending = (key, val)
            continue
        try:
            table[key] = _value(val)
        except ValueError as err:
            raise ValueError(f"line {n}: {err}") from None
    if pending:
        raise ValueError(f"unterminated array for {pending[0]!r}")
    return doc
