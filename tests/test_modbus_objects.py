"""Modbus numeric addressing, batching and RemoteConnect object reads, against a fake client.

No network is used: ModbusClient gets a fake pymodbus-style client that serves registers
from a dictionary and records every request. Workbooks are synthetic.
"""

import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from schneider_plc_rtu_mcp.api.modbus import read_objects, read_tags
from schneider_plc_rtu_mcp.fieldbus.modbus import ModbusClient, ModbusError, normalise_type, parse_register
from schneider_plc_rtu_mcp.products.remoteconnect.workbook import BulkEditError, read_modbus_objects


class Reply:
    def __init__(self, registers=None, bits=None, error=False):
        self.registers, self.bits, self._error = registers or [], bits or [], error

    def isError(self):
        return self._error


class FakePymodbus:
    """Serves registers[(table, offset)] and records each request as (table, start, count)."""

    def __init__(self, data=None, bad=()):
        self.data, self.bad, self.requests, self.connected = data or {}, set(bad), [], True

    def _serve(self, table, start, count, bits=False):
        self.requests.append((table, start, count))
        if any(address in self.bad for address in ((table, start + i) for i in range(count))):
            return Reply(error=True)
        values = [self.data.get((table, start + i), 0) for i in range(count)]
        if bits:
            return Reply(bits=[bool(v) for v in values] + [False] * (-count % 8))
        return Reply(registers=values)

    def read_coils(self, start, count=1, device_id=1):
        return self._serve("coil", start, count, bits=True)

    def read_discrete_inputs(self, start, count=1, device_id=1):
        return self._serve("discrete", start, count, bits=True)

    def read_input_registers(self, start, count=1, device_id=1):
        return self._serve("input", start, count)

    def read_holding_registers(self, start, count=1, device_id=1):
        return self._serve("holding", start, count)


def client_with(data=None, bad=(), word_order="low_first"):
    client = ModbusClient()
    client._client = FakePymodbus(data, bad)
    client.low_first = word_order == "low_first"
    return client


def real_words(value, low_first=True):
    raw = struct.unpack("<I", struct.pack("<f", value))[0]
    words = [raw & 0xFFFF, raw >> 16]
    return words if low_first else words[::-1]


class AddressParsingTests(unittest.TestCase):
    def test_six_and_five_digit_numbers(self):
        self.assertEqual(parse_register("400001"), ("holding", 0, None, "UINT"))
        self.assertEqual(parse_register("410000:UINT"), ("holding", 9999, None, "UINT"))
        self.assertEqual(parse_register("300005"), ("input", 4, None, "UINT"))
        self.assertEqual(parse_register("100004"), ("discrete", 3, None, "BOOL"))
        self.assertEqual(parse_register("000001"), ("coil", 0, None, "BOOL"))
        self.assertEqual(parse_register("40001"), ("holding", 0, None, "UINT"))
        self.assertEqual(parse_register("400010.3"), ("holding", 9, 3, "UINT"))

    def test_percent_forms_keep_their_defaults(self):
        self.assertEqual(parse_register("%MW70"), ("holding", 70, None, "INT"))
        self.assertEqual(parse_register("%MW70:UDINT"), ("holding", 70, None, "UDINT"))
        self.assertEqual(parse_register("%M3"), ("coil", 3, None, "BOOL"))
        self.assertEqual(parse_register("%MW10.2"), ("holding", 10, 2, "INT"))

    def test_remoteconnect_type_text(self):
        self.assertEqual(normalise_type("UINT <3>"), "UINT")
        self.assertEqual(normalise_type("Discrete <1>"), "BOOL")
        self.assertEqual(normalise_type("Input Register <3>"), "UINT")
        self.assertEqual(normalise_type("", "UINT"), "UINT")
        self.assertEqual(parse_register("400001", "DINT <4>")[3], "DINT")

    def test_bad_addresses(self):
        for bad in ("70", "200001", "400000", "4000001", "abc", "000001:UINT", "100001.2", "400001.16"):
            with self.assertRaises(ModbusError, msg=bad):
                parse_register(bad)
        with self.assertRaises(ModbusError):
            normalise_type("STRING <9>")


class ReadManyTests(unittest.TestCase):
    def test_unsigned_and_signed_16_bit(self):
        client = client_with({("holding", 0): 34701, ("holding", 1): 34701, ("input", 4): 65535})
        values, errors = client.read_many([("u", "400001", "UINT <3>"), ("i", "400002", "INT <2>"),
                                           ("d", "%MW0", ""), ("in", "300005", "")])
        self.assertEqual(errors, {})
        self.assertEqual(values, {"u": 34701, "i": 34701 - 65536, "d": 34701 - 65536, "in": 65535})

    def test_32_bit_word_order(self):
        low = client_with({("holding", 0): 0x5678, ("holding", 1): 0x1234, ("holding", 2): 0xFFFF,
                           ("holding", 3): 0xFFFF}, word_order="low_first")
        values, _ = low.read_many([("a", "400001", "UDINT"), ("b", "400003", "DINT")])
        self.assertEqual(values, {"a": 0x12345678, "b": -1})
        high = client_with({("holding", 0): 0x1234, ("holding", 1): 0x5678}, word_order="high_first")
        self.assertEqual(high.read_many([("a", "400001", "UDINT")])[0], {"a": 0x12345678})
        real = client_with({("input", 0): real_words(12.5)[0], ("input", 1): real_words(12.5)[1]})
        self.assertEqual(real.read_many([("r", "300001", "REAL <8>")])[0], {"r": 12.5})
        real_high = client_with(dict(zip((("input", 0), ("input", 1)), real_words(-3.25, low_first=False))),
                                word_order="high_first")
        self.assertEqual(real_high.read_many([("r", "300001", "REAL")])[0], {"r": -3.25})

    def test_discrete_and_coils_and_bit_of_register(self):
        client = client_with({("discrete", 3): 1, ("coil", 0): 1, ("holding", 9): 0b1000})
        values, _ = client.read_many([("di", "100004", ""), ("co", "000001", ""), ("bit3", "400010.3", ""),
                                      ("bit2", "400010.2", "")])
        self.assertEqual(values, {"di": True, "co": True, "bit3": True, "bit2": False})

    def test_contiguous_registers_share_one_request(self):
        client = client_with({("holding", i): i for i in range(10)})
        specs = [(f"t{i}", f"4{i + 1:05d}", "UINT") for i in range(10)]
        values, errors = client.read_many(specs)
        self.assertEqual(client._client.requests, [("holding", 0, 10)])
        self.assertEqual(values, {f"t{i}": i for i in range(10)})
        self.assertEqual(errors, {})

    def test_gaps_and_different_tables_split(self):
        client = client_with()
        client.read_many([("a", "400001", ""), ("b", "400003", ""), ("c", "300001", ""), ("d", "100001", "")])
        self.assertEqual(sorted(client._client.requests),
                         [("discrete", 0, 1), ("holding", 0, 1), ("holding", 2, 1), ("input", 0, 1)])

    def test_register_limit_of_125(self):
        client = client_with()
        specs = [(f"t{i}", f"4{i + 1:05d}", "UINT") for i in range(126)]
        client.read_many(specs)
        self.assertEqual(client._client.requests, [("holding", 0, 125), ("holding", 125, 1)])
        client = client_with()
        client.read_many(specs[:125])
        self.assertEqual(client._client.requests, [("holding", 0, 125)])

    def test_two_register_value_not_split_across_requests(self):
        client = client_with()
        specs = [(f"t{i}", f"4{i + 1:05d}", "UINT") for i in range(124)] + [("wide", "400125", "UDINT")]
        client.read_many(specs)
        self.assertEqual(client._client.requests, [("holding", 0, 124), ("holding", 124, 2)])

    def test_bit_limit_of_2000(self):
        client = client_with()
        client.read_many([(f"c{i}", f"1{i + 1:05d}", "") for i in range(2001)])
        self.assertEqual(client._client.requests, [("discrete", 0, 2000), ("discrete", 2000, 1)])

    def test_failed_block_retries_each_item(self):
        client = client_with({("holding", 0): 7, ("holding", 2): 9}, bad={("holding", 1)})
        values, errors = client.read_many([("a", "400001", ""), ("b", "400002", ""), ("c", "400003", "")])
        self.assertEqual(values, {"a": 7, "c": 9})
        self.assertEqual(list(errors), ["b"])
        self.assertEqual(client._client.requests[0], ("holding", 0, 3))

    def test_single_failed_request_is_not_repeated(self):
        client = client_with({}, bad={("holding", 5)})
        values, errors = client.read_many([("a", "400006", "")])
        self.assertEqual((values, list(errors)), ({}, ["a"]))
        self.assertEqual(client._client.requests, [("holding", 5, 1)])

    def test_md_and_mf_stay_32_bit_with_a_16_bit_default_type(self):
        client = client_with({("holding", 4): 1, ("holding", 5): 2})
        values, _ = client.read_many([("d", "%MD4", "INT")])
        self.assertEqual(values["d"], (2 << 16) | 1)
        self.assertEqual(client._client.requests, [("holding", 4, 2)])

    def test_real_type_text_with_a_description(self):
        self.assertEqual(normalise_type("REAL (Floating Point) <6>"), "REAL")

    def test_number_beyond_65536_is_rejected(self):
        with self.assertRaises(ModbusError):
            parse_register("499999")

    def test_parse_errors_are_per_item(self):
        client = client_with({("holding", 0): 1})
        values, errors = client.read_many([("ok", "400001", ""), ("bad", "999", ""), ("type", "400002", "STRING <9>")])
        self.assertEqual(values, {"ok": 1})
        self.assertEqual(sorted(errors), ["bad", "type"])

    def test_not_connected(self):
        with self.assertRaisesRegex(ModbusError, "Not connected"):
            ModbusClient().read_many([("a", "400001", "")])

    def test_read_client_never_writes(self):
        client = client_with()
        for name in ("write_register", "write_registers", "write_coil", "write_coils"):
            setattr(client._client, name, lambda *a, **k: self.fail("write attempted"))
        client.read_many([("a", "400001", ""), ("b", "000001", "")])


class ReadTagsTests(unittest.TestCase):
    def test_read_tags_accepts_numeric_and_percent_forms(self):
        client = client_with({("holding", 9999): 34701, ("holding", 70): 5, ("input", 4): 3})
        ctx = SimpleNamespace(mb=client, ce=SimpleNamespace(resolve_addresses=lambda names: {}))
        out = read_tags(ctx, "410000:UINT, %MW70, 300005, Unknown")
        self.assertEqual(out["values"], {"410000:UINT": 34701, "%MW70": 5, "300005": 3})
        self.assertIn("Unknown", out["errors"])
        self.assertEqual(sorted(client._client.requests), [("holding", 70, 1), ("holding", 9999, 1), ("input", 4, 1)])


def write_objects_workbook(path, rows):
    import xlwt

    book = xlwt.Workbook()
    book.add_sheet("(0) Export Settings")
    sheet = book.add_sheet("(2) Objects")
    for col, field in enumerate(("ObjName", "ModbusRegister", "ModbusDataType")):
        sheet.write(0, col, field)
        sheet.write(1, col, field)
    for row, values in enumerate(rows, 2):
        for col, value in enumerate(values):
            sheet.write(row, col, value)
    book.save(str(path))


class ReadObjectsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "objects.xls"
        write_objects_workbook(self.path, [
            ("Tank_Level", 400001, "UINT <3>"), ("Tank_Temp", 400002, "INT <2>"),
            ("Flow_Total", 400003, "UDINT <5>"), ("Pump_Run", 100004, "Discrete <1>"),
            ("Pressure", 300005, "REAL <8>"), ("No_Modbus", "", ""), ("Bad_Type", 400010, "STRING <9>"),
        ])

    def ctx(self, data):
        return SimpleNamespace(mb=client_with(data))

    def test_workbook_rows(self):
        rows = read_modbus_objects(str(self.path))
        self.assertEqual(rows[0], {"name": "Tank_Level", "register": "400001", "type": "UINT <3>"})
        self.assertEqual(rows[5], {"name": "No_Modbus", "register": "", "type": ""})

    def test_coil_numbers_regain_leading_zeros_in_a_six_digit_workbook(self):
        path = Path(self.temp.name) / "coils.xls"
        write_objects_workbook(path, [("Coil", 123, "Discrete <1>"), ("Reg", 400001, "UINT <3>")])
        self.assertEqual(read_modbus_objects(str(path))[0]["register"], "000123")

    def test_missing_sheet_or_columns(self):
        import xlwt

        book = xlwt.Workbook()
        book.add_sheet("Other")
        other = Path(self.temp.name) / "other.xls"
        book.save(str(other))
        with self.assertRaises(BulkEditError):
            read_modbus_objects(str(other))

    def test_read_by_names_with_one_request_for_the_block(self):
        data = {("holding", 0): 34701, ("holding", 1): 0xFFFE, ("holding", 2): 0x0001, ("holding", 3): 0x0002}
        ctx = self.ctx(data)
        out = read_objects(ctx, str(self.path), names=["Tank_Level", "Tank_Temp", "Flow_Total", "Missing"])
        self.assertEqual(out["values"], {"Tank_Level": 34701, "Tank_Temp": -2, "Flow_Total": 0x20001})
        self.assertEqual(out["errors"], {"Missing": "no object with this name in the workbook"})
        self.assertEqual(ctx.mb._client.requests, [("holding", 0, 4)])

    def test_filter_and_all(self):
        data = {("discrete", 3): 1, ("input", 4): real_words(2.5)[0], ("input", 5): real_words(2.5)[1]}
        out = read_objects(self.ctx(data), str(self.path), name_filter="pump")
        self.assertEqual(out["values"], {"Pump_Run": True})
        pressure = read_objects(self.ctx(data), str(self.path), name_filter="PRESS")
        self.assertEqual(pressure["values"], {"Pressure": 2.5})
        everything = read_objects(self.ctx(data), str(self.path))
        self.assertEqual(sorted(everything["errors"]), ["Bad_Type", "No_Modbus"])
        self.assertEqual(len(everything["values"]), 5)
        self.assertEqual(everything["values"]["Pump_Run"], True)

    def test_high_first_word_order(self):
        ctx = SimpleNamespace(mb=client_with({("input", 4): real_words(2.5, False)[0],
                                              ("input", 5): real_words(2.5, False)[1]}, word_order="high_first"))
        self.assertEqual(read_objects(ctx, str(self.path), names=["Pressure"])["values"], {"Pressure": 2.5})

    def test_operation_is_read_only_and_not_classic(self):
        op = read_objects.__semcp_operation__
        self.assertEqual(op.effect.name, "ONLINE_READ")
        self.assertFalse(op.classic)


if __name__ == "__main__":
    unittest.main()
