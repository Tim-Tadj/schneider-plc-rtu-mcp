"""Simulator and PLC online operations. Registered only with the full profile and the online opt-in.

Operations that change the controller or start or stop the simulator
(``plc.transfer``, ``plc.command``, ``sim.start``, ``sim.stop``) run only through
a human-confirmed ticket. Their ``plan_*`` operations validate the request and
return the ticket; the legacy classic tools plan and commit in one call, with
the same confirmation.
"""

from __future__ import annotations

from ..core.registry import Effect, operation
from ..core.tickets import TicketRequest
from ..pserver.constants import PLC_COMMANDS

TRANSFER_DIRECTIONS = ("pc_to_plc", "plc_to_pc")


def connection_target(ctx) -> dict:
    """The Control Expert connection this server last set up or opened, and the open project."""
    return {"kind": "control_expert", "connection": dict(ctx.online_target) or None,
            "project": getattr(ctx.ce, "_project_path", None)}


def simulator_target(ctx) -> dict:
    return {"kind": "simulator", "host": "localhost", "pid": ctx.ce.simulator_pid()}


def _project_files(ctx) -> list[str]:
    path = getattr(ctx.ce, "_project_path", None)
    return [path] if path else []


def download_target(ctx) -> dict:
    """The connection target plus the session's save state, checked again at commit."""
    return {**connection_target(ctx), "unsaved_changes": ctx.ce.unsaved_changes(),
            "script_left_session_dirty": bool(getattr(ctx, "session_dirty", None))}


def _require_saved_application(ctx) -> None:
    """A download ticket binds the saved project file's SHA-256, so the session must match that file.

    Edits made in the session but not saved would be downloaded without being
    covered by the hash, so planning refuses until the project is saved.
    """
    if not getattr(ctx.ce, "_project_path", None):
        raise ValueError("Save the open application to a .stu file (save_project with a path) before "
                         "planning a download; the ticket binds the saved file's SHA-256")
    if getattr(ctx, "session_dirty", None):
        raise ValueError("A script failed after editing the open application; review the session, build and "
                         "save it (save_project) before planning a download")
    unsaved = ctx.ce.unsaved_changes()
    if unsaved is None:
        raise ValueError("No application is open to download")
    if unsaved:
        raise ValueError("The open application has unsaved changes; build and save it (save_project) before "
                         "planning a download, so the ticket's file hash covers what is downloaded")


def _validate_start(enforce_security: bool, allow_registry_change: bool) -> None:
    if not enforce_security and not allow_registry_change:
        raise ValueError("Disabling simulator security requires allow_registry_change=true")


@operation("sim.plan_start", Effect.READ, tool="plan_start_simulator", min_profile="full")
def plan_start_simulator(ctx, enforce_security: bool = True, allow_registry_change: bool = False) -> dict:
    """Plan starting the Control Expert PLC simulator (sim.exe); returns a ticket.

    Validates the arguments as start_simulator does. Nothing starts now: the
    user commits the ticket with commit_ticket and confirms it directly."""
    _validate_start(enforce_security, allow_registry_change)
    summary = "Start the Control Expert PLC simulator"
    if not enforce_security:
        summary += " with security disabled (changes a registry setting)"
    return TicketRequest(op="sim.start", summary=summary,
                         parameters={"enforce_security": enforce_security,
                                     "allow_registry_change": allow_registry_change},
                         target={"kind": "simulator", "host": "localhost"},
                         current_target=lambda: {"kind": "simulator", "host": "localhost"})


@operation("sim.plan_stop", Effect.READ, tool="plan_stop_simulator", min_profile="full")
def plan_stop_simulator(ctx) -> dict:
    """Plan stopping the PLC simulator this server started; returns a ticket.

    Refuses when this server has not started a running simulator (it never
    stops a sim.exe it did not start)."""
    if ctx.ce.simulator_pid() is None:
        raise ValueError("This server has not started a running simulator, so it will not stop one")
    target = simulator_target(ctx)
    return TicketRequest(op="sim.stop", summary=f"Stop the PLC simulator (PID {target['pid']})",
                         target=target, current_target=lambda: simulator_target(ctx))


@operation("plc.plan_transfer", Effect.READ, tool="plan_plc_transfer", min_profile="full")
def plan_plc_transfer(ctx, direction: str = "pc_to_plc") -> dict:
    """Plan an application transfer; returns a ticket. direction: 'pc_to_plc'
    (download to the controller) or 'plc_to_pc' (upload). The ticket records the
    connection set up through this server and the open project's SHA-256.

    A download needs a saved, unmodified application: planning refuses while
    the session has unsaved edits, and an edit or save after planning voids
    the ticket, so what is downloaded is the file whose hash the user confirms."""
    if direction not in TRANSFER_DIRECTIONS:
        raise ValueError("direction must be 'pc_to_plc' or 'plc_to_pc'")
    if direction == "pc_to_plc":
        _require_saved_application(ctx)
        current = lambda: download_target(ctx)  # noqa: E731
    else:
        current = lambda: connection_target(ctx)  # noqa: E731
    label = "Download the open application to the controller" if direction == "pc_to_plc" \
        else "Upload the application from the controller"
    return TicketRequest(op="plc.transfer", summary=label, parameters={"direction": direction},
                         target=current(), files=_project_files(ctx), current_target=current)


@operation("plc.plan_command", Effect.READ, tool="plan_plc_command", min_profile="full")
def plan_plc_command(ctx, command: str) -> dict:
    """Plan a run/stop/init command to the connected PLC; returns a ticket."""
    if not isinstance(command, str) or command.lower() not in PLC_COMMANDS:
        raise ValueError(f"Unknown PLC command '{command}'. Use one of {sorted(PLC_COMMANDS)}.")
    target = connection_target(ctx)
    return TicketRequest(op="plc.command", summary=f"Send '{command.lower()}' to the connected controller",
                         parameters={"command": command}, target=target, files=_project_files(ctx),
                         current_target=lambda: connection_target(ctx))


@operation("sim.start", Effect.SIMULATOR, tool="start_simulator", planner="sim.plan_start")
def start_simulator(ctx, enforce_security: bool = True, allow_registry_change: bool = False) -> dict:
    """Start the Control Expert PLC simulator (sim.exe) so plc_connect can
    reach it. Security is preserved by default. Disabling it changes a registry
    setting and requires both enforce_security=False and allow_registry_change=True.
    Available only with the full profile and the online opt-in. The server asks
    the user to confirm before starting it."""
    _validate_start(enforce_security, allow_registry_change)
    return ctx.ce.start_simulator(enforce_security)


@operation("sim.stop", Effect.SIMULATOR, tool="stop_simulator", planner="sim.plan_stop")
def stop_simulator(ctx) -> dict:
    """Stop the PLC simulator process this server started (never another sim.exe).
    The server asks the user to confirm first."""
    return ctx.ce.stop_simulator()


@operation("plc.setup_connection", Effect.ONLINE_READ, tool="plc_setup_connection")
def plc_setup_connection(ctx, target: str = "simulator", address: str = "", driver: str = "") -> dict:
    """Configure the connection target. target: 'simulator' or 'plc'.
    address e.g. '127.0.0.1' or '192.0.2.1'; driver e.g. 'TCPIP'.
    EXPERIMENTAL ;  affects equipment when target='plc'."""
    result = ctx.ce.plc_setup_connection(target, address or None, driver or None)
    ctx.online_target.update({"target": target, "address": address or None, "driver": driver or None})
    return result


@operation("plc.connect", Effect.ONLINE_READ, tool="plc_connect")
def plc_connect(ctx, target: str = "simulator", mode: str = "primary") -> dict:
    """Connect to the PLC or simulator. The project must be built first."""
    result = ctx.ce.plc_connect(target, mode)
    if ctx.online_target.get("target") != target:
        ctx.online_target.update({"target": target, "address": None, "driver": None})
    ctx.online_target.update({"connected": True, "mode": mode})
    return result


@operation("plc.disconnect", Effect.ONLINE_READ, tool="plc_disconnect")
def plc_disconnect(ctx) -> dict:
    """Disconnect from the PLC/simulator."""
    result = ctx.ce.plc_disconnect()
    ctx.online_target.pop("connected", None)
    ctx.online_target.pop("mode", None)
    return result


@operation("plc.state", Effect.ONLINE_READ, tool="plc_state")
def plc_state(ctx) -> dict:
    """Report connection state and PLC run/stop state."""
    return ctx.ce.plc_state()


@operation("plc.transfer", Effect.PHYSICAL, tool="plc_transfer", planner="plc.plan_transfer")
def plc_transfer(ctx, direction: str = "pc_to_plc") -> dict:
    """Transfer the application. direction: 'pc_to_plc' (download to
    controller ;  DANGEROUS on live equipment, PLC must be stopped) or
    'plc_to_pc' (upload from controller). The server asks the user to confirm first."""
    return ctx.ce.plc_transfer(direction)


@operation("plc.command", Effect.PHYSICAL, tool="plc_command", planner="plc.plan_command")
def plc_command(ctx, command: str) -> dict:
    """Send a run/stop/init command to the connected PLC. DANGEROUS:
    starting or stopping a live controller affects the physical process. The
    server asks the user to confirm first."""
    return ctx.ce.plc_command(command)
