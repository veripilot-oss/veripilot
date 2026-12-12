# Multi-File RTL Benchmarks

Four multi-file designs (`fifo`, `uart`, `spi`, `timer`) for evaluating VeriPilot with Verilator 5.034.

Each design has:
- `golden/` — lint-clean multi-file RTL and a self-checking testbench (`tb_<design>.v`) that prints `PASS`.
- `patches/` — one unified diff per planted bug.
- `manifest.yaml` — lists `design`, `bug_id`, `category` (`lint` vs `functional`), `multi_file`, `files`, `lint_rule`, `expected_failing_test`, and `patch`.

## Lint-class vs Functional bugs

- **Lint-class (`category: lint`)**: Verilator warns on them (`BLKSEQ`, `COMBDLY`, `WIDTHEXPAND`). Planted signals feed `_bug_sink` rather than main functional outputs (`empty`, `busy`, `done`, `timeout`), so the LLM fixer can resolve each warning without changing intended behaviour.
- **Functional (`category: functional`)**: Only the testbench catches them (e.g. off-by-one baud/full logic, wrong shift direction, inverted submodule enable). The LLM lint fixer does not handle these.
- **Multi-file (`multi_file: true`)**: Bugs that require changing 2+ `.v` files together.

> **Note:** `lint_project` lints `<design>.v` with the design's `golden/` directory on the include path, which resolves submodules automatically as long as each module's filename matches its module name.

## Reproduce in a fresh clone

1. **Verify a golden design**:
   ```bash
   DESIGN=fifo
   verilator --lint-only -Wall -Ibenchmarks/$DESIGN/golden benchmarks/$DESIGN/golden/$DESIGN.v
   verilator --binary --timing -Wno-fatal --top-module tb_$DESIGN --Mdir /tmp/obj_$DESIGN \
     -Ibenchmarks/$DESIGN/golden benchmarks/$DESIGN/golden/$DESIGN.v benchmarks/$DESIGN/golden/tb_$DESIGN.v
   /tmp/obj_$DESIGN/Vtb_$DESIGN
   ```

2. **Apply a bug patch, lint, and run**:
   ```bash
   git apply benchmarks/fifo/patches/fifo-func-full-offbyone.patch
   verilator --lint-only -Wall -Ibenchmarks/fifo/golden benchmarks/fifo/golden/fifo.v || true
   verilator --binary --timing -Wno-fatal --top-module tb_fifo --Mdir /tmp/obj_fifo \
     -Ibenchmarks/fifo/golden benchmarks/fifo/golden/fifo.v benchmarks/fifo/golden/tb_fifo.v
   /tmp/obj_fifo/Vtb_fifo
   git checkout -- benchmarks/
   ```
