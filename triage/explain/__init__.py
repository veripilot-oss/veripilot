"""Plain-language explanation of a failing test, drafted by the LLM.

explain_failure() returns {"text", "source", "note"} (plus "fields" when the reply
has the three labelled parts) or None when no model is available. The text is a
suggestion for a human to read; it never changes a result, a label or a score.

The prompt carries the facts parsed from the log (first failing check, time, got
and expected values, file:line the log names) and the project files ordered by
relevance: the file the log points at (else the testbench) first, then the files it
depends on, trimmed to the token budget by llm.context.
"""

from __future__ import annotations

from typing import Callable, Mapping, Optional

from llm import client, context, prompts
from triage.explain import parse

LOG_TAIL_LINES = 60
NOTE = "Drafted by a language model from the log and code. A suggestion, not a verdict."


def _is_testbench(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.startswith("tb_") or "_tb" in name or name.startswith("tb.")


def pick_anchor(files: Mapping[str, str], locations: list) -> tuple:
    """(path, line) of the file to show first: one the log names, else a testbench, else the first."""
    for loc in locations:
        want = str(loc["file"]).rsplit("/", 1)[-1]
        for path in files:
            if path.replace("\\", "/").rsplit("/", 1)[-1] == want:
                return path, int(loc["line"])
    for path in files:
        if _is_testbench(path):
            return path, 1
    return next(iter(files)), 1


def explain_failure(
    test: str,
    log_text: str,
    files: Mapping[str, str],
    label: str = "unknown",
    complete_fn: Callable[..., Optional[str]] = client.complete,
    budget_tokens: int = 3000,
) -> Optional[dict]:
    log_text = parse.clean_log(log_text, files)
    tail = "\n".join(log_text.splitlines()[-LOG_TAIL_LINES:]) or "(no output)"
    facts = parse.parse_failure(log_text)
    blocks = []
    if files:
        anchor, line = pick_anchor(files, facts["locations"])
        shown = context.build_context(anchor, line, files, budget_tokens)
        blocks = [f"=== FILE: {p} ===\n{shown[p]}\n=== END FILE ===" for p in shown]
    system = prompts._template("explain_system.txt").strip()
    user = prompts._template("explain_user.txt").format(
        test=test, label=label, summary=parse.summarize(facts), log=tail,
        files="\n\n".join(blocks) or "(none fit the budget)")
    reply = complete_fn(user, system=system)
    if not reply or not reply.strip():
        return None
    out = {"text": reply.strip(), "source": "llm", "note": NOTE}
    fields = parse.split_reply(reply)
    if fields:
        out["fields"] = fields
    return out
