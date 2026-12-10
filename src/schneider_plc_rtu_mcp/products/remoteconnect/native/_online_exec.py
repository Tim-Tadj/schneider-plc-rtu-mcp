"""PRIVATE: execution of planned RemoteConnect online operations.

Only the ``rc.online.*`` executor operations call this module, and the
dispatcher runs those only inside ``commit_ticket``, which mints a
``CommitAuthority`` for one ticket after a human has confirmed it. Every
function here refuses to run without a live authority for that ticket.

Execution re-checks the plan: not expired, the project files unchanged since
planning (SHA-256), and the authority bound to this plan. It runs the bridge on
a staged copy of the project, so the source bundle is never modified.
"""

from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ....core.run_context import RunContext
from ....core.tickets import CommitAuthority, verify_authority
from ..online_plan import PlanError, _sha256, expected_dialogs
from ..online_read import check_read_outputs, probe_device, read_configuration
from .client import NativeBridge, NativeBridgeError

_SECRET_ARGS = {"logic_app_password"}


def _check(plan: dict, authority: object) -> None:
    verify_authority(authority, ticket_id=plan.get("plan_id"))
    expires = datetime.fromisoformat(plan["expires_at"])
    if datetime.now(timezone.utc) >= expires:
        raise PlanError("The plan has expired; plan the operation again")
    for path, digest in plan["project"]["sha256"].items():
        if not Path(path).is_file() or _sha256(Path(path)) != digest:
            raise PlanError(f"Project file changed since planning: {path}")


def _bridge_args(plan: dict, project: Path, secrets: dict) -> dict:
    if plan["verb"] == "comm":
        return {"project": str(project), "target": plan["parameters"].get("target", "comm"),
                "set": dict(plan["parameters"].get("set", {}))}
    args = {"project": str(project), "mode": plan["mode"]}
    if plan.get("target"):
        args["address"] = dict(plan["target"])
    for name, value in plan["parameters"].items():
        if name not in _SECRET_ARGS:
            args[name] = value
    for name in plan.get("secrets", ()):
        if name in _SECRET_ARGS and secrets.get(name):
            args[name] = secrets[name]
    return args


def execute_plan(plan: dict, *, authority: CommitAuthority, bridge: NativeBridge,
                 run: RunContext | None = None, secrets: dict | None = None) -> dict:
    """Run one planned online operation. Only commit_ticket may call this."""
    _check(plan, authority)
    secrets = dict(secrets or {})
    # psbroker may still hold the staged STU after a write; never let that mask the device result.
    with tempfile.TemporaryDirectory(prefix="remoteconnect-online-", ignore_cleanup_errors=True) as temporary:
        staged = Path(temporary)
        project = staged / Path(plan["project"]["prj"]).name
        shutil.copy2(plan["project"]["prj"], project)
        if plan["project"].get("stu"):
            shutil.copy2(plan["project"]["stu"], staged / Path(plan["project"]["stu"]).name)
        dialogs = (tuple(run.dialogs) if run else ()) + expected_dialogs(plan)
        try:
            response = bridge.invoke(plan["verb"], _bridge_args(plan, project, secrets), dialogs=dialogs,
                                     timeout_s=plan["timeout_s"], on_event=run.emit if run else None)
        except NativeBridgeError as exc:
            return {"ok": False, "plan_id": plan["plan_id"], "operation": plan["operation"],
                    "error": {"code": exc.code, "message": str(exc), "detail": exc.detail}, "events": exc.events[-200:]}
    result = dict(response.result)
    return {"ok": bool(result.get("ok", response.exit_code == 0)), "plan_id": plan["plan_id"],
            "operation": plan["operation"], "exit_code": response.exit_code, "native": result,
            "events": response.events[-200:]}


def execute_read(plan: dict, *, authority: CommitAuthority, bridge: NativeBridge, run: RunContext | None = None,
                 parameters: dict | None = None) -> dict:
    """Run a confirmed read-only device contact (identity or configuration read-back).

    The contact is read-only but still needs the ticket's commit authority. Caller dialog
    rules are never used: the read functions answer only the read's own "Read ...
    successful." notice, so every other vendor dialog is declined.
    """
    _check(plan, authority)
    target = plan["target"]
    address = f"{target['host']}:{target['port']}"
    prj = plan["project"]["prj"]
    on_event = run.emit if run else None
    if plan["mode"] == "probe":
        result = probe_device(prj, address, target["dnp3_address"], bridge=bridge, on_event=on_event)
    elif plan["mode"] == "read":
        options = dict(parameters or {})
        result = read_configuration(
            prj, address, options["output_path"], options.get("workbook_path", ""), target["dnp3_address"],
            options.get("logic_output_path", ""), overwrite=bool(options.get("overwrite", False)),
            skip_firmware_check=bool(options.get("skip_firmware_check", False)), bridge=bridge, on_event=on_event)
    else:
        raise PlanError(f"Not a read-only mode: {plan['mode']!r}")
    return {**result, "plan_id": plan["plan_id"], "operation": plan["operation"]}
