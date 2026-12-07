"""Build, analysis and project settings."""

from __future__ import annotations

import re
from typing import Any

from . import constants as C
from .errors import _format_com_error, _is_build_changes_unavailable


class BuildMixin:
    """Build, analyse and project-setting operations."""

    def build_project(self, rebuild_all: bool) -> dict:
        return self._run(self._do_build, rebuild_all)

    def _do_build(self, rebuild_all: bool) -> dict:
        proj = self._project(write=True)
        error: str | None = None
        fell_back = False
        try:
            if rebuild_all:
                proj.BuildAll()
            else:
                proj.Build()
        except Exception as exc:
            error = _format_com_error(exc)
            # On a fresh/just-imported project there are no previously generated
            # changes to build incrementally, so Build() fails with HRESULT
            # 0x80020009. The diagnostic text "Build changes function not
            # available" is written to the OUTPUT WINDOW, not the COM exception
            # (whose EXCEPINFO carries only the generic "Process failed" summary),
            # so check both sources. The actionable recovery is always a full
            # rebuild — do it automatically instead of surfacing a dead-end error.
            if not rebuild_all and (
                _is_build_changes_unavailable(exc)
                or "build changes" in self._do_read_output_window().lower()
            ):
                error = None
                fell_back = True
                try:
                    proj.BuildAll()
                except Exception as exc2:
                    error = _format_com_error(exc2)
        result: dict[str, Any] = {
            "build_state": C.BUILD_STATES.get(int(proj.InfoBuildState), "unknown"),
        }
        if fell_back:
            result["note"] = (
                "Incremental build was unavailable (nothing built yet); "
                "performed a full rebuild instead."
            )
        if error:
            result["error"] = error
        result["output"] = self._do_read_output_window()
        return result

    def get_project_setting(self, ident: str) -> dict:
        return self._run(self._do_get_project_setting, ident)

    def _do_get_project_setting(self, ident: str) -> dict:
        import pythoncom

        proj = self._project(write=False)
        val = self._invoke_out(proj, "GetProjectSettingValue", (ident,),
                               (pythoncom.VT_VARIANT,))
        return {"ident": ident, "value": val}

    def set_project_settings(self, settings: dict[str, str]) -> dict:
        return self._run(self._do_set_project_settings, settings)

    def _do_set_project_settings(self, settings: dict[str, str]) -> dict:
        """Set project settings (e.g. 'unity.multiAssign'='1' to allow chained
        assignments a:=b:=c, 'unity.nestedComment', 'unity.paramNotAssign').
        The COM API only exposes a read (GetProjectSettingValue) and a bulk
        .xso import, so we patch the <entryvalue> elements inside unitpro.xef
        via a full-ZEF round-trip. Project is reloaded and UNSAVED afterwards."""
        changed: list[str] = []

        def patch_xef(data: bytes) -> bytes:
            text = data.decode("utf-8")
            for ident, value in settings.items():
                pat = re.compile(
                    rf'(<entryvalue ident="{re.escape(ident)}" value=")[^"]*(")')
                text, n = pat.subn(rf"\g<1>{value}\g<2>", text)
                if n:
                    changed.append(f"{ident}={value}")
                else:
                    changed.append(f"{ident}=<not found>")
            return text.encode("utf-8")

        result = self._do_zef_patch({"unitpro.xef": patch_xef})
        return {
            "changed": changed, **result,
            "note": "Project reloaded from the patched archive and UNSAVED — "
                    "run build_project, then save_project.",
        }

    def analyze_project(self) -> dict:
        return self._run(self._do_analyze)

    def _do_analyze(self) -> dict:
        proj = self._project(write=True)
        error: str | None = None
        try:
            proj.Analyze()
        except Exception as exc:
            error = _format_com_error(exc)
        result: dict[str, Any] = {
            "build_state": C.BUILD_STATES.get(int(proj.InfoBuildState), "unknown"),
        }
        if error:
            result["error"] = error
        result["output"] = self._do_read_output_window()
        return result

    def _do_read_output_window(self) -> str | None:
        """Read build/import diagnostics. GetContentsAsString takes the output
        tab name and returns a VARIANT (array of lines on some versions)."""
        try:
            ow = self._wrap(self._get_prop(self._ensure_app(), "OutputWindow"))
        except Exception:
            return None
        for tab in ("Build", "build", "Import/export", "User errors", ""):
            try:
                content = self._get_prop(ow, "GetContentsAsString", tab)
                if content is None:
                    continue
                if isinstance(content, (list, tuple)):
                    content = "\n".join(str(line) for line in content)
                text = str(content).strip()
                if text:
                    return text
            except Exception:
                continue
        return None
