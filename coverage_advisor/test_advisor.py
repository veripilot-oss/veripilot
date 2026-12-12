import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from coverage_advisor.advisor import (
    parse_annotated_coverage,
    parse_multi_file_coverage,
    is_declaration_line,
    update_results_json,
    run_project_coverage,
)
from coverage_advisor.stimulus_advisor import extract_uncovered_context


TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def validate_results_doc(doc: dict) -> list[str]:
    """Lightweight stdlib validator mirroring tests/test_results_schema.py."""
    errs = []
    if not isinstance(doc, dict):
        return ["top level must be an object"]
    if doc.get("schema_version") != 1:
        errs.append("schema_version must be 1")
    run = doc.get("run")
    if not isinstance(run, dict):
        errs.append("run is required")
    else:
        if not TS_PATTERN.match(run.get("started_at", "")):
            errs.append("run.started_at must be UTC ISO 8601")
    cov = doc.get("coverage")
    if cov:
        if not TS_PATTERN.match(cov.get("generated_at", "")):
            errs.append("coverage.generated_at must be UTC ISO 8601")
        designs = cov.get("designs")
        if not isinstance(designs, list):
            errs.append("coverage.designs must be a list")
        else:
            for i, d in enumerate(designs):
                if not isinstance(d.get("design"), str):
                    errs.append(f"designs[{i}].design must be str")
                lp = d.get("line_percent")
                if not isinstance(lp, (int, float)) or not (0 <= lp <= 100):
                    errs.append(f"designs[{i}].line_percent invalid")
    return errs


class TestCoverageAdvisor(unittest.TestCase):
    def test_is_declaration_line(self):
        self.assertTrue(is_declaration_line("input wire reset,"))
        self.assertTrue(is_declaration_line("output wire [7:0] data_out,"))
        self.assertTrue(is_declaration_line("wire clk;"))
        self.assertTrue(is_declaration_line("reg [15:0] counter;"))
        self.assertTrue(is_declaration_line("localparam IDLE=2'b00;"))
        self.assertTrue(is_declaration_line("module fifo;"))
        self.assertTrue(is_declaration_line("endmodule"))
        self.assertTrue(is_declaration_line("// comments"))
        self.assertFalse(is_declaration_line("state <= IDLE;"))
        self.assertFalse(is_declaration_line("if (start) begin"))
        self.assertFalse(is_declaration_line("assign done = (state == DONE);"))

    def test_parse_annotated_coverage(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            repo_root = tmp_path
            examples_dir = repo_root / "examples" / "fifo" / "golden"
            examples_dir.mkdir(parents=True, exist_ok=True)
            rtl_file = examples_dir / "fifo.v"
            annotated_dir = repo_root / "annotated"
            annotated_dir.mkdir(parents=True, exist_ok=True)
            annotated_file = annotated_dir / "fifo.v"

            content = (
                " 000005 module fifo;\n"
                "%000000   input wire reset,\n"  # should be filtered as declaration
                "%000000   reg error_flag;\n"   # should be filtered as declaration
                " 000010   always @(posedge clk) begin\n"
                "######     state <= NEXT;\n"     # uncovered statement/branch
                " 000002   end\n"
                "endmodule\n"
            )
            annotated_file.write_text(content, encoding="utf-8")

            pct, uncovered = parse_annotated_coverage(annotated_dir, rtl_file, repo_root=repo_root)
            self.assertGreater(pct, 0)
            self.assertEqual(len(uncovered), 1)
            self.assertEqual(uncovered[0]["line"], 5)
            self.assertEqual(uncovered[0]["file"], "examples/fifo/golden/fifo.v")
            self.assertIn("state <= NEXT;", uncovered[0]["code"])

    def test_update_results_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            res_file = Path(tmpdir) / "results" / "results.json"
            coverage_summary = {
                "fifo": {"covered_percent": 100.0, "uncovered": []},
                "spi": {"covered_percent": 88.0, "uncovered": [{"file": "examples/spi/golden/spi.v", "line": 40, "kind": "line", "code": "foo"}]}
            }
            update_results_json(coverage_summary, res_file)
            self.assertTrue(res_file.exists())

            doc = json.loads(res_file.read_text(encoding="utf-8"))
            errs = validate_results_doc(doc)
            self.assertEqual(errs, [])
            self.assertIn("coverage", doc)
            self.assertEqual(len(doc["coverage"]["designs"]), 2)
            self.assertEqual(doc["coverage"]["designs"][0]["design"], "fifo")
            self.assertEqual(doc["coverage"]["designs"][0]["line_percent"], 100.0)

    def test_update_results_json_corrupt_file_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            res_file = Path(tmpdir) / "results" / "results.json"
            res_file.parent.mkdir(parents=True, exist_ok=True)
            # Write invalid JSON content
            res_file.write_text("{ corrupt json content", encoding="utf-8")

            coverage_summary = {"fifo": {"covered_percent": 100.0, "uncovered": []}}
            with self.assertRaises(RuntimeError) as ctx:
                update_results_json(coverage_summary, res_file)
            self.assertIn("Cannot update corrupt", str(ctx.exception))

        with tempfile.TemporaryDirectory() as tmpdir:
            res_file = Path(tmpdir) / "results" / "results.json"
            res_file.parent.mkdir(parents=True, exist_ok=True)
            # Write non-dict JSON content (e.g. JSON array)
            res_file.write_text("[1, 2, 3]", encoding="utf-8")

            coverage_summary = {"fifo": {"covered_percent": 100.0, "uncovered": []}}
            with self.assertRaises(RuntimeError) as ctx:
                update_results_json(coverage_summary, res_file)
            self.assertIn("Cannot update corrupt", str(ctx.exception))

    def test_parse_annotated_coverage_prefixes_and_zero_hits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ann_dir = Path(tmpdir) / "annotated"
            ann_dir.mkdir()
            src_file = Path(tmpdir) / "design.v"
            ann_file = ann_dir / "design.v"
            ann_file.write_text(
                "\n".join([
                    " 000015   a <= 1;",
                    "%000005   b <= 2;",
                    "~000003   c <= 3;",
                    "%000000   d <= 4;",
                    " ######   e <= 5;",
                    "%000000   input wire clk,",
                ]) + "\n",
                encoding="utf-8",
            )
            pct, uncovered = parse_annotated_coverage(ann_dir, src_file, repo_root=Path(tmpdir))
            self.assertEqual(pct, 60.0)
            self.assertEqual([u["line"] for u in uncovered], [4, 5])

    def test_parse_multi_file_coverage_reports_file_per_missed_line(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ann_dir = root / "annotated"
            ann_dir.mkdir()
            (ann_dir / "uart_tx.v").write_text(
                "\n".join([
                    " 000010   tx_busy <= 1'b1;",
                    "%000000   tx_err  <= 1'b1;",
                ]) + "\n",
                encoding="utf-8",
            )
            (ann_dir / "uart_rx.v").write_text(
                "\n".join([
                    " 000005   rx_valid <= 1'b1;",
                    " 000005   rx_data  <= shift;",
                    " ######   rx_overrun <= 1'b1;",
                ]) + "\n",
                encoding="utf-8",
            )
            sources = {
                "rtl/uart_tx.v": root / "rtl" / "uart_tx.v",
                "rtl/uart_rx.v": root / "rtl" / "uart_rx.v",
            }
            pct, uncovered, per_file = parse_multi_file_coverage(ann_dir, sources)
            # 3 covered out of 5 points = 60.0%
            self.assertEqual(pct, 60.0)
            self.assertEqual(len(uncovered), 2)
            self.assertEqual(uncovered[0]["file"], "rtl/uart_tx.v")
            self.assertEqual(uncovered[0]["line"], 2)
            self.assertEqual(uncovered[1]["file"], "rtl/uart_rx.v")
            self.assertEqual(uncovered[1]["line"], 3)
            self.assertEqual(per_file["rtl/uart_tx.v"]["covered_percent"], 50.0)
            self.assertEqual(per_file["rtl/uart_rx.v"]["covered_percent"], 66.67)

            ctx = extract_uncovered_context(uncovered)
            self.assertIn("rtl/uart_tx.v Line 2:", ctx)
            self.assertIn("rtl/uart_rx.v Line 3:", ctx)

    def test_run_project_coverage_multi_file_reports_files(self):
        import subprocess

        seen_cmds = []

        def fake_run(cmd, cwd=None, capture_output=None, text=None, timeout=None):
            seen_cmds.append(list(cmd))
            cmd_str = " ".join(str(x) for x in cmd)
            if "--coverage" in cmd_str:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "--annotate" in cmd_str:
                ann_dir = Path(cmd[cmd.index("--annotate") + 1])
                (ann_dir / "tx.v").write_text(" 000004   a <= 1;\n%000000   b <= 0;\n", encoding="utf-8")
                (ann_dir / "rx.v").write_text(" 000002   c <= 1;\n", encoding="utf-8")
                (ann_dir / "tb_uart.v").write_text("%000000   tb_missed <= 1;\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 0, "PASS\n", "")

        project = {
            "name": "uart",
            "files": {
                "inc/defs.vh": "`define W 8\n",
                "rtl/pkg.sv": "package pkg; endpackage\n",
                "rtl/tx.v": "module tx; endmodule\n",
                "rtl/rx.v": "module rx; endmodule\n",
                "tb/tb_uart.v": "module tb_uart; endmodule\n",
            },
            "sources": ["rtl/pkg.sv", "rtl/tx.v", "rtl/rx.v"],
            "include_dirs": ["inc"],
            "defines": {"W": "8"},
            "top": "uart_top",
            "testbench_top": "tb_uart",
            "testbench": ["tb/tb_uart.v"],
        }
        with patch("coverage_advisor.advisor.subprocess.run", side_effect=fake_run):
            rep = run_project_coverage(project)

        self.assertEqual(rep["name"], "uart")
        # 2 covered of 3 points across rtl/tx.v and rtl/rx.v (tb_uart.v excluded)
        self.assertEqual(rep["covered_percent"], 66.67)
        self.assertEqual(len(rep["uncovered"]), 1)
        self.assertEqual(rep["uncovered"][0]["file"], "rtl/tx.v")
        self.assertEqual(rep["uncovered"][0]["line"], 2)
        self.assertIn("-Iinc", seen_cmds[0])
        self.assertIn("+define+W=8", seen_cmds[0])
        self.assertIn("--coverage", seen_cmds[0])
        self.assertEqual(seen_cmds[0][seen_cmds[0].index("--top-module") + 1], "tb_uart")


if __name__ == "__main__":
    unittest.main()
