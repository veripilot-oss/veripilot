"""Plain-language explanation of a failing test, drafted by the LLM.

explain_failure() returns {"text", "source", "note"} or None when no model is
available. The text is a suggestion for a human to read; it never changes a
result, a label or a score.
"""

from __future__ import annotations

from typing import Callable, Mapping, Optional

from llm import client, context, prompts

LOG_TAIL_LINES = 60
NOTE = "Drafted by a language model from the log and code. A suggestion, not a verdict."


def explain_failure(
    test: str,
    log_text: str,
    files: Mapping[str, str],
    label: str = "unknown",
    complete_fn: Callable[..., Optional[str]] = client.complete,
    budget_tokens: int = 3000,
) -> Optional[dict]:
    tail = "\n".join((log_text or "").splitlines()[-LOG_TAIL_LINES:]) or "(no output)"
    blocks = []
    left = budget_tokens
    for path, text in files.items():
        numbered = prompts.number_lines(text)
        if context.estimate_tokens(numbered) > left:
            continue
        blocks.append(f"=== FILE: {path} ===\n{numbered}\n=== END FILE ===")
        left -= context.estimate_tokens(numbered)
    system = prompts._template("explain_system.txt").strip()
    user = prompts._template("explain_user.txt").format(
        test=test, label=label, log=tail, files="\n\n".join(blocks) or "(none fit the budget)")
    reply = complete_fn(user, system=system)
    if not reply or not reply.strip():
        return None
    return {"text": reply.strip(), "source": "llm", "note": NOTE}
