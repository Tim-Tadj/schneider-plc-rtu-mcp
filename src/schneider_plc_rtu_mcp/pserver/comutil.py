"""COM collection, text and dispatch helpers shared by the PServer mixins."""

from __future__ import annotations

from .iids import IIDS


# Inline-return guard: exports bigger than this are left on disk instead
MAX_INLINE_BYTES = 400_000


def _read_text_file(path: str) -> str:
    with open(path, "rb") as f:
        data = f.read()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _count(coll) -> int:
    """Collection Count is a property on some interfaces and a method on others."""
    val = coll.Count
    if callable(val):
        val = val()
    return int(val)


def _iter_collection(coll):
    """Iterate a UDE collection: prefer the COM enumerator, fall back to Item(i)."""
    try:
        for item in coll:
            yield item
        return
    except Exception:
        pass
    n = _count(coll)
    # UDE collections are 1-based
    for i in range(1, n + 1):
        yield coll.Item(i)


class ComHelpersMixin:
    """Explicit property access and QueryInterface helpers for UDE objects."""

    @staticmethod
    def _get_prop(obj, name: str, *args):
        """Invoke a COM property-get explicitly (DISPATCH_PROPERTYGET).

        Several UDE properties (Project, InternalBuses, DTMRoot, ...) fail
        through pywin32's dynamic dispatch because it invokes them as plain
        methods; raw PROPERTYGET invokes work everywhere. Dispatch results are
        wrapped so attribute access keeps working.
        """
        import pythoncom
        import win32com.client

        dispid = obj._oleobj_.GetIDsOfNames(0, name)
        result = obj._oleobj_.Invoke(
            dispid, 0, pythoncom.DISPATCH_PROPERTYGET | pythoncom.DISPATCH_METHOD, 1, *args
        )
        if isinstance(result, pythoncom.TypeIIDs[pythoncom.IID_IDispatch]):
            return win32com.client.Dispatch(result)
        return result

    @staticmethod
    def _put_property(obj, name: str, *args) -> None:
        """Set a parameterized COM property (e.g. PlcConnectionAddress(value, project)).

        Dynamic dispatch can't express parameterized property-puts via attribute
        assignment, so invoke DISPATCH_PROPERTYPUT directly. Argument order in
        the type library is (value, project); try the reverse as a fallback.
        """
        import pythoncom

        dispid = obj._oleobj_.GetIDsOfNames(0, name)
        flags = pythoncom.DISPATCH_PROPERTYPUT
        try:
            obj._oleobj_.Invoke(dispid, 0, flags, 0, *args)
        except Exception:
            obj._oleobj_.Invoke(dispid, 0, flags, 0, *reversed(args))

    @staticmethod
    def _qi(obj, interface_name: str):
        """QueryInterface to a secondary dual interface, wrapped as IDispatch
        so late-bound member access resolves against that interface."""
        import pythoncom
        import pywintypes
        import win32com.client

        iid = pywintypes.IID(IIDS[interface_name])
        disp = obj._oleobj_.QueryInterface(iid, pythoncom.IID_IDispatch)
        return win32com.client.Dispatch(disp)

    @staticmethod
    def _wrap(value):
        """Wrap a raw PyIDispatch (returned from [out] params) for attribute access."""
        import pythoncom
        import win32com.client

        if isinstance(value, pythoncom.TypeIIDs[pythoncom.IID_IDispatch]):
            return win32com.client.Dispatch(value)
        return value

    def _iter_qi(self, coll, interface_name: str):
        """Iterate a hardware/DTM collection, QI'ing each item."""
        import win32com.client

        for item in coll:
            yield self._qi(win32com.client.Dispatch(item), interface_name)

    def _invoke_out(self, obj, name: str, in_args: tuple = (), out_vts: tuple = ()):
        """Invoke a member that has [out] parameters (no [out, retval]).

        Raw IDispatch::Invoke must receive a by-ref VARIANT placeholder for
        every [out] parameter or the server rejects the call with
        DISP_E_BADPARAMCOUNT ('Invalid number of parameters').
        Returns the single out-value, or a list when there are several.
        """
        import pythoncom
        from win32com.client import VARIANT

        outs = [VARIANT(pythoncom.VT_BYREF | vt, None) for vt in out_vts]
        dispid = obj._oleobj_.GetIDsOfNames(0, name)
        obj._oleobj_.Invoke(
            dispid, 0,
            pythoncom.DISPATCH_PROPERTYGET | pythoncom.DISPATCH_METHOD, 1,
            *in_args, *outs,
        )
        vals = [self._wrap(o.value) for o in outs]
        if not vals:
            return None
        return vals[0] if len(vals) == 1 else vals
