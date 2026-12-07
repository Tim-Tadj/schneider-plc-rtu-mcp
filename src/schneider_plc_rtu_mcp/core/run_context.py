"""The per-request context the dispatcher hands to an operation body.

An operation opts in by declaring one parameter annotated ``RunContext``. The
registry hides that parameter from every schema, and the dispatcher injects a
fresh ``RunContext`` for each call: who called, the run id, the dialog policy
for vendor dialogs, the ticket being committed with its commit authority and
secrets (only during commit_ticket), and an event sink.
"""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

DIALOG_ANSWERS = ("ok", "yes", "no", "cancel")
MAX_EVENTS = 1000


@dataclass(frozen=True)
class DialogRule:
    """One expected vendor dialog: caption and/or text pattern and the answer to give.

    Patterns are regular expressions searched case-insensitively (the native
    bridge uses .NET ``Regex.IsMatch`` with ``IgnoreCase``). At least one
    pattern is required so a rule can never answer every dialog.
    """

    caption: str = ""
    text: str = ""
    answer: str = "cancel"

    def __post_init__(self) -> None:
        if not isinstance(self.caption, str) or not isinstance(self.text, str):
            raise ValueError("Dialog rule patterns must be strings")
        if not self.caption and not self.text:
            raise ValueError("A dialog rule needs a caption or text pattern")
        if self.answer not in DIALOG_ANSWERS:
            raise ValueError(f"Dialog answer must be one of {DIALOG_ANSWERS}, not {self.answer!r}")
        for pattern in (self.caption, self.text):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid dialog pattern {pattern!r}: {exc}") from None

    @classmethod
    def coerce(cls, value: "DialogRule | dict") -> "DialogRule":
        if isinstance(value, DialogRule):
            return value
        if not isinstance(value, dict):
            raise ValueError("A dialog rule must be an object with caption, text and answer")
        unknown = set(value) - {"caption", "text", "answer"}
        if unknown:
            raise ValueError(f"Unknown dialog rule fields: {sorted(unknown)}")
        return cls(caption=value.get("caption", ""), text=value.get("text", ""),
                   answer=str(value.get("answer", "cancel")).lower())

    def to_wire(self) -> dict:
        return {"caption": self.caption, "text": self.text, "answer": self.answer}


def dialog_rules(values: Iterable["DialogRule | dict"] | None) -> tuple[DialogRule, ...]:
    return tuple(DialogRule.coerce(value) for value in (values or ()))


EventSink = Callable[[str, dict], None]


@dataclass(eq=False)
class RunContext:
    """Request-scoped state for one dispatched call."""

    caller: str
    op: str
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    dialogs: tuple[DialogRule, ...] = ()
    ticket: Any = None
    # Set only while commit_ticket executes a confirmed ticket (core/tickets.py).
    authority: Any = field(default=None, repr=False)
    secrets: dict = field(default_factory=dict, repr=False)
    sink: EventSink | None = None
    events: list[dict] = field(default_factory=list)
    dropped_events: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.Lock()

    def emit(self, event: dict) -> None:
        """Record an event (bounded) and forward it to the sink. Never raises."""
        try:
            with self._lock:
                if len(self.events) < MAX_EVENTS:
                    self.events.append(dict(event))
                else:
                    self.dropped_events += 1
            if self.sink is not None:
                self.sink(self.op, dict(event))
        except Exception:
            pass

    def with_dialogs(self, extra: Iterable["DialogRule | dict"] | None) -> tuple[DialogRule, ...]:
        """This request's rules followed by operation-specific ones."""
        return self.dialogs + dialog_rules(extra)
