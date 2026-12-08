"""rc.workbook.inspect paging and shape, and ws.save_json / ws.append_rows limits (synthetic data only)."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from schneider_plc_rtu_mcp.api import ws
from schneider_plc_rtu_mcp.api.rc import inspect_remoteconnect_bulk_edit_workbook as inspect_op
from schneider_plc_rtu_mcp.core.settings import Settings
from schneider_plc_rtu_mcp.products.remoteconnect.workbook import BulkEditError, inspect_workbook


def _generator():
    path = Path(__file__).resolve().parents[1] / "tools" / "make_bulk_edit_workbook.py"
    spec = importlib.util.spec_from_file_location("make_bulk_edit_workbook", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InspectShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.path = str(_generator().write_workbook(Path(cls.directory.name) / "bulk.xls"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def call(self, **kwargs):
        return inspect_op(None, self.path, **kwargs)

    def test_without_sheet_is_a_compact_summary(self):
        result = self.call()
        self.assertEqual(len(result["sheets"]), 25)
        self.assertEqual(set(result["sheets"][0]), {"name", "row_count"})
        objects = [s for s in result["sheets"] if s["name"] == "(2) Objects"][0]
        self.assertEqual(objects["row_count"], 3)
        self.assertNotIn("selected", result)

    def test_include_schemas_gives_columns(self):
        result = self.call(include_schemas=True)
        self.assertIn("columns", result["sheets"][0])

    def test_sheet_returns_only_that_sheet(self):
        result = self.call(sheet_name="(2) Objects")
        self.assertNotIn("sheets", result)
        self.assertEqual(len(result["sheet_names"]), 25)
        selected = result["selected"]
        self.assertEqual((selected["name"], selected["row_count"], len(selected["rows"])), ("(2) Objects", 3, 3))
        self.assertIsNone(selected["next_offset"])
        self.assertEqual(selected["rows"][0]["ObjName"], "DEMO_DI1")

    def test_paging_with_offset_and_next_offset(self):
        first = self.call(sheet_name="(2) Objects", limit=2)["selected"]
        self.assertEqual([r["ObjName"] for r in first["rows"]], ["DEMO_DI1", "DEMO_AI1"])
        self.assertEqual(first["next_offset"], 2)
        second = self.call(sheet_name="(2) Objects", limit=2, offset=first["next_offset"])["selected"]
        self.assertEqual([r["ObjName"] for r in second["rows"]], ["DEMO_DO1"])
        self.assertIsNone(second["next_offset"])
        beyond = self.call(sheet_name="(2) Objects", offset=50)["selected"]
        self.assertEqual((beyond["rows"], beyond["next_offset"]), ([], None))

    def test_columns_filter(self):
        selected = self.call(sheet_name="(2) Objects", columns=["ObjName", "ModbusRegister"])["selected"]
        self.assertEqual([c["field"] for c in selected["columns"]], ["ObjName", "ModbusRegister"])
        self.assertEqual(set(selected["rows"][1]), {"ObjName", "ModbusRegister"})
        with self.assertRaisesRegex(ValueError, "Unknown column"):
            self.call(sheet_name="(2) Objects", columns=["Nope"])

    def test_errors(self):
        with self.assertRaisesRegex(ValueError, "Sheet not found"):
            self.call(sheet_name="missing")
        with self.assertRaisesRegex(ValueError, "offset"):
            self.call(sheet_name="(2) Objects", offset=-1)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.call(limit=5001)

    def test_internal_callers_keep_full_schemas(self):
        result = inspect_workbook(self.path, limit=0)
        self.assertEqual(len(result["sheets"]), 25)
        self.assertIn("columns", result["sheets"][0])
        with self.assertRaises(BulkEditError):
            inspect_workbook(self.path, offset=-1)


class WorkspaceDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ctx = SimpleNamespace(settings=Settings(tool_profile="offline", workspace=self.temp.name))

    def env(self, value):
        return patch.dict(os.environ, {"SEMCP_WS_MAX_BYTES": value})

    def test_default_cap_is_50_mb(self):
        with patch.dict(os.environ, clear=False):
            os.environ.pop("SEMCP_WS_MAX_BYTES", None)
            self.assertEqual(ws.max_bytes(), 50 * 1024 * 1024)
        big = {"rows": ["x" * 100] * 80000}  # about 8 MB, over the old 5 MB cap
        self.assertGreater(ws.save_json(self.ctx, "big", big)["bytes"], 5 * 1024 * 1024)

    def test_cap_from_environment(self):
        with self.env("200"):
            self.assertEqual(ws.max_bytes(), 200)
            ws.save_json(self.ctx, "small", {"a": 1})
            with self.assertRaisesRegex(ValueError, "limited to 200 bytes"):
                ws.save_json(self.ctx, "large", {"a": "x" * 500})
        for bad in ("zero", "0", "-5"):
            with self.env(bad), self.assertRaisesRegex(ValueError, "SEMCP_WS_MAX_BYTES"):
                ws.max_bytes()

    def test_append_and_read_rows(self):
        out = ws.append_rows(self.ctx, "table", [{"id": 1}, {"id": 2}])
        self.assertEqual((out["rows"], out["path"]), (2, "data/table.jsonl"))
        self.assertEqual(ws.append_rows(self.ctx, "table.jsonl", [{"id": 3}])["rows"], 3)
        page = ws.read_rows(self.ctx, "table", offset=1, limit=1)
        self.assertEqual(page, {"rows": [{"id": 2}], "offset": 1, "next_offset": 2, "total": 3})
        self.assertIsNone(ws.read_rows(self.ctx, "table", offset=2)["next_offset"])
        self.assertEqual(ws.append_rows(self.ctx, "table", [{"id": 9}], replace=True)["rows"], 1)
        self.assertEqual(ws.read_rows(self.ctx, "table")["rows"], [{"id": 9}])
        self.assertEqual(ws.list_data(self.ctx), [])
        self.assertEqual(ws.list_data(self.ctx, tables=True), ["table"])

    def test_append_rows_validation_and_cap(self):
        with self.assertRaisesRegex(ValueError, "list of objects"):
            ws.append_rows(self.ctx, "t", [1])
        with self.assertRaisesRegex(ValueError, "letters, digits"):
            ws.append_rows(self.ctx, "../t", [{"a": 1}])
        with self.assertRaisesRegex(ValueError, "No saved rows"):
            ws.read_rows(self.ctx, "absent")
        with self.env("60"):
            ws.append_rows(self.ctx, "t", [{"a": "x" * 20}])
            with self.assertRaisesRegex(ValueError, "limited to 60 bytes"):
                ws.append_rows(self.ctx, "t", [{"a": "y" * 40}])
            self.assertEqual(ws.read_rows(self.ctx, "t")["total"], 1)


if __name__ == "__main__":
    unittest.main()
