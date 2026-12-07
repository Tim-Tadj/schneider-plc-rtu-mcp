"""Profile policy and filesystem boundaries for local MCP clients.

A profile is a set of effects plus a rank. An operation is allowed when its
effect is in the profile's set and its ``min_profile`` is not above the
profile. Online effects join the set only with the full profile and the
separate online opt-in.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path

from .paths import Marker, PathArg, XmlArg
from .registry import ONLINE_EFFECTS, PROFILES, Effect
from .settings import Settings
from .xml_safe import parse_xml_bytes, parse_xml_file

OFFLINE_EFFECTS = frozenset({Effect.READ, Effect.SESSION, Effect.EDIT_COPY, Effect.EDIT_SESSION, Effect.SAVE})
PROFILE_EFFECTS = {
    "inspect": frozenset({Effect.READ, Effect.SESSION}),
    "offline": OFFLINE_EFFECTS,
    "full": OFFLINE_EFFECTS,
}
# Project bundle members whose siblings are opened together.
BUNDLE_SUFFIXES = frozenset({".prj", ".rcz", ".stu", ".sta"})


class ToolPolicy:
    """Profile filtering and filesystem boundaries.

    Build it from ``Settings``; an environment mapping (``SEMCP_*`` names or
    their ``CE_MCP_*`` aliases) is still accepted for direct use.
    """

    def __init__(self, environment=None, cwd=None, *, settings: Settings | None = None,
                 bundle_members: Callable[[str], Iterable[str]] | None = None):
        if settings is None:
            settings = Settings.from_env(environment, cwd=cwd)
        self.profile = settings.tool_profile.strip().lower()
        if self.profile not in PROFILES:
            raise ValueError("SEMCP_TOOL_PROFILE must be inspect, offline or full")
        self.online = self.profile == "full" and settings.enable_online.strip().lower() in {"1", "true", "yes"}
        base = settings.cwd
        self.read_roots = self._roots(settings.read_roots, base)
        self.write_roots = self._roots(settings.write_roots, base)
        # Product hook: the sibling files a project bundle path would pull in.
        self.bundle_members = bundle_members

    @staticmethod
    def _roots(value, base):
        return tuple(Path(p).expanduser().resolve() for p in value.split(os.pathsep) if p.strip()) if value else (base,)

    @property
    def effects(self) -> frozenset[Effect]:
        """Every effect this profile permits."""
        return PROFILE_EFFECTS[self.profile] | (ONLINE_EFFECTS if self.online else frozenset())

    def allows_effect(self, effect: Effect) -> bool:
        return effect in self.effects

    def allows(self, op) -> bool:
        """Whether the profile permits an operation (anything with effect and min_profile)."""
        return (self.allows_effect(op.effect)
                and PROFILES.index(op.min_profile) <= PROFILES.index(self.profile))

    def check_path(self, value, *, write=False):
        raw = str(value)
        # UNC paths could cause network access before path resolution.
        if raw.startswith(("\\\\", "//")) or "://" in raw:
            raise ValueError("Network paths are not permitted")
        if os.name == "nt" and ":" in raw[2:]:
            raise ValueError("Alternate data stream paths are not permitted")
        path = Path(raw).expanduser().resolve()
        roots = self.write_roots if write else self.read_roots
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError(f"Path is outside SEMCP_{'WRITE' if write else 'READ'}_ROOTS: {path}")
        return path

    def check_argument(self, marker: Marker, value) -> None:
        """Check one typed argument value. Empty values are not checked."""
        if not value:
            return
        if isinstance(marker, XmlArg):
            # Validate inline exchange documents before handing them to vendor parsers.
            parse_xml_bytes(str(value).encode("utf-8"))
            return
        if not isinstance(marker, PathArg):
            return
        self.check_path(value, write=marker.write)
        # Bundle discovery follows siblings. Validate them before any runtime opens them.
        if not marker.write and self.bundle_members and Path(str(value)).suffix.lower() in BUNDLE_SUFFIXES:
            for member in self.bundle_members(str(value)):
                self.check_path(member)
        if marker.xml_file:
            parse_xml_file(value)

    def check_arguments(self, markers: dict[str, Marker], arguments: dict) -> None:
        """Check every typed argument; paths first, then inline XML, as v0.20 did."""
        ordered = sorted(markers.items(), key=lambda item: isinstance(item[1], XmlArg))
        for name, marker in ordered:
            self.check_argument(marker, arguments.get(name))
