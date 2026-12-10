"""Online identity and configuration read-back, and the workbook diff.

Fakes only: the native bridge is replaced by a recording fake, no process is
started, no vendor software runs and no device is contacted.
"""

import copy
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.core.confirm import Confirmation
from schneider_plc_rtu_mcp.core.dispatcher import Caller, Dispatcher
from schneider_plc_rtu_mcp.core.errors import ExecutionError, PolicyError
from schneider_plc_rtu_mcp.core.registry import TICKETED_EFFECTS, Effect
from schneider_plc_rtu_mcp.core.tickets import ConfirmationDeclined
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy
from schneider_plc_rtu_mcp.products.remoteconnect import online_read
from schneider_plc_rtu_mcp.products.remoteconnect.config_diff import diff_workbooks
from schneider_plc_rtu_mcp.products.remoteconnect.native.client import (
    BridgeResponse,
    BridgeTimeoutError,
    NativeBridgeError,
)
from schneider_plc_rtu_mcp.products.remoteconnect.workbook import BulkEditError


def _generator():
    path = Path(__file__).resolve().parents[1] / "tools" / "make_bulk_edit_workbook.py"
    spec = importlib.util.spec_from_file_location("make_bulk_edit_workbook", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def accept(ticket):
    return Confirmation(True, "test")


def decline(ticket):
    return Confirmation(False, "test", "declined")


class FakeBridge:
    """Records invocations; answers with a canned result or raises a canned error."""

    def __init__(self, result=None, error=None, writes=None, stu=None):
        self.result, self.error, self.writes, self.stu = result or {}, error, writes, stu
        self.calls = []

    def invoke(self, verb, args, *, dialogs=None, timeout_s=0, on_event=None, request_id=None):
        self.calls.append({"verb": verb, "args": dict(args), "timeout_s": timeout_s, "dialogs": tuple(dialogs or ())})
        if self.error is not None:
            raise self.error
        if self.writes is not None:
            Path(args["project"]).write_bytes(self.writes)
        if self.stu is not None:
            Path(args["project"]).with_suffix(".STU").write_bytes(self.stu)
        return BridgeResponse(request_id="r1", result=dict(self.result), events=[{"event": "online"}], exit_code=0)


PROBE_OK = {"ok": True, "mode": "probe", "went_offline": True, "online_transfer": "BothUploadAndDownload",
            "device_after_online": {"DeviceType": "SCADAPack 474", "DeviceCurrentFirmwareVersion": "9.9.0"},
            "device_after_15s": {"DeviceType": "SCADAPack 474", "DeviceCurrentFirmwareVersion": "9.9.1",
                                 "DeviceCurrentBootloaderVersion": "1.2", "SerialNumber": "SN-0001"}}
READ_OK = {"ok": True, "mode": "read", "read_result": "ok"}


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        self.project = self.root / "Site.PRJ"
        self.project.write_bytes(b"<Project original/>")
        (self.root / "Site.STU").write_bytes(b"logic")

    def dispatcher(self, bridge, *, profile="full", online="1"):
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": profile, "CE_MCP_ENABLE_ONLINE": online,
                             "CE_MCP_READ_ROOTS": str(self.root), "CE_MCP_WRITE_ROOTS": str(self.out)}, cwd=self.root)
        context = SimpleNamespace(native_bridge=lambda: bridge)
        return Dispatcher(load_operations(), policy, context)

    def run_ticket(self, bridge, planner, args, *, caller=Caller.TOOL, confirm=accept, dispatcher=None):
        """Plan, then commit with confirmation, as commit_ticket does. Returns the executor's result."""
        dispatcher = dispatcher or self.dispatcher(bridge)
        before = len(bridge.calls)
        ticket = dispatcher.invoke(planner, args, caller)
        self.assertEqual(len(bridge.calls), before, "planning must not reach the bridge")
        return dispatcher.commit(ticket["ticket_id"], Caller.TOOL, confirm=confirm)["result"]


class ClassificationTests(Base):
    def test_planners_and_executors(self):
        registry = load_operations()
        for planner, executor in (("rc.online.plan_read_identity", "rc.online.read_identity"),
                                  ("rc.online.plan_read_config", "rc.online.read_config")):
            plan, op = registry.get(planner), registry.get(executor)
            self.assertIs(plan.effect, Effect.READ)
            self.assertEqual(plan.min_profile, "full")
            self.assertIs(op.effect, Effect.PHYSICAL)  # the registry allows planners only on PHYSICAL
            self.assertIn(op.effect, TICKETED_EFFECTS)
            self.assertEqual(op.planner, planner)
            self.assertFalse(op.classic)
            self.assertNotIn("dialogs", plan.signature.parameters)
        self.assertIs(registry.get("rc.workbook.diff").effect, Effect.READ)
        # The plan-only probe is kept for compatibility and never contacts the device.
        self.assertIs(registry.get("rc.online.probe").effect, Effect.ONLINE_READ)

    def test_path_typing(self):
        registry = load_operations()
        for name in ("rc.online.plan_read_config", "rc.online.read_config"):
            markers = registry.get(name).markers
            for field in ("output_path", "workbook_path", "logic_output_path"):
                self.assertTrue(markers[field].write, (name, field))
        self.assertFalse(registry.get("rc.online.plan_read_config").markers["project_path"].write)
        diff = registry.get("rc.workbook.diff").markers
        self.assertFalse(diff["left_path"].write or diff["right_path"].write)

    def test_executors_are_unreachable_without_a_ticket(self):
        bridge = FakeBridge(PROBE_OK)
        d = self.dispatcher(bridge)
        calls = (("rc.online.read_identity", {}),
                 ("rc.online.read_config", {"output_path": str(self.out / "x.prj")}))
        for name, args in calls:
            for caller in (Caller.TOOL, Caller.SCRIPT):
                with self.subTest(name=name, caller=caller), self.assertRaises((PolicyError, ExecutionError)):
                    d.invoke(name, args, caller)
        self.assertEqual(bridge.calls, [])

    def test_scripts_may_plan_but_not_commit(self):
        bridge = FakeBridge(PROBE_OK)
        d = self.dispatcher(bridge)
        ticket = d.invoke("rc.online.plan_read_identity", {"project_path": str(self.project),
                                                           "target": "192.0.2.10"}, Caller.SCRIPT)
        self.assertEqual((ticket["op"], ticket["effect"], ticket["state"]), ("rc.online.read_identity", "physical",
                                                                              "pending"))
        with self.assertRaises((PolicyError, ExecutionError)):
            d.invoke("commit_ticket", {"ticket_id": ticket["ticket_id"]}, Caller.SCRIPT)
        self.assertEqual(bridge.calls, [])

    def test_planning_needs_the_online_profile(self):
        bridge = FakeBridge(PROBE_OK)
        for profile in ("inspect", "offline"):
            with self.subTest(profile=profile), self.assertRaises(PolicyError):
                self.dispatcher(bridge, profile=profile).invoke(
                    "rc.online.plan_read_identity", {"project_path": str(self.project), "target": "192.0.2.10"},
                    Caller.TOOL)
        # Without the online opt-in a plan can be made but not committed.
        d = self.dispatcher(bridge, online="0")
        ticket = d.invoke("rc.online.plan_read_identity", {"project_path": str(self.project),
                                                           "target": "192.0.2.10"}, Caller.TOOL)
        with self.assertRaises(Exception):
            d.commit(ticket["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(bridge.calls, [])


class TicketTests(Base):
    PLAN = "rc.online.plan_read_identity"

    def args(self, **extra):
        return {"project_path": str(self.project), "target": "192.0.2.10:20001", "dnp3_address": 7, **extra}

    def test_planner_returns_a_ticket_with_hashes_and_target(self):
        bridge = FakeBridge(PROBE_OK)
        ticket = self.dispatcher(bridge).invoke(self.PLAN, self.args(), Caller.TOOL)
        plan = ticket["details"]["plan"]
        self.assertEqual((ticket["op"], ticket["effect"], ticket["state"]), ("rc.online.read_identity", "physical",
                                                                              "pending"))
        self.assertEqual(ticket["target"], {"protocol": "TCP", "host": "192.0.2.10", "port": 20001, "dnp3_address": 7})
        self.assertEqual(len(plan["project"]["sha256"]), 2)
        self.assertEqual(ticket["files"], plan["project"]["sha256"])
        self.assertEqual((plan["mode"], plan["plan_id"]), ("probe", ticket["ticket_id"]))
        self.assertEqual(bridge.calls, [])

    def test_declined_confirmation_never_reaches_the_bridge(self):
        bridge = FakeBridge(PROBE_OK)
        d = self.dispatcher(bridge)
        ticket = d.invoke(self.PLAN, self.args(), Caller.TOOL)
        with self.assertRaises(ConfirmationDeclined):
            d.commit(ticket["ticket_id"], Caller.TOOL, confirm=decline)
        self.assertEqual(bridge.calls, [])

    def test_project_changed_after_planning_is_refused(self):
        bridge = FakeBridge(PROBE_OK)
        d = self.dispatcher(bridge)
        ticket = d.invoke(self.PLAN, self.args(), Caller.TOOL)
        self.project.write_bytes(b"<Project changed/>")
        with self.assertRaises(Exception):
            d.commit(ticket["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(bridge.calls, [])

    def test_invalid_inputs_are_refused_at_planning(self):
        for extra in ({"target": "999.1.1.1"}, {"dnp3_address": 70000}, {"dialogs": [{"answer": "yes"}]}):
            with self.subTest(extra=extra), self.assertRaises((ValueError, ExecutionError)):
                self.dispatcher(FakeBridge()).invoke(self.PLAN, self.args(**extra), Caller.TOOL)
        with self.assertRaises((ValueError, ExecutionError)):
            self.dispatcher(FakeBridge()).invoke(self.PLAN, self.args(project_path=str(self.root / "missing.prj")),
                                                 Caller.TOOL)

    def test_caller_dialog_rules_are_never_given_to_the_bridge(self):
        bridge = FakeBridge(PROBE_OK)
        d = self.dispatcher(bridge)
        ticket = d.invoke(self.PLAN, self.args(), Caller.TOOL, dialogs=[{"caption": "Anything", "answer": "yes"}])
        self.assertEqual(ticket["expected_dialogs"], [])
        d.commit(ticket["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(list(bridge.calls[0]["dialogs"]), [])


class ModeGuardTests(Base):
    def test_only_read_only_modes_reach_the_bridge(self):
        bridge = FakeBridge(PROBE_OK, writes=b"<P/>")
        self.run_ticket(bridge, "rc.online.plan_read_identity", {"project_path": str(self.project),
                                                                 "target": "192.0.2.10"})
        bridge.result = READ_OK
        self.run_ticket(bridge, "rc.online.plan_read_config", {
            "project_path": str(self.project), "target": "192.0.2.10", "output_path": str(self.out / "m.prj")})
        self.assertEqual([(c["verb"], c["args"]["mode"]) for c in bridge.calls], [("online", "probe"), ("online", "read")])
        for mode in ("write", "download", "WRITE", None):
            bridge.calls.clear()
            with self.subTest(mode=mode), self.assertRaises(online_read.PlanError):
                online_read._invoke(bridge, {"project": "x", "mode": mode})
            self.assertEqual(bridge.calls, [])

    def test_module_has_no_ticket_authority(self):
        text = Path(online_read.__file__).read_text(encoding="utf-8")
        source = text.split('"""', 2)[2]  # skip the module docstring, which names these on purpose
        for word in ("_online_exec", "CommitAuthority", "execute_plan", "'write'", '"write"', '"download"', '"comm'):
            self.assertNotIn(word, source)

    def test_serial_number_needs_a_serial_number_name(self):
        info = {"SerialPortMode": "RS232", "SerialBaudRate": "9600"}
        self.assertIsNone(online_read.device_identity({"device_after_15s": info})["serial_number"])
        info["DeviceSerialNumber"] = "A1"
        self.assertEqual(online_read.device_identity({"device_after_15s": info})["serial_number"], "A1")


class ProbeTests(Base):
    def invoke(self, bridge, **extra):
        args = {"project_path": str(self.project), "target": "192.0.2.10:20001", "dnp3_address": 7, **extra}
        return self.run_ticket(bridge, "rc.online.plan_read_identity", args)

    def test_success_returns_identity_and_stages_a_copy(self):
        bridge = FakeBridge(PROBE_OK)
        result = self.invoke(bridge)
        self.assertTrue(result["ok"])
        identity = result["identity"]
        self.assertEqual((identity["model"], identity["firmware"], identity["bootloader"], identity["serial_number"]),
                         ("SCADAPack 474", "9.9.1", "1.2", "SN-0001"))
        self.assertIsNone(identity["logic_status"])
        call = bridge.calls[0]
        self.assertEqual((call["verb"], call["args"]["mode"]), ("online", "probe"))
        self.assertEqual(call["args"]["address"], {"protocol": "TCP", "host": "192.0.2.10", "port": 20001,
                                                   "dnp3_address": 7})
        self.assertNotEqual(Path(call["args"]["project"]), self.project)
        self.assertEqual(self.project.read_bytes(), b"<Project original/>")

    def test_serial_absent_is_none(self):
        native = {**PROBE_OK, "device_after_15s": {"DeviceType": "SCADAPack 474"}}
        self.assertIsNone(self.invoke(FakeBridge(native))["identity"]["serial_number"])

    def test_connection_failure_is_reported_not_raised(self):
        error = NativeBridgeError("bridge failed (online_failed): refused", code="online_failed",
                                  detail={"x": 1})
        result = self.invoke(FakeBridge(error=error))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "online_failed")

    def test_not_online_result(self):
        result = self.invoke(FakeBridge({"ok": False, "error": "not_online"}))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "not_online")
        self.assertNotIn("identity", result)

    def test_timeout(self):
        result = self.invoke(FakeBridge(error=BridgeTimeoutError("exceeded", code="timeout")))
        self.assertEqual((result["ok"], result["error"]["code"]), (False, "timeout"))


class ReadBackTests(Base):
    def invoke(self, bridge, **extra):
        args = {"project_path": str(self.project), "target": "192.0.2.10", "output_path": str(self.out / "rb.prj"),
                **extra}
        return self.run_ticket(bridge, "rc.online.plan_read_config", args)

    def test_success_publishes_new_prj_and_leaves_source(self):
        bridge = FakeBridge(READ_OK, writes=b"<Project from device/>")
        result = self.invoke(bridge, skip_firmware_check=True)
        self.assertTrue(result["ok"])
        self.assertEqual((self.out / "rb.prj").read_bytes(), b"<Project from device/>")
        self.assertEqual(self.project.read_bytes(), b"<Project original/>")
        self.assertFalse(result["source_modified"])
        call = bridge.calls[0]
        self.assertEqual((call["verb"], call["args"]["mode"], call["args"]["skip_firmware_check"]),
                         ("online", "read", True))
        self.assertNotEqual(Path(call["args"]["project"]), self.project)
        # Only the read's own "Read ... successful." notice is answered, and only with OK.
        self.assertEqual(list(call["dialogs"]), list(online_read.READ_DIALOGS))
        self.assertEqual([rule.answer for rule in call["dialogs"]], ["ok"])

    def test_read_success_notice_is_the_only_dialog_answered(self):
        rule = online_read.READ_SUCCESS
        pattern = re.compile(rule.text, re.IGNORECASE)
        self.assertTrue(pattern.search("Read configuration and Logic successful."))
        for text in ("Write configuration and logic successful.", "Unable to read from device.",
                     "Read configuration and Logic successful. Overwrite the project?"):
            self.assertIsNone(pattern.search(text), text)

    def test_read_plan_lists_the_builtin_rule_and_ignores_caller_rules(self):
        bridge = FakeBridge(READ_OK, writes=b"<P/>")
        d = self.dispatcher(bridge)
        ticket = d.invoke("rc.online.plan_read_config", {"project_path": str(self.project), "target": "192.0.2.10",
                                                         "output_path": str(self.out / "rb.prj")},
                          Caller.TOOL, dialogs=[{"caption": "Anything", "answer": "yes"}])
        self.assertEqual(ticket["expected_dialogs"], [online_read.READ_SUCCESS.to_wire()])
        d.commit(ticket["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(list(bridge.calls[0]["dialogs"]), list(online_read.READ_DIALOGS))

    def test_workbook_export_runs_offline_on_the_new_prj(self):
        bridge = FakeBridge(READ_OK, writes=b"<Project from device/>")
        target = self.out / "rb.xls"
        exported = {"output": str(target), "sheet_row_counts": {"(20) Ethernet Ports": 2}}
        with patch.object(online_read, "export_configuration", return_value=exported) as export:
            result = self.invoke(bridge, workbook_path=str(target))
        export.assert_called_once()
        self.assertEqual(export.call_args.args[0], str(self.out / "rb.prj"))
        self.assertEqual(list(export.call_args.kwargs["dialogs"]), [])
        self.assertEqual((result["workbook"], result["sheet_row_counts"]), (str(target), exported["sheet_row_counts"]))

    def test_workbook_failure_keeps_the_prj(self):
        bridge = FakeBridge(READ_OK, writes=b"<P/>")
        with patch.object(online_read, "export_configuration", side_effect=NativeBridgeError("boom")):
            result = self.invoke(bridge, workbook_path=str(self.out / "rb.xls"))
        self.assertTrue(result["ok"])
        self.assertIn("boom", result["workbook_error"])
        self.assertTrue((self.out / "rb.prj").is_file())

    def test_changed_stu_is_published_only_on_request(self):
        stu = self.root / "Site.STU"
        bridge = FakeBridge(READ_OK, writes=b"<P/>", stu=b"logic from device")
        result = self.invoke(bridge)
        self.assertTrue(result["stu_changed_in_scratch"])
        self.assertIsNone(result["logic_output"])
        self.assertEqual(list(self.out.glob("*.stu")), [])
        result = self.invoke(bridge, output_path=str(self.out / "rb2.prj"), logic_output_path=str(self.out / "rb2.stu"))
        self.assertEqual(result["logic_output"], str(self.out / "rb2.stu"))
        self.assertEqual((self.out / "rb2.stu").read_bytes(), b"logic from device")
        self.assertEqual(stu.read_bytes(), b"logic")
        # An unchanged STU is not published.
        result = self.invoke(FakeBridge(READ_OK, writes=b"<P/>"), output_path=str(self.out / "rb3.prj"),
                             logic_output_path=str(self.out / "rb3.stu"))
        self.assertFalse(result["stu_changed_in_scratch"])
        self.assertFalse((self.out / "rb3.stu").exists())

    def test_connection_failure_and_timeout_write_nothing(self):
        for error, code in ((NativeBridgeError("refused", code="online_failed"), "online_failed"),
                            (BridgeTimeoutError("slow", code="timeout"), "timeout")):
            with self.subTest(code=code):
                result = self.invoke(FakeBridge(error=error))
                self.assertEqual((result["ok"], result["error"]["code"], result["output"]), (False, code, None))
        self.assertEqual(list(self.out.iterdir()), [])

    def test_failed_or_timed_out_read_publishes_nothing(self):
        for native, code in (({"ok": False, "read_result": "failed", "read_error": "X"}, "failed"),
                             ({"ok": False, "read_result": "timeout"}, "timeout"),
                             ({"ok": False, "error": "not_online"}, "not_online")):
            with self.subTest(code=code):
                result = self.invoke(FakeBridge(native, writes=b"<partial/>", stu=b"x"),
                                     logic_output_path=str(self.out / "p.stu"))
                self.assertEqual((result["ok"], result["error"]["code"]), (False, code))
        self.assertEqual(list(self.out.iterdir()), [])

    def test_output_rules_are_checked_at_planning(self):
        (self.out / "exists.prj").write_bytes(b"old")
        cases = [{"output_path": str(self.out / "exists.prj")}, {"output_path": str(self.out / "x.txt")},
                 {"workbook_path": str(self.out / "x.csv")}, {"logic_output_path": str(self.out / "x.txt")},
                 {"output_path": str(self.out / "same.prj"), "logic_output_path": str(self.out / "same.prj")},
                 {"workbook_path": str(self.out / "same.xls"), "output_path": str(self.out / "same.xls")}]
        for extra in cases:
            bridge = FakeBridge(READ_OK, writes=b"<P/>")
            with self.subTest(extra=extra), self.assertRaises((ValueError, ExecutionError)):
                self.invoke(bridge, **extra)
            self.assertEqual(bridge.calls, [])
        self.assertEqual((self.out / "exists.prj").read_bytes(), b"old")
        self.assertTrue(self.invoke(FakeBridge(READ_OK, writes=b"new"), output_path=str(self.out / "exists.prj"),
                                    overwrite=True)["ok"])
        self.assertEqual((self.out / "exists.prj").read_bytes(), b"new")

    def test_output_that_appears_after_planning_is_not_overwritten(self):
        d = self.dispatcher(FakeBridge(READ_OK, writes=b"new"))
        ticket = d.invoke("rc.online.plan_read_config", {"project_path": str(self.project), "target": "192.0.2.10",
                                                         "output_path": str(self.out / "late.prj")}, Caller.TOOL)
        (self.out / "late.prj").write_bytes(b"appeared")
        with self.assertRaises(Exception):
            d.commit(ticket["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual((self.out / "late.prj").read_bytes(), b"appeared")

    def test_output_cannot_be_the_source_or_outside_write_roots(self):
        d = self.dispatcher(FakeBridge())
        for target in (self.root / "elsewhere.prj", self.project):
            with self.subTest(target=target), self.assertRaises(PolicyError):
                d.invoke("rc.online.plan_read_config", {"project_path": str(self.project), "target": "192.0.2.10",
                                                        "output_path": str(target)}, Caller.TOOL)
        with self.assertRaises(PolicyError):
            d.invoke("rc.online.plan_read_config", {"project_path": str(self.project), "target": "192.0.2.10",
                                                    "output_path": str(self.out / "a.prj"),
                                                    "logic_output_path": str(self.root / "a.stu")}, Caller.TOOL)
        # Direct call: a source inside the write root is still protected from overwrite.
        with self.assertRaises(online_read.PlanError):
            online_read.read_configuration(str(self.project), "192.0.2.10", str(self.project), overwrite=True,
                                           bridge=FakeBridge(READ_OK, writes=b"x"))
        with self.assertRaises(online_read.PlanError):
            online_read.read_configuration(str(self.project), "192.0.2.10", str(self.out / "o.prj"),
                                           logic_output_path=str(self.root / "Site.STU"), overwrite=True,
                                           bridge=FakeBridge(READ_OK, writes=b"x"))
        self.assertEqual(self.project.read_bytes(), b"<Project original/>")


class DiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        cls.module = _generator()
        cls.base = cls.make("base.xls")

    @classmethod
    def make(cls, name, rows=None, parameters=None, drop_sheet=None):
        module = cls.module
        original = (module.ROWS, module.KEY_VALUE_SHEETS, module.SHEET_ORDER)
        try:
            module.ROWS = rows if rows is not None else module.ROWS
            if parameters is not None:
                module.KEY_VALUE_SHEETS = tuple((n, parameters if n == "(19) Parameters" else v)
                                                for n, v in module.KEY_VALUE_SHEETS)
            if drop_sheet:
                module.SHEET_ORDER = tuple(n for n in module.SHEET_ORDER if n != drop_sheet)
            return module.write_workbook(cls.root / name)
        finally:
            module.ROWS, module.KEY_VALUE_SHEETS, module.SHEET_ORDER = original

    def variant(self, name, **changes):
        rows = copy.deepcopy(self.module.ROWS)
        rows["(20) Ethernet Ports"] = changes.pop("ethernet", rows["(20) Ethernet Ports"])
        rows.update(changes)
        return self.make(name, rows=rows)

    def test_identical(self):
        again = self.make("again.xls")
        result = diff_workbooks(str(self.base), str(again))
        self.assertTrue(result["identical"])
        self.assertEqual((result["difference_count"], result["differences"], result["truncated"]), (0, [], False))
        self.assertEqual(set(result["sheets"]), {"(1) Project Settings", "(3) Physical IO", "(7) DNP3 Routing",
                                                 "(8) IP Routing", "(18) Serial Ports", "(19) Parameters",
                                                 "(20) Ethernet Ports"})

    def test_changed_added_removed_rows(self):
        ethernet = [
            {"Port": "Ethernet1", "IpAddress": "192.0.2.99", "SubnetMask": "255.255.255.0",
             "GatewayIpAddress": "0.0.0.0", "EnableForwarding": 0},
            {"Port": "Ethernet3", "IpAddress": "203.0.113.5", "SubnetMask": "255.255.255.0"},
        ]
        other = self.variant("eth.xls", ethernet=ethernet)
        result = diff_workbooks(str(self.base), str(other), ["(20) Ethernet Ports"])
        kinds = {(d["kind"], d["key"], d["field"]) for d in result["differences"]}
        self.assertIn(("changed", "Ethernet1", "IpAddress"), kinds)
        self.assertIn(("only_left", "Ethernet2", None), kinds)
        self.assertIn(("only_right", "Ethernet3", None), kinds)
        changed = next(d for d in result["differences"] if d["kind"] == "changed")
        self.assertEqual((changed["left"], changed["right"]), ("192.0.2.10", "192.0.2.99"))
        self.assertFalse(result["identical"])
        self.assertEqual(list(result["sheets"]), ["(20) Ethernet Ports"])

    def test_key_value_sheets(self):
        params = tuple(self.module.PARAMETERS[:-1]) + (("RtuSettingsExtra", "Extra", 5),)
        params = (("RtuSettingsBasicGeneralRtuDnpAddress", "SCADAPack DNP3 Address", 11),) + params[1:]
        other = self.make("params.xls", parameters=params)
        result = diff_workbooks(str(self.base), str(other), ["(19) Parameters"])
        found = {(d["kind"], d["key"]) for d in result["differences"]}
        self.assertEqual(found, {("changed", "RtuSettingsBasicGeneralRtuDnpAddress"),
                                 ("only_left", "RtuSettingsAdvancedRtuControlsLowVoltageAlarm"),
                                 ("only_right", "RtuSettingsExtra")})

    def test_numeric_float_equals_int(self):
        rows = copy.deepcopy(self.module.ROWS)
        rows["(20) Ethernet Ports"][0]["EnableForwarding"] = 0.0
        other = self.make("float.xls", rows=rows)
        self.assertTrue(diff_workbooks(str(self.base), str(other))["identical"])

    def test_duplicate_keys_are_matched_by_order(self):
        rows = copy.deepcopy(self.module.ROWS)
        rows["(8) IP Routing"] = ({"DestinationIpAddr": "192.0.2.0", "SubnetMask": "255.255.255.0", "Metric": 1},
                                  {"DestinationIpAddr": "192.0.2.0", "SubnetMask": "255.255.255.0", "Metric": 2})
        left = self.make("dup-left.xls", rows=rows)
        changed = copy.deepcopy(rows)
        changed["(8) IP Routing"] = (rows["(8) IP Routing"][0], {**rows["(8) IP Routing"][1], "Metric": 3})
        right = self.make("dup-right.xls", rows=changed)
        result = diff_workbooks(str(left), str(right), ["(8) IP Routing"])
        self.assertEqual([(d["key"], d["field"], d["left"], d["right"]) for d in result["differences"]],
                         [("192.0.2.0/255.255.255.0#2", "Metric", "2", "3")])

    def test_missing_sheet_and_limits(self):
        other = self.make("nosheet.xls", drop_sheet="(18) Serial Ports")
        result = diff_workbooks(str(self.base), str(other), ["(18) Serial Ports"])
        self.assertEqual([(d["kind"], d["side"]) for d in result["differences"]], [("sheet_missing", "right")])
        ethernet = [{"Port": f"Ethernet{n}", "IpAddress": f"192.0.2.{n}"} for n in range(5, 10)]
        many = self.variant("many.xls", ethernet=ethernet)
        capped = diff_workbooks(str(self.base), str(many), ["(20) Ethernet Ports"], max_differences=3)
        self.assertEqual((len(capped["differences"]), capped["truncated"]), (3, True))
        self.assertGreater(capped["difference_count"], 3)

    def test_bad_arguments(self):
        with self.assertRaises(BulkEditError):
            diff_workbooks(str(self.base), str(self.base), ["(2) Objects"])
        with self.assertRaises(BulkEditError):
            diff_workbooks(str(self.base), str(self.root / "missing.xls"))
        with self.assertRaises(BulkEditError):
            diff_workbooks(str(self.base), str(self.base), max_differences=0)

    def test_operation_is_read_and_root_checked(self):
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "inspect", "CE_MCP_READ_ROOTS": str(self.root)}, cwd=self.root)
        dispatcher = Dispatcher(load_operations(), policy, SimpleNamespace())
        other = self.variant("op.xls", ethernet=[{"Port": "Ethernet1", "IpAddress": "192.0.2.77"}])
        result = dispatcher.invoke("rc.workbook.diff", {"left_path": str(self.base), "right_path": str(other),
                                                        "sheets": ["(20) Ethernet Ports"]}, Caller.SCRIPT)
        self.assertGreater(result["difference_count"], 0)
        with self.assertRaises(PolicyError):
            dispatcher.invoke("rc.workbook.diff", {"left_path": str(self.base), "right_path": "C:/Windows/x.xls"},
                              Caller.TOOL)


if __name__ == "__main__":
    unittest.main()
