"""Native bridge protocol v2, host-side process control and online plans.

No vendor runtime is activated and no device is contacted: a fake bridge
written in Python speaks protocol v2, and plan operations are checked to
validate without executing. The real offline smoke is opt-in (see
``NativeBridgeSmokeTests``).
"""

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.core.dispatcher import Caller, Dispatcher
from schneider_plc_rtu_mcp.core.errors import ArgumentError, ExecutionError, PolicyError
from schneider_plc_rtu_mcp.core.journal import Journal
from schneider_plc_rtu_mcp.core.registry import Effect, Registry, operation
from schneider_plc_rtu_mcp.core.run_context import DialogRule, RunContext
from schneider_plc_rtu_mcp.core.tickets import CommitAuthority, TicketRequest, _mint
from schneider_plc_rtu_mcp.core.settings import Settings
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy
from schneider_plc_rtu_mcp.products.remoteconnect import online_plan
from schneider_plc_rtu_mcp.products.remoteconnect.native import _online_exec, client
from schneider_plc_rtu_mcp.products.remoteconnect.native.client import (
    BridgeTimeoutError,
    BuiltBridge,
    NativeBridge,
    NativeBridgeError,
    UnexpectedDialogError,
)
from schneider_plc_rtu_mcp.products.remoteconnect.native.protocol import (
    ProtocolError,
    Transcript,
    decode_line,
    encode_request,
)

REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE = REPOSITORY / "src" / "schneider_plc_rtu_mcp"

FAKE_BRIDGE = r'''
import json, os, subprocess, sys, time
request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
rid = request["id"]
args = request["args"]
def out(kind, payload, ident=None):
    sys.stdout.write(json.dumps({"v": 2, "id": rid if ident is None else ident, kind: payload}) + "\n")
    sys.stdout.flush()
if args.get("record"):
    with open(args["record"], "w", encoding="utf-8") as stream:
        json.dump({"argv": sys.argv, "env": dict(os.environ), "request": request}, stream)
scenario = args.get("scenario") or ("rejected" if request["verb"] == "import" else "ok")
if scenario == "ok":
    print("vendor chatter on stdout")
    sys.stdout.write("{not json\n")
    out("event", {"type": "progress", "percent": 50, "message": "half"})
    out("event", {"type": "progress", "percent": 99}, ident="someone-else")
    sys.stdout.write(json.dumps({"v": 1, "id": rid, "result": {"forged": True}}) + "\n")
    sys.stderr.write("stderr line\n")
    out("result", {"exported": "x.xls", "export_canceled": False, "verb": request["verb"],
                   "dialogs": request["dialogs"], "timeout_s": request["timeout_s"]})
    out("result", {"second": True})
elif scenario == "error":
    out("error", {"code": "not_found", "message": "args.project does not exist", "detail": None})
    sys.exit(2)
elif scenario == "dialog":
    out("event", {"type": "dialog", "caption": "Confirm", "text": "Overwrite?", "answer": "declined", "matched": False})
    out("error", {"code": "unexpected_dialog", "message": "declined", "detail": {"caption": "Confirm", "text": "Overwrite?"}})
    sys.exit(5)
elif scenario == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    with open(args["pid_file"], "w") as stream:
        stream.write(str(child.pid))
    out("event", {"type": "started"})
    time.sleep(120)
elif scenario == "no_result":
    print("only chatter")
    sys.exit(3)
elif scenario == "linger":
    out("result", {"ok": True})
    time.sleep(120)
elif scenario == "rejected":
    out("result", {"imported": False, "canceled": False})
    sys.exit(3)
'''


def fake_builder(calls=None):
    def build(directory, install):
        if calls is not None:
            calls.append((directory, install))
        script = Path(directory) / "fake_bridge.py"
        script.write_text(FAKE_BRIDGE, encoding="utf-8")
        return BuiltBridge(executable=script, command=(sys.executable, "-u", str(script)))
    return build


def process_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes

    synchronize, still_active = 0x00100000 | 0x1000, 259
    kernel = ctypes.WinDLL("kernel32")
    handle = kernel.OpenProcess(synchronize, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == still_active
    finally:
        kernel.CloseHandle(handle)


class ProtocolTests(unittest.TestCase):
    def test_request_round_trip(self):
        rule = {"caption": "^Confirm$", "text": "overwrite", "answer": "yes"}
        request_id, body = encode_request("export", {"project": "a.prj", "output": "b.xls"}, dialogs=[rule],
                                          timeout_s=12, host={"install": "C:/RC"})
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["v"], 2)
        self.assertEqual(data["id"], request_id)
        self.assertEqual(data["verb"], "export")
        self.assertEqual(data["dialogs"], [rule])
        self.assertEqual(data["timeout_s"], 12)
        self.assertEqual(data["host"], {"install": "C:/RC"})

    def test_invalid_requests_are_refused(self):
        for kwargs in ({"timeout_s": 0}, {"timeout_s": True}, {"timeout_s": 10 ** 6},
                       {"dialogs": [{"answer": "yes"}]}, {"dialogs": [{"caption": "(", "answer": "ok"}]},
                       {"dialogs": [{"caption": "x", "answer": "maybe"}]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ProtocolError):
                encode_request("export", {}, **kwargs)
        with self.assertRaises(ProtocolError):
            encode_request("format_disk", {})
        with self.assertRaises(ProtocolError):
            encode_request("export", {"value": object()})

    def test_decoder_ignores_anything_that_is_not_v2_for_this_request(self):
        good = json.dumps({"v": 2, "id": "r1", "event": {"type": "x"}})
        self.assertEqual(decode_line(good, "r1").kind, "event")
        for line in ("vendor chatter", "{broken", json.dumps([1, 2]),
                     json.dumps({"v": 1, "id": "r1", "result": {}}),
                     json.dumps({"v": 2, "id": "r2", "result": {}}),
                     json.dumps({"v": 2, "id": "r1", "result": {}, "error": {}}),
                     json.dumps({"v": 2, "id": "r1", "result": "text"}),
                     json.dumps({"v": 2, "id": "r1"})):
            with self.subTest(line=line):
                self.assertIsNone(decode_line(line, "r1"))

    def test_error_payload_is_normalised(self):
        message = decode_line(json.dumps({"v": 2, "id": "r", "error": {"message": 3, "detail": "x"}}), "r")
        self.assertEqual(message.payload, {"code": "failed", "message": "3", "detail": None})

    def test_first_terminal_line_wins(self):
        transcript = Transcript("r")
        transcript.feed(b'{"v": 2, "id": "r", "event": {"type": "a"}}\n')
        transcript.feed('garbage')
        transcript.feed('{"v": 2, "id": "r", "result": {"n": 1}}')
        transcript.feed('{"v": 2, "id": "r", "error": {"code": "late"}}')
        self.assertEqual(transcript.result, {"n": 1})
        self.assertIsNone(transcript.error)
        self.assertEqual(len(transcript.late), 1)
        self.assertEqual(transcript.noise, ["garbage"])
        self.assertEqual(transcript.events, [{"type": "a"}])

    def test_dialog_rules_validate(self):
        self.assertEqual(DialogRule.coerce({"text": "Save?", "answer": "NO"}).answer, "no")
        for value in ({}, {"caption": "x", "answer": "abort"}, {"caption": "x", "extra": 1}, "rule"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                DialogRule.coerce(value)


class FakeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.install = self.root / "install"
        self.install.mkdir()
        self.calls = []
        self.bridge = NativeBridge(self.install, builder=fake_builder(self.calls), host_grace_s=0.5, exit_grace_s=1)
        self.addCleanup(client._discard_builds)

    def test_events_result_and_noise(self):
        events = []
        response = self.bridge.invoke("export", {"scenario": "ok"}, dialogs=[{"caption": "Save", "answer": "ok"}],
                                      timeout_s=30, on_event=events.append)
        self.assertEqual(events, [{"type": "progress", "percent": 50, "message": "half"}])
        self.assertEqual(response.result["exported"], "x.xls")
        self.assertNotIn("forged", response.result)
        self.assertEqual(response.result["dialogs"], [{"caption": "Save", "text": "", "answer": "ok"}])
        self.assertIn("vendor chatter on stdout", response.noise)
        self.assertIn("stderr line", response.stderr)
        self.assertEqual(response.exit_code, 0)

    def test_error_line_raises_with_code(self):
        with self.assertRaises(NativeBridgeError) as caught:
            self.bridge.invoke("export", {"scenario": "error"}, timeout_s=30)
        self.assertEqual(caught.exception.code, "not_found")

    def test_unexpected_dialog_is_reported(self):
        with self.assertRaises(UnexpectedDialogError) as caught:
            self.bridge.invoke("import", {"scenario": "dialog"}, timeout_s=30)
        self.assertEqual(caught.exception.detail["caption"], "Confirm")
        self.assertEqual(caught.exception.events[0]["type"], "dialog")

    def test_missing_result_is_an_error(self):
        with self.assertRaises(NativeBridgeError) as caught:
            self.bridge.invoke("export", {"scenario": "no_result"}, timeout_s=30)
        self.assertEqual(caught.exception.code, "no_result")

    def test_rejected_import_result_keeps_exit_code_for_verification(self):
        result = client._run(self.root / "p.prj", "--import", self.root / "w.xls", bridge=self.bridge, timeout=30)
        self.assertEqual(result["exit_code"], 3)
        self.assertIs(result["imported"], False)

    def test_hang_kills_the_whole_process_tree(self):
        pid_file = self.root / "grandchild.pid"
        started = time.monotonic()
        with self.assertRaises(BridgeTimeoutError) as caught:
            self.bridge.invoke("online", {"scenario": "hang", "pid_file": str(pid_file)}, timeout_s=1.5)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(caught.exception.events, [{"type": "started"}])
        grandchild = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while process_alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(process_alive(grandchild), "the bridge's own child survived the kill")

    def test_child_lingering_after_result_is_killed_but_result_kept(self):
        started = time.monotonic()
        response = self.bridge.invoke("export", {"scenario": "linger"}, timeout_s=60)
        self.assertEqual(response.result, {"ok": True})
        self.assertLess(time.monotonic() - started, 20)

    def test_secret_travels_only_on_stdin(self):
        record = self.root / "record.json"
        secret = "s3cret-Logic-Pw"
        with patch.dict(os.environ, {"RC_LOGIC_APP_PASSWORD": "legacy", "RC_DIALOG_POLICY": "accept"}):
            self.bridge.invoke("online", {"scenario": "ok", "record": str(record), "logic_app_password": secret},
                               timeout_s=30)
        seen = json.loads(record.read_text(encoding="utf-8"))
        self.assertNotIn(secret, json.dumps(seen["argv"]))
        self.assertNotIn(secret, json.dumps(seen["env"]))
        self.assertFalse([key for key in seen["env"] if key.upper().startswith("RC_")])
        self.assertEqual(seen["request"]["args"]["logic_app_password"], secret)

    def test_compiles_once_and_checks_the_hash_before_each_launch(self):
        self.bridge.invoke("export", {"scenario": "ok"}, timeout_s=30)
        other = NativeBridge(self.install, builder=self.bridge.builder, host_grace_s=0.5, exit_grace_s=1)
        other.invoke("export", {"scenario": "ok"}, timeout_s=30)
        self.assertEqual(len(self.calls), 1)
        build = self.bridge.build()
        self.assertIs(build, other.build())
        self.assertEqual(build.launches, 2)
        if os.name == "nt":
            with self.assertRaises(PermissionError):
                open(build.executable, "r+b").close()
            with self.assertRaises(PermissionError):
                os.remove(build.executable)
        # Simulate a substitution the share mode could not stop (for example, before holding).
        build.digests[build.executable] = "0" * 64
        with patch("subprocess.Popen") as launch, self.assertRaises(NativeBridgeError) as caught:
            self.bridge.invoke("export", {"scenario": "ok"}, timeout_s=30)
        self.assertEqual(caught.exception.code, "tampered")
        launch.assert_not_called()

    def test_builds_live_in_private_temporary_directories(self):
        build = self.bridge.build()
        self.assertTrue(build.directory.name.startswith("remoteconnect-native-"))
        self.assertTrue(Path(tempfile.gettempdir()).resolve() in build.directory.resolve().parents)
        client._discard_builds()
        self.assertFalse(build.directory.exists())


class SettingsAndSourcesTests(unittest.TestCase):
    def test_bridge_install_comes_from_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge = client.bridge_for(Settings(remoteconnect_home=directory))
            with patch.object(client, "_registered_install_paths") as registry:
                self.assertEqual(bridge.install, Path(directory).resolve())
            registry.assert_not_called()
            self.assertIs(client.bridge_for(Settings(remoteconnect_home=directory)), bridge)

    def test_split_sources_exist_and_bundles_ship_them(self):
        for source in client._source_paths():
            self.assertTrue(source.is_file(), source)
        self.assertFalse((PACKAGE / "products" / "remoteconnect" / "native" / "RemoteConnectBridge.cs").exists())
        tools = (REPOSITORY / "tools" / "build_client_bundles.py").read_text(encoding="utf-8")
        for name in client.SOURCE_FILES:
            self.assertIn(f'"{name}"', tools)

    def test_bridge_sources_no_longer_read_option_environment_variables(self):
        for source in client._source_paths():
            text = source.read_text(encoding="utf-8")
            self.assertNotIn("GetEnvironmentVariable", text, source.name)
            self.assertNotIn("GetCommandLineArgs", text, source.name)

    def test_journal_defaults_to_local_app_data(self):
        from schneider_plc_rtu_mcp.mcp.app import journal_for

        with tempfile.TemporaryDirectory() as directory:
            journal = journal_for(Settings(local_app_data=directory, write_roots=directory))
            self.assertEqual(journal.directory, Path(directory) / "schneider-plc-rtu-mcp" / "journal")
            workspace = journal_for(Settings(local_app_data=directory, workspace=str(Path(directory) / "ws")))
            self.assertEqual(workspace.directory, Path(directory) / "ws" / ".semcp" / "journal")
        self.assertEqual(Settings.from_env({"LOCALAPPDATA": "X:\\Local"}).local_app_data, "X:\\Local")


class RunContextTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.seen = []

        @operation("test.run.echo", Effect.READ, tool="echo_run", registry=self.registry)
        def echo(ctx, value: int = 0, run: RunContext = None) -> dict:
            """Echo the run context."""
            self.seen.append(run)
            run.emit({"type": "note", "value": value})
            return {"value": value}

        self.events = []
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": "0"})
        self.dispatcher = Dispatcher(self.registry, policy, event_sink=lambda op, event: self.events.append((op, event)))

    def test_context_is_injected_and_hidden(self):
        op = self.registry.get("test.run.echo")
        self.assertEqual(op.run_parameter, "run")
        self.assertNotIn("run", op.signature.parameters)
        self.dispatcher.invoke("test.run.echo", {"value": 3}, Caller.SCRIPT, run_id="run-1",
                               dialogs=[{"caption": "Save", "answer": "no"}])
        run = self.seen[0]
        # Callers of invoke cannot set a ticket or authority; only commit does.
        self.assertEqual((run.caller, run.run_id, run.ticket, run.authority, run.op),
                         ("script", "run-1", None, None, "test.run.echo"))
        self.assertEqual(run.dialogs, (DialogRule(caption="Save", answer="no"),))
        self.assertEqual(self.events, [("test.run.echo", {"type": "note", "value": 3})])
        self.assertEqual(run.events, [{"type": "note", "value": 3}])

    def test_callers_cannot_supply_the_context(self):
        with self.assertRaises(ArgumentError):
            self.dispatcher.invoke("test.run.echo", {"run": "forged"}, Caller.TOOL)
        with self.assertRaises(ArgumentError):
            self.dispatcher.invoke("test.run.echo", {}, Caller.TOOL, dialogs=[{"answer": "yes"}])
        self.assertEqual(self.seen, [])

    def test_each_call_gets_a_fresh_context(self):
        self.dispatcher.invoke("test.run.echo", {}, Caller.TOOL)
        self.dispatcher.invoke("test.run.echo", {}, Caller.TOOL)
        self.assertIsNot(self.seen[0], self.seen[1])
        self.assertNotEqual(self.seen[0].run_id, self.seen[1].run_id)


class OnlinePlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "Site.PRJ"
        self.project.write_bytes(b"<Project/>")
        (self.root / "Site.STU").write_bytes(b"logic")
        self.journal = Journal(self.root / "journal")
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": "1",
                             "CE_MCP_READ_ROOTS": str(self.root), "CE_MCP_WRITE_ROOTS": str(self.root)}, cwd=self.root)
        self.dispatcher = Dispatcher(load_operations(), policy, object(), journal=self.journal)
        self.execute = _online_exec.execute_plan  # the original, before the guard below
        never = patch.object(NativeBridge, "invoke", side_effect=AssertionError("plans must not start the bridge"))
        never_execute = patch.object(_online_exec, "execute_plan", side_effect=AssertionError("plans must not execute"))
        never_popen = patch("subprocess.Popen", side_effect=AssertionError("plans must not start processes"))
        for guard in (never, never_execute, never_popen):
            guard.start()
            self.addCleanup(guard.stop)

    def invoke(self, name, caller=Caller.TOOL, **args):
        return self.dispatcher.invoke(name, args, caller)

    def test_effects_and_profiles(self):
        registry = load_operations()
        for name in ("rc.online.plan_download", "rc.online.plan_write_config", "rc.online.plan_comm_set"):
            self.assertIs(registry.get(name).effect, Effect.READ)
            self.assertEqual(registry.get(name).min_profile, "full")
        self.assertIs(registry.get("rc.online.probe").effect, Effect.ONLINE_READ)
        for name in ("rc.online.download", "rc.online.write_config", "rc.online.comm_set"):
            self.assertIs(registry.get(name).effect, Effect.PHYSICAL)
            self.assertFalse(registry.get(name).classic)

    def test_download_plan_validates_and_records_hashes(self):
        ticket = self.invoke("rc.online.plan_download", project_path=str(self.project), target="192.0.2.10:20001",
                             dnp3_address=5, dialogs=[{"caption": "Download", "answer": "yes"}])
        plan = ticket["details"]["plan"]
        self.assertEqual(ticket["op"], "rc.online.download")
        self.assertEqual(ticket["effect"], "physical")
        self.assertEqual(plan["operation"], "rc.online.download")
        self.assertEqual(ticket["target"], {"protocol": "TCP", "host": "192.0.2.10", "port": 20001, "dnp3_address": 5})
        self.assertEqual(len(plan["project"]["sha256"]), 2)
        self.assertEqual(ticket["files"], plan["project"]["sha256"])
        self.assertEqual((plan["plan_id"], plan["ticket"]), (ticket["ticket_id"], ticket["ticket_id"]))
        self.assertEqual(plan["expires_at"], ticket["expires_at"])
        self.assertEqual(ticket["expected_dialogs"], [{"caption": "Download", "text": "", "answer": "yes"}])
        self.assertEqual(ticket["planned_by"]["caller"], "tool")
        self.assertEqual(ticket["state"], "pending")

    def test_scripts_may_plan(self):
        plan = self.invoke("rc.online.probe", Caller.SCRIPT, project_path=str(self.project), target="rtu-01")
        self.assertEqual((plan["operation"], plan["mode"], plan["target"]["port"]), ("rc.online.probe", "probe", 20000))

    def test_invalid_inputs_are_refused(self):
        cases = [
            ("rc.online.plan_download", {"target": "10.0.0.300"}),
            ("rc.online.plan_download", {"target": "0.0.0.0"}),
            ("rc.online.plan_download", {"target": "fe80::1"}),
            ("rc.online.plan_download", {"target": "192.0.2.1:70000"}),
            ("rc.online.plan_download", {"target": "192.0.2.1", "dnp3_address": 70000}),
            ("rc.online.plan_download", {"target": "bad host!"}),
            ("rc.online.plan_download", {"target": "192.0.2.1", "dialogs": [{"answer": "yes"}]}),
            ("rc.online.plan_comm_set", {"parameters": {}}),
            ("rc.online.plan_comm_set", {"parameters": {"bad name;": 1}}),
            ("rc.online.plan_comm_set", {"parameters": {"Port": 1}, "dtm": "other"}),
        ]
        for name, args in cases:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                self.invoke(name, project_path=str(self.project), **args)
        with self.assertRaises(ValueError):
            self.invoke("rc.online.plan_download", project_path=str(self.root / "missing.prj"), target="192.0.2.1")
        with self.assertRaises(ExecutionError):
            self.invoke("rc.online.probe", Caller.SCRIPT, project_path=str(self.project), target="999.1.1.1")

    def test_write_plan_answers_the_vendor_write_prompts(self):
        caller = {"caption": "Extra", "text": "", "answer": "cancel"}
        view = self.invoke("rc.online.plan_write_config", project_path=str(self.project), target="192.0.2.10",
                           dialogs=[caller])
        builtin = [rule.to_wire() for rule in online_plan.WRITE_DIALOGS]
        self.assertEqual(view["expected_dialogs"], [caller] + builtin)  # caller rules match first
        rules = online_plan.WRITE_DIALOGS
        seen = {  # texts captured from RemoteConnect 3.x during a real write
            "Write configuration and logic successful.": "ok",
            "Are you sure that you want to write the configuration and logic application to the device?": "yes",
            "If you applied an Online Modification from the Logic Editor, the old logic source has been removed "
            "from the controller.  Write the latest source to the controller so that logic can be retrieved.": "ok",
            "The Logic Application will be stopped and restarted if this configuration is written. Click OK to "
            "proceed, or Cancel.        For online modification of the application, use the SCADAPack x70 Logic "
            "Editor.": "ok",
        }
        for text, answer in seen.items():
            matched = [rule.answer for rule in rules if re.search(rule.text, text, re.IGNORECASE)]
            self.assertEqual(matched, [answer], text)
        for text in ("Unable to write to the device.", "Write to Device cancelled by user.",
                     "Read configuration and Logic successful."):
            self.assertFalse([r for r in rules if re.search(r.text, text, re.IGNORECASE)], text)
        download = self.invoke("rc.online.plan_download", project_path=str(self.project), target="192.0.2.10")
        self.assertEqual(download["expected_dialogs"], [])

    def test_password_never_reaches_plan_or_journal(self):
        secret = "Plan-Secret-123"
        view = self.invoke("rc.online.plan_write_config", project_path=str(self.project), target="192.0.2.10",
                           logic_app_password=secret)
        self.assertNotIn(secret, json.dumps(view))
        self.assertEqual(view["secrets"], ["logic_app_password"])
        ticket = self.dispatcher.tickets.get(view["ticket_id"])
        self.assertEqual(ticket.secrets, {"logic_app_password": secret})
        self.assertNotIn(secret, repr(ticket))
        journal_text = "".join(path.read_text(encoding="utf-8") for path in (self.root / "journal").glob("*.jsonl"))
        self.assertIn("rc.online.plan_write_config", journal_text)
        self.assertIn(view["ticket_id"], journal_text)
        self.assertNotIn(secret, journal_text)

    def test_comm_plan(self):
        view = self.invoke("rc.online.plan_comm_set", project_path=str(self.project), parameters={"IpAddress": "192.0.2.4"})
        plan = view["details"]["plan"]
        self.assertEqual(plan["parameters"], {"target": "comm", "set": {"IpAddress": "192.0.2.4"}})
        self.assertEqual((view["effect"], view["op"]), ("physical", "rc.online.comm_set"))
        self.assertIsNone(view["target"])

    def test_execution_needs_a_commit_authority(self):
        view = self.invoke("rc.online.plan_download", project_path=str(self.project), target="192.0.2.10")
        plan = view["details"]["plan"]
        bridge = NativeBridge(self.root)
        other = self.dispatcher.tickets.create(TicketRequest(op="rc.online.download"), effect="physical",
                                               profile="full", online=True, planned_by={})
        forged = object.__new__(CommitAuthority)
        for authority in (None, object(), forged, _mint(other)):
            with self.subTest(authority=authority), self.assertRaises(PermissionError):
                self.execute(plan, authority=authority, bridge=bridge)
        with self.assertRaises(PermissionError):
            CommitAuthority("plan", object())

    def test_changed_project_cannot_be_executed(self):
        view = self.invoke("rc.online.plan_download", project_path=str(self.project), target="192.0.2.10")
        plan = view["details"]["plan"]
        self.project.write_bytes(b"<Project changed='1'/>")
        authority = _mint(self.dispatcher.tickets.get(view["ticket_id"]))
        with self.assertRaises(online_plan.PlanError):
            _online_exec._check(plan, authority)

    def test_execution_is_reachable_only_through_commit(self):
        # Only rc_online imports the executor, inside the commit-only PHYSICAL operations.
        for path in (PACKAGE / "api").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
            names |= {alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
                      for alias in node.names}
            self.assertFalse([name for name in names if "CommitAuthority" in name or "_mint" in name], path.name)
            if path.name != "rc_online.py":
                self.assertFalse([name for name in names if "_online_exec" in name], path.name)
        registry = load_operations()
        for op in registry:
            self.assertNotIn("_online_exec", op.function.__module__)
        for name in ("rc.online.download", "rc.online.write_config", "rc.online.comm_set"):
            op = registry.get(name)
            self.assertIs(op.effect, Effect.PHYSICAL)
            self.assertFalse(op.classic)
            for caller in (Caller.TOOL, Caller.SCRIPT):
                with self.subTest(op=name, caller=caller), self.assertRaises(PolicyError):
                    self.dispatcher.invoke(name, {}, caller)


@unittest.skipUnless(os.environ.get("SEMCP_NATIVE_SMOKE") == "1",
                     "set SEMCP_NATIVE_SMOKE=1 to run the offline RemoteConnect smoke (needs RemoteConnect installed)")
class NativeBridgeSmokeTests(unittest.TestCase):
    """Real offline smoke: compile the bridge, create a PRJ and export its configuration.

    Offline only (create and export on files in a temporary directory). Never
    online. Skipped unless explicitly enabled and RemoteConnect is installed.
    """

    def test_create_then_export(self):
        bridge = NativeBridge(os.environ.get("SEMCP_REMOTECONNECT_HOME") or None)
        try:
            install = bridge.install
        except NativeBridgeError as exc:
            self.skipTest(str(exc))
        if not (install / "RuntimeFrame.dll").is_file():
            self.skipTest("RemoteConnect is not installed")
        with tempfile.TemporaryDirectory(prefix="semcp-native-smoke-") as directory:
            project = Path(directory) / "Smoke.prj"
            created = client.create_configuration_project(str(project), bridge=bridge)
            self.assertTrue(created["ok"])
            exported = client.export_configuration(str(project), str(Path(directory) / "Smoke.xls"), bridge=bridge)
            self.assertTrue(exported["ok"])
            self.assertIs(exported["native"]["export_canceled"], False)


if __name__ == "__main__":
    unittest.main()
