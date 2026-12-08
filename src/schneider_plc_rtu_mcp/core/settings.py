"""Process settings, read once from the environment in ``main()``.

Every setting has a ``SEMCP_`` name. The earlier names
(``CE_MCP_*`` and ``REMOTECONNECT_HOME``) are accepted as aliases; when both
are present the ``SEMCP_`` name wins, even if its value is empty.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PREFIX = "SEMCP_"

# Setting name (without prefix) -> legacy environment names, in priority order.
ALIASES: dict[str, tuple[str, ...]] = {
    "TOOL_PROFILE": ("CE_MCP_TOOL_PROFILE",),
    "ENABLE_ONLINE": ("CE_MCP_ENABLE_ONLINE",),
    "READ_ROOTS": ("CE_MCP_READ_ROOTS",),
    "WRITE_ROOTS": ("CE_MCP_WRITE_ROOTS",),
    "WORKSPACE": ("CE_MCP_WORKSPACE",),
    "XPDF_CONTEXT": ("CE_MCP_XPDF_CONTEXT",),
    "LIBSET_VERSION": ("CE_MCP_LIBSET_VERSION",),
    "BROKER_PROGID": ("CE_MCP_BROKER_PROGID",),
    "BROKER_CONTEXT_PROGID": ("CE_MCP_BROKER_CONTEXT_PROGID",),
    "COM_TIMEOUT_SECONDS": ("CE_MCP_COM_TIMEOUT_SECONDS",),
    "SCHEMA_DIR": ("CE_MCP_SCHEMA_DIR",),
    "REMOTECONNECT_HOME": ("REMOTECONNECT_HOME",),
}


def env_value(name: str, environment: Mapping[str, str] | None = None, default: str | None = None) -> str | None:
    """Read one setting by its unprefixed name, honouring the legacy aliases."""
    env = os.environ if environment is None else environment
    for key in (PREFIX + name, *ALIASES.get(name, ())):
        if key in env:
            return env[key]
    return default


@dataclass(frozen=True)
class Settings:
    """Immutable server configuration.

    Values keep the raw form the 0.20 modules read, so each consumer applies
    the same parsing and validation as before (for example, the tool policy
    still rejects an unknown profile and the PServer session still rejects a
    non-positive COM timeout).
    """

    tool_profile: str = "offline"
    enable_online: str = ""
    read_roots: str | None = None
    write_roots: str | None = None
    workspace: str | None = None
    xpdf_context: str = ""
    # Raw SEMCP_LIBSET_VERSION: empty or KEEP (project's own libset), LATEST or a
    # version such as 16.2. Normalised by pserver.broker.normalise_libset.
    libset_version: str = ""
    broker_progid: str = "PSBroker.PServerBroker.1"
    broker_context_progid: str = "PServerBroker.PServerBrokerContext.1"
    com_timeout_seconds: str = "120"
    schema_dir: str | None = None
    remoteconnect_home: str | None = None
    # Which MCP tools to expose: code (search_api, describe_api, run_script,
    # get_status, commit_ticket), classic (one tool per operation) or both.
    surface: str = "code"
    # Code-mode run directories to keep; older ones are pruned at server start (0 keeps all).
    runs_keep: str = "200"
    # Raw SEMCP_AUTO_CONFIRM: 1/true/yes makes commit_ticket run tickets without asking
    # the user (no elicitation, no dialog). All other ticket checks still apply.
    auto_confirm: str = ""
    # %LOCALAPPDATA%, read once here; the default journal lives beneath it.
    local_app_data: str | None = None
    cwd: Path = field(default_factory=lambda: Path.cwd().resolve())

    @property
    def auto_confirm_enabled(self) -> bool:
        """Whether SEMCP_AUTO_CONFIRM switches off the human confirmation of ticket commits."""
        return self.auto_confirm.lower() in {"1", "true", "yes"}

    @classmethod
    def from_env(cls, environment: Mapping[str, str] | None = None, *, cwd=None) -> "Settings":
        env = os.environ if environment is None else environment

        def get(name, default=None):
            return env_value(name, env, default)

        return cls(
            tool_profile=get("TOOL_PROFILE", "offline"),
            enable_online=get("ENABLE_ONLINE", ""),
            read_roots=get("READ_ROOTS"),
            write_roots=get("WRITE_ROOTS"),
            workspace=get("WORKSPACE"),
            xpdf_context=get("XPDF_CONTEXT", "").strip(),
            libset_version=get("LIBSET_VERSION", "").strip(),
            broker_progid=get("BROKER_PROGID", "PSBroker.PServerBroker.1"),
            broker_context_progid=get("BROKER_CONTEXT_PROGID", "PServerBroker.PServerBrokerContext.1"),
            com_timeout_seconds=get("COM_TIMEOUT_SECONDS", "120"),
            schema_dir=get("SCHEMA_DIR"),
            remoteconnect_home=get("REMOTECONNECT_HOME"),
            surface=(get("SURFACE", "code") or "code").strip().lower(),
            runs_keep=(get("RUNS_KEEP", "200") or "200").strip(),
            auto_confirm=(get("AUTO_CONFIRM", "") or "").strip(),
            local_app_data=env.get("LOCALAPPDATA") or None,
            cwd=Path(cwd or Path.cwd()).resolve(),
        )
