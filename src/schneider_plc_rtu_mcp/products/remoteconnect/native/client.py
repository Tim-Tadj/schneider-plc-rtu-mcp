"""Programmatic, headless RemoteConnect FDT/DTM bridge (protocol v2).

The bridge is a separate x86 .NET Framework 4 process per operation (DTM
state leaks; killing the process is the reliable reset). Its C# sources are
compiled once per host process into a private temporary directory against the
installed vendor DLLs; the compiled files are held open without write or
delete sharing and their SHA-256 is checked before every launch. No prebuilt
binary is shipped or cached across processes.

Each call writes one JSON request to the child's stdin and reads JSON lines
back (see ``protocol.py``). A host-side deadline kills the child's whole
process tree (Windows job object), so a hung vendor call can never block the
caller forever. Install paths come from ``Settings``; nothing here reads the
environment at call time.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ....core.atomic_file import ensure_separate_output, publish_copy
from ....core.run_context import DialogRule
from ..bundle import discover_bundle, read_import_report
from ..workbook import BulkEditError, compare_configuration_delta, inspect_workbook
from .protocol import ProtocolError, Transcript, encode_request

DEFAULT_INSTALL = Path(r"C:\Program Files (x86)\Schneider Electric\RemoteConnect")
SOURCE_FILES = ("Program.cs", "Protocol.cs", "HeadlessUi.cs", "ConfigTransfer.cs", "Online.cs", "Comm.cs", "Diagnose.cs")
# The vendor DNP3 stack (cmi.DNPComms DNPCommunication.Connect) only accepts an entry
# assembly whose file name is on its allowlist (any name containing "fdt" qualifies);
# any other name gets UnauthorizedAccessException and the online read/write fails with
# "Device Address 0 is already in use" or "Unable to read from device".
EXECUTABLE_NAME = "RemoteConnect-fdt-bridge.exe"
# FirmwareVersionUtilities resolves <exe dir>\Firmware\...; the build dir links it to the install.
FIRMWARE_LINK = "Firmware"
DEFAULT_TIMEOUT_S = 300
# The bridge's own watchdog fires at timeout_s; the host kills the tree after this grace.
HOST_GRACE_S = 15
# After the terminal line, the child gets this long to exit before it is killed.
EXIT_GRACE_S = 30
MAX_STDERR_LINES = 400
X70_DTM = Path("Common Files") / "FDT" / "DTMs" / "Schneider Electric" / "SCADAPack x70"


class NativeBridgeError(RuntimeError):
    """A bridge call failed. ``code`` is the protocol error code."""

    def __init__(self, message: str, *, code: str = "failed", detail: dict | None = None,
                 events: list | None = None, stderr: list | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail or {}
        self.events = events or []
        self.stderr = stderr or []


class UnexpectedDialogError(NativeBridgeError):
    """A vendor dialog matched no rule; it was declined and the operation aborted."""


class BridgeTimeoutError(NativeBridgeError):
    """The bridge exceeded its deadline and its process tree was killed."""


# ---------------------------------------------------------------- processes


@contextlib.contextmanager
def _system_dll_search():
    """In a frozen build, keep the bundled 64-bit DLL directory away from the x86 child."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        yield
        return
    import ctypes

    set_directory = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    set_directory.argtypes = [ctypes.c_wchar_p]
    set_directory.restype = ctypes.c_int
    bundle_directory = str(sys._MEIPASS)
    if not set_directory(None):
        raise NativeBridgeError(f"Cannot clear DLL search directory before native process: {ctypes.WinError(ctypes.get_last_error())}")
    try:
        yield
    finally:
        if not set_directory(bundle_directory):
            raise NativeBridgeError(f"Cannot restore bundled DLL search directory after native process: {ctypes.WinError(ctypes.get_last_error())}")


def _run_system_process(*args, **kwargs):
    with _system_dll_search():
        return subprocess.run(*args, **kwargs)


class _KillTree:
    """A Windows job object that kills every process in it when terminated or closed."""

    def __init__(self) -> None:
        self.handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            class Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class Io(ctypes.Structure):
                _fields_ = [(name, ctypes.c_uint64) for name in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

            class Extended(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateJobObjectW.restype = wintypes.HANDLE
            kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            self._kernel = kernel
            handle = kernel.CreateJobObjectW(None, None)
            if not handle:
                return
            info = Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                kernel.CloseHandle(handle)
                return
            self.handle = handle
        except Exception:
            self.handle = None

    def assign(self, process: subprocess.Popen) -> bool:
        if self.handle is None:
            return False
        return bool(self._kernel.AssignProcessToJobObject(self.handle, int(process._handle)))

    def kill(self, process: subprocess.Popen) -> None:
        if self.handle is not None:
            self._kernel.TerminateJobObject(self.handle, 1)
        elif os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with contextlib.suppress(OSError):
            process.kill()

    def close(self) -> None:
        if self.handle is not None:
            self._kernel.CloseHandle(self.handle)
            self.handle = None


def _child_environment() -> dict[str, str]:
    """The child's environment: the host's, minus the retired RC_* option variables."""
    return {key: value for key, value in os.environ.items() if not key.upper().startswith("RC_")}


# ---------------------------------------------------------------- installation


def _install_path(override: str | os.PathLike | None = None) -> Path:
    """The RemoteConnect installation: the configured override, else the registered one."""
    if override:
        return Path(override).expanduser().resolve()
    candidates = _registered_install_paths()
    if (DEFAULT_INSTALL / "RuntimeFrame.dll").is_file():
        candidates.append(DEFAULT_INSTALL)
    available = {path.resolve() for path in candidates if (path / "RuntimeFrame.dll").is_file()}
    if len(available) > 1:
        raise NativeBridgeError("Multiple RemoteConnect installations found; select one using SEMCP_REMOTECONNECT_HOME: " + ", ".join(sorted(map(str, available))))
    if available:
        return available.pop()
    return DEFAULT_INSTALL.resolve()


def _registered_install_paths() -> list[Path]:
    """Read installation metadata, without starting or loading vendor software."""
    if os.name != "nt":
        return []
    import winreg

    candidates = []
    registry_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, registry_path, 0, winreg.KEY_READ | view) as key:
                    index = 0
                    while True:
                        try:
                            name = winreg.EnumKey(key, index)
                        except OSError:
                            break
                        index += 1
                        try:
                            with winreg.OpenKey(key, name) as entry:
                                display_name = winreg.QueryValueEx(entry, "DisplayName")[0]
                                if str(display_name).strip().casefold() != "remoteconnect":
                                    continue
                                location = winreg.QueryValueEx(entry, "InstallLocation")[0]
                                if location:
                                    candidate = Path(str(location))
                                    if (candidate / "RuntimeFrame.dll").is_file():
                                        candidates.append(candidate)
                        except OSError:
                            continue
            except OSError:
                continue
    return candidates


def _framework_directory() -> Path:
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    return windows / "Microsoft.NET" / "Framework" / "v4.0.30319"


def _source_paths() -> list[Path]:
    directory = Path(__file__).parent
    return [directory / name for name in SOURCE_FILES]


def _references(install: Path) -> list[Path]:
    module = install / "Modules" / "FdtDtmContainerSample"
    framework = _framework_directory()
    return [
        install / "RuntimeFrame.dll",
        install / "Fdt.Datatypes.dll",
        install / "Fdt.Interfaces.dll",
        install / "Fdt.ClrExtension.Interfaces.dll",
        install / "TSF.ToolPattern.Common.dll",
        install / "TSF.CBS.FdtDtm.FdtContainerService.dll",
        install / "TSF.CBS.FdtDtm.FdtContainerService.Interface.dll",
        module / "FdtDtm.Sample.ProjectService.dll",
        module / "FdtDtm.Sample.ProjectService.Interface.dll",
        module / "FdtDtm.Sample.ProjectFileAdapter.dll",
        framework / "WPF" / "WindowsBase.dll",
        framework / "WPF" / "PresentationCore.dll",
        framework / "System.Windows.Forms.dll",
        framework / "System.Web.Extensions.dll",
    ]


def _resolve_directories(install: Path) -> list[str]:
    """Extra assembly directories for the bridge: the installed x70 DTM, wherever it lives."""
    roots = [Path(install.anchor) / "Program Files (x86)", Path(r"C:\Program Files (x86)")]
    found: list[str] = []
    for root in roots:
        candidate = root / X70_DTM
        if candidate.is_dir() and str(candidate) not in found:
            found.append(str(candidate))
    return found


@dataclass(frozen=True)
class BuiltBridge:
    """What a builder produced: the file to protect and the command that runs it."""

    executable: Path
    command: tuple[str, ...]
    compiler_output: str = ""
    extra_files: tuple[Path, ...] = ()


Builder = Callable[[Path, Path], BuiltBridge]


def _build_bridge(build_dir: Path, install: Path) -> BuiltBridge:
    """Compile the bridge sources with the .NET 4 x86 compiler against the installed DLLs."""
    if os.name != "nt":
        raise NativeBridgeError("The RemoteConnect native bridge requires Windows")
    sources = _source_paths()
    compiler = _framework_directory() / "csc.exe"
    refs = _references(install)
    missing = [str(path) for path in [*sources, compiler, *refs] if not path.is_file()]
    if missing:
        raise NativeBridgeError("RemoteConnect bridge dependency missing: " + ", ".join(missing), code="missing_dependency")
    executable = build_dir / EXECUTABLE_NAME
    build_dir.mkdir(parents=True, exist_ok=True)
    command = [str(compiler), "/nologo", "/target:exe", "/platform:x86", "/warn:4", f"/out:{executable}"]
    command.extend(f"/reference:{path}" for path in refs)
    command.extend(str(path) for path in sources)
    completed = _run_system_process(command, capture_output=True, text=True, errors="replace", timeout=180,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    output = f"{completed.stdout}\n{completed.stderr}".strip()
    if completed.returncode:
        raise NativeBridgeError(f"Native bridge compilation failed: {output}", code="compile_failed")
    extra = []
    _link_firmware(build_dir, install)
    app_config = install / "RemoteConnect.exe.config"
    if app_config.is_file():
        target = Path(str(executable) + ".config")
        shutil.copy2(app_config, target)
        extra.append(target)
    return BuiltBridge(executable=executable, command=(str(executable),), compiler_output=output,
                       extra_files=tuple(extra))


def _link_firmware(build_dir: Path, install: Path) -> None:
    """Junction ``build_dir/Firmware`` to the install's Firmware folder (the DTM reads metadata there)."""
    source = install / FIRMWARE_LINK
    link = build_dir / FIRMWARE_LINK
    if not source.is_dir() or link.exists():
        return
    completed = _run_system_process(["cmd", "/c", "mklink", "/J", str(link), str(source)], capture_output=True,
                                    text=True, errors="replace", timeout=30,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise NativeBridgeError(f"Cannot link RemoteConnect Firmware folder: {completed.stdout} {completed.stderr}".strip(),
                                code="missing_dependency")


def _unlink_firmware(directory: Path) -> None:
    link = directory / FIRMWARE_LINK
    with contextlib.suppress(OSError):
        if link.is_junction() if hasattr(link, "is_junction") else link.is_symlink():
            os.rmdir(link)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _hold(path: Path):
    """Open ``path`` for reading, sharing read only: no writer, rename or delete can open it."""
    if os.name != "nt":
        return open(path, "rb")
    import _winapi

    generic_read, share_read, open_existing, normal = 0x80000000, 0x1, 3, 0x80
    return _winapi.CreateFile(str(path), generic_read, share_read, 0, open_existing, normal, 0)


def _release(handle) -> None:
    if handle is None:
        return
    if hasattr(handle, "close"):
        handle.close()
    else:
        import _winapi

        _winapi.CloseHandle(handle)


class BridgeBuild:
    """One compiled bridge in a private directory, held open and hash-checked."""

    def __init__(self, directory: Path, built: BuiltBridge) -> None:
        self.directory = directory
        self.executable = built.executable
        self.command = tuple(built.command)
        self.compiler_output = built.compiler_output
        self.digests: dict[Path, str] = {}
        self._handles = []
        self.launches = 0
        try:
            for path in (built.executable, *built.extra_files):
                self._handles.append(_hold(path))
                self.digests[path] = _sha256(path)
        except BaseException:
            self.close()
            raise

    def verify(self) -> None:
        """Raise unless every protected file still has its build-time hash."""
        if not self._handles:
            raise NativeBridgeError("The compiled bridge has been released", code="tampered")
        for path, expected in self.digests.items():
            try:
                actual = _sha256(path)
            except OSError as exc:
                raise NativeBridgeError(f"Compiled bridge file unreadable: {path}: {exc}", code="tampered") from exc
            if actual != expected:
                raise NativeBridgeError(f"Compiled bridge file changed since it was built: {path}", code="tampered")

    def close(self) -> None:
        handles, self._handles = self._handles, []
        for handle in handles:
            with contextlib.suppress(OSError):
                _release(handle)

    def remove(self) -> None:
        self.close()
        _unlink_firmware(self.directory)
        shutil.rmtree(self.directory, ignore_errors=True)


_BUILDS: dict[tuple[str, Any], BridgeBuild] = {}
_BUILD_LOCK = threading.Lock()


def _shared_build(install: Path, builder: Builder) -> BridgeBuild:
    """Compile once per host process (per installation and builder)."""
    key = (str(install), builder)
    with _BUILD_LOCK:
        build = _BUILDS.get(key)
        if build is not None:
            return build
        directory = Path(tempfile.mkdtemp(prefix="remoteconnect-native-"))
        try:
            build = BridgeBuild(directory, builder(directory, install))
        except BaseException:
            _unlink_firmware(directory)
            shutil.rmtree(directory, ignore_errors=True)
            raise
        _BUILDS[key] = build
        return build


def _discard_builds() -> None:
    with _BUILD_LOCK:
        builds = list(_BUILDS.values())
        _BUILDS.clear()
    for build in builds:
        build.remove()


atexit.register(_discard_builds)


# ---------------------------------------------------------------- calls


@dataclass
class BridgeResponse:
    request_id: str
    result: dict
    events: list[dict] = field(default_factory=list)
    exit_code: int = 0
    stderr: list[str] = field(default_factory=list)
    noise: list[str] = field(default_factory=list)
    duration_s: float = 0.0


EventCallback = Callable[[dict], None]


def _pump(stream, sink, limit: int | None = None) -> None:
    """Copy lines from a child pipe into a queue (stdout) or a bounded list (stderr)."""
    try:
        for raw in iter(stream.readline, b""):
            if isinstance(sink, list):
                if limit is None or len(sink) < limit:
                    sink.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
            else:
                sink.put(raw)
    except (OSError, ValueError):
        pass
    finally:
        if not isinstance(sink, list):
            sink.put(None)


class NativeBridge:
    """Launch the compiled bridge once per operation."""

    def __init__(self, install: str | os.PathLike | None = None, *, builder: Builder | None = None,
                 host_grace_s: float = HOST_GRACE_S, exit_grace_s: float = EXIT_GRACE_S) -> None:
        self._install_override = install
        self._install: Path | None = None
        self.builder = builder or _build_bridge
        self.host_grace_s = host_grace_s
        self.exit_grace_s = exit_grace_s

    @property
    def install(self) -> Path:
        if self._install is None:
            self._install = _install_path(self._install_override)
        return self._install

    def build(self) -> BridgeBuild:
        return _shared_build(self.install, self.builder)

    def invoke(
        self,
        verb: str,
        args: Mapping[str, Any],
        *,
        dialogs: Iterable[DialogRule | dict] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        on_event: EventCallback | None = None,
        request_id: str | None = None,
    ) -> BridgeResponse:
        """Run one request and return its result, or raise ``NativeBridgeError``."""
        install = self.install
        host = {"install": str(install), "resolve_dirs": _resolve_directories(install)}
        try:
            request_id, body = encode_request(verb, args, request_id=request_id, dialogs=dialogs,
                                              timeout_s=timeout_s, host=host)
        except ProtocolError as exc:
            raise NativeBridgeError(str(exc), code="bad_request") from None
        build = self.build()
        build.verify()
        build.launches += 1
        started = time.monotonic()
        deadline = started + timeout_s + self.host_grace_s
        transcript = Transcript(request_id)
        stderr: list[str] = []
        lines: queue.Queue = queue.Queue()
        killer = _KillTree()
        timed_out = False
        process = None
        try:
            with _system_dll_search():
                process = subprocess.Popen(
                    list(build.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    cwd=str(build.directory), env=_child_environment(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            # The child reads the whole request before doing anything, so assigning
            # it to the job now covers every process it can start.
            killer.assign(process)
            readers = [
                threading.Thread(target=_pump, args=(process.stdout, lines), daemon=True),
                threading.Thread(target=_pump, args=(process.stderr, stderr, MAX_STDERR_LINES), daemon=True),
            ]
            for reader in readers:
                reader.start()
            try:
                process.stdin.write(body)
                process.stdin.close()
            except OSError:
                pass  # the child exited early; its output says why
            finished_at = None
            while True:
                now = time.monotonic()
                limit = deadline if finished_at is None else min(deadline, finished_at + self.exit_grace_s)
                if now >= limit:
                    timed_out = finished_at is None
                    killer.kill(process)
                    break
                try:
                    raw = lines.get(timeout=min(0.25, limit - now))
                except queue.Empty:
                    continue
                if raw is None:
                    break
                message = transcript.feed(raw)
                if message is not None and message.kind == "event" and on_event is not None:
                    try:
                        on_event(message.payload)
                    except Exception:
                        pass
                if transcript.finished and finished_at is None:
                    finished_at = time.monotonic()
            wait_until = min(deadline, time.monotonic() + self.exit_grace_s)
            try:
                exit_code = process.wait(timeout=max(0.1, wait_until - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = timed_out or not transcript.finished
                killer.kill(process)
                exit_code = process.wait(timeout=30)
            for reader in readers:
                reader.join(timeout=5)
        finally:
            killer.close()
            for stream in (process.stdout, process.stderr) if process is not None else ():
                with contextlib.suppress(OSError):
                    stream.close()
        duration = time.monotonic() - started
        if timed_out and not transcript.finished:
            raise BridgeTimeoutError(
                f"RemoteConnect native bridge exceeded {timeout_s} s and its process tree was killed",
                code="timeout", detail={"timeout_s": timeout_s, "host_deadline": True},
                events=transcript.events, stderr=stderr[-50:],
            )
        if transcript.error is not None:
            error = transcript.error
            kind = {"unexpected_dialog": UnexpectedDialogError, "timeout": BridgeTimeoutError}.get(error["code"], NativeBridgeError)
            raise kind(f"RemoteConnect native bridge failed ({error['code']}): {error['message']}",
                       code=error["code"], detail=error["detail"], events=transcript.events, stderr=stderr[-50:])
        if transcript.result is None:
            tail = "\n".join((stderr or transcript.noise)[-20:])
            raise NativeBridgeError(f"RemoteConnect native bridge exited ({exit_code}) without a result: {tail}".strip(),
                                    code="no_result", events=transcript.events, stderr=stderr[-50:])
        return BridgeResponse(request_id=request_id, result=transcript.result, events=transcript.events,
                              exit_code=exit_code, stderr=stderr, noise=transcript.noise, duration_s=duration)


_BRIDGES: dict[str, NativeBridge] = {}
_BRIDGES_LOCK = threading.Lock()


def bridge_for(settings=None) -> NativeBridge:
    """The shared bridge for these settings (the installation from ``remoteconnect_home``)."""
    home = getattr(settings, "remoteconnect_home", None) or ""
    with _BRIDGES_LOCK:
        bridge = _BRIDGES.get(home)
        if bridge is None:
            bridge = _BRIDGES[home] = NativeBridge(home or None)
        return bridge


# ---------------------------------------------------------------- offline operations

_LEGACY_VERBS = {"--export": ("export", "output"), "--import": ("import", "workbook"), "--create": ("create", "controller")}


def _run(project: Path, operation: str, argument, *, bridge: NativeBridge | None = None,
         dialogs: Sequence[DialogRule | dict] = (), on_event: EventCallback | None = None,
         timeout: float = DEFAULT_TIMEOUT_S, extra_args: Mapping[str, Any] | None = None) -> dict:
    """One offline bridge call, returned in the flat shape the verification logic reads."""
    if operation not in _LEGACY_VERBS:
        raise NativeBridgeError(f"Unsupported native operation: {operation}")
    verb, key = _LEGACY_VERBS[operation]
    response = (bridge or bridge_for()).invoke(
        verb, {"project": str(project), key: str(argument), **(extra_args or {})}, dialogs=dialogs, timeout_s=timeout, on_event=on_event,
    )
    result = dict(response.result)
    result["exit_code"] = response.exit_code
    result["native_stderr"] = response.stderr[-200:]
    result["events"] = response.events[-200:]
    result["protocol"] = 2
    result["headless"] = True
    result["ui_automation"] = False
    return result


def _prj_path(path: str) -> Path:
    bundle = discover_bundle(path)
    prj = bundle["files"].get("prj")
    if not prj:
        raise NativeBridgeError(f"No paired .PRJ configuration found for: {path}")
    return Path(prj)


EXPORT_TIMEOUT_S = 600


def sheet_row_counts(workbook: dict) -> dict[str, int]:
    """Row count per sheet of an ``inspect_workbook`` result."""
    return {sheet["name"]: int(sheet["row_count"]) for sheet in workbook["sheets"]}


def export_configuration(path: str, output_path: str, *, overwrite: bool = False, bridge: NativeBridge | None = None,
                         dialogs: Sequence[DialogRule | dict] = (), on_event: EventCallback | None = None,
                         settle_ms: int | None = None, max_attempts: int | None = None) -> dict:
    """Export the x70 configuration through the native bridge.

    The bridge waits for the DTM dataset to settle and exports repeatedly until
    two consecutive exports agree; a configuration that never stabilises raises
    ``NativeBridgeError`` (code ``export_unstable``) rather than returning a
    possibly truncated workbook. The result carries per-sheet row counts.
    """
    extra = {key: value for key, value in (("settle_ms", settle_ms), ("max_attempts", max_attempts))
             if value is not None}
    source = _prj_path(path)
    output = Path(output_path).expanduser().resolve()
    if output.suffix.lower() != ".xls":
        raise NativeBridgeError("output_path must end in .xls")
    if output.exists() and not overwrite:
        raise NativeBridgeError(f"Output exists (set overwrite=true to replace it): {output}")
    try:
        ensure_separate_output(output, source)
    except ValueError as exc:
        raise NativeBridgeError(str(exc)) from exc
    with tempfile.TemporaryDirectory(prefix="remoteconnect-export-") as temporary:
        project_copy = Path(temporary) / source.name
        exported = Path(temporary) / "configuration-export.xls"
        shutil.copy2(source, project_copy)
        result = _run(project_copy, "--export", exported, bridge=bridge, dialogs=dialogs, on_event=on_event,
                      timeout=EXPORT_TIMEOUT_S, extra_args=extra)
        if result.get("export_canceled") is not False or not exported.is_file():
            raise NativeBridgeError("Native configuration export was cancelled or did not produce a workbook")
        if result.get("export_stable") is False:
            raise NativeBridgeError("Native configuration export did not stabilise", code="export_unstable",
                                    detail={"attempts": result.get("export_attempts")})
        workbook = inspect_workbook(str(exported), limit=0)
        export_sha256 = _sha256(exported)
        publish_copy(exported, output, overwrite=overwrite)
    workbook["path"] = str(output)
    return {
        "source": str(source),
        "output": str(output),
        "native": result,
        "workbook": workbook,
        "sheet_row_counts": sheet_row_counts(workbook),
        "export_sha256": export_sha256,
        "source_modified": False,
        "ok": output.is_file() and not result.get("export_canceled", False),
    }


def create_configuration_project(
    output_path: str,
    *,
    controller: str = "SCADAPack x70",
    overwrite: bool = False,
    bridge: NativeBridge | None = None,
    dialogs: Sequence[DialogRule | dict] = (),
    on_event: EventCallback | None = None,
) -> dict:
    output = Path(output_path).expanduser().resolve()
    if controller != "SCADAPack x70":
        raise NativeBridgeError("This RemoteConnect version currently supports controller='SCADAPack x70'")
    if output.suffix.lower() != ".prj":
        raise NativeBridgeError("output_path must end in .prj")
    if output.exists() and not overwrite:
        raise NativeBridgeError(f"Output exists (set overwrite=true to replace it): {output}")
    with tempfile.TemporaryDirectory(prefix="remoteconnect-create-") as temporary:
        staging = Path(temporary) / output.name
        native = _run(staging, "--create", controller, bridge=bridge, dialogs=dialogs, on_event=on_event)
        if native.get("reopened_dtm_count") != 2 or not staging.is_file():
            raise NativeBridgeError("Created project did not reopen with the expected two-DTM topology")
        output.parent.mkdir(parents=True, exist_ok=True)
        publish_copy(staging, output, overwrite=overwrite)
    return {
        "output": str(output),
        "controller": controller,
        "native": native,
        "created_from_installed_catalog": True,
        "template_used": False,
        "headless": True,
        "ui_automation": False,
        "ok": True,
    }


def import_configuration_copy(
    source_path: str,
    workbook_path: str,
    output_path: str,
    *,
    overwrite: bool = False,
    require_clean: bool = True,
    bridge: NativeBridge | None = None,
    dialogs: Sequence[DialogRule | dict] = (),
    on_event: EventCallback | None = None,
) -> dict:
    source = _prj_path(source_path)
    workbook = Path(workbook_path).expanduser().resolve()
    output = Path(output_path).expanduser().resolve()
    if not workbook.is_file() or workbook.suffix.lower() != ".xls":
        raise NativeBridgeError(f"RemoteConnect .xls workbook not found: {workbook}")
    if output.suffix.lower() != ".prj":
        raise NativeBridgeError("output_path must end in .prj")
    try:
        ensure_separate_output(output, source, workbook)
    except ValueError as exc:
        raise NativeBridgeError(str(exc)) from exc
    if output.exists() and not overwrite:
        raise NativeBridgeError(f"Output exists (set overwrite=true to replace it): {output}")

    def run(project, operation, argument):
        return _run(project, operation, argument, bridge=bridge, dialogs=dialogs, on_event=on_event)

    requested_schema = inspect_workbook(str(workbook), limit=0)
    import_method = str(requested_schema["metadata"].get("ImportMethod", ""))
    check_removals = import_method.startswith("Replace all configuration")
    with tempfile.TemporaryDirectory(prefix="remoteconnect-import-") as temporary:
        staging = Path(temporary)
        project_copy = staging / "configuration.prj"
        workbook_copy = staging / "requested.xls"
        shutil.copy2(source, project_copy)
        shutil.copy2(workbook, workbook_copy)
        baseline_workbook = staging / "baseline-export.xls"
        baseline_native = run(project_copy, "--export", baseline_workbook)
        if baseline_native.get("export_canceled") is not False:
            raise NativeBridgeError("Baseline configuration export was cancelled or incomplete")
        inspect_workbook(str(baseline_workbook), limit=0)
        native = run(project_copy, "--import", workbook_copy)
        report_path = workbook_copy.with_suffix(".import.log.txt")
        report = read_import_report(str(report_path))
        verification: dict = {"attempted": False, "ok": False}
        accepted = native.get("imported") is True and native.get("canceled") is False and native.get("exit_code", 0) == 0 and report["ok"]
        if accepted:
            verification["attempted"] = True
            verification_workbook = staging / "verification-export.xls"
            try:
                verification_native = run(project_copy, "--export", verification_workbook)
                if verification_native.get("export_canceled") is not False:
                    raise NativeBridgeError("Verification configuration export was cancelled or incomplete")
                verification_schema = inspect_workbook(str(verification_workbook), limit=0)
                semantic = compare_configuration_delta(
                    str(baseline_workbook),
                    str(workbook_copy),
                    str(verification_workbook),
                    check_removals=check_removals,
                )
                verification.update({
                    "ok": semantic["ok"],
                    "baseline_native": baseline_native,
                    "native": verification_native,
                    "sheet_count": len(verification_schema["sheets"]),
                    "semantic": semantic,
                })
                if not semantic["ok"]:
                    report["events"].append({
                        "severity": "error",
                        "object": None,
                        "message": "Post-import verification found missing configuration entities or relationships.",
                        "file": str(workbook),
                        "line": None,
                    })
                    report["summary"]["error"] = report["summary"].get("error", 0) + 1
                    report["ok"] = False
            except (NativeBridgeError, BulkEditError, OSError, subprocess.SubprocessError) as exc:
                verification["error"] = str(exc)
                report["events"].append({
                    "severity": "error",
                    "object": None,
                    "message": "Post-import verification export failed: " + str(exc),
                    "file": str(workbook),
                    "line": None,
                })
                report["summary"]["error"] = report["summary"].get("error", 0) + 1
                report["ok"] = False
        clean = accepted and verification["ok"]
        # A compatibility flag cannot turn a failed or partial import into a
        # publishable project. Validation errors always withhold publication.
        published = clean
        if published:
            output.parent.mkdir(parents=True, exist_ok=True)
            publish_copy(project_copy, output, overwrite=overwrite)
    return {
        "source": str(source),
        "workbook": str(workbook),
        "output": str(output) if published else None,
        "published": published,
        "require_clean": require_clean,
        "native": native,
        "verification_export": verification,
        "feedback": report,
        "source_modified": False,
        "ok": clean,
    }
