"""Python stub text and the worker manifest, generated from the operation registry.

One stub module per script namespace (``ce``, ``rc``, ``plc``, ``modbus``,
``sim``, ``session``, ``ws``). Sub-namespaces render as classes, so
``ce.variables.list`` appears as ``def list(...)`` inside ``class variables``
of module ``ce``. Each function shows its typed signature, return type,
docstring, effect and classic tool name. Generation is deterministic: the
same registry gives the same text, and ``docs/API.md`` is checked against it.

Handles: a handle type wraps the value an operation takes as its first
parameter. ``rc.project_at(path)`` returns an ``RcProject`` whose methods are
the RemoteConnect project operations with that path filled in; the flat
functions work the same way.
"""

from __future__ import annotations

import inspect
import keyword
import types
import typing
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Annotated, Any

from ..core.paths import PathArg, XmlArg
from ..core.registry import TICKETED_EFFECTS, Effect, Operation, Registry

SCRIPT_NAMESPACES = ("ce", "rc", "plc", "modbus", "sim", "session", "ws")

NAMESPACE_SUMMARIES = {
    "ce": "EcoStruxure Control Expert / SCADAPack logic projects in the PServer session: project, variables, "
          "logic sections, build, XML, hardware, DTMs, networks and animation tables.",
    "rc": "SCADAPack RemoteConnect project bundles (PRJ/STU/STA): inspect, audit, configuration export and "
          "copies, bulk-edit workbooks, parameter CSVs, logic builds and online plans.",
    "plc": "Control Expert online connection to a PLC or the simulator: setup, connect, state; transfer and "
           "run/stop commands are plan-only.",
    "modbus": "Modbus TCP live values: connect, status, read tags; writes are plan-only.",
    "sim": "The local Control Expert PLC simulator: start and stop are plan-only.",
    "session": "Server capabilities and session status.",
    "ws": "Workspace data kept between runs: save_json, load_json, list, append_rows, read_rows.",
}

EFFECT_MEANING = {
    Effect.READ: "reads only",
    Effect.SESSION: "opens or closes the in-memory application",
    Effect.EDIT_COPY: "writes a new output file; sources untouched",
    Effect.EDIT_SESSION: "changes the open application, unsaved",
    Effect.SAVE: "writes the open application to disk",
    Effect.ONLINE_READ: "talks to a PLC, simulator or Modbus server without changing it",
    Effect.SIMULATOR: "starts or stops the simulator",
    Effect.PHYSICAL: "changes a controller or its process",
}

PRELUDE = '''\
# Types used below. Paths are plain strings checked by the server against its
# read roots (ReadPath) or write roots (WritePath); XmlText is inline XML.
ReadPath = str
WritePath = str
XmlFilePath = str
XmlText = str
'''


@dataclass(frozen=True)
class HandleSpec:
    """A handle type: operations whose first parameter is the handle become its methods."""

    name: str
    factory: str          # worker-side constructor, e.g. rc.project_at
    namespaces: tuple[str, ...]
    parameters: tuple[str, ...]
    doc: str

    def first_parameter(self, op: Operation) -> str | None:
        if not any(op.namespace == ns or op.namespace.startswith(ns + ".") for ns in self.namespaces):
            return None
        parameters = list(op.signature.parameters.values())
        if not parameters or parameters[0].name not in self.parameters:
            return None
        marker = op.markers.get(parameters[0].name)
        if not isinstance(marker, PathArg) or marker.write:
            return None
        return parameters[0].name


HANDLES = (
    HandleSpec(
        name="RcProject", factory="rc.project_at",
        namespaces=("rc.project", "rc.config", "rc.logic", "rc.online"),
        parameters=("path", "source_path", "project_path"),
        doc="A RemoteConnect project bundle (PRJ/STU/STA path). Methods call the rc operation with the path "
            "filled in: p = rc.project_at(path); p.inventory() is rc.config.inventory(path=path).",
    ),
)


def plan_only(op: Operation) -> bool:
    """Scripts may only plan these (PHYSICAL, SIMULATOR) operations."""
    return op.effect in TICKETED_EFFECTS


def top_namespace(op: Operation) -> str:
    return op.name.split(".", 1)[0]


# ----------------------------------------------------------------- types


def type_text(annotation: Any) -> str:
    """Readable Python text for an annotation."""
    if annotation is inspect.Parameter.empty or annotation is inspect.Signature.empty:
        return "Any"
    if annotation is None or annotation is type(None):
        return "None"
    if annotation is Any:
        return "Any"
    origin = typing.get_origin(annotation)
    if origin is Annotated:
        base, *metadata = typing.get_args(annotation)
        for item in metadata:
            if isinstance(item, XmlArg):
                return "XmlText"
            if isinstance(item, PathArg):
                return "WritePath" if item.write else ("XmlFilePath" if item.xml_file else "ReadPath")
        return type_text(base)
    if origin in (typing.Union, types.UnionType):
        return " | ".join(type_text(member) for member in typing.get_args(annotation))
    if origin is not None:
        arguments = typing.get_args(annotation)
        name = getattr(origin, "__name__", str(origin))
        return f"{name}[{', '.join(type_text(argument) for argument in arguments)}]" if arguments else name
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation).replace("typing.", "")


def models_in(annotation: Any, found: dict[str, type] | None = None) -> dict[str, type]:
    """Every TypedDict referenced by an annotation, nested ones included."""
    found = {} if found is None else found
    if typing.is_typeddict(annotation):
        if annotation.__name__ not in found:
            found[annotation.__name__] = annotation
            for hint in typing.get_type_hints(annotation).values():
                models_in(hint, found)
        return found
    for argument in typing.get_args(annotation):
        models_in(argument, found)
    return found


def model_stub(model: type) -> str:
    total = "" if model.__total__ else ", total=False"
    lines = [f"class {model.__name__}(TypedDict{total}):"]
    doc = inspect.getdoc(model)
    if doc and doc != inspect.getdoc(dict) and "TypedDict" not in doc.split("\n")[0]:
        lines.append(f'    """{doc}"""')
    for key, hint in typing.get_type_hints(model).items():
        lines.append(f"    {key}: {type_text(hint)}")
    return "\n".join(lines)


# ----------------------------------------------------------------- functions


def _identifier(name: str) -> str:
    return name + "_" if keyword.iskeyword(name) else name


def signature_text(op: Operation, *, skip_first: bool = False) -> str:
    parts = []
    for index, parameter in enumerate(op.signature.parameters.values()):
        if skip_first and index == 0:
            continue
        text = f"{parameter.name}: {type_text(parameter.annotation)}"
        if parameter.default is not inspect.Parameter.empty:
            text += f" = {parameter.default!r}"
        parts.append(text)
    return f"({', '.join(parts)}) -> {type_text(op.returns)}"


def effect_line(op: Operation, registry: Registry | None = None) -> str:
    text = f"Effect: {op.effect.name} ({EFFECT_MEANING[op.effect]})"
    if op.mutation:
        text += "; mutation"
    if op.min_profile != "inspect":
        text += f"; needs the {op.min_profile} profile"
    if op.classic:
        text += f"; classic tool {op.tool_name}"
    return text + "."


def plan_line(op: Operation) -> str:
    planner = f"call {op.planner}(...)" if op.planner else "call its plan_* operation"
    return (f"PLAN ONLY: a script cannot run this. {planner} to get a ticket, put the ticket id in result, "
            "and ask the user to commit it with the commit_ticket tool.")


def _docstring(lines: list[str], indent: str) -> list[str]:
    text = "\n".join(lines).replace('"""', "'''").rstrip()
    body = [indent + '"""' + text.split("\n")[0]]
    body += [(indent + line) if line.strip() else "" for line in text.split("\n")[1:]]
    if len(body) == 1:
        body[0] += '"""'
    else:
        body.append(indent + '"""')
    return body


def function_stub(op: Operation, *, indent: str = "", name: str | None = None, skip_first: bool = False) -> str:
    """One operation as a typed function with its docstring and effect."""
    name = _identifier(name or op.name.rpartition(".")[2])
    doc = [op.doc or op.summary, "", f"{op.name}. {effect_line(op)}"]
    if plan_only(op):
        doc.append(plan_line(op))
    lines = [f"{indent}def {name}{signature_text(op, skip_first=skip_first)}:"]
    lines += _docstring(doc, indent + "    ")
    return "\n".join(lines)


# ----------------------------------------------------------------- modules


def _group(ops: list[Operation], top: str) -> dict[tuple[str, ...], list[Operation]]:
    groups: dict[tuple[str, ...], list[Operation]] = {}
    for op in ops:
        path = tuple(op.namespace.split(".")[1:]) if op.namespace != top else ()
        groups.setdefault(path, []).append(op)
    return groups


def handle_methods(spec: HandleSpec, ops: Iterable[Operation]) -> dict[str, tuple[Operation, str]]:
    """Method name -> (operation, the parameter the handle fills) for one handle type."""
    chosen = [(op, spec.first_parameter(op)) for op in ops]
    chosen = [(op, parameter) for op, parameter in chosen if parameter]
    leaves = [op.name.rpartition(".")[2] for op, _ in chosen]
    methods = {}
    for op, parameter in sorted(chosen, key=lambda item: item[0].name):
        leaf = op.name.rpartition(".")[2]
        if leaves.count(leaf) > 1:
            leaf = f"{op.namespace.rpartition('.')[2]}_{leaf}"
        methods[leaf] = (op, parameter)
    return methods


def handle_stub(spec: HandleSpec, ops: Iterable[Operation]) -> str:
    methods = handle_methods(spec, ops)
    if not methods:
        return ""
    lines = [f"class {spec.name}:", f'    """{spec.doc}"""', "", "    path: str", ""]
    for name, (op, _) in methods.items():
        lines.append(function_stub(op, indent="    ", name=name, skip_first=True)
                     .replace(f"def {_identifier(name)}(", f"def {_identifier(name)}(self, ", 1)
                     .replace("(self, ) ->", "(self) ->"))
        lines.append("")
    factory = spec.factory.rpartition(".")[2]
    lines.append(f"def {factory}(path: ReadPath) -> {spec.name}:")
    lines.append(f'    """Return a {spec.name} handle for path. No server call is made until a method runs."""')
    return "\n".join(lines).rstrip()


def module_stub(top: str, ops: list[Operation]) -> str:
    """The stub text of one top-level namespace."""
    ops = sorted(ops, key=lambda op: op.name)
    models: dict[str, type] = {}
    for op in ops:
        models_in(op.returns, models)
    lines = [f'"""{top}: {NAMESPACE_SUMMARIES.get(top, "")}"""'.replace(': """', '"""'), "",
             "from typing import Any, TypedDict", "", PRELUDE]
    if models:
        for model_name in sorted(models):
            lines += [model_stub(models[model_name]), ""]
    groups = _group(ops, top)
    for path in sorted(groups):
        if not path:
            for op in groups[path]:
                lines += [function_stub(op), ""]
            continue
        # Namespaces are at most two levels deep (ce.variables), so one class per group.
        qualified = ".".join(path)
        lines.append(f"class {qualified.replace('.', '_')}:")
        lines.append(f'    """{top}.{qualified}: call as {top}.{qualified}.<name>(...)"""')
        lines.append("")
        for op in groups[path]:
            lines += [function_stub(op, indent="    "), ""]
    for spec in HANDLES:
        if spec.factory.split(".", 1)[0] == top:
            text = handle_stub(spec, ops)
            if text:
                lines += [text, ""]
    return "\n".join(lines).rstrip() + "\n"


def script_operations(registry: Registry, allowed: Callable[[Operation], bool] | None = None) -> list[Operation]:
    """Operations a script can see: in a script namespace and permitted by ``allowed``."""
    ops = []
    for op in registry:
        if top_namespace(op) not in SCRIPT_NAMESPACES:
            continue
        if allowed is not None and not allowed(op):
            continue
        ops.append(op)
    return ops


def generate(registry: Registry, allowed: Callable[[Operation], bool] | None = None) -> dict[str, str]:
    """Stub text per top-level namespace, for the operations ``allowed`` admits."""
    by_top: dict[str, list[Operation]] = {}
    for op in script_operations(registry, allowed):
        by_top.setdefault(top_namespace(op), []).append(op)
    return {top: module_stub(top, by_top[top]) for top in SCRIPT_NAMESPACES if top in by_top}


def manifest(registry: Registry, allowed: Callable[[Operation], bool] | None = None) -> dict:
    """What the worker needs to build its proxies: parameter order, plan-only flags, handles."""
    ops = script_operations(registry, allowed)
    return {
        "namespaces": list(SCRIPT_NAMESPACES),
        "ops": {op.name: {"params": list(op.signature.parameters), "plan_only": plan_only(op),
                          "planner": op.planner, "effect": op.effect.name, "summary": op.summary[:160]}
                for op in ops},
        "handles": {spec.name: {"factory": spec.factory,
                                "methods": {name: [op.name, parameter]
                                            for name, (op, parameter) in handle_methods(spec, ops).items()}}
                    for spec in HANDLES},
    }
