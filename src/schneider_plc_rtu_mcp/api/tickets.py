"""Ticket commit: the one classic route from a plan to equipment."""

from __future__ import annotations

from ..core.registry import Effect, operation


@operation("tickets.commit", Effect.PHYSICAL, tool="commit_ticket")
def commit_ticket(ctx, ticket_id: str) -> dict:
    """Commit a planned ticket after the user confirms it directly.

    Call this only when the user asks to commit a ticket returned by a plan_*
    tool. The server re-checks the ticket (not expired or used, project files,
    target, profile and online opt-in unchanged), then asks the user itself:
    through MCP elicitation if the client supports it, otherwise in a Windows
    confirmation dialog. If the user declines or does not answer, the ticket
    is void. Scripts can never commit tickets."""
    # The dispatcher routes this operation to Dispatcher.commit; the body never runs.
    raise PermissionError("commit_ticket is handled by the dispatcher")
