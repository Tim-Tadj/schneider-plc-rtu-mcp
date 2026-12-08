"""Code mode discovery: generated stubs, docs/API.md drift, search_api and describe_api.

Nothing here starts a worker or touches vendor code.
"""

import ast
import importlib.util
import sys
import unittest
from pathlib import Path

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.codemode import stubs
from schneider_plc_rtu_mcp.codemode.search import ApiIndex
from schneider_plc_rtu_mcp.core.dispatcher import SCRIPT_FORBIDDEN
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy

REPOSITORY = Path(__file__).resolve().parents[1]
GENERATOR = REPOSITORY / "tools" / "gen_api_doc.py"


def index_for(profile, online="0"):
    policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": profile, "CE_MCP_ENABLE_ONLINE": online})
    return ApiIndex(load_operations(), policy.allows, policy.profile)


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_api_doc", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StubGenerationTests(unittest.TestCase):
    def test_generation_is_deterministic_and_valid_python(self):
        first = stubs.generate(load_operations())
        second = stubs.generate(load_operations())
        self.assertEqual(first, second)
        self.assertEqual(list(first), list(stubs.SCRIPT_NAMESPACES))
        for top, text in first.items():
            with self.subTest(namespace=top):
                ast.parse(text)

    def test_every_script_operation_has_a_stub_with_effect(self):
        modules = stubs.generate(load_operations())
        for op in load_operations():
            top = op.name.split(".", 1)[0]
            if top not in stubs.SCRIPT_NAMESPACES:
                continue
            with self.subTest(op=op.name):
                self.assertIn(f"{op.name}. Effect: {op.effect.name}", modules[top])

    def test_plan_only_and_hidden_operations(self):
        modules = stubs.generate(load_operations())
        everything = "\n".join(modules.values())
        for op in load_operations():
            if op.effect in SCRIPT_FORBIDDEN:
                block = stubs.function_stub(op)
                self.assertIn("PLAN ONLY", block, op.name)
                if op.planner:
                    self.assertIn(op.planner, block)
        self.assertNotIn("tickets.commit", everything)
        self.assertNotIn("ce.ui.show.", everything)
        self.assertNotIn("ce.animation.open.", everything)

    def test_typed_return_models(self):
        ce = stubs.generate(load_operations())["ce"]
        self.assertIn("def list(name_filter: str = '', max_results: int = 200) -> VariableList:", ce)
        self.assertIn("class VariableList(TypedDict, total=False):", ce)
        self.assertIn("variables: list[Variable]", ce)
        self.assertIn("def open(path: ReadPath) -> ProjectOpened:", ce)
        rc = stubs.generate(load_operations())["rc"]
        self.assertIn("-> ConfigInventory:", rc)
        self.assertIn("-> ConfigExport:", rc)
        self.assertIn("-> TagValues:", stubs.generate(load_operations())["modbus"])

    def test_handle_methods(self):
        manifest = stubs.manifest(load_operations())
        methods = manifest["handles"]["RcProject"]["methods"]
        self.assertEqual(methods["inventory"], ["rc.config.inventory", "path"])
        self.assertEqual(methods["export"], ["rc.config.export", "source_path"])
        self.assertIn("class RcProject:", stubs.generate(load_operations())["rc"])
        self.assertIn("def inventory(self) -> ConfigInventory:", stubs.generate(load_operations())["rc"])

    def test_api_doc_matches_the_registry(self):
        expected = load_generator().generate()
        actual = (REPOSITORY / "docs" / "API.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertEqual(actual, expected, "docs/API.md is out of date; run tools/gen_api_doc.py")


class SearchTests(unittest.TestCase):
    def test_search_ranks_and_filters_by_profile(self):
        found = index_for("offline").search("list variables", detail="summary")
        self.assertEqual(found["results"][0]["name"], "ce.variables.list")
        self.assertIn("signature", found["results"][0])
        names = {item["name"] for item in index_for("inspect").search("variable", limit=100)["results"]}
        self.assertIn("ce.variables.list", names)
        self.assertNotIn("ce.variables.update", names)  # EDIT_SESSION is not in the inspect profile

    def test_plan_only_operations_are_marked(self):
        found = index_for("full", "1").search("transfer", detail="names", namespace="plc")
        by_name = {item["name"]: item for item in found["results"]}
        self.assertTrue(by_name["plc.transfer"]["plan_only"])
        self.assertEqual(by_name["plc.transfer"]["planner"], "plc.plan_transfer")
        self.assertNotIn("plan_only", by_name["plc.plan_transfer"])
        self.assertIn("commit_ticket", found["note"])
        self.assertEqual(index_for("full", "0").search("transfer", namespace="plc")["results"][0]["name"],
                         "plc.plan_transfer")

    def test_namespace_listing_and_unknown_namespace(self):
        listing = index_for("offline").search("", namespace="ws")
        self.assertEqual([item["name"] for item in listing["results"]], ["ws.append_rows", "ws.list", "ws.load_json", "ws.read_rows", "ws.save_json"])
        unknown = index_for("offline").search("x", namespace="ce.variabls")
        self.assertIn("ce.variables", unknown["suggestions"])
        full = index_for("offline").search("save json", detail="full")
        self.assertIn("def save_json(name: str, obj: Any) -> SavedData:", full["results"][0]["stub"])

    def test_describe(self):
        index = index_for("offline")
        text = index.describe(["ce.variables", "rc.config.export", "list_variables", "ce.variabels.lst",
                               "commit_ticket", "plc.transfer"])
        self.assertIn("class VariableList", text)
        self.assertIn("def export(source_path: ReadPath, output_path: WritePath", text)
        self.assertIn("# === ce.variables.list ===", text)  # legacy tool names resolve
        self.assertIn("Did you mean: ce.variables.list", text)
        self.assertIn("never for scripts", text)
        self.assertIn("not available in the offline profile", text)

    def test_overview(self):
        text = index_for("inspect").overview()
        self.assertIn("- ce (", text)
        self.assertIn("ws (", text)
        self.assertNotIn("sim (", text)  # every sim operation needs the full profile


class StatusAndSurfaceTests(unittest.TestCase):
    def test_status_reports_code_mode_and_dirty_session_until_saved(self):
        from types import SimpleNamespace

        from schneider_plc_rtu_mcp.api.session import get_status, save_project

        ctx = SimpleNamespace(ce=SimpleNamespace(get_status=lambda: {"session": "application open"},
                                                 save_project=lambda path: {"saved": path}),
                              tickets=None, code_mode=SimpleNamespace(status=lambda: {"executor": "subprocess"}),
                              session_dirty={"run_id": "r1", "reason": "script failed"})
        status = get_status(ctx)
        self.assertEqual(status["code_mode"], {"executor": "subprocess"})
        self.assertEqual(status["session_dirty"]["run_id"], "r1")
        save_project(ctx, "")
        self.assertNotIn("session_dirty", get_status(ctx))

    def test_surface_setting(self):
        from schneider_plc_rtu_mcp.core.settings import Settings
        from schneider_plc_rtu_mcp.mcp.app import build_server

        self.assertEqual(Settings.from_env({}).surface, "code")
        self.assertEqual(Settings.from_env({"SEMCP_SURFACE": " Classic "}).surface, "classic")
        with self.assertRaises(ValueError):
            build_server(Settings(surface="tools"))


if __name__ == "__main__":
    unittest.main()
