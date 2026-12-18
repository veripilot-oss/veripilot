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
