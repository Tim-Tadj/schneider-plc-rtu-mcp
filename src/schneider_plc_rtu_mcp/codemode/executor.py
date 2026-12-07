"""run_script: execute one model-written script in a fresh child process.

The host side of code mode. Each run starts a new plain child interpreter
(``codemode/worker.py``), sends it the script and an API manifest, and
answers its API calls through
``Dispatcher.invoke(op, args, Caller.SCRIPT, run_id=...)``. There is no
operating-system sandbox: code mode runs inside the user's agent harness,
which governs what the process may do. The separate process exists so the
timeout can kill it and so a crashing script cannot take down the host's COM
session. The dispatcher and tickets are the safety boundary: a script can
never run a PHYSICAL or SIMULATOR operation or commit a ticket, whatever it
sends.

Limits per run: wall clock (default 120 s, at most 600 s; the worker is
killed at the deadline and nothing further is dispatched, while a host call
already in flight finishes), 500 operations, a mutation budget (default 200)
and 20 000 characters of stdout plus result in the reply (the rest stays in
the run directory).

Run log: ``<workspace>/.semcp/runs/<run_id>/`` holds ``script.py``,
``calls.jsonl``, ``result.json``, ``stdout.txt`` and the worker's
``scratch/`` directory.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from ..core.dispatcher import Caller
from ..core.errors import OperationError
from ..core.journal import digest_and_preview
from ..core.registry import Effect, Operation
from . import stubs

log = logging.getLogger(__name__)

WORKER_FLAG = "--script-worker"
MAX_CODE_CHARS = 200_000
WORKER_STDOUT_LIMIT = 1_000_000
STARTUP_GRACE_S = 15.0


@dataclass(frozen=True)
class Limits:
    timeout_s: float = 120.0
    max_timeout_s: float = 600.0
    max_operations: int = 500
    mutation_budget: int = 200
    output_chars: int = 20_000


class Executor(Protocol):
    """Anything that can run a script for code mode (a future pydantic-monty executor included)."""

    name: str

    def status(self) -> dict: ...

    def run(self, code: str, timeout_s: float | None = None) -> dict: ...


def _package_parent() -> Path:
    from .. import __file__ as package_init

    return Path(package_init).resolve().parent.parent


WORKER_BOOTSTRAP = ("import sys; sys.path.insert(0, {path!r}); "
                    "from schneider_plc_rtu_mcp.codemode.worker import main; main()")


def base_interpreter() -> str:
    """The real python.exe (a venv's python.exe is a launcher that starts a second process, which a kill
    of the launcher would leave running)."""
    candidate = getattr(sys, "_base_executable", None) or sys.executable
    path = Path(candidate)
    if path.name.lower() == "python.exe" and (Path(sys.base_prefix) / "python.exe").is_file():
        return str(Path(sys.base_prefix) / "python.exe")
    return str(path)


def frozen_worker_command() -> list[str]:
    """Packaged (PyInstaller) builds re-enter their own executable with ``--script-worker``.

    The frozen entry script must dispatch that flag to
    ``schneider_plc_rtu_mcp.codemode.worker.main`` before importing anything
    else, so the worker never loads the server, pywin32 or vendor code.
    """
    return [sys.executable, WORKER_FLAG]


def worker_command() -> list[str]:
    """How to start a worker: ``-I -S -B`` keeps site-packages, environment and bytecode writes out."""
    if getattr(sys, "frozen", False):
        return frozen_worker_command()
    return [base_interpreter(), "-I", "-S", "-B", "-c", WORKER_BOOTSTRAP.format(path=str(_package_parent()))]


def launch_worker(command: list[str], *, cwd: Path) -> subprocess.Popen:
    """Start a worker with binary stdin/stdout/stderr pipes and no console window."""
    environment = dict(os.environ)
    environment.update({"TEMP": str(cwd), "TMP": str(cwd)})
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=str(cwd), env=environment, creationflags=flags)


def stop_worker(process: subprocess.Popen) -> int | None:
    """Kill the worker (if still running), reap it and close its pipes."""
    try:
        process.kill()
    except OSError:
        pass
    try:
        code = process.wait(5)
    except subprocess.TimeoutExpired:
        code = None
    for stream in (process.stdin, process.stdout, process.stderr):
        try:
            stream.close()
        except (OSError, ValueError):
            pass
    return code


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{secrets.token_hex(4)}"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _error_payload(exc: BaseException) -> dict:
    if isinstance(exc, OperationError):
        data = exc.to_dict()
    else:
        data = {"code": "failed", "op": None, "message": f"{type(exc).__name__}: {exc}"}
    return {"code": -32000, "message": data["message"], "data": data}


class _Run:
    """Book-keeping for one run: counters, call list and files."""

    def __init__(self, run_id: str, directory: Path, limits: Limits) -> None:
        self.run_id = run_id
        self.directory = directory
        self.limits = limits
        self.calls: list[dict] = []
        self.mutations: list[dict] = []
        self.operations = 0
        self.mutating = 0
        self.stopped: str | None = None  # why no further calls are dispatched
        self.edited_session = False
        self._calls_file = (directory / "calls.jsonl").open("a", encoding="utf-8")

    def record(self, entry: dict) -> None:
        self.calls.append(entry)
        try:
            self._calls_file.write(_json(entry) + "\n")
            self._calls_file.flush()
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._calls_file.close()
        except OSError:
            pass


class SubprocessExecutor:
    """Runs each script in a fresh child interpreter."""

    name = "subprocess"

    def __init__(self, dispatcher, *, workspace: Path, context: Any = None, limits: Limits | None = None,
                 command: list[str] | None = None) -> None:
        self.dispatcher = dispatcher
        self.workspace = Path(workspace)
        self.context = context
        self.limits = limits or Limits()
        self.command = command
        self.last_run: dict | None = None

    # ------------------------------------------------------------ discovery

    @property
    def runs_directory(self) -> Path:
        return self.workspace / ".semcp" / "runs"

    def allowed(self, op: Operation) -> bool:
        """Visible to scripts: the profile permits it (plan-only operations included)."""
        return self.dispatcher.policy.allows(op)

    def manifest(self) -> dict:
        return stubs.manifest(self.dispatcher.registry, self.allowed)

    def status(self) -> dict:
        status = {"executor": self.name, "limits": asdict(self.limits), "runs": str(self.runs_directory)}
        if self.last_run:
            status["last_run"] = dict(self.last_run)
        return status

    # ------------------------------------------------------------ run

    def run(self, code: str, timeout_s: float | None = None) -> dict:
        if not isinstance(code, str) or not code.strip():
            return self._refusal("InvalidArguments", "code must be a non-empty Python script")
        if len(code) > MAX_CODE_CHARS:
            return self._refusal("InvalidArguments", f"code is limited to {MAX_CODE_CHARS} characters")
        try:
            timeout = float(self.limits.timeout_s if timeout_s is None else timeout_s)
        except (TypeError, ValueError):
            return self._refusal("InvalidArguments", "timeout_s must be a number of seconds")
        if not 1 <= timeout <= self.limits.max_timeout_s:
            return self._refusal("InvalidArguments", f"timeout_s must be between 1 and {self.limits.max_timeout_s:g}")

        run_id = new_run_id()
        directory = self.runs_directory / run_id
        scratch = directory / "scratch"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "script.py").write_text(code, encoding="utf-8")
        run = _Run(run_id, directory, self.limits)
        started = time.monotonic()
        outcome: dict | None = None
        failure: dict | None = None
        stderr_tail: collections.deque = collections.deque(maxlen=50)
        process = None
        timed_out = threading.Event()
        try:
            scratch.mkdir(parents=True, exist_ok=True)
            process = launch_worker(self.command or worker_command(), cwd=scratch)
            lines: queue.Queue = queue.Queue()
            threading.Thread(target=self._read_lines, args=(process.stdout, lines), daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(process.stderr, stderr_tail), daemon=True).start()
            watchdog = threading.Timer(timeout, lambda: (timed_out.set(), process.kill()))
            watchdog.daemon = True
            watchdog.start()
            try:
                self._send(process, {"method": "run", "params": {
                    "code": code, "manifest": self.manifest(), "scratch": str(scratch), "stdout_limit": WORKER_STDOUT_LIMIT}})
                outcome = self._serve(process, lines, run, started + timeout, timed_out)
            finally:
                watchdog.cancel()
        except OSError as exc:
            failure = {"type": "WorkerStartFailed", "message": f"{type(exc).__name__}: {exc}"}
        finally:
            exit_code = stop_worker(process) if process is not None else None
            run.close()

        elapsed = time.monotonic() - started
        if timed_out.is_set() and (outcome is None or not outcome.get("ok")):
            failure = {"type": "TimeoutError",
                       "message": f"The script exceeded timeout_s={timeout:g}; the worker was killed. "
                                  "Calls already dispatched completed; nothing further ran."}
            outcome = None
        if outcome is None and failure is None:
            failure = {"type": "WorkerExited",
                       "message": f"The worker stopped without a result (exit code {exit_code}).",
                       "stderr": "".join(stderr_tail)[-2000:]}
        return self._finish(run, code, outcome, failure, elapsed)

    # ------------------------------------------------------------ protocol

    @staticmethod
    def _send(process, message: dict) -> None:
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=True, default=str) + "\n"
        process.stdin.write(data.encode("ascii"))
        process.stdin.flush()

    @staticmethod
    def _read_lines(stream, lines: queue.Queue) -> None:
        try:
            for line in iter(stream.readline, b""):
                lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    @staticmethod
    def _read_stderr(stream, tail: collections.deque) -> None:
        try:
            for line in iter(stream.readline, b""):
                tail.append(line.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    def _serve(self, process, lines: queue.Queue, run: _Run, deadline: float, timed_out: threading.Event):
        stray: list[str] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or timed_out.is_set():
                timed_out.set()
                process.kill()
                return None
            try:
                line = lines.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            if line is None:
                return None
            try:
                message = json.loads(line.decode("utf-8"))
                if not isinstance(message, dict):
                    raise ValueError("not an object")
            except (ValueError, UnicodeDecodeError):
                stray.append(line.decode("utf-8", "replace"))
                continue
            method = message.get("method")
            if method == "done":
                outcome = dict(message.get("params") or {})
                if stray:
                    outcome["stdout"] = "".join(stray) + (outcome.get("stdout") or "")
                return outcome
            if method == "call" and "id" in message:
                reply = self._call(run, message.get("params") or {}, timed_out)
                if timed_out.is_set():
                    return None  # the worker is dead; nothing further is dispatched
                try:
                    self._send(process, {"id": message["id"], **reply})
                except OSError:
                    return None

    def _call(self, run: _Run, params: dict, timed_out: threading.Event) -> dict:
        op_name = params.get("op")
        args = params.get("args")
        started = time.perf_counter()
        op: Operation | None = None
        try:
            op = self.dispatcher.registry.get(op_name) if isinstance(op_name, str) else None
        except OperationError:
            op = None
        mutation = bool(op and op.mutation)
        entry = {"i": len(run.calls) + 1, "op": op.name if op else str(op_name),
                 "effect": op.effect.name if op else None, "mutation": mutation}
        refusal = None
        if run.stopped is None and run.operations >= run.limits.max_operations:
            run.stopped = f"the run reached its limit of {run.limits.max_operations} operations"
        if run.stopped is not None or timed_out.is_set():
            refusal = run.stopped or "the run timed out"
        elif mutation and run.mutating >= run.limits.mutation_budget:
            # Reads continue; further mutations are refused.
            refusal = f"the run spent its mutation budget of {run.limits.mutation_budget} mutating calls"
        if refusal is not None:
            entry.update({"ok": False, "ms": 0, "error": "limit_exceeded"})
            run.record(entry)
            if mutation:
                run.mutations.append({"i": entry["i"], "op": entry["op"], "effect": entry["effect"], "ok": False,
                                      "args": "not dispatched"})
            message = f"Not dispatched: {refusal}."
            return {"error": {"code": -32001, "message": message,
                              "data": {"code": "limit_exceeded", "op": entry["op"], "message": message}}}
        run.operations += 1
        if mutation:
            run.mutating += 1
        if op is not None and op.effect is Effect.EDIT_SESSION:
            run.edited_session = True
        try:
            result = self.dispatcher.invoke(op_name, args if isinstance(args, dict) else {}, Caller.SCRIPT,
                                            run_id=run.run_id)
            reply = {"result": json.loads(_json(result))}
            entry["ok"] = True
        except Exception as exc:  # noqa: BLE001 - every failure goes back to the script
            reply = {"error": _error_payload(exc)}
            entry["ok"] = False
            entry["error"] = reply["error"]["data"].get("code")
        entry["ms"] = round((time.perf_counter() - started) * 1000, 1)
        run.record(entry)
        if mutation:
            _, preview = digest_and_preview(args if isinstance(args, dict) else {})
            run.mutations.append({"i": entry["i"], "op": entry["op"], "effect": entry["effect"],
                                  "ok": entry["ok"], "args": preview})
        return reply

    # ------------------------------------------------------------ results

    def _refusal(self, kind: str, message: str) -> dict:
        return {"run_id": None, "ok": False, "result": None, "stdout": "",
                "error": {"type": kind, "message": message}, "calls": [], "mutations": []}

    def _finish(self, run: _Run, code: str, outcome: dict | None, failure: dict | None, elapsed: float) -> dict:
        ok = bool(outcome and outcome.get("ok")) and failure is None
        error = failure if failure is not None else (outcome or {}).get("error")
        result = (outcome or {}).get("result")
        stdout = (outcome or {}).get("stdout") or ""
        stdout_total = int((outcome or {}).get("stdout_total") or len(stdout))
        full = {"run_id": run.run_id, "ok": ok, "result": result, "error": error,
                "elapsed_s": round(elapsed, 2), "operations": run.operations, "mutating_calls": run.mutating,
                "calls": run.calls, "mutations": run.mutations}
        try:
            (run.directory / "stdout.txt").write_text(stdout, encoding="utf-8")
            (run.directory / "result.json").write_text(json.dumps(full, ensure_ascii=False, indent=1, default=str),
                                                       encoding="utf-8")
        except OSError as exc:
            log.warning("Could not write run log for %s: %s", run.run_id, exc)

        dirty = None
        if not ok and run.edited_session and self.context is not None:
            dirty = {"run_id": run.run_id, "reason": "a script failed after editing the open application; "
                     "nothing was saved. Inspect, then save or close the project explicitly.",
                     "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            try:
                self.context.session_dirty = dirty
            except AttributeError:
                pass

        reply = self._bounded(run, ok, result, stdout, stdout_total, error)
        if dirty:
            reply["session_dirty"] = True
        self.last_run = {"run_id": run.run_id, "ok": ok, "elapsed_s": full["elapsed_s"],
                         "operations": run.operations}
        return reply

    def _bounded(self, run: _Run, ok: bool, result: Any, stdout: str, stdout_total: int, error: Any) -> dict:
        """The reply to the model, with stdout plus result within ``output_chars``."""
        cap = self.limits.output_chars
        result_text = _json(result)
        notes = []
        if len(result_text) > cap // 2 and len(result_text) + len(stdout) > cap:
            budget = max(cap - min(len(stdout), cap // 4), 0)
            if len(result_text) > budget:
                keep = max(budget - 300, 0)
                while True:
                    result = {"truncated": True, "chars": len(result_text),
                              "file": str(run.directory / "result.json"), "preview": result_text[:keep]}
                    if len(_json(result)) <= budget or keep == 0:
                        break
                    keep = int(keep * 0.8)
                notes.append(f"result was {len(result_text)} characters; the full value is in result.json")
                result_text = _json(result)
        room = max(cap - len(result_text), 0)
        if len(stdout) > room or stdout_total > len(stdout):
            notes.append(f"stdout was {stdout_total} characters; the full text is in stdout.txt"
                         if stdout_total <= WORKER_STDOUT_LIMIT else
                         f"stdout was {stdout_total} characters; the first {WORKER_STDOUT_LIMIT} are in stdout.txt")
            stdout = stdout[:room] + ("\n...[truncated]" if room else "[truncated]")
        compact = [{key: entry[key] for key in ("op", "effect", "ok", "ms", "mutation") if key in entry}
                   | ({"error": entry["error"]} if entry.get("error") else {}) for entry in run.calls]
        if len(compact) > 60:
            compact = compact[:30] + [{"omitted": len(compact) - 50}] + compact[-20:]
            notes.append("the call list is abridged; every call is in calls.jsonl")
        reply = {"run_id": run.run_id, "ok": ok, "result": result, "stdout": stdout, "error": error,
                 "calls": compact, "mutations": run.mutations, "run_dir": str(run.directory)}
        if notes:
            reply["notes"] = notes
        return reply
