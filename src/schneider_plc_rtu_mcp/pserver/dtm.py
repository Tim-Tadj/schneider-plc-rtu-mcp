"""DTM topology, datasets and master DTM dataset access."""

from __future__ import annotations

import os
import re
from typing import Any

from . import constants as C
from .comutil import MAX_INLINE_BYTES, _read_text_file
from .errors import CEError, _format_com_error


class DtmMixin:
    """DTM topology and dataset operations."""

    def _dtm_root(self, write: bool = True):
        proj3 = self._qi(self._project(write=write), "IProject3")
        return self._qi(self._wrap(self._get_prop(proj3, "DTMRoot")), "IPServerDtmRoot")

    def _iter_dtm_coll(self, coll):
        try:
            yield from self._iter_qi(coll, "IPServerDtm")
        except Exception:
            return

    def _dtm_info(self, dtm, depth: int = 0) -> dict:
        info: dict[str, Any] = {}
        for key, attr in (("name", "AliasName"), ("dtm_id", "DtmId"), ("type", "DtmType"),
                          ("address", "SlaveBusAddress")):
            try:
                val = getattr(dtm, attr)
                if callable(val):
                    val = val()
                if val not in (None, ""):
                    info[key] = val
            except Exception:
                pass
        if depth < 4:
            children = []
            try:
                sub = self._qi(self._wrap(self._get_prop(dtm, "SubLstDtms")), "IPServerDtms")
                for child in self._iter_dtm_coll(sub):
                    children.append(self._dtm_info(child, depth + 1))
            except Exception:
                pass
            if children:
                info["children"] = children
        return info

    def list_dtms(self) -> dict:
        return self._run(self._do_list_dtms)

    def _do_list_dtms(self) -> dict:
        root = self._dtm_root(write=False)
        coll = self._qi(self._wrap(root.Dtms()), "IPServerDtms")
        out = [self._dtm_info(d) for d in self._iter_dtm_coll(coll)]
        return {"dtms": out}

    def _find_dtm(self, name: str, write: bool = True):
        import pythoncom

        root = self._dtm_root(write=write)
        try:
            found = self._invoke_out(root, "GetDtmFromName", (name,), (pythoncom.VT_DISPATCH,))
            if found is not None:
                return self._qi(found, "IPServerDtm")
        except Exception:
            pass

        def walk(coll):
            for dtm in self._iter_dtm_coll(coll):
                try:
                    alias = dtm.AliasName() if callable(dtm.AliasName) else dtm.AliasName
                except Exception:
                    alias = None
                if alias and str(alias).lower() == name.lower():
                    return dtm
                try:
                    sub = self._qi(self._wrap(self._get_prop(dtm, "SubLstDtms")), "IPServerDtms")
                    hit = walk(sub)
                    if hit is not None:
                        return hit
                except Exception:
                    continue
            return None

        coll = self._qi(self._wrap(root.Dtms()), "IPServerDtms")
        hit = walk(coll)
        if hit is None:
            raise CEError(f"DTM '{name}' not found (see list_dtms).")
        return hit

    def add_dtm(
        self,
        device_type_name: str,
        dtm_name: str,
        parent_dtm: str | None,
        protocol_id: str | None,
        prog_id: str | None,
        version: str | None,
    ) -> dict:
        return self._run(
            self._do_add_dtm, device_type_name, dtm_name, parent_dtm, protocol_id, prog_id, version
        )

    def _do_add_dtm(self, device_type_name, dtm_name, parent_dtm, protocol_id, prog_id, version) -> dict:
        import pythoncom

        root = self._dtm_root()
        try:
            if parent_dtm:
                parent = self._find_dtm(parent_dtm)
                sub = self._qi(self._wrap(self._get_prop(parent, "SubLstDtms")), "IPServerDtms")
                # The protocol id is the FDT protocolSpecificName ('Modbus' for
                # the generic Modbus TCP DTM). When not given, try common ones.
                protocols = [protocol_id] if protocol_id else ["Modbus", "EtherNet/IP", "EtherNetIP"]
                last_err: str | None = None
                for proto in protocols:
                    try:
                        new = self._invoke_out(
                            sub, "Add",
                            (proto, device_type_name, prog_id or "",
                             version or "", dtm_name, False),
                            (pythoncom.VT_DISPATCH,),
                        )
                        dtm = self._qi(new, "IPServerDtm")
                        return {"added": self._dtm_info(dtm), "parent": parent_dtm,
                                "protocol_id": proto}
                    except Exception as exc:  # noqa: BLE001
                        last_err = _format_com_error(exc)
                        del exc
                raise CEError(last_err or "Add failed")
            dtm_id = self._invoke_out(
                root, "AddCommunicationDtm",
                (device_type_name, prog_id or "", version or "", dtm_name, False),
                (pythoncom.VT_BSTR,),
            )
            return {"added": dtm_name, "dtm_id": dtm_id}
        except CEError:
            raise
        except Exception as exc:
            msg = _format_com_error(exc)
            del exc
            raise CEError(
                f"add_dtm failed for device type '{device_type_name}': {msg}. The device "
                "type name must exactly match an entry of the Control Expert DTM hardware "
                "catalog (e.g. 'Modbus Device', 'BMEP58_ECPU_EXT', 'Generic Device'). For "
                "slave devices pass parent_dtm (the master/communication DTM) and, if "
                "needed, protocol_id (e.g. 'ModbusTCP')."
            ) from None

    def delete_dtm(self, name: str) -> dict:
        return self._run(self._do_delete_dtm, name)

    def _do_delete_dtm(self, name: str) -> dict:
        dtm = self._find_dtm(name)
        self._get_prop(dtm, "Delete")
        return {"deleted": name}

    def set_dtm_address(
        self, name: str, address: str,
        gateway: str | None = None, subnet: str | None = None,
    ) -> dict:
        return self._run(self._do_set_dtm_address, name, address, gateway, subnet)

    def _do_set_dtm_address(self, name, address, gateway=None, subnet=None) -> dict:
        out: dict[str, Any] = {"dtm": name}
        address_via_dataset = False
        if address:
            dtm = self._find_dtm(name)
            try:
                self._put_property(dtm, "SlaveBusAddress", address)
                out["address"] = address
            except Exception as exc:
                # Some device DTMs (e.g. STB NIP2x1x islands) reject the FDT
                # SlaveBusAddress property — fall back to patching the address
                # in the master dataset / device list (same path as gateway).
                del exc
                address_via_dataset = True
        if not (gateway or subnet or address_via_dataset):
            return out
        out.update(self._do_set_slave_gateway(
            name, gateway, subnet, address if address_via_dataset else None))
        if address_via_dataset:
            out["address"] = address
            out["address_via_dataset"] = True
        return out

    def _do_set_slave_gateway(self, name, gateway, subnet, address=None) -> dict:
        """Slave gateway/subnet have no FDT property surface; the build's
        'IP Address and Gateway address are not in the same domain' check reads
        the application's Ethernet device list (unitpro.xef), so patch every
        stored copy via a ZEF round-trip (device list, master dataset Topology,
        CPU channel paramKPW device table)."""
        _mname, master_id = self._find_dtm_master()
        ds = self._do_get_master_dataset(None)
        dataset = ds.get("xml") or _read_text_file(ds["file"])
        blk = re.search(
            rf'<SlaveDevice deviceTag="{re.escape(name)}".*?</SlaveDevice>',
            dataset, re.S)
        if not blk:
            raise CEError(
                f"Slave device '{name}' not found in the master DTM dataset Topology.")
        old_gw = re.search(r'slaveDeviceGatewayID="([^"]*)"', blk.group(0)).group(1)
        old_mask = re.search(r'slaveDeviceSubnetID="([^"]*)"', blk.group(0)).group(1)
        old_addr_m = re.search(r'slaveDeviceAddressID="([^"]*)"', blk.group(0))
        old_addr = old_addr_m.group(1) if old_addr_m else None
        new_gw = gateway or old_gw
        new_mask = subnet or old_mask
        new_addr = address or old_addr

        def patch_master_bin(data: bytes) -> bytes:
            text, marker = self._u16_decode(data)

            def fix(m):
                seg = m.group(0)
                seg = re.sub(r'(slaveDeviceGatewayID=")[^"]*(")',
                             rf"\g<1>{new_gw}\g<2>", seg)
                seg = re.sub(r'(slaveDeviceSubnetID=")[^"]*(")',
                             rf"\g<1>{new_mask}\g<2>", seg)
                if address:
                    seg = re.sub(r'(slaveDeviceAddressID=")[^"]*(")',
                                 rf"\g<1>{new_addr}\g<2>", seg)
                    # EtherNet/IP CIP node identifier also carries the IP
                    seg = re.sub(r'(<ExtendedIdentifier extendedIdentifier=")[^"]*(")',
                                 rf"\g<1>{new_addr}\g<2>", seg)
                return seg
            text = re.sub(
                rf'<SlaveDevice deviceTag="{re.escape(name)}".*?</SlaveDevice>',
                fix, text, flags=re.S)
            return self._u16_encode(text, marker)

        def patch_xef(data: bytes) -> bytes:
            text = data.decode("utf-8")
            m = re.search(rf'<\w+ [^>]*name="{re.escape(name)}"[^>]*\bgateway="[^>]*>',
                          text)
            if m:
                seg = m.group(0)
                seg = re.sub(r'(\bgateway=")[^"]*(")', rf"\g<1>{new_gw}\g<2>", seg)
                seg = re.sub(r'(\bsubnetMask=")[^"]*(")', rf"\g<1>{new_mask}\g<2>", seg)
                if address:
                    seg = re.sub(r'(\bipAddress=")[^"]*(")', rf"\g<1>{new_addr}\g<2>", seg)
                text = text[: m.start()] + seg + text[m.end():]
            # CPU channel device table: gateway+mask byte pair (little-endian)
            km = re.search(
                r'(<channelATS ASFCatKey="RIODIOBML2"[^>]*>.*?<paramKPW>)'
                r"(.*?)(</paramKPW>)", text, re.S)
            if km:
                vals = [int(v) for v in re.findall(r'hexaValue="(\d+)"', km.group(2))]
                old_seq = self._ip_le_bytes(old_gw) + self._ip_le_bytes(old_mask)
                new_seq = self._ip_le_bytes(new_gw) + self._ip_le_bytes(new_mask)
                for i in range(374, len(vals) - 7):
                    if vals[i: i + 8] == old_seq:
                        vals[i: i + 8] = new_seq
                body = "".join(f'<hexaValue hexaValue="{v}"></hexaValue>' for v in vals)
                text = text[: km.start()] + km.group(1) + body + km.group(3) + text[km.end():]
            return text.encode("utf-8")

        result = self._do_zef_patch({
            "unitpro.xef": patch_xef,
            f"DTM/BinaryFile/{master_id}.bin": patch_master_bin,
        })
        out = {"gateway": new_gw, "subnet": new_mask, **result,
               "note": "Project reloaded from the patched archive and UNSAVED — "
                       "run build_project to validate, then save_project."}
        if address:
            out["address"] = new_addr
        return out

    def get_dtm_control_parameters(self, name: str) -> dict:
        return self._run(self._do_get_dtm_control, name)

    def _do_get_dtm_control(self, name: str) -> dict:
        import pythoncom

        dtm = self._find_dtm(name, write=False)
        xml, app_ok = self._invoke_out(
            dtm, "GetControlParameter", (), (pythoncom.VT_BSTR, pythoncom.VT_BOOL)
        )
        return {"dtm": name, "xml": xml, "application_ok": bool(app_ok)}

    def set_dtm_control_parameters(self, name: str, xml: str, build: bool) -> dict:
        return self._run(self._do_set_dtm_control, name, xml, build)

    def _do_set_dtm_control(self, name: str, xml: str, build: bool) -> dict:
        import pythoncom

        dtm = self._find_dtm(name)
        app_ok = self._invoke_out(dtm, "SetControlParameter", (xml,), (pythoncom.VT_BOOL,))
        out: dict[str, Any] = {"dtm": name, "set": True, "application_ok": bool(app_ok)}
        if build:
            # Establish the DTM<->PLC link before building control information
            try:
                self._get_prop(dtm, "UpdateDtmPlcLink", False)
                out["plc_link_updated"] = True
            except Exception as exc:
                out["link_error"] = _format_com_error(exc)
                del exc
            try:
                built_ok = self._invoke_out(
                    dtm, "BuildControlInformation", (), (pythoncom.VT_BOOL,)
                )
                out["control_information_built"] = bool(built_ok)
            except Exception as exc:
                out["build_error"] = _format_com_error(exc)
                del exc
        return out

    def get_dtm_dataset(self, name: str) -> dict:
        return self._run(self._do_get_dtm_dataset, name)

    def _do_get_dtm_dataset(self, name: str) -> dict:
        import pythoncom

        dtm = self._find_dtm(name, write=False)
        data = self._invoke_out(dtm, "ExportConfiguration", (), (pythoncom.VT_VARIANT,))
        raw = bytes(bytearray(data)) if not isinstance(data, (bytes, bytearray)) else bytes(data)
        text = None
        # ExportConfiguration returns a binary-framed FDT dataset container, NOT a
        # clean XML document: a small length/GUID/type header wraps UTF-16LE XML,
        # so ~half the bytes are NUL. Decoding the whole buffer as UTF-8 *succeeds*
        # but yields NUL-interleaved garbage; pick UTF-16 by NUL ratio instead (a
        # bare raw[1]==0 test misses headers like b"\\\r\x00\x00..." on IO racks).
        nul_ratio = (raw.count(0) / len(raw)) if raw else 0.0
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = raw.decode("utf-16", errors="replace")
        elif nul_ratio > 0.2 and len(raw) % 2 == 0:
            text = raw.decode("utf-16-le", errors="replace")
        else:
            for enc in ("utf-8-sig", "utf-8", "latin-1"):
                try:
                    text = raw.decode(enc)
                    break
                except (UnicodeDecodeError, UnicodeError):
                    continue
        lt = text.find("<") if text else -1
        if lt < 0:
            path = self._temp_path(f"_{name}_dataset.bin")
            with open(path, "wb") as f:
                f.write(raw)
            return {"dtm": name, "binary": True, "file": path, "size": len(raw)}
        # Strip the binary framing before the first '<'. The result is the
        # embedded XML, readable for inspection but NOT byte-faithful, so it is
        # not safely round-trippable through set_dtm_dataset.
        xml_text = text[lt:]
        framed = lt > 0 or "\x00" in xml_text
        result: dict[str, Any] = {"dtm": name}
        if framed:
            result["note"] = (
                "This DTM dataset is a binary-framed FDT container; the returned "
                "'xml' has the framing stripped for reading and is NOT byte-faithful "
                "— do not round-trip it through set_dtm_dataset. For M580 Modbus scan "
                "lines use get_master_dtm_dataset / set_master_dtm_dataset instead."
            )
        if len(xml_text.encode("utf-8", errors="ignore")) > MAX_INLINE_BYTES:
            path = self._temp_path(f"_{name}_dataset.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(xml_text)
            result["too_large_inline"] = True
            result["file"] = path
            return result
        result["xml"] = xml_text
        return result

    def set_dtm_dataset(self, name: str, xml: str) -> dict:
        return self._run(self._do_set_dtm_dataset, name, xml)

    def _do_set_dtm_dataset(self, name: str, xml: str) -> dict:
        import pythoncom
        from win32com.client import VARIANT

        dtm = self._find_dtm(name)
        payload = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_UI1, xml.encode("utf-8"))
        self._get_prop(dtm, "ImportConfiguration", payload)
        return {"dtm": name, "imported": True}

    # ------------------------------------------- master DTM dataset via ZEF

    def _zef_locate_dataset(self, zef_path: str, dtm_label: str | None):
        """Find the dataset bin of a DTM node inside a .zef archive.

        Returns (bin_name, text, encoding). The CPU/communication DTM dataset
        is where M580 Modbus scan lines live (<SlaveDevices> /
        <ManagedModbusRequestList>), per the 'M580 DTMs XML Dataset' spec.
        """
        import zipfile

        with zipfile.ZipFile(zef_path) as z:
            names = z.namelist()
            topo_name = next((n for n in names if n.endswith("FDTDTMTopology.xml")), None)
            if topo_name is None:
                raise CEError("The project has no DTM topology (no DTMs in this project).")
            topo_raw = z.read(topo_name)
            topo = topo_raw.decode("utf-16" if topo_raw[:1] == b"<" and topo_raw[1:2] == b"\x00" else "utf-8",
                                   errors="replace")
            nodes = re.findall(r'<DTMNode\s+identifier="([0-9a-fA-F-]+)"\s+label="([^"]+)"', topo)
            if not nodes:
                raise CEError("No DTMNode entries found in FDTDTMTopology.xml.")
            guid = None
            if dtm_label:
                for g, label in nodes:
                    if label.lower() == dtm_label.lower():
                        guid = g
                        break
                if guid is None:
                    raise CEError(
                        f"DTM '{dtm_label}' not found in topology. Available: "
                        + ", ".join(label for _, label in nodes)
                    )
            else:
                guid = nodes[0][0]  # top-level node = master/communication DTM
            bin_name = next(
                (n for n in names if n.endswith(f"BinaryFile/{guid}.bin")), None
            )
            if bin_name is None:
                raise CEError(f"Dataset file for DTM id {guid} not found in the archive.")
            raw = z.read(bin_name)
            if raw[1:2] == b"\x00":
                return bin_name, raw.decode("utf-16-le"), "utf-16-le"
            return bin_name, raw.decode("utf-8", errors="replace"), "utf-8"

    def get_master_dtm_dataset(self, dtm_label: str | None) -> dict:
        return self._run(self._do_get_master_dataset, dtm_label)

    def _do_get_master_dataset(self, dtm_label: str | None) -> dict:
        zef = self._temp_path(".zef")
        proj = self._project(write=False)
        try:
            proj.Export(zef, C.EXPORT_PROJECT_FULL)
            bin_name, text, _enc = self._zef_locate_dataset(zef, dtm_label)
        finally:
            try:
                os.remove(zef)
            except OSError:
                pass
        if len(text.encode("utf-8", errors="ignore")) > MAX_INLINE_BYTES:
            path = self._temp_path("_master_dataset.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return {"dataset_entry": bin_name, "too_large_inline": True, "file": path}
        return {"dataset_entry": bin_name, "xml": text}

    def set_master_dtm_dataset(self, xml: str, dtm_label: str | None) -> dict:
        return self._run(self._do_set_master_dataset, xml, dtm_label)

    def _do_set_master_dataset(self, xml: str, dtm_label: str | None) -> dict:
        import zipfile

        proj = self._project(write=True)
        orig_path = self._project_path  # restore on success/rollback
        zef = self._temp_path(".zef")
        new_zef = self._temp_path("_mod.zef")
        proj.Export(zef, C.EXPORT_PROJECT_FULL)
        del proj
        try:
            bin_name, _old, enc = self._zef_locate_dataset(zef, dtm_label)
            with zipfile.ZipFile(zef) as src, zipfile.ZipFile(
                new_zef, "w", zipfile.ZIP_DEFLATED
            ) as dst:
                for item in src.infolist():
                    data = src.read(item.filename)
                    if item.filename == bin_name:
                        data = xml.encode(enc)
                    dst.writestr(item, data)
            # Reload from the modified archive; roll back to the untouched export
            # if the dataset is rejected, so the caller keeps an open project.
            self._reimport_zef(
                new_zef, zef, orig_path,
                "set_master_dtm_dataset failed: the modified DTM dataset was "
                "rejected ({error}). Return the ENTIRE dataset byte-faithfully and "
                "change ONLY the <ManagedModbusRequestList> contents — trimming or "
                "reordering other sections is rejected. The original project has "
                "been restored (unsaved).",
            )
            self._project_path = orig_path
            self._needs_saveas = orig_path is not None
            return {
                "dataset_entry": bin_name,
                "reloaded": True,
                "note": (
                    "Project was reloaded from the modified ZEF and is unsaved — "
                    "run build_project to validate the scan lines, then save_project."
                ),
            }
        finally:
            for p in (zef, new_zef):
                if p not in self._recovery_archives:
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def _find_dtm_master(self) -> tuple[str, str]:
        root = self._dtm_root()
        coll = self._qi(self._wrap(root.Dtms()), "IPServerDtms")
        for dtm in self._iter_dtm_coll(coll):
            alias = dtm.AliasName() if callable(dtm.AliasName) else dtm.AliasName
            dtm_id = dtm.DtmId() if callable(dtm.DtmId) else dtm.DtmId
            return str(alias), str(dtm_id)
        raise CEError("No DTM found in the project (no M580 CPU DTM topology).")
