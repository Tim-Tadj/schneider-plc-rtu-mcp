"""Human confirmation of a ticket commit: the message text and the server's own Windows dialog.

The decision (see DESIGN.md) is "elicit, else dialog": the MCP layer asks the
user through MCP elicitation when the client advertises it; otherwise the
server shows its own system-modal Windows message box, default button No.
With neither available the commit is refused. There is no console or
command-line confirmation, because a model with a shell could answer one.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

from .journal import redact

DIALOG_TITLE = "Confirm equipment operation (schneider-plc-rtu-mcp)"

# MessageBox flags.
MB_YESNO = 0x00000004
MB_ICONWARNING = 0x00000030
MB_DEFBUTTON2 = 0x00000100
MB_SYSTEMMODAL = 0x00001000
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000
DIALOG_FLAGS = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST
IDYES = 6
IDNO = 7
MB_TIMEDOUT = 32000
UOI_FLAGS = 1
WSF_VISIBLE = 0x0001


@dataclass(frozen=True)
class Confirmation:
    """The outcome of asking a human. ``channel`` is 'elicitation', 'dialog' or 'none'."""

    accepted: bool
    channel: str
    reason: str = ""


Confirmer = Callable[["object"], Confirmation]


def _short(value: object, limit: int = 300) -> str:
    text = json.dumps(redact(value) if isinstance(value, (dict, list)) else value, sort_keys=True,
                      ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "..."


def describe(ticket) -> str:
    """The confirmation text: operation, target, files with hash prefixes, parameters, expiry."""
    lines = [
        "An AI assistant asks to run an operation that can change equipment.",
        "",
        f"Operation: {ticket.op} ({ticket.effect})",
        f"Summary:   {ticket.summary}",
        f"Target:    {_short(ticket.target) if ticket.target else '(local, no network target)'}",
    ]
    if ticket.files:
        lines.append("Project files:")
        for path, digest in ticket.files.items():
            lines.append(f"  {path}  SHA-256 {digest[:16]}")
    else:
        lines.append("Project files: none")
    lines.append(f"Parameters: {_short(ticket.parameters) if ticket.parameters else '(none)'}")
    if ticket.secrets:
        lines.append(f"Secrets supplied (not shown): {', '.join(sorted(ticket.secrets))}")
    if ticket.expected_dialogs:
        lines.append(f"Expected vendor dialogs: {len(ticket.expected_dialogs)}")
    lines += [
        f"Ticket:    {ticket.id}",
        f"Expires:   {ticket.expires_at.isoformat(timespec='seconds')}",
        "",
        "Only confirm if you requested this and the target is safe to change now.",
    ]
    return "\n".join(lines)


def desktop_available() -> bool:
    """Whether this process can show a window a person can see (interactive window station)."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        station = user32.GetProcessWindowStation()
        if not station:
            return False

        class USEROBJECTFLAGS(ctypes.Structure):
            _fields_ = [("fInherit", ctypes.c_int), ("fReserved", ctypes.c_int), ("dwFlags", ctypes.c_uint32)]

        flags = USEROBJECTFLAGS()
        needed = ctypes.c_uint32(0)
        if not user32.GetUserObjectInformationW(station, UOI_FLAGS, ctypes.byref(flags), ctypes.sizeof(flags),
                                                ctypes.byref(needed)):
            return False
        return bool(flags.dwFlags & WSF_VISIBLE)
    except (OSError, AttributeError):
        return False


def show_dialog(title: str, message: str, timeout_s: float) -> str:
    """Show the system-modal Yes/No warning box. Returns 'yes', 'no', 'timeout' or 'unavailable'.

    Uses ``MessageBoxTimeoutW`` so the box closes (as No) when the ticket
    expires; falls back to ``MessageBoxW`` if that export is missing.
    """
    if not desktop_available():
        return "unavailable"
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        milliseconds = max(1000, int(timeout_s * 1000))
        timed = getattr(user32, "MessageBoxTimeoutW", None)
        if timed is not None:
            timed.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
                              ctypes.c_ushort, ctypes.c_uint32]
            timed.restype = ctypes.c_int
            answer = timed(None, message, title, DIALOG_FLAGS, 0, milliseconds)
        else:
            box = user32.MessageBoxW
            box.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
            box.restype = ctypes.c_int
            answer = box(None, message, title, DIALOG_FLAGS)
    except (OSError, AttributeError):
        return "unavailable"
    if answer == IDYES:
        return "yes"
    if answer == MB_TIMEDOUT:
        return "timeout"
    if answer == 0:
        return "unavailable"
    return "no"


def dialog_confirmer(dialog: Callable[[str, str, float], str] | None = None) -> Confirmer:
    """A confirmer that uses the server's own Windows dialog (``show_dialog`` unless replaced)."""

    def confirm(ticket) -> Confirmation:
        show = dialog or sys.modules[__name__].show_dialog
        answer = show(DIALOG_TITLE, describe(ticket), ticket.seconds_left())
        if answer == "yes":
            return Confirmation(True, "dialog")
        if answer == "unavailable":
            return Confirmation(False, "none", "no confirmation channel: the client does not support "
                                "MCP elicitation and no interactive desktop is available for a dialog")
        return Confirmation(False, "dialog", "timed out" if answer == "timeout" else "declined in the dialog")

    return confirm


def auto_confirmer(ticket) -> Confirmation:
    """Used with SEMCP_AUTO_CONFIRM: accept without asking. The commit is journalled with channel 'auto'."""
    return Confirmation(True, "auto", "SEMCP_AUTO_CONFIRM is set")


def refuse_confirmer(ticket) -> Confirmation:
    """Used when no confirmation channel was configured: always refuse."""
    return Confirmation(False, "none", "no confirmation channel is configured")
