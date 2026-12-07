"""Global variable operations."""

from __future__ import annotations

from typing import Any

from .comutil import _iter_collection
from .errors import CEError


class VariablesMixin:
    """Create, read, update and delete global variables."""

    def list_variables(self, name_filter: str | None, max_results: int) -> dict:
        return self._run(self._do_list_variables, name_filter, max_results)

    def _do_list_variables(self, name_filter: str | None, max_results: int) -> dict:
        proj = self._project(write=False)
        needle = (name_filter or "").lower()
        items, total = [], 0
        for var in _iter_collection(proj.Variables):
            total += 1
            name = str(var.Name)
            if needle and needle not in name.lower():
                continue
            if len(items) >= max_results:
                continue
            entry: dict[str, Any] = {"name": name}
            for key, getter in (
                ("type", lambda v=var: str(v.TypeName)),
                ("comment", lambda v=var: str(v.Comment)),
                ("address", lambda v=var: str(v.TopologicalAddress or "")),
                ("initial_value", lambda v=var: str(v.InitialValue or "")),
            ):
                try:
                    val = getter()
                    if val:
                        entry[key] = val
                except Exception:
                    pass
            items.append(entry)
        return {"total_variables": total, "returned": len(items), "variables": items}

    def _find_variable(self, proj, name: str):
        target = name.lower()
        for var in _iter_collection(proj.Variables):
            if str(var.Name).lower() == target:
                return var
        raise CEError(f"Variable '{name}' not found.")

    def resolve_addresses(self, names: list[str]) -> dict:
        return self._run(self._do_resolve_addresses, names)

    def _do_resolve_addresses(self, names: list[str]) -> dict:
        """Map global variable names to their topological address + IEC type
        (one pass over the Variables collection). Used by the Modbus tools to
        turn a tag name into a located %M/%MW address. Unresolved names get an
        empty record so the caller can report them."""
        proj = self._project(write=False)
        wanted = {n.lower(): n for n in names}
        out: dict[str, dict] = {}
        for var in _iter_collection(proj.Variables):
            key = str(var.Name).lower()
            if key not in wanted:
                continue
            entry: dict[str, str] = {"name": str(var.Name)}
            try:
                entry["address"] = str(var.TopologicalAddress or "")
            except Exception:
                entry["address"] = ""
            try:
                entry["type"] = str(var.TypeName)
            except Exception:
                entry["type"] = ""
            out[wanted[key]] = entry
            if len(out) == len(wanted):
                break
        for orig in wanted.values():
            out.setdefault(orig, {"name": orig, "address": "", "type": ""})
        return out

    def create_variable(
        self,
        name: str,
        type_name: str,
        comment: str | None,
        address: str | None,
        initial_value: str | None,
    ) -> dict:
        return self._run(self._do_create_variable, name, type_name, comment, address, initial_value)

    def _do_create_variable(self, name, type_name, comment, address, initial_value) -> dict:
        proj = self._project(write=True)
        var = proj.Variables.Add(name, type_name)
        return self._apply_variable_attrs(var, comment, address, initial_value, None)

    def update_variable(
        self,
        name: str,
        new_name: str | None,
        comment: str | None,
        address: str | None,
        initial_value: str | None,
    ) -> dict:
        return self._run(self._do_update_variable, name, new_name, comment, address, initial_value)

    def _do_update_variable(self, name, new_name, comment, address, initial_value) -> dict:
        proj = self._project(write=True)
        var = self._find_variable(proj, name)
        return self._apply_variable_attrs(var, comment, address, initial_value, new_name)

    @staticmethod
    def _apply_variable_attrs(var, comment, address, initial_value, new_name) -> dict:
        if new_name:
            var.Name = new_name
        if comment is not None:
            var.Comment = comment
        if address is not None:
            var.TopologicalAddress = address
        if initial_value is not None:
            var.InitialValue = initial_value
        out = {"name": str(var.Name), "type": str(var.TypeName)}
        try:
            out["comment"] = str(var.Comment)
        except Exception:
            pass
        return out

    def delete_variable(self, name: str) -> dict:
        return self._run(self._do_delete_variable, name)

    def _do_delete_variable(self, name: str) -> dict:
        proj = self._project(write=True)
        var = self._find_variable(proj, name)
        var.Delete()
        return {"deleted": name}
