"""Classic MCP tools generated from the operation registry.

Each permitted operation becomes one FastMCP tool under its legacy name. The
tool's public signature is the operation's signature without the context, so
the input schema is unchanged from v0.20. Every call goes through
``Dispatcher.invoke(..., Caller.TOOL)``.

Ticketed operations (PHYSICAL, SIMULATOR) keep their legacy tools as aliases:
the tool plans through the operation's ``planner`` and then commits the
ticket in the same call, so the user is asked to confirm exactly as with
``commit_ticket``. ``commit_ticket`` itself confirms through MCP elicitation
when the client supports it, else the server's own dialog. Operations marked
``classic=False`` get no tool.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, is_typeddict

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations

from ..core.dispatcher import COMMIT_OP, Caller
from ..core.registry import ONLINE_EFFECTS, Effect, Operation
from .confirmation import mcp_confirmer

if TYPE_CHECKING:
    from .app import ServerContext


def read_only(op: Operation) -> bool:
    """v0.20 marked as read-only exactly the reads every profile could run."""
    return op.effect is Effect.READ and op.min_profile == "inspect"


def annotations_for(op: Operation) -> ToolAnnotations:
    hint = read_only(op)
    return ToolAnnotations(
        readOnlyHint=hint,
        destructiveHint=not hint,
        idempotentHint=hint,
        openWorldHint=op.effect in ONLINE_EFFECTS,
    )


REQUEST_CONTEXT = "mcp_request_context"


def _with_signature(function: Callable, op: Operation, *, request_context: bool = False) -> Callable:
    """Give a generated wrapper the operation's name, docs and public signature.

    FastMCP builds the input schema from ``__signature__`` and the annotations,
    so the context parameter never appears. With ``request_context`` the
    wrapper also receives FastMCP's request ``Context``, which FastMCP injects
    and leaves out of the schema.
    """
    function.__name__ = op.tool_name
    function.__qualname__ = op.tool_name
    function.__doc__ = op.function.__doc__
    function.__module__ = op.function.__module__
    signature = op.signature
    annotations = dict(op.hints)
    if is_typeddict(signature.return_annotation):
        # Typed return models document code-mode stubs; classic tools keep the
        # v0.20 ``dict`` output (no strict output schema over optional keys).
        signature = signature.replace(return_annotation=dict)
        annotations["return"] = dict
    if request_context:
        extra = inspect.Parameter(REQUEST_CONTEXT, inspect.Parameter.KEYWORD_ONLY, default=None,
                                  annotation=Context)
        signature = signature.replace(parameters=[*signature.parameters.values(), extra])
        annotations[REQUEST_CONTEXT] = Context
    function.__signature__ = signature
    function.__annotations__ = annotations
    return function


def _ticketed(op: Operation) -> bool:
    return op.name == COMMIT_OP or op.planner is not None


def install(context: "ServerContext", op: Operation, *, register: bool = True) -> Callable | None:
    """Register one operation as a classic tool if the profile permits it.

    Returns a synchronous callable that dispatches with ``Caller.TOOL``; it is
    kept in ``context.tools`` even when the profile hides the tool or
    ``register`` is False (the code-mode surface lists only a few classic tools).
    """
    if not op.classic:
        return None
    if _ticketed(op):
        return _install_ticketed(context, op, register=register)
    dispatcher = context.dispatcher
    signature = op.signature

    def call(*args, **kwargs):
        arguments = signature.bind(*args, **kwargs).arguments
        return dispatcher.invoke(op.name, dict(arguments), Caller.TOOL)

    _with_signature(call, op)

    if register and dispatcher.allowed(op, Caller.TOOL):
        async def asynchronous(**kwargs):
            # Keep JSON-RPC responsive while vendor calls run; the dispatcher
            # serialises whole calls so a session edit cannot interleave.
            return await dispatcher.invoke_async(op.name, kwargs, Caller.TOOL)

        _with_signature(asynchronous, op)
        context.mcp.tool(name=op.tool_name, annotations=annotations_for(op))(asynchronous)
    context.tools[op.tool_name] = call
    return call


def _install_ticketed(context: "ServerContext", op: Operation, *, register: bool = True) -> Callable:
    """commit_ticket, or a legacy alias that plans through ``op.planner`` and commits."""
    dispatcher = context.dispatcher
    signature = op.signature

    def call(*args, **kwargs):
        arguments = dict(signature.bind(*args, **kwargs).arguments)
        if op.name == COMMIT_OP:
            return dispatcher.commit(arguments.get("ticket_id"), Caller.TOOL, confirm=context.confirmer)
        view = dispatcher.invoke(op.planner, arguments, Caller.TOOL)
        return dispatcher.commit(view["ticket_id"], Caller.TOOL, confirm=context.confirmer)

    _with_signature(call, op)

    if register and dispatcher.allowed(op, Caller.TOOL):
        async def asynchronous(**kwargs):
            request = kwargs.pop(REQUEST_CONTEXT, None)
            confirm = mcp_confirmer(request, context.confirmer)
            if op.name == COMMIT_OP:
                ticket_id = kwargs.get("ticket_id")
            else:
                view = await dispatcher.invoke_async(op.planner, kwargs, Caller.TOOL)
                ticket_id = view["ticket_id"]
            return await dispatcher.commit_async(ticket_id, Caller.TOOL, confirm_async=confirm)

        _with_signature(asynchronous, op, request_context=True)
        context.mcp.tool(name=op.tool_name, annotations=annotations_for(op))(asynchronous)
    context.tools[op.tool_name] = call
    return call


def install_all(context: "ServerContext", only: "set[str] | frozenset[str] | None" = None) -> None:
    """Install every operation; with ``only``, register just those tool names with MCP."""
    for op in context.dispatcher.registry:
        install(context, op, register=only is None or op.tool_name in only)

