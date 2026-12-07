"""Workspace data for code-mode scripts: small JSON documents kept between runs.

Files live in ``<workspace>/.semcp/data/`` on the host; a script never sees
the path. These operations have no classic tool.
"""

from __future__ import annotations

import json
import os
from typing import Any

import os
from ..core.registry import Effect, operation
from ..core.workspace import data_directory, data_file
from .models import SavedData

MAX_BYTES = 5 * 1024 * 1024


@operation("ws.save_json", Effect.EDIT_COPY, classic=False)
def save_json(ctx, name: str, obj: Any) -> SavedData:
    """Save a JSON-serialisable value under ``name`` in the workspace data store.

    Use it to keep results between run_script calls. ``name`` is a plain file
    name (letters, digits, '_', '-', '.'); an existing entry is replaced.
    """
    path = data_file(ctx.settings, name)
    text = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"Saved data is limited to {MAX_BYTES} bytes")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return {"name": path.stem, "path": f"data/{path.name}", "bytes": len(text.encode("utf-8"))}


@operation("ws.load_json", Effect.READ, classic=False)
def load_json(ctx, name: str) -> Any:
    """Load a value saved earlier with ws.save_json. Raises if ``name`` was never saved."""
    path = data_file(ctx.settings, name)
    if not path.is_file():
        raise ValueError(f"No saved data named {path.stem!r}")
    return json.loads(path.read_text(encoding="utf-8"))


@operation("ws.list", Effect.READ, classic=False)
def list_data(ctx) -> list[str]:
    """List the names saved with ws.save_json."""
    directory = data_directory(ctx.settings)
    if not directory.is_dir():
        return []
    return sorted(path.stem for path in directory.glob("*.json") if path.is_file())
