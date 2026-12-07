"""The code-mode script worker: runs one script in a plain child process.

Standard library only. This module must never import pywin32, comtypes,
pymodbus, the native bridge, or the package's ``pserver``, ``products``,
``fieldbus``, ``api``, ``core`` or ``mcp`` modules; a test inspects
``sys.modules`` in a live worker and a lint test checks the imports.

Protocol: newline-delimited JSON-RPC 2.0 over stdin/stdout.

* host -> worker, first line: ``{"method": "run", "params": {code, manifest, scratch, stdout_limit}}``
* worker -> host: ``{"id": n, "method": "call", "params": {"op", "args"}}`` for every API call;
  the host answers ``{"id": n, "result": ...}`` or ``{"id": n, "error": {code, message, data}}``
* worker -> host, last line: ``{"method": "done", "params": {ok, result, stdout, stdout_total, error}}``

The script's top-level code runs with the namespaces ``ce, rc, plc, modbus,
sim, session, ws`` pre-imported as proxies. It sets ``result`` and may print.
"""

from __future__ import annotations

import builtins
import difflib
import io
import json
import os
import sys
import traceback

SCRIPT_FILENAME = "<script>"
DEFAULT_STDOUT_LIMIT = 1_000_000


# ----------------------------------------------------------------- errors seen by scripts


class ApiError(Exception):
    """An API call failed. ``code``, ``op`` and ``details`` describe why."""

    code = "operation_error"

    def __init__(self, message: str, *, code: str | None = None, op: str | None = None,
                 details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.op = op
        self.details = details or {}


class PolicyDenied(ApiError):
    """The profile, the script rules or a filesystem boundary refused the call."""

    code = "policy_denied"


class InvalidArguments(ApiError):
    code = "invalid_arguments"


class UnknownOperation(ApiError, AttributeError):
    code = "unknown_operation"


class OperationFailed(ApiError):
    code = "failed"


class LimitExceeded(ApiError):
    """The run's operation limit or mutation budget is spent; no further calls run."""

    code = "limit_exceeded"


for _cls in (ApiError, PolicyDenied, InvalidArguments, UnknownOperation, OperationFailed, LimitExceeded):
    _cls.__module__ = "api"

ERRORS = {cls.code: cls for cls in (PolicyDenied, InvalidArguments, UnknownOperation, OperationFailed,
                                    LimitExceeded)}
ERRORS["confirmation_declined"] = PolicyDenied


# ----------------------------------------------------------------- protocol


class Channel:
    """The JSON-RPC pipe to the host, held privately (scripts get a captured stdout)."""

    def __init__(self, reader, writer, keep=()) -> None:
        self._reader = reader
        self._writer = writer
        # The original text wrappers own the pipe buffers; dropping them would close the pipes.
        self._keep = tuple(keep)
        self._next = 1

    def send(self, message: dict) -> None:
        message = {"jsonrpc": "2.0", **message}
        data = json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n"
        self._writer.write(data.encode("ascii"))
        self._writer.flush()

    def receive(self) -> dict:
        line = self._reader.readline()
        if not line:
            raise SystemExit(3)  # host went away
        return json.loads(line.decode("utf-8"))

    def call(self, op: str, args: dict):
        try:
            json.dumps(args)
        except (TypeError, ValueError) as exc:
            raise InvalidArguments(f"{op}: arguments must be JSON-serialisable ({exc})", op=op) from None
        request_id = self._next
        self._next += 1
        self.send({"id": request_id, "method": "call", "params": {"op": op, "args": args}})
        while True:
            reply = self.receive()
            if reply.get("id") == request_id:
                break
        if "error" in reply:
            error = reply["error"] or {}
            data = error.get("data") or {}
            kind = ERRORS.get(data.get("code"), ApiError)
            raise kind(error.get("message", "operation failed"), code=data.get("code"), op=data.get("op") or op,
                       details=data.get("details"))
        return reply.get("result")


# ----------------------------------------------------------------- proxies


def _nearest(name: str, candidates) -> list[str]:
    return difflib.get_close_matches(name, list(candidates), n=3, cutoff=0.5)


class Operation:
    """A callable proxy for one API operation: positional or keyword arguments."""

    __slots__ = ("_channel", "_name", "_params", "_spec")

    def __init__(self, channel: Channel, name: str, spec: dict) -> None:
        self._channel = channel
        self._name = name
        self._spec = spec
        self._params = list(spec.get("params", []))

    def __call__(self, *args, **kwargs):
        if len(args) > len(self._params):
            raise TypeError(f"{self._name}() takes at most {len(self._params)} positional arguments "
                            f"({', '.join(self._params) or 'none'})")
        arguments = dict(zip(self._params, args))
        for key, value in kwargs.items():
            if key in arguments:
                raise TypeError(f"{self._name}() got multiple values for argument {key!r}")
            arguments[key] = value
        return self._channel.call(self._name, arguments)

    def __repr__(self) -> str:
        flag = " (plan only)" if self._spec.get("plan_only") else ""
        return f"<operation {self._name}({', '.join(self._params)}){flag}>"

    @property
    def __doc__(self):  # noqa: D401 - help(ce.variables.list) shows the summary
        return self._spec.get("summary", "")


class Namespace:
    """A proxy for ``ce``, ``ce.variables`` and so on."""

    def __init__(self, path: str) -> None:
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_members", {})

    def _add(self, name: str, value) -> None:
        self._members[name] = value

    def __getattr__(self, name: str):
        members = object.__getattribute__(self, "_members")
        if name in members:
            return members[name]
        if name.startswith("__"):
            raise AttributeError(name)
        path = object.__getattribute__(self, "_path")
        hints = _nearest(name, members)
        hint = f" Did you mean: {', '.join(f'{path}.{h}' for h in hints)}?" if hints else ""
        raise UnknownOperation(f"{path} has no member {name!r}.{hint} Use search_api or describe_api "
                               f"to list what {path} offers in this profile.", op=f"{path}.{name}",
                               details={"suggestions": [f"{path}.{h}" for h in hints]})

    def __setattr__(self, name, value):
        raise AttributeError("API namespaces are read-only")

    def __dir__(self):
        return sorted(self._members)

    def __repr__(self) -> str:
        return f"<namespace {self._path}: {', '.join(sorted(self._members))}>"


def _handle_class(name: str, spec: dict, operations: dict):
    methods = {}
    for method, (op_name, parameter) in spec.get("methods", {}).items():
        operation = operations.get(op_name)
        if operation is None:
            continue

        def bound(self, *args, _operation=operation, _parameter=parameter, **kwargs):
            remaining = [p for p in _operation._params if p != _parameter]
            if len(args) > len(remaining):
                raise TypeError(f"{_operation._name}() takes at most {len(remaining)} positional arguments")
            arguments = dict(zip(remaining, args))
            arguments.update(kwargs)
            arguments[_parameter] = self.path
            return _operation(**arguments)

        bound.__name__ = method
        bound.__doc__ = operation.__doc__
        methods[method] = bound

    def __init__(self, path):
        if not isinstance(path, str) or not path:
            raise TypeError(f"{name} needs a path string")
        self.path = path

    def __repr__(self):
        return f"{name}({self.path!r})"

    def __getattr__(self, attribute):
        hints = _nearest(attribute, methods)
        hint = f" Did you mean: {', '.join(hints)}?" if hints else ""
        raise AttributeError(f"{name} has no method {attribute!r}.{hint}")

    return type(name, (), {"__init__": __init__, "__repr__": __repr__, "__getattr__": __getattr__,
                           "__slots__": ("path",), **methods})


def build_namespaces(channel: Channel, manifest: dict) -> dict:
    roots: dict[str, Namespace] = {name: Namespace(name) for name in manifest.get("namespaces", [])}
    operations: dict[str, Operation] = {}
    for op_name, spec in sorted(manifest.get("ops", {}).items()):
        parts = op_name.split(".")
        if parts[0] not in roots:
            continue
        node = roots[parts[0]]
        for depth in range(1, len(parts) - 1):
            child = node._members.get(parts[depth])
            if not isinstance(child, Namespace):
                child = Namespace(".".join(parts[: depth + 1]))
                node._add(parts[depth], child)
            node = child
        operation = Operation(channel, op_name, spec)
        operations[op_name] = operation
        node._add(parts[-1], operation)
    for handle, spec in manifest.get("handles", {}).items():
        factory = spec.get("factory", "")
        top, _, leaf = factory.partition(".")
        if top in roots and leaf and spec.get("methods"):
            roots[top]._add(leaf, _handle_class(handle, spec, operations))
    return roots


# ----------------------------------------------------------------- execution


class Capture(io.TextIOBase):
    """Bounded stdout/stderr capture for the script."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.size = 0
        self.total = 0

    def writable(self) -> bool:
        return True

    def write(self, text) -> int:
        text = str(text)
        self.total += len(text)
        room = self.limit - self.size
        if room > 0:
            piece = text[:room]
            self.parts.append(piece)
            self.size += len(piece)
        return len(text)

    def getvalue(self) -> str:
        return "".join(self.parts)


def _script_traceback(exc: BaseException, source: str) -> tuple[str, int | None]:
    lines = source.splitlines()
    frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == SCRIPT_FILENAME]
    out = []
    for frame in frames:
        text = lines[frame.lineno - 1].strip() if frame.lineno and 0 < frame.lineno <= len(lines) else ""
        where = "<module>" if frame.name == "<module>" else frame.name
        out.append(f"  line {frame.lineno}, in {where}\n    {text}")
    if isinstance(exc, SyntaxError) and exc.filename == SCRIPT_FILENAME:
        out.append(f"  line {exc.lineno}\n    {(exc.text or '').strip()}")
    if isinstance(exc, SyntaxError):
        summary = "".join(traceback.format_exception_only(type(exc), exc)).strip().splitlines()[-1]
    else:
        summary = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    line = frames[-1].lineno if frames else getattr(exc, "lineno", None)
    return ("Traceback (script frames only):\n" + "\n".join(out) + "\n" + summary).strip(), line


def _hints(exc: BaseException, namespaces: dict) -> list[str]:
    if isinstance(exc, ApiError):
        return list((exc.details or {}).get("suggestions", []))
    if isinstance(exc, NameError) and getattr(exc, "name", None):
        return _nearest(exc.name, list(namespaces) + ["result", "print"])
    return []


def run(params: dict, channel: Channel) -> dict:
    code = params.get("code", "")
    scratch = params.get("scratch") or os.getcwd()
    capture = Capture(int(params.get("stdout_limit") or DEFAULT_STDOUT_LIMIT))
    namespaces = build_namespaces(channel, params.get("manifest") or {})
    script_globals = {"__name__": "__script__", "__builtins__": builtins, "result": None,
                      "ApiError": ApiError, "PolicyDenied": PolicyDenied, "InvalidArguments": InvalidArguments,
                      "UnknownOperation": UnknownOperation, "OperationFailed": OperationFailed,
                      "LimitExceeded": LimitExceeded, "SCRATCH": scratch, **namespaces}
    sys.stdout = sys.stderr = sys.__stdout__ = sys.__stderr__ = capture
    error = None
    ok = True
    try:
        compiled = compile(code, SCRIPT_FILENAME, "exec")
        exec(compiled, script_globals)
    except BaseException as exc:  # noqa: BLE001 - everything is reported to the host
        ok = False
        trace, line = _script_traceback(exc, code)
        error = {"type": type(exc).__name__, "message": str(exc), "traceback": trace, "line": line,
                 "hints": _hints(exc, namespaces)}
        if isinstance(exc, ApiError):
            error.update({"code": exc.code, "op": exc.op})
    result = script_globals.get("result")
    if ok:
        try:
            json.dumps(result)
        except (TypeError, ValueError) as exc:
            ok = False
            error = {"type": "TypeError", "message": f"result is not JSON-serialisable: {exc}",
                     "traceback": "", "line": None, "hints": ["Convert the value to dict, list, str or numbers."]}
            result = None
    else:
        try:
            json.dumps(result)
        except (TypeError, ValueError):
            result = None
    return {"ok": ok, "result": result, "stdout": capture.getvalue(), "stdout_total": capture.total,
            "error": error}


def main() -> None:
    reader = sys.stdin.buffer
    writer = sys.stdout.buffer
    channel = Channel(reader, writer, keep=(sys.stdin, sys.stdout, sys.stderr))
    first = channel.receive()
    if first.get("method") != "run":
        channel.send({"method": "done", "params": {"ok": False, "result": None, "stdout": "", "stdout_total": 0,
                                                   "error": {"type": "ProtocolError", "message": "expected run"}}})
        return
    params = first.get("params") or {}
    if params.get("probe"):
        # Import-hygiene check: report what this interpreter has loaded, then stop.
        channel.send({"method": "done", "params": {"ok": True, "result": sorted(sys.modules), "stdout": "",
                                                   "stdout_total": 0, "error": None}})
        return
    outcome = run(params, channel)
    channel.send({"method": "done", "params": outcome})


if __name__ == "__main__":
    main()
