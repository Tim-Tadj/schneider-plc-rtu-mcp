"""Logical networks (Premium/Quantum)."""

from __future__ import annotations

from .comutil import _iter_collection
from .errors import CEError, _format_com_error


class NetworksMixin:
    """Logical network operations."""

    def list_networks(self) -> dict:
        return self._run(self._do_list_networks)

    def _do_list_networks(self) -> dict:
        proj = self._project(write=False)
        nets = []
        try:
            for net in _iter_collection(proj.Networks):
                entry = {"name": str(net.Name)}
                for key, attr in (("family", "FamilyName"), ("type", "TypeName"),
                                  ("comment", "Comment")):
                    try:
                        val = getattr(net, attr)
                        if callable(val):
                            val = val()
                        if val:
                            entry[key] = str(val)
                    except Exception:
                        pass
                try:
                    sm = self._get_prop(net, "GetServiceMessaging")
                    if isinstance(sm, tuple) and len(sm) >= 4:
                        entry["ip"] = {
                            "ip_address_conf": sm[0],
                            "ip_address": sm[1],
                            "subnet_mask": sm[2],
                            "gateway": sm[3],
                        }
                except Exception:
                    pass
                nets.append(entry)
        except Exception as exc:
            return {"networks": nets, "error": _format_com_error(exc)}
        return {"networks": nets}

    def add_network(self, name: str, family: str) -> dict:
        return self._run(self._do_add_network, name, family)

    def _do_add_network(self, name: str, family: str) -> dict:
        proj = self._project(write=True)
        try:
            net = self._wrap(self._get_prop(proj.Networks, "Add", name, family))
        except Exception as exc:
            msg = _format_com_error(exc)
            del exc
            raise CEError(
                f"add_network('{name}', '{family}') failed: {msg}. Logical networks exist "
                "on Premium/Quantum platforms (families like 'Ethernet', 'Modbus Plus', "
                "'Fipway'); M340/M580 configure communication on the modules/DTMs instead."
            ) from None
        return {"added": str(net.Name), "family": family}

    def set_network_ip(
        self, name: str, ip_address: str, subnet_mask: str, gateway: str
    ) -> dict:
        return self._run(self._do_set_network_ip, name, ip_address, subnet_mask, gateway)

    def _do_set_network_ip(self, name, ip_address, subnet_mask, gateway) -> dict:
        proj = self._project(write=True)
        net = None
        for cand in _iter_collection(proj.Networks):
            if str(cand.Name).lower() == name.lower():
                net = cand
                break
        if net is None:
            raise CEError(f"Network '{name}' not found (see list_networks).")
        # SetServiceMessaging(IPAddressConf, IPAddress, SubNetwork, Gateway,
        #                     XWayProfile, Network, Station, EthernetConf)
        # IPAddressConf=0 → configured (static) IP; EthernetConf=1 → Ethernet II
        self._get_prop(net, "SetServiceMessaging", 0, ip_address, subnet_mask, gateway, 0, 0, 0, 1)
        return {"network": name, "ip": ip_address, "subnet": subnet_mask, "gateway": gateway}
