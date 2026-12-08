"""Workspace data for code-mode scripts: small JSON documents kept between runs.

Files live in ``<workspace>/.semcp/data/`` on the host; a script never sees
the path. These operations have no classic tool.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..core.registry import Effect, operation
from ..core.settings import env_value
from ..core.workspace import data_directory, data_file
from .models import SavedData

DEFAULT_MAX_BYTES = 50 * 1024 * 1024
# Kept for callers that imported the old name; the live limit comes from max_bytes().
MAX_BYTES = DEFAULT_MAX_BYTES


def max_bytes() -> int:
    """The saved-data size cap: SEMCP_WS_MAX_BYTES when set to a positive whole
    number of bytes, else 50 MB. An invalid value is an error, not silently ignored."""
    raw = env_value("WS_MAX_BYTES")
    if raw is None or not raw.strip():
        return DEFAULT_MAX_BYTES
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        raise ValueError(f"SEMCP_WS_MAX_BYTES must be a positive whole number of bytes, not {raw!r}")
    return value


@operation("ws.save_json", Effect.EDIT_COPY, classic=False)
def save_json(ctx, name: str, obj: Any) -> SavedData:
    """Save a JSON-serialisable value under ``name`` in the workspace data store.

    Use it to keep results between run_script calls. ``name`` is a plain file
    name (letters, digits, '_', '-', '.'); an existing entry is replaced.
    """
    path = data_file(ctx.settings, name)
    text = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)
    size = len(text.encode("utf-8"))
    limit = max_bytes()
    if size > limit:
        raise ValueError(f"Saved data is limited to {limit} bytes (SEMCP_WS_MAX_BYTES); this is {size}. "
                         "For large tables use ws.append_rows in batches.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return {"name": path.stem, "path": f"data/{path.name}", "bytes": size}


def _rows_file(ctx, name: str):
    stem = data_file(ctx.settings, name[:-6] if name.lower().endswith(".jsonl") else name).stem
    return data_directory(ctx.settings) / f"{stem}.jsonl"


@operation("ws.append_rows", Effect.EDIT_COPY, classic=False)
def append_rows(ctx, name: str, rows: list[dict], replace: bool = False) -> dict:
    """Append rows to a JSON Lines table ``name`` (one JSON object per line) in the
    workspace data store; replace=True starts the table afresh. Use it for large
    tabular data in batches instead of one huge ws.save_json value. The whole
    table is capped like ws.save_json (SEMCP_WS_MAX_BYTES). Read it back with ws.read_rows."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("rows must be a list of objects")
    path = _rows_file(ctx, name)
    lines = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    existing = 0 if replace or not path.is_file() else path.stat().st_size
    total = existing + len(lines.encode("utf-8"))
    limit = max_bytes()
    if total > limit:
        raise ValueError(f"Saved data is limited to {limit} bytes (SEMCP_WS_MAX_BYTES); the table would be {total}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if replace:  # write beside then swap, so a failure never leaves a truncated table
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(lines.encode("utf-8"))
        os.replace(temporary, path)
    else:
        with open(path, "ab") as handle:
            handle.write(lines.encode("utf-8"))
    count = len(rows) if replace else _count_lines(path)
    return {"name": path.stem, "path": f"data/{path.name}", "bytes": total, "rows": count}


def _count_lines(path) -> int:
    with open(path, "rb") as handle:
        return sum(1 for line in handle if line.strip())


@operation("ws.read_rows", Effect.READ, classic=False)
def read_rows(ctx, name: str, offset: int = 0, limit: int = 1000) -> dict:
    """Read a page of rows saved with ws.append_rows: {rows, offset, next_offset, total}."""
    if offset < 0 or limit < 0:
        raise ValueError("offset and limit must not be negative")
    path = _rows_file(ctx, name)
    if not path.is_file():
        raise ValueError(f"No saved rows named {path.stem!r}")
    rows, total = [], 0
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            if offset <= total < offset + limit:
                rows.append(json.loads(line))
            total += 1
    end = offset + len(rows)
    return {"rows": rows, "offset": offset, "next_offset": end if end < total else None, "total": total}


@operation("ws.load_json", Effect.READ, classic=False)
def load_json(ctx, name: str) -> Any:
    """Load a value saved earlier with ws.save_json. Raises if ``name`` was never saved."""
    path = data_file(ctx.settings, name)
    if not path.is_file():
        raise ValueError(f"No saved data named {path.stem!r}")
    return json.loads(path.read_text(encoding="utf-8"))


@operation("ws.list", Effect.READ, classic=False)
def list_data(ctx, tables: bool = False) -> list[str]:
    """List the names saved with ws.save_json, or with tables=True the row
    tables saved with ws.append_rows (read them with ws.read_rows)."""
    directory = data_directory(ctx.settings)
    if not directory.is_dir():
        return []
    pattern = "*.jsonl" if tables else "*.json"
    return sorted(path.stem for path in directory.glob(pattern) if path.is_file())
