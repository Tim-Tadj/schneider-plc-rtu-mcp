"""Portable Windows entry point with a fixed offline project boundary.

The frozen executable (``schneider-plc-rtu-mcp.exe``) runs this script. It has
three modes:

- ``--script-worker``: the code-mode script worker. The executor re-enters the
  frozen executable with this flag for every ``run_script``; it is dispatched
  before anything else is imported, so a worker never loads the server,
  pywin32 or vendor code.
- ``--self-check`` and ``--configure-bundle``: used by ``Setup.ps1``.
- no arguments: confine the settings to one disposable workspace in the
  offline profile, then start the MCP server over stdio.
"""

import sys

WORKER_FLAG = "--script-worker"

if __name__ == "__main__" and sys.argv[1:2] == [WORKER_FLAG]:
    from schneider_plc_rtu_mcp.codemode.worker import main as _worker_main

    _worker_main()
    sys.exit(0)

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

APP_DIRECTORY = "schneider-plc-rtu-mcp"
EXECUTABLE = "schneider-plc-rtu-mcp.exe"
# Settings the launcher fixes; any inherited value (or legacy CE_MCP_ alias) is replaced.
CONFINED = ("WORKSPACE", "TOOL_PROFILE", "ENABLE_ONLINE", "READ_ROOTS", "WRITE_ROOTS")


def _setting(environment, name):
    """A setting by its SEMCP_ name, else its legacy CE_MCP_ alias."""
    for key in ("SEMCP_" + name, "CE_MCP_" + name):
        if environment.get(key):
            return environment[key]
    return None


def validate_workspace(workspace, installation):
    raw = str(workspace)
    if raw.startswith(("\\\\", "//")) or any(value in raw for value in ("://", ";", "${")) or ":" in raw[2:]:
        raise ValueError("Workspace must be one local directory, without network paths or placeholders")
    workspace = Path(raw).expanduser().resolve()
    installation = Path(installation).resolve()
    if str(workspace).startswith(("\\\\", "//")):
        raise ValueError("Workspace must be a local directory")
    if installation.is_relative_to(workspace) or (workspace.is_relative_to(installation) and not workspace.is_relative_to(installation / "workspace")):
        raise ValueError("Use a separate disposable project workspace, outside the installation")
    return workspace


def discover_xpdf(environment=None):
    environment = os.environ if environment is None else environment
    program_data = environment.get("ProgramData", r"C:\ProgramData")
    if str(program_data).startswith(("\\\\", "//")) or "://" in str(program_data):
        raise ValueError("ProgramData must be local to discover the installed SCADAPack XPDF")
    candidates = sorted((Path(program_data) / "Schneider Electric" / "CommonControlExpert").glob("*/Xpdf/SCBForSCADAPack.xpdf"))
    candidates = [path for path in candidates if path.is_file()]
    if len(candidates) > 1:
        raise ValueError("Multiple SCADAPack XPDF files found; choose one using SEMCP_XPDF_CONTEXT or --xpdf-context")
    return candidates[0].resolve() if candidates else None


def prepare_environment(installation, environment=None):
    environment = os.environ if environment is None else environment
    default = Path(environment.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_DIRECTORY / "workspace"
    workspace = validate_workspace(_setting(environment, "WORKSPACE") or default, installation)
    xpdf = _setting(environment, "XPDF_CONTEXT") or discover_xpdf(environment)
    workspace.mkdir(parents=True, exist_ok=True)
    for name in CONFINED + ("XPDF_CONTEXT",):
        environment.pop("CE_MCP_" + name, None)
    environment.update({"SEMCP_WORKSPACE": str(workspace), "SEMCP_TOOL_PROFILE": "offline",
                        "SEMCP_ENABLE_ONLINE": "0", "SEMCP_READ_ROOTS": str(workspace),
                        "SEMCP_WRITE_ROOTS": str(workspace)})
    if xpdf:
        environment["SEMCP_XPDF_CONTEXT"] = str(xpdf)
    os.chdir(workspace)
    return workspace


def self_check():
    import pythoncom  # noqa: F401
    import pywintypes  # noqa: F401
    import win32com.client  # noqa: F401
    from schneider_plc_rtu_mcp import __version__
    from schneider_plc_rtu_mcp.products.remoteconnect.native import client as native_bridge

    missing = [source.name for source in native_bridge._source_paths() if not source.is_file()]
    if missing:
        raise ValueError("Portable server is missing native bridge sources: " + ", ".join(missing))
    return {"version": __version__, "pywin32_imports": "passed", "native_bridge_source": "present",
            "vendor_runtime_started": False}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == [WORKER_FLAG]:
        from schneider_plc_rtu_mcp.codemode.worker import main as worker_main

        worker_main()
        return
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-check", action="store_true")
    mode.add_argument("--configure-bundle", type=Path)
    parser.add_argument("--workspace")
    parser.add_argument("--xpdf-context")
    parser.add_argument("--remoteconnect-home", default="")
    args = parser.parse_args(argv)
    try:
        if args.self_check:
            print(json.dumps(self_check()))
        elif args.configure_bundle:
            from configure import configure

            configure(args.configure_bundle, args.workspace, args.xpdf_context, args.remoteconnect_home)
        else:
            if args.workspace or args.xpdf_context or args.remoteconnect_home:
                parser.error("Use --configure-bundle for installation options, or SEMCP_WORKSPACE when launching")
            installation = Path(sys.executable).resolve().parent.parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
            prepare_environment(installation)
            from schneider_plc_rtu_mcp.mcp.app import main as serve

            serve()
            _detach_closed_streams()
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


def _detach_closed_streams():
    """The stdio transport closes stdout when the client disconnects; the frozen bootloader would
    then report a ValueError while flushing it at exit. Point closed streams at the null device."""
    # The bootloader flushes both sys.stdout and sys.__stdout__ (and the stderr pair).
    for name in ("stdout", "__stdout__", "stderr", "__stderr__"):
        stream = getattr(sys, name, None)
        if stream is not None and stream.closed:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


if __name__ == "__main__":
    main()
