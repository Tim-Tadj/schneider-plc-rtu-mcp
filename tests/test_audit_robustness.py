"""Audit export verification, partial-export detection, phases and options (all with fakes)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from schneider_plc_rtu_mcp.products.remoteconnect import audit as audit_module
from schneider_plc_rtu_mcp.products.remoteconnect.audit import (
    ExportInconsistentError,
    audit_remoteconnect_bundle,
    compare_export_counts,
    partial_export_errors,
)

MODULE = "schneider_plc_rtu_mcp.products.remoteconnect.audit"
SEMANTICS = {"objects": {("Point", "Analog", "T_SPx70_REAL", "", "")}, "data_logs": [],
             "modbus_scanners": [], "dnp_points": []}


def export_result(counts, digest="a"):
    return {"ok": True, "sheet_row_counts": counts, "export_sha256": digest,
            "native": {"export_attempts": [{"attempt": 1, "bytes": 10}, {"attempt": 2, "bytes": 10}]}}


def fake_logic():
    logic = Mock()
    logic.open_project.return_value = {"opened": "copy"}
    logic.list_variables.return_value = {"total_variables": 1, "variables": [{"name": "Point", "type": "T_SPx70_REAL"}]}
    logic.export_xml.return_value = {"xml": "<VariablesExchangeFile/>"}
    logic.get_project_structure.return_value = {"tasks": [{"name": "MAST", "sections": [{"name": "A"}, {"name": "B"}]}]}
    logic.read_section.return_value = {"task": "MAST", "section": "A", "xml": "Point := 1;"}
    logic.build_project.return_value = {"build_state": "built_ok"}
    return logic


class ExportComparisonTests(unittest.TestCase):
    def test_equal_counts_have_no_differences(self):
        self.assertEqual(compare_export_counts({"a": 3, "b": 4}, {"a": 3, "b": 4}), [])

    def test_row_and_sheet_differences_are_reported(self):
        found = compare_export_counts({"(2) Objects": 1883, "x": 1}, {"(2) Objects": 1168, "y": 2})
        self.assertEqual({d["sheet"] for d in found}, {"(2) Objects", "x", "y"})

    def test_unresolved_object_reference_means_partial_export(self):
        issues = {"issues": [{"kind": "unresolved_reference", "relationship": "browser_object",
                              "target_table": "(2) Objects", "value": n} for n in range(6)]}
        errors = partial_export_errors(issues)
        self.assertEqual(errors[0]["kind"], "partial_export_suspected")
        self.assertEqual(partial_export_errors({"issues": [{"kind": "duplicate_key"}]}), [])
        self.assertEqual(partial_export_errors({"issues": []}), [])


class AuditRunTests(unittest.TestCase):
    def run_audit(self, exports, *, relationships=None, clock=None, **options):
        events = []
        logic = fake_logic()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prj = root / "project.PRJ"
            prj.write_bytes(b"configuration")
            (root / "project.stu").write_bytes(b"logic")
            export = Mock(side_effect=exports)
            with patch(f"{MODULE}.ControlExpertBridge", return_value=logic), \
                    patch(f"{MODULE}.export_configuration", export), \
                    patch(f"{MODULE}.inspect_workbook", return_value={"sheets": [{"name": "(2) Objects", "row_count": 1}]}), \
                    patch(f"{MODULE}.inspect_relationships", return_value=relationships or {"ok": True, "issues": []}), \
                    patch(f"{MODULE}.configuration_semantics", return_value=SEMANTICS):
                kwargs = {"on_event": events.append, **options}
                if clock is not None:
                    kwargs["clock"] = clock
                report = audit_remoteconnect_bundle(str(prj), **kwargs)
        return report, events, logic, export

    def test_two_matching_exports_pass_and_report_counts_and_timings(self):
        report, events, logic, export = self.run_audit([export_result({"(2) Objects": 1883}),
                                                        export_result({"(2) Objects": 1883})])
        self.assertTrue(report["ok"])
        self.assertEqual(export.call_count, 2)
        self.assertEqual(report["native_export"]["sheet_row_counts"], {"(2) Objects": 1883})
        self.assertTrue(report["native_export"]["verification"]["sheet_row_counts_match"])
        self.assertTrue(report["native_export"]["verification"]["byte_identical"])
        self.assertTrue(report["audit_valid"])
        for phase in ("export", "export_verify", "relationships", "logic_open", "sections", "rebuild"):
            self.assertIn(phase, report["timings"])
        self.assertIn("total", report["timings"])

    def test_differing_exports_fail_loudly(self):
        with self.assertRaises(ExportInconsistentError) as caught:
            self.run_audit([export_result({"(2) Objects": 1168}), export_result({"(2) Objects": 1883})])
        self.assertIn("disagree", str(caught.exception))

    def test_phase_events_are_started_then_finished_in_order(self):
        _, events, _, _ = self.run_audit([export_result({"s": 1}), export_result({"s": 1})])
        phases = [(e["phase"], e["status"]) for e in events if e.get("type") == "audit_phase"]
        self.assertEqual(phases[0], ("export", "started"))
        self.assertLess(phases.index(("export", "finished")), phases.index(("rebuild", "started")))
        self.assertIn(("sections", "progress"), phases)
        self.assertEqual(phases[-1], ("rebuild", "finished"))

    def test_failed_phase_emits_failed_event(self):
        events = []
        with self.assertRaises(ExportInconsistentError):
            with patch(f"{MODULE}.export_configuration", side_effect=[export_result({"s": 1}), export_result({"s": 2})]),                     patch(f"{MODULE}.inspect_workbook", return_value={"sheets": []}):
                with tempfile.TemporaryDirectory() as directory:
                    prj = Path(directory) / "p.PRJ"
                    prj.write_bytes(b"x")
                    (Path(directory) / "p.stu").write_bytes(b"y")
                    audit_remoteconnect_bundle(str(prj), on_event=events.append)
        self.assertEqual([(e["phase"], e["status"]) for e in events][-1], ("export_verify", "failed"))

    def test_skip_options_skip_sections_and_rebuild(self):
        report, events, logic, _ = self.run_audit([export_result({"s": 1})] * 2, read_sections=False, rebuild_logic=False)
        logic.read_section.assert_not_called()
        logic.build_project.assert_not_called()
        self.assertEqual(report["skipped"], ["sections", "rebuild"])
        self.assertNotIn("sections", report["timings"])
        self.assertFalse(report["synchronization"]["sections_read"])
        self.assertEqual([w for w in report["warnings"] if w.get("kind") == "object_not_referenced_in_logic"], [])
        statuses = {(e["phase"], e["status"]) for e in events}
        self.assertIn(("sections", "skipped"), statuses)
        self.assertIn(("rebuild", "skipped"), statuses)

    def test_defaults_read_sections_and_rebuild(self):
        report, _, logic, _ = self.run_audit([export_result({"s": 1})] * 2)
        self.assertEqual(logic.read_section.call_count, 2)
        logic.build_project.assert_called_once_with(True)
        self.assertEqual(report["skipped"], [])

    def test_verify_export_can_be_disabled(self):
        report, _, _, export = self.run_audit([export_result({"s": 1})], verify_export=False)
        self.assertEqual(export.call_count, 1)
        self.assertFalse(report["native_export"]["verification"]["performed"])

    @staticmethod
    def browser_dangling(count, checked=20):
        return {"ok": False,
                "relationships": [{"name": "browser_object", "checked": checked, "unresolved": count}],
                "issues": [{"kind": "unresolved_reference", "relationship": "browser_object",
                            "target_table": "(2) Objects", "value": n, "row": n} for n in range(count)]}

    def test_many_dangling_browser_references_invalidate_the_audit(self):
        report, _, _, _ = self.run_audit([export_result({"s": 1})] * 2, relationships=self.browser_dangling(8))
        self.assertFalse(report["ok"])
        self.assertFalse(report["audit_valid"])
        self.assertFalse(report["verification_complete"])
        self.assertEqual(report["errors"][0]["kind"], "partial_export_suspected")
        self.assertFalse(report["native_export"]["valid"])
        self.assertIn("completeness_note", report["native_export"])

    def test_few_or_small_share_browser_references_stay_ordinary_findings(self):
        for relationships in (self.browser_dangling(2), self.browser_dangling(5, checked=1000)):
            report, _, _, _ = self.run_audit([export_result({"s": 1})] * 2, relationships=relationships)
            self.assertTrue(report["audit_valid"])
            self.assertNotIn("partial_export_suspected", [e["kind"] for e in report["errors"]])
            self.assertFalse(report["ok"])  # still reported as relationship findings

    def test_legacy_datalog_dangling_reference_does_not_invalidate_the_audit(self):
        relationships = {"ok": False, "relationships": [],
                         "issues": [{"kind": "unresolved_reference", "relationship": "legacy_data_log_object",
                                     "table": "(28) Legacy DLOG", "field": f"Field{n}", "value": "Stale",
                                     "row": 3, "target_table": "(2) Objects"} for n in range(1, 9)]}
        self.assertEqual(partial_export_errors(relationships), [])
        report, _, _, _ = self.run_audit([export_result({"s": 1})] * 2, relationships=relationships)
        self.assertTrue(report["audit_valid"])
        self.assertTrue(report["verification_complete"])
        self.assertEqual({e["kind"] for e in report["errors"]}, {"unresolved_reference"})

    def test_nullable_object_relationships_are_not_truncation_evidence(self):
        issues = [{"kind": "unresolved_reference", "relationship": "physical_io_object",
                   "target_table": "(2) Objects", "value": n} for n in range(50)]
        self.assertEqual(partial_export_errors({"issues": issues, "relationships": []}), [])

    def test_clock_drives_timings(self):
        ticks = iter(range(0, 1000, 2))
        report, _, _, _ = self.run_audit([export_result({"s": 1})] * 2, clock=lambda: next(ticks))
        self.assertEqual(report["timings"]["export"], 2)


if __name__ == "__main__":
    unittest.main()
