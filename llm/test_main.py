"""python -m llm: argument handling and the offline paths (no model, no Verilator)."""

from __future__ import annotations

import json

import pytest

from llm import __main__ as cli


def test_needs_exactly_one_of_project_or_benchmark():
    with pytest.raises(SystemExit):
        cli.main([])
    with pytest.raises(SystemExit):
        cli.main(["--project", "x", "--benchmark"])


def test_design_and_bug_go_with_benchmark():
    with pytest.raises(SystemExit):
        cli.main(["--project", "x", "--design", "fifo"])


def test_unknown_benchmark_names_exit_2(capsys):
    assert cli.main(["--benchmark", "--design", "nope"]) == 2
    assert cli.main(["--benchmark", "--bug", "nope"]) == 2
    assert "unknown benchmark" in capsys.readouterr().err


def test_results_merge_keeps_other_designs(tmp_path):
    out = tmp_path / "results.json"
    out.write_text(json.dumps({"schema_version": 1, "run": {"id": "x", "started_at": "t", "verilator_version": "5.034"},
                               "autofix": {"generated_at": "t", "attempts": [
                                   {"design": "fifo", "rule": "BLKSEQ", "file": "f.v", "line": 1, "before": "a", "after": "b", "verified": True},
                                   {"design": "uart", "rule": "LATCH", "file": "u.v", "line": 2, "before": "a", "after": "b", "verified": True}]},
                               "lint": {"warnings": []}}), encoding="utf-8")
    new = [{"design": "fifo", "rule": "WIDTHTRUNC", "file": "f.v", "line": 9, "before": "c", "after": "d", "verified": False}]
    cli._merge_results(out, "fifo", new)
    doc = json.loads(out.read_text(encoding="utf-8"))
    rows = doc["autofix"]["attempts"]
    assert [(r["design"], r["rule"]) for r in rows] == [("uart", "LATCH"), ("fifo", "WIDTHTRUNC")]
    assert doc["schema_version"] == 1 and doc["lint"] == {"warnings": []}


def test_project_without_a_key_changes_nothing_and_says_so(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    files = {"rtl/a.v": "module a; always @(posedge c) r = r + 1; endmodule\n"}
    proj = SimpleNamespace(name="demo", files=files, editable=["rtl/a.v"])
    import core
    monkeypatch.setattr(core, "load_project", lambda path, variant="buggy": proj)
    monkeypatch.setattr(cli.project, "_fns", lambda p, li, ti: (dict(files), ["rtl/a.v"],
                        lambda f: [("BLKSEQ", "rtl/a.v", 1)], lambda f: "FAIL"))
    monkeypatch.setattr(cli.project.client, "complete", lambda prompt, **k: None)
    monkeypatch.setattr(cli.project.fixer.client, "complete", lambda prompt, **k: None)
    out = tmp_path / "out"
    code = cli.main(["--project", "x", "--out", str(out)])
    text = capsys.readouterr().out
    assert code == 1 and "Nothing was changed" in text and not out.exists()


def test_category_filter_selects_only_lint_or_only_functional():
    _, lint = cli._benchmark_bugs(None, None, "lint")
    _, func = cli._benchmark_bugs(None, None, "functional")
    assert len(lint) == 24 and all(b["category"] == "lint" for b in lint)
    assert len(func) == 12 and all(b["category"] == "functional" for b in func)
    with pytest.raises(SystemExit):
        cli.main(["--project", "x", "--category", "lint"])


def test_benchmark_tries_only_the_bugs_own_rule_unless_asked(monkeypatch, capsys, tmp_path):
    seen = []
    monkeypatch.setattr(cli.project, "fix_project",
                        lambda proj, rules=None, **k: seen.append((proj.name, rules)) or
                        {"design": proj.name, "status": "nothing to fix", "attempts": [], "declined": [], "rules_before": []})
    base = ["--benchmark", "--design", "fifo", "--benchmark-out", str(tmp_path / "o.json")]
    cli.main(base + ["--bug", "fifo-lint-blkseq"])
    cli.main(base + ["--bug", "fifo-lint-blkseq", "--all-warnings"])
    cli.main(base + ["--bug", "fifo-lint-blkseq", "--rules", "LATCH"])
    cli.main(base + ["--bug", "fifo-func-full-offbyone"])
    assert [r for _, r in seen] == [["BLKSEQ"], None, ["LATCH"], []]


def test_benchmark_stops_when_the_quota_is_used_up_and_says_not_run(monkeypatch, capsys, tmp_path):
    calls = []

    def fake(proj, rules=None, **k):
        calls.append(proj.name)
        cli.client.quota_hit, cli.client.last_error = True, "HTTP 429 requests per day"
        return {"design": proj.name, "status": "nothing to fix", "attempts": [], "declined": [], "rules_before": []}

    monkeypatch.setattr(cli.project, "fix_project", fake)
    out = tmp_path / "o.json"
    cli.main(["--benchmark", "--category", "lint", "--benchmark-out", str(out)])
    cli.client.quota_hit, cli.client.last_error = False, ""
    assert len(calls) == 1
    assert "quota is used up" in capsys.readouterr().out
    summary = json.loads(out.read_text(encoding="utf-8"))["summary"]
    assert summary["bugs"] == 1 and summary["not_run"] == 23
