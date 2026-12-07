"""Exchange XML import, validation and export operations."""

from __future__ import annotations

from ..core.paths import ReadPath, WritePath, XmlFilePath, XmlText
from ..core.registry import Effect, operation
from ..products.control_expert import schema as ce_schema
from .context import OperationContext


@operation("ce.xml.import_xml", Effect.EDIT_SESSION, tool="import_xml")
def import_xml(
    ctx,
    kind: str,
    xml_content: XmlText = "",
    file_path: XmlFilePath = "",
    task: str = "",
    import_mode: str = "overwrite",
) -> dict:
    """Import Control Expert XML into the open project ;  the main way to write
    LD/FBD/SFC program logic and bulk content.

    kind: 'section' (program logic, requires task), 'variables', 'dfb', 'ddt',
    'configuration', or 'project' (generic project-level import of an exchange
    file). Provide the XML either inline via xml_content or as file_path.
    import_mode: 'overwrite' (default), 'keep_existing' or 'rename'.

    Authoring graphical logic (kind='section'): for LD, FBD or SFC, FIRST call
    get_language_reference(language) and mirror its validated example, then
    validate_xml the candidate before importing. For Structured Text use
    write_st_logic instead (no XML needed). Always build_project afterwards and
    fix the per-section errors it lists.

    Tip: export an existing object first (read_section / export_xml) and use
    its XML as the structural template ;  Control Expert validates the schema
    strictly.
    """
    return ctx.ce.import_xml(xml_content or None, file_path or None, kind, task or None, import_mode)


def _resolve_schema_dir(ctx: OperationContext) -> str | None:
    """Locate the SrcXmlSchema folder, caching the first success. The install
    path is fixed for the process, so this avoids a COM get_status() round-trip
    and a filesystem re-glob on every validate_xml call once resolved."""
    if ctx.schema_dir:
        return ctx.schema_dir
    install = None
    try:
        install = ctx.ce.get_status().get("installation_path")
    except Exception:
        pass
    ctx.schema_dir = ce_schema.find_schema_dir(install, override=ctx.settings.schema_dir)
    return ctx.schema_dir


@operation("ce.xml.validate", Effect.READ, tool="validate_xml")
def validate_xml(ctx, xml_content: XmlText = "", file_path: ReadPath = "") -> dict:
    """Validate candidate Control Expert exchange XML against the installed XSD
    grammar (the authoritative SrcXmlSchema) BEFORE import_xml / build_project.

    Catches structural errors (unknown elements, bad attribute enumerations,
    wrong ordering) instantly ;  far faster than the import+build round-trip ;  and
    steers authoring toward the full legal element set. Returns
    {valid, root, schema, errors}. For LD documents it additionally checks two
    semantic rules the grammar can't express: per-line cell-count arithmetic
    (each <typeLine>'s cell-spans must sum to nbColumns) and EBOOL-for-edge
    rules (P/N contacts and P/N coils need an EBOOL variable). Other semantics
    (FBD pin geometry, type compatibility) are still caught only by
    build_project, which remains the final oracle. Set SEMCP_SCHEMA_DIR to
    override schema-folder auto-discovery."""
    if file_path and not xml_content:
        with open(file_path, encoding="utf-8", errors="replace") as f:
            xml_content = f.read()
    if not xml_content.strip():
        raise ValueError("Provide xml_content or file_path.")
    sdir = _resolve_schema_dir(ctx)
    if not sdir:
        return {"valid": None, "error": "Could not locate SrcXmlSchema. "
                "Set SEMCP_SCHEMA_DIR to the Control Expert SrcXmlSchema folder."}
    try:
        return {**ce_schema.validate(xml_content, sdir), "schema_dir": sdir}
    except ce_schema.SchemaError as exc:
        return {"valid": None, "error": str(exc)}


@operation("ce.xml.export", Effect.READ, tool="export_xml", min_profile="offline")
def export_xml(ctx, kind: str, task: str = "", name: str = "") -> dict:
    """Export project content as Control Expert XML and return it inline.

    kind: 'variables' (all variables), 'program' (all program logic),
    'configuration' (hardware config), 'dfb' (one DFB type, requires name),
    'section' (one section, requires task and name). Large exports are written
    to a temp file and the path is returned instead.
    """
    return ctx.ce.export_xml(kind, task or None, name or None)


@operation("ce.project.export", Effect.SAVE, tool="export_project")
def export_project(ctx, path: WritePath) -> dict:
    """Export the full application to a .xef or .zef XML exchange file ;
    useful for backup, diffing, or migrating between Control Expert versions."""
    return ctx.ce.export_project(path)
