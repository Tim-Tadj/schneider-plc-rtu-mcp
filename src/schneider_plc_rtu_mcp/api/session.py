"""Session operations: capabilities, status, and project open, create, save and close."""

from __future__ import annotations

from ..core.paths import ReadPath, WritePath
from ..core.registry import Effect, operation
from .models import ProjectOpened, SessionStatus


def _check_save_target(ctx, path: str) -> None:
    target = path or ctx.ce._project_path
    if not target:
        raise ValueError("Saving requires an explicit approved project path")
    ctx.policy.check_path(target, write=True)


def _guard_save(ctx, arguments: dict, policy) -> None:
    _check_save_target(ctx, arguments.get("path") or "")


def _guard_close(ctx, arguments: dict, policy) -> None:
    # Closing with save=True is a SAVE: it needs an approved target and a
    # profile that permits saving.
    if arguments.get("save"):
        _check_save_target(ctx, "")
        if not policy.allows_effect(Effect.SAVE):
            raise ValueError(f"The {policy.profile} profile cannot save projects")


@operation("session.capabilities", Effect.READ, tool="get_capabilities")
def get_capabilities(ctx) -> dict:
    """Report enabled capabilities and filesystem roots without starting vendor code."""
    return {"profile": ctx.policy.profile, "online_enabled": ctx.online_enabled,
            "read_roots": [str(root) for root in ctx.policy.read_roots],
            "write_roots": [str(root) for root in ctx.policy.write_roots],
            "transport": "stdio", "native_windows_required": True,
            "physical_equipment_validation": "not performed"}


@operation("session.status", Effect.READ, tool="get_status")
def get_status(ctx) -> SessionStatus:
    """Get the current session status: Control Expert server version, whether a
    project is open, its file path, CPU, version and build state, plus any
    pending tickets (id, operation, target, expiry) awaiting commit_ticket.
    In code mode it also reports the script executor (code_mode) and, after a
    script failed mid-edit, that the open application has unsaved script
    edits (session_dirty)."""
    status = dict(ctx.ce.get_status())
    tickets = getattr(ctx, "tickets", None)
    status["pending_tickets"] = [ticket.brief() for ticket in tickets.pending()] if tickets is not None else []
    settings = getattr(ctx, "settings", None)
    if settings is not None and getattr(settings, "auto_confirm_enabled", False):
        status["auto_confirm"] = True
    code_mode = getattr(ctx, "code_mode", None)
    if code_mode is not None:
        status["code_mode"] = code_mode.status()
    if getattr(ctx, "session_dirty", None):
        status["session_dirty"] = dict(ctx.session_dirty)
    return status


@operation("ce.project.open", Effect.SESSION, tool="open_project")
def open_project(ctx, path: ReadPath) -> ProjectOpened:
    """Open a Control Expert project file.

    Supports .stu (native project), .sta (archive), and .xef/.zef (XML exchange
    format, imported into a fresh application). Any previously open project is
    must be explicitly closed first. Opening can take 30-120 s for large projects.
    """
    result = ctx.ce.open_project(path)
    ctx.session_dirty = None
    return result


@operation("ce.project.new", Effect.SESSION, tool="new_project", min_profile="full")
def new_project(ctx, cpu_part_number: str, cpu_version: str) -> dict:
    """Create a new project from scratch for a given PLC CPU.

    cpu_part_number must exactly match a CPU reference in the installed Control
    Expert hardware catalog, e.g. 'BMX P34 2020' (M340), 'BME P58 2040' (M580),
    'TSX P57 4634M' (Premium), '140 CPU 651 60' (Quantum). cpu_version is the
    firmware version offered by the catalog and is required, e.g. '02.70'.
    The project exists only in memory until save_project is called with a path;
    the project name is taken from that .stu file name (Control Expert has no
    separate, settable project-name field).
    """
    return ctx.ce.new_project(cpu_part_number, cpu_version)


@operation("ce.project.save", Effect.SAVE, tool="save_project", guard=_guard_save)
def save_project(ctx, path: WritePath = "") -> dict:
    """Save the open project. Pass path (ending in .stu) on first save or to
    save a copy under a new name; leave empty to save in place."""
    result = ctx.ce.save_project(path or None)
    ctx.session_dirty = None
    return result


@operation("ce.project.close", Effect.SESSION, tool="close_project", guard=_guard_close)
def close_project(ctx, save: bool = False) -> dict:
    """Close the open project, optionally saving first. Unsaved changes are
    discarded when save=False."""
    result = ctx.ce.close_project(save)
    ctx.session_dirty = None
    return result
