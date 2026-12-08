"""Live values over Modbus TCP. Registered only with the full profile and the online opt-in.

Writing values (``modbus.write_tags``) runs only through a human-confirmed
ticket; ``plan_write_tags`` validates and resolves the tags and returns it.
"""

from __future__ import annotations

import re

from ..core.paths import ReadPath
from ..core.registry import Effect, operation
from .models import TagValues
from ..core.tickets import TicketRequest
from ..fieldbus.modbus import ModbusError, parse_address
from ..products.remoteconnect.workbook import BulkEditError, read_modbus_objects
from .context import OperationContext


def _default_type_for(address: str) -> str:
    """Default IEC type when a raw %-address is given without one."""
    try:
        family, _, _ = parse_address(address)
    except ModbusError:
        return "INT"
    return "BOOL" if family in ("M", "MX") else "INT"


_NUMERIC_SPEC = re.compile(r"^\d{5,6}(\.\d{1,2})?(:.*)?$")


def _build_tag_plan(ctx: OperationContext, specs: list[str], allow_numeric: bool = False) -> list[list]:
    """Turn tag specs into [label, address, type] rows. Each spec is a global
    variable name (address+type resolved from the project) or an explicit
    address with optional ':TYPE' (e.g. '%MW2:REAL', '%MW70:UDINT', '%M3').
    With allow_numeric (reads only) 5/6-digit Modicon numbers such as
    '410000:UINT' are explicit addresses too; their type is left blank so the
    reader applies its unsigned default."""
    plan: list[list] = []
    names: list[str] = []
    for spec in specs:
        spec = spec.strip()
        if not spec:
            continue
        if spec.startswith("%"):
            addr, _, typ = spec.partition(":")
            plan.append([spec, addr.strip(), typ.strip() or _default_type_for(addr.strip())])
        elif allow_numeric and _NUMERIC_SPEC.match(spec):
            addr, _, typ = spec.partition(":")
            plan.append([spec, addr.strip(), typ.strip()])
        else:
            names.append(spec)
            plan.append([spec, None, None])
    if names:
        resolved = ctx.ce.resolve_addresses(names)
        for row in plan:
            if row[1] is None:
                rec = resolved.get(row[0], {})
                row[1], row[2] = rec.get("address", ""), rec.get("type", "")
    return plan


@operation("modbus.connect", Effect.ONLINE_READ, tool="modbus_connect")
def modbus_connect(ctx, host: str, port: int = 502, unit: int = 1, word_order: str = "low_first") -> dict:
    """Open a Modbus TCP link to a Modicon CPU's embedded server for live
    read/write of LOCATED tags (%M / %MW) while the PLC runs ;  the channel
    SCADA uses, and the only way this server reads/writes live values (the
    UDE/COM API cannot).

    Only located tags work: unlocated DFB internals (e.g. Pump1.Running)
    must be mirrored to a %MW/%M address in the program first. word_order is
    for 32-bit REAL/DINT: 'low_first' (Schneider default) or 'high_first'.
    Works against the SIMULATOR (host='127.0.0.1', the endpoint a Vijeo
    Designer I/O scanner reaches) as well as a real CPU IP; port 502."""
    return ctx.mb.connect(host, port, unit, word_order)


@operation("modbus.disconnect", Effect.ONLINE_READ, tool="modbus_disconnect")
def modbus_disconnect(ctx) -> dict:
    """Close the Modbus TCP connection."""
    return ctx.mb.disconnect()


@operation("modbus.status", Effect.ONLINE_READ, tool="modbus_status")
def modbus_status(ctx) -> dict:
    """Report the Modbus TCP connection state and decode settings."""
    return ctx.mb.status()


@operation("modbus.read_tags", Effect.ONLINE_READ, tool="read_tags")
def read_tags(ctx, tags: str) -> TagValues:
    """Read live values over Modbus TCP (modbus_connect first). tags is a
    comma-separated list; each item is a global variable name (its %address
    and IEC type are looked up from the project), an explicit address
    '%MW70' / '%M3' / '%MW10.2', or a Modicon number: 6 digits (000001
    coils, 100001 discrete inputs, 300001 input registers, 400001 holding
    registers) or the 5-digit form, e.g. '410000:UINT', '300005', '100004'.
    Optionally typed '%MW2:REAL' or '%MW70:UDINT' (default INT for %MW, BOOL
    for %M, UINT for numeric register addresses). UINT and UDINT never come
    back negative. Contiguous registers share one request. Read only.
    Returns {values:{tag:value}} and any per-tag errors."""
    plan = _build_tag_plan(ctx, tags.split(","), allow_numeric=True)
    errors: dict = {}
    specs = []
    for label, addr, typ in plan:
        if not addr:
            errors[label] = "no located %M/%MW address (unknown name or unlocated tag)"
        else:
            specs.append((label, addr, typ))
    values, read_errors = ctx.mb.read_many(specs) if specs else ({}, {})
    errors.update(read_errors)
    out: dict = {"values": {label: values[label] for label, _, _ in plan if label in values}}
    if errors:
        out["errors"] = errors
    return out


@operation("modbus.read_objects", Effect.ONLINE_READ, classic=False)
def read_objects(ctx, workbook_path: ReadPath, names: list[str] | None = None, name_filter: str = "") -> TagValues:
    """Read SCADAPack RemoteConnect objects live over Modbus TCP by name
    (modbus_connect first). workbook_path is a RemoteConnect bulk-edit .xls;
    each object's ModbusRegister (6-digit Modicon number) and ModbusDataType
    ('UINT <3>', 'Discrete <1>', 'REAL ...') come from its '(2) Objects' sheet.

    names selects objects exactly; name_filter keeps those whose name contains
    the text (case-insensitive). With neither, every object that has a Modbus
    register is read. 32-bit values use the connection's word_order
    ('low_first' matches the RTU setting 'High byte/Low word first (3412)').
    Contiguous registers of one table are read in single requests. Read only.
    Returns {values:{name:value}} and {errors:{name:reason}} for unknown names,
    objects without a Modbus register and failed reads."""
    try:
        objects = read_modbus_objects(workbook_path)
    except BulkEditError as exc:
        raise ValueError(str(exc)) from exc
    by_name = {row["name"]: row for row in objects}
    errors: dict = {}
    if names:
        chosen = []
        for name in dict.fromkeys(str(n).strip() for n in names if str(n).strip()):
            if name in by_name:
                chosen.append(by_name[name])
            else:
                errors[name] = "no object with this name in the workbook"
    else:
        chosen = list(by_name.values())
    if name_filter:
        needle = name_filter.lower()
        chosen = [row for row in chosen if needle in row["name"].lower()]
    specs = []
    for row in chosen:
        if row["register"]:
            specs.append((row["name"], row["register"], row["type"]))
        else:
            errors[row["name"]] = "object has no ModbusRegister"
    values, read_errors = ctx.mb.read_many(specs) if specs else ({}, {})
    errors.update(read_errors)
    out: dict = {"values": {spec[0]: values[spec[0]] for spec in specs if spec[0] in values}}
    if errors:
        out["errors"] = errors
    return out


def modbus_target(ctx) -> dict:
    """The Modbus TCP endpoint this server is connected to (no traffic)."""
    status = ctx.mb.status()
    return {"kind": "modbus_tcp", "host": status.get("host"), "port": status.get("port"),
            "unit": status.get("unit"), "connected": bool(status.get("connected"))}


@operation("modbus.plan_write_tags", Effect.READ, tool="plan_write_tags", min_profile="full")
def plan_write_tags(ctx, values: dict) -> dict:
    """Plan writing live values to located tags over Modbus TCP; returns a ticket.

    values is as for write_tags. The ticket records the connected endpoint
    (host, port, unit) and each tag's resolved %address and type, so the user
    sees exactly what would be written before confirming. Nothing is written now."""
    if not isinstance(values, dict) or not values:
        raise ValueError("values must map at least one tag to a value")
    target = modbus_target(ctx)
    if not target["connected"]:
        raise ValueError("Not connected. Call modbus_connect first.")
    resolved = _build_tag_plan(ctx, [str(key) for key in values])
    unresolved = [label for label, addr, _ in resolved if not addr]
    if unresolved:
        raise ValueError(f"No located %M/%MW address for: {', '.join(unresolved)}")
    return TicketRequest(
        op="modbus.write_tags", parameters={"values": dict(values)}, target=target,
        summary=f"Write {len(values)} live value(s) over Modbus TCP to {target['host']}:{target['port']} unit {target['unit']}",
        details={"tags": [{"tag": label, "address": addr, "type": typ, "value": values.get(label)}
                          for label, addr, typ in resolved]},
        current_target=lambda: modbus_target(ctx),
    )


@operation("modbus.write_tags", Effect.PHYSICAL, tool="write_tags", planner="modbus.plan_write_tags")
def write_tags(ctx, values: dict) -> dict:
    """Write live values to located tags over Modbus TCP (modbus_connect
    first). DANGEROUS ;  changes a running controller's process.

    values maps each tag (a global variable name, or an address like
    '%MW86' / '%M0' / '%MW2:REAL') to the value to write. Booleans go to %M
    coils or %MWi.j bits; numbers to %MW (INT, 1 word) or two %MW words
    (REAL/DINT/UDINT). Returns {written:{tag:value}} and any per-tag errors.
    The server asks the user to confirm first."""
    plan = _build_tag_plan(ctx, list(values.keys()))
    written, errors = {}, {}
    for label, addr, typ in plan:
        if not addr:
            errors[label] = "no located %M/%MW address (unknown name or unlocated tag)"
            continue
        try:
            ctx.mb.write_one(addr, typ, values[label])
            written[label] = values[label]
        except ModbusError as exc:
            errors[label] = str(exc)
    out: dict = {"written": written}
    if errors:
        out["errors"] = errors
    return out
