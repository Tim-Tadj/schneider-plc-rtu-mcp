"""Animation tables."""

from __future__ import annotations

from typing import Any

from .errors import CEError, _format_com_error


class AnimationMixin:
    """Animation table operations."""

    def _anim_tables(self, write: bool = True):
        proj = self._project(write=write)
        return self._wrap(self._get_prop(proj, "AnimationTables"))

    def list_animation_tables(self) -> dict:
        return self._run(self._do_list_anim_tables)

    def _do_list_anim_tables(self) -> dict:
        import win32com.client

        out = []
        coll = self._anim_tables(write=False)
        try:
            for t in coll:
                td = win32com.client.Dispatch(t)
                entry = {"name": str(td.Name)}
                try:
                    entry["temporary"] = bool(self._get_prop(td, "GetTemporary"))
                except Exception:
                    pass
                out.append(entry)
        except Exception as exc:
            return {"animation_tables": out, "error": _format_com_error(exc)}
        return {"animation_tables": out}

    def create_animation_table(self, name: str, variables: list[str]) -> dict:
        return self._run(self._do_create_anim_table, name, variables)

    def _find_anim_table(self, coll, name: str):
        import win32com.client

        for t in coll:
            td = win32com.client.Dispatch(t)
            if str(td.Name).lower() == name.lower():
                return td
        return None

    def _do_create_anim_table(self, name: str, variables: list[str]) -> dict:
        import pythoncom
        from win32com.client import VARIANT

        coll = self._anim_tables(write=True)
        table = self._find_anim_table(coll, name)
        created = False
        if table is None:
            # Add(name, pRootNode) — root node is an IUnknown; pass a typed NULL
            null_unk = VARIANT(pythoncom.VT_UNKNOWN, None)
            table = self._wrap(self._get_prop(coll, "Add", name, null_unk))
            created = True
        added, errors = [], []
        for var in variables:
            try:
                self._get_prop(table, "AddVariable", var)
                added.append(var)
            except Exception as exc:
                errors.append(f"{var}: {_format_com_error(exc)}")
                del exc
        result: dict[str, Any] = {"table": name, "created": created, "added": added}
        if errors:
            result["errors"] = errors
        return result

    def delete_animation_table(self, name: str) -> dict:
        return self._run(self._do_delete_anim_table, name)

    def _do_delete_anim_table(self, name: str) -> dict:
        coll = self._anim_tables(write=True)
        table = self._find_anim_table(coll, name)
        if table is None:
            raise CEError(f"Animation table '{name}' not found.")
        self._get_prop(table, "Delete")
        return {"deleted": name}
