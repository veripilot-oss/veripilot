from types import SimpleNamespace

from llm import adapters, fixer


def fake_project():
    return SimpleNamespace(
        files={"rtl/top.v": "module top; endmodule\n", "tb/tb_top.v": "module tb_top; endmodule\n"},
        editable=["rtl/top.v"], sources=["rtl/top.v"], testbench=["tb/tb_top.v"],
        testbench_top="tb_top", include_dirs=["inc"], defines={"SIM": None},
        lint_options=lambda: {"top": "top", "include_dirs": ["inc"], "defines": {"SIM": None},
                              "sources": ["rtl/top.v"]})


def test_project_fns_pass_the_project_options_through():
    calls = {}

    def lint_impl(files, **opts):
        calls["lint"] = (dict(files), opts)
        return [("UNUSEDSIGNAL", "rtl/top.v", 1)]

    def test_impl(files, **opts):
        calls["test"] = (dict(files), opts)
        return "PASS"

    files, allowed, lint_fn, test_fn = adapters.project_fns(fake_project(), lint_impl=lint_impl, test_impl=test_impl)
    assert set(files) == {"rtl/top.v", "tb/tb_top.v"}
    assert allowed == ["rtl/top.v"]            # the testbench is never editable
    assert lint_fn(files) == [("UNUSEDSIGNAL", "rtl/top.v", 1)]
    assert calls["lint"][1] == {"top": "top", "include_dirs": ["inc"], "defines": {"SIM": None},
                                "sources": ["rtl/top.v"]}
    assert test_fn(files) == "PASS"
    assert calls["test"][1] == {"testbench": ["tb/tb_top.v"], "top": "tb_top", "include_dirs": ["inc"],
                                "defines": {"SIM": None}, "sources": ["rtl/top.v"]}


def test_project_fns_return_copies():
    proj = fake_project()
    files, allowed, *_ = adapters.project_fns(proj, lint_impl=lambda f, **o: [], test_impl=lambda f, **o: "PASS")
    files["x"] = "1"; allowed.append("y")
    assert "x" not in proj.files and "y" not in proj.editable


def test_todo_one_item_per_rule_with_build_blockers_first():
    warns = [("UNUSEDSIGNAL", "a.v", 3), ("BLKSEQ", "a.v", 20), ("WIDTHTRUNC", "b.v", 2),
             ("BLKSEQ", "a.v", 9), ("BLKANDNBLK", "a.v", 25)]
    todo = adapters.todo_from_lint(warns)
    assert [t["rule"] for t in todo] == ["BLKSEQ", "BLKANDNBLK", "UNUSEDSIGNAL", "WIDTHTRUNC"]
    assert todo[0] == {"rule": "BLKSEQ", "file": "a.v", "line": 9}


def test_project_fns_drive_the_fixer_end_to_end():
    text = "module top;\n  wire unused_w;\nendmodule\n"
    proj = fake_project()
    proj.files["rtl/top.v"] = text
    seen = {"fixed": False}

    def lint_impl(files, **o):
        return [] if "unused_w" not in files["rtl/top.v"] else [("UNUSEDSIGNAL", "rtl/top.v", 2)]

    def reply(prompt, **kw):
        return "--- a/rtl/top.v\n+++ b/rtl/top.v\n@@ -1,3 +1,2 @@\n module top;\n-  wire unused_w;\n endmodule\n"

    files, allowed, lint_fn, test_fn = adapters.project_fns(proj, lint_impl=lint_impl, test_impl=lambda f, **o: "PASS")
    final, atts = fixer.fix_all(adapters.todo_from_lint(lint_fn(files)), files, allowed,
                                lint_fn=lint_fn, test_fn=test_fn, complete_fn=reply)
    assert atts[0].verdict == "verified" and "unused_w" not in final["rtl/top.v"]
    assert final["tb/tb_top.v"] == files["tb/tb_top.v"]


def test_example_fns_leave_no_temp_folder_behind(tmp_path, monkeypatch):
    import tempfile
    from pathlib import Path
    made = []
    real = tempfile.TemporaryDirectory

    class Spy(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(Path(self.name))

    monkeypatch.setattr(adapters.tempfile, "TemporaryDirectory", Spy)
    monkeypatch.setattr(adapters.core, "lint_text", lambda text, work, name: [("BLKSEQ", 3)])
    monkeypatch.setattr(adapters.core, "_tb_of", lambda text, name, ex, work: "PASS")
    lint_fn, test_fn = adapters.example_fns("fifo", "examples/fifo/buggy/fifo.v")
    assert lint_fn({"examples/fifo/buggy/fifo.v": "x"}) == [("BLKSEQ", "examples/fifo/buggy/fifo.v", 3)]
    assert test_fn({"examples/fifo/buggy/fifo.v": "x"}) == "PASS"
    assert len(made) == 2 and not any(p.exists() for p in made)
