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
| `project.py` | `fix_project(proj)`: the loop over a whole `core.Project`, same result shape as `autofix.core.fix_project`. |
| `__main__.py` | `python -m llm --project PATH` and `--benchmark`. |
| `adapters.py` | Connects a `core.Project` (`project_fns`) and the one-file examples (`example_fns`) to the loop. |
| `../triage/explain/` | `explain_failure()`: plain-language reason for a failing test. |

## Interfaces other stages must provide

The loop is project-based, so one file and many files use the same code.

```
files   = {"rtl/cnt.v": "<text>", "rtl/top.v": "<text>"}     # repo-relative, forward slashes
warning = {"rule": "BLKSEQ", "file": "rtl/cnt.v", "line": 4, "message": "..."}
lint_fn(files)  -> [(rule, file, line), ...]                   # whole project
test_fn(files)  -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"
```

## Whole projects (`python -m llm`)

```
python -m llm --project examples/fifo --out results/llm_fixes --patch results/llm_fixes.patch
python -m llm --benchmark --design fifo            # or --bug fifo-lint-blkseq
```

The project is loaded with `core.load_project`, so any number of files, headers, defines and a testbench.
The model is asked about one (rule, file) at a time, and each kept fix is the base for the next. **The tool
decides, not the model:** `fixer.judge()` compares lint and the testbench before and after on a copy, and a
reply that says "verified" changes nothing. Your files are never edited; kept files go to `--out` and a patch
to `--patch`. `--results results.json` merges the rows into the `autofix` section (other designs' rows stay).
`--no-regress` keeps on lint alone and never marks a fix verified. Without a key nothing changes and the run
says so. The rule-based `python -m autofix` stays the default; this path is the optional extra.

The result has the keys of `autofix.core.fix_project` plus `declined` (warnings with no usable diff). Rows
follow `docs/results_schema.md`; the model's name is in each row's `note`.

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
- Tests are offline (`python -m pytest llm`); the one real-Verilator test uses a stub model. Live quality on
  the benchmark bugs has not been measured yet.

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
