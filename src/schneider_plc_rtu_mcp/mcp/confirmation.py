"""Confirmation of ticket commits for MCP requests: elicit, else the server's own dialog.

If the connected client advertised the elicitation capability in its
``initialize`` request, the server asks the user through ``elicitation/create``
(form mode) with the ticket description and a single confirmation field.
Otherwise it shows its own Windows dialog (``core.confirm``). A declined,
cancelled, failed or timed-out elicitation is a refusal; it does not fall
back to the dialog. With neither channel the commit is refused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import anyio
from mcp import types
from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field

from ..core.confirm import Confirmation, Confirmer, auto_confirmer, describe


class ConfirmCommit(BaseModel):
    """The elicitation form: one explicit confirmation."""

    confirm: bool = Field(default=False, title="Run this operation now",
                          description="Tick only if you requested this operation and the target is safe to change.")


def client_supports_elicitation(ctx: Context | None) -> bool:
    """Whether the client declared ``capabilities.elicitation`` when it initialised."""
    if ctx is None:
        return False
    try:
        session = ctx.session
    except (ValueError, AttributeError, LookupError):
        return False
    try:
        return bool(session.check_client_capability(
            types.ClientCapabilities(elicitation=types.ElicitationCapability())))
    except Exception:
        return False


def mcp_confirmer(ctx: Context | None, dialog: Confirmer) -> Callable[[object], Awaitable[Confirmation]]:
    """An async confirmer for one MCP request: elicitation if supported, else ``dialog``.

    When ``dialog`` is ``auto_confirmer`` (SEMCP_AUTO_CONFIRM), nobody is asked.
    """

    async def confirm(ticket) -> Confirmation:
        if dialog is auto_confirmer:
            return auto_confirmer(ticket)
        if client_supports_elicitation(ctx):
            message = describe(ticket) + "\n\nConfirm to run it now; decline to cancel and void the ticket."
            try:
                with anyio.fail_after(max(1.0, ticket.seconds_left())):
                    result = await ctx.elicit(message, ConfirmCommit)
            except TimeoutError:
                return Confirmation(False, "elicitation", "timed out")
            except Exception as exc:
                return Confirmation(False, "elicitation", f"elicitation failed ({type(exc).__name__})")
            if result.action == "accept" and getattr(result.data, "confirm", False) is True:
                return Confirmation(True, "elicitation")
            if result.action == "accept":
                return Confirmation(False, "elicitation", "accepted without ticking the confirmation")
            verb = {"decline": "declined", "cancel": "cancelled"}.get(result.action, str(result.action))
            return Confirmation(False, "elicitation", f"{verb} by the user")
        return await anyio.to_thread.run_sync(dialog, ticket)

    return confirm
