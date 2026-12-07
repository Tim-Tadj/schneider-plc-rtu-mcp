"""The dispatcher: the only path from a caller to an operation body.

Classic MCP tools and (from Phase 5) code-mode scripts both call
``Dispatcher.invoke(op, args, caller)``. In order, it resolves the operation,
applies the caller rules and the profile's effect set, binds and validates
the arguments, checks typed path and XML arguments against the roots, runs
the operation guard and body one call at a time, and journals the call.

PHYSICAL and SIMULATOR operations run only through ``commit``: a ``plan_*``
operation returns a ``TicketRequest`` that the dispatcher stores as a ticket,
and ``commit`` re-validates the ticket, asks a human outside the lock, then
mints a ``CommitAuthority`` and runs the planned operation under the lock.
"""

from __future__ import annotations

import functools
import inspect
import threading
import time
from enum import Enum
from typing import Any

import anyio
from pydantic import TypeAdapter, ValidationError

from .confirm import Confirmation, Confirmer, refuse_confirmer
from .errors import ArgumentError, ExecutionError, OperationError, PolicyError
from .journal import Journal
from .registry import ONLINE_EFFECTS, TICKETED_EFFECTS, Effect, Operation, Registry
from .run_context import DialogRule, EventSink, RunContext, dialog_rules
from .tickets import ConfirmationDeclined, Ticket, TicketError, TicketRequest, TicketStore, verify_authority
from .tool_policy import ToolPolicy


class Caller(Enum):
    TOOL = "tool"      # a classic MCP tool call (the client's approval prompt applies)
    SCRIPT = "script"  # a code-mode script


# Scripts may plan these effects but never execute them (DESIGN.md, principle 4).
SCRIPT_FORBIDDEN = frozenset({Effect.PHYSICAL, Effect.SIMULATOR})
# The operation (classic tool commit_ticket) that commits a ticket.
COMMIT_OP = "tickets.commit"
COMMIT_TOOL = "commit_ticket"
SCRIPT_COMMIT_MESSAGE = ("Scripts cannot commit tickets. Return the ticket id and ask the user to commit it "
                         "with the commit_ticket tool; the server then asks the user to confirm it directly.")


@functools.lru_cache(maxsize=None)
def _adapter(annotation: Any) -> TypeAdapter:
    return TypeAdapter(annotation)


class Dispatcher:
    """Policy, validation, serialisation and journalling for every call.

    ``context`` is passed unchanged as the first argument of each operation.
    """

    def __init__(self, registry: Registry, policy: ToolPolicy, context: Any = None, *,
                 journal: Journal | None = None, event_sink: EventSink | None = None,
                 tickets: TicketStore | None = None, confirmer: Confirmer | None = None) -> None:
        self.registry = registry
        self.policy = policy
        self.context = context
        self.journal = journal
        self.event_sink = event_sink
        self.tickets = tickets if tickets is not None else TicketStore()
        # How commit asks a human when the caller supplies no confirmer. Refuses by default.
        self.confirmer: Confirmer = confirmer or refuse_confirmer
        # One call at a time: the PServer session and the Modbus link are
        # single-user, and a session edit must not interleave with another.
        self._lock = threading.RLock()
        self.limiter = anyio.CapacityLimiter(1)

    # ------------------------------------------------------------ policy

    def denial(self, op: Operation, caller: Caller) -> str | None:
        """Why ``caller`` may not run ``op`` under this policy, or None."""
        if caller is Caller.SCRIPT:
            if op.name == COMMIT_OP:
                return SCRIPT_COMMIT_MESSAGE
            if op.effect in SCRIPT_FORBIDDEN:
                return (f"Scripts may never run {op.effect.name} operations ({op.name}); "
                        "plan the operation and confirm it outside the script")
        if not self.policy.allows(op):
            label = op.tool_name if caller is Caller.TOOL else op.name
            if op.effect in ONLINE_EFFECTS and not self.policy.online:
                return (f"Tool {label} is disabled by the {self.policy.profile} profile "
                        "(online operations need the full profile and SEMCP_ENABLE_ONLINE=1)")
            return f"Tool {label} is disabled by the {self.policy.profile} profile"
        return None

    def allowed(self, op: Operation, caller: Caller) -> bool:
        return self.denial(op, caller) is None

    def allowed_operations(self, caller: Caller) -> list[Operation]:
        return [op for op in self.registry if self.allowed(op, caller)]

    # ------------------------------------------------------------ arguments

    def bind(self, op: Operation, args: dict) -> dict:
        """Bind keyword arguments, validate their types and apply defaults."""
        if not isinstance(args, dict):
            raise ArgumentError(f"{op.name} arguments must be an object", op=op.name)
        try:
            bound = op.signature.bind(**args)
        except TypeError as exc:
            raise ArgumentError(f"{op.name}: {exc}", op=op.name) from None
        for name, value in list(bound.arguments.items()):
            annotation = op.signature.parameters[name].annotation
            if annotation is inspect.Parameter.empty:
                continue
            try:
                bound.arguments[name] = _adapter(annotation).validate_python(value)
            except ValidationError as exc:
                problems = "; ".join(error["msg"] for error in exc.errors())
                raise ArgumentError(f"{op.name}: invalid {name}: {problems}", op=op.name) from None
        bound.apply_defaults()
        return dict(bound.arguments)

    def check(self, op: Operation, arguments: dict) -> None:
        """Typed path/XML checks, then the operation's own guard."""
        try:
            self.policy.check_arguments(op.markers, arguments)
            if op.guard is not None:
                op.guard(self.context, arguments, self.policy)
        except OperationError:
            raise
        except ValueError as exc:
            raise PolicyError(str(exc), op=op.name) from exc

    # ------------------------------------------------------------ invocation

    def run_context(self, op: Operation, caller: Caller, *, run_id: str | None = None,
                    dialogs: "list[DialogRule | dict] | None" = None, ticket: Any = None,
                    authority: Any = None, secrets: dict | None = None) -> RunContext:
        """The per-request context injected into operations that declare one."""
        options = {"run_id": run_id} if run_id else {}
        return RunContext(caller=caller.value, op=op.name, dialogs=dialog_rules(dialogs), ticket=ticket,
                          authority=authority, secrets=dict(secrets or {}), sink=self.event_sink, **options)

    def invoke(self, op_name: str, args: dict | None, caller: Caller, *, run_id: str | None = None,
               dialogs: "list[DialogRule | dict] | None" = None) -> Any:
        """Run one operation for one caller.

        Classic tools (``Caller.TOOL``) see the body's own exceptions, as v0.20
        did; policy and argument errors are ``ValueError`` subclasses. Scripts
        see ``OperationError`` subclasses only. ``tickets.commit`` is routed to
        ``commit`` with the dispatcher's own confirmer.
        """
        if op_name in (COMMIT_OP, COMMIT_TOOL):
            args = dict(args or {})
            unknown = set(args) - {"ticket_id"}
            if unknown and caller is not Caller.SCRIPT:
                raise ArgumentError(f"{COMMIT_OP}: unexpected arguments {sorted(unknown)}", op=COMMIT_OP)
            return self.commit(args.get("ticket_id"), caller, run_id=run_id)
        return self._invoke(op_name, args, caller, run_id=run_id, dialogs=dialogs)

    def _invoke(self, op_name: str, args: dict | None, caller: Caller, *, run_id: str | None = None,
                dialogs: "list[DialogRule | dict] | None" = None, ticket: Ticket | None = None,
                authority: Any = None, secrets: dict | None = None) -> Any:
        started = time.perf_counter()
        args = dict(args or {})
        op: Operation | None = None
        arguments = args
        error: BaseException | None = None
        ticket_id = ticket.id if ticket is not None else None
        try:
            op = self.registry.get(op_name)
            reason = self.denial(op, caller)
            if reason:
                raise PolicyError(reason, op=op.name)
            if op.effect in TICKETED_EFFECTS:
                self._require_authority(op, caller, ticket, authority)
            arguments = self.bind(op, args)
            run = None
            if op.run_parameter is not None:
                try:
                    run = self.run_context(op, caller, run_id=run_id, dialogs=dialogs, ticket=ticket,
                                           authority=authority, secrets=secrets)
                except ValueError as exc:
                    raise ArgumentError(f"{op.name}: invalid dialog policy: {exc}", op=op.name) from None
            with self._lock:
                self.check(op, arguments)
                result = op.call(self.context, arguments, run)
            if isinstance(result, TicketRequest):
                created = self._create_ticket(op, result, caller, run_id)
                ticket_id = created.id
                return created.view()
            return result
        except BaseException as exc:
            error = exc
            if caller is Caller.SCRIPT and isinstance(exc, Exception) and not isinstance(exc, OperationError):
                raise ExecutionError(f"{type(exc).__name__}: {exc}", op=op.name if op else op_name,
                                     details={"type": type(exc).__name__}) from exc
            raise
        finally:
            self._journal(caller, op.name if op else str(op_name), arguments, op.effect.value if op else None,
                          bool(op and op.mutation), error, started, run_id, ticket_id)

    def _require_authority(self, op: Operation, caller: Caller, ticket: Ticket | None, authority: Any) -> None:
        if authority is None:
            label = op.tool_name if caller is Caller.TOOL else op.name
            hint = ""
            if op.planner and op.planner in self.registry:
                hint = f" Plan it with {self.registry.get(op.planner).tool_name}, then commit_ticket."
            raise PolicyError(f"{label} changes equipment or the simulator and runs only through a "
                              f"human-confirmed ticket.{hint}", op=op.name)
        try:
            verify_authority(authority, ticket_id=ticket.id if ticket is not None else None, op=op.name)
        except PermissionError as exc:
            raise PolicyError(str(exc), op=op.name) from None

    def _create_ticket(self, op: Operation, request: TicketRequest, caller: Caller, run_id: str | None) -> Ticket:
        executor = self.registry.get(request.op)
        if executor.effect not in TICKETED_EFFECTS:
            raise ExecutionError(f"{op.name} planned {executor.name}, which is not a ticketed operation", op=op.name)
        try:
            request.parameters = self.bind(executor, request.parameters)
        except ArgumentError as exc:
            raise ArgumentError(f"{op.name}: {exc.message}", op=op.name) from None
        return self.tickets.create(request, effect=executor.effect.value, profile=self.policy.profile,
                                   online=self.policy.online,
                                   planned_by={"caller": caller.value, "op": op.name, "run_id": run_id})

    def _journal(self, caller: Caller, op_name: str, arguments: dict, effect: str | None, mutation: bool,
                 error: BaseException | None, started: float, run_id: str | None, ticket_id: str | None) -> None:
        if self.journal is None:
            return
        self.journal.record(
            caller=caller.value, op=op_name, arguments=arguments, effect=effect, mutation=mutation,
            ok=error is None, error=None if error is None else f"{type(error).__name__}: {error}",
            duration_ms=(time.perf_counter() - started) * 1000, run_id=run_id, ticket=ticket_id,
        )

    # ------------------------------------------------------------ tickets

    def pending_tickets(self) -> list[dict]:
        """Pending tickets (id, operation, target, expiry); never secrets."""
        return [ticket.brief() for ticket in self.tickets.pending()]

    def commit(self, ticket_id: Any, caller: Caller, *, confirm: Confirmer | None = None,
               run_id: str | None = None) -> dict:
        """Commit one ticket: re-validate, ask a human outside the lock, then execute under it.

        Scripts can never commit. A declined, timed-out or impossible
        confirmation voids the ticket and raises ``ConfirmationDeclined``.
        """
        started = time.perf_counter()
        ticket: Ticket | None = None
        began = False
        error: BaseException | None = None
        try:
            if caller is Caller.SCRIPT:
                raise PolicyError(SCRIPT_COMMIT_MESSAGE, op=COMMIT_OP)
            if COMMIT_OP in self.registry:
                reason = self.denial(self.registry.get(COMMIT_OP), caller)
                if reason:
                    raise PolicyError(reason, op=COMMIT_OP)
            if not isinstance(ticket_id, str) or not ticket_id:
                raise ArgumentError(f"{COMMIT_OP}: ticket_id is required", op=COMMIT_OP)
            ticket = self.tickets.get(ticket_id)
            executor = self.registry.get(ticket.op)
            reason = self.denial(executor, caller)
            if reason:
                raise PolicyError(reason, op=executor.name)
            self.tickets.validate(ticket, profile=self.policy.profile, online=self.policy.online)
            self.tickets.begin(ticket)
            began = True
            # Ask the human without holding the dispatcher lock.
            try:
                decision = (confirm or self.confirmer)(ticket)
            except Exception as exc:
                decision = Confirmation(False, "none", f"confirmation failed ({type(exc).__name__})")
            if not isinstance(decision, Confirmation) or not decision.accepted:
                why = getattr(decision, "reason", "") or "declined"
                channel = getattr(decision, "channel", "none")
                self.tickets.void(ticket, f"not confirmed: {why}")
                raise ConfirmationDeclined(
                    f"Ticket {ticket.id} was not confirmed ({why}); the ticket is void. "
                    "Plan the operation again if the user still wants it.",
                    op=COMMIT_OP, details={"ticket_id": ticket.id, "channel": channel, "reason": why})
            with self._lock:
                authority, secrets = self.tickets.redeem(ticket, profile=self.policy.profile,
                                                         online=self.policy.online)
                try:
                    result = self._invoke(ticket.op, ticket.parameters, caller, run_id=run_id, ticket=ticket,
                                          authority=authority, secrets=secrets)
                finally:
                    self.tickets.release(authority)
                    secrets.clear()
            return {"ticket_id": ticket.id, "op": ticket.op, "confirmed_by": decision.channel, "result": result}
        except BaseException as exc:
            error = exc
            if began and ticket.state == "committing":
                self.tickets.void(ticket, f"commit failed ({type(exc).__name__})")
            raise
        finally:
            self._journal(caller, COMMIT_OP, {"ticket_id": ticket_id if isinstance(ticket_id, str) else None},
                          ticket.effect if ticket else Effect.PHYSICAL.value, True, error, started, run_id,
                          ticket.id if ticket else None)

    async def invoke_async(self, op_name: str, args: dict | None, caller: Caller, **options) -> Any:
        """``invoke`` on a worker thread, keeping the event loop responsive."""
        return await anyio.to_thread.run_sync(
            functools.partial(self.invoke, op_name, args, caller, **options), limiter=self.limiter,
        )

    async def commit_async(self, ticket_id: Any, caller: Caller, *, confirm_async=None,
                           run_id: str | None = None) -> dict:
        """``commit`` on a worker thread, outside the call limiter.

        The confirmation (``confirm_async(ticket)``, awaited on the event loop)
        can take minutes, so the commit does not hold the limiter that other
        tool calls queue on; execution still takes the dispatcher lock.
        """
        confirm = None
        if confirm_async is not None:
            def confirm(ticket):
                return anyio.from_thread.run(confirm_async, ticket)
        return await anyio.to_thread.run_sync(
            functools.partial(self.commit, ticket_id, caller, confirm=confirm, run_id=run_id))

    @staticmethod
    def structured(exc: BaseException) -> dict:
        """A JSON-ready error for any exception."""
        if isinstance(exc, OperationError):
            return exc.to_dict()
        return {"code": "failed", "op": None, "message": f"{type(exc).__name__}: {exc}"}

