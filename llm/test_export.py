import shutil
import subprocess

import pytest

from llm import export

ORIG = {"rtl/a.v": "module a;\n  assign x = 1;\nendmodule\n", "rtl/b.v": "module b;\nendmodule\n"}
FINAL = {"rtl/a.v": "module a;\n  assign x = 2;\nendmodule\n", "rtl/b.v": ORIG["rtl/b.v"]}


def test_only_changed_files_are_in_the_patch():
    assert export.changed_paths(ORIG, FINAL) == ["rtl/a.v"]
    p = export.combined_patch(ORIG, FINAL)
    assert "--- a/rtl/a.v" in p and "+++ b/rtl/a.v" in p
    assert "rtl/b.v" not in p and "-  assign x = 1;" in p and "+  assign x = 2;" in p


def test_nothing_changed_gives_no_patch(tmp_path):
    assert export.combined_patch(ORIG, ORIG) == ""
    assert export.write_patch(ORIG, ORIG, tmp_path / "x.patch") is None
    assert not (tmp_path / "x.patch").exists()


def test_write_patch_creates_parent_dirs(tmp_path):
    dest = export.write_patch(ORIG, FINAL, tmp_path / "out" / "fix.patch")
    assert dest.read_text(encoding="utf-8").startswith("--- a/rtl/a.v")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_patch_applies_with_git_apply(tmp_path, eol):
    orig = {k: v.replace("\n", eol) for k, v in ORIG.items()}
    final = {k: v.replace("\n", eol) for k, v in FINAL.items()}
    for k, v in orig.items():
        f = tmp_path / k
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(v.encode())
    patch = export.write_patch(orig, final, tmp_path / "fix.patch")
    r = subprocess.run(["git", "apply", "--check", str(patch)],
                       cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run(["git", "apply", str(patch)], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "rtl/a.v").read_bytes().decode() == final["rtl/a.v"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_patch_for_file_without_final_newline(tmp_path):
    orig, final = {"a.v": "module a;\nendmodule"}, {"a.v": "module a2;\nendmodule"}
    (tmp_path / "a.v").write_bytes(orig["a.v"].encode())
    patch = export.write_patch(orig, final, tmp_path / "fix.patch")
    r = subprocess.run(["git", "apply", str(patch)], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "a.v").read_bytes().decode() == final["a.v"]


def _disk(tmp_path, files):
    for k, v in files.items():
        f = tmp_path / k
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(v.encode())


def test_apply_to_dir_writes_changed_files_only(tmp_path):
    _disk(tmp_path, ORIG)
    assert export.apply_to_dir(ORIG, FINAL, tmp_path) == {"rtl/a.v": "written"}
    assert (tmp_path / "rtl/a.v").read_text() == FINAL["rtl/a.v"]
    assert (tmp_path / "rtl/b.v").read_text() == ORIG["rtl/b.v"]


def test_apply_to_dir_refuses_when_disk_changed(tmp_path):
    _disk(tmp_path, ORIG)
    (tmp_path / "rtl/a.v").write_text("module a; // edited\nendmodule\n")
    with pytest.raises(ValueError, match="changed on disk"):
        export.apply_to_dir(ORIG, FINAL, tmp_path)
    assert "edited" in (tmp_path / "rtl/a.v").read_text()


def test_apply_to_dir_is_all_or_nothing(tmp_path):
    orig = {"a.v": "A\n", "b.v": "B\n"}
    final = {"a.v": "A2\n", "b.v": "B2\n"}
    _disk(tmp_path, {"a.v": "A\n", "b.v": "B changed\n"})
    with pytest.raises(ValueError):
        export.apply_to_dir(orig, final, tmp_path)
    assert (tmp_path / "a.v").read_text() == "A\n"


def test_apply_to_dir_missing_file_and_unsafe_paths(tmp_path):
    with pytest.raises(ValueError, match="not on disk"):
        export.apply_to_dir(ORIG, FINAL, tmp_path)
    for bad in ("../x.v", "/abs/x.v", "a\\b.v"):
        with pytest.raises(ValueError, match="unsafe"):
            export.apply_to_dir({bad: "x\n"}, {bad: "y\n"}, tmp_path)


def test_apply_preserves_crlf(tmp_path):
    orig, final = {"a.v": "x\r\ny\r\n"}, {"a.v": "x\r\nz\r\n"}
    _disk(tmp_path, orig)
    export.apply_to_dir(orig, final, tmp_path)
    assert (tmp_path / "a.v").read_bytes() == b"x\r\nz\r\n"
