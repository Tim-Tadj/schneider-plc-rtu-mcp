"""PServer error type and readable COM error formatting."""

from __future__ import annotations

import re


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


_LIBSET_INCONSISTENT_RE = re.compile(r"Project/Libset inconsistency", re.IGNORECASE)
_ERROR_COUNT_RE = re.compile(r"(\d+)\s+Error\(s\)", re.IGNORECASE)

LIBSET_INCONSISTENT_GUIDANCE = (
    "The linker reports that the project's stored library set does not match the library set "
    "installed on this PC. This is an environment or library mismatch, not a logic error. "
    "Build on the PC where the project was authored, align the library set databases between "
    "PCs, or update the libraries in the Logic Editor. This server does not update libraries "
    "automatically."
)


def count_libset_inconsistencies(output: str | None) -> int:
    """Number of linker lines reporting a Project/Libset inconsistency."""
    if not output:
        return 0
    return sum(1 for line in output.splitlines() if _LIBSET_INCONSISTENT_RE.search(line))


def count_reported_errors(output: str | None) -> int | None:
    """Last 'N Error(s)' figure in an output window, or None when absent."""
    matches = _ERROR_COUNT_RE.findall(output or "")
    return int(matches[-1]) if matches else None
