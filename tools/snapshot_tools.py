"""Dump the MCP tool surface (names, annotations, input schemas) for one profile as JSON.

Usage: python tools/snapshot_tools.py [module] <out.json>
The module defaults to schneider_plc_rtu_mcp.mcp.app. A module with
build_server(settings) is built from the environment; an older module exposing a
FastMCP instance as ``mcp`` or ``app`` is used directly, as it reads the
environment at import time. Profile and online opt-in come from the environment.
"""
import asyncio
import importlib
import json
import sys

DEFAULT_MODULE = "schneider_plc_rtu_mcp.mcp.app"


def load_server(module: str):
    server = importlib.import_module(module)
    if hasattr(server, "build_server"):
        from schneider_plc_rtu_mcp.core.settings import Settings

        return server.build_server(Settings.from_env())
    return getattr(server, "mcp", None) or getattr(server, "app")


async def snapshot(module: str = DEFAULT_MODULE) -> dict:
    tools = await load_server(module).list_tools()
    return {
        t.name: {
            "annotations": t.annotations.model_dump(exclude_none=True) if t.annotations else None,
            "inputSchema": t.inputSchema,
        }
        for t in sorted(tools, key=lambda t: t.name)
    }


async def main(module: str, out: str) -> None:
    data = await snapshot(module)
    with open(out, "w", encoding="utf8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    print(out, len(data))


if __name__ == "__main__":
    arguments = sys.argv[1:]
    if len(arguments) == 1:
        arguments.insert(0, DEFAULT_MODULE)
    asyncio.run(main(*arguments))
