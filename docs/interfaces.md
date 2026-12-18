# Project interface: `veripilot.toml` and `core.load_project`

Every stage works on a **project**: the design files, their include directories and defines, the top module and the testbench. One file and many files use the same code. This page is the contract between the loader (`core/`) and its users (lint, regress, autofix, the LLM fixer).

## File keys and lines

- Every file is identified by a **key**: its path relative to the repo root, with forward slashes, for example `examples/fifo/buggy/fifo.v` or `examples/uart/rtl/uart_tx.sv`.
- The same key is the `file` field in every JSON contract ([results_schema.md](results_schema.md)): lint warnings, autofix attempts, fix logs. `line` is always **1-based in that file**.
- The loader never changes a file. A patched copy is made by passing new texts to `Project.write_to`.
- Do not change `results.json` fields without bumping `schema_version`. The loader adds none.

## `veripilot.toml`

Place it in the project folder. All paths are relative to the folder holding the manifest and must stay inside the repo.

```toml
name = "uart"                    # optional, default: folder name
top = "uart_top"                 # design top module, passed to Verilator as --top-module

sources = [                      # design files; any order, see "Compile order"
  "rtl/uart_top.sv",
  "rtl/uart_tx.sv",
  "rtl/uart_pkg.sv",
]
# filelist = "files.f"           # optional: read sources, +incdir+, -I, +define+, -f from a .f file
include_dirs = ["inc"]           # searched for `include; headers in them are part of the project

testbench = ["tb/tb_uart.sv"]    # testbench files, never edited by autofix
testbench_top = "tb_uart"        # optional, default: first testbench file name without extension

[defines]                        # +define+NAME[=VALUE]
SIM = true                       # true = defined with no value
DEPTH = 4                        # becomes +define+DEPTH=4
```

| Key | Type | Meaning |
| --- | --- | --- |
| `name` | string | Project name. |
| `top` | string | Top module of the design (lint and `--top-module`). |
| `sources` | list of strings | Design `.v`/`.sv` files. |
| `filelist` | string | A `.f` file. Its paths are relative to the `.f` file. Listed before `sources`. Supports `+incdir+a+b`, `-I dir`, `+define+A=1+B`, `-f other.f`, `//` and `#` comments. Other options are rejected. |
| `include_dirs` | list of strings | Include directories (`-I`). |
| `testbench` | list of strings | Testbench files. Optional (lint-only projects). |
| `testbench_top` | string | Top module of the simulation. |
| `[defines]` | table | Verilog defines. |

At least one source (or a `filelist`) is required. A missing file, an absolute path or a path outside the repo is an error.

### Compile order

`Project.files` is in compile order. A file that defines `package p;` is moved before every file that uses `p::` or `import p::*`; otherwise the order you wrote is kept. A circular package dependency is an error. Comments are ignored when looking for uses. Headers (`.vh`, `.svh`, `.h`) found in `include_dirs`, or named by an `` `include``, come after the sources, then the testbench files.

### One-file layout

`examples/<name>/` without a manifest still works, as a project of one file:

```
examples/fifo/buggy/fifo.v     # variant "buggy" (default) or "golden"
examples/fifo/tb_fifo.v        # testbench, top tb_fifo
```

`top` is `<name>`, `testbench_top` is `tb_<name>`. `testbench="tb_fifo_flaky"` selects another testbench file in the same folder.

## `core.load_project`

```python
from core import load_project

proj = load_project("examples/fifo")                       # one-file layout, buggy
proj = load_project("examples/fifo", variant="golden")
proj = load_project("examples/fifo", testbench="tb_fifo_flaky")
proj = load_project("examples/uart")                       # folder with veripilot.toml
proj = load_project("examples/uart/veripilot.toml")
```

`load_project(path, variant="buggy", testbench=None, repo_root=None) -> Project`. `variant` and `testbench` apply only to the one-file layout. `repo_root` defaults to this repository (or the manifest folder when it lies outside it, as in tests).

### `Project` fields

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | str | Project name. |
| `files` | dict key -> text | Every file, in compile order: sources, headers, testbench. |
| `sources` | list of keys | Design sources, compile order. |
| `headers` | list of keys | Include files. |
| `testbench` | list of keys | Testbench files. |
| `editable` | list of keys | What autofix may change: `sources` + `headers`. Never a testbench. |
| `top` | str or None | Design top module. |
| `testbench_top` | str or None | Simulation top module. |
| `include_dirs` | list of keys | Include directories (repo-relative). |
| `defines` | dict name -> str or None | `None` means defined with no value. |
| `manifest` | Path or None | The `veripilot.toml`, if any. |
| `repo_root` | Path | What keys are relative to. |

### `Project.lint_options()`

Returns `{"top", "include_dirs", "defines", "sources"}`, the options of `lint.project`:

```python
from lint.project import lint_fn
findings = lint_fn(proj.files, **proj.lint_options())   # [(rule, file, line), ...]
```

### `Project.write_to(dir, files=None) -> Written`

Writes every file under `dir/<key>` (UTF-8, LF) and returns a `Written`. `files` optionally replaces the text of editable files, so lint and regress can run on a patched copy:

```python
patched = dict(proj.files)
patched[key] = new_text
w = proj.write_to(scratch, files={key: new_text})     # same keys, new text
```

A key that is not in the project, or not editable (a testbench), raises `ValueError`. The project itself is not changed.

`Written` fields: `dir`, `paths` (key -> absolute Path), `sources`, `testbench`, `top`, `testbench_top`, `include_dirs`, `defines`. Run Verilator with `cwd=w.dir`; every path is relative to it.

| Method | Returns |
| --- | --- |
| `w.build_args(mdir)` | Verilator arguments (after the executable) that build design + testbench into `mdir`: `--binary --timing -Wno-fatal -CFLAGS -std=gnu++17 --top-module <testbench_top> --Mdir <mdir> -I... +define+... <sources> <testbench>`. Raises `ValueError` if there is no testbench. |
| `w.exe(mdir)` | The simulator path (`V<testbench_top>`, `.exe` on Windows). |

```python
w = proj.write_to(scratch, files={key: new_text})
subprocess.run(verilator + w.build_args(scratch / "obj"), cwd=w.dir)
subprocess.run([str(w.exe(scratch / "obj"))], cwd=w.dir)
```

### Python 3.10

The manifest is read with `tomllib` or `tomli` when installed. Otherwise `core/tomlmini.py` reads the subset the manifest uses (strings, integers, booleans, arrays, one-level tables, comments), so there is no new dependency.
