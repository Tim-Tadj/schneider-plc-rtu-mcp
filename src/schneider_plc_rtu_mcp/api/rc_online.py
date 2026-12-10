"""RemoteConnect online operations: plans that become tickets, and their executors.

Each ``plan_*`` operation validates its inputs and returns a ticket wrapping a
product plan (project file hashes, target, parameters, expected dialogs). None
of them starts the native bridge or talks to a controller. The executors
(``rc.online.download``, ``write_config``, ``comm_set``) have no classic tool:
only ``commit_ticket`` reaches them, after a human confirmed the ticket, and
``execute_plan`` refuses to run without the commit authority it minted.
"""

from __future__ import annotations

from ..core.paths import ReadPath, WritePath
from ..core.registry import Effect, operation
from ..core.run_context import RunContext
from ..core.tickets import TicketRequest
from ..products.remoteconnect.online_plan import (
    TICKET_NOTE,
    PlanError,
    build_plan,
    comm_parameters,
    parse_target,
)
from ..products.remoteconnect.online_read import check_read_outputs

SUMMARIES = {
    "download": "Download DTM parameters to a SCADAPack x70 RTU over DNP3/TCP",
    "write_config": "Write configuration and logic application to a SCADAPack x70 RTU (Online Write)",
    "read_identity": "Read device identity from a SCADAPack x70 RTU (connect, read, disconnect; read-only)",
    "read_config": "Read the configuration from a SCADAPack x70 RTU into a new PRJ copy (read-only device contact)",
    "comm_set": "Set RemoteConnect communication DTM parameters",
}


def _plan(kind: str, project_path: str, run: RunContext, **options) -> dict:
    try:
        return build_plan(kind, project_path, run=run, **options)
    except PlanError as exc:
        raise ValueError(str(exc)) from None


def _ticket(kind: str, plan: dict, secrets: dict | None = None, parameters: dict | None = None) -> TicketRequest:
    """Wrap a product plan as a ticket request; the plan id becomes the ticket id."""
    plan.update(executable=True, note=TICKET_NOTE)

    def stamp(ticket) -> None:
        plan["plan_id"] = ticket.id
        plan["ticket"] = ticket.id
        plan["expires_at"] = ticket.expires_at.isoformat(timespec="seconds")

    return TicketRequest(
        op=plan["operation"], summary=SUMMARIES[kind], target=plan["target"],
        parameters=dict(parameters or {}), files=dict(plan["project"]["sha256"]), expected_dialogs=list(plan["expected_dialogs"]),
        secrets=dict(secrets or {}), details={"plan": plan}, on_created=stamp,
    )


def _execute(ctx, run: RunContext) -> dict:
    """Run the confirmed ticket's plan on the native bridge (commit_ticket only)."""
    from ..products.remoteconnect.native._online_exec import execute_plan

    if run is None or run.ticket is None:
        raise PermissionError("This operation runs only through a confirmed commit_ticket")
    return execute_plan(run.ticket.details["plan"], authority=run.authority, bridge=ctx.native_bridge(),
                        run=run, secrets=run.secrets)


@operation("rc.online.plan_download", Effect.READ, tool="plan_remoteconnect_download", min_profile="full")
def plan_remoteconnect_download(
    ctx,
    project_path: ReadPath,
    target: str,
    dnp3_address: int = 1,
    dialogs: list[dict] | None = None,
    run: RunContext = None,
) -> dict:
    """Plan a DTM parameter download to a SCADAPack x70 RTU over DNP3/TCP.

    Validates the project bundle and the target ('host' or 'host:port', DNP3
    port 20000 by default; dnp3_address is the outstation address) and returns
    a plan with SHA-256 digests of the project files. dialogs lists expected
    vendor dialogs as {caption, text, answer} rules. Returns a ticket; nothing
    is sent to any device until the user commits it with commit_ticket and
    confirms it directly.
    """
    try:
        address = parse_target(target, dnp3_address)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    return _ticket("download", _plan("download", project_path, run, target=address, dialogs=dialogs))


@operation("rc.online.plan_write_config", Effect.READ, tool="plan_remoteconnect_write_configuration",
           min_profile="full")
def plan_remoteconnect_write_configuration(
    ctx,
    project_path: ReadPath,
    target: str,
    dnp3_address: int = 1,
    logic_app_password: str = "",
    skip_firmware_check: bool = False,
    dialogs: list[dict] | None = None,
    run: RunContext = None,
) -> dict:
    """Plan writing the configuration and logic application to a SCADAPack x70 RTU.

    This is RemoteConnect's Online "Write" (configuration plus logic). Validates
    the bundle and target like plan_remoteconnect_download. A logic application
    password, if given, is held in server memory with the ticket only; the
    ticket records that one was supplied, never its value. The plan always
    answers RemoteConnect's own write prompts (Yes to "Are you sure ... write",
    OK to the logic restart and Online Modification notices and to "Write ...
    successful."), after any caller dialog rules. Returns a ticket; nothing is
    sent to any device until the user commits and confirms it.
    """
    try:
        address = parse_target(target, dnp3_address)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    names = ("logic_app_password",) if logic_app_password else ()
    plan = _plan("write_config", project_path, run, target=address, secrets=names, dialogs=dialogs,
                 parameters={"skip_firmware_check": bool(skip_firmware_check)})
    secrets = {"logic_app_password": logic_app_password} if logic_app_password else {}
    return _ticket("write_config", plan, secrets)


@operation("rc.online.plan_comm_set", Effect.READ, tool="plan_remoteconnect_comm_set", min_profile="full")
def plan_remoteconnect_comm_set(
    ctx,
    project_path: ReadPath,
    parameters: dict,
    dtm: str = "comm",
    dialogs: list[dict] | None = None,
    run: RunContext = None,
) -> dict:
    """Plan setting CommDTM (dtm='comm') or x70 (dtm='x70') dataset parameters.

    parameters maps DTM parameter ids to new values. These parameters decide how
    the next online session reaches the controller, so the change is treated as
    a physical operation. Returns a ticket; nothing changes until the user
    commits and confirms it.
    """
    if dtm not in ("comm", "x70"):
        raise ValueError("dtm must be 'comm' or 'x70'")
    try:
        values = comm_parameters(parameters)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    return _ticket("comm_set", _plan("comm_set", project_path, run, target=None, dialogs=dialogs,
                                     parameters={"target": dtm, "set": values}))


@operation("rc.online.probe", Effect.ONLINE_READ, tool="probe_remoteconnect_controller")
def probe_remoteconnect_controller(
    ctx,
    project_path: ReadPath,
    target: str,
    dnp3_address: int = 1,
    dialogs: list[dict] | None = None,
    run: RunContext = None,
) -> dict:
    """Plan an online probe of a SCADAPack x70 RTU (connect, read device identity, disconnect).

    Validates the bundle and target like plan_remoteconnect_download and returns
    the plan only; this operation never contacts the device. To run the probe use
    rc.online.plan_read_identity (it returns a ticket that commit_ticket runs after the user
    confirms); to upload the configuration use rc.online.plan_read_config.
    """
    try:
        address = parse_target(target, dnp3_address)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    return _plan("probe", project_path, run, target=address, dialogs=dialogs)


@operation("rc.online.download", Effect.PHYSICAL, planner="rc.online.plan_download", classic=False)
def remoteconnect_download(ctx, run: RunContext = None) -> dict:
    """Execute a confirmed DTM parameter download ticket (commit_ticket only)."""
    return _execute(ctx, run)


@operation("rc.online.write_config", Effect.PHYSICAL, planner="rc.online.plan_write_config", classic=False)
def remoteconnect_write_config(ctx, run: RunContext = None) -> dict:
    """Execute a confirmed configuration and logic write ticket (commit_ticket only)."""
    return _execute(ctx, run)


@operation("rc.online.comm_set", Effect.PHYSICAL, planner="rc.online.plan_comm_set", classic=False)
def remoteconnect_comm_set(ctx, run: RunContext = None) -> dict:
    """Execute a confirmed communication DTM parameter ticket (commit_ticket only)."""
    return _execute(ctx, run)


def _execute_read(ctx, run: RunContext, parameters: dict | None = None) -> dict:
    """Run the confirmed read-only ticket on the native bridge (commit_ticket only)."""
    from ..products.remoteconnect.native._online_exec import execute_read

    if run is None or run.ticket is None:
        raise PermissionError("This operation runs only through a confirmed commit_ticket")
    return execute_read(run.ticket.details["plan"], authority=run.authority, bridge=ctx.native_bridge(),
                        run=run, parameters=parameters)


@operation("rc.online.plan_read_identity", Effect.READ, tool="plan_remoteconnect_read_identity", min_profile="full")
def plan_remoteconnect_read_identity(
    ctx,
    project_path: ReadPath,
    target: str,
    dnp3_address: int = 1,
    run: RunContext = None,
) -> dict:
    """Plan reading the identity of a SCADAPack x70 RTU (model, firmware, serial, logic status).

    Validates the bundle and target like plan_remoteconnect_download. Returns a ticket;
    nothing is sent to any device until the user commits it with commit_ticket and confirms
    it directly. The committed read connects over DNP3/TCP and disconnects; it writes
    nothing to the controller. No vendor dialog is ever answered (every dialog is declined).
    """
    try:
        address = parse_target(target, dnp3_address)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    return _ticket("read_identity", _plan("read_identity", project_path, None, target=address))


@operation("rc.online.plan_read_config", Effect.READ, tool="plan_remoteconnect_read_configuration", min_profile="full")
def plan_remoteconnect_read_configuration(
    ctx,
    project_path: ReadPath,
    target: str,
    output_path: WritePath,
    workbook_path: WritePath = "",
    logic_output_path: WritePath = "",
    dnp3_address: int = 1,
    overwrite: bool = False,
    skip_firmware_check: bool = False,
    run: RunContext = None,
) -> dict:
    """Plan reading the live configuration of a SCADAPack x70 RTU into a new PRJ copy.

    Validates the bundle, the target and the output paths: output_path (.prj), and optionally
    workbook_path (.xls, a native bulk-edit export of the result) and logic_output_path (.stu,
    the logic application if the read changed it). Returns a ticket; nothing is sent to any
    device until the user commits it with commit_ticket and confirms it directly. The
    committed read only reads the controller, never changes the source project, and publishes
    nothing unless the read succeeded. The only vendor dialog answered is the closing
    "Read ... successful." notice (OK); any other dialog aborts the read. The ticket re-checks
    the project file hashes at commit, and the output paths again against the write roots.
    """
    try:
        address = parse_target(target, dnp3_address)
        check_read_outputs(project_path, output_path, workbook_path, logic_output_path, overwrite=overwrite)
    except PlanError as exc:
        raise ValueError(str(exc)) from None
    parameters = {"output_path": output_path, "workbook_path": workbook_path,
                  "logic_output_path": logic_output_path, "overwrite": overwrite,
                  "skip_firmware_check": skip_firmware_check}
    plan = _plan("read_config", project_path, None, target=address, parameters=parameters)
    return _ticket("read_config", plan, parameters=parameters)


@operation("rc.online.read_identity", Effect.PHYSICAL, planner="rc.online.plan_read_identity", classic=False)
def remoteconnect_read_identity(ctx, run: RunContext = None) -> dict:
    """Execute a confirmed device identity read ticket (commit_ticket only).

    Classified PHYSICAL only because the registry lets just PHYSICAL and SIMULATOR operations
    run from a ticket; the contact is a read-only connect, read and disconnect.
    """
    return _execute_read(ctx, run)


@operation("rc.online.read_config", Effect.PHYSICAL, planner="rc.online.plan_read_config", classic=False)
def remoteconnect_read_config(
    ctx,
    output_path: WritePath,
    workbook_path: WritePath = "",
    logic_output_path: WritePath = "",
    overwrite: bool = False,
    skip_firmware_check: bool = False,
    run: RunContext = None,
) -> dict:
    """Execute a confirmed configuration read-back ticket (commit_ticket only).

    Classified PHYSICAL only because the registry lets just PHYSICAL and SIMULATOR operations
    run from a ticket; the controller is only read. The arguments are the planned output
    paths, checked against the write roots again at commit.
    """
    return _execute_read(ctx, run, {"output_path": output_path, "workbook_path": workbook_path,
                                    "logic_output_path": logic_output_path, "overwrite": overwrite,
                                    "skip_firmware_check": skip_firmware_check})
