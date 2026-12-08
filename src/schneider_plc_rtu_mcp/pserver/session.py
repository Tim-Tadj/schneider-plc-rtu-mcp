"""PServer session: one UDE application driven through the automation broker.

All COM access is funneled through a single dedicated worker thread
(COM apartment affinity): the broker and every object derived from it
are created and used exclusively on that thread.

Entry point chain (same as the official UDE samples):

    broker = Dispatch("PSBroker.PServerBroker.1")
    app    = broker.OpenApplication(r"C:\\path\\project.stu")   # or NewApplication()
    proj   = app.Project(1)                                     # 1 = write access token
"""

from __future__ import annotations

import atexit
import logging
import math
import os
import re
import tempfile
import threading
import uuid
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any, Callable, Protocol

from ..core.settings import Settings
from . import constants as C
from .animation import AnimationMixin
from .apartment import _COMWorker
from .broker import BrokerMixin, BrokerProfile, select_profile
from .build import BuildMixin
from .comutil import ComHelpersMixin, _read_text_file
from .dtm import DtmMixin
from .errors import CEError, _format_com_error
from .ethernet import EthernetMixin
from .hardware import HardwareMixin
from .logic import LogicMixin
from .networks import NetworksMixin
from .online import OnlineMixin
from .simulator import SimulatorMixin
from .variables import VariablesMixin
from .zef import ZefArchiveMixin

log = logging.getLogger(__name__)

__all__ = ["CEError", "ControlExpertBridge", "PServerSession", "StaArchiveHandler"]


class StaArchiveHandler(Protocol):
    """Materialises a SCADAPack .STA logic archive as a working .STU.

    The PServer engine does not know the archive format; a product supplies
    the handler when it creates a session. Errors must be raised as
    ``CEError``.
    """

    def prepare(self, archive_path: str, xpdf: str, libset: str) -> dict:
        """Return the cached STU information and, when needed, the APX/APD payload."""

    def record(self, stu_path: str, pristine_cache_path: str | None) -> None:
        """Record a freshly materialised STU so later opens can reuse it."""


class PServerSession(
    BrokerMixin,
    ComHelpersMixin,
    BuildMixin,
    LogicMixin,
    VariablesMixin,
    OnlineMixin,
    HardwareMixin,
    DtmMixin,
    AnimationMixin,
    ZefArchiveMixin,
    EthernetMixin,
    SimulatorMixin,
    NetworksMixin,
):
    """Owns the COM worker thread and the current application session.

    ``settings`` defaults to the environment at construction time. The broker
    profile is chosen for each open or new-project call. ``sta_archives``
    opens .STA archives; without one, opening an archive is refused.
    """

    def __init__(self, *, operation_timeout: float | None = None,
                 settings: Settings | None = None,
                 sta_archives: StaArchiveHandler | None = None) -> None:
        self._settings = Settings.from_env() if settings is None else settings
        self._sta_archives = sta_archives
        self._operation_timeout = float(
            operation_timeout if operation_timeout is not None
            else self._settings.com_timeout_seconds
        )
        if not math.isfinite(self._operation_timeout) or self._operation_timeout <= 0:
            raise ValueError("SEMCP_COM_TIMEOUT_SECONDS must be a positive finite number.")
        self._state_lock = threading.Lock()
        self._poisoned: str | None = None
        self._shutdown = False
        self._executor = _COMWorker(self._init_com, self._uninit_com)
        self._app: Any = None
        self._proj: Any = None  # cached write-token project dispatch
        self._project_path: str | None = None
        self._needs_saveas: bool = False
        self._recovery_archives: set[str] = set()
        # Profile of the open application; ZEF round-trips reload with it.
        self._profile: BrokerProfile | None = None
        atexit.register(self.shutdown)

    # ------------------------------------------------------------------ infra

    @staticmethod
    def _init_com() -> None:
        import pythoncom

        pythoncom.CoInitialize()

    def _uninit_com(self) -> None:
        import pythoncom

        # Dispatch references must also be released on their owning apartment.
        self._proj = None
        self._app = None
        pythoncom.CoUninitialize()

    def _invoke(self, fn: Callable, args: tuple, kwargs: dict) -> tuple[bool, Any]:
        with self._state_lock:
            if self._poisoned:
                return False, self._poisoned
        try:
            return True, fn(*args, **kwargs)
        except Exception as exc:
            # Do not pass an exception with COM-bearing traceback frames to the
            # caller's thread. Only plain error text crosses the apartment.
            return False, _format_com_error(exc)

    def _run(self, fn: Callable, *args, **kwargs):
        # Reentrant: when already on this instance's COM worker, call directly.
        # submitting to the single-worker executor from itself would deadlock.
        if threading.get_ident() == self._executor.thread_id:
            return fn(*args, **kwargs)
        with self._state_lock:
            if self._shutdown:
                raise CEError("The COM bridge has shut down. Start a new bridge session.")
            if self._poisoned:
                raise CEError(self._poisoned)
            future = self._executor.submit(self._invoke, fn, args, kwargs)
        try:
            success, result = future.result(timeout=self._operation_timeout)
            if not success:
                raise CEError(result)
            return result
        except FutureTimeoutError:
            message = (
                f"COM operation exceeded {self._operation_timeout:g} seconds. "
                "It may still be running and its outcome is unknown. This bridge "
                "is disabled; inspect the project and restart the MCP server before "
                "retrying. No further operations will be queued."
            )
            with self._state_lock:
                self._poisoned = message
            future.cancel()
            raise CEError(message) from None
        except CEError:
            raise
        except Exception as exc:  # noqa: BLE001 — re-raise as readable error
            # 'from None': the original traceback pins COM references alive in
            # its frames, which blocks ProjectClose / write-token release.
            msg = _format_com_error(exc)
            del exc
            raise CEError(msg) from None

    def shutdown(self) -> None:
        with self._state_lock:
            if self._shutdown:
                return
            self._shutdown = True
            poisoned = self._poisoned is not None
        try:
            if not poisoned and self._executor.thread_id is not None:
                if threading.get_ident() == self._executor.thread_id:
                    self._do_shutdown()
                else:
                    self._executor.submit(self._do_shutdown).result(timeout=5)
        except Exception as exc:
            log.warning("COM shutdown could not finish safely: %s", _format_com_error(exc))
        self._executor.shutdown(wait=False)
        atexit.unregister(self.shutdown)

    def _do_shutdown(self) -> None:
        if self._app is None:
            return
        try:
            proj = self._project(write=False)
            modified = bool(proj.IsModified())
            del proj
        except Exception as exc:
            log.warning("Project state unknown; shutdown will not call ProjectClose: %s", exc)
            return
        if modified:
            log.warning("Unsaved changes exist; shutdown will not call ProjectClose. Explicitly save or close the project before stopping the server.")
            return
        self._do_close(False)

    def _require_no_application(self) -> None:
        if self._app is not None:
            raise CEError(
                "An application is already open. Save it if needed, then explicitly "
                "call close_project before opening or creating another project."
            )

    # ------------------------------------------------------- session handling

    def _select_profile(self, product: str | None = None) -> BrokerProfile:
        return select_profile(self._settings, product)

    def _ensure_app(self):
        if self._app is None:
            raise CEError("No project is open. Use open_project or new_project first.")
        return self._app

    def _project(self, write: bool = True):
        """Get a read token, or the session's cached write-token dispatch.

        'Project' is a parameterized property (write-access token argument),
        which pywin32 dynamic dispatch cannot call directly — invoke
        DISPATCH_PROPERTYGET explicitly. The write token is acquired once and
        held until the project is closed; requesting it repeatedly makes the
        server report 'write access already reserved by another client'.
        """
        import pythoncom
        import win32com.client

        app = self._ensure_app()
        if self._proj is not None:
            return self._proj
        ole = app._oleobj_
        dispid = ole.GetIDsOfNames(0, "Project")
        try:
            disp = ole.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYGET, 1, int(write))
        except Exception as exc:
            msg = _format_com_error(exc)
            del exc
            if not write:
                raise CEError(f"Could not get project read access: {msg}") from None
            raise CEError(
                f"Could not get project write access: {msg}. If Control Expert (or "
                "another automation client) has the project open in write mode, close "
                "it there first. Read-only tools still work."
            ) from None
        if not write:
            return win32com.client.Dispatch(disp)
        self._proj = win32com.client.Dispatch(disp)
        return self._proj

    def _temp_path(self, suffix: str) -> str:
        # DTM aliases appear in some suffixes. Keep them inside one filename,
        # even if a project contains slashes or other path syntax in an alias.
        suffix = re.sub(r"[^A-Za-z0-9_.-]", "_", suffix)[-96:]
        d = os.path.join(tempfile.gettempdir(), "control-expert-mcp")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{uuid.uuid4().hex}{suffix}")

    def _export_to_text(self, obj, suffix: str, option: int) -> str:
        path = self._temp_path(suffix)
        try:
            obj.Export(path, option)
            return _read_text_file(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    # ----------------------------------------------------------- public: app

    def get_status(self) -> dict:
        with self._state_lock:
            if self._poisoned:
                return {"session": "unavailable", "worker": "poisoned", "error": self._poisoned}
        return self._run(self._do_get_status)

    def _do_get_status(self) -> dict:
        profile = self._select_profile()
        status: dict[str, Any] = {
            "broker_progid": profile.progid,
            "oem_context": profile.xpdf or None,
            "libset_version": profile.effective_libset or None,
        }
        if self._app is None:
            status["session"] = "no application open"
            return status
        app = self._app
        status["session"] = "application open"
        try:
            status["server_version"] = str(app.Version)
        except Exception:
            pass
        try:
            status["installation_path"] = str(app.InstallationPath)
        except Exception:
            pass
        try:
            if int(app.IsProjectOpen):
                proj = self._project(write=False)
                status["project"] = self._project_info(proj)
        except Exception as exc:
            status["project_error"] = _format_com_error(exc)
        return status

    def _project_info(self, proj) -> dict:
        info: dict[str, Any] = {}
        for key, getter in (
            ("name", lambda: str(proj.Name)),
            ("comment", lambda: str(proj.Comment)),
            ("file", lambda: str(proj.ProjectFileName)),
            ("version", lambda: str(proj.Version)),
            ("modified", lambda: bool(proj.IsModified())),
            ("build_state", lambda: C.BUILD_STATES.get(int(proj.InfoBuildState), "unknown")),
        ):
            try:
                info[key] = getter()
            except Exception:
                pass
        try:
            cpu = proj.Configuration.Cpu
            info["cpu"] = {
                "family": str(cpu.Family),
                "part_number": str(cpu.PartNumber),
                "version": str(cpu.Version),
            }
        except Exception:
            pass
        return info

    def unsaved_changes(self) -> bool | None:
        """True when the open application has edits not yet saved; None when none is open."""
        return self._run(self._do_unsaved_changes)

    def _do_unsaved_changes(self) -> bool | None:
        if self._app is None:
            return None
        try:
            if not int(self._app.IsProjectOpen):
                return None
            proj = self._project(write=False)
            return bool(proj.IsModified())
        except Exception as exc:
            raise CEError(
                f"Could not tell whether the project has unsaved changes: {_format_com_error(exc)}"
            ) from exc

    def open_project(self, path: str) -> dict:
        return self._run(self._do_open_project, path)

    def _do_open_project(self, path: str) -> dict:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            raise CEError(f"File not found: {path}")
        ext = os.path.splitext(path)[1].lower()
        self._require_no_application()
        if ext not in (".stu", ".sta", ".xef", ".zef"):
            raise CEError(
                f"Unsupported project file extension '{ext}'. "
                "Use .stu/.sta (native) or .xef/.zef (XML exchange)."
            )
        self._needs_saveas = False
        profile = self._select_profile()
        broker = self._broker(profile)
        archive_info = None
        open_path = path
        if ext == ".sta":
            if not profile.xpdf:
                raise CEError(
                    "Opening a .STA archive requires SEMCP_XPDF_CONTEXT to point to "
                    "the installed SCADAPack XPDF context file."
                )
            if self._sta_archives is None:
                raise CEError(
                    "This session has no .STA archive handler. Create it with "
                    "sta_archives= (the RemoteConnect logic archive adapter)."
                )
            archive_info = self._sta_archives.prepare(path, profile.xpdf, profile.effective_libset)
            open_path = archive_info["materialized_stu"]
            if archive_info["cached"]:
                archive_info["method"] = "pristine cache"
                self._app = self._open_native_application(broker, open_path, profile)
            else:
                self._materialise_archive(broker, profile, path, open_path, archive_info)
        elif ext == ".stu":
            self._app = self._open_native_application(broker, open_path, profile)
        elif ext in (".xef", ".zef"):
            self._app = self._new_native_application(broker, profile)
            self._app.ImportProject(path)
        else:
            raise CEError(
                f"Unsupported project file extension '{ext}'. "
                "Use .stu/.sta (native) or .xef/.zef (XML exchange)."
            )
        self._profile = profile
        self._project_path = open_path if ext in (".stu", ".sta") else None
        # An STA is an immutable archive input. Save subsequent edits to its
        # materialized working STU, never to the archive or UDE's hidden temp
        # backing path.
        self._needs_saveas = ext == ".sta"
        proj = self._project(write=False)
        result = {"opened": path, "project": self._project_info(proj)}
        if archive_info:
            result["archive_materialization"] = archive_info
        return result

    def _materialise_archive(self, broker, profile, archive_path: str, open_path: str,
                             archive_info: dict) -> None:
        """Open a .STA headlessly and save it as the working STU.

        The vendor path is OpenArchiveWithLibsetVersion (RemoteConnect uses it
        with KEEP, which works from a 64-bit session). If it fails, fall back to
        OpenAPXWithLibsetVersion on the APX/APD payload stored in the archive.
        The method used is recorded in ``archive_info["method"]``.
        """
        libset = profile.effective_libset
        apx = archive_info.pop("apx", None)
        apd = archive_info.pop("apd", None)
        archive_info["libset"] = libset
        self._app = self._new_native_application(broker, profile)
        try:
            self._app.OpenArchiveWithLibsetVersion(
                archive_info.get("source_archive", archive_path), libset, "")
            archive_info["method"] = "OpenArchiveWithLibsetVersion"
        except Exception as exc:
            archive_info["archive_open_error"] = _format_com_error(exc)
            self._discard_app()
            if apx is None or apd is None:
                raise CEError(
                    f"OpenArchiveWithLibsetVersion failed and no APX payload is available: "
                    f"{archive_info['archive_open_error']}"
                ) from exc
            self._app = self._new_native_application(broker, profile)
            try:
                self._app.OpenAPXWithLibsetVersion(apx, apd, libset)
            except Exception as exc2:
                self._discard_app()
                raise CEError(
                    "Could not open the .STA archive. OpenArchiveWithLibsetVersion: "
                    f"{archive_info['archive_open_error']}; OpenAPXWithLibsetVersion: "
                    f"{_format_com_error(exc2)}"
                ) from exc2
            archive_info["method"] = "OpenAPXWithLibsetVersion"
        try:
            os.makedirs(os.path.dirname(open_path), exist_ok=True)
            self._project(write=True).SaveAs(open_path)
            if not os.path.isfile(open_path):
                raise CEError("UDE SaveAs returned without creating the materialized .STU")
            self._sta_archives.record(open_path, archive_info["pristine_cache_stu"])
        except Exception:
            try:
                os.remove(open_path)
            except OSError:
                pass
            self._discard_app()
            raise

    def _discard_app(self) -> None:
        """Close and forget the current application, tolerating a failed close."""
        try:
            self._do_close(False)
        except CEError:
            pass
        self._proj = None
        self._app = None

    def new_project(self, cpu_part_number: str, cpu_version: str) -> dict:
        return self._run(self._do_new_project, cpu_part_number, cpu_version)

    def _do_new_project(self, cpu_part_number: str, cpu_version: str) -> dict:
        if not cpu_version:
            raise CEError(
                "cpu_version is required and must match the firmware version offered by "
                "the hardware catalog for this CPU, e.g. '02.70' for 'BMX P34 2020'."
            )
        self._require_no_application()
        profile = self._select_profile()
        broker = self._broker(profile)
        self._app = self._new_native_application(broker, profile)
        try:
            # Control Expert ignores the name argument here (the project is named
            # by its .stu file at save time), so we pass a fixed placeholder.
            self._app.NewProject("Project", cpu_part_number, cpu_version)
        except Exception as exc:
            err = _format_com_error(exc)
            self._do_close(False)
            raise CEError(
                f"NewProject failed for CPU '{cpu_part_number}' version '{cpu_version}': {err}. "
                "The part number and version must exactly match a CPU in this Control Expert "
                "version's hardware catalog (e.g. 'BMX P34 2020' + '02.70', 'BME P58 2040', "
                "'TSX P57 4634M'). 'Catalog object not found' means no exact match."
            ) from exc
        self._profile = profile
        self._project_path = None
        proj = self._project(write=False)
        return {"created": True, "project": self._project_info(proj)}

    def new_logic_editor_project(
        self, platform: str, xpdf_context: str, settings_xso: str | None,
    ) -> dict:
        """Create a SCADAPack x70 RemoteConnect Logic Editor project.

        The Logic Editor is an OEM Control Expert served by the SAME broker;
        it is selected by handing NewApplicationWithPServerBrokerContext a
        context whose XpdfContext is the SCADAPack x70 DTM's xpdf resource
        (see ddt_mirror.codegen.logic_project for how that text is obtained).
        `platform` is a catalog family name: SCADAPack47x / SCADAPack57x /
        SCADAPack1070 (the installed UnityScadaPack product must carry that
        family's catalog). Everything afterwards — import_xml, write_st_logic,
        save_project, build_project — works on the resulting app exactly as
        for a normal Control Expert project."""
        return self._run(self._do_new_logic_editor_project, platform,
                         xpdf_context, settings_xso)

    def _do_new_logic_editor_project(self, platform, xpdf_context,
                                     settings_xso) -> dict:
        self._require_no_application()
        import win32com.client
        profile = self._select_profile("scadapack_x70")
        broker = self._broker(profile)
        if not os.path.isfile(xpdf_context):
            raise CEError(f"SCADAPack XPDF context file not found: {xpdf_context}")
        ctx = win32com.client.Dispatch(profile.context_progid)
        # The COM property takes the encrypted XPDF buffer, not its filename.
        ctx.XpdfContext = _read_text_file(xpdf_context)
        # A new project has no stored library set to keep, so KEEP is not
        # passed here: only an explicit version or LATEST is applied, and the
        # engine default is used otherwise (the behaviour before KEEP existed).
        if profile.effective_libset and profile.effective_libset != "KEEP":
            ctx.LibSetVersion = profile.effective_libset
        # [out] ppApp is mapped to the return value by pywin32.
        result = broker.NewApplicationWithPServerBrokerContext(ctx)
        if isinstance(result, tuple):
            result = next((item for item in result if item is not None), None)
        if result is None:
            raise CEError("The SCADAPack broker returned no application object.")
        self._app = result
        if settings_xso:
            xso_path = self._temp_path(".xso")
            with open(xso_path, "w", encoding="utf-8") as fh:
                fh.write(settings_xso)
            try:
                self._app.SetProjectSettingsTemplate(xso_path)
            except Exception:
                pass  # non-fatal: only seeds default project settings
            finally:
                try:
                    os.remove(xso_path)
                except OSError:
                    pass
        try:
            self._app.NewProject("Project", platform, "01.00")
        except Exception as exc:
            err = _format_com_error(exc)
            self._do_close(False)
            raise CEError(
                f"Logic Editor NewProject failed for platform '{platform}': "
                f"{err}. 'Catalog object not found' means the installed "
                "UnityScadaPack product does not carry that SCADAPack family's "
                "catalog — install the matching RemoteConnect/UnityScadaPack "
                "variant, or choose the platform your product supports "
                "(SCADAPack47x / SCADAPack57x / SCADAPack1070)."
            ) from exc
        # ZEF round-trips reload with the configured default profile, as in
        # v0.20, rather than with this call's explicit XPDF context.
        self._profile = self._select_profile()
        self._project_path = None
        proj = self._project(write=False)
        return {"created": True, "platform": platform,
                "project": self._project_info(proj)}

    def save_project(self, path: str | None) -> dict:
        return self._run(self._do_save_project, path)

    def _do_save_project(self, path: str | None) -> dict:
        proj = self._project(write=True)
        if path:
            path = os.path.abspath(path)
            proj.SaveAs(path)
            self._project_path = path
            self._needs_saveas = False
            return {"saved_as": path}
        has_file = False
        try:
            has_file = bool(int(proj.HasProjectFileName))
        except Exception:
            has_file = self._project_path is not None
        # After a ZEF round-trip the in-memory project has no .stu binding, but
        # we remembered where it came from — SaveAs back to that path.
        if (not has_file or getattr(self, "_needs_saveas", False)) and self._project_path:
            proj.SaveAs(self._project_path)
            self._needs_saveas = False
            return {"saved_as": self._project_path}
        if not has_file:
            raise CEError(
                "The project has never been saved. Call save_project with an explicit "
                ".stu path (e.g. C:\\projects\\MyApp.stu)."
            )
        proj.Save()
        return {"saved": str(proj.ProjectFileName)}

    def close_project(self, save: bool) -> dict:
        return self._run(self._do_close_tool, save)

    def _do_close_tool(self, save: bool) -> dict:
        if self._app is None:
            return {"closed": False, "reason": "no application open"}
        if save:
            self._do_save_project(None)
        self._do_close(False)
        return {"closed": True}

    def _do_close(self, _save: bool) -> None:
        if self._app is not None:
            # The server refuses to close while clients still hold project COM
            # references — drop the cached project and lingering wrappers first.
            import gc

            self._proj = None
            gc.collect()
            try:
                self._app.ProjectClose()
            except Exception as exc:
                raise CEError(
                    "ProjectClose failed; the application remains tracked and cannot "
                    f"be replaced: {_format_com_error(exc)}"
                ) from None
            self._app = None
            self._profile = None
            self._project_path = None
            self._needs_saveas = False
            gc.collect()


# Compatibility name used by earlier callers and tests.
ControlExpertBridge = PServerSession
