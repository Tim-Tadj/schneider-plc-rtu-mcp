"""Program structure, language reference and section logic operations."""

from __future__ import annotations

from ..core.registry import Effect, operation
from .models import SectionText
from ..products.remoteconnect.logic_workflow import section_source


@operation("ce.logic.structure", Effect.READ, tool="get_project_structure")
def get_project_structure(ctx) -> dict:
    """List the program structure: tasks (MAST, FAST, ...) with their scan
    settings and the sections in each task (name + IEC language), plus counts
    of events and functional modules."""
    return ctx.ce.get_project_structure()


@operation("ce.logic.data_types", Effect.READ, tool="list_data_types")
def list_data_types(ctx) -> dict:
    """List user data types in the project: DFB types (function blocks) and
    DDTs (structured/array types) with their versions."""
    return ctx.ce.list_data_types()


@operation("ce.logic.language_reference", Effect.READ, tool="get_language_reference")
def get_language_reference(ctx, language: str) -> dict:
    """REQUIRED READING before writing any program logic: the authoring guide
    for a Control Expert language ('ST', 'LD', 'FBD', 'SFC', 'IL').

    Returns the exchange-XML structure rules (validated against a live
    Control Expert build) and a complete example section that imports and
    builds with 0 errors ;  mirror its shapes exactly. Workflow: read this
    guide -> write the section XML -> import_xml(kind='section') ->
    build_project -> fix any errors listed in the build output -> repeat.
    For ST, prefer the write_st_logic tool (no XML needed).
    """
    from ..products.control_expert.lang_reference import REFERENCES

    ref = REFERENCES.get(language.upper())
    if ref is None:
        raise ValueError(f"Unknown language '{language}'. Use one of {sorted(REFERENCES)}.")
    return {"language": language.upper(), **ref}


def language_names() -> list[str]:
    """The languages that have an authoring reference."""
    from ..products.control_expert.lang_reference import REFERENCES

    return sorted(REFERENCES)


def language_reference_text(language: str) -> str:
    """One language's authoring guide and validated example as plain text."""
    from ..products.control_expert.lang_reference import REFERENCES

    ref = REFERENCES.get(language.upper())
    if ref is None:
        raise ValueError(f"Unknown language '{language}'. Use one of {sorted(REFERENCES)}.")
    parts = [ref["guide"]]
    if ref.get("example"):
        parts.append("\nVALIDATED EXAMPLE (imports and builds with 0 errors):\n")
        parts.append(ref["example"])
    return "".join(parts)


@operation("ce.logic.write_st", Effect.EDIT_SESSION, tool="write_st_logic")
def write_st_logic(ctx, task: str, section: str, st_source: str, declare: str = "") -> dict:
    """Write a program section in plain IEC 61131-3 Structured Text ;  no XML
    required. Creates the section or replaces its logic if it exists.

    task is the program task that owns the section ;  'MAST' for the default
    master task (also 'FAST', 'AUX0'..'AUX3', 'SAFE'); call
    get_project_structure to see the project's tasks. section is the section
    name to create or overwrite.
    st_source is raw ST (IF/CASE/FOR, FB calls like 'T1(IN := x, PT := t#3s,
    Q => y);', set()/reset() on EBOOLs, re()/fe() edges). declare optionally
    declares variables as a comma-separated 'name:TYPE' list, e.g.
    'StartPB:BOOL, Delay1:TON, Level:REAL' ;  FB instances called in the code
    (TON/TOF/CTU/DFB types) must exist or be declared here. Run build_project
    afterwards and fix any errors from its output.
    """
    decl = None
    if declare.strip():
        decl = {}
        for pair in declare.split(","):
            name, _, typ = pair.partition(":")
            if name.strip() and typ.strip():
                decl[name.strip()] = typ.strip()
    return ctx.ce.write_st_logic(task, section, st_source, decl)


@operation("ce.logic.place_fb_in_ladder", Effect.EDIT_SESSION, tool="place_fb_in_ladder", min_profile="full")
def place_fb_in_ladder(
    ctx,
    section: str, fb_type: str, instance_name: str, bindings: dict,
    rung_input: str = "", rung_contact: str = "", task: str = "MAST", pos_x: int = 2,
) -> dict:
    """Place a function block in LADDER from scratch ;  NO template needed ;  for
    any project DFB. Then build_project to confirm.

    An FFB in Ladder can't normally be hand-authored (CE owns the pin layout), but
    this generates the correct geometry automatically: it reads the DFB's pin
    interface, places the block (height = max(in,out)+1), wires ONE boolean input
    on its pin-row to the rail (EN left enabled), and binds the rest.

    fb_type: a project DFB type (e.g. 'FC_Valve', 'FC_VSD', 'Motor'). instance_name:
    the FB instance variable. bindings: {pin: variable_or_literal} for the data /
    in-out / output pins (e.g. {"Valve":"AV2","ExtReset":"0"}); auto-declared with
    the right types. rung_input: which BOOL input the rung drives (default: first
    boolean input). rung_contact: the BOOL variable feeding that input (default
    '<instance>_EN'). For elementary EFBs (TON/CTU/…) author in FBD instead.
    Multiple blocks = call once per block (each makes its own section)."""
    return ctx.ce.place_fb_in_ladder(
        task, section, fb_type, instance_name,
        {str(k): str(v) for k, v in bindings.items()},
        rung_input or None, rung_contact or None, pos_x,
    )


@operation("ce.logic.clone_fb_in_ladder", Effect.EDIT_SESSION, tool="use_fb_in_ladder", min_profile="full")
def use_fb_in_ladder(
    ctx,
    template_section: str, new_section: str, instance_name: str,
    bindings: dict, task: str = "MAST",
) -> dict:
    """Place a function block in LADDER by cloning a GUI-authored FFB-in-LD
    template and rebinding it ;  then build_project to confirm.

    WHY: an FFB (EF/EFB/DFB) inside Ladder canNOT be hand-authored as XML ;  its
    pin columns come from Control Expert's GUI auto-layout, which import can't
    reproduce. So author the block in LD ONCE in the GUI (a 'template' section
    containing the FFBBlock), then this tool reuses that exact geometry and only
    swaps the instance name and pin variables. (For freely hand-authored block
    logic, use FBD instead.)

    template_section: name of the GUI-made LD section holding the block.
    new_section: name for the generated section (overwrites if it exists).
    instance_name: the new FB instance variable name.
    bindings: {pinName: variable_or_literal} to bind (e.g.
        {"Valve": "AV2", "ExtIntrlk": "Pump2_Intlk"}); pins you omit keep the
        template's bindings. Variable pins are auto-declared with the type the
        template used for that pin. task: the task of both sections (default MAST)."""
    return ctx.ce.clone_fb_in_ladder(
        task, template_section, new_section, instance_name,
        {str(k): str(v) for k, v in bindings.items()},
    )


@operation("ce.logic.read_st", Effect.READ, tool="read_st_source")
def read_st_source(ctx, task: str, section: str, offset: int = 0, limit: int = 12000) -> dict:
    """Read native ST source without XML overhead, paged by character offset."""
    if offset < 0 or not 1 <= limit <= 32000:
        raise ValueError("offset must be non-negative and limit must be 1..32000")
    source = section_source(ctx.ce.read_section(task, section))
    return {"task": task, "section": section, "source": source[offset:offset + limit],
            "total_characters": len(source), "offset": offset,
            "next_offset": offset + limit if offset + limit < len(source) else None}


@operation("ce.logic.read_section", Effect.READ, tool="read_section")
def read_section(ctx, task: str, section: str) -> SectionText:
    """Read the logic of a program section as Control Expert XML. The XML
    contains the source code (ST text, ladder rungs, FBD networks...) and is
    the same format accepted by import_xml(kind='section')."""
    return ctx.ce.read_section(task, section)


@operation("ce.logic.create_section", Effect.EDIT_SESSION, tool="create_section")
def create_section(ctx, task: str, name: str, language: str = "ST") -> dict:
    """Create a new empty program section in a task.

    language: ST, LD, FBD, SFC, IL or LL984. To fill it with logic:
    - ST: call write_st_logic (plain IEC text, no XML) ;  easiest.
    - LD / FBD / SFC: FIRST call get_language_reference(language) to get the
      validated exchange-XML rules and a worked example, then author the
      section XML and import it with import_xml(kind='section'). SFC suits
      stepwise sequences.
    """
    return ctx.ce.create_section(task, name, language)


@operation("ce.logic.delete_section", Effect.EDIT_SESSION, tool="delete_section")
def delete_section(ctx, task: str, section: str) -> dict:
    """Delete a program section from a task."""
    return ctx.ce.delete_section(task, section)


@operation("ce.logic.create_task", Effect.EDIT_SESSION, tool="create_task", min_profile="full")
def create_task(ctx, task_type: str, periodicity_ms: int = 0) -> dict:
    """Add a task to the project. task_type: MAST, FAST, AUX0..AUX3 or SAFE.
    periodicity_ms > 0 makes the task periodic with that period."""
    return ctx.ce.create_task(task_type, periodicity_ms or None)
