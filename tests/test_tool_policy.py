import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.core.dispatcher import Caller, Dispatcher
from schneider_plc_rtu_mcp.core.paths import PathArg, XmlArg
from schneider_plc_rtu_mcp.core.registry import ONLINE_EFFECTS, Effect
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy


def guarded_dispatcher(policy, project_path=None):
    """A dispatcher over the real registry whose bodies must never run."""
    def refuse(*args, **kwargs):
        raise AssertionError("operation body reached")
    context = SimpleNamespace(policy=policy, ce=SimpleNamespace(_project_path=project_path,
                                                                 save_project=refuse, close_project=refuse,
                                                                 import_xml=refuse))
    return Dispatcher(load_operations(), policy, context)


class ToolPolicyTests(unittest.TestCase):
    def test_online_requires_both_full_profile_and_opt_in(self):
        for profile in ("inspect", "offline", "full"):
            for enabled in ("0", "1"):
                policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": profile, "CE_MCP_ENABLE_ONLINE": enabled})
                for effect in ONLINE_EFFECTS:
                    self.assertEqual(policy.allows_effect(effect), profile == "full" and enabled == "1")
                for op in load_operations():
                    if op.effect in ONLINE_EFFECTS:
                        self.assertEqual(policy.allows(op), profile == "full" and enabled == "1", op.name)

    def test_inspect_cannot_save_through_close(self):
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "inspect"})
        dispatcher = guarded_dispatcher(policy, project_path=str(Path.cwd() / "p.stu"))
        with self.assertRaisesRegex(ValueError, "cannot save"):
            dispatcher.invoke("close_project", {"save": True}, Caller.TOOL)

    def test_save_in_place_checks_write_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            policy = ToolPolicy({}, cwd=directory)
            dispatcher = guarded_dispatcher(policy, project_path=str(Path(directory).parent / "original.stu"))
            with self.assertRaisesRegex(ValueError, "WRITE_ROOTS"):
                dispatcher.invoke("save_project", {"path": ""}, Caller.TOOL)
            with self.assertRaisesRegex(ValueError, "explicit approved project path"):
                guarded_dispatcher(policy).invoke("save_project", {}, Caller.TOOL)

    def test_network_paths_rejected_before_resolving(self):
        policy = ToolPolicy({})
        for path in (r"\\server\share\project.stu", "//server/share/project.stu", "https://example.com/a"):
            with self.assertRaisesRegex(ValueError, "Network paths"):
                policy.check_path(path)

    def test_symlink_outside_root_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "allowed"
            root.mkdir()
            outside = Path(directory) / "outside.stu"
            outside.write_text("data")
            link = root / "project.stu"
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest("Symlink creation is unavailable")
            with self.assertRaisesRegex(ValueError, "READ_ROOTS"):
                ToolPolicy({}, cwd=root).check_path(link)

    def test_unknown_profile_fails_closed(self):
        with self.assertRaises(ValueError):
            ToolPolicy({"CE_MCP_TOOL_PROFILE": "typo"})

    def test_inline_vendor_documents_reject_external_entities(self):
        policy = ToolPolicy({})
        document = '<!DOCTYPE x [<!ENTITY external SYSTEM "file:///C:/secret.txt">]><x>&external;</x>'
        with self.assertRaisesRegex(ValueError, "DTD"):
            policy.check_arguments({"xml_content": XmlArg()}, {"xml_content": document})
        dispatcher = guarded_dispatcher(policy)
        for tool, field in (("import_xml", "xml_content"), ("validate_xml", "xml_content"),
                            ("set_dtm_dataset", "xml"), ("set_master_dtm_dataset", "xml"),
                            ("set_dtm_control_parameters", "xml"), ("create_remoteconnect_project", "settings_xso")):
            with self.subTest(tool=tool):
                self.assertEqual(dispatcher.registry.get(tool).markers[field], XmlArg())
        with self.assertRaisesRegex(ValueError, "DTD"):
            dispatcher.invoke("import_xml", {"kind": "section", "xml_content": document}, Caller.TOOL)

    def test_xso_is_validated_as_inline_xml_rather_than_a_path(self):
        op = load_operations().get("create_remoteconnect_project")
        ToolPolicy({}).check_arguments(op.markers, {"settings_xso": '<settings><value>1</value></settings>'})

    def test_bundle_siblings_are_checked_through_the_product_hook(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "allowed"
            root.mkdir()
            sibling = Path(directory) / "outside.stu"
            policy = ToolPolicy({}, cwd=root, bundle_members=lambda path: [path, str(sibling)])
            with self.assertRaisesRegex(ValueError, "READ_ROOTS"):
                policy.check_argument(PathArg(), str(root / "project.prj"))
            policy.check_argument(PathArg(), str(root / "notes.csv"))

    def test_save_and_export_paths_are_write_paths(self):
        registry = load_operations()
        self.assertEqual(registry.get("save_project").markers["path"], PathArg(write=True))
        self.assertEqual(registry.get("export_project").markers["path"], PathArg(write=True))
        self.assertEqual(registry.get("open_project").markers["path"], PathArg())
        self.assertEqual(registry.get("import_xml").markers["file_path"], PathArg(xml_file=True))

    def test_profiles_map_to_effect_sets(self):
        def effects(profile, online="0"):
            return ToolPolicy({"CE_MCP_TOOL_PROFILE": profile, "CE_MCP_ENABLE_ONLINE": online}).effects
        self.assertEqual(effects("inspect"), {Effect.READ, Effect.SESSION})
        offline = {Effect.READ, Effect.SESSION, Effect.EDIT_COPY, Effect.EDIT_SESSION, Effect.SAVE}
        self.assertEqual(effects("offline"), offline)
        self.assertEqual(effects("full"), offline)
        self.assertEqual(effects("full", "1"), offline | ONLINE_EFFECTS)
        self.assertEqual(effects("offline", "1"), offline)


if __name__ == "__main__":
    unittest.main()
