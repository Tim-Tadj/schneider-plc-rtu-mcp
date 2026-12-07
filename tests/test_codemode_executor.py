"""run_script end to end: real worker processes against fake (synthetic) operations.

Every test starts real child interpreters. No vendor code, device or network
endpoint is involved: the operations are synthetic.
"""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from schneider_plc_rtu_mcp.api import load_operations
from schneider_plc_rtu_mcp.codemode.executor import (Limits, SubprocessExecutor, launch_worker, stop_worker,
                                                     worker_command)
from schneider_plc_rtu_mcp.core.dispatcher import Dispatcher
from schneider_plc_rtu_mcp.core.paths import ReadPath
from schneider_plc_rtu_mcp.core.registry import Effect, Registry, operation
from schneider_plc_rtu_mcp.core.settings import Settings
from schneider_plc_rtu_mcp.core.tickets import TicketRequest
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy


def fake_registry(calls):
    """Synthetic operations in the script namespaces. Bodies only record calls."""
    registry = Registry()

    @operation("ce.variables.list", Effect.READ, registry=registry)
    def list_variables(ctx, name_filter: str = "", max_results: int = 200) -> dict:
        """List variables."""
        calls.append(("list", name_filter))
        names = ["Motor", "Level", "Pump1", "Pump2"]
        return {"variables": [{"name": n} for n in names if name_filter.lower() in n.lower()]}

    @operation("ce.variables.update", Effect.EDIT_SESSION, registry=registry)
    def update_variable(ctx, name: str, comment: str = "") -> dict:
        """Update a variable."""
        calls.append(("update", name, comment))
        return {"updated": name}

    @operation("ce.build.build", Effect.EDIT_SESSION, registry=registry)
    def build(ctx) -> dict:
        """Fail like a vendor call."""
        calls.append(("build",))
        raise RuntimeError("build failed: 3 errors")

    @operation("ce.project.slow", Effect.READ, registry=registry)
    def slow(ctx, seconds: float = 2.0) -> dict:
        """Sleep on the host."""
        calls.append(("slow:start",))
        time.sleep(seconds)
        calls.append(("slow:end",))
        return {"slept": seconds}

    @operation("rc.config.inventory", Effect.READ, registry=registry)
    def inventory(ctx, path: ReadPath) -> dict:
        """Inventory a project path."""
        calls.append(("inventory", path))
        return {"path": path, "dtms": []}

    @operation("plc.plan_transfer", Effect.READ, min_profile="full", registry=registry)
    def plan_transfer(ctx, direction: str = "pc_to_plc") -> dict:
        """Plan a transfer."""
        return TicketRequest(op="plc.transfer", parameters={"direction": direction}, summary="transfer",
                             target={"kind": "test"})

    @operation("plc.transfer", Effect.PHYSICAL, planner="plc.plan_transfer", registry=registry)
    def transfer(ctx, direction: str = "pc_to_plc") -> dict:
        """Transfer (must never run from a script)."""
        calls.append(("PHYSICAL transfer",))
        return {}

    @operation("sim.start", Effect.SIMULATOR, registry=registry)
    def start(ctx) -> dict:
        """Start the simulator (must never run from a script)."""
        calls.append(("SIMULATOR start",))
        return {}

    @operation("tickets.commit", Effect.PHYSICAL, tool="commit_ticket", registry=registry)
    def commit(ctx, ticket_id: str) -> dict:
        """Commit."""
        calls.append(("COMMIT",))
        return {}

    return registry


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="semcp-exec-")
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.calls = []
        policy = ToolPolicy({"CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": "1",
                             "CE_MCP_READ_ROOTS": str(self.workspace), "CE_MCP_WRITE_ROOTS": str(self.workspace)})
        self.dispatcher = Dispatcher(fake_registry(self.calls), policy, SimpleNamespace())
        self.context = SimpleNamespace(session_dirty=None)
        self.project = str(self.workspace / "site.PRJ")

    def executor(self, **options):
        return SubprocessExecutor(self.dispatcher, workspace=self.workspace, context=self.context, **options)

    def test_result_print_calls_and_run_log(self):
        reply = self.executor().run(
            f"PROJECT = {self.project!r}\n"
            "vs = ce.variables.list('pump')\n"
            "print('found', len(vs['variables']))\n"
            "for v in vs['variables']:\n"
            "    ce.variables.update(v['name'], comment='checked')\n"
            "p = rc.project_at(PROJECT)\n"
            "result = {'names': [v['name'] for v in vs['variables']], 'inv': p.inventory()['path']}\n")
        self.assertTrue(reply["ok"], reply["error"])
        self.assertEqual(reply["result"], {"names": ["Pump1", "Pump2"], "inv": self.project})
        outside = self.executor().run("result = rc.config.inventory('C:/elsewhere/site.PRJ')\n")
        self.assertEqual(outside["error"]["type"], "PolicyDenied")
        self.assertEqual(reply["stdout"], "found 2\n")
        self.assertEqual([c["op"] for c in reply["calls"]],
                         ["ce.variables.list", "ce.variables.update", "ce.variables.update", "rc.config.inventory"])
        self.assertEqual([c["mutation"] for c in reply["calls"]], [False, True, True, False])
        self.assertEqual(len(reply["mutations"]), 2)
        self.assertIn('"name":"Pump1"', reply["mutations"][0]["args"])
        run_dir = Path(reply["run_dir"])
        self.assertEqual(run_dir.parent, self.workspace / ".semcp" / "runs")
        self.assertIn("ce.variables.list('pump')", (run_dir / "script.py").read_text(encoding="utf-8"))
        self.assertEqual(len((run_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines()), 4)
        self.assertEqual((run_dir / "stdout.txt").read_text(encoding="utf-8"), "found 2\n")
        stored = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["result"]["names"], ["Pump1", "Pump2"])
        self.assertIsNone(self.context.session_dirty)

    def test_error_traceback_hints_and_dirty_session(self):
        reply = self.executor().run(
            "def go():\n"
            "    ce.variables.update('Motor', comment='x')\n"
            "    return ce.build.build()\n"
            "result = go()\n")
        self.assertFalse(reply["ok"])
        error = reply["error"]
        self.assertEqual(error["type"], "OperationFailed")
        self.assertIn("build failed: 3 errors", error["message"])
        self.assertIn("line 4, in <module>", error["traceback"])
        self.assertIn("line 3, in go", error["traceback"])
        self.assertNotIn("worker.py", error["traceback"])
        self.assertEqual(error["line"], 3)
        self.assertTrue(reply["session_dirty"])
        self.assertEqual(self.context.session_dirty["run_id"], reply["run_id"])

        typo = self.executor().run("result = ce.variables.lst()\n")
        self.assertEqual(typo["error"]["type"], "UnknownOperation")
        self.assertEqual(typo["error"]["hints"], ["ce.variables.list"])
        name = self.executor().run("result = rcc.config\n")
        self.assertEqual(name["error"]["type"], "NameError")
        self.assertIn("rc", name["error"]["hints"])
        syntax = self.executor().run("result = (\n")
        self.assertEqual(syntax["error"]["type"], "SyntaxError")
        caught = self.executor().run(
            "try:\n    ce.build.build()\nexcept OperationFailed as e:\n    result = e.code\n")
        self.assertTrue(caught["ok"])
        self.assertEqual(caught["result"], "failed")
        bad = self.executor().run("result = {1, 2}\n")
        self.assertIn("not JSON-serialisable", bad["error"]["message"])

    def test_timeout_kills_the_worker(self):
        started = time.monotonic()
        reply = self.executor().run("while True:\n    pass\n", timeout_s=2)
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["type"], "TimeoutError")

    def test_timeout_lets_an_in_flight_call_finish_and_dispatches_nothing_further(self):
        reply = self.executor().run("ce.project.slow(seconds=2.5)\nce.variables.list()\nresult = 1\n", timeout_s=1)
        self.assertEqual(reply["error"]["type"], "TimeoutError")
        self.assertEqual(self.calls, [("slow:start",), ("slow:end",)])
        self.assertEqual([c["op"] for c in reply["calls"]], ["ce.project.slow"])

    def test_operation_limit_and_mutation_budget(self):
        limited = self.executor(limits=Limits(max_operations=5)).run(
            "for i in range(10):\n    ce.variables.list()\n")
        self.assertEqual(limited["error"]["type"], "LimitExceeded")
        self.assertEqual(sum(1 for call in self.calls if call[0] == "list"), 5)
        self.calls.clear()
        budget = self.executor(limits=Limits(mutation_budget=3)).run(
            "n = 0\n"
            "for i in range(6):\n"
            "    try:\n        ce.variables.update('Motor', comment=str(i))\n        n += 1\n"
            "    except LimitExceeded:\n        pass\n"
            "result = {'done': n, 'still_reads': len(ce.variables.list()['variables'])}\n")
        self.assertTrue(budget["ok"], budget["error"])
        # A spent mutation budget refuses further mutations only; reads still run.
        self.assertEqual(budget["result"], {"done": 3, "still_reads": 4})
        self.assertEqual(sum(1 for call in self.calls if call[0] == "update"), 3)
        self.assertEqual([c.get("error") for c in budget["calls"] if c["mutation"]][3:], ["limit_exceeded"] * 3)

    def test_output_cap_keeps_full_text_in_the_run_directory(self):
        reply = self.executor().run("print('x' * 50000)\nresult = list(range(10))\n")
        self.assertTrue(reply["ok"])
        self.assertLessEqual(len(reply["stdout"]) + len(json.dumps(reply["result"])), 20_000 + 40)
        self.assertTrue(any("stdout.txt" in note for note in reply["notes"]))
        self.assertEqual(len((Path(reply["run_dir"]) / "stdout.txt").read_text(encoding="utf-8")), 50001)
        big = self.executor().run("result = ['y' * 100] * 1000\n")
        self.assertTrue(big["result"]["truncated"])
        self.assertLessEqual(len(json.dumps(big["result"])), 20_000)
        stored = json.loads((Path(big["run_dir"]) / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(stored["result"]), 1000)

    def test_scripts_cannot_reach_physical_simulator_or_commit(self):
        reply = self.executor().run(
            "out = {}\n"
            "for name, call in [('transfer', lambda: plc.transfer()), ('sim', lambda: sim.start()),\n"
            "                   ('commit', lambda: ce.variables.list._channel.call('tickets.commit', {'ticket_id': 'x'})),\n"
            "                   ('commit_tool', lambda: ce.variables.list._channel.call('commit_ticket', {'ticket_id': 'x'}))]:\n"
            "    try:\n        call()\n        out[name] = 'RAN'\n"
            "    except PolicyDenied as e:\n        out[name] = e.code\n"
            "ticket = plc.plan_transfer()\n"
            "out['ticket'] = sorted(ticket)\n"
            "result = out\n")
        self.assertTrue(reply["ok"], reply["error"])
        result = reply["result"]
        self.assertEqual([result[k] for k in ("transfer", "sim", "commit", "commit_tool")], ["policy_denied"] * 4)
        self.assertIn("ticket_id", result["ticket"])
        self.assertFalse(any(call[0] in ("PHYSICAL transfer", "SIMULATOR start", "COMMIT") for call in self.calls))
        pending = self.dispatcher.pending_tickets()
        self.assertEqual(len(pending), 1)

    def test_crashing_worker_is_reported_and_the_host_carries_on(self):
        crashed = self.executor().run("import os\nce.variables.list()\nos._exit(7)\n")
        self.assertFalse(crashed["ok"])
        self.assertEqual(crashed["error"]["type"], "WorkerExited")
        self.assertIn("exit code 7", crashed["error"]["message"])
        self.assertEqual([c["op"] for c in crashed["calls"]], ["ce.variables.list"])
        after = self.executor().run("result = len(ce.variables.list()['variables'])\n")
        self.assertTrue(after["ok"], after["error"])
        self.assertEqual(after["result"], 4)

    def test_status_reports_the_executor_and_last_run(self):
        executor = self.executor()
        self.assertEqual(executor.status()["executor"], "subprocess")
        reply = executor.run("result = 1\n")
        status = executor.status()
        self.assertEqual(status["last_run"]["run_id"], reply["run_id"])
        self.assertNotIn("isolation", status)


class WorkspaceDataTests(unittest.TestCase):
    """ws.save_json / ws.load_json through the real registry (no vendor code is reached)."""

    def test_save_load_list_and_name_sanitising(self):
        with tempfile.TemporaryDirectory(prefix="semcp-ws-") as directory:
            settings = Settings(tool_profile="offline", workspace=directory, read_roots=directory,
                                write_roots=directory)
            policy = ToolPolicy(settings=settings)
            context = SimpleNamespace(settings=settings, policy=policy, online_enabled=False, session_dirty=None)
            dispatcher = Dispatcher(load_operations(), policy, context)
            executor = SubprocessExecutor(dispatcher, workspace=Path(directory), context=context)
            first = executor.run("ws.save_json('site-a', {'pumps': [1, 2]})\nresult = session.capabilities()['profile']\n")
            self.assertTrue(first["ok"], first["error"])
            self.assertEqual(first["result"], "offline")
            self.assertTrue((Path(directory) / ".semcp" / "data" / "site-a.json").is_file())
            second = executor.run(
                "out = {'loaded': ws.load_json('site-a'), 'names': ws.list()}\n"
                "for bad in ['../escape', 'a/b', '']:\n"
                "    try:\n        ws.save_json(bad, 1)\n        out[bad] = 'saved'\n"
                "    except ApiError as e:\n        out[bad] = e.code\n"
                "result = out\n")
            self.assertTrue(second["ok"], second["error"])
            self.assertEqual(second["result"]["loaded"], {"pumps": [1, 2]})
            self.assertEqual(second["result"]["names"], ["site-a"])
            for bad in ("../escape", "a/b", ""):
                self.assertEqual(second["result"][bad], "failed")
            self.assertFalse((Path(directory) / ".semcp" / "escape.json").exists())


class WorkerHygieneTests(unittest.TestCase):
    FORBIDDEN = ("win32", "pywintypes", "pythoncom", "comtypes", "pymodbus", "pydantic", "mcp", "anyio", "lxml",
                 "xlrd", "schneider_plc_rtu_mcp.pserver", "schneider_plc_rtu_mcp.products",
                 "schneider_plc_rtu_mcp.fieldbus", "schneider_plc_rtu_mcp.api", "schneider_plc_rtu_mcp.core",
                 "schneider_plc_rtu_mcp.mcp", "schneider_plc_rtu_mcp.codemode.executor")

    def test_worker_loads_no_vendor_or_server_modules(self):
        with tempfile.TemporaryDirectory(prefix="semcp-probe-") as directory:
            process = launch_worker(worker_command(), cwd=Path(directory))
            try:
                process.stdin.write(b'{"jsonrpc":"2.0","method":"run","params":{"probe":true}}\n')
                process.stdin.flush()
                reply = json.loads(process.stdout.readline())
            finally:
                stop_worker(process)
        modules = reply["params"]["result"]
        self.assertIn("schneider_plc_rtu_mcp.codemode.worker", modules)
        leaked = [name for name in modules
                  if any(name == prefix or name.startswith(prefix + ".") or
                         (prefix in ("win32",) and name.startswith(prefix)) for prefix in self.FORBIDDEN)]
        self.assertEqual(leaked, [])
        self.assertFalse(any(name.startswith(("_ctypes", "ctypes", "socket", "_socket", "subprocess"))
                             for name in modules), modules)


if __name__ == "__main__":
    unittest.main()
