"""RemoteConnect operations: bundles, configuration workbooks, parameter CSVs, audit and paired projects."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from ..core.paths import ReadPath, WritePath, XmlText
from ..core.registry import Effect, operation
from .models import ConfigExport, ConfigInventory
from ..core.run_context import RunContext
from ..products.remoteconnect.audit import (
    audit_remoteconnect_bundle,
    configuration_logic_variable_specs,
    merge_configuration_logic_variables,
)
from ..products.remoteconnect.bundle import (
    discover_bundle,
    inspect_project,
    inventory_project,
    read_feedback,
    read_import_report,
)
from ..products.remoteconnect.logic_workflow import build_logic_copy, section_source
from ..products.remoteconnect.native.client import (
    NativeBridgeError,
    create_configuration_project,
    export_configuration,
    import_configuration_copy,
)
from ..products.remoteconnect.staging import stage_bundle
from ..products.remoteconnect.parameter_csv import (
    create_parameter_csv_copy as _copy_csv,
    inspect_parameter_csv as _inspect_csv,
)
from ..products.remoteconnect.config_diff import DEFAULT_MAX_DIFFERENCES, diff_workbooks
from ..products.remoteconnect.workbook import (
    BulkEditError,
    create_objects_copy,
    create_parent_entities_copy,
    create_workbook_copy,
    inspect_relationships,
    inspect_workbook,
)
from ..pserver.session import CEError


def _native(ctx, run: RunContext | None) -> dict:
    """Bridge options for one call: the configured installation, the request's
    dialog policy and its event sink."""
    return {
        "bridge": ctx.native_bridge(),
        "dialogs": run.dialogs if run else (),
        "on_event": run.emit if run else None,
    }


def _guard_feedback(ctx, arguments: dict, policy) -> None:
    if not arguments.get("log_path"):
        raise ValueError("Supply an explicit log_path inside SEMCP_READ_ROOTS")


@operation("rc.csv.inspect", Effect.READ, tool="inspect_parameter_csv")
def inspect_parameter_csv(ctx, path: ReadPath, tag_filter: str = "", offset: int = 0,
                          limit: int = 50, dnp3_address: int | None = None) -> dict:
    """Inspect site runtime CSV records, with paging and an optional filename check."""
    return _inspect_csv(path, tag_filter=tag_filter, offset=offset, limit=limit, dnp3_address=dnp3_address)


@operation("rc.csv.create_copy", Effect.EDIT_COPY, tool="create_parameter_csv_copy")
def create_parameter_csv_copy(ctx, source_path: ReadPath, output_path: WritePath, patches: list[dict],
                              overwrite: bool = False) -> dict:
    """Patch exact type/element/tag CSV records in a copy with expected_values and a diff."""
    return _copy_csv(source_path, output_path, patches, overwrite=overwrite)


@operation("rc.project.inspect", Effect.READ, tool="inspect_remoteconnect_project")
def inspect_remoteconnect_project(ctx, path: ReadPath) -> dict:
    """Inspect a RemoteConnect project bundle without opening or modifying it.

    path may identify a .PRJ, .RCZ, .STU, or .STA file. An .RCZ is safely
    extracted to a cache and its PRJ and STA are inspected. Returns the matching
    sibling files and a safe summary of the .PRJ FDT/DTM structure. Opaque DTM
    EngineeringData is counted but never deserialized or changed.
    """
    try:
        return inspect_project(path)
    except (FileNotFoundError, ValueError, ElementTree.ParseError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.project.audit", Effect.READ, tool="audit_remoteconnect_project", min_profile="offline")
def audit_remoteconnect_project(ctx, path: ReadPath, rebuild_logic: bool = True, read_sections: bool = True,
                                verify_export: bool = True, run: RunContext = None) -> dict:
    """Audit consistency between a paired RemoteConnect PRJ and STU/STA.

    Headlessly exports the native x70 configuration, validates table relationships
    and known live-editor naming rules, compares every logic-backed object name/DDT with
    the paired logic variables, locates section references, and optionally performs
    a full unsaved rebuild. An isolated logic-editor session is used, both source
    files remain unchanged, and no UI automation is involved.

    path may also be an .RCZ bundle, which is extracted safely to a cache first.
    The configuration is exported twice and the audit fails if the exports
    disagree (verify_export=false skips the second export); unresolved references
    into the Objects sheet are reported as partial_export_suspected and set
    audit_valid=false. Set read_sections=false and/or rebuild_logic=false to
    shorten the run. Progress is emitted as audit_phase events and the result
    has per-phase timings.
    """
    try:
        return audit_remoteconnect_bundle(path, rebuild_logic=rebuild_logic, settings=ctx.settings,
                                          bridge=ctx.native_bridge(), on_event=run.emit if run else None,
                                          read_sections=read_sections, verify_export=verify_export)
    except (
        CEError,
        NativeBridgeError,
        BulkEditError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.project.stage", Effect.EDIT_COPY, tool="stage_remoteconnect_project")
def stage_remoteconnect_project(ctx, source_path: ReadPath, output_dir: WritePath, overwrite: bool = False,
                                include_csv: bool = True) -> dict:
    """Stage a RemoteConnect bundle into a writable directory.

    source_path is an .RCZ (its PRJ, STA/STU and version.txt are extracted
    safely) or any member of a PRJ/STA/STU set (the set and same-name CSV files
    are copied). Files are written only inside output_dir, which must be within
    SEMCP_WRITE_ROOTS; the source is never modified. Use the staged copies for
    audits and edits that need the files under a read root.
    """
    try:
        return stage_bundle(source_path, output_dir, overwrite=overwrite, include_csv=include_csv,
                            check_read=ctx.policy.check_path)
    except (FileNotFoundError, FileExistsError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.config.inventory", Effect.READ, tool="inventory_remoteconnect_configuration")
def inventory_remoteconnect_configuration(ctx, path: ReadPath) -> ConfigInventory:
    """Read the RemoteConnect FDT/DTM topology and configuration-object index.

    Returns every DTM identifier and its InstanceDataRecord groups. Values in
    those records are proprietary serialized payloads and remain opaque; this
    tool never performs unsafe .NET deserialization or modifies the project.
    """
    try:
        return inventory_project(path)
    except (FileNotFoundError, ValueError, ElementTree.ParseError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.read_feedback", Effect.READ, tool="read_remoteconnect_feedback", guard=_guard_feedback)
def read_remoteconnect_feedback(
    ctx,
    log_path: ReadPath = "", latest: bool = True, max_files: int = 20
) -> dict:
    """Read structured RemoteConnect Object Bulk Edit feedback.

    Supply an explicit log_path inside SEMCP_READ_ROOTS. Returns per-object
    changes, warnings and errors,
    source file/line references, counts, and ok=false when errors are present.
    """
    try:
        return read_feedback(log_path or None, latest=latest, max_files=max_files)
    except (FileNotFoundError, ValueError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.inspect", Effect.READ, tool="inspect_remoteconnect_bulk_edit_workbook")
def inspect_remoteconnect_bulk_edit_workbook(
    ctx,
    path: ReadPath, sheet_name: str = "", limit: int = 100, offset: int = 0,
    columns: list[str] | None = None, include_schemas: bool = False,
) -> dict:
    """Read a native RemoteConnect Object Bulk Edit `.xls` workbook.

    Without sheet_name: workbook metadata and a compact `sheets` summary
    ({name, row_count} per sheet); set include_schemas to get every sheet's
    stable machine fields instead. With sheet_name: only that sheet, under
    `selected` ({name, row_count, columns, rows, offset, next_offset}) plus
    `sheet_names`. Rows start at offset and number at most limit (max 5000);
    next_offset is the offset of the following page or null at the end.
    columns limits rows and columns to those machine field names. Use the
    row-2 machine fields, not translated row-1 labels, when creating patches.
    """
    try:
        return inspect_workbook(path, sheet_name or None, limit, offset=offset,
                                columns=list(columns) if columns else None,
                                compact=True, schemas=include_schemas)
    except BulkEditError as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.diff", Effect.READ, tool="diff_remoteconnect_configuration_workbooks")
def diff_remoteconnect_configuration_workbooks(
    ctx,
    left_path: ReadPath,
    right_path: ReadPath,
    sheets: list[str] | None = None,
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
) -> dict:
    """Compare two RemoteConnect bulk-edit workbooks sheet by sheet (offline).

    left_path is the baseline (for example the offline export) and right_path the
    comparison (for example a device read-back export). Compares the network-relevant
    sheets by default: (1) Project Settings, (3) Physical IO, (7) DNP3 Routing,
    (8) IP Routing, (18) Serial Ports, (19) Parameters, (20) Ethernet Ports; sheets
    narrows that list. Returns {identical, difference_count, sheets (per-sheet summary),
    differences, truncated}; each difference is {sheet, kind (changed, only_left,
    only_right, sheet_missing), key, field, left, right}. Values compare as trimmed text.
    """
    try:
        return diff_workbooks(left_path, right_path, list(sheets) if sheets else None, max_differences)
    except BulkEditError as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.relationships", Effect.READ, tool="inspect_remoteconnect_configuration_relationships")
def inspect_remoteconnect_configuration_relationships(
    ctx,
    path: ReadPath, max_issues: int = 200
) -> dict:
    """Validate primary keys and every known cross-sheet XLS relationship.

    Checks object, physical-I/O, DNP3, Modbus device/scanner, and Browser List
    foreign keys, uniqueness, and object-name/sequence-ID agreement before the
    workbook reaches the native DTM importer.
    """
    try:
        return inspect_relationships(path, max_issues=max_issues)
    except BulkEditError as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.create_copy", Effect.EDIT_COPY, tool="create_remoteconnect_bulk_edit_copy")
def create_remoteconnect_bulk_edit_copy(
    ctx,
    template_path: ReadPath,
    output_path: WritePath,
    patches: list[dict] | None = None,
    additions: list[dict] | None = None,
    project_settings: dict[str, str | int | float | bool] | None = None,
    overwrite: bool = False,
) -> dict:
    """Create a patched copy of a RemoteConnect Object Bulk Edit workbook.

    Each patch is {sheet, match, values}; match must select exactly one existing
    row using row-2 machine fields. Example: {sheet:'(20) Ethernet Ports',
    match:{Port:'Ethernet1'}, values:{IpAddress:'192.0.2.10'}}. The template
    is never modified. additions can create an object safely by cloning exactly
    one complete existing row and overriding fields: {sheet, clone:{...},
    values:{Name:'NewObject', SequenceId:123}}. Hidden/required fields are
    retained from the source row. For a table with no prototype rows, pass
    {sheet, blank:true, values:{...}} to write a fully specified row. The
    project_settings mapping updates stable keys from the Project Settings
    sheet, for example {RtuProjectSettingsDataLoggingSelected:'Enabled <1>'}.
    The direct DTM import remains the semantic gate.
    """
    try:
        return create_workbook_copy(
            template_path,
            output_path,
            patches,
            additions=additions,
            project_settings=project_settings,
            overwrite=overwrite,
        )
    except (BulkEditError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.create_objects_copy", Effect.EDIT_COPY, tool="create_remoteconnect_objects_copy")
def create_remoteconnect_objects_copy(
    ctx,
    template_path: ReadPath,
    output_path: WritePath,
    objects: list[dict],
    overwrite: bool = False,
) -> dict:
    """Create x70 objects and their dependent table relationships atomically.

    Each object requires name and an existing compatible prototype. Optional
    values override object fields. relationships may bind it to a Browser List,
    Modbus server status, Modbus scanner point, physical-I/O channel, DNP3 device
    status, DNP3 point, or existing data log. Sequence IDs are allocated
    automatically; scanner ranges expand when necessary. The produced workbook
    must pass cross-sheet validation and should then be applied with the strict
    native DTM import tool.
    """
    try:
        return create_objects_copy(
            template_path, output_path, objects, overwrite=overwrite
        )
    except (BulkEditError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.workbook.create_parent_entities_copy", Effect.EDIT_COPY, tool="create_remoteconnect_parent_entities_copy")
def create_remoteconnect_parent_entities_copy(
    ctx,
    template_path: ReadPath,
    output_path: WritePath,
    browser_lists: list[dict] | None = None,
    data_logs: list[dict] | None = None,
    modbus_devices: list[dict] | None = None,
    modbus_scanners: list[dict] | None = None,
    dnp_devices: list[dict] | None = None,
    dnp_points: list[dict] | None = None,
    overwrite: bool = False,
) -> dict:
    """Create configuration parents before linking RemoteConnect objects.

    Supports Browser Lists, data logs, Modbus devices/scanners, and DNP3
    controlling-station devices/points. IDs and name references are allocated
    automatically. A compatible native row is cloned when available; an empty
    table receives a fully specified blank row. Use values for controller- and
    protocol-specific fields. Modbus devices use {name, prototype_name?, values};
    scanners use {device_name, register_start, register_quantity,
    prototype_scanner_sequence_id?, values?}. DNP3 devices use {name,
    prototype_name?, values:{DeviceAddress,...}}; points use {device_name,
    remote_point_number, point_type}, where point_type is digital_input,
    digital_output, analog_input, analog_output, or counter_input. Then apply
    the result through the strict native import/re-export gate. The template is
    never modified.
    """
    try:
        return create_parent_entities_copy(
            template_path,
            output_path,
            browser_lists=browser_lists,
            data_logs=data_logs,
            modbus_devices=modbus_devices,
            modbus_scanners=modbus_scanners,
            dnp_devices=dnp_devices,
            dnp_points=dnp_points,
            overwrite=overwrite,
        )
    except (BulkEditError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.config.create_project", Effect.EDIT_COPY, tool="create_remoteconnect_configuration_project")
def create_remoteconnect_configuration_project(
    ctx,
    output_path: WritePath,
    controller: str = "SCADAPack x70",
    overwrite: bool = False,
    run: RunContext = None,
) -> dict:
    """Create a new RemoteConnect PRJ from the installed DTM catalog.

    Creates and validates the CommDTM -> x70 controller topology without a
    template and without UI automation, then saves and reopens the new PRJ.
    """
    try:
        return create_configuration_project(
            output_path, controller=controller, overwrite=overwrite, **_native(ctx, run)
        )
    except (NativeBridgeError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.project.create", Effect.EDIT_COPY, tool="create_remoteconnect_project")
def create_remoteconnect_project(
    ctx,
    project_path: WritePath,
    platform: str,
    task: str = "MAST",
    section: str = "Main",
    st_source: str = "",
    variables: list[dict] | None = None,
    configuration_workbook: ReadPath = "",
    settings_xso: XmlText = "",
    overwrite: bool = False,
    run: RunContext = None,
) -> dict:
    """Create a complete paired RemoteConnect PRJ/STU project from scratch.

    project_path must end in .prj; the logic project is written beside it with
    the same stem and a .stu suffix. platform is the installed Logic Editor
    catalog family (SCADAPack47x, SCADAPack57x, or SCADAPack1070). The server
    must have SEMCP_XPDF_CONTEXT set to the installed SCADAPack xpdf file.
    Optional variables require name/type and may include comment, address, and
    initial_value. When st_source is supplied, it is written to task/section.
    settings_xso is optional inline XSO XML. An optional native XLS can configure
    the new x70 DTM. Every enabled,
    logic-backed configuration object is automatically declared in the STU;
    explicit variables with the same name must use the exact configured DDT.
    The parent output directory must be new. Both outputs are staged, rebuilt,
    saved, reopened and published together by an exclusive directory rename.
    No templates and no UI automation are used.
    """
    configuration_output = Path(project_path).expanduser().resolve()
    if configuration_output.suffix.lower() != ".prj":
        raise ValueError("project_path must end in .prj")
    logic_output = configuration_output.with_suffix(".stu")
    ctx.policy.check_path(configuration_output, write=True)
    ctx.policy.check_path(logic_output, write=True)
    if overwrite or configuration_output.parent.exists():
        raise ValueError("Paired creation requires a new output directory; overwriting a project pair is not supported")
    existing = [str(path) for path in (configuration_output, logic_output) if path.exists()]
    if existing and not overwrite:
        raise ValueError(
            "Output exists (set overwrite=true to replace both project files): "
            + ", ".join(existing)
        )
    allowed_platforms = {"SCADAPack47x", "SCADAPack57x", "SCADAPack1070"}
    if platform not in allowed_platforms:
        raise ValueError(f"platform must be one of {sorted(allowed_platforms)}")
    xpdf_context = ctx.settings.xpdf_context
    if not xpdf_context or not os.path.isfile(xpdf_context):
        raise ValueError(
            "SEMCP_XPDF_CONTEXT must point to the installed SCADAPack .xpdf file "
            "before the MCP server starts"
        )

    requested_variables = list(variables or [])
    logic_sync = None
    if configuration_workbook:
        requested_variables, logic_sync = merge_configuration_logic_variables(
            configuration_logic_variable_specs(configuration_workbook),
            requested_variables,
        )

    configuration_output.parent.parent.mkdir(parents=True, exist_ok=True)
    created_variables: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="remoteconnect-full-project-", dir=configuration_output.parent.parent) as temporary:
        stage = Path(temporary)
        staged_configuration = stage / configuration_output.name
        staged_logic = stage / logic_output.name
        configuration = create_configuration_project(str(staged_configuration), **_native(ctx, run))
        if configuration_workbook:
            imported_configuration = stage / (configuration_output.stem + "-configured.prj")
            imported = import_configuration_copy(
                str(staged_configuration),
                configuration_workbook,
                str(imported_configuration),
                require_clean=True,
                **_native(ctx, run),
            )
            if not imported["ok"] or not imported["published"]:
                return {
                    "ok": False,
                    "published": False,
                    "configuration": configuration,
                    "configuration_import": imported,
                    "reason": "The x70 DTM reported configuration errors; no project files were published.",
                }
            staged_configuration = imported_configuration
        else:
            imported = None

        editor = ctx.session_factory()
        try:
            logic = editor.new_logic_editor_project(
                platform, xpdf_context, settings_xso or None
            )
            for index, spec in enumerate(requested_variables):
                if not spec.get("name") or not spec.get("type"):
                    raise ValueError(f"variables[{index}] requires non-empty name and type")
                created_variables.append(editor.create_variable(
                    str(spec["name"]),
                    str(spec["type"]),
                    spec.get("comment"),
                    spec.get("address"),
                    spec.get("initial_value"),
                ))
            written = None
            if st_source.strip():
                written = editor.write_st_logic(task, section, st_source, None)
            build = editor.build_project(True)
            if build.get("build_state") != "built_ok":
                raise RuntimeError(f"Logic build did not succeed: {build}")
            saved = editor.save_project(str(staged_logic))
            editor.close_project(False)
            editor.open_project(str(staged_logic))
            reopened_build = editor.build_project(True)
            if reopened_build.get("build_state") != "built_ok" or reopened_build.get("error"):
                raise ValueError(f"Saved and reopened logic failed a full rebuild: {reopened_build}")
            if st_source.strip():
                reopened_source = section_source(editor.read_section(task, section))
                if reopened_source.replace("\r\n", "\n").rstrip("\n") != st_source.replace("\r\n", "\n").rstrip("\n"):
                    raise ValueError("Saved and reopened source does not match the requested ST")
        finally:
            try:
                editor.close_project(False)
            finally:
                editor.shutdown()

        if not staged_configuration.is_file() or not staged_logic.is_file():
            raise RuntimeError("Staged RemoteConnect project pair is incomplete")
        publication = stage / "publish"
        publication.mkdir()
        shutil.copy2(staged_logic, publication / logic_output.name)
        shutil.copy2(staged_configuration, publication / configuration_output.name)
        # The vendor runtime is Windows-only. Windows directory rename is exclusive,
        # and publishes both files together on the same filesystem.
        os.rename(publication, configuration_output.parent)

    return {
        "ok": True,
        "published": True,
        "configuration_path": str(configuration_output),
        "logic_path": str(logic_output),
        "platform": platform,
        "configuration": configuration,
        "configuration_import": imported,
        "logic": logic,
        "variables": created_variables,
        "configuration_logic_synchronization": logic_sync,
        "section": written,
        "build": build,
        "saved": saved,
        "reopened_build": reopened_build,
        "atomic_directory_publication": True,
        "headless": True,
        "ui_automation": False,
        "template_used": False,
    }


@operation("rc.config.export", Effect.EDIT_COPY, tool="export_remoteconnect_configuration")
def export_remoteconnect_configuration(
    ctx,
    source_path: ReadPath, output_path: WritePath, overwrite: bool = False, run: RunContext = None,
) -> ConfigExport:
    """Export the x70 controller configuration to a native RemoteConnect XLS.

    Uses the installed FDT/DTM APIs headlessly; it does not launch, click, or
    automate RemoteConnect. The source PRJ is copied to temporary storage before
    the DTM is opened, so this read operation cannot rewrite the source project.
    """
    try:
        return export_configuration(source_path, output_path, overwrite=overwrite, **_native(ctx, run))
    except (NativeBridgeError, BulkEditError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.config.apply_copy", Effect.EDIT_COPY, tool="apply_remoteconnect_configuration_copy")
def apply_remoteconnect_configuration_copy(
    ctx,
    source_path: ReadPath,
    workbook_path: ReadPath,
    output_path: WritePath,
    overwrite: bool = False,
    require_clean: bool = True,
    run: RunContext = None,
) -> dict:
    """Import a native x70 configuration XLS and save a new PRJ copy.

    This is a fully programmatic FDT/DTM operation with no UI automation. The
    source is immutable. Import feedback is parsed into structured per-object
    errors; the output is never published
    unless the DTM accepts the workbook, reports no errors, saves, and reopens.
    require_clean is retained for compatibility and does not bypass validation.
    """
    try:
        return import_configuration_copy(
            source_path,
            workbook_path,
            output_path,
            overwrite=overwrite,
            require_clean=require_clean,
            **_native(ctx, run),
        )
    except (NativeBridgeError, BulkEditError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.config.read_import_report", Effect.READ, tool="read_remoteconnect_import_report")
def read_remoteconnect_import_report(ctx, log_path: ReadPath) -> dict:
    """Parse the UTF-16 diagnostic report from a headless x70 XLS import."""
    try:
        return read_import_report(log_path)
    except (FileNotFoundError, OSError) as exc:
        raise ValueError(str(exc)) from exc


@operation("rc.logic.open", Effect.SESSION, tool="open_remoteconnect_logic")
def open_remoteconnect_logic(ctx, path: ReadPath) -> dict:
    """Open the paired UnitySoControl logic project for a RemoteConnect bundle.

    Pass any matching .PRJ/.RCZ/.STU/.STA path. Configure the SCADAPack OEM
    context with SEMCP_XPDF_CONTEXT before starting the server.
    SEMCP_LIBSET_VERSION selects the library set: KEEP (the default) keeps the
    project's own, LATEST upgrades, or give a version such as 16.2. The RemoteConnect configuration file is not
    modified by this operation.
    """
    bundle = discover_bundle(path)
    logic = bundle.get("logic_file")
    if not logic:
        raise ValueError(f"No paired .STU or .STA logic file found for: {path}")
    opened = ctx.ce.open_project(logic)
    return {"bundle": bundle, "logic": opened}


@operation("rc.logic.build_copy", Effect.EDIT_COPY, tool="build_remoteconnect_logic_copy")
def build_remoteconnect_logic_copy(
    ctx,
    source_path: ReadPath,
    output_path: WritePath,
    task: str,
    section: str,
    st_source: str,
    variables: list[dict] | None = None,
    declare: dict[str, str] | None = None,
    overwrite: bool = False,
) -> dict:
    """Safely edit ST logic and save only after a clean build, always to a copy.

    source_path may be any member of a RemoteConnect bundle; its paired logic
    file is opened without saving in place. output_path must be a new .STU
    path unless overwrite=true. variables is an optional list of dictionaries
    with name/type and optional comment/address/initial_value. declare contains
    section-local or FB declarations. On edit/build failure the application is
    closed without saving and output_path is not written.
    """
    return build_logic_copy(source_path, output_path, task, section, st_source,
                            variables, declare, overwrite, bridge_factory=ctx.session_factory)
