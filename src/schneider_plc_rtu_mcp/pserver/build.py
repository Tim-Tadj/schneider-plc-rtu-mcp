"""Build, analysis and project settings."""

from __future__ import annotations

import re
from typing import Any

from . import constants as C
from .errors import (
    LIBSET_INCONSISTENT_GUIDANCE,
    _format_com_error,
    _is_build_changes_unavailable,
    count_libset_inconsistencies,
    count_reported_errors,
)


class BuildMixin:
    """Build, analyse and project-setting operations."""

    def build_project(self, rebuild_all: bool, allow_full_rebuild_fallback: bool = True) -> dict:
        return self._run(self._do_build, rebuild_all, allow_full_rebuild_fallback)

    def _do_build(self, rebuild_all: bool, allow_full_rebuild_fallback: bool = True) -> dict:
        proj = self._project(write=True)
        error: str | None = None
        error_kind: str | None = None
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
            unavailable = not rebuild_all and (
                _is_build_changes_unavailable(exc)
                or "build changes" in (self._do_read_output_window() or "").lower()
            )
            if unavailable and not allow_full_rebuild_fallback:
                error_kind = "incremental_build_unavailable"
                error += (
                    " Incremental build is unavailable (nothing built yet). "
                    "Call again with rebuild_all=True or allow_full_rebuild_fallback=True."
                )
            elif unavailable:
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
            result["full_rebuild_fallback"] = True
            result["note"] = (
                "Incremental build was unavailable (nothing built yet); "
                "performed a full rebuild instead."
            )
        output = self._do_read_output_window()
        affected = count_libset_inconsistencies(output)
        if affected:
            error_kind = "libset_inconsistent"
            result["error_kind"] = error_kind
            result["libset_inconsistent_count"] = affected
            result["analysis"] = self._analysis_after_build(proj)
            result["guidance"] = LIBSET_INCONSISTENT_GUIDANCE
            if not error:
                error = f"Build failed: {affected} function block(s) report a Project/Libset inconsistency."
            else:
                error = f"{error} ({affected} Project/Libset inconsistency lines; see guidance)"
        elif error_kind:
            result["error_kind"] = error_kind
        if error:
            result["error"] = error
        result["output"] = output
        return result

    def _analysis_after_build(self, proj) -> dict:
        """Run the per-section analysis to show it passes when only libsets disagree."""
        try:
            proj.Analyze()
        except Exception as exc:
            analysis: dict[str, Any] = {"passed": False, "error": _format_com_error(exc)}
        else:
            analysis = {"passed": True}
        count = count_reported_errors(self._do_read_output_window())
        if count is not None:
            analysis["error_count"] = count
            analysis["passed"] = analysis["passed"] and count == 0
        return analysis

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
