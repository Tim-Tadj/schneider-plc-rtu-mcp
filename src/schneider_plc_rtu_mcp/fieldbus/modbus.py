"""Real-time read/write of LOCATED variables over Modbus TCP.

The UDE COM API cannot read or write live tag values (it is a project-database
server). A Modicon CPU exposes its %M/%MW memory over its embedded Modbus TCP
server (default port 502), so this module reads/writes located tags directly
while the PLC runs — the same channel SCADA uses.

Scope and gotchas:
  * Only LOCATED tags work — those with a topological address %M / %MW (and the
    %MW-mapped 32-bit types). Unlocated DFB internals (e.g. Pump1.Running) are
    NOT in this address space; mirror them to %MW in the program to watch them.
  * Decoding is driven by the IEC TYPE, not the address letter: a REAL or DINT
    is commonly mapped onto %MW and occupies two consecutive words.
  * 32-bit word order is Schneider-native LOW WORD FIRST by default (the lower
    %MW holds the least-significant 16 bits). Override with word_order if a
    given server differs.
  * Works against the Control Expert SIMULATOR too: it exposes a Modbus TCP
    server on 127.0.0.1:502 (the endpoint a Vijeo Designer I/O scanner reaches),
    as well as a real CPU or any Modbus-TCP endpoint.

Addressing: %M{i} -> coil i; %MW{i} -> holding register i;
%MW{i}.{j} -> bit j of register i; %MD/%MF -> 32-bit at words i, i+1.

Modicon-style numeric addresses are also read: 6 digits (000001 coils, 100001
discrete inputs, 300001 input registers, 400001 holding registers; the
SCADAPack "Modbus Server Address Mode = 6 Digits") or the 5-digit equivalent
(40001). The number is 1-based, so 400001 is holding register offset 0.
32-bit values follow ``word_order``; "low_first" is the SCADAPack setting
"High byte/Low word first (3412)" (the low word sits in the lower register).
"""

from __future__ import annotations

import re
import struct
from typing import Any

# IEC types that occupy two 16-bit registers when mapped to %MW.
_DWORD_TYPES = {"DINT", "UDINT", "DWORD", "REAL", "TIME", "DATE", "TOD", "DT"}
_WORD_TYPES = {"INT", "UINT", "WORD", "INT16"}
_SIGNED = {"INT", "DINT"}
_BOOL_TYPES = {"BOOL", "EBOOL"}
# Names RemoteConnect uses in ModbusDataType ("UINT <3>") mapped to IEC types.
_TYPE_ALIASES = {
    "DISCRETE": "BOOL", "BOOLEAN": "BOOL", "BIT": "BOOL", "FLOAT": "REAL", "SHORT": "INT",
    "USHORT": "UINT", "LONG": "DINT", "ULONG": "UDINT", "INT16": "INT", "UINT16": "UINT",
    "COIL": "BOOL", "INPUT REGISTER": "UINT", "HOLDING REGISTER": "UINT", "DISCRETE INPUT": "BOOL",
    "INT32": "DINT", "UINT32": "UDINT", "FLOAT32": "REAL",
}
_KNOWN_TYPES = _DWORD_TYPES | _WORD_TYPES | _BOOL_TYPES
# Modbus limits per read request.
MAX_REGISTERS = 125
MAX_BITS = 2000
# Table names for Modbus data areas.
COIL, DISCRETE, INPUT, HOLDING = "coil", "discrete", "input", "holding"
_DIGIT_TABLES = {"0": COIL, "1": DISCRETE, "3": INPUT, "4": HOLDING}
_NUMERIC_RE = re.compile(r"^(\d{5,6})(?:\.(\d{1,2}))?$")

_ADDR_RE = re.compile(r"^%(M|MW|MD|MF|MX)(\d+)(?:\.(\d+))?$", re.IGNORECASE)


class ModbusError(RuntimeError):
    """A readable Modbus / addressing error."""


def parse_address(address: str) -> tuple[str, int, int | None]:
    """('%MW70'|'%M3'|'%MW10.2') -> (family, offset, bit). family in
    {'M','MW','MD','MF','MX'}. bit is set only for '%MWi.j'."""
    if not address:
        raise ModbusError("Tag has no topological address — Modbus needs a located %M/%MW tag.")
    m = _ADDR_RE.match(address.strip())
    if not m:
        raise ModbusError(
            f"Address '{address}' is not Modbus-addressable. Only %M / %MW "
            "(and %MD/%MF/%MX, %MWi.j) map to the CPU Modbus server."
        )
    return m.group(1).upper(), int(m.group(2)), (int(m.group(3)) if m.group(3) else None)


def normalise_type(text: str | None, default: str = "") -> str:
    """'UINT <3>' / 'Discrete <1>' / 'REAL (Floating Point) <6>' / 'real' -> an IEC type name ('UINT', 'BOOL', 'REAL')."""
    word = re.sub(r"\([^)]*\)", "", (text or "").split("<", 1)[0]).strip().upper()  # 'REAL (Floating Point) <6>'
    if not word:
        return default
    word = _TYPE_ALIASES.get(word, word)
    if word not in _KNOWN_TYPES:
        raise ModbusError(f"Unsupported Modbus data type '{text}'")
    return word


def parse_register(spec: str, default_type: str | None = None) -> tuple[str, int, int | None, str]:
    """Parse a read target into (table, offset, bit, type).

    Accepts '%MW70', '%M3', '%MW10.2' (types default as before: INT, BOOL for %M)
    and Modicon numbers: '400001', '40001', '410000:UINT', '300005', '100004',
    '400001.3' (bit). A trailing ':TYPE' (or a RemoteConnect 'UINT <3>') sets the
    type; digit addresses default to BOOL for coils/discrete inputs and UINT for
    registers, so 16-bit values are never negative unless INT is asked for.
    """
    text = (spec or "").strip()
    address, _, typ = text.partition(":")
    address = address.strip()
    typ = typ.strip() or (default_type or "")
    if address.startswith("%"):
        family, offset, bit = parse_address(address)
        default = {"M": "BOOL", "MX": "BOOL", "MD": "DINT", "MF": "REAL"}.get(family, "INT")
        want = normalise_type(typ, default)
        if family in ("MD", "MF") and want in _WORD_TYPES:
            want = default  # %MD/%MF are 32-bit whatever 16-bit default type the caller passed
        return (COIL if family in ("M", "MX") else HOLDING), offset, bit, want
    match = _NUMERIC_RE.match(address)
    if not match:
        raise ModbusError(
            f"Address '{spec}' is not a Modbus address: use %MW70, %M3, or a 5/6-digit "
            "Modicon number such as 400001 (holding), 300001 (input), 100001 (discrete), 000001 (coil)."
        )
    digits, bit = match.group(1), (int(match.group(2)) if match.group(2) else None)
    table = _DIGIT_TABLES.get(digits[0])
    if table is None:
        raise ModbusError(f"Address '{spec}' starts with an unsupported table digit '{digits[0]}' (use 0, 1, 3 or 4)")
    number = int(digits[1:])
    if number < 1:
        raise ModbusError(f"Address '{spec}' is below the first register (numbering starts at 1)")
    if number > 65536:
        raise ModbusError(f"Address '{spec}' is beyond the Modbus limit of 65536 per table")
    is_bit_table = table in (COIL, DISCRETE)
    want = normalise_type(typ, "BOOL" if is_bit_table else "UINT")
    if is_bit_table and want != "BOOL":
        raise ModbusError(f"Address '{spec}' is a bit table; type {want} needs a register address")
    if bit is not None and (is_bit_table or bit > 15):
        raise ModbusError(f"Address '{spec}': a bit index applies only to registers (0 to 15)")
    return table, number - 1, bit, want


def _reg_count(iec_type: str, family: str) -> int:
    t = (iec_type or "").upper()
    if family in ("MD", "MF") or t in _DWORD_TYPES:
        return 2
    return 1


def _decode(regs: list[int], iec_type: str, family: str, low_first: bool):
    t = (iec_type or "WORD").upper()
    if len(regs) == 1:
        v = regs[0] & 0xFFFF
        if t in _SIGNED and v >= 0x8000:
            v -= 0x10000
        return v
    lo, hi = (regs[0], regs[1]) if low_first else (regs[1], regs[0])
    raw = (hi << 16) | (lo & 0xFFFF)
    if t == "REAL":
        return struct.unpack("<f", struct.pack("<I", raw & 0xFFFFFFFF))[0]
    if t == "DINT" and raw >= 0x80000000:
        return raw - 0x100000000
    return raw  # UDINT / DWORD / TIME(ms)


def _encode(value: Any, iec_type: str, family: str, low_first: bool) -> list[int]:
    t = (iec_type or "WORD").upper()
    if _reg_count(t, family) == 1:
        iv = int(round(float(value))) if not isinstance(value, bool) else int(value)
        return [iv & 0xFFFF]
    if t == "REAL":
        raw = struct.unpack("<I", struct.pack("<f", float(value)))[0]
    else:
        raw = int(round(float(value))) & 0xFFFFFFFF
    lo, hi = raw & 0xFFFF, (raw >> 16) & 0xFFFF
    return [lo, hi] if low_first else [hi, lo]


def _merge(items: list, limit: int) -> list[list]:
    """Group items of one table into blocks of touching or overlapping ranges
    spanning at most ``limit`` units."""
    blocks: list[list] = []
    end = 0
    for item in sorted(items, key=lambda p: (p[2], p[3])):
        stop = item[2] + item[3]
        if blocks and item[2] <= end and max(end, stop) - blocks[-1][0][2] <= limit:
            blocks[-1].append(item)
            end = max(end, stop)
        else:
            blocks.append([item])
            end = stop
    return blocks


class ModbusClient:
    """Holds one Modbus TCP connection plus decode settings."""

    def __init__(self) -> None:
        self._client: Any = None
        self.host: str | None = None
        self.port: int = 502
        self.unit: int = 1
        self.low_first: bool = True

    # ------------------------------------------------------------- lifecycle

    def connect(self, host: str, port: int, unit: int, word_order: str) -> dict:
        from pymodbus.client import ModbusTcpClient

        self.disconnect()
        self.host, self.port, self.unit = host, int(port), int(unit)
        self.low_first = (word_order or "low_first").lower() not in ("high_first", "big", "high")
        self._client = ModbusTcpClient(host, port=int(port), timeout=3)
        if not self._client.connect():
            self._client = None
            raise ModbusError(
                f"Could not open Modbus TCP connection to {host}:{port}. Check the IP, that "
                "the CPU's Modbus server is enabled, and that nothing blocks port 502. "
                "(The Control Expert simulator usually has no Modbus server.)"
            )
        return self.status()

    def disconnect(self) -> dict:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        return {"connected": False}

    def status(self) -> dict:
        return {
            "connected": self._client is not None and bool(self._client.connected),
            "host": self.host,
            "port": self.port,
            "unit": self.unit,
            "word_order": "low_first" if self.low_first else "high_first",
        }

    def _ensure(self):
        if self._client is None:
            raise ModbusError("Not connected. Call modbus_connect first.")
        return self._client

    # ------------------------------------------------------------ read/write

    def read_one(self, address: str, iec_type: str) -> Any:
        client = self._ensure()
        family, offset, bit = parse_address(address)
        if family in ("M", "MX") or (iec_type or "").upper() in _BOOL_TYPES and bit is None and family == "M":
            rr = client.read_coils(offset, count=1, device_id=self.unit)
            if rr.isError():
                raise ModbusError(f"Read coil {address} failed: {rr}")
            return bool(rr.bits[0])
        count = _reg_count(iec_type, family)
        rr = client.read_holding_registers(offset, count=count, device_id=self.unit)
        if rr.isError():
            raise ModbusError(f"Read register {address} failed: {rr}")
        if bit is not None:
            return bool((rr.registers[0] >> bit) & 1)
        return _decode(list(rr.registers), iec_type, family, self.low_first)

    def _read_block(self, table: str, start: int, count: int) -> list:
        """One Modbus request; returns bools (bit tables) or register words."""
        client = self._ensure()
        reader = {COIL: client.read_coils, DISCRETE: client.read_discrete_inputs,
                  INPUT: client.read_input_registers, HOLDING: client.read_holding_registers}[table]
        rr = reader(start, count=count, device_id=self.unit)
        if rr.isError():
            raise ModbusError(f"Read {table} {start}+{count} failed: {rr}")
        if table in (COIL, DISCRETE):
            return [bool(b) for b in rr.bits[:count]]
        return list(rr.registers)

    def read_many(self, specs: list[tuple[str, str, str | None]]) -> tuple[dict, dict]:
        """Read many (label, address, type) targets, merging contiguous ranges.

        Targets in the same table whose ranges touch or overlap share one request,
        capped at 125 registers or 2000 bits. If a merged request fails, each
        target in it is retried alone so one bad address only fails itself.
        Returns (values, errors) keyed by label. Read-only.
        """
        self._ensure()
        values: dict = {}
        errors: dict = {}
        plan = []  # (label, table, offset, count, bit, type)
        for label, address, typ in specs:
            try:
                table, offset, bit, want = parse_register(address, typ)
                if table in (COIL, DISCRETE):
                    count = 1
                else:
                    count = 1 if bit is not None else _reg_count(want, "MW")
                plan.append((label, table, offset, count, bit, want))
            except ModbusError as exc:
                errors[label] = str(exc)
        for table in (COIL, DISCRETE, INPUT, HOLDING):
            limit = MAX_BITS if table in (COIL, DISCRETE) else MAX_REGISTERS
            for block in _merge([p for p in plan if p[1] == table], limit):
                start = min(p[2] for p in block)
                end = max(p[2] + p[3] for p in block)
                try:
                    data = self._read_block(table, start, end - start)
                except ModbusError as exc:
                    if len(block) == 1:  # already read alone: do not repeat the request
                        errors[block[0][0]] = str(exc)
                    else:
                        self._read_items(table, block, values, errors)
                    continue
                for item in block:
                    self._store(item, data[item[2] - start:item[2] - start + item[3]], values)
        return values, errors

    def _read_items(self, table: str, items: list, values: dict, errors: dict) -> None:
        for item in items:
            try:
                self._store(item, self._read_block(table, item[2], item[3]), values)
            except ModbusError as exc:
                errors[item[0]] = str(exc)

    def _store(self, item: tuple, data: list, values: dict) -> None:
        label, table, _, _, bit, want = item
        if table in (COIL, DISCRETE):
            values[label] = bool(data[0])
        elif bit is not None:
            values[label] = bool((data[0] >> bit) & 1)
        elif want in _BOOL_TYPES:
            values[label] = bool(data[0])
        else:
            values[label] = _decode(data, want, "MW", self.low_first)

    def write_one(self, address: str, iec_type: str, value: Any) -> None:
        client = self._ensure()
        family, offset, bit = parse_address(address)
        if family in ("M", "MX") and bit is None and (iec_type or "BOOL").upper() in _BOOL_TYPES | {""}:
            rsp = client.write_coil(offset, bool(value), device_id=self.unit)
            if rsp.isError():
                raise ModbusError(f"Write coil {address} failed: {rsp}")
            return
        if bit is not None:  # read-modify-write a single bit of a word
            rr = client.read_holding_registers(offset, count=1, device_id=self.unit)
            if rr.isError():
                raise ModbusError(f"Read-before-write {address} failed: {rr}")
            word = rr.registers[0]
            word = (word | (1 << bit)) if bool(value) else (word & ~(1 << bit))
            rsp = client.write_register(offset, word & 0xFFFF, device_id=self.unit)
            if rsp.isError():
                raise ModbusError(f"Write bit {address} failed: {rsp}")
            return
        regs = _encode(value, iec_type, family, self.low_first)
        if len(regs) == 1:
            rsp = client.write_register(offset, regs[0], device_id=self.unit)
        else:
            rsp = client.write_registers(offset, regs, device_id=self.unit)
        if rsp.isError():
            raise ModbusError(f"Write register {address} failed: {rsp}")
