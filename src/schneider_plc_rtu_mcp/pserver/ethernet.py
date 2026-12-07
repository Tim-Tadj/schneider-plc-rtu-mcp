"""M580 CPU embedded Ethernet and security configuration."""

from __future__ import annotations

import re

from .errors import CEError


class EthernetMixin:
    """CPU Ethernet configuration through a project archive round-trip."""

    # The M580 CPU embedded-Ethernet security services are a 16-bit mask. The
    # same word lives in three places that must stay in sync:
    #   - unitpro.xef <channelATS ASFCatKey="RIODIOBML2"> paramKPW[372:374]
    #     (the Unity-side channel config words — THE copy the build checks)
    #   - <master>_PrmCfg.bin BFPX container, ST_SECURITY section offset +8
    #   - the SecuritySettings XML attributes in the master DTM dataset
    SEC_BITS = {
        "achillessLevel2": 0, "firmwareUpgrade": 1, "ftp": 2,
        "port502Server": 3, "accessToCPUVia502": 4, "eipServer": 5,
        "tftp": 6, "accessControlList": 7, "snmp": 8, "ntpServer": 9,
        "webServer": 10, "dhcp_bootp": 13,
    }
    KPW_SEC_OFFSET = 372
    # little-endian IPv4 fields in the CPU channel paramKPW
    KPW_IP_OFFSETS = {
        "ip_a": 26, "ip_b": 30, "mask_ab": 34, "gateway": 38, "ip": 42,
        "ip_d": 46, "mask_cd": 50,
    }
    BFPX_PAYLOAD_BASE = 468  # payload origin inside *_PrmCfg.bin

    @staticmethod
    def _u16_decode(data: bytes) -> tuple[str, str]:
        """Decode dataset UTF-16 bytes, remembering whether a BOM was present."""
        if data[:2] == b"\xff\xfe":
            return data[2:].decode("utf-16-le"), "bom"
        return data.decode("utf-16-le"), "nobom"

    @staticmethod
    def _u16_encode(text: str, marker: str) -> bytes:
        raw = text.encode("utf-16-le")
        return (b"\xff\xfe" + raw) if marker == "bom" else raw

    @staticmethod
    def _ip_le_bytes(ip: str) -> list[int]:
        """paramKPW stores IPv4 addresses least-significant octet first
        (192.0.2.1 -> [1, 2, 0, 192])."""
        parts = [int(p) for p in ip.split(".")]
        if len(parts) != 4 or any(not 0 <= p <= 255 for p in parts):
            raise CEError(f"'{ip}' is not a valid IPv4 address.")
        return parts[::-1]

    @staticmethod
    def _bfpx_section(data: bytes, section: str) -> tuple[int, int]:
        """Locate a section payload in a BFPX *_PrmCfg.bin: returns (abs_offset,
        length). TOC entries are 28 bytes from 0x38: idx u8, name[21], flag u8,
        off u16le, len u16le, type u8."""
        import struct

        pos = 0x38
        while pos + 28 <= len(data):
            name = data[pos + 1: pos + 22].split(b"\x00")[0].decode("latin-1")
            if not name.startswith("ST_"):
                break
            off, ln = struct.unpack_from("<HH", data, pos + 23)
            if name == section:
                return EthernetMixin.BFPX_PAYLOAD_BASE + off, ln
            pos += 28
        raise CEError(f"{section} section not found in the DTM PrmCfg container.")

    def configure_cpu_ethernet(
        self,
        ip: str | None,
        subnet: str | None,
        gateway: str | None,
        ip_a: str | None,
        services: dict[str, bool],
        ip_b: str | None = None,
        ip_d: str | None = None,
    ) -> dict:
        return self._run(self._do_configure_cpu_eth, ip, subnet, gateway, ip_a,
                         services, ip_b, ip_d)

    def _do_configure_cpu_eth(self, ip, subnet, gateway, ip_a, services,
                              ip_b=None, ip_d=None) -> dict:
        """Apply CPU Ethernet/security changes to every copy Unity keeps:
        the application's channel config words (paramKPW) inside unitpro.xef
        (what the build actually validates), the DTM's binary PrmCfg
        ST_SECURITY mask, and the master DTM dataset XML — via a full ZEF
        round-trip. SetControlParameter/UpdateDtmPlcLink cannot do this
        headlessly ('DTM not linked with PLC control' even on GUI-built
        projects), hence the archive surgery."""
        import struct

        _master_name, master_id = self._find_dtm_master()
        changes: list[str] = []
        if services:
            unknown = [k for k in services if k not in self.SEC_BITS]
            if unknown:
                raise CEError(f"Unknown security services: {unknown}. "
                              f"Valid: {sorted(self.SEC_BITS)}")
        if not (ip or subnet or gateway or ip_a or ip_b or ip_d or services):
            return {"changed": [], "note": "nothing to change"}

        def set_attrs_in(segment_re: str, attrs: dict, t: str) -> str:
            m = re.search(segment_re, t, re.S)
            if not m:
                return t
            seg = m.group(0)
            for key, value in attrs.items():
                seg = re.sub(rf'(\b{key}=")[^"]*(")', rf"\g<1>{value}\g<2>", seg)
            return t[: m.start()] + seg + t[m.end():]

        def patch_master_bin(data: bytes) -> bytes:
            text, marker = self._u16_decode(data)
            tcp_attrs: dict[str, str] = {}
            if ip:
                for a in ("staticIPAddress", "bootpIPAddress", "flashIPAddress",
                          "dhcpIPAddress"):
                    tcp_attrs[a] = ip
            if gateway:
                tcp_attrs["gatewayIPAddress"] = gateway
            if subnet:
                tcp_attrs["subNetworkMask"] = subnet
            if ip_a:
                tcp_attrs["staticIPAddressA"] = ip_a
            if ip_b:
                tcp_attrs["staticIPAddressB"] = ip_b
            if ip_d:
                tcp_attrs["staticIPAddressD"] = ip_d
            if tcp_attrs:
                text = set_attrs_in(r"<TcpSettings\b.*?</TcpSettings>", tcp_attrs, text)

            buf_params: dict[str, str] = {}
            if ip:
                buf_params["IPAddressC"] = ip
            if ip_a:
                buf_params["IPAddressA"] = ip_a
            if ip_b:
                buf_params["IPAddressB"] = ip_b
            if ip_d:
                buf_params["IPAddressD"] = ip_d
            if gateway:
                buf_params["GatewayAddress"] = gateway
            if subnet:
                buf_params["SubnetMaskAB"] = subnet
                buf_params["SubnetMaskCD"] = subnet
            for pid, value in buf_params.items():
                text = re.sub(rf'(<Parameter id="{pid}" value=")[^"]*(")',
                              rf"\g<1>{value}\g<2>", text)
            if services:
                sec_attrs = {k: ("true" if v else "false") for k, v in services.items()}
                text = set_attrs_in(r"<SecuritySettings\b[^>]*/>", sec_attrs, text)
                # ACL rows must also permit the service for the EIO subnet, or
                # the build still warns 'TFTP option must be checked' (ACL
                # uses snmpServer where SecuritySettings uses snmp)
                acl_attrs = {("snmpServer" if k == "snmp" else k): v
                             for k, v in sec_attrs.items()
                             if k not in ("achillessLevel2", "accessControlList")}

                def fix_acl(m):
                    seg = m.group(0)
                    for key, value in acl_attrs.items():
                        seg = re.sub(rf'(\b{key}=")[^"]*(")',
                                     rf"\g<1>{value}\g<2>", seg)
                    return seg
                text = re.sub(r"<AclServices\b[^>]*/>", fix_acl, text)
            return self._u16_encode(text, marker)

        def apply_bits(mask: int) -> int:
            for key, value in services.items():
                bit = 1 << self.SEC_BITS[key]
                mask = (mask | bit) if value else (mask & ~bit)
            return mask

        def patch_prmcfg(data: bytes) -> bytes:
            if not services:
                return data
            buf = bytearray(data)
            off, _ln = self._bfpx_section(data, "ST_SECURITY")
            struct.pack_into("<H", buf, off + 8,
                             apply_bits(struct.unpack_from("<H", buf, off + 8)[0]))
            # ACL entries carry their own per-subnet service mask (same bit
            # layout); the build warns about the EIO subnet if its ACL row
            # still denies the newly enabled service. Entries: count u16 at +8,
            # then 16 bytes each: ip[4] mask[4] options u32, flags u16, pad u16.
            off, ln = self._bfpx_section(data, "ST_ACL")
            count = struct.unpack_from("<H", buf, off + 8)[0]
            pos = off + 10
            for _ in range(min(count, max(0, (ln - 10) // 16))):
                struct.pack_into("<H", buf, pos + 12,
                                 apply_bits(struct.unpack_from("<H", buf, pos + 12)[0]))
                pos += 16
            return bytes(buf)

        def patch_xef(data: bytes) -> bytes:
            text = data.decode("utf-8")
            m = re.search(
                r'(<channelATS ASFCatKey="RIODIOBML2"[^>]*>.*?<paramKPW>)'
                r"(.*?)(</paramKPW>)", text, re.S)
            if not m:
                raise CEError("CPU Ethernet channel (RIODIOBML2) not found in "
                              "the application — is this an M580 project?")
            vals = [int(v) for v in re.findall(r'hexaValue="(\d+)"', m.group(2))]
            if services:
                mask = vals[self.KPW_SEC_OFFSET] | (vals[self.KPW_SEC_OFFSET + 1] << 8)
                for key, value in services.items():
                    bit = 1 << self.SEC_BITS[key]
                    mask = (mask | bit) if value else (mask & ~bit)
                vals[self.KPW_SEC_OFFSET] = mask & 0xFF
                vals[self.KPW_SEC_OFFSET + 1] = mask >> 8
                changes.extend(f"{k}={'on' if v else 'off'}" for k, v in services.items())
            for field, value in (("ip", ip), ("ip_a", ip_a), ("ip_b", ip_b),
                                 ("ip_d", ip_d), ("gateway", gateway)):
                if value:
                    o = self.KPW_IP_OFFSETS[field]
                    vals[o: o + 4] = self._ip_le_bytes(value)
                    changes.append(f"{field}={value}")
            if subnet:
                for field in ("mask_ab", "mask_cd"):
                    o = self.KPW_IP_OFFSETS[field]
                    vals[o: o + 4] = self._ip_le_bytes(subnet)
                changes.append(f"subnet={subnet}")
            body = "".join(f'<hexaValue hexaValue="{v}"></hexaValue>' for v in vals)
            text = text[: m.start()] + m.group(1) + body + m.group(3) + text[m.end():]

            # the application's Ethernet port element (ipAddressA=... gateway=...)
            port_attrs: dict[str, str] = {}
            if ip:
                port_attrs["ipAddressC"] = ip
            if ip_a:
                port_attrs["ipAddressA"] = ip_a
            if ip_b:
                port_attrs["ipAddressB"] = ip_b
            if ip_d:
                port_attrs["ipAddressD"] = ip_d
            if gateway:
                port_attrs["gateway"] = gateway
            if subnet:
                port_attrs["subnetMaskAB"] = subnet
                port_attrs["subnetMaskCD"] = subnet
            if port_attrs:
                text = set_attrs_in(
                    r"<\w+ [^>]*\bipAddressA=\"[^>]*\bsubnetMaskAB=\"[^>]*>",
                    port_attrs, text)
            return text.encode("utf-8")

        result = self._do_zef_patch({
            "unitpro.xef": patch_xef,
            f"DTM/BinaryFile/{master_id}.bin": patch_master_bin,
            f"DTM/BinaryFile/{master_id}_PrmCfg.bin": patch_prmcfg,
        })
        return {
            "changed": changes, **result,
            "note": "Project reloaded from the patched archive and UNSAVED — "
                    "run build_project to validate, then save_project.",
        }
