# Triage

Triage reruns one test with several random seeds and labels a failure as `repeatable` or `flaky`. The label is written to `results/results.json` and shown on the dashboard.

Triage works on its own. It does not read lint or regression output, and no other stage reads its label.

---

## Purpose

A test that fails once is not enough information. Triage builds the testbench with Verilator and runs it once per seed:

- **`repeatable`**: it fails on every seed. This points to a genuine logic bug.
- **`flaky`**: it passes on some seeds and fails on others. This points to something that depends on the seed, such as a race, a timing assumption or an uninitialised value.
- **`pass`**: it fails on no seed. Nothing is written for it (see Outputs).

A run counts as passing only if the simulator exits with code 0, prints a line starting with `PASS`, and prints no `FAIL`. A run that exceeds 300 seconds counts as a failure.

---

## Inputs

Triage takes its inputs from the command line, not from `results/lint.json` or the `regression` section.

| Argument | Default | Meaning |
| --- | --- | --- |
| `design` | `fifo` | Design under `examples/`: `fifo`, `spi` or `timer`. |
| `--test` | `tb_<design>` | Testbench file name in `examples/<design>/`, without `.v`. For example `tb_fifo_flaky`. |
| `--variant` | `golden` | `golden` or `buggy`: which RTL in `examples/<design>/` to build the testbench against. |
| `--seeds` | `1 2 3 4 5` | Seeds to run. Each is passed to the simulator as `+verilator+seed+N`, with random reset values. |
| `--out` | `results/results.json` | The file to update. |

Verilator 5.034 is required. With any other version, triage stops with an error.

---

## Outputs

Triage updates only the `triage` section of the results file and keeps all other sections. If the file does not exist it is created. If it exists but is not valid JSON, triage stops with an error and does not touch it.

```json
{
  "triage": {
    "generated_at": "2026-11-17T00:00:00Z",
    "labels": [
      { "design": "fifo", "test": "tb_fifo_flaky", "label": "flaky", "runs": 5, "failures": 2 }
    ]
  }
}
```

- **`label`**: `"flaky"` or `"repeatable"`, as defined in `docs/results_schema.md`.
- **`runs`**: how many seeds were run.
- **`failures`**: how many of them failed.

Each design and test pair has one entry. Running triage again replaces the old entry. A test that now passes is not written, and its earlier failure entry is removed.

Exit codes: `0` on success. `2` on an error such as a build failure, a missing testbench or a wrong Verilator version. In that case no label is written.

---

## Where it fits

```
examples/<design>/<variant>/<design>.v + examples/<design>/<test>.v
                         │
                         ▼
        [ triage: build once, run once per seed ]
                         │
                         ▼
   results.json  ──>  triage.labels  ──>  dashboard
```

- **Dashboard**: shows the label next to the test's per-seed results and counts flaky and repeatable failures in the summary.
- **Autofix** does not read triage output.
- **Health score** does not use triage. It is computed from regression, coverage, lint and autofix only.

---

## Usage

Run from the repository root with `PYTHONPATH=.` set. The output below is real, with the results path shortened (triage prints the full path).

A flaky test. `tb_fifo_flaky` is a deliberately flaky testbench for the demo:

```
$ python -m triage.runner fifo --test tb_fifo_flaky --seeds 1 2 3 4 5
[fifo:tb_fifo_flaky] label=flaky (2/5 failures across seeds [1, 2, 3, 4, 5])
updated triage section in results/results.json
```

A repeatable failure. `tb_fifo_repeatable` is a deliberately failing testbench for the demo: it expects the FIFO to still be empty after one write, which is wrong, so it fails on every seed:

```
$ python -m triage.runner fifo --test tb_fifo_repeatable --seeds 1 2 3 4 5
[fifo:tb_fifo_repeatable] label=repeatable (5/5 failures across seeds [1, 2, 3, 4, 5])
updated triage section in results/results.json
```

A passing test. Nothing is written to `labels`:

```
$ python -m triage.runner fifo --seeds 1 2 3
[fifo:tb_fifo] label=pass (0/3 failures across seeds [1, 2, 3])
updated triage section in results/results.json
```

A test that cannot be built gives an error and no label. This is what all three buggy variants do today: their planted bugs include `BLKANDNBLK` (blocking and non-blocking assignments mixed), which Verilator reports as an error:

```
$ python -m triage.runner spi --variant buggy --seeds 1 2 3
error: Verilator build failed for spi (tb_spi, variant=buggy):
...
```

---

## Status

- [x] Automated multi-seed rerun engine (`triage.runner`, #25).
- [x] Classifier and `results/results.json` writer (#25).
- [x] A passing test is not written to the results (#31).
- [x] A `repeatable` demo: `examples/fifo/tb_fifo_repeatable.v` fails on every seed.

## Optional suggestion (`--explain`)

`python -m triage.runner fifo --variant buggy --explain` asks `triage.explain.explain_failure`
(when that package is present) for a plain-language suggestion about the failing test and
stores it in the row as `explanation: {"text", "source", "note"}`. It is advice only: the
label, runs and failures are decided by the simulator before the explainer runs and are
never changed. If the explainer is missing, returns nothing or raises, the row is written
without an explanation.

## Labels from the regression reruns (`--from-results`)

`python -m triage.runner --from-results results/results.json [--explain]` labels failures from
the per-seed rows the regression runner already wrote (`regression.tests`), for one-file and
multi-file designs alike, without rebuilding anything:

- every seed of a `(design, test)` failed: `repeatable`
- some seeds failed: `flaky`
- no seed failed: not listed (a stale failure label is removed)

A later row for the same seed replaces an earlier one. Only the `triage` section is rewritten.
With `--explain`, the suggestion sees every file of the design from `core.project.load_project`
under its full repo-relative key (`examples/uart/rtl/uart_tx.v`), plus a per-seed summary. It
never changes a label or a count.
