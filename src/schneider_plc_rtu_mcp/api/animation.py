"""Control Expert animation table operations.

The server is headless: it never shows the vendor window, so there is no
operation to display the Control Expert UI or open an animation table editor.
Read live values with the Modbus operations instead.
"""

from __future__ import annotations

from ..core.registry import Effect, operation


@operation("ce.animation.list", Effect.READ, tool="list_animation_tables", min_profile="full")
def list_animation_tables(ctx) -> dict:
    """List the project's animation tables (watch tables used to monitor and
    force variable values online)."""
    return ctx.ce.list_animation_tables()


@operation("ce.animation.create", Effect.EDIT_SESSION, tool="create_animation_table", min_profile="full")
def create_animation_table(ctx, name: str, variables: str) -> dict:
    """Create an animation table (or add to an existing one) and fill it with
    variables to watch. variables is a comma-separated list of variable names,
    e.g. 'Motor, StartPB, UF1_Sequence.S_Service.x, Level'. With the project
    online (simulator or PLC), the table shows live values in the Control
    Expert UI."""
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    return ctx.ce.create_animation_table(name, var_list)


@operation("ce.animation.delete", Effect.EDIT_SESSION, tool="delete_animation_table", min_profile="full")
def delete_animation_table(ctx, name: str) -> dict:
    """Delete an animation table by name."""
    return ctx.ce.delete_animation_table(name)
