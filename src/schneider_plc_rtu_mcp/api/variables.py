"""Global variable operations."""

from __future__ import annotations

from ..core.registry import Effect, operation
from .models import VariableList


@operation("ce.variables.list", Effect.READ, tool="list_variables")
def list_variables(ctx, name_filter: str = "", max_results: int = 200) -> VariableList:
    """List global variables with type, comment, topological address (%MW...,
    %I..., etc.) and initial value. name_filter does a case-insensitive
    substring match on the variable name."""
    if not 1 <= max_results <= 1000:
        raise ValueError("max_results must be 1..1000; narrow name_filter for larger inventories")
    return ctx.ce.list_variables(name_filter or None, max_results)


@operation("ce.variables.create", Effect.EDIT_SESSION, tool="create_variable")
def create_variable(
    ctx,
    name: str,
    type_name: str,
    comment: str = "",
    address: str = "",
    initial_value: str = "",
) -> dict:
    """Create a global variable.

    type_name is an IEC type ('BOOL', 'EBOOL', 'INT', 'DINT', 'REAL', 'TIME',
    'STRING', ...), an array ('ARRAY[0..9] OF INT'), a DDT or a DFB type name.
    address is an optional topological address like '%MW100' or '%Q0.2.0'.
    """
    return ctx.ce.create_variable(
        name, type_name, comment or None, address or None, initial_value or None
    )


@operation("ce.variables.update", Effect.EDIT_SESSION, tool="update_variable")
def update_variable(
    ctx,
    name: str,
    new_name: str = "",
    comment: str = "",
    address: str = "",
    initial_value: str = "",
) -> dict:
    """Update attributes of an existing variable. Only the non-empty arguments
    are applied. To clear an attribute, pass a single space."""
    return ctx.ce.update_variable(
        name,
        new_name or None,
        comment if comment else None,
        address if address else None,
        initial_value if initial_value else None,
    )


@operation("ce.variables.delete", Effect.EDIT_SESSION, tool="delete_variable")
def delete_variable(ctx, name: str) -> dict:
    """Delete a global variable by name."""
    return ctx.ce.delete_variable(name)
