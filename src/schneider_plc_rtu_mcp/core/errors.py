"""Structured errors raised by the operation registry and dispatcher.

Policy and argument errors subclass ``ValueError`` so classic MCP tools keep
reporting them as tool errors exactly as v0.20 did.
"""

from __future__ import annotations


class OperationError(Exception):
    """An operation could not be dispatched or failed while running."""

    code = "operation_error"

    def __init__(self, message: str, *, op: str | None = None, code: str | None = None,
                 details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.op = op
        if code is not None:
            self.code = code
        self.details = dict(details or {})

    def to_dict(self) -> dict:
        """JSON-ready form for script callers and run logs."""
        data = {"code": self.code, "op": self.op, "message": self.message}
        if self.details:
            data["details"] = self.details
        return data


class UnknownOperationError(OperationError, LookupError):
    """No operation or legacy tool has the requested name."""

    code = "unknown_operation"

    def __init__(self, name: str, suggestions: list[str]) -> None:
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"Unknown operation '{name}'.{hint}", op=name,
                         details={"suggestions": list(suggestions)})
        self.suggestions = list(suggestions)


class PolicyError(OperationError, ValueError):
    """The profile, caller or filesystem boundary refuses the call."""

    code = "policy_denied"


class ArgumentError(OperationError, ValueError):
    """The arguments do not bind to or validate against the operation."""

    code = "invalid_arguments"


class ExecutionError(OperationError):
    """The operation body raised; the original exception is the cause."""

    code = "failed"


class RegistrationError(TypeError):
    """An operation definition is invalid. Raised at import (fail closed)."""
