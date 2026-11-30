# Coverage Advisor

`coverage_advisor` is the verification coverage analysis tool for VeriPilot.

## Features
- Compiles designs and testbenches using Verilator `--coverage` (`--timing` enabled).
- Runs the compiled simulation binary to generate `coverage.dat`.
- Annotates line and toggle coverage using `verilator_coverage`.
- Parses the annotated coverage reports to identify covered percentages and specific uncovered lines/branches.
- Produces structured JSON reports for regression and dashboard consumption.
- Integrates unified `coverage` and `stimulus` sections into `results/results.json`.

## Usage
Run coverage analysis across the supported designs (`fifo`, `spi`, `timer`):

```bash
python coverage_advisor/advisor.py
```

Run for a specific design:
```bash
python coverage_advisor/advisor.py fifo
```

Outputs are generated in `coverage_advisor/reports/<design>_coverage.json`:
```json
{
  "name": "fifo",
  "covered_percent": 100.0,
  "uncovered": []
}
```

## Testing
Run unit tests with Python unittest or pytest:
```bash
python -m unittest coverage_advisor/test_advisor.py
python -m unittest coverage_advisor/test_stimulus_advisor.py
python -m pytest coverage_advisor/test_llm_client.py coverage_advisor/test_llm_stimulus.py
```

The LLM tests mock the network and clear the `VERIPILOT_LLM_*` variables (`conftest.py`), so none of them needs a key or the network.

## Rule-Based Stimulus Synthesis Scaffolding (`stimulus_advisor.py`)

`coverage_advisor/stimulus_advisor.py` analyzes the uncovered branches and lines reported by `advisor.py` and synthesizes targeted stimulus to reach those cases.

### Key Architecture & Principles
- **Scaffolding & Extension Interface**: Implements deterministic rule-based heuristics for common RTL corner cases (state machine default branches, counter boundaries, FIFO depth limits). Serves as the plug-in interface where `llm_stimulus.py` connects to an optional LLM. When `VERIPILOT_LLM_API_KEY` (or a local `VERIPILOT_LLM_BASE_URL`) is configured, the golden RTL and testbench are sent to the configured endpoint to draft stimulus; otherwise, or if the LLM output is unsafe or fails to improve coverage, it falls back to the rule-based path.
- **Dynamic Context Parsing**: Uncovered lines are analyzed dynamically via `extract_uncovered_context()` rather than matching hardcoded line numbers.
- **Non-Destructive Sandbox**: All patched testbenches and simulations execute inside an isolated `tempfile.TemporaryDirectory()`. Committed files under `examples/` are **never** modified.
- **Coverage Improvement Evaluation & Ceilings**:
  - `fifo`: 100.0% -> 100.0% (`already_clean`).
  - `spi`: 83.33% -> 83.33% (`no_coverage_increase`). The remaining uncovered branch is defensive `default: state <= IDLE;` in a 2-bit FSM where only 3 valid states (00, 01, 10) exist. State 11 is unreachable by design in normal simulation, representing an 83.33% ceiling.
  - `timer`: 95.83% -> 95.83% (`no_coverage_increase`). The remaining uncovered branch is defensive `default: next_state = IDLE;` in a 2-bit FSM, representing a 95.83% ceiling.
- **Pipeline Integration**: Can be run without `PYTHONPATH=.`. Records results in `coverage_advisor/reports/stimulus_report.json` and updates `results/results.json`.

Run stimulus synthesis across designs:
```bash
python coverage_advisor/stimulus_advisor.py fifo spi timer
```

## Optional LLM stimulus (`llm_client.py`, `llm_stimulus.py`)

`stimulus_advisor.py` first asks `llm_stimulus.generate()` for a snippet and falls back to the
rule-based generator when it returns nothing. The LLM is off unless you configure it.

| Variable | Required | Meaning |
| --- | --- | --- |
| `VERIPILOT_LLM_API_KEY` | no | API key for an OpenAI-compatible `/chat/completions` endpoint. Without it (and without a local URL) no call is made. |
| `VERIPILOT_LLM_BASE_URL` | no | Endpoint base URL. Defaults to `https://api.groq.com/openai/v1`. A `http://localhost` or `http://127.0.0.1` URL works without a key. |
| `VERIPILOT_LLM_MODEL` | no | Model name. Defaults to `openai/gpt-oss-120b`. |

- **Not configured, or any failure** (network error, timeout after 30 s, bad reply): no error; the
  rule-based generator is used.
- **What is sent:** the golden RTL, the testbench and the uncovered lines of the design.
- **Safety filter:** a snippet is rejected (and the rules are used) if it contains `$system`,
  `$fopen`, `$fwrite`, `$fdisplay`, `$fscanf`, `$fgets`, `$readmem`, `$dumpfile`, `$finish`,
  `$stop`, `$value$plusargs`, `$test$plusargs`, `` `include `` or `import "DPI-C"`, or is longer
  than 200 lines.
- **The simulator still decides:** a snippet, from the LLM or the rules, is kept only if coverage
  rises in the sandbox. Files under `examples/` are never edited.

Never commit a key. Set it in your shell, not in a file in the repo.
