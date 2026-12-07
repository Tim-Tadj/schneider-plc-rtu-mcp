"""Tickets: planned physical and simulator operations awaiting human confirmation.

A ``plan_*`` operation returns a ``TicketRequest``; the dispatcher turns it into
a ``Ticket`` held in the in-process ``TicketStore`` and hands the caller the
ticket's public view. A ticket records the operation it would run, the
normalised parameters, the target, SHA-256 digests of every project file
involved, the profile and online opt-in at plan time, the expected vendor
dialogs and its expiry (ten minutes). It is single use.

``commit_ticket`` re-validates the ticket, obtains human confirmation, marks
the ticket used and only then mints a ``CommitAuthority`` for it. Operation
bodies that act on equipment refuse to run without a valid authority. The
authority class cannot be constructed directly and only authorities minted in
this module (and not yet revoked) verify.

Secrets (for example a logic application password) are kept on the ticket
outside its view; they never appear in a view, the journal or an error.
"""

from __future__ import annotations

import hashlib
import secrets as _random
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .errors import OperationError
from .journal import redact

TICKET_TTL = timedelta(minutes=10)
COMMIT_HINT = ("Ask the user to commit this ticket with the commit_ticket tool. The server then asks the "
               "user to confirm it directly (MCP elicitation or a Windows confirmation dialog).")


class TicketError(OperationError, ValueError):
    """The ticket is unknown, expired, used, void or no longer matches its plan."""

    code = "ticket_invalid"

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class ConfirmationDeclined(OperationError, ValueError):
    """The human declined the commit, did not answer in time, or could not be asked."""

    code = "confirmation_declined"

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def digests(paths: Iterable[str | Path]) -> dict[str, str]:
    """SHA-256 of each existing file, keyed by its resolved path."""
    out = {}
    for path in paths:
        if path and Path(path).is_file():
            resolved = str(Path(path).resolve())
            out[resolved] = sha256_file(resolved)
    return out


@dataclass(eq=False)
class TicketRequest:
    """What a ``plan_*`` operation returns: the operation to run later and how to check it.

    ``files`` is either a list of paths (hashed now) or a mapping of path to
    the SHA-256 already computed. ``current_target`` is called again at commit
    time; its result must equal ``target``.
    """

    op: str
    parameters: dict = field(default_factory=dict)
    target: dict | None = None
    files: "dict[str, str] | list[str]" = field(default_factory=dict)
    summary: str = ""
    expected_dialogs: list = field(default_factory=list)
    secrets: dict = field(default_factory=dict, repr=False)
    details: dict = field(default_factory=dict)
    current_target: Callable[[], "dict | None"] | None = field(default=None, repr=False)
    # Called with the ticket once its id exists (for example to stamp a product plan).
    on_created: Callable[["Ticket"], None] | None = field(default=None, repr=False)


@dataclass(eq=False)
class Ticket:
    """One planned operation. ``secrets`` never leaves the server."""

    id: str
    op: str
    effect: str
    parameters: dict
    target: dict | None
    files: dict[str, str]
    profile: str
    online: bool
    expected_dialogs: list
    summary: str
    created_at: datetime
    expires_at: datetime
    planned_by: dict
    details: dict = field(default_factory=dict)
    secrets: dict = field(default_factory=dict, repr=False)
    current_target: Callable[[], "dict | None"] | None = field(default=None, repr=False)
    state: str = "pending"          # pending | committing | used | void
    void_reason: str | None = None

    def expired(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(timezone.utc)) >= self.expires_at

    def seconds_left(self) -> float:
        return max(0.0, (self.expires_at - datetime.now(timezone.utc)).total_seconds())

    def view(self) -> dict:
        """The public, JSON-ready form. Holds no secret values."""
        return {
            "ticket_id": self.id,
            "op": self.op,
            "effect": self.effect,
            "summary": self.summary,
            "target": self.target,
            "parameters": redact(self.parameters),
            "files": dict(self.files),
            "profile": self.profile,
            "online": self.online,
            "expected_dialogs": list(self.expected_dialogs),
            "secrets": sorted(self.secrets),
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "expires_at": self.expires_at.isoformat(timespec="seconds"),
            "single_use": True,
            "state": self.state,
            "planned_by": dict(self.planned_by),
            "details": redact(self.details),
            "next_step": COMMIT_HINT,
        }

    def brief(self) -> dict:
        """Id, operation, target and expiry, for status listings."""
        return {"ticket_id": self.id, "op": self.op, "target": self.target,
                "expires_at": self.expires_at.isoformat(timespec="seconds")}


# ---------------------------------------------------------------- authority

_ISSUED: "weakref.WeakSet[CommitAuthority]" = weakref.WeakSet()
_ISSUED_LOCK = threading.Lock()


class CommitAuthority:
    """Proof that a human-confirmed ticket commit is running one planned operation.

    It cannot be constructed: ``CommitAuthority(...)`` raises. Only this module
    mints one, after confirmation, and revokes it when the operation returns.
    ``verify_authority`` accepts only minted, unrevoked authorities.
    """

    __slots__ = ("ticket_id", "op", "__weakref__")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("CommitAuthority is minted only by commit_ticket")

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("CommitAuthority is immutable")

    def __reduce__(self):
        raise TypeError("CommitAuthority cannot be copied or pickled")

    def __copy__(self):
        raise TypeError("CommitAuthority cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("CommitAuthority cannot be copied")

    def __repr__(self) -> str:
        return f"CommitAuthority(ticket_id={self.ticket_id!r}, op={self.op!r})"

    @property
    def plan_id(self) -> str:
        """Product plans use the ticket id as their plan id."""
        return self.ticket_id


def _mint(ticket: Ticket) -> CommitAuthority:
    authority = object.__new__(CommitAuthority)
    object.__setattr__(authority, "ticket_id", ticket.id)
    object.__setattr__(authority, "op", ticket.op)
    with _ISSUED_LOCK:
        _ISSUED.add(authority)
    return authority


def _revoke(authority: CommitAuthority) -> None:
    with _ISSUED_LOCK:
        _ISSUED.discard(authority)


def verify_authority(authority: object, *, ticket_id: str | None = None, op: str | None = None) -> CommitAuthority:
    """Return ``authority`` if this module minted it, it is live, and it matches; else raise."""
    if type(authority) is not CommitAuthority:
        raise PermissionError("This operation runs only through a confirmed commit_ticket")
    with _ISSUED_LOCK:
        live = authority in _ISSUED
    if not live:
        raise PermissionError("The CommitAuthority is not valid (forged, revoked or already used)")
    if ticket_id is not None and authority.ticket_id != ticket_id:
        raise PermissionError("The CommitAuthority was issued for a different ticket")
    if op is not None and authority.op != op:
        raise PermissionError("The CommitAuthority was issued for a different operation")
    return authority


# ---------------------------------------------------------------- store

class TicketStore:
    """Tickets in process memory. Thread safe."""

    def __init__(self, ttl: timedelta = TICKET_TTL) -> None:
        self.ttl = ttl
        self._tickets: dict[str, Ticket] = {}
        self._lock = threading.Lock()

    def create(self, request: TicketRequest, *, effect: str, profile: str, online: bool,
               planned_by: dict) -> Ticket:
        files = (dict(request.files) if isinstance(request.files, dict) else digests(request.files))
        now = datetime.now(timezone.utc)
        with self._lock:
            self._purge(now)
            ticket_id = _random.token_urlsafe(24)
            while ticket_id in self._tickets:
                ticket_id = _random.token_urlsafe(24)
            ticket = Ticket(
                id=ticket_id, op=request.op, effect=effect, parameters=dict(request.parameters),
                target=None if request.target is None else dict(request.target), files=files,
                profile=profile, online=online, expected_dialogs=list(request.expected_dialogs),
                summary=request.summary or request.op, created_at=now, expires_at=now + self.ttl,
                planned_by=dict(planned_by), details=dict(request.details), secrets=dict(request.secrets),
                current_target=request.current_target,
            )
            self._tickets[ticket_id] = ticket
        if request.on_created is not None:
            request.on_created(ticket)
        return ticket

    def get(self, ticket_id: str) -> Ticket:
        with self._lock:
            ticket = self._tickets.get(ticket_id) if isinstance(ticket_id, str) else None
        if ticket is None:
            raise TicketError("Unknown ticket id (tickets live in server memory for ten minutes); plan again",
                              op="tickets.commit")
        return ticket

    def pending(self) -> list[Ticket]:
        now = datetime.now(timezone.utc)
        with self._lock:
            self._purge(now)
            return [t for t in self._tickets.values() if t.state == "pending" and not t.expired(now)]

    def void(self, ticket: Ticket, reason: str) -> None:
        with self._lock:
            if ticket.state in ("pending", "committing"):
                ticket.state = "void"
                ticket.void_reason = reason
                ticket.secrets.clear()

    def validate(self, ticket: Ticket, *, profile: str, online: bool, states: tuple[str, ...] = ("pending",)) -> None:
        """Refuse a ticket that is not usable or whose world changed since planning; void it then."""
        if ticket.state not in states:
            reason = ticket.void_reason or ticket.state
            raise TicketError(f"Ticket {ticket.id} cannot be committed: it is {ticket.state}"
                              + (f" ({reason})" if ticket.state == "void" else "")
                              + "; plan again", op="tickets.commit")
        problem = None
        if ticket.expired():
            problem = "it has expired"
        elif ticket.profile != profile or ticket.online != online:
            problem = "the profile or online opt-in changed since planning"
        else:
            for path, digest in ticket.files.items():
                try:
                    current = sha256_file(path)
                except OSError:
                    current = None
                if current != digest:
                    problem = f"a project file changed or vanished since planning: {path}"
                    break
            if problem is None and ticket.current_target is not None:
                try:
                    current_target = ticket.current_target()
                except Exception as exc:  # the target can no longer be determined
                    current_target = {"error": type(exc).__name__}
                if current_target != ticket.target:
                    problem = "the target changed since planning"
        if problem:
            self.void(ticket, problem)
            raise TicketError(f"Ticket {ticket.id} is void: {problem}; plan again", op="tickets.commit")

    def begin(self, ticket: Ticket) -> None:
        """Move a validated ticket to 'committing' so a second commit cannot race it."""
        with self._lock:
            if ticket.state != "pending":
                raise TicketError(f"Ticket {ticket.id} is already {ticket.state}", op="tickets.commit")
            ticket.state = "committing"

    def redeem(self, ticket: Ticket, *, profile: str, online: bool) -> tuple[CommitAuthority, dict]:
        """After confirmation: re-validate, mark used, take the secrets and mint the authority."""
        self.validate(ticket, profile=profile, online=online, states=("committing",))
        with self._lock:
            if ticket.state != "committing":
                raise TicketError(f"Ticket {ticket.id} is already {ticket.state}", op="tickets.commit")
            ticket.state = "used"
            taken = dict(ticket.secrets)
            ticket.secrets.clear()
        return _mint(ticket), taken

    @staticmethod
    def release(authority: CommitAuthority) -> None:
        _revoke(authority)

    def _purge(self, now: datetime) -> None:
        # Keep finished tickets briefly so a repeated commit reports 'used', not 'unknown'.
        horizon = now - self.ttl
        for key in [key for key, ticket in self._tickets.items() if ticket.expires_at <= horizon]:
            del self._tickets[key]
