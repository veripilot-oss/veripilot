# VeriPilot

Your co-pilot for chip verification. An open-source pipeline that lints an RTL design, tries safe fixes, runs the tests with several seeds, measures coverage, labels flaky failures, and shows one health score on a dashboard.

The rule behind it: **a tool may suggest, the simulator decides.** A fix only counts as verified if the checks still hold afterwards.

## What it does

```
lint → autofix → regression → coverage → triage → health score → dashboard
```

Every stage writes only its own section of `results/results.json`. The dashboard reads that one file. The format is in [docs/results_schema.md](docs/results_schema.md).

| Stage | Folder | What it does |
| --- | --- | --- |
| Lint | `lint/` | Runs Verilator lint and checks it finds the bugs planted in each example. |
| Autofix | `autofix/` | Applies safe rule-based fixes for 10 lint warnings (see [autofix/README.md](autofix/README.md)) to a copy, then re-lints and re-runs the testbench. |
| Regression | `regress/` | Builds a testbench with Verilator and runs it for each seed. |
| Coverage | `coverage_advisor/` | Reports line coverage and the lines never reached, and tries extra test stimulus (rule-based, or drafted by an optional LLM) that is kept only if coverage rises. |
| Triage | `triage/` | Re-runs a failing test with several seeds: always fails is `repeatable`, sometimes fails is `flaky`. |
| Health | `health/` | Combines the stages into one 0 to 100 score. |
| Dashboard | `dashboard/` | A static page that shows `results.json`. |

Example designs live in `examples/` (`fifo`, `spi`, `timer`). Each has a `golden/` version, a `buggy/` version with planted bugs, a testbench, and a `bugs.yaml` answer key.

## What it can and cannot catch

Lint finds **structural** mistakes without any testbench: a signal never driven, a width mismatch, a missing `case` branch, a latch. It cannot know what your design is *supposed* to do. A clean adder that subtracts instead of adds passes lint. For that you need tests, and coverage tells you where your tests are weak.

Autofix is rule-based and has 10 rules: `BLKSEQ`, `COMBDLY`, `CASEINCOMPLETE`, `LATCH`, `WIDTHEXPAND`, `WIDTHTRUNC`, `UNUSEDSIGNAL`, `UNDRIVEN`, `SYNCASYNCNET` and `PINMISSING`. A second, optional fixer asks a language model for a patch ([llm/README.md](llm/README.md)). It is off unless you configure a key, and a patch is kept only if the warning is gone, nothing new appears and the testbench is no worse. Kept fixes are saved as a patch file for you to review; your source files are not changed.

An optional LLM can draft test stimulus for lines that coverage never reached (see [coverage_advisor/README.md](coverage_advisor/README.md)). It is off unless you configure it, and the simulator still decides: a snippet is kept only if coverage rises. Without it, the rule-based generator is used.

## Quick start

You need Python 3.10 or newer, `pytest` and `pyyaml`, and **Verilator 5.034 exactly**:

```bash
verilator --version      # must start with: Verilator 5.034
python3 -m pip install pytest pyyaml
```

Windows: use the MSYS2 UCRT64 terminal and follow [docs/windows_setup.md](docs/windows_setup.md).

Run the whole pipeline from the repo root:

```bash
export PYTHONPATH=.

# 1. regression on each design (creates results/results.json)
for d in fifo spi timer; do python3 -m regress.runner $d --seeds 1 2 3; done

# 2. triage the two demo tests: one flaky, one that fails every time
python3 -m triage.runner fifo --test tb_fifo_flaky --seeds 1 2 3 4 5
python3 -m triage.runner fifo --test tb_fifo_repeatable --seeds 1 2 3 4 5

# 3. lint the buggy examples
python3 lint/linter.py examples results/lint.json

# 4. try safe fixes on the buggy examples
python3 -m autofix --examples examples --results results/results.json

# 5. coverage
python3 coverage_advisor/advisor.py fifo spi timer

# 6. health score
python3 -m health
```

Then serve the repo and open the dashboard:

```bash
python3 -m http.server 8000
```

Open <http://localhost:8000/dashboard/>.

Run the tests from the repo root with `PYTHONPATH=. python3 -m pytest` (212 tests). It takes about 15 minutes on Windows (MSYS2 UCRT64); many tests build and simulate the example designs.

## Known limits

- Lint runs only on the `buggy/` examples, which have 63 warnings by design, so the lint part of the health score is 0. That is expected.
- Autofix marks a fix `verified` only when the testbench ends in PASS after it. On the buggy examples autofix keeps fixes for 27 of the 42 planted bugs (9 of 14 per design, counted by matching each kept fix to its rule and line in `bugs.yaml`). A design reaches PASS only when the planted bugs it still has do not break its testbench; until then its attempts show "not verified" and add nothing to the autofix part of the health score. Fixes that build and are no worse are kept as progress. See the `note` on each attempt.
- Verilator must be 5.034. Results from another version are not accepted.

## Demo script (about 3 minutes)

1. **The problem.** Open `examples/fifo/buggy/fifo.v`. It has planted bugs and nothing fails when you read it.
2. **Lint.** Run step 3. Say: "42 of 42 planted bugs found, with no testbench."
3. **Autofix.** Run step 4. Open the dashboard and expand `fifo` to show the before and after of a fix.
4. **Flaky versus real.** Run step 2. In the dashboard, the triage column for `fifo` now reads "1 flaky, 1 repeatable": `tb_fifo_flaky` fails on some seeds (flaky, depends on the seed) and `tb_fifo_repeatable` fails on all of them (repeatable, a real bug to fix).
5. **Score.** Run steps 5 and 6, reload, and read the verdict and health score.
6. **Honest close.** "Lint needs no tests. Everything else needs good tests. Coverage shows where yours are weak."

## Fallback plan

- **A stage fails live.** Skip it. A missing stage shows as "not run", never as zero, and the page still works.
- **No `results.json` or the pipeline will not run.** The dashboard falls back to `examples/results.example.json` and shows a banner saying it is example data. Say so out loud.
- **The page will not load.** You opened it as a file, not through the server. Run `python3 -m http.server 8000`, or use **Open results.json** on the page.
- **Verilator is not 5.034.** Stop and fix that first. Do not demo results from another version.

## Optional LLM stimulus

Off by default; no test needs a key or the network. See [coverage_advisor/README.md](coverage_advisor/README.md) for the settings.

```bash
export PYTHONPATH=.
python3 coverage_advisor/stimulus_advisor.py fifo spi timer   # no key: rule-based stimulus only
export VERIPILOT_LLM_API_KEY=...                              # your own key; never commit it
python3 coverage_advisor/stimulus_advisor.py fifo spi timer   # LLM drafts first, falls back to rules
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Short version: never push to `main`, open a pull request, one reviewer, and the owner merges.

## Licence

MIT. See [LICENSE](LICENSE).
