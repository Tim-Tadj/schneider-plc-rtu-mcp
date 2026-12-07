"""Per-call journal: one JSON line per dispatched operation.

Records go to ``<workspace>/.semcp/journal/<YYYY-MM-DD>.jsonl`` (UTC date).
Arguments are never stored in full: the record holds a SHA-256 digest of the
canonical JSON of the redacted arguments and a short redacted preview.
Recording never raises into the caller.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

REDACTED = "<redacted>"
SECRET_NAME = re.compile(r"pass(word|wd|phrase)?|token|secret|api[_-]?key|credential|private[_-]?key|auth",
                         re.IGNORECASE)
PREVIEW_CHARS = 240
VALUE_CHARS = 60


def redact(value: Any, key: str = "") -> Any:
    """Replace values whose argument name looks secret, recursively."""
    if key and SECRET_NAME.search(key):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _shorten(value: Any) -> Any:
    if isinstance(value, str) and len(value) > VALUE_CHARS:
        return value[:VALUE_CHARS] + f"...({len(value)} chars)"
    if isinstance(value, dict):
        return {k: _shorten(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(item) for item in value[:10]] + (["..."] if len(value) > 10 else [])
    return value


def digest_and_preview(arguments: dict) -> tuple[str, str]:
    safe = redact(arguments)
    digest = hashlib.sha256(canonical_json(safe).encode("utf-8")).hexdigest()
    preview = canonical_json(_shorten(safe))
    if len(preview) > PREVIEW_CHARS:
        preview = preview[:PREVIEW_CHARS] + "..."
    return digest, preview


class Journal:
    """Append-only JSONL call log. ``directory=None`` disables writing."""

    def __init__(self, directory: str | Path | None) -> None:
        self.directory = Path(directory) if directory else None
        self._lock = threading.Lock()

    @classmethod
    def for_workspace(cls, workspace: str | Path | None) -> "Journal":
        return cls(Path(workspace) / ".semcp" / "journal" if workspace else None)

    def path_for(self, moment: datetime) -> Path | None:
        if self.directory is None:
            return None
        return self.directory / f"{moment:%Y-%m-%d}.jsonl"

    def record(self, *, caller: str, op: str, arguments: dict | None, effect: str | None,
               mutation: bool, ok: bool, error: str | None, duration_ms: float,
               run_id: str | None = None, ticket: str | None = None) -> dict | None:
        """Build and append one record. Returns it, or None if anything failed."""
        try:
            moment = datetime.now(timezone.utc)
            digest, preview = digest_and_preview(arguments or {})
            entry = {
                "ts": moment.isoformat(timespec="milliseconds"),
                "caller": caller,
                "op": op,
                "effect": effect,
                "mutation": mutation,
                "ok": ok,
                "error": None if error is None else str(error)[:500],
                "duration_ms": round(duration_ms, 1),
                "args_sha256": digest,
                "args_preview": preview,
            }
            if run_id:
                entry["run_id"] = run_id
            if ticket:
                entry["ticket"] = ticket
            path = self.path_for(moment)
            if path is not None:
                line = canonical_json(entry) + "\n"
                with self._lock:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write(line)
            return entry
        except Exception as exc:  # The journal must never break an operation.
            try:
                log.warning("Journal write failed: %s", exc)
            except Exception:
                pass
            return None
