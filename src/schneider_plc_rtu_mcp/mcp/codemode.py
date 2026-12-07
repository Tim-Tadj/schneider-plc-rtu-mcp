"""Code-mode MCP tools: search_api, describe_api and run_script, plus the api-overview prompt and resource.

The default surface (``SEMCP_SURFACE=code``) is these three tools with the
classic ``get_status`` and ``commit_ticket``. Scripts call the same
dispatcher as classic tools, with ``Caller.SCRIPT``.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Literal

import anyio
from mcp.types import ToolAnnotations

from ..codemode.executor import SubprocessExecutor
from ..codemode.search import ApiIndex
from ..core.workspace import workspace_root

if TYPE_CHECKING:
    from .app import ServerContext

SURFACES = ("code", "classic", "both")

SEARCH_DESCRIPTION = """Search the script API by keywords and list matching operations.

Only operations this server's profile permits are listed. detail: "names" (default), "summary" (typed
signature and summary) or "full" (stub with docstring). namespace narrows the search, e.g. "ce.variables" or
"rc"; an empty query lists the namespace. Operations marked plan_only cannot run in a script: plan them and
ask the user to commit the ticket. Next: describe_api for exact signatures, then run_script."""

DESCRIBE_DESCRIPTION = """Return Python stubs for API operations or namespaces: typed signatures, return
models, docstrings and effects, e.g. names=["ce.variables", "rc.config.export"]. Unknown names come back with
the nearest matches. Use the signatures exactly as shown in run_script."""

RUN_DESCRIPTION = """Run a short Python script against the engineering API in a fresh child interpreter.

Discover first: search_api to find operations, describe_api for their typed signatures. Then write one
script that does the whole job.

Contract:
- ce, rc, plc, modbus, sim, session and ws are pre-imported. Call operations as functions, e.g.
  ce.variables.list(name_filter="Pump"). They return JSON-like values and raise ApiError subclasses
  (PolicyDenied, InvalidArguments, UnknownOperation, OperationFailed, LimitExceeded).
- Set result = <JSON-serialisable value>; print() for notes. Result plus stdout are capped at 20 000
  characters; the rest stays in the run directory.
- PHYSICAL and SIMULATOR operations (device downloads and writes, run/stop, simulator start/stop) are
  plan-only: call the plan_* operation, put the ticket id in result and ask the user to commit it with
  commit_ticket. Scripts can never commit.
- Nothing is saved automatically. If a script fails after editing the open application, get_status reports
  the session as dirty. Open projects persist between runs; keep data with ws.save_json / ws.load_json.
- The working directory is the run's scratch directory (SCRATCH). Limits: timeout_s (default 120, at most
  600), 500 API calls and 200 mutating calls per run.

Returns run_id, ok, result, stdout, error (type, message, script traceback, hints), the calls made and
every mutation itemised."""


def api_index(context: "ServerContext") -> ApiIndex:
    dispatcher = context.dispatcher
    return ApiIndex(dispatcher.registry, dispatcher.policy.allows, dispatcher.policy.profile)


def new_executor(context: "ServerContext") -> SubprocessExecutor:
    return SubprocessExecutor(context.dispatcher, workspace=workspace_root(context.settings), context=context)


def install(context: "ServerContext") -> None:
    """Register the code-mode tools, prompt and resource on the context's FastMCP app."""
    server = context.mcp
    index = api_index(context)
    if context.code_mode is None:
        context.code_mode = new_executor(context)
    executor = context.code_mode

    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @server.tool(name="search_api", description=SEARCH_DESCRIPTION, annotations=read_only)
    def search_api(query: str = "", detail: Literal["names", "summary", "full"] = "names",
                   namespace: str | None = None, limit: int = 20) -> dict:
        return index.search(query, detail=detail, namespace=namespace, limit=limit)

    @server.tool(name="describe_api", description=DESCRIBE_DESCRIPTION, annotations=read_only)
    def describe_api(names: list[str]) -> str:
        return index.describe(names)

    @server.tool(name="run_script", description=RUN_DESCRIPTION,
                 annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False,
                                             openWorldHint=False))
    async def run_script(code: str, timeout_s: int = 120) -> dict:
        # One script at a time, and no classic call interleaves with it.
        return await anyio.to_thread.run_sync(functools.partial(executor.run, code, timeout_s),
                                              limiter=context.dispatcher.limiter)

    @server.prompt(name="api-overview", description="The script API namespaces with one-line summaries.")
    def api_overview_prompt() -> str:
        return index.overview()

    @server.resource("api://overview", name="api-overview", mime_type="text/plain",
                     description="The script API namespaces with one-line summaries.")
    def api_overview_resource() -> str:
        return index.overview()
