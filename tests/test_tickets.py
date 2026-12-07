"""Tickets, human confirmation and the commit path (Phase 4).

Fakes only: no vendor runtime, no simulator, no Modbus and no device is
contacted, and no real dialog is shown (every dialog function is stubbed).
"""

import ast
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anyio
from mcp import types
from mcp.server.session import ServerSession

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.core import confirm as confirm_module
from schneider_plc_rtu_mcp.core.confirm import Confirmation, describe, dialog_confirmer
from schneider_plc_rtu_mcp.core.dispatcher import Caller, Dispatcher
from schneider_plc_rtu_mcp.core.errors import PolicyError
from schneider_plc_rtu_mcp.core.journal import Journal
from schneider_plc_rtu_mcp.core.settings import Settings
from schneider_plc_rtu_mcp.core.tickets import (
    CommitAuthority,
    ConfirmationDeclined,
    TicketError,
    verify_authority,
)
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy
from schneider_plc_rtu_mcp.mcp.confirmation import client_supports_elicitation, mcp_confirmer
from schneider_plc_rtu_mcp.products.remoteconnect.native import _online_exec
from schneider_plc_rtu_mcp.pserver.errors import CEError
from schneider_plc_rtu_mcp.pserver.simulator import SimulatorMixin

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "schneider_plc_rtu_mcp"
SECRET = "Ticket-Secret-987"


def accept(ticket):
    return Confirmation(True, "test")


def decline(ticket):
    return Confirmation(False, "test", "declined")


class FakeSession:
    """Stands in for the PServer session: records calls, never touches COM."""

    def __init__(self, project=None):
        self._project_path = project
        self.calls = []
        self.pid = None
        self.modified = False

    def unsaved_changes(self):
        return self.modified if self._project_path else None

    def plc_transfer(self, direction):
        self.calls.append(("transfer", direction))
        return {"transferred": direction}

    def plc_command(self, command):
        self.calls.append(("command", command))
        return {"command": command}

    def start_simulator(self, enforce_security):
        self.calls.append(("start", enforce_security))
        self.pid = 4242
        return {"simulator": "started", "pid": 4242}

    def stop_simulator(self):
        self.calls.append(("stop", self.pid))
        self.pid = None
        return {"simulator": "stopped"}

    def simulator_pid(self):
        return self.pid

    def plc_setup_connection(self, target, address, driver):
        return {"target": target, "address": address}

    def plc_connect(self, target, mode):
        return {"connected": True}

    def resolve_addresses(self, names):
        return {name: {"address": "%MW10", "type": "INT"} for name in names}

    def get_status(self):
        return {"project_open": bool(self._project_path)}


class FakeModbus:
    def __init__(self):
        self.host, self.port, self.unit, self.connected = "192.0.2.50", 502, 1, True
        self.writes = []

    def status(self):
        return {"connected": self.connected, "host": self.host, "port": self.port, "unit": self.unit}

    def write_one(self, address, typ, value):
        self.writes.append((address, typ, value))


class FakeBridge:
    def __init__(self):
        self.requests = []

    def invoke(self, verb, args, **options):
        self.requests.append((verb, dict(args)))
        return SimpleNamespace(result={"ok": True}, exit_code=0, events=[])


class TicketTestCase(unittest.TestCase):
    online = "1"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "Plant.stu"
        self.project.write_bytes(b"application")
        self.rc_project = self.root / "Site.PRJ"
        self.rc_project.write_bytes(b"<Project/>")
        (self.root / "Site.STU").write_bytes(b"logic")
        self.policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": self.online,
                                  "CE_MCP_READ_ROOTS": str(self.root), "CE_MCP_WRITE_ROOTS": str(self.root)},
                                 cwd=self.root)
        self.bridge = FakeBridge()
        self.ctx = SimpleNamespace(ce=FakeSession(str(self.project)), mb=FakeModbus(), online_target={},
                                   tickets=None, native_bridge=lambda: self.bridge)
        self.journal = Journal(self.root / "journal")
        self.dispatcher = Dispatcher(load_operations(), self.policy, self.ctx, journal=self.journal)
        self.ctx.tickets = self.dispatcher.tickets
        never = patch.object(confirm_module, "show_dialog", side_effect=AssertionError("no real dialog in tests"))
        never.start()
        self.addCleanup(never.stop)

    def plan(self, name, caller=Caller.TOOL, **args):
        return self.dispatcher.invoke(name, args, caller)

    def journal_text(self):
        return "".join(path.read_text(encoding="utf-8") for path in (self.root / "journal").glob("*.jsonl"))


class TicketLifecycleTests(TicketTestCase):
    def test_plan_commit_and_single_use(self):
        view = self.plan("plc.plan_command", command="stop")
        self.assertEqual((view["op"], view["effect"], view["state"]), ("plc.command", "physical", "pending"))
        self.assertGreaterEqual(len(view["ticket_id"]), 32)
        self.assertEqual(view["files"], {str(self.project): __import__("hashlib").sha256(b"application").hexdigest()})
        self.assertEqual((view["profile"], view["online"]), ("full", True))
        lifetime = datetime.fromisoformat(view["expires_at"]) - datetime.fromisoformat(view["created_at"])
        self.assertEqual(lifetime, timedelta(minutes=10))
        self.assertEqual(self.ctx.ce.calls, [])
        result = self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(result["ticket_id"], view["ticket_id"])
        self.assertEqual(result["result"], {"command": "stop"})
        self.assertEqual(self.ctx.ce.calls, [("command", "stop")])
        with self.assertRaisesRegex(TicketError, "used"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(len(self.ctx.ce.calls), 1)
        records = [json.loads(line) for line in self.journal_text().splitlines()]
        for op in ("plc.plan_command", "plc.command", "tickets.commit"):
            self.assertTrue([r for r in records if r["op"] == op and r.get("ticket") == view["ticket_id"]], op)

    def test_ids_are_unguessable_and_unique(self):
        ids = {self.plan("plc.plan_command", command="run")["ticket_id"] for _ in range(20)}
        self.assertEqual(len(ids), 20)
        with self.assertRaisesRegex(TicketError, "Unknown ticket"):
            self.dispatcher.commit("not-a-ticket", Caller.TOOL, confirm=accept)

    def test_expired_ticket_is_refused_before_asking(self):
        view = self.plan("plc.plan_command", command="stop")
        ticket = self.dispatcher.tickets.get(view["ticket_id"])
        ticket.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        asked = []
        with self.assertRaisesRegex(TicketError, "expired"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=lambda t: asked.append(t) or accept(t))
        self.assertEqual((asked, ticket.state, self.ctx.ce.calls), ([], "void", []))

    def test_file_change_voids_the_ticket(self):
        view = self.plan("plc.plan_transfer", direction="pc_to_plc")
        self.project.write_bytes(b"changed application")
        with self.assertRaisesRegex(TicketError, "changed"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.dispatcher.tickets.get(view["ticket_id"]).state, "void")
        self.assertEqual(self.ctx.ce.calls, [])

    def test_file_change_during_confirmation_is_caught(self):
        view = self.plan("plc.plan_transfer", direction="pc_to_plc")

        def change_then_accept(ticket):
            self.project.write_bytes(b"edited while the dialog was open")
            return accept(ticket)
        with self.assertRaises(TicketError):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=change_then_accept)
        self.assertEqual(self.ctx.ce.calls, [])

    def test_download_plan_requires_a_saved_unmodified_application(self):
        self.ctx.ce.modified = True
        with self.assertRaisesRegex(Exception, "unsaved changes"):
            self.plan("plc.plan_transfer", direction="pc_to_plc")
        self.ctx.ce.modified = False
        self.ctx.session_dirty = {"run_id": "r1", "reason": "script failed"}
        with self.assertRaisesRegex(Exception, "script failed after editing"):
            self.plan("plc.plan_transfer", direction="pc_to_plc")
        self.ctx.session_dirty = None
        self.ctx.ce._project_path = None
        with self.assertRaisesRegex(Exception, "Save the open application"):
            self.plan("plc.plan_transfer", direction="pc_to_plc")
        # An upload does not depend on the local application's save state.
        self.plan("plc.plan_transfer", direction="plc_to_pc")
        self.assertEqual(self.ctx.ce.calls, [])

    def test_unsaved_edit_after_planning_voids_the_download(self):
        view = self.plan("plc.plan_transfer", direction="pc_to_plc")
        self.assertIs(view["target"]["unsaved_changes"], False)
        self.ctx.ce.modified = True  # edited in the session, file on disk unchanged
        with self.assertRaisesRegex(TicketError, "target changed"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.dispatcher.tickets.get(view["ticket_id"]).state, "void")
        self.assertEqual(self.ctx.ce.calls, [])

    def test_target_change_voids_the_ticket(self):
        view = self.plan("modbus.plan_write_tags", values={"%MW86": 5})
        self.assertEqual(view["target"], {"kind": "modbus_tcp", "host": "192.0.2.50", "port": 502, "unit": 1,
                                          "connected": True})
        self.assertEqual(view["details"]["tags"], [{"tag": "%MW86", "address": "%MW86", "type": "INT", "value": 5}])
        self.ctx.mb.host = "192.0.2.51"
        with self.assertRaisesRegex(TicketError, "target changed"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.mb.writes, [])
        view = self.plan("plc.plan_command", command="run")
        self.plan("plc.setup_connection", target="plc", address="192.0.2.9")
        with self.assertRaisesRegex(TicketError, "target changed"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)

    def test_modbus_write_through_ticket(self):
        view = self.plan("modbus.plan_write_tags", values={"Speed": 7})
        self.assertEqual(view["details"]["tags"][0]["address"], "%MW10")
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.mb.writes, [("%MW10", "INT", 7)])
        self.ctx.mb.connected = False
        with self.assertRaisesRegex(ValueError, "modbus_connect"):
            self.plan("modbus.plan_write_tags", values={"%MW1": 1})

    def test_declined_confirmation_voids_with_a_structured_error(self):
        view = self.plan("plc.plan_command", command="stop")
        with self.assertRaises(ConfirmationDeclined) as caught:
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=decline)
        error = caught.exception
        self.assertEqual(error.to_dict()["code"], "confirmation_declined")
        self.assertEqual(error.details["ticket_id"], view["ticket_id"])
        self.assertTrue(str(error).startswith("confirmation_declined:"))
        self.assertEqual(self.dispatcher.tickets.get(view["ticket_id"]).state, "void")
        with self.assertRaisesRegex(TicketError, "void"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.ce.calls, [])

    def test_a_failing_confirmer_is_a_refusal(self):
        view = self.plan("plc.plan_command", command="stop")

        def broken(ticket):
            raise RuntimeError("client went away")
        with self.assertRaises(ConfirmationDeclined):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=broken)
        self.assertEqual(self.ctx.ce.calls, [])

    def test_default_confirmer_refuses(self):
        view = self.plan("plc.plan_command", command="stop")
        with self.assertRaisesRegex(ConfirmationDeclined, "no confirmation channel"):
            self.dispatcher.invoke("tickets.commit", {"ticket_id": view["ticket_id"]}, Caller.TOOL)
        self.assertEqual(self.ctx.ce.calls, [])

    def test_confirmation_happens_outside_the_lock(self):
        view = self.plan("plc.plan_command", command="stop")
        observed = {}

        def lock_is_free():
            result = []

            def attempt():
                acquired = self.dispatcher._lock.acquire(blocking=False)
                if acquired:
                    self.dispatcher._lock.release()
                result.append(acquired)
            thread = threading.Thread(target=attempt)
            thread.start()
            thread.join()
            return result[0]

        def probe(ticket):
            observed["free"] = lock_is_free()
            return accept(ticket)
        original = self.ctx.ce.plc_command

        def command(name):
            observed["held_during_execution"] = not lock_is_free()
            return original(name)
        self.ctx.ce.plc_command = command
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=probe)
        self.assertEqual(observed, {"free": True, "held_during_execution": True})

    def test_a_concurrent_second_commit_cannot_race(self):
        view = self.plan("plc.plan_command", command="stop")
        inner = []

        def reenter(ticket):
            with self.assertRaises(TicketError):
                self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
            inner.append(True)
            return accept(ticket)
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=reenter)
        self.assertEqual((inner, self.ctx.ce.calls), ([True], [("command", "stop")]))

    def test_pending_tickets_in_status(self):
        view = self.plan("rc.online.plan_write_config", project_path=str(self.rc_project), target="192.0.2.10",
                         logic_app_password=SECRET)
        status = self.dispatcher.invoke("session.status", {}, Caller.TOOL)
        self.assertEqual(status["pending_tickets"], [{"ticket_id": view["ticket_id"], "op": "rc.online.write_config",
                                                      "target": view["target"], "expires_at": view["expires_at"]}])
        self.assertNotIn(SECRET, json.dumps(status))
        self.dispatcher.tickets.void(self.dispatcher.tickets.get(view["ticket_id"]), "test")
        self.assertEqual(self.dispatcher.invoke("session.status", {}, Caller.TOOL)["pending_tickets"], [])


class ProfileChangeTests(TicketTestCase):
    online = "0"

    def test_online_opt_in_change_voids(self):
        view = self.plan("plc.plan_command", command="stop")
        self.assertFalse(view["online"])
        with self.assertRaisesRegex(PolicyError, "disabled"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.policy.online = True
        with self.assertRaisesRegex(TicketError, "profile or online"):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.ce.calls, [])


class SecretTests(TicketTestCase):
    def test_secret_reaches_only_the_executor(self):
        view = self.plan("rc.online.plan_write_config", project_path=str(self.rc_project), target="192.0.2.10",
                         logic_app_password=SECRET)
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertEqual(view["secrets"], ["logic_app_password"])
        ticket = self.dispatcher.tickets.get(view["ticket_id"])
        self.assertNotIn(SECRET, repr(ticket) + describe(ticket))
        result = self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertTrue(result["result"]["ok"])
        verb, args = self.bridge.requests[0]
        self.assertEqual((verb, args["mode"], args["logic_app_password"]), ("online", "write", SECRET))
        self.assertEqual(args["address"]["host"], "192.0.2.10")
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(ticket.secrets, {})
        self.assertNotIn(SECRET, self.journal_text())

    def test_secret_never_in_errors_and_cleared_on_decline(self):
        view = self.plan("rc.online.plan_write_config", project_path=str(self.rc_project), target="192.0.2.10",
                         logic_app_password=SECRET)
        ticket = self.dispatcher.tickets.get(view["ticket_id"])
        with self.assertRaises(ConfirmationDeclined) as caught:
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=decline)
        self.assertNotIn(SECRET, str(caught.exception) + json.dumps(caught.exception.to_dict()))
        self.assertEqual(ticket.secrets, {})
        self.assertEqual(self.bridge.requests, [])
        self.assertNotIn(SECRET, self.journal_text())

    def test_rc_hash_change_voids(self):
        view = self.plan("rc.online.plan_download", project_path=str(self.rc_project), target="192.0.2.10")
        (self.root / "Site.STU").write_bytes(b"other logic")
        with self.assertRaises(TicketError):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.bridge.requests, [])


class AuthorityTests(TicketTestCase):
    def test_authority_cannot_be_constructed_or_forged(self):
        with self.assertRaises(PermissionError):
            CommitAuthority()
        with self.assertRaises(PermissionError):
            CommitAuthority("ticket", object())
        forged = object.__new__(CommitAuthority)
        for candidate in (None, object(), forged, SimpleNamespace(ticket_id="x", op="plc.command")):
            with self.subTest(candidate=candidate), self.assertRaises(PermissionError):
                verify_authority(candidate)

    def test_execute_plan_refuses_without_a_live_authority(self):
        view = self.plan("rc.online.plan_download", project_path=str(self.rc_project), target="192.0.2.10")
        plan = view["details"]["plan"]
        for candidate in (None, object(), object.__new__(CommitAuthority)):
            with self.subTest(candidate=candidate), self.assertRaises(PermissionError):
                _online_exec.execute_plan(plan, authority=candidate, bridge=self.bridge)
        self.assertEqual(self.bridge.requests, [])

    def test_authority_is_revoked_after_the_commit(self):
        view = self.plan("rc.online.plan_download", project_path=str(self.rc_project), target="192.0.2.10")
        captured = {}
        real = _online_exec.execute_plan

        def spy(plan, *, authority, **options):
            captured["authority"] = authority
            return real(plan, authority=authority, **options)
        with patch.object(_online_exec, "execute_plan", spy):
            self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(len(self.bridge.requests), 1)
        with self.assertRaisesRegex(PermissionError, "revoked|forged"):
            _online_exec.execute_plan(view["details"]["plan"], authority=captured["authority"], bridge=self.bridge)
        with self.assertRaises(TypeError):
            __import__("copy").copy(captured["authority"])

    def test_dispatcher_refuses_ticketed_operations_without_authority(self):
        for name, args in (("plc.command", {"command": "stop"}), ("plc.transfer", {}), ("sim.start", {}),
                           ("sim.stop", {}), ("modbus.write_tags", {"values": {"%MW1": 1}}),
                           ("rc.online.download", {})):
            with self.subTest(op=name), self.assertRaisesRegex(PolicyError, "confirmed ticket|Scripts"):
                self.dispatcher.invoke(name, args, Caller.TOOL)
        self.assertEqual(self.ctx.ce.calls, [])
        self.assertEqual(self.ctx.mb.writes, [])

    def test_only_core_tickets_mints(self):
        private = {"_mint", "_revoke", "_ISSUED"}
        for path in PACKAGE.rglob("*.py"):
            if path == PACKAGE / "core" / "tickets.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
            names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
            names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
            self.assertFalse(names & private, path)


class ScriptTests(TicketTestCase):
    def test_scripts_plan_but_never_commit(self):
        view = self.plan("plc.plan_command", Caller.SCRIPT, command="stop")
        self.assertEqual(view["planned_by"]["caller"], "script")
        for attempt in (lambda: self.dispatcher.invoke("tickets.commit", {"ticket_id": view["ticket_id"]}, Caller.SCRIPT),
                        lambda: self.dispatcher.invoke("commit_ticket", {"ticket_id": view["ticket_id"]}, Caller.SCRIPT),
                        lambda: self.dispatcher.commit(view["ticket_id"], Caller.SCRIPT, confirm=accept)):
            with self.assertRaisesRegex(PolicyError, "ask the user to commit it with the commit_ticket tool"):
                attempt()
        with self.assertRaises(PolicyError):
            self.dispatcher.invoke("plc.command", {"command": "stop"}, Caller.SCRIPT)
        self.assertEqual(self.dispatcher.tickets.get(view["ticket_id"]).state, "pending")
        self.assertEqual(self.ctx.ce.calls, [])
        # The user can still commit the script's ticket through the tool.
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.ce.calls, [("command", "stop")])


class SimulatorPlanTests(TicketTestCase):
    def test_start_and_stop_simulator_tickets(self):
        with self.assertRaisesRegex(ValueError, "has not started"):
            self.plan("sim.plan_stop")
        with self.assertRaisesRegex(ValueError, "allow_registry_change"):
            self.plan("sim.plan_start", enforce_security=False)
        view = self.plan("sim.plan_start")
        self.assertEqual(view["effect"], "simulator")
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        view = self.plan("sim.plan_stop")
        self.assertEqual(view["target"]["pid"], 4242)
        self.dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=accept)
        self.assertEqual(self.ctx.ce.calls, [("start", True), ("stop", 4242)])


class _Simulator(SimulatorMixin):
    def _run(self, function, *args):
        return function(*args)


class FakeProcess:
    pid = 4242

    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def wait(self, timeout=None):
        return self.returncode


class SimulatorPidTests(unittest.TestCase):
    def test_stop_without_our_process_never_kills_by_name(self):
        simulator = _Simulator()
        with patch("subprocess.run", side_effect=AssertionError("no taskkill")):
            with self.assertRaisesRegex(CEError, "has not started"):
                simulator.stop_simulator()

    def test_existing_sim_exe_is_left_alone(self):
        simulator = _Simulator()
        with patch.object(_Simulator, "_sim_running", staticmethod(lambda: True)), \
                patch("subprocess.Popen", side_effect=AssertionError("must not start")):
            result = simulator.start_simulator(True)
        self.assertEqual((result["simulator"], result["started_by_server"]), ("already running", False))
        self.assertIsNone(simulator.simulator_pid())
        with self.assertRaises(CEError):
            simulator.stop_simulator()

    def test_tracks_and_stops_only_its_own_process(self):
        simulator = _Simulator()
        process = FakeProcess()
        with patch.object(_Simulator, "_sim_running", staticmethod(lambda: True)), \
                patch("os.path.isfile", return_value=True), patch("time.sleep"), \
                patch("subprocess.Popen", return_value=process):
            # No sim.exe before the start; ours is up after the first poll.
            running = iter([False, True])
            with patch.object(_Simulator, "_sim_running", staticmethod(lambda: next(running))):
                result = simulator.start_simulator(True)
        self.assertEqual((result["simulator"], result["pid"]), ("started", 4242))
        self.assertEqual(simulator.simulator_pid(), 4242)
        with patch("subprocess.run", side_effect=AssertionError("no taskkill")):
            self.assertEqual(simulator.stop_simulator(), {"simulator": "stopped", "pid": 4242})
        self.assertTrue(process.terminated)
        self.assertIsNone(simulator.simulator_pid())


class ConfirmerTests(unittest.TestCase):
    def ticket(self):
        dispatcher = Dispatcher(load_operations(), ToolPolicy({"CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": "1"}),
                                SimpleNamespace(ce=FakeSession(), mb=FakeModbus(), online_target={}))
        view = dispatcher.invoke("plc.plan_command", {"command": "stop"}, Caller.TOOL)
        return dispatcher.tickets.get(view["ticket_id"])

    def test_dialog_answers(self):
        ticket = self.ticket()
        seen = []
        for answer, accepted in (("yes", True), ("no", False), ("timeout", False), ("unavailable", False)):
            def dialog(title, message, timeout_s, _answer=answer):
                seen.append((title, message, timeout_s))
                return _answer
            with self.subTest(answer=answer):
                result = dialog_confirmer(dialog)(ticket)
                self.assertEqual(result.accepted, accepted)
                self.assertEqual(result.channel, {"yes": "dialog", "unavailable": "none"}.get(answer, "dialog"))
        title, message, timeout_s = seen[0]
        self.assertIn("plc.command", message)
        self.assertIn(ticket.id, message)
        self.assertIn("Expires", message)
        self.assertTrue(0 < timeout_s <= 600)

    def test_dialog_flags_default_to_no_and_stay_on_top(self):
        flags = confirm_module.DIALOG_FLAGS
        for flag in (confirm_module.MB_YESNO, confirm_module.MB_ICONWARNING, confirm_module.MB_DEFBUTTON2,
                     confirm_module.MB_SYSTEMMODAL, confirm_module.MB_TOPMOST, confirm_module.MB_SETFOREGROUND):
            self.assertTrue(flags & flag)

    def test_no_desktop_means_unavailable(self):
        with patch.object(confirm_module, "desktop_available", return_value=False), \
                patch("ctypes.WinDLL", side_effect=AssertionError("no window")):
            self.assertEqual(confirm_module.show_dialog("t", "m", 5), "unavailable")
            ticket = self.ticket()
            self.assertFalse(dialog_confirmer()(ticket).accepted)

    def test_describe_lists_files_with_hash_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Plant.stu"
            path.write_bytes(b"x")
            dispatcher = Dispatcher(load_operations(), ToolPolicy({"CE_MCP_TOOL_PROFILE": "full",
                                                                   "CE_MCP_ENABLE_ONLINE": "1"}),
                                    SimpleNamespace(ce=FakeSession(str(path)), mb=FakeModbus(), online_target={}))
            view = dispatcher.invoke("plc.plan_transfer", {"direction": "pc_to_plc"}, Caller.TOOL)
            text = describe(dispatcher.tickets.get(view["ticket_id"]))
            digest = next(iter(view["files"].values()))
            self.assertIn(digest[:16], text)
            self.assertIn("pc_to_plc", text)


class FakeElicitContext:
    """Enough of FastMCP's Context for the confirmer, with a real capability check."""

    def __init__(self, capabilities, result=None, error=None):
        params = types.InitializeRequestParams(protocolVersion=types.LATEST_PROTOCOL_VERSION,
                                               capabilities=capabilities,
                                               clientInfo=types.Implementation(name="test", version="1"))
        self.session = SimpleNamespace(_client_params=params)
        self.session.check_client_capability = lambda cap: ServerSession.check_client_capability(self.session, cap)
        self.result = result
        self.error = error
        self.asked = []

    async def elicit(self, message, schema):
        self.asked.append(message)
        if self.error:
            raise self.error
        return self.result


class ElicitationTests(unittest.TestCase):
    def setUp(self):
        self.ticket = ConfirmerTests.ticket(self)
        self.dialog_calls = []

    def dialog(self, ticket):
        self.dialog_calls.append(ticket.id)
        return Confirmation(True, "dialog")

    def run_confirm(self, ctx):
        return anyio.run(mcp_confirmer(ctx, self.dialog), self.ticket)

    def test_supported_and_accepted(self):
        ctx = FakeElicitContext(types.ClientCapabilities(elicitation=types.ElicitationCapability()),
                                result=SimpleNamespace(action="accept", data=SimpleNamespace(confirm=True)))
        self.assertTrue(client_supports_elicitation(ctx))
        self.assertEqual(self.run_confirm(ctx), Confirmation(True, "elicitation"))
        self.assertIn(self.ticket.id, ctx.asked[0])
        self.assertEqual(self.dialog_calls, [])

    def test_supported_and_declined_does_not_fall_back(self):
        for result in (SimpleNamespace(action="decline", data=None), SimpleNamespace(action="cancel", data=None),
                       SimpleNamespace(action="accept", data=SimpleNamespace(confirm=False))):
            ctx = FakeElicitContext(types.ClientCapabilities(elicitation=types.ElicitationCapability()), result=result)
            with self.subTest(action=result.action):
                outcome = self.run_confirm(ctx)
                self.assertFalse(outcome.accepted)
                self.assertEqual(outcome.channel, "elicitation")
        ctx = FakeElicitContext(types.ClientCapabilities(elicitation=types.ElicitationCapability()),
                                error=RuntimeError("transport"))
        self.assertFalse(self.run_confirm(ctx).accepted)
        self.assertEqual(self.dialog_calls, [])

    def test_unsupported_uses_the_dialog(self):
        ctx = FakeElicitContext(types.ClientCapabilities())
        self.assertFalse(client_supports_elicitation(ctx))
        self.assertEqual(self.run_confirm(ctx), Confirmation(True, "dialog"))
        self.assertEqual(ctx.asked, [])
        self.assertEqual(self.run_confirm(None), Confirmation(True, "dialog"))
        self.assertEqual(len(self.dialog_calls), 2)


class LegacyToolTests(unittest.TestCase):
    """The legacy classic tools plan and commit with confirmation; none executes directly."""

    def setUp(self):
        from schneider_plc_rtu_mcp.mcp.app import build_server, context_of

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.temp.name
        never = patch.object(confirm_module, "show_dialog", side_effect=AssertionError("no real dialog in tests"))
        never.start()
        self.addCleanup(never.stop)
        self.server = build_server(Settings(tool_profile="full", enable_online="1", read_roots=root,
                                            write_roots=root, local_app_data=root, surface="classic"))
        self.context = context_of(self.server)
        self.context.ce = FakeSession()
        self.context.mb = FakeModbus()
        self.answers = []

        def confirmer(ticket):
            self.answers.append(ticket.op)
            return Confirmation(self.accept, "dialog", "" if self.accept else "declined in the dialog")
        self.context.confirmer = confirmer
        self.accept = True

    def test_sync_aliases_require_confirmation(self):
        cases = (("plc_command", {"command": "stop"}), ("plc_transfer", {"direction": "plc_to_pc"}),
                 ("write_tags", {"values": {"%MW3": 1}}), ("start_simulator", {}))
        self.accept = False
        for name, args in cases:
            with self.subTest(tool=name, accept=False), self.assertRaises(ConfirmationDeclined):
                self.context.tools[name](**args)
        self.assertEqual((self.context.ce.calls, self.context.mb.writes), ([], []))
        self.accept = True
        for name, args in cases:
            with self.subTest(tool=name, accept=True):
                result = self.context.tools[name](**args)
                self.assertEqual(result["confirmed_by"], "dialog")
        self.assertEqual(self.answers, ["plc.command", "plc.transfer", "modbus.write_tags", "sim.start"] * 2)
        self.assertEqual(len(self.context.ce.calls), 3)
        self.assertEqual(self.context.mb.writes, [("%MW3", "INT", 1)])
        self.context.tools["stop_simulator"]()
        self.assertEqual(self.context.ce.calls[-1], ("stop", 4242))

    def test_async_tool_call_uses_the_dialog_without_elicitation(self):
        self.accept = False
        result = anyio.run(lambda: self.server.call_tool("plc_command", {"command": "stop"}), backend="asyncio") \
            if False else None
        with self.assertRaises(Exception) as caught:
            anyio.run(self.server.call_tool, "plc_command", {"command": "stop"})
        self.assertIn("confirmation_declined", str(caught.exception))
        self.assertEqual(self.context.ce.calls, [])
        self.accept = True
        anyio.run(self.server.call_tool, "plc_command", {"command": "run"})
        self.assertEqual(self.context.ce.calls, [("command", "run")])
        output = anyio.run(self.server.call_tool, "plan_plc_command", {"command": "init"})
        ticket_id = json.loads(output[0].text)["ticket_id"]
        anyio.run(self.server.call_tool, "commit_ticket", {"ticket_id": ticket_id})
        self.assertEqual(self.context.ce.calls[-1], ("command", "init"))
        self.assertEqual(self.answers, ["plc.command", "plc.command", "plc.command"])


if __name__ == "__main__":
    unittest.main()
