import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.core.dispatcher import SCRIPT_FORBIDDEN, Caller, Dispatcher
from schneider_plc_rtu_mcp.core.errors import (
    ArgumentError,
    ExecutionError,
    OperationError,
    PolicyError,
    UnknownOperationError,
)
from schneider_plc_rtu_mcp.core.journal import Journal
from schneider_plc_rtu_mcp.core.paths import ReadPath, WritePath, XmlText
from schneider_plc_rtu_mcp.core.registry import TICKETED_EFFECTS, Effect, Registry, operation
from schneider_plc_rtu_mcp.core.tool_policy import PROFILE_EFFECTS, ToolPolicy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from golden_profiles import PROFILE_TOOLS  # noqa: E402

PROFILES = {"inspect": ("inspect", "0"), "offline": ("offline", "0"),
            "full": ("full", "0"), "full+online": ("full", "1")}
ONLINE = {Effect.ONLINE_READ, Effect.SIMULATOR, Effect.PHYSICAL}


def policy_for(profile, online="0", root=None):
    return ToolPolicy({"CE_MCP_TOOL_PROFILE": profile, "CE_MCP_ENABLE_ONLINE": online}, cwd=root)


def synthetic_registry(calls):
    """One operation per effect, plus typed-path and failing operations."""
    registry = Registry()
    for effect in Effect:
        def body(ctx, value: int = 0, _effect=effect) -> dict:
            """Record the call."""
            calls.append(_effect)
            return {"effect": _effect.value, "value": value}
        operation(f"test.effects.{effect.value}", effect, registry=registry)(body)

    @operation("test.paths.copy", Effect.EDIT_COPY, registry=registry)
    def copy(ctx, source_path: ReadPath, output_path: WritePath = "") -> dict:
        """Copy a file."""
        calls.append("copy")
        return {"ok": True}

    @operation("test.xml.load", Effect.EDIT_SESSION, registry=registry)
    def load(ctx, xml: XmlText = "") -> dict:
        """Load XML."""
        calls.append("xml")
        return {"ok": True}

    @operation("test.fail.value", Effect.READ, registry=registry)
    def fail(ctx) -> dict:
        """Fail."""
        raise ValueError("bad input")

    @operation("test.slow.run", Effect.READ, registry=registry)
    def slow(ctx, label: str) -> dict:
        """Slow."""
        calls.append(label + ":start")
        time.sleep(0.05)
        calls.append(label + ":end")
        return {}

    return registry


class DispatcherMatrixTests(unittest.TestCase):
    def test_effect_profile_caller_matrix(self):
        for label, (profile, online) in PROFILES.items():
            policy = policy_for(profile, online)
            for effect in Effect:
                for caller in Caller:
                    with self.subTest(profile=label, effect=effect.name, caller=caller.name):
                        calls = []
                        dispatcher = Dispatcher(synthetic_registry(calls), policy)
                        expected = effect in PROFILE_EFFECTS[profile] or (online == "1" and effect in ONLINE)
                        if caller is Caller.SCRIPT and effect in SCRIPT_FORBIDDEN:
                            expected = False
                        # PHYSICAL and SIMULATOR run only through a confirmed ticket.
                        if effect in TICKETED_EFFECTS:
                            expected = False
                        name = f"test.effects.{effect.value}"
                        if expected:
                            self.assertEqual(dispatcher.invoke(name, {"value": 3}, caller)["value"], 3)
                            self.assertEqual(calls, [effect])
                        else:
                            with self.assertRaises(PolicyError):
                                dispatcher.invoke(name, {"value": 3}, caller)
                            self.assertEqual(calls, [])

    def test_scripts_never_reach_physical_or_simulator_operations(self):
        registry = load_operations()
        forbidden = [op for op in registry if op.effect in SCRIPT_FORBIDDEN]
        self.assertTrue(forbidden)

        def refuse(*args, **kwargs):
            raise AssertionError("vendor or equipment reached")
        context = SimpleNamespace(ce=SimpleNamespace(), mb=SimpleNamespace())
        for name in ("start_simulator", "stop_simulator", "plc_transfer", "plc_command"):
            setattr(context.ce, name, refuse)
        context.mb.write_one = refuse
        for online in ("0", "1"):
            dispatcher = Dispatcher(registry, policy_for("full", online), context)
            for op in forbidden:
                with self.subTest(op=op.name, online=online):
                    self.assertFalse(dispatcher.allowed(op, Caller.SCRIPT))
                    with self.assertRaisesRegex(PolicyError, "Scripts may never|Scripts cannot|disabled"):
                        dispatcher.invoke(op.name, {}, Caller.SCRIPT)
        # The server is headless: no operation drives the vendor desktop window.
        self.assertFalse({"ce.ui.show", "ce.animation.open"} & {op.name for op in registry})

    def test_online_read_needs_online_opt_in_for_scripts(self):
        calls = []
        name = f"test.effects.{Effect.ONLINE_READ.value}"
        with self.assertRaisesRegex(PolicyError, "SEMCP_ENABLE_ONLINE"):
            Dispatcher(synthetic_registry(calls), policy_for("full", "0")).invoke(name, {}, Caller.SCRIPT)
        Dispatcher(synthetic_registry(calls), policy_for("full", "1")).invoke(name, {}, Caller.SCRIPT)
        self.assertEqual(calls, [Effect.ONLINE_READ])


class ProfileGoldenTests(unittest.TestCase):
    def test_allowed_tool_sets_match_v020(self):
        registry = load_operations()
        # 91 before Phase 4, which adds 5 plans, 3 commit-only executors and commit_ticket;
        # Phase 5 adds the three script-only workspace operations (ws.*); Phase 6 drops
        # the two GUI-only operations (show_ui, open_animation_table). Phase 7 adds
        # rc.project.stage, rc.workbook.diff, two read-back plans and their two
        # commit-only executors, modbus.read_objects and ws.append_rows/read_rows.
        self.assertEqual(len(registry), 110)
        for (profile, online), expected in PROFILE_TOOLS.items():
            with self.subTest(profile=profile, online=online):
                dispatcher = Dispatcher(registry, policy_for(profile, "1" if online else "0"))
                allowed = {op.tool_name for op in dispatcher.allowed_operations(Caller.TOOL) if op.classic}
                self.assertEqual(allowed, expected)

    def test_every_operation_keeps_its_legacy_tool_name(self):
        registry = load_operations()
        expected = PROFILE_TOOLS[("full", True)]
        classic = [op for op in registry if op.classic]
        self.assertEqual({op.tool_name for op in classic}, expected)
        for op in classic:
            self.assertIsNotNone(op.tool, op.name)
        for op in registry:
            self.assertTrue(op.name.split(".")[0] in {"session", "ce", "rc", "plc", "sim", "modbus", "tickets", "ws"},
                            op.name)
        # Commit-only executors and script-only operations have no classic tool.
        self.assertEqual(sorted(op.name for op in registry if not op.classic),
                         ["modbus.read_objects",
                          "rc.online.comm_set", "rc.online.download", "rc.online.read_config",
                          "rc.online.read_identity", "rc.online.write_config",
                          "ws.append_rows", "ws.list", "ws.load_json", "ws.read_rows", "ws.save_json"])


class DispatcherBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.calls = []
        self.journal = Journal.for_workspace(self.root)
        self.dispatcher = Dispatcher(synthetic_registry(self.calls), policy_for("full", "0", self.root),
                                     journal=self.journal)

    def journal_lines(self):
        files = list((self.root / ".semcp" / "journal").glob("*.jsonl"))
        if not files:
            return []
        return [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]

    def test_unknown_operation_lists_nearest_matches(self):
        with self.assertRaises(UnknownOperationError) as caught:
            self.dispatcher.invoke("test.paths.cpy", {}, Caller.SCRIPT)
        self.assertIn("test.paths.copy", str(caught.exception))
        self.assertEqual(self.journal_lines()[-1]["ok"], False)
        with self.assertRaises(UnknownOperationError) as caught:
            Dispatcher(load_operations(), policy_for("full")).invoke("ce.variables.lst", {}, Caller.SCRIPT)
        self.assertIn("ce.variables.list", caught.exception.suggestions)

    def test_arguments_are_bound_and_validated(self):
        self.assertEqual(self.dispatcher.invoke("test.effects.read", {"value": "4"}, Caller.SCRIPT)["value"], 4)
        with self.assertRaises(ArgumentError):
            self.dispatcher.invoke("test.effects.read", {"value": "four"}, Caller.SCRIPT)
        with self.assertRaises(ArgumentError):
            self.dispatcher.invoke("test.effects.read", {"unknown": 1}, Caller.SCRIPT)
        with self.assertRaises(ArgumentError):
            self.dispatcher.invoke("test.paths.copy", {}, Caller.TOOL)
        self.assertIsInstance(ArgumentError("x"), ValueError)

    def test_typed_paths_are_checked_against_roots(self):
        inside = str(self.root / "a.csv")
        outside = str(self.root.parent / "outside.csv")
        self.dispatcher.invoke("test.paths.copy", {"source_path": inside, "output_path": inside}, Caller.SCRIPT)
        with self.assertRaisesRegex(PolicyError, "READ_ROOTS"):
            self.dispatcher.invoke("test.paths.copy", {"source_path": outside}, Caller.SCRIPT)
        with self.assertRaisesRegex(PolicyError, "WRITE_ROOTS"):
            self.dispatcher.invoke("test.paths.copy", {"source_path": inside, "output_path": outside}, Caller.TOOL)
        with self.assertRaisesRegex(PolicyError, "DTD"):
            self.dispatcher.invoke("test.xml.load", {"xml": '<!DOCTYPE x []><x/>'}, Caller.SCRIPT)
        self.assertEqual(self.calls, ["copy"])

    def test_errors_keep_classic_behaviour_and_are_structured_for_scripts(self):
        with self.assertRaisesRegex(ValueError, "bad input") as caught:
            self.dispatcher.invoke("test.fail.value", {}, Caller.TOOL)
        self.assertNotIsInstance(caught.exception, OperationError)
        with self.assertRaises(ExecutionError) as caught:
            self.dispatcher.invoke("test.fail.value", {}, Caller.SCRIPT)
        self.assertIsInstance(caught.exception.__cause__, ValueError)
        self.assertEqual(Dispatcher.structured(caught.exception),
                         {"code": "failed", "op": "test.fail.value", "message": "ValueError: bad input",
                          "details": {"type": "ValueError"}})

    def test_every_call_is_journalled(self):
        self.dispatcher.invoke("test.effects.edit_session", {"value": 1}, Caller.TOOL)
        with self.assertRaises(PolicyError):
            self.dispatcher.invoke("test.effects.physical", {}, Caller.TOOL)
        lines = self.journal_lines()
        self.assertEqual([(line["op"], line["ok"], line["mutation"], line["caller"]) for line in lines], [
            ("test.effects.edit_session", True, True, "tool"),
            ("test.effects.physical", False, True, "tool"),
        ])
        self.assertEqual(lines[0]["effect"], "edit_session")
        self.assertIn("PolicyError", lines[1]["error"])

    def test_calls_are_serialised(self):
        threads = [threading.Thread(target=self.dispatcher.invoke, args=("test.slow.run", {"label": label}, Caller.TOOL))
                   for label in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        first, second = self.calls[0][0], self.calls[2][0]
        self.assertEqual(self.calls, [f"{first}:start", f"{first}:end", f"{second}:start", f"{second}:end"])


if __name__ == "__main__":
    unittest.main()
