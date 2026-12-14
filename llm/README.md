# llm: LLM-drafted fixes, kept only if the simulator agrees

The model proposes a unified diff for one lint warning. VeriPilot applies it to a copy,
re-lints, re-runs the testbench, and keeps it only if it holds. A tool may suggest; the
simulator decides.

## Pieces

| File | Job |
| --- | --- |
| `client.py` | `complete(prompt, system=...)`: retries, timeouts, response cache, `.env` loader. Returns text or `None`. |
| `prompts.py`, `prompts/*.txt` | Build the fix prompt from a warning and a `{path: text}` project. Wording lives in the text files. |
| `context.py` | Pick and trim project files to a token budget (warning file first, then dependencies). |
| `patch.py` | Parse a model reply and apply the diff to in-memory files, with validation. Never writes to disk. |
| `fixer.py` | `fix_warning()` / `fix_all()`: the safe-fix loop and the fix log. |
| `adapters.py` | Runs the loop on today's one-file examples with real Verilator. |
| `../triage/explain/` | `explain_failure()`: plain-language reason for a failing test. |

## Interfaces other stages must provide

The loop is project-based, so one file and many files use the same code.

```
files   = {"rtl/cnt.v": "<text>", "rtl/top.v": "<text>"}     # repo-relative, forward slashes
warning = {"rule": "BLKSEQ", "file": "rtl/cnt.v", "line": 4, "message": "..."}
lint_fn(files)  -> [(rule, file, line), ...]                   # whole project
test_fn(files)  -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"
```

## Verdicts

`verified` (warning gone, nothing new, testbench PASS), `progress` (lint clean, testbench no worse),
`rejected` (reverted), `nofix`, `no_llm`, `invalid_patch`, `warning_not_present`.

## Settings

`VERIPILOT_LLM_API_KEY`, `VERIPILOT_LLM_BASE_URL`, `VERIPILOT_LLM_MODEL`, `VERIPILOT_LLM_CACHE_DIR`,
`VERIPILOT_LLM_NO_CACHE=1`. A `.env` file (UTF-8) in the directory you run from is read, never overrides variables already set, and is git-ignored. Without a key the loop
returns `no_llm` and nothing changes.

## Limits

- One warning is fixed at a time; a change that only builds after two fixes together is rejected
  (same rule as the rule-based autofix). Ask the model to fix all lines of one rule in one diff.
- The cache key includes the prompt, so a changed template re-asks the model.
- Tests are offline (`python -m pytest llm`). Live quality has not been measured yet.

## Saving the fixes (`llm/export.py`)

The fixer works on in-memory copies and never edits your files. To keep what it fixed:

```python
from llm import export
final, attempts = fixer.fix_all(todo, files, allowed, lint_fn=lint_fn, test_fn=test_fn)
export.write_patch(files, final, "results/llm_fixes.patch")   # None if nothing changed
# review the patch, then:  git apply results/llm_fixes.patch
```

- `combined_patch(original, final)` returns one unified diff (`a/<path>`, `b/<path>`) over every changed file. `git apply` and `patch -p1` accept it. Line endings are kept.
- `apply_to_dir(original, final, root)` writes the repaired files directly. It is opt in, checks every file before writing any, rejects paths outside `root`, and refuses if a file on disk no longer matches `original`.
- Only fixes the simulator gate kept are in `final`; rejected and invalid patches are not.
