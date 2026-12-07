"""Hardware configuration operations: CPU, racks, drops and modules."""

from __future__ import annotations

from ..core.registry import Effect, operation


@operation("ce.hardware.get", Effect.READ, tool="get_hardware", min_profile="full")
def get_hardware(ctx) -> dict:
    """List the full hardware configuration: CPU plus the bus → drop → rack →
    module tree with part numbers, versions and topological addresses."""
    return ctx.ce.get_hardware()


@operation("ce.hardware.add_module", Effect.EDIT_SESSION, tool="add_io_module", min_profile="full")
def add_io_module(
    ctx,
    part_number: str,
    slot: int,
    version: str = "02.00",
    rack: int = 0,
    drop: int = -1,
    bus: str = "",
) -> dict:
    """Add a hardware module (IO, communication, ...) to a rack slot.

    part_number and version must exactly match the hardware catalog for the
    PLC family, e.g. 'BMX DDI 1602' (16x DI), 'BMX DDO 1602' (16x DO),
    'BMX AMI 0410' (4x AI), 'BMX NOE 0100' (Ethernet) ;  version '02.00' fits
    most M340 IO modules ('01.00' for some; try both). slot is the rack
    position (the CPU usually occupies slot 0). rack/drop/bus default to the
    local rack on the local bus; use get_hardware to see the topology.
    """
    return ctx.ce.add_io_module(
        part_number, slot, version, rack, None if drop < 0 else drop, bus or None
    )


@operation("ce.hardware.remove_module", Effect.EDIT_SESSION, tool="remove_io_module", min_profile="full")
def remove_io_module(ctx, slot: int, rack: int = 0, drop: int = -1, bus: str = "") -> dict:
    """Remove the module at a rack slot."""
    return ctx.ce.remove_io_module(slot, rack, None if drop < 0 else drop, bus or None)


@operation("ce.hardware.add_drop", Effect.EDIT_SESSION, tool="add_drop", min_profile="full")
def add_drop(ctx, bus: str, drop: int, part_number: str, version: str = "01.00") -> dict:
    """Add a drop to a bus ;  e.g. a remote X80 EIO drop on the EIO/RIO bus of an
    M580 ('M580 Drop for Ethernet'). bus is a substring of the bus name from
    get_hardware (e.g. 'EIO'); drop is the drop topo number. Then use add_rack
    and add_io_module to populate it (remote racks need their own power
    supply)."""
    return ctx.ce.add_drop(bus, drop, part_number, version)


@operation("ce.hardware.add_rack", Effect.EDIT_SESSION, tool="add_rack", min_profile="full")
def add_rack(ctx, bus: str, drop: int, rack: int, part_number: str, version: str = "01.00") -> dict:
    """Add a rack to a drop (e.g. 'BME XBP 1200' in a remote EIO drop). Then
    add a power supply and modules with add_io_module (set drop/bus to target
    the remote rack; remote drops start with a CRA adapter in slot 0)."""
    return ctx.ce.add_rack(bus, drop, rack, part_number, version)


@operation("ce.hardware.replace_module", Effect.EDIT_SESSION, tool="replace_io_module", min_profile="full")
def replace_io_module(
    ctx,
    slot: int,
    old_part_number: str,
    old_version: str,
    new_part_number: str,
    new_version: str,
    rack: int = 0,
    drop: int = -1,
    bus: str = "",
) -> dict:
    """Replace a module in place (keeps the slot) ;  e.g. swap the default power
    supply new_project puts on the local rack. Old part number/version must
    match the current module exactly (see get_hardware)."""
    return ctx.ce.replace_io_module(
        slot, old_part_number, old_version, new_part_number, new_version,
        rack, None if drop < 0 else drop, bus or None,
    )


@operation("ce.hardware.replace_rack", Effect.EDIT_SESSION, tool="replace_rack", min_profile="full")
def replace_rack(
    ctx,
    rack: int,
    old_part_number: str,
    old_version: str,
    new_part_number: str,
    new_version: str,
    drop: int = -1,
    bus: str = "",
) -> dict:
    """Replace a rack in place (e.g. the default BME XBP 0800 new_project
    creates -> BME XBP 0400). Modules on the rack are kept where the new rack
    has the same slots."""
    return ctx.ce.replace_rack(
        rack, old_part_number, old_version, new_part_number, new_version,
        None if drop < 0 else drop, bus or None,
    )


@operation("ce.hardware.change_cpu", Effect.EDIT_SESSION, tool="change_cpu", min_profile="full")
def change_cpu(ctx, part_number: str, version: str) -> dict:
    """Replace the project's CPU with another from the hardware catalog
    (e.g. 'BMX P34 2020' + '02.70')."""
    return ctx.ce.change_cpu(part_number, version)
