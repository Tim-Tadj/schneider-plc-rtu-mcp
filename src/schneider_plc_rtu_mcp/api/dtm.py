"""DTM topology, dataset and CPU Ethernet operations."""

from __future__ import annotations

from ..core.paths import XmlText
from ..core.registry import Effect, operation


@operation("ce.dtm.list", Effect.READ, tool="list_dtms", min_profile="full")
def list_dtms(ctx) -> dict:
    """List the project's DTM topology (DTM Browser): communication/master
    DTMs and their slave devices, with names, DTM ids, types, and bus
    addresses (IP for Modbus TCP / EtherNet/IP devices)."""
    return ctx.ce.list_dtms()


@operation("ce.dtm.add", Effect.EDIT_SESSION, tool="add_dtm", min_profile="full")
def add_dtm(
    ctx,
    device_type_name: str,
    dtm_name: str,
    parent_dtm: str = "",
    protocol_id: str = "",
    prog_id: str = "",
    version: str = "",
) -> dict:
    """Add a DTM to the project topology.

    Top-level communication DTM: leave parent_dtm empty (e.g. on M580 the CPU
    DTM 'BMEP58_ECPU_EXT' usually exists already). Slave device under a master
    DTM: set parent_dtm to the master's name and device_type_name to the
    catalog entry ;  e.g. add a generic Modbus TCP slave with
    device_type_name='Modbus Device' under the M580 CPU DTM. After adding,
    set its IP with set_dtm_address and configure scan requests with
    get/set_dtm_dataset or set_dtm_control_parameters.
    """
    return ctx.ce.add_dtm(
        device_type_name, dtm_name, parent_dtm or None, protocol_id or None,
        prog_id or None, version or None,
    )


@operation("ce.dtm.delete", Effect.EDIT_SESSION, tool="delete_dtm", min_profile="full")
def delete_dtm(ctx, name: str) -> dict:
    """Delete a DTM (and its children) from the topology by name."""
    return ctx.ce.delete_dtm(name)


@operation("ce.dtm.set_address", Effect.EDIT_SESSION, tool="set_dtm_address", min_profile="full")
def set_dtm_address(
    ctx,
    name: str, address: str = "", gateway: str = "", subnet: str = ""
) -> dict:
    """Set a slave DTM's bus address ;  for Modbus TCP / EtherNet/IP devices
    this is the IP address (e.g. '192.0.2.21'); for fieldbus slaves the
    node number. Optionally also set the device's gateway and subnet mask
    (the gateway must be in the same IP domain as the address or the build
    warns 'IP Address and Gateway address are not in the same domain').
    Setting gateway/subnet rewrites the project archive: the project is
    reloaded and UNSAVED ;  build_project then save_project afterwards."""
    return ctx.ce.set_dtm_address(name, address, gateway or None, subnet or None)


@operation("ce.dtm.get_control_parameters", Effect.READ, tool="get_dtm_control_parameters", min_profile="full")
def get_dtm_control_parameters(ctx, name: str) -> dict:
    """Read a master/communication DTM's control parameters as XML
    (CetControlParameterOutput schema): Modbus TCP I/O scanner lines with IP,
    unit id, timeouts, repetitive rate, and the ModbusTcpRequest entries
    (read/write start addresses and sizes)."""
    return ctx.ce.get_dtm_control_parameters(name)


@operation("ce.dtm.set_control_parameters", Effect.EDIT_SESSION, tool="set_dtm_control_parameters", min_profile="full")
def set_dtm_control_parameters(ctx, name: str, xml: XmlText, build: bool = True) -> dict:
    """Write a master DTM's control parameters (CetControlParameterInput XML)
    ;  scanner sizing and %MW mapping of the I/O scan. With build=True the
    DTM→PLC control information is rebuilt afterwards. Read the current
    values with get_dtm_control_parameters first and mirror the schema."""
    return ctx.ce.set_dtm_control_parameters(name, xml, build)


@operation("ce.dtm.get_dataset", Effect.READ, tool="get_dtm_dataset", min_profile="full")
def get_dtm_dataset(ctx, name: str) -> dict:
    """Export a slave DTM's configuration dataset for INSPECTION. The payload is
    a binary-framed FDT container (UTF-16 XML wrapped in length/GUID/type bytes),
    so the returned 'xml' has the framing stripped for reading and is NOT
    byte-faithful ;  do not edit it and write it back via set_dtm_dataset (the
    response carries a 'note' saying so). For M580 Modbus scan lines, use
    get_master_dtm_dataset / set_master_dtm_dataset instead."""
    return ctx.ce.get_dtm_dataset(name)


@operation("ce.dtm.set_dataset", Effect.EDIT_SESSION, tool="set_dtm_dataset", min_profile="full")
def set_dtm_dataset(ctx, name: str, xml: XmlText) -> dict:
    """Import a slave DTM configuration dataset (previously exported with
    get_dtm_dataset, possibly modified)."""
    return ctx.ce.set_dtm_dataset(name, xml)


@operation("ce.dtm.get_master_dataset", Effect.READ, tool="get_master_dtm_dataset", min_profile="full")
def get_master_dtm_dataset(ctx, dtm: str = "") -> dict:
    """Read the master/CPU DTM dataset XML ;  THE document holding the Modbus
    TCP scan lines (M580 DTMs XML Dataset spec).

    Each scanned device is a <SlaveDevice deviceTag="..."> under
    <SlaveDevices>; its <ModbusTCP><ManagedModbusRequestList> holds one
    <ManagedModbusRequest Index="N"> per scan line with Parameters attributes
    requestSettingBit (connection number), requestSettingRDAddress/RDLength,
    requestSettingWRAddress/WRLength, requestInputObjID/requestOutputObjID.
    dtm defaults to the first (CPU) DTM node.
    """
    return ctx.ce.get_master_dtm_dataset(dtm or None)


@operation("ce.dtm.set_master_dataset", Effect.EDIT_SESSION, tool="set_master_dtm_dataset", min_profile="full")
def set_master_dtm_dataset(ctx, xml: XmlText, dtm: str = "") -> dict:
    """Write back a modified master DTM dataset (adds/edits Modbus scan
    lines) and reload the project from the modified exchange archive.

    To add a Modbus scan request, insert into the target SlaveDevice's
    <ManagedModbusRequestList> a node shaped exactly like this (validated):

      <ManagedModbusRequest Index="0" State="0" FromExtTool="1">
        <Parameters requestSettingBit="1" requestSettingUnitID="255"
          requestSettingTimeout="1500" requestSettingRepetitiveRate="60"
          requestSettingRDAddress="0" requestSettingRDLength="10"
          requestSettingLastValue="0" requestSettingWRAddress="0"
          requestSettingWRLength="10" requestUniqueID="<NEW RANDOM GUID>"
          requestInputObjID="1024" requestOutputObjID="1025"
          requestReservedInputObjID="65535" requestReservedOutputObjID="1025"/>
      </ManagedModbusRequest>

    Rules (M580 CPU scanner): Index increments per request within the device
    starting at 0; requestSettingBit is the connection number (Modbus range
    1-128, unique across the scanner); requestUniqueID must be a fresh GUID;
    requestInput/OutputObjID use an even/odd pair (n, n+1) from 1024-1279 per
    connection, 65535 for an unused direction; RD/WR address+length are in
    words (slave-index format, 0-based). After this call the project is
    reloaded and UNSAVED ;  run build_project to validate (the scan line then
    appears in get_dtm_control_parameters), then save_project.
    """
    return ctx.ce.set_master_dtm_dataset(xml, dtm or None)


@operation("ce.hardware.configure_cpu_ethernet", Effect.EDIT_SESSION, tool="configure_cpu_ethernet", min_profile="full")
def configure_cpu_ethernet(
    ctx,
    ip: str = "",
    subnet: str = "",
    gateway: str = "",
    ip_a: str = "",
    ip_b: str = "",
    ip_d: str = "",
    enable_tftp: int = -1,
    enable_eip: int = -1,
    enable_dhcp_bootp: int = -1,
    enable_ftp: int = -1,
    enable_web: int = -1,
    enable_snmp: int = -1,
) -> dict:
    """Configure the M580 CPU's embedded Ethernet: main IP/subnet/gateway
    (+ ip_a/ip_b for the HSBY A/B addresses and ip_d for address D) and the
    Security-screen service flags.

    Service args: -1 = leave unchanged, 0 = disable, 1 = enable. A remote EIO
    drop's CRA requires tftp, eip and dhcp_bootp ENABLED, otherwise the build
    fails with "CRA doesn't work when TFTP, EIP and DHCP_BOOTP settings are
    disabled". Updates every stored copy (application channel config words,
    DTM binary parameter container, DTM dataset XML) via a project-archive
    round-trip, so the project is reloaded and UNSAVED ;  build_project to
    validate, then save_project. For a slave device's gateway-domain warning
    use set_dtm_address(gateway=...) instead.
    """
    services: dict[str, bool] = {}
    for key, val in (
        ("tftp", enable_tftp), ("eipServer", enable_eip),
        ("dhcp_bootp", enable_dhcp_bootp), ("ftp", enable_ftp),
        ("webServer", enable_web), ("snmp", enable_snmp),
    ):
        if val in (0, 1):
            services[key] = bool(val)
    return ctx.ce.configure_cpu_ethernet(
        ip or None, subnet or None, gateway or None, ip_a or None, services,
        ip_b or None, ip_d or None,
    )
