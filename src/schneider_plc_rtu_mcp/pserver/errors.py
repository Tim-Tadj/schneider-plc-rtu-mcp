"""PServer error type and readable COM error formatting."""

from __future__ import annotations


class CEError(RuntimeError):
    """A Control Expert automation error with a readable message."""


def _format_com_error(exc: Exception) -> str:
    try:
        import pywintypes

        if isinstance(exc, pywintypes.com_error):
            hresult = exc.args[0] if exc.args else None
            text = exc.args[1] if len(exc.args) > 1 else ""
            excepinfo = exc.args[2] if len(exc.args) > 2 else None
            detail = ""
            if excepinfo and len(excepinfo) > 2 and excepinfo[2]:
                detail = str(excepinfo[2]).strip()
            parts = [p for p in (detail, text) if p]
            msg = " - ".join(parts) if parts else "COM error"
            return f"{msg} (HRESULT 0x{hresult & 0xFFFFFFFF:08X})" if hresult is not None else msg
    except Exception:
        pass
    return str(exc)


def _is_build_changes_unavailable(exc: Exception) -> bool:
    """True for the 'Build changes function not available' failure that
    proj.Build() raises when there is nothing built yet to do an incremental
    build against — the cue to fall back to a full BuildAll(). It surfaces as
    HRESULT 0x80020009 (DISP_E_EXCEPTION), but that code is generic, so we also
    require the descriptive text to avoid masking a genuine build failure."""
    return "build changes" in _format_com_error(exc).lower()
