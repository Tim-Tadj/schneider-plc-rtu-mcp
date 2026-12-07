"""Full-project ZEF export, patch and reimport."""

from __future__ import annotations

import os

from . import constants as C
from .errors import CEError, _format_com_error


class ZefArchiveMixin:
    """Reload a project from an edited exchange archive with rollback."""

    def _reimport_zef(self, new_zef: str, orig_zef: str, orig_path, fail_hint: str) -> None:
        """Reload an edited export, attempting rollback and retaining recovery
        files if the vendor rejects both versions. Report restoration only
        after it actually succeeds."""
        profile = self._profile or self._select_profile()
        broker = self._broker(profile)
        self._do_close(False)
        try:
            self._app = self._new_native_application(broker, profile)
            self._app.ImportProject(new_zef)
        except Exception as exc:
            msg = _format_com_error(exc)
            del exc
            try:
                self._do_close(False)
                self._app = self._new_native_application(broker, profile)
                self._app.ImportProject(orig_zef)
                self._project_path = orig_path
                self._needs_saveas = orig_path is not None
            except Exception as recovery_exc:
                self._recovery_archives.update((orig_zef, new_zef))
                raise CEError(
                    f"Project reload failed ({msg}) and restoring the original export "
                    f"also failed ({_format_com_error(recovery_exc)}). The project has "
                    "not been restored. Recovery exports have been preserved at "
                    f"{orig_zef} and {new_zef}. Inspect the application before proceeding."
                ) from None
            raise CEError(fail_hint.format(error=msg)) from None

    def _do_zef_patch(self, patchers: dict) -> dict:
        """Export the project to a full ZEF, run each patcher (entry name ->
        bytes-in/bytes-out callable) on its archive entry, reimport the patched
        archive. The project is reloaded and UNSAVED afterwards."""
        import zipfile

        proj = self._project(write=True)
        orig_path = self._project_path  # restore so save_project(None) still works
        zef = self._temp_path(".zef")
        new_zef = self._temp_path("_mod.zef")
        proj.Export(zef, C.EXPORT_PROJECT_FULL)
        del proj
        try:
            patched = []
            with zipfile.ZipFile(zef) as src, zipfile.ZipFile(
                new_zef, "w", zipfile.ZIP_DEFLATED
            ) as dst:
                names = set(src.namelist())
                missing = [n for n in patchers if n not in names]
                if missing:
                    raise CEError(f"ZEF entries not found: {missing}")
                for item in src.infolist():
                    data = src.read(item.filename)
                    if item.filename in patchers:
                        data = patchers[item.filename](data)
                        patched.append(item.filename)
                    dst.writestr(item, data)
            # ImportProject leaves the in-memory project without a .stu binding;
            # remember the source path so save_project(None) does a SaveAs to it.
            self._reimport_zef(
                new_zef, zef, orig_path,
                "Project reload failed after patching ({error}). The original "
                "project has been restored (unsaved).",
            )
            self._project_path = orig_path
            self._needs_saveas = orig_path is not None
            return {"patched_entries": patched, "reloaded": True}
        finally:
            for p in (zef, new_zef):
                if p not in self._recovery_archives:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
