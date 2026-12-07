"""The context every operation receives as its first argument."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core.settings import Settings
from ..core.tickets import TicketStore
from ..core.tool_policy import ToolPolicy
from ..fieldbus.modbus import ModbusClient
from ..products.remoteconnect.bundle import bundle_members
from ..products.remoteconnect.logic_archive import STA_ARCHIVES
from ..products.remoteconnect.native.client import NativeBridge, bridge_for
from ..pserver.session import PServerSession


def new_session(settings: Settings) -> PServerSession:
    """A PServer session wired with the product adapters it needs."""
    return PServerSession(settings=settings, sta_archives=STA_ARCHIVES)


def new_policy(settings: Settings) -> ToolPolicy:
    """The profile policy wired with the RemoteConnect bundle hook."""
    return ToolPolicy(settings=settings, bundle_members=bundle_members)


@dataclass(eq=False)
class OperationContext:
    """Per-server state shared by every operation: settings, policy, sessions."""

    settings: Settings
    policy: ToolPolicy
    ce: PServerSession
    mb: ModbusClient
    schema_dir: str | None = None
    # The dispatcher's ticket store (set by the app factory), for status listings.
    tickets: TicketStore | None = None
    # The Control Expert connection set up or opened through this server; tickets record it.
    online_target: dict = field(default_factory=dict)
    # Set when a code-mode script failed after editing the open application;
    # cleared by a later open, save or close. Nothing is auto-saved.
    session_dirty: dict | None = None
    # The code-mode executor (set by the app factory), for get_status.
    code_mode: Any = None

    @property
    def online_enabled(self) -> bool:
        return self.policy.online

    def native_bridge(self) -> NativeBridge:
        """The RemoteConnect native bridge for this server's installation setting."""
        return bridge_for(self.settings)

    def session_factory(self) -> PServerSession:
        """A separate PServer session using this server's settings."""
        return new_session(self.settings)
