"""Native bridge protocol v2: request encoding and response line decoding.

Request (one JSON object on the child's stdin, then stdin is closed)::

    {"v": 2, "id": "...", "verb": "export|import|create|online|comm|diagnose",
     "args": {...}, "dialogs": [{"caption": regex, "text": regex, "answer": "ok|yes|no|cancel"}],
     "timeout_s": 300, "host": {"install": "...", "resolve_dirs": [...]}}

Responses (one JSON object per stdout line)::

    {"v": 2, "id": "...", "event": {"type": ..., ...}}     any number
    {"v": 2, "id": "...", "result": {...}}                 exactly one terminal line,
    {"v": 2, "id": "...", "error": {"code", "message", "detail"}}   result or error

Anything else on stdout (vendor chatter that escaped the bridge's redirection,
lines for another id, malformed JSON) is noise: kept for diagnosis, never
trusted. Secrets travel only in the request body on stdin.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ....core.run_context import DialogRule, dialog_rules

VERSION = 2
VERBS = frozenset({"export", "import", "create", "online", "comm", "diagnose"})
KINDS = ("event", "result", "error")
MAX_NOISE = 200
NOISE_CHARS = 500
MAX_TIMEOUT_S = 86400


class ProtocolError(ValueError):
    """A request that cannot be encoded."""


@dataclass(frozen=True)
class Message:
    """One decoded response line."""

    kind: str  # "event" | "result" | "error"
    id: str
    payload: dict

    @property
    def terminal(self) -> bool:
        return self.kind in ("result", "error")


def new_request_id() -> str:
    return uuid.uuid4().hex


def encode_request(
    verb: str,
    args: Mapping[str, Any],
    *,
    request_id: str | None = None,
    dialogs: Iterable[DialogRule | dict] | None = None,
    timeout_s: float = 300,
    host: Mapping[str, Any] | None = None,
) -> tuple[str, bytes]:
    """The request id and the UTF-8 request body for one bridge call."""
    if verb not in VERBS:
        raise ProtocolError(f"Unknown bridge verb {verb!r}; expected one of {sorted(VERBS)}")
    if not isinstance(args, Mapping):
        raise ProtocolError("Bridge args must be an object")
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or not 0 < timeout_s <= MAX_TIMEOUT_S:
        raise ProtocolError(f"timeout_s must be between 0 and {MAX_TIMEOUT_S} seconds")
    try:
        rules = dialog_rules(dialogs)
    except ValueError as exc:
        raise ProtocolError(str(exc)) from None
    request_id = request_id or new_request_id()
    body = {
        "v": VERSION,
        "id": request_id,
        "verb": verb,
        "args": dict(args),
        "dialogs": [rule.to_wire() for rule in rules],
        "timeout_s": timeout_s,
        "host": dict(host or {}),
    }
    try:
        text = json.dumps(body, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Bridge request is not JSON-serialisable: {exc}") from None
    return request_id, text.encode("utf-8")


def decode_line(line: str | bytes, expected_id: str) -> Message | None:
    """Decode one stdout line, or None when it is not a v2 message for this request."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    text = line.strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("v") != VERSION or data.get("id") != expected_id:
        return None
    present = [kind for kind in KINDS if kind in data]
    if len(present) != 1:
        return None
    kind = present[0]
    payload = data[kind]
    if not isinstance(payload, dict):
        return None
    if kind == "error":
        payload = {
            "code": str(payload.get("code") or "failed"),
            "message": str(payload.get("message") or ""),
            "detail": payload.get("detail") if isinstance(payload.get("detail"), dict) else None,
        }
    return Message(kind=kind, id=expected_id, payload=payload)


@dataclass
class Transcript:
    """Everything one bridge call produced, in order."""

    request_id: str
    events: list[dict] = field(default_factory=list)
    result: dict | None = None
    error: dict | None = None
    noise: list[str] = field(default_factory=list)
    late: list[Message] = field(default_factory=list)

    @property
    def finished(self) -> bool:
        return self.result is not None or self.error is not None

    def feed(self, line: str | bytes) -> Message | None:
        """Decode one line into the transcript. Returns the message, if any."""
        message = decode_line(line, self.request_id)
        if message is None:
            if len(self.noise) < MAX_NOISE:
                raw = line.decode("utf-8", errors="replace") if isinstance(line, bytes) else line
                raw = raw.rstrip("\r\n")
                if raw.strip():
                    self.noise.append(raw[:NOISE_CHARS])
            return None
        if self.finished:
            # Only the first terminal line counts; later lines are kept, not trusted.
            self.late.append(message)
            return None
        if message.kind == "event":
            self.events.append(message.payload)
        elif message.kind == "result":
            self.result = message.payload
        else:
            self.error = message.payload
        return message
