# results.json schema (version 1)

One file, `results/results.json`, carries the output of every VeriPilot stage. The dashboard reads only this file.

## Rules for writers

1. A stage writes **only its own section** and leaves the others untouched. Read the file, replace your section, write it back. If the file does not exist, create it with `schema_version` and `run` plus your section.
2. Every section is **optional**. A missing section means "that stage has not run". The dashboard must not treat it as zero.
3. Every section has a `generated_at` timestamp (UTC, ISO 8601, ending in `Z`).
4. Rows that belong to a design carry a `design` field (`fifo`, `spi`, `timer`). Sections are flat lists, so the dashboard can filter without walking a tree.
5. Unknown extra fields are allowed and ignored. Do not rename or retype existing fields without bumping `schema_version`.
6. `file` paths are repo-relative with forward slashes, for example `examples/fifo/buggy/fifo.v`.

## Top level

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `schema_version` | integer | yes | Currently `1`. |
| `run` | object | yes | See below. |
| `lint` | object | no | Lint warnings. |
| `autofix` | object | no | Fix attempts. |
| `regression` | object | no | Test results. |
| `coverage` | object | no | Coverage per design. |
| `stimulus` | object | no | Extra stimulus tried per design. |
| `triage` | object | no | Failure labels. |
| `health` | object | no | Overall score. |

### `run`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Unique run id. |
| `started_at` | string | UTC ISO 8601. |
| `verilator_version` | string | Must be `5.034` for results the team accepts. |
| `git_sha` | string | Optional. Commit the run was made from. |

### `lint`

`{ "generated_at": ..., "warnings": [ ... ] }`

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `rule` | string | Verilator rule, for example `WIDTHTRUNC`. |
| `file` | string | |
| `line` | integer | 1-based. |
| `severity` | string | `warning` or `error`. |
| `message` | string | |
| `matched_bug_id` | integer or null | Planted bug from `bugs.yaml`, if any. Optional. |

### `autofix`

`{ "generated_at": ..., "attempts": [ ... ] }`

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `rule` | string | Warning being fixed. |
| `file` | string | |
| `line` | integer | Line of the original warning. |
| `before` | string | Original code. |
| `after` | string | Proposed code. |
| `verified` | boolean | `true` only if the targeted warning is gone, no new warning appears, the design builds, **and** the testbench ends in `PASS` after the fix. |
| `note` | string | Optional. Why it was or was not verified. |
| `regression_before` | string | Optional. Testbench result before this fix: `PASS`, `FAIL`, `TIMEOUT` or `NOT BUILDABLE`. |
| `regression_after` | string | Optional. Same values, after this fix. Absent when lint already rejected the fix, so no testbench was run. |

A fix that is lint clean and whose testbench result is no worse than before
(`NOT BUILDABLE` < `FAIL` = `TIMEOUT` < `PASS`) is kept so later fixes can build on it, but it is
`verified: false` until `regression_after` is `PASS`. A fix that makes the result worse is
reverted. The planted-bug examples do not pass their testbench until every planted bug is fixed,
so `verified` is `false` for their rows. Strict mode (`--require-pass`) additionally deletes the
fixed file unless the final testbench prints `PASS`.

### `regression`

`{ "generated_at": ..., "tests": [ ... ] }`

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `test` | string | Test name, for example `tb_fifo`. |
| `status` | string | `pass` or `fail`. |
| `seed` | integer | Seed used. Needed to reproduce. |
| `duration_s` | number | Wall time in seconds, 0 or more. |

The same test may appear several times with different seeds.

### `coverage`

`{ "generated_at": ..., "designs": [ ... ] }`

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `line_percent` | number | 0 to 100. |
| `toggle_percent` | number or null | 0 to 100. `null` when toggle coverage was not collected. |

### `stimulus`

`{ "generated_at": ..., "designs": [ ... ] }`, written by `coverage_advisor/stimulus_advisor.py`.

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `baseline_percent` | number | Line coverage before the stimulus, 0 to 100. |
| `final_percent` | number | Line coverage after. Equal to `baseline_percent` unless `improved`. |
| `status` | string | `improved`, `no_coverage_increase`, `already_clean`, `no_stimulus_generated`, or `failed: ...` / `error: ...`. |
| `improved` | boolean | `true` only if coverage rose. Stimulus is kept only then. |
| `uncovered_count` | integer | Uncovered items left. |
| `source` | string or null | Generator of the kept stimulus: `llm` or `rule_based`. `null` when nothing was kept. Optional (older results lack it). |
| `tried_sources` | array of strings | Generators whose snippets were run, in order, e.g. `["llm", "rule_based"]`. Optional. |

### `triage`

`{ "generated_at": ..., "labels": [ ... ] }`

| Field | Type | Notes |
| --- | --- | --- |
| `design` | string | |
| `test` | string | A failing test. |
| `label` | string | `flaky` (fails only for some seeds or reruns) or `repeatable` (fails every time). |
| `runs` | integer | Optional. Reruns used to decide. |
| `failures` | integer | Optional. How many of those reruns failed. |

### `health`

`{ "generated_at": ..., "score": ..., "components": { ... } }`

| Field | Type | Notes |
| --- | --- | --- |
| `score` | number | 0 to 100. Higher is healthier. |
| `components` | object | Optional. Sub-scores, each 0 to 100, keyed by `lint`, `regression`, `coverage`, `autofix`. |

## Example

See `examples/results.example.json`. It is validated by `tests/test_results_schema.py`.
