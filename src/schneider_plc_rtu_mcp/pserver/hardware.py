"""Hardware configuration: buses, drops, racks, modules and CPU."""

from __future__ import annotations

from typing import Any

from .errors import CEError, _format_com_error


class HardwareMixin:
    """Hardware configuration operations."""

    def _buses(self, write: bool = True):
        proj = self._project(write=write)
        conf2 = self._qi(proj.Configuration, "IConfiguration2")
        return self._wrap(self._get_prop(conf2, "InternalBuses"))

    @staticmethod
    def _hw_info(obj) -> dict:
        info = {}
        for key in ("Name", "PartNumber", "Version", "TopoNumber", "TopoAddress"):
            try:
                val = getattr(obj, key)
                if callable(val):
                    val = val()
                if val not in (None, ""):
                    info[key.lower()] = val
            except Exception:
                pass
        return info

    def get_hardware(self) -> dict:
        return self._run(self._do_get_hardware)

    def _do_get_hardware(self) -> dict:
        proj = self._project(write=False)
        out: dict[str, Any] = {}
        try:
            cpu = proj.Configuration.Cpu
            out["cpu"] = {
                "family": str(cpu.Family),
                "part_number": str(cpu.PartNumber),
                "version": str(cpu.Version),
                "topo_address": str(cpu.TopoAddress),
            }
        except Exception:
            pass
        buses_out = []
        for bus in self._iter_qi(self._buses(write=False), "IBus"):
            bus_info = self._hw_info(bus)
            drops_out = []
            try:
                drops = self._wrap(self._get_prop(bus, "Drops"))
                for drop in self._iter_qi(drops, "IDrop"):
                    drop_info = self._hw_info(drop)
                    racks_out = []
                    racks = self._wrap(self._get_prop(drop, "Racks"))
                    for rack in self._iter_qi(racks, "IRack"):
                        rack_info = self._hw_info(rack)
                        mods_out = []
                        modules = self._wrap(self._get_prop(rack, "Modules"))
                        for mod in self._iter_qi(modules, "IModule"):
                            mods_out.append(self._hw_info(mod))
                        rack_info["modules"] = mods_out
                        racks_out.append(rack_info)
                    drop_info["racks"] = racks_out
                    drops_out.append(drop_info)
            except Exception as exc:
                bus_info["drops_error"] = _format_com_error(exc)
                del exc
            bus_info["drops"] = drops_out
            buses_out.append(bus_info)
        out["buses"] = buses_out
        return out

    def _local_modules(self, bus_name: str | None, drop_topo: int | None, rack_topo: int):
        """Navigate to the Modules collection of a rack (defaults: local bus,
        local drop, rack 0 / local rack)."""
        bus = self._find_bus(bus_name)
        drops = self._wrap(self._get_prop(bus, "Drops"))
        drop = None
        if drop_topo is not None:
            for cand in self._iter_qi(drops, "IDrop"):
                topo = cand.TopoNumber() if callable(cand.TopoNumber) else cand.TopoNumber
                if int(topo) == drop_topo:
                    drop = cand
                    break
            if drop is None:
                raise CEError(f"Drop {drop_topo} not found (see get_hardware).")
        else:
            drop = self._qi(self._wrap(self._get_prop(drops, "LocalChild")), "IDrop")
        racks = self._wrap(self._get_prop(drop, "Racks"))
        rack = None
        for cand in self._iter_qi(racks, "IRack"):
            topo = cand.TopoNumber() if callable(cand.TopoNumber) else cand.TopoNumber
            if int(topo) == rack_topo:
                rack = cand
                break
        if rack is None:
            try:
                rack = self._qi(self._wrap(self._get_prop(racks, "LocalChild")), "IRack")
            except Exception:
                raise CEError(f"Rack {rack_topo} not found (see get_hardware).") from None
        return self._wrap(self._get_prop(rack, "Modules"))

    def add_io_module(
        self,
        part_number: str,
        slot: int,
        version: str,
        rack_topo: int,
        drop_topo: int | None,
        bus_name: str | None,
    ) -> dict:
        return self._run(
            self._do_add_io_module, part_number, slot, version, rack_topo, drop_topo, bus_name
        )

    def _do_add_io_module(self, part_number, slot, version, rack_topo, drop_topo, bus_name) -> dict:
        if not version:
            raise CEError(
                "version is required and must match the module's catalog version — "
                "'02.00' for most M340 IO modules, '01.00' for racks/power supplies. "
                "On failure, try '02.00' then '01.00'."
            )
        modules = self._local_modules(bus_name, drop_topo, rack_topo)
        try:
            added = self._wrap(self._get_prop(modules, "AddChild", slot, 0, part_number, version or ""))
        except CEError:
            raise
        except Exception as exc:
            msg = _format_com_error(exc)
            del exc
            raise CEError(
                f"AddChild failed for '{part_number}' v'{version}' at slot {slot}: {msg}. "
                "'Catalog object not found' = part number/version not in the hardware "
                "catalog for this PLC family; 'not insertable' = slot occupied or module "
                "not allowed at that position."
            ) from None
        mod = self._qi(added, "IModule")
        return {"added": self._hw_info(mod)}

    def replace_io_module(
        self,
        slot: int,
        old_part_number: str,
        old_version: str,
        new_part_number: str,
        new_version: str,
        rack_topo: int,
        drop_topo: int | None,
        bus_name: str | None,
    ) -> dict:
        return self._run(
            self._do_replace_io_module, slot, old_part_number, old_version,
            new_part_number, new_version, rack_topo, drop_topo, bus_name,
        )

    def _do_replace_io_module(self, slot, old_pn, old_ver, new_pn, new_ver,
                              rack_topo, drop_topo, bus_name) -> dict:
        # Modules.ReplaceChild is rack-only ('service not applicable here'),
        # so module replacement = DeleteChild + AddChild.
        modules = self._local_modules(bus_name, drop_topo, rack_topo)
        try:
            self._get_prop(modules, "DeleteChild", slot, 0)
        except Exception as exc:
            raise self._module_delete_error(exc, "replace", slot, drop_topo) from None
        added = self._wrap(self._get_prop(modules, "AddChild", slot, 0, new_pn, new_ver))
        return {"replaced": self._hw_info(self._qi(added, "IModule"))}

    @staticmethod
    def _module_delete_error(exc: Exception, action: str, slot: int, drop_topo) -> "CEError":
        """Wrap an IModules.DeleteChild failure with an actionable hint. On a
        remote EIO/X80 drop rack DeleteChild is rejected ('service not
        applicable here') even though AddChild works there — a headless-API
        limitation, not a slot mistake."""
        msg = _format_com_error(exc)
        if "not applicable" in msg.lower():
            where = "a remote EIO/X80 drop rack" if drop_topo not in (None, 0) else "this rack"
            return CEError(
                f"Cannot {action} the module at slot {slot}: {msg}. Removing or "
                f"replacing modules on {where} is not supported by the headless "
                "automation API (IModules.DeleteChild is rejected there) — AddChild "
                "works, but delete/replace do not. Workaround: delete and re-create "
                "the whole drop, or place the correctly-sized module (e.g. an adequate "
                "power supply) when first populating the rack."
            )
        return CEError(f"Cannot {action} the module at slot {slot}: {msg}.")

    def replace_rack(
        self,
        rack_topo: int,
        old_part_number: str,
        old_version: str,
        new_part_number: str,
        new_version: str,
        drop_topo: int | None,
        bus_name: str | None,
    ) -> dict:
        return self._run(
            self._do_replace_rack, rack_topo, old_part_number, old_version,
            new_part_number, new_version, drop_topo, bus_name,
        )

    def _do_replace_rack(self, rack_topo, old_pn, old_ver, new_pn, new_ver,
                         drop_topo, bus_name) -> dict:
        bus = self._find_bus(bus_name)
        drops = self._wrap(self._get_prop(bus, "Drops"))
        if drop_topo is not None:
            drop = None
            for cand in self._iter_qi(drops, "IDrop"):
                topo = cand.TopoNumber() if callable(cand.TopoNumber) else cand.TopoNumber
                if int(topo) == drop_topo:
                    drop = cand
                    break
            if drop is None:
                raise CEError(f"Drop {drop_topo} not found on bus '{bus_name}'.")
        else:
            drop = self._qi(self._wrap(self._get_prop(drops, "LocalChild")), "IDrop")
        # dynamic dispatch: the trailing IRack** is [out,retval]
        racks = self._wrap(self._get_prop(drop, "Racks"))
        new_rack = racks.ReplaceChild(rack_topo, 0, old_pn, old_ver, new_pn, new_ver)
        return {"replaced_rack": self._hw_info(self._qi(self._wrap(new_rack), "IRack"))}

    def remove_io_module(
        self, slot: int, rack_topo: int, drop_topo: int | None, bus_name: str | None
    ) -> dict:
        return self._run(self._do_remove_io_module, slot, rack_topo, drop_topo, bus_name)

    def _do_remove_io_module(self, slot, rack_topo, drop_topo, bus_name) -> dict:
        modules = self._local_modules(bus_name, drop_topo, rack_topo)
        try:
            self._get_prop(modules, "DeleteChild", slot, 0)
        except Exception as exc:
            raise self._module_delete_error(exc, "remove", slot, drop_topo) from None
        return {"removed_slot": slot, "rack": rack_topo}

    def _find_bus(self, bus_name: str | None):
        buses = self._buses()
        if not bus_name:
            return self._qi(self._wrap(self._get_prop(buses, "LocalChild")), "IBus")
        needle = bus_name.lower()
        for cand in self._iter_qi(buses, "IBus"):
            if needle in str(cand.Name).lower():
                return cand
        raise CEError(f"Bus '{bus_name}' not found (see get_hardware for bus names).")

    def add_drop(self, bus_name: str, drop_topo: int, part_number: str, version: str) -> dict:
        return self._run(self._do_add_drop, bus_name, drop_topo, part_number, version)

    def _do_add_drop(self, bus_name, drop_topo, part_number, version) -> dict:
        bus = self._find_bus(bus_name)
        drops = self._wrap(self._get_prop(bus, "Drops"))
        drop = self._qi(
            self._wrap(self._get_prop(drops, "AddChild", drop_topo, 0, part_number, version or "01.00")),
            "IDrop",
        )
        return {"added_drop": self._hw_info(drop), "bus": str(bus.Name)}

    def add_rack(
        self, bus_name: str, drop_topo: int, rack_topo: int, part_number: str, version: str
    ) -> dict:
        return self._run(self._do_add_rack, bus_name, drop_topo, rack_topo, part_number, version)

    def _do_add_rack(self, bus_name, drop_topo, rack_topo, part_number, version) -> dict:
        bus = self._find_bus(bus_name)
        drops = self._wrap(self._get_prop(bus, "Drops"))
        drop = None
        for cand in self._iter_qi(drops, "IDrop"):
            topo = cand.TopoNumber() if callable(cand.TopoNumber) else cand.TopoNumber
            if int(topo) == drop_topo:
                drop = cand
                break
        if drop is None:
            raise CEError(f"Drop {drop_topo} not found on bus '{bus_name}'.")
        racks = self._wrap(self._get_prop(drop, "Racks"))
        rack = self._qi(
            self._wrap(self._get_prop(racks, "AddChild", rack_topo, 0, part_number, version or "01.00")),
            "IRack",
        )
        return {"added_rack": self._hw_info(rack), "drop": str(drop.Name)}

    def change_cpu(self, part_number: str, version: str) -> dict:
        return self._run(self._do_change_cpu, part_number, version)

    def _do_change_cpu(self, part_number: str, version: str) -> dict:
        proj = self._project(write=True)
        self._get_prop(proj.Configuration, "Change", part_number, version)
        cpu = proj.Configuration.Cpu
        return {"cpu": {"part_number": str(cpu.PartNumber), "version": str(cpu.Version)}}
