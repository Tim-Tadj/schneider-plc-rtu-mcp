"""The MCP tool surface must match the committed snapshots for every profile.

The classic surface (``SEMCP_SURFACE=classic``) must match the v0.20
snapshots; the default code-mode surface has its own snapshots. Each profile
is listed in a fresh interpreter because the profile and online opt-in are
process settings. Listing tools never activates vendor code.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
SNAPSHOTS = REPOSITORY / "tests" / "snapshots"
# Listing tools must not need vendor code; refuse it outright in the child.
_CHILD_BOOTSTRAP = """
import runpy
import sys
from schneider_plc_rtu_mcp.fieldbus.modbus import ModbusClient
from schneider_plc_rtu_mcp.products.remoteconnect.native import client as native_bridge
from schneider_plc_rtu_mcp.pserver.session import PServerSession

def refuse(*args, **kwargs):
    raise AssertionError("Tool listing attempted vendor or equipment activation")

PServerSession._init_com = staticmethod(refuse)
PServerSession._broker = staticmethod(refuse)
for name in ("connect", "disconnect", "read_one", "write_one"):
    setattr(ModbusClient, name, refuse)
native_bridge._run = refuse
native_bridge._build_bridge = refuse
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
CASES = {
    "inspect": ("inspect", "0"),
    "offline": ("offline", "0"),
    "full": ("full", "0"),
    "full_online": ("full", "1"),
}


def list_surface(profile: str, online: str, surface: str | None, directory: str) -> dict:
    """The tool surface of a server built in a fresh interpreter, as tools/snapshot_tools.py dumps it."""
    output = Path(directory) / "tools.json"
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("SEMCP_", "CE_MCP_"))}
    environment.update({
        "CE_MCP_TOOL_PROFILE": profile,
        "CE_MCP_ENABLE_ONLINE": online,
        "CE_MCP_READ_ROOTS": directory,
        "CE_MCP_WRITE_ROOTS": directory,
        "PYTHONPATH": str(REPOSITORY / "src"),
        "LOCALAPPDATA": directory,
        "TEMP": directory,
        "TMP": directory,
    })
    if surface is not None:
        environment["SEMCP_SURFACE"] = surface
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD_BOOTSTRAP, str(REPOSITORY / "tools" / "snapshot_tools.py"), str(output)],
        cwd=directory, env=environment, capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr[-2000:])
    return json.loads(output.read_text(encoding="utf-8"))


class ToolSurfaceSnapshotTests(unittest.TestCase):
    def test_code_surface_matches_snapshots(self):
        """The default surface is code mode: search_api, describe_api, run_script, get_status (+ commit_ticket)."""
        for snapshot, (profile, online) in CASES.items():
            with self.subTest(snapshot=snapshot), tempfile.TemporaryDirectory(prefix="tool-surface-") as directory:
                actual = list_surface(profile, online, None, directory)
                expected = json.loads((SNAPSHOTS / f"code_{snapshot}.json").read_text(encoding="utf-8"))
                self.assertEqual(sorted(actual), sorted(expected))
                self.assertEqual(actual, expected)

    def test_tool_surface_matches_v020_snapshots(self):
        for snapshot, (profile, online) in CASES.items():
            with self.subTest(snapshot=snapshot), tempfile.TemporaryDirectory(prefix="tool-surface-") as directory:
                actual = list_surface(profile, online, "classic", directory)
                expected = json.loads((SNAPSHOTS / f"v020_{snapshot}.json").read_text(encoding="utf-8"))
                self.assertEqual(sorted(actual), sorted(expected))
                self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
