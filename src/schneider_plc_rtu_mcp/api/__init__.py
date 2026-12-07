"""Typed operation modules: the only place where ``@operation`` appears.

``load_operations()`` imports every module, which registers its operations in
``core.registry.REGISTRY``, and returns that registry.
"""

from __future__ import annotations

import importlib

from ..core.registry import REGISTRY, Registry

MODULES = (
    "session",
    "rc",
    "rc_online",
    "build",
    "logic",
    "variables",
    "xml",
    "animation",
    "hardware",
    "networks",
    "dtm",
    "online",
    "modbus",
    "tickets",
    "ws",
)


def load_operations() -> Registry:
    """Import every operation module once and return the shared registry."""
    for name in MODULES:
        importlib.import_module(f"{__name__}.{name}")
    return REGISTRY
