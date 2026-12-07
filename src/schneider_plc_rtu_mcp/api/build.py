"""Build, analysis and project-setting operations."""

from __future__ import annotations

from ..core.registry import Effect, operation
from .models import BuildResult


@operation("ce.build.build", Effect.EDIT_SESSION, tool="build_project")
def build_project(ctx, rebuild_all: bool = False) -> BuildResult:
    """Build the project (incremental by default, full rebuild with
    rebuild_all=True). Returns the resulting build state and, when available,
    the Control Expert output window text with errors/warnings. A successful
    build is required before transferring to a PLC or simulator.

    On a fresh or just-imported project an incremental build has nothing to
    build against and Control Expert raises 'Build changes function not
    available'; this tool detects that and automatically performs a full
    rebuild instead (the result carries a 'note' when it does), so the default
    call works on the first build ;  you do not need to pass rebuild_all=True."""
    return ctx.ce.build_project(rebuild_all)


@operation("ce.project.get_setting", Effect.READ, tool="get_project_setting")
def get_project_setting(ctx, ident: str) -> dict:
    """Read a project setting value by its identifier (e.g.
    'unity.multiAssign', 'unity.nestedComment', 'unity.RemanentLink'). Idents
    appear as <entryvalue ident="..."> in an exported .xef."""
    return ctx.ce.get_project_setting(ident)


@operation("ce.project.set_settings", Effect.EDIT_SESSION, tool="set_project_settings", min_profile="full")
def set_project_settings(ctx, settings: dict) -> dict:
    """Set one or more project settings (build/language options). Common idents:
    'unity.multiAssign'='1' allows chained assignments a:=b:=c (error E1203 if
    disabled), 'unity.nestedComment', 'unity.paramNotAssign',
    'unity.emptyParaAllowed'. Values are strings ('0'/'1' for booleans). The
    project is reloaded from a patched archive and UNSAVED ;  build_project then
    save_project afterwards."""
    return ctx.ce.set_project_settings({str(k): str(v) for k, v in settings.items()})


@operation("ce.build.analyze", Effect.EDIT_SESSION, tool="analyze_project")
def analyze_project(ctx) -> dict:
    """Run a syntax/semantic analysis of the project without generating code.
    Faster than a build; use it to validate edits."""
    return ctx.ce.analyze_project()
