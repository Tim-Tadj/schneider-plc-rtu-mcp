"""Automation broker profiles and activation.

A product is a ``BrokerProfile``: the broker ProgID, the optional OEM broker
context ProgID and that context's inputs. Plain EcoStruxure Control Expert uses
the broker alone. The SCADAPack x70 Logic Editor (UnitySoControl) is served by
the same broker when it is given a context whose XpdfContext is the installed
SCADAPack XPDF payload.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .comutil import _read_text_file
from .errors import CEError, _format_com_error

DEFAULT_BROKER_PROGID = "PSBroker.PServerBroker.1"
DEFAULT_BROKER_CONTEXT_PROGID = "PServerBroker.PServerBrokerContext.1"

LIBSET_KEEP = "KEEP"
LIBSET_LATEST = "LATEST"
_LIBSET_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+){0,2})$")


def normalise_libset(value: str | None) -> str:
    """Canonical library-set selector shared by the broker context and Open*WithLibsetVersion.

    Empty means KEEP (the project's own libset, as RemoteConnect itself does).
    KEEP and LATEST are case-insensitive. An explicit version such as "16.2" or
    "v16.2" becomes "V16.2". Anything else is rejected.
    """
    text = (value or "").strip()
    if not text:
        return LIBSET_KEEP
    if text.upper() in (LIBSET_KEEP, LIBSET_LATEST):
        return text.upper()
    match = _LIBSET_VERSION_RE.match(text)
    if match:
        return "V" + match.group(1)
    raise CEError(
        f"Invalid SEMCP_LIBSET_VERSION '{text}'. Use KEEP (default), LATEST or a version such as 16.2."
    )


CONTROL_EXPERT = "control_expert"
SCADAPACK_X70 = "scadapack_x70"


@dataclass(frozen=True)
class BrokerProfile:
    """How to reach one product through the PServer automation broker."""

    progid: str = DEFAULT_BROKER_PROGID
    context_progid: str = DEFAULT_BROKER_CONTEXT_PROGID
    xpdf: str = ""
    libset: str = ""

    @property
    def effective_libset(self) -> str:
        """Libset selector actually used: normalised for SCADAPack, empty for plain Control Expert."""
        return normalise_libset(self.libset) if self.xpdf else ""

    @property
    def product(self) -> str:
        return SCADAPACK_X70 if self.xpdf else CONTROL_EXPERT


def control_expert_profile(settings) -> BrokerProfile:
    return BrokerProfile(settings.broker_progid, settings.broker_context_progid)


def scadapack_x70_profile(settings, xpdf: str | None = None) -> BrokerProfile:
    return BrokerProfile(
        settings.broker_progid,
        settings.broker_context_progid,
        settings.xpdf_context if xpdf is None else xpdf,
        settings.libset_version,
    )


def select_profile(settings, product: str | None = None) -> BrokerProfile:
    """Choose the broker profile for one open or new-project call.

    Without an explicit product, a configured XPDF context selects the
    SCADAPack x70 Logic Editor and its absence selects Control Expert, exactly
    as the import-time environment settings of v0.20 did.
    """
    if product is None:
        product = SCADAPACK_X70 if settings.xpdf_context else CONTROL_EXPERT
    if product == CONTROL_EXPERT:
        return control_expert_profile(settings)
    if product == SCADAPACK_X70:
        return scadapack_x70_profile(settings)
    raise ValueError(f"Unknown product '{product}'; use {CONTROL_EXPERT} or {SCADAPACK_X70}")


class BrokerMixin:
    """Create the broker, its optional OEM context and native applications."""

    @staticmethod
    def _broker(profile: BrokerProfile):
        import win32com.client

        try:
            return win32com.client.Dispatch(profile.progid)
        except Exception as exc:
            raise CEError(
                "Cannot create the Control Expert automation broker "
                f"({profile.progid}): {_format_com_error(exc)}. "
                "Is EcoStruxure Control Expert (or Unity Pro) installed on this machine?"
            ) from exc

    @staticmethod
    def _broker_context(profile: BrokerProfile):
        """Create the optional OEM product context used by UnitySoControl.

        XpdfContext is a BSTR buffer, not a path.  RemoteConnect installs the
        encrypted SCADAPack XPDF payload under CommonControlExpert.
        """
        if not profile.xpdf:
            return None
        import win32com.client

        if not os.path.isfile(profile.xpdf):
            raise CEError(f"SCADAPack XPDF context file not found: {profile.xpdf}")
        try:
            context = win32com.client.Dispatch(profile.context_progid)
            context.XpdfContext = _read_text_file(profile.xpdf)
            context.LibSetVersion = profile.effective_libset
            return context
        except Exception as exc:
            raise CEError(
                f"Cannot create SCADAPack broker context: {_format_com_error(exc)}"
            ) from exc

    def _open_native_application(self, broker, path: str, profile: BrokerProfile):
        context = self._broker_context(profile)
        if context is None:
            return broker.OpenApplication(path)
        result = broker.OpenApplicationWithPServerBrokerContext(path, context)
        # With an [out] IApplication parameter pywin32 versions may return the
        # application directly or wrap outputs in a tuple.
        if isinstance(result, tuple):
            result = next((item for item in result if item is not None), None)
        if result is None:
            raise CEError("The SCADAPack broker returned no application object.")
        return result

    def _new_native_application(self, broker, profile: BrokerProfile):
        context = self._broker_context(profile)
        if context is None:
            return broker.NewApplication()
        result = broker.NewApplicationWithPServerBrokerContext(context)
        if isinstance(result, tuple):
            result = next((item for item in result if item is not None), None)
        if result is None:
            raise CEError("The SCADAPack broker returned no application object.")
        return result
