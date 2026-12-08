"""The default code-mode surface through a real MCP client session over stdio.

The server child refuses every vendor, simulator and Modbus activation (as in
test_mcp_protocol). run_script starts a real worker process.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


REPOSITORY = Path(__file__).resolve().parents[1]

_CHILD_BOOTSTRAP = """
import runpy
from schneider_plc_rtu_mcp.pserver.session import PServerSession
from schneider_plc_rtu_mcp.fieldbus.modbus import ModbusClient
from schneider_plc_rtu_mcp.products.remoteconnect.native import client as native_bridge

def refuse(*args, **kwargs):
    raise AssertionError("Protocol test attempted vendor or equipment activation")

PServerSession._init_com = staticmethod(refuse)
PServerSession._broker = staticmethod(refuse)
# Status without a COM apartment: report no application, as an idle session does.
PServerSession.get_status = lambda self: {"session": "no application open"}
for name in ("connect", "disconnect", "read_one", "write_one"):
    setattr(ModbusClient, name, refuse)
native_bridge._run = refuse
native_bridge._build_bridge = refuse
from schneider_plc_rtu_mcp.core import confirm as confirm_module
confirm_module.show_dialog = lambda title, message, timeout_s: "no"
runpy.run_module("schneider_plc_rtu_mcp", run_name="__main__")
"""

SCRIPT = """
caps = session.capabilities()
ws.save_json("protocol-probe", {"profile": caps["profile"]})
print("profile is", caps["profile"])
names = [op for op in dir(ce.variables)]
result = {"profile": caps["profile"], "loaded": ws.load_json("protocol-probe"), "variables_api": names}
"""


class CodeModeProtocolTests(unittest.TestCase):
    def test_code_surface_over_stdio(self):
        anyio.run(self._exercise)

    async def _exercise(self):
        with tempfile.TemporaryDirectory(prefix="mcp-codemode-") as directory:
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith(("SEMCP_", "CE_MCP_"))}
            environment.update({
                "CE_MCP_TOOL_PROFILE": "offline", "CE_MCP_ENABLE_ONLINE": "0",
                "CE_MCP_READ_ROOTS": directory, "CE_MCP_WRITE_ROOTS": directory,
                "SEMCP_WORKSPACE": directory, "PYTHONPATH": str(REPOSITORY / "src"),
                "PYTHONIOENCODING": "utf-8",
            })
            parameters = StdioServerParameters(command=sys.executable, args=["-c", _CHILD_BOOTSTRAP],
                                               env=environment, cwd=directory)
            with open(os.devnull, "w") as errlog:
                async with stdio_client(parameters, errlog=errlog) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=60)) as session:
                        await self._session(session, Path(directory))

    async def _session(self, session, workspace):
        initialized = await session.initialize()
        self.assertIn("run_script", initialized.instructions)
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        self.assertEqual(sorted(tools), ["describe_api", "get_status", "run_script", "search_api"])
        self.assertIn("plan-only", tools["run_script"].description)

        found = await session.call_tool("search_api", {"query": "list variables", "detail": "summary"})
        self.assertFalse(found.isError)
        self.assertEqual(json.loads(found.content[0].text)["results"][0]["name"], "ce.variables.list")
        described = await session.call_tool("describe_api", {"names": ["ws", "ce.variabls"]})
        text = described.content[0].text
        self.assertIn("def save_json(name: str, obj: Any) -> SavedData:", text)
        self.assertIn("Did you mean", text)

        ran = await session.call_tool("run_script", {"code": SCRIPT, "timeout_s": 60})
        self.assertFalse(ran.isError, ran.content)
        payload = json.loads(ran.content[0].text)
        self.assertTrue(payload["ok"], payload["error"])
        self.assertEqual(payload["result"]["profile"], "offline")
        self.assertEqual(payload["result"]["loaded"], {"profile": "offline"})
        self.assertIn("list", payload["result"]["variables_api"])
        self.assertEqual(payload["stdout"], "profile is offline\n")
        self.assertEqual([call["op"] for call in payload["calls"]],
                         ["session.capabilities", "ws.save_json", "ws.load_json"])
        self.assertEqual([m["op"] for m in payload["mutations"]], ["ws.save_json"])
        run_dir = workspace / ".semcp" / "runs" / payload["run_id"]
        for name in ("script.py", "calls.jsonl", "result.json", "stdout.txt"):
            self.assertTrue((run_dir / name).is_file(), name)

        status = json.loads((await session.call_tool("get_status", {})).content[0].text)
        self.assertEqual(status["code_mode"]["executor"], "subprocess")
        self.assertEqual(status["code_mode"]["last_run"]["run_id"], payload["run_id"])

        prompts = await session.list_prompts()
        self.assertEqual([prompt.name for prompt in prompts.prompts], ["api-overview"])
        overview = await session.read_resource("api://overview")
        self.assertIn("ws (5)", overview.contents[0].text)


if __name__ == "__main__":
    unittest.main()
