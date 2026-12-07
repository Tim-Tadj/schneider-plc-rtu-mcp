"""The server's own workspace: journal, code-mode runs and saved script data.

The workspace is ``SEMCP_WORKSPACE`` when set, else
``%LOCALAPPDATA%/schneider-plc-rtu-mcp``. It never defaults into a read or
write root, so server bookkeeping cannot land inside a customer project.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from .settings import Settings

APP_DIRECTORY = "schneider-plc-rtu-mcp"
DATA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
# Run directory names: a UTC timestamp then a random suffix, so names sort by age.
RUN_NAME = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{8}$")

log = logging.getLogger(__name__)


def workspace_root(settings: Settings) -> Path:
    if settings.workspace:
        return Path(settings.workspace).expanduser().resolve()
    base = Path(settings.local_app_data) if settings.local_app_data else Path.home() / "AppData" / "Local"
    return (base / APP_DIRECTORY).resolve()


def semcp_directory(settings: Settings) -> Path:
    return workspace_root(settings) / ".semcp"


def runs_directory(settings: Settings) -> Path:
    return semcp_directory(settings) / "runs"


def runs_to_keep(settings: Settings) -> int:
    """SEMCP_RUNS_KEEP as a number: how many code-mode runs to keep (0 keeps every run)."""
    try:
        keep = int(settings.runs_keep)
    except (TypeError, ValueError):
        keep = -1
    if keep < 0:
        raise ValueError(f"SEMCP_RUNS_KEEP must be a whole number of runs (0 keeps all), not {settings.runs_keep!r}")
    return keep


def prune_runs(directory: Path, keep: int) -> list[str]:
    """Delete all but the newest ``keep`` run directories; returns the names removed.

    Only directories named like a run id are considered, so nothing else in
    the runs directory is touched. ``keep`` of 0 disables pruning. Failures to
    delete (a file held open, for example) are logged and skipped.
    """
    if keep <= 0 or not directory.is_dir():
        return []
    runs = sorted(entry for entry in directory.iterdir()
                  if entry.is_dir() and not entry.is_symlink() and RUN_NAME.match(entry.name))
    removed = []
    for entry in runs[:-keep] if len(runs) > keep else []:
        try:
            shutil.rmtree(entry)
            removed.append(entry.name)
        except OSError as exc:
            log.warning("Could not prune run directory %s: %s", entry, exc)
    return removed


def data_directory(settings: Settings) -> Path:
    return semcp_directory(settings) / "data"


def data_file(settings: Settings, name: str) -> Path:
    """The file for one saved-data name. Names are plain file names; ``.json`` is implied."""
    if not isinstance(name, str):
        raise ValueError("A data name must be a string")
    stem = name[:-5] if name.lower().endswith(".json") else name
    if not DATA_NAME.match(stem) or ".." in stem:
        raise ValueError("A data name may use letters, digits, '_', '-' and '.', start with a letter or "
                         f"digit and be at most 80 characters: {name!r}")
    return data_directory(settings) / f"{stem}.json"
