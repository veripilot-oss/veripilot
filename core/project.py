"""Project loader: one place that knows which files make up a design.

    from core import load_project
    proj = load_project("examples/fifo")               # the one-file layout
    proj = load_project("examples/uart/veripilot.toml")  # a manifest (see docs/interfaces.md)

A Project holds the text of every file, keyed by a repo-relative forward-slash path
(for example "examples/fifo/buggy/fifo.v"). The same key is the `file` field in every
JSON contract, and `line` is 1-based in that file. The loader only reads files; it never
changes them. To try a patched copy, pass the new texts to Project.write_to().
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from core import tomlmini

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "veripilot.toml"
SOURCE_SUFFIXES = (".v", ".sv")
HEADER_SUFFIXES = (".vh", ".svh", ".h")

_PACKAGE = re.compile(r"^\s*package\s+(?:automatic\s+|static\s+)?(\w+)\s*;", re.M)
_PKG_USE = re.compile(r"\b(\w+)\s*::")
_INCLUDE = re.compile(r'^\s*`include\s+"([^"]+)"', re.M)
_LINE_COMMENT = re.compile(r"//[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)


@dataclass
class Written:
    """A project written to a scratch directory. Run Verilator with cwd=dir."""

    dir: Path
    paths: dict          # key -> absolute Path of the written file
    sources: list        # design source keys, compile order
    testbench: list      # testbench file keys
    top: str | None      # design top module
    testbench_top: str | None
    include_dirs: list
    defines: dict        # name -> value, or None for a bare define

    def _common_args(self) -> list:
        args = ["-I" + d for d in self.include_dirs]
        for name, value in self.defines.items():
            args.append(f"+define+{name}" if value is None else f"+define+{name}={value}")
        return args

    def build_args(self, mdir) -> list:
        """Verilator arguments (after the executable) that build design + testbench into mdir."""
        tb_top = self.testbench_top
        if not self.testbench or not tb_top:
            raise ValueError("project has no testbench to build")
        return (["--binary", "--timing", "-Wno-fatal", "-CFLAGS", "-std=gnu++17",
                 "--top-module", tb_top, "--Mdir", str(mdir)]
                + self._common_args() + list(self.sources) + list(self.testbench))

    def exe(self, mdir) -> Path:
        """Simulator the build_args() build produces."""
        exe = Path(mdir) / f"V{self.testbench_top}"
        return exe if os.name != "nt" else exe.with_suffix(".exe")


@dataclass
class Project:
    name: str
    repo_root: Path
    files: dict                       # key -> text, in compile order (packages before use)
    sources: list                     # design source keys, compile order
    headers: list                     # include-file keys
    testbench: list                   # testbench file keys
    editable: list                    # keys autofix may change: design sources and headers
    top: str | None = None
    testbench_top: str | None = None
    include_dirs: list = field(default_factory=list)
    defines: dict = field(default_factory=dict)
    manifest: Path | None = None

    def lint_options(self) -> dict:
        """Keyword options for lint.project.lint_fn(files, **opts) / lint_project({...})."""
        return {"top": self.top, "include_dirs": list(self.include_dirs),
                "defines": dict(self.defines), "sources": list(self.sources)}

    def write_to(self, dest, files: dict | None = None) -> Written:
        """Write the project to dest and return what is needed to build it.

        files optionally replaces the text of editable files (a patched copy). Keys that
        are not editable (testbenches) or not in the project are rejected.
        """
        texts = dict(self.files)
        for key, text in (files or {}).items():
            if key not in self.files:
                raise ValueError(f"unknown file {key!r}")
            if key not in self.editable:
                raise ValueError(f"{key!r} is not editable (testbench or unknown)")
            texts[key] = text
        dest = Path(dest)
        paths = {}
        for key, text in texts.items():
            p = dest / key
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")
            paths[key] = p
        return Written(dir=dest, paths=paths, sources=list(self.sources),
                       testbench=list(self.testbench), top=self.top,
                       testbench_top=self.testbench_top,
                       include_dirs=list(self.include_dirs), defines=dict(self.defines))


def _key(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        raise ValueError(f"{path} is outside the repo root {repo_root}") from None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _resolve(base: Path, rel: str, what: str) -> Path:
    if PurePosixPath(rel).is_absolute() or re.match(r"^[A-Za-z]:", rel):
        raise ValueError(f"{what} must be a relative path: {rel!r}")
    return (base / rel).resolve()


def parse_filelist(path: Path, _seen=None) -> dict:
    """Read a .f filelist: source paths, +incdir+, -I, +define+, -f. Paths are relative to the file."""
    path = Path(path).resolve()
    _seen = _seen or set()
    if path in _seen:
        raise ValueError(f"filelist includes itself: {path}")
    _seen = _seen | {path}
    out = {"sources": [], "include_dirs": [], "defines": {}}
    base = path.parent
    tokens = []
    for raw in _read(path).splitlines():
        line = _LINE_COMMENT.sub("", raw).split("#", 1)[0].strip()
        tokens += line.split()
    it = iter(tokens)
    for tok in it:
        if tok.startswith("+incdir+"):
            out["include_dirs"] += [(base / d).resolve() for d in tok[8:].split("+") if d]
        elif tok.startswith("+define+"):
            for d in tok[8:].split("+"):
                if d:
                    name, eq, value = d.partition("=")
                    out["defines"][name] = value if eq else None
        elif tok == "-I":
            out["include_dirs"].append((base / next(it)).resolve())
        elif tok.startswith("-I"):
            out["include_dirs"].append((base / tok[2:]).resolve())
        elif tok == "-f":
            sub = parse_filelist(base / next(it), _seen)
            out["sources"] += sub["sources"]
            out["include_dirs"] += sub["include_dirs"]
            out["defines"].update(sub["defines"])
        elif tok.startswith("-"):
            raise ValueError(f"{path.name}: unsupported filelist option {tok!r}")
        else:
            out["sources"].append((base / tok).resolve())
    return out


def _strip_comments(text: str) -> str:
    return _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))


def order_sources(texts: dict) -> list:
    """Order keys so that a file defining a package comes before files that use it.

    Stable: keys keep their given order unless a package dependency forces a move.
    Raises ValueError on a circular package dependency.
    """
    clean = {k: _strip_comments(t) for k, t in texts.items()}
    defined = {}
    for k, t in clean.items():
        for pkg in _PACKAGE.findall(t):
            defined.setdefault(pkg, k)
    deps = {k: {defined[p] for p in set(_PKG_USE.findall(t)) if p in defined} - {k}
            for k, t in clean.items()}
    order, left = [], list(texts)
    while left:
        for k in left:
            if deps[k] <= set(order):
                order.append(k)
                left.remove(k)
                break
        else:
            raise ValueError("circular package dependency among: " + ", ".join(left))
    return order


def _find_headers(repo_root, source_paths, include_dirs, texts) -> list:
    """Headers the design needs: everything in include dirs plus `include targets."""
    found = {}
    for d in include_dirs:
        for p in sorted(d.rglob("*")):
            if p.is_file() and p.suffix in HEADER_SUFFIXES:
                found[p.resolve()] = None
    for p in source_paths:
        for inc in _INCLUDE.findall(texts[p]):
            for base in [p.parent, *include_dirs]:
                cand = (base / inc).resolve()
                if cand.is_file():
                    found[cand] = None
                    break
    return list(found)


def _build(name, repo_root, manifest, src_paths, tb_paths, inc_dirs, defines, top, tb_top):
    for p in [*src_paths, *tb_paths]:
        if not p.is_file():
            raise FileNotFoundError(f"file listed in the project does not exist: {p}")
    seen = set()
    src_paths = [p for p in src_paths if not (p in seen or seen.add(p))]
    texts = {p: _read(p) for p in src_paths}
    keyed = {_key(p, repo_root): t for p, t in texts.items()}
    ordered = order_sources(keyed)
    header_paths = [h for h in _find_headers(repo_root, src_paths, inc_dirs, texts)
                    if h not in texts and h not in tb_paths]
    files = {k: keyed[k] for k in ordered}
    for h in header_paths:
        files[_key(h, repo_root)] = _read(h)
    tb_keys = []
    for p in tb_paths:
        k = _key(p, repo_root)
        files[k] = _read(p)
        tb_keys.append(k)
    headers = [_key(h, repo_root) for h in header_paths]
    return Project(
        name=name, repo_root=repo_root, files=files, sources=list(ordered), headers=headers,
        testbench=tb_keys, editable=list(ordered) + headers, top=top,
        testbench_top=tb_top, include_dirs=[_key(d, repo_root) for d in inc_dirs],
        defines=defines, manifest=manifest)


def _from_manifest(manifest: Path, repo_root: Path) -> Project:
    data = tomlmini.loads(_read(manifest))
    base = manifest.parent
    srcs, incs, defines = [], [], {}
    if data.get("filelist"):
        fl = parse_filelist(_resolve(base, data["filelist"], "filelist"))
        srcs += fl["sources"]
        incs += fl["include_dirs"]
        defines.update(fl["defines"])
    srcs += [_resolve(base, s, "sources entry") for s in data.get("sources", [])]
    incs += [_resolve(base, d, "include_dirs entry") for d in data.get("include_dirs", [])]
    for name, value in (data.get("defines") or {}).items():
        defines[name] = None if value is True else str(value)
    if not srcs:
        raise ValueError(f"{manifest}: no sources (set `sources` or `filelist`)")
    tbs = [_resolve(base, t, "testbench entry") for t in _as_list(data.get("testbench"))]
    tb_top = data.get("testbench_top") or (tbs[0].stem if tbs else None)
    name = data.get("name") or base.name
    return _build(name, repo_root, manifest, srcs, tbs, incs, defines, data.get("top"), tb_top)


def _as_list(v) -> list:
    return [] if v is None else [v] if isinstance(v, str) else list(v)


def _from_example(d: Path, repo_root: Path, variant: str, testbench: str | None) -> Project:
    """One-file layout: <d>/<variant>/<name>.v plus <d>/tb_<name>.v."""
    name = d.name
    rtl = d / variant / f"{name}.v"
    tb_name = testbench or f"tb_{name}"
    tb = d / f"{tb_name}.v"
    if not rtl.is_file():
        raise FileNotFoundError(f"no {variant} design at {rtl}")
    return _build(name, repo_root, None, [rtl], [tb] if tb.is_file() else [], [], {},
                  name, tb_name if tb.is_file() else None)


def load_project(path, variant: str = "buggy", testbench: str | None = None,
                 repo_root=None) -> Project:
    """Load a project.

    path: a veripilot.toml, a directory holding one, or an examples/<name> directory in the
    one-file layout. variant ("buggy" or "golden") and testbench (a name such as
    "tb_fifo_flaky") apply only to the one-file layout. File keys are relative to repo_root,
    which defaults to this repository (or the manifest's folder if it lies outside it).
    """
    p = Path(path).resolve()
    if p.is_dir() and (p / MANIFEST_NAME).is_file():
        p = p / MANIFEST_NAME
    if repo_root is None:
        anchor = p if p.is_dir() else p.parent
        repo_root = REPO_ROOT if REPO_ROOT in [anchor, *anchor.parents] else anchor
    repo_root = Path(repo_root).resolve()
    if p.is_file():
        return _from_manifest(p, repo_root)
    if p.is_dir():
        return _from_example(p, repo_root, variant, testbench)
    raise FileNotFoundError(path)
