"""The operation registry: one source of truth for every operation.

Operations are plain functions in ``api/`` decorated with ``@operation``. The
first parameter receives the operation context (hidden from callers); the
rest are the public arguments, except one optional parameter annotated
``RunContext``, which the dispatcher injects per call and no schema shows. Classic MCP tools, code-mode stubs, the search
index and docs/OPERATIONS.md are all generated from this registry.
"""

from __future__ import annotations

import difflib
import inspect
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .errors import RegistrationError, UnknownOperationError
from .paths import Marker, typed_arguments
from .run_context import RunContext


class Effect(Enum):
    """What an operation can change. Every operation declares exactly one."""

    READ = "read"                  # inspect files or the open session; no change
    SESSION = "session"            # open, close or create the in-memory application
    EDIT_COPY = "edit_copy"        # write a new output file; sources untouched
    EDIT_SESSION = "edit_session"  # change the open application (unsaved)
    SAVE = "save"                  # write the open application to disk
    ONLINE_READ = "online_read"    # talk to a PLC, simulator or Modbus server without changing it
    SIMULATOR = "simulator"        # start or stop the local PLC simulator
    PHYSICAL = "physical"          # change a controller or its process


MUTATING_EFFECTS = frozenset({Effect.EDIT_COPY, Effect.EDIT_SESSION, Effect.SAVE, Effect.PHYSICAL})
ONLINE_EFFECTS = frozenset({Effect.ONLINE_READ, Effect.SIMULATOR, Effect.PHYSICAL})
# Effects that run only through a confirmed ticket (core/tickets.py).
TICKETED_EFFECTS = frozenset({Effect.PHYSICAL, Effect.SIMULATOR})

# Profiles in increasing order of reach.
PROFILES = ("inspect", "offline", "full")

# The least profile an effect needs when an operation does not raise it.
DEFAULT_MIN_PROFILE = {
    Effect.READ: "inspect",
    Effect.SESSION: "inspect",
    Effect.EDIT_COPY: "offline",
    Effect.EDIT_SESSION: "offline",
    Effect.SAVE: "offline",
    Effect.ONLINE_READ: "full",
    Effect.SIMULATOR: "full",
    Effect.PHYSICAL: "full",
}

_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_TOOL = re.compile(r"^[a-z][a-z0-9_]*$")
_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


@dataclass(frozen=True, eq=False)
class Operation:
    """One registered operation."""

    name: str
    effect: Effect
    function: Callable
    namespace: str
    summary: str
    doc: str
    tool: str | None
    min_profile: str
    signature: inspect.Signature  # public parameters only (no context)
    returns: Any
    markers: dict[str, Marker] = field(default_factory=dict)
    # Called by the dispatcher after path checks: guard(context, arguments, policy).
    guard: Callable | None = None
    takes_context: bool = True
    # The hidden parameter that receives the per-request RunContext, if any.
    run_parameter: str | None = None
    # For a ticketed operation: the plan operation that creates its ticket. Its
    # classic tool then plans and commits in one call (with confirmation).
    planner: str | None = None
    # False for operations reachable only through commit_ticket (no classic tool).
    classic: bool = True

    @property
    def tool_name(self) -> str:
        """The classic MCP tool name."""
        return self.tool or self.name.replace(".", "_")

    @property
    def mutation(self) -> bool:
        return self.effect in MUTATING_EFFECTS

    @property
    def hints(self) -> dict[str, Any]:
        """Public parameter annotations plus ``return``, as typing would report."""
        hints = {
            name: parameter.annotation for name, parameter in self.signature.parameters.items()
            if parameter.annotation is not inspect.Parameter.empty
        }
        if self.returns is not inspect.Signature.empty:
            hints["return"] = self.returns
        return hints

    def call(self, context: Any, arguments: dict, run: RunContext | None = None) -> Any:
        if self.run_parameter is not None:
            arguments = {**arguments, self.run_parameter: run}
        if self.takes_context:
            return self.function(context, **arguments)
        return self.function(**arguments)

    def describe(self) -> dict:
        return {
            "name": self.name,
            "tool": self.tool_name,
            "effect": self.effect.value,
            "min_profile": self.min_profile,
            "mutation": self.mutation,
            "summary": self.summary,
            "signature": str(self.signature),
        }


def make_operation(
    function: Callable,
    name: str,
    effect: Effect,
    *,
    tool: str | None = None,
    namespace: str | None = None,
    summary: str | None = None,
    min_profile: str | None = None,
    guard: Callable | None = None,
    takes_context: bool = True,
    require_doc: bool = True,
    planner: str | None = None,
    classic: bool = True,
) -> Operation:
    """Validate a definition and build its ``Operation``. Fails closed."""
    if not isinstance(effect, Effect):
        raise RegistrationError(f"Operation {name!r} must declare an Effect, not {effect!r}")
    if not isinstance(name, str) or not _NAME.match(name):
        raise RegistrationError(f"Operation name {name!r} must be dotted lower-case, e.g. 'ce.variables.list'")
    if tool is not None and not _TOOL.match(tool):
        raise RegistrationError(f"Tool name {tool!r} of {name} is not a valid identifier")
    floor = min_profile or DEFAULT_MIN_PROFILE[effect]
    if floor not in PROFILES:
        raise RegistrationError(f"min_profile of {name} must be one of {PROFILES}")
    if PROFILES.index(floor) < PROFILES.index(DEFAULT_MIN_PROFILE[effect]):
        raise RegistrationError(f"{name}: min_profile cannot be lower than its effect allows")
    if not callable(function):
        raise RegistrationError(f"Operation {name} is not callable")
    if planner is not None and effect not in TICKETED_EFFECTS:
        raise RegistrationError(f"{name}: only PHYSICAL or SIMULATOR operations name a planner")
    full = inspect.signature(function, eval_str=True)
    parameters = list(full.parameters.values())
    if takes_context:
        if not parameters:
            raise RegistrationError(f"Operation {name} must take the context as its first parameter")
        parameters = parameters[1:]
    run_parameters = [parameter.name for parameter in parameters if parameter.annotation is RunContext]
    if len(run_parameters) > 1:
        raise RegistrationError(f"Operation {name} may declare at most one RunContext parameter")
    run_parameter = run_parameters[0] if run_parameters else None
    parameters = [parameter for parameter in parameters if parameter.name != run_parameter]
    for parameter in parameters:
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD, parameter.POSITIONAL_ONLY):
            raise RegistrationError(f"Operation {name} must use named parameters only")
    public = full.replace(parameters=parameters)
    doc = inspect.getdoc(function) or ""
    if not doc and require_doc:
        raise RegistrationError(f"Operation {name} needs a docstring")
    return Operation(
        name=name,
        effect=effect,
        function=function,
        namespace=namespace or name.rpartition(".")[0],
        summary=summary or doc.split("\n\n")[0].replace("\n", " ").strip(),
        doc=doc,
        tool=tool,
        min_profile=floor,
        signature=public,
        returns=full.return_annotation,
        markers=typed_arguments(public),
        guard=guard,
        takes_context=takes_context,
        run_parameter=run_parameter,
        planner=planner,
        classic=classic,
    )


class Registry:
    """Operations by qualified name and by classic tool name."""

    def __init__(self) -> None:
        self._operations: dict[str, Operation] = {}
        self._tools: dict[str, Operation] = {}

    def register(self, op: Operation) -> Operation:
        if op.name in self._operations:
            raise RegistrationError(f"Duplicate operation name: {op.name}")
        if op.tool_name in self._tools:
            raise RegistrationError(
                f"Duplicate tool name {op.tool_name} ({op.name} and {self._tools[op.tool_name].name})"
            )
        self._operations[op.name] = op
        self._tools[op.tool_name] = op
        return op

    def overlay(self) -> "Registry":
        """A copy that can take extra operations without changing this one."""
        copy = Registry()
        copy._operations = dict(self._operations)
        copy._tools = dict(self._tools)
        return copy

    def __iter__(self) -> Iterator[Operation]:
        return iter(sorted(self._operations.values(), key=lambda op: op.name))

    def __len__(self) -> int:
        return len(self._operations)

    def __contains__(self, name: str) -> bool:
        return name in self._operations or name in self._tools

    def get(self, name: str) -> Operation:
        """Look up by qualified name or legacy tool name."""
        op = self._operations.get(name) or self._tools.get(name)
        if op is None:
            raise UnknownOperationError(name, self.nearest(name))
        return op

    def by_tool(self, tool: str) -> Operation:
        op = self._tools.get(tool)
        if op is None:
            raise UnknownOperationError(tool, self.nearest(tool))
        return op

    def namespaces(self) -> list[str]:
        return sorted({op.namespace for op in self._operations.values()})

    def in_namespace(self, namespace: str) -> list[Operation]:
        """Operations in a namespace or any of its children."""
        prefix = namespace.rstrip(".") + "."
        return [op for op in self if op.namespace == namespace.rstrip(".") or op.name.startswith(prefix)]

    def nearest(self, name: str, limit: int = 5) -> list[str]:
        """The closest qualified names to a mistyped name or tool name."""
        candidates = list(self._operations) + list(self._tools)
        matches = difflib.get_close_matches(name, candidates, n=limit * 2, cutoff=0.5)
        if not matches:
            # Fall back to the last segment, so 'variables.lst' finds 'ce.variables.list'.
            tail = name.rpartition(".")[2]
            matches = [op.name for op in self if tail and tail in op.name]
        out: list[str] = []
        for match in matches:
            qualified = (self._operations.get(match) or self._tools[match]).name
            if qualified not in out:
                out.append(qualified)
        return out[:limit]

    def search(self, query: str, limit: int = 10) -> list[tuple[float, Operation]]:
        """Rank operations by simple token overlap with name, summary and docs."""
        terms = _tokens(query)
        if not terms:
            return []
        ranked = []
        for op in self:
            name_tokens = set(_tokens(op.name) + _tokens(op.tool_name))
            summary_tokens = set(_tokens(op.summary))
            doc_tokens = set(_tokens(op.doc))
            score = 0.0
            for term in terms:
                if term in name_tokens:
                    score += 3
                elif any(token.startswith(term) for token in name_tokens):
                    score += 1.5
                if term in summary_tokens:
                    score += 2
                if term in doc_tokens:
                    score += 1
            if score:
                ranked.append((score, op))
        ranked.sort(key=lambda item: (-item[0], item[1].name))
        return ranked[:limit]


REGISTRY = Registry()


def operation(
    name: str,
    effect: Effect,
    *,
    tool: str | None = None,
    namespace: str | None = None,
    summary: str | None = None,
    min_profile: str | None = None,
    guard: Callable | None = None,
    planner: str | None = None,
    classic: bool = True,
    registry: Registry | None = None,
):
    """Register a function as an operation. Invalid definitions fail at import.

    ``tool`` keeps a legacy classic tool name. ``min_profile`` raises the
    least profile above the effect's default (v0.20 exposed some reads and
    edits only in the full profile). ``guard(context, arguments, policy)``
    adds operation-specific preconditions the dispatcher runs before the body.
    A PHYSICAL or SIMULATOR operation runs only through a confirmed ticket;
    ``planner`` names the plan operation whose ticket it executes, so its
    classic tool can plan and commit in one call. ``classic=False`` keeps an
    operation off the classic tool surface (commit_ticket reaches it).
    """
    target = REGISTRY if registry is None else registry

    def decorate(function: Callable) -> Callable:
        op = make_operation(
            function, name, effect, tool=tool, namespace=namespace, summary=summary,
            min_profile=min_profile, guard=guard, planner=planner, classic=classic,
        )
        target.register(op)
        function.__semcp_operation__ = op
        return function

    return decorate
