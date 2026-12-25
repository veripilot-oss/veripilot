# regress

Runs Verilator simulations across one or more seeds, supporting both single-file examples and multi-file projects (`files`, `top`, `include_dirs`, `defines`, `testbench`).

## CLI

```bash
python -m regress.runner fifo --seeds 1 2 3
python -m regress.runner spi --seed 7
python -m regress.runner --project-dir benchmarks/uart --top tb_uart --include-dir inc --seeds 1 2 3
```

## Python API

### Safe-fix loop contract (`test_fn`)

```python
from regress.runner import test_fn

status = test_fn(
    files={"rtl/cnt.v": cnt_text, "tb/tb_cnt.v": tb_text},
    top="tb_cnt",          # optional
    include_dirs=["inc"],  # optional
    defines={"WIDTH": "8"},# optional
    testbench="tb/tb_cnt.v", # optional
    seed=1,                # optional
)
# -> "PASS" | "FAIL" | "TIMEOUT" | "NOT BUILDABLE"
```

### Directory / file-list single-seed runner (`run_one_seed`)

```python
from regress.runner import run_one_seed

status = run_one_seed(
    ["rtl/pkg.sv", "rtl/uart_tx.v", "rtl/uart_top.v"],
    "tb/tb_uart.v",
    include_dirs=["inc"],
    defines={"BAUD": "115200"},
    top="tb_uart",
    seed=1,
)
```

### Multi-seed project runner (`run_project`)

```python
from pathlib import Path
from regress.runner import run_project

rows = run_project(project, seeds=[1, 2, 3], out_path=Path("results/results.json"))
```

Builds are cached by content/flag hash so unchanged runs reuse the compiled binary, and multi-seed runs execute in parallel while leaving no `obj_dir` behind.

### Same-seed flaky detection (`regress.flaky`) and relation to `triage`

`triage/runner.py` classifies failures across **different seeds** (reading `results.json["regression"]["tests"]`, where later rows for the same `(design, test, seed)` overwrite earlier ones). `regress.flaky.detect_flaky` instead reruns the **exact same seed** `reruns` times and compares verdicts:

```python
from regress import detect_flaky, to_triage_entry

summary = detect_flaky("examples/fifo", seed=1, reruns=3)
# -> {"seed": 1, "runs": 3, "passes": 3, "failures": 0, "flaky": False,
#     "build_error": False, "classification": "pass" | "flaky" | "repeatable" | "not_buildable",
#     "statuses": ["PASS", "PASS", "PASS"]}
triage_row = to_triage_entry(summary, design="fifo", test="tb_fifo")
```

Because Verilator compiles deterministic C++ for a fixed `+verilator+seed+<N>` and `+verilator+rand+reset+2`, same-seed reruns catch host/runtime non-determinism (timeouts near the deadline, unseeded DPI/PLI or external calls), whereas seed-dependent RTL races (such as `tb_fifo_flaky`) require varying seeds with `detect_flaky_seeds` or `triage`.

### Failure-rate test ranking (`regress.ranking`)

`rank_tests(tests, history)` prioritizes unseen tests first, followed by previously failing tests ordered by descending `failure_rate` from `results.json["regression"]["tests"]`.
