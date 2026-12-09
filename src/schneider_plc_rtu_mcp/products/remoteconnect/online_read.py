"""Read-only online operations: device identity and configuration read-back.

They never change the controller: the bridge goes online on demand over DNP3/TCP,
reads, and goes offline again. Both run the bridge on a staged copy of the project,
so the source bundle is never modified. Device contact is still ticketed: only the
``rc.online.read_*`` executors, run by ``commit_ticket`` through ``native/_online_exec.py``,
call these functions. Nothing here uses ``CommitAuthority`` itself. Caller dialog rules never reach the bridge. The only
dialog ever answered is the configuration read's own "Read ... successful." notice
(OK); any other dialog is declined and aborts the operation.

Device-side failures (no route, refused connection, timeout, vendor dialog) are
returned as ``{"ok": False, "error": {...}}`` and never leave a partial output.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from pathlib import Path

from ...core.atomic_file import ensure_separate_output, publish_copy
from .native.client import EventCallback, NativeBridge, NativeBridgeError, export_configuration
from .online_plan import READ_SUCCESS, PlanError, parse_target, project_files

# No caller dialog rules: any vendor dialog is declined and aborts the operation. A rule answering
# "yes" could accept a prompt that overwrites or downloads. The configuration read ends with a
# "Read ... successful." notice that must be acknowledged, so it alone gets an OK.
NO_DIALOG_ANSWERS: tuple = ()
READ_DIALOGS: tuple = (READ_SUCCESS,)
PROBE_TIMEOUT_S = 240
READ_TIMEOUT_S = 2400
# The bridge's ``online`` verb also implements write and download for the ticketed executor.
# This module may only ever ask for these modes; _invoke refuses anything else.
READ_ONLY_MODES = frozenset({"probe", "read"})


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stage(files: dict, directory: Path) -> Path:
    project = directory / Path(files["prj"]).name
    shutil.copy2(files["prj"], project)
    if files.get("stu"):
        shutil.copy2(files["stu"], directory / Path(files["stu"]).name)
    return project


def _invoke(bridge: NativeBridge, arguments: dict, **options):
    if arguments.get("mode") not in READ_ONLY_MODES:
        raise PlanError(f"Refusing online mode {arguments.get('mode')!r}: only {sorted(READ_ONLY_MODES)} may run without a ticket")
    return bridge.invoke("online", arguments, **options)


def _failure(operation: str, exc: NativeBridgeError) -> dict:
    return {"ok": False, "operation": operation,
            "error": {"code": exc.code, "message": str(exc), "detail": exc.detail}, "events": exc.events[-50:]}


def device_identity(native: dict) -> dict:
    """Normalise the bridge's probe result into model, firmware, serial and logic status."""
    info = native.get("device_after_15s") or native.get("device_after_online") or {}
    serials = {key: value for key, value in info.items() if "serial" in key.lower() and value not in (None, "")}
    # The bridge reports every property whose name contains "Serial" (a port mode or baud rate
    # included); only a number-like name is trusted as the device serial number.
    numbers = {key: value for key, value in serials.items()
               if any(word in key.lower() for word in ("serialnumber", "serialno", "serial_number"))}
    return {
        "model": info.get("DeviceType"),
        "firmware": info.get("DeviceCurrentFirmwareVersion"),
        "bootloader": info.get("DeviceCurrentBootloaderVersion"),
        "serial_number": next(iter(numbers.values()), None),
        "serial_sources": sorted(serials),
        # TODO: the logic application state is only reachable once the Logic Editor engine is
        # started (UnityProMediator.IsApplicationRunning, see Online.StartLogicEditor). A probe
        # deliberately does not start it, so this stays None until a lighter vendor call is found.
        "logic_status": None,
        "online_transfer": native.get("online_transfer"),
        "device_info": info,
    }


def check_read_outputs(project_path: str, output_path: str, workbook_path: str = "", logic_output_path: str = "",
                       *, overwrite: bool = False) -> dict:
    """Validate the output paths of a configuration read-back; raises ``PlanError``.

    Used when the read is planned and again when it executes. Returns the resolved paths.
    """
    files = project_files(project_path)
    protected = [Path(files["prj"])] + ([Path(files["stu"])] if files.get("stu") else [])
    resolved = {"output": Path(output_path).expanduser().resolve(),
                "workbook": Path(workbook_path).expanduser().resolve() if workbook_path else None,
                "logic": Path(logic_output_path).expanduser().resolve() if logic_output_path else None}
    suffixes = {"output": ".prj", "workbook": ".xls", "logic": ".stu"}
    taken = []
    for name, path in resolved.items():
        if path is None:
            continue
        if path.suffix.lower() != suffixes[name]:
            raise PlanError(f"Output must end in {suffixes[name]}: {path}")
        try:
            ensure_separate_output(path, *protected)
        except ValueError as exc:
            raise PlanError(str(exc)) from None
        if path.exists() and not overwrite:
            raise PlanError(f"Output exists (set overwrite=true to replace it): {path}")
        if path in taken:
            raise PlanError("output_path, workbook_path and logic_output_path must differ")
        taken.append(path)
    return resolved


def probe_device(project_path: str, target: str, dnp3_address: int = 1, *, bridge: NativeBridge,
                 on_event: EventCallback | None = None) -> dict:
    """Connect, read the device identity and disconnect. Raises ``PlanError`` on bad input."""
    address = parse_target(target, dnp3_address)
    files = project_files(project_path)
    # The vendor's psbroker can keep the staged STU open after the bridge exits; a locked
    # scratch file must not replace the device result, so cleanup errors are ignored.
    with tempfile.TemporaryDirectory(prefix="remoteconnect-probe-", ignore_cleanup_errors=True) as temporary:
        project = _stage(files, Path(temporary))
        try:
            response = _invoke(bridge, {"project": str(project), "mode": "probe", "address": address},
                                     dialogs=NO_DIALOG_ANSWERS, timeout_s=PROBE_TIMEOUT_S, on_event=on_event)
        except NativeBridgeError as exc:
            return {**_failure("rc.online.read_identity", exc), "target": address}
    native = dict(response.result)
    ok = bool(native.get("ok", response.exit_code == 0)) and not native.get("error")
    result = {"ok": ok, "operation": "rc.online.read_identity", "target": address,
              "went_offline": native.get("went_offline"), "exit_code": response.exit_code,
              "events": response.events[-50:], "source_modified": False}
    if ok:
        result["identity"] = device_identity(native)
    else:
        result["error"] = {"code": native.get("error") or "probe_failed",
                           "message": "The controller did not go online", "detail": {"native": native}}
    return result


def read_configuration(project_path: str, target: str, output_path: str, workbook_path: str = "",
                       dnp3_address: int = 1, logic_output_path: str = "", *, overwrite: bool = False, skip_firmware_check: bool = False,
                       bridge: NativeBridge,
                       on_event: EventCallback | None = None) -> dict:
    """Upload the controller configuration into a new PRJ copy and optionally a native XLS.

    The vendor call is ``IOnlineOperation.BeginReadDataFromDevice`` on the x70 DTM
    (RemoteConnect's Online "Read"), run by the bridge's ``online`` verb in ``read``
    mode against a staged copy. The source PRJ is never modified and nothing is written
    to the controller. The result project is published only after a successful read.
    """
    address = parse_target(target, dnp3_address)
    files = project_files(project_path)
    source = Path(files["prj"])
    paths = check_read_outputs(project_path, output_path, workbook_path, logic_output_path, overwrite=overwrite)
    output, workbook, logic_output = paths["output"], paths["workbook"], paths["logic"]
    with tempfile.TemporaryDirectory(prefix="remoteconnect-readback-", ignore_cleanup_errors=True) as temporary:
        staged = Path(temporary)
        project = _stage(files, staged)
        stu = staged / Path(files["stu"]).name if files.get("stu") else None
        stu_digest = _digest(stu) if stu else None
        arguments = {"project": str(project), "mode": "read", "address": address,
                     "skip_firmware_check": bool(skip_firmware_check)}
        try:
            response = _invoke(bridge, arguments, dialogs=READ_DIALOGS, timeout_s=READ_TIMEOUT_S, on_event=on_event)
        except NativeBridgeError as exc:
            return {**_failure("rc.online.read_config", exc), "target": address, "output": None,
                    "source_modified": False}
        native = dict(response.result)
        done = bool(native.get("ok", response.exit_code == 0)) and native.get("read_result") == "ok"
        result = {"ok": False, "operation": "rc.online.read_config", "target": address, "output": None,
                  "workbook": None, "source": str(source), "source_modified": False, "native": native,
                  "exit_code": response.exit_code, "events": response.events[-50:]}
        if not done:
            result["error"] = {"code": native.get("read_result") or native.get("error") or "read_failed",
                               "message": native.get("read_error") or "The controller configuration was not read",
                               "detail": {}}
            return result
        if not project.is_file():
            result["error"] = {"code": "no_project", "message": "The bridge left no project file", "detail": {}}
            return result
        publish_copy(project, output, overwrite=overwrite)
        result.update(ok=True, output=str(output))
        # A logic read may also rewrite the paired STU in the scratch copy. It is published only
        # when logic_output_path is given; the source STU is never touched.
        changed = bool(stu and _digest(stu) != stu_digest)
        result["stu_changed_in_scratch"] = changed
        result["logic_output"] = None
        if logic_output is not None and changed:
            publish_copy(stu, logic_output, overwrite=overwrite)
            result["logic_output"] = str(logic_output)
        if workbook is not None:
            try:
                exported = export_configuration(str(output), str(workbook), overwrite=overwrite, bridge=bridge,
                                                dialogs=NO_DIALOG_ANSWERS, on_event=on_event)
                result["workbook"] = exported["output"]
                result["sheet_row_counts"] = exported["sheet_row_counts"]
            except (NativeBridgeError, OSError, ValueError) as exc:
                result["workbook_error"] = str(exc)
    return result
