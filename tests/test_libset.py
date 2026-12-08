"""Libset selection, archive opening and build classification, using fakes only."""

import os
import sys
import tempfile
import types
import unittest
import zipfile
from unittest.mock import patch

from schneider_plc_rtu_mcp.core.settings import Settings
from schneider_plc_rtu_mcp.products.remoteconnect.logic_archive import STA_ARCHIVES
from schneider_plc_rtu_mcp.pserver.broker import BrokerProfile, normalise_libset, select_profile
from schneider_plc_rtu_mcp.pserver.errors import (
    CEError,
    count_libset_inconsistencies,
    count_reported_errors,
)
from schneider_plc_rtu_mcp.pserver.session import ControlExpertBridge

LIBSET_LINES = "\n".join(
    f'Linker - "{n}" ["_{n}"] not valid due to Project/Libset inconsistency. '
    "Please update the Project with Library"
    for n in ("TON", "TOF", "CTU")
)


class NormaliseTests(unittest.TestCase):
    def test_values(self):
        for raw, expected in (
            ("", "KEEP"), (" keep ", "KEEP"), ("latest", "LATEST"),
            ("16.2", "V16.2"), ("v16.2", "V16.2"), ("V15.3.1", "V15.3.1"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalise_libset(raw), expected)

    def test_invalid(self):
        with self.assertRaisesRegex(CEError, "SEMCP_LIBSET_VERSION"):
            normalise_libset("newest")

    def test_effective_libset_by_product(self):
        self.assertEqual(BrokerProfile().effective_libset, "")
        self.assertEqual(BrokerProfile(xpdf="x").effective_libset, "KEEP")
        settings = Settings.from_env({"SEMCP_XPDF_CONTEXT": "x.xpdf", "SEMCP_LIBSET_VERSION": "16.2"})
        self.assertEqual(select_profile(settings).effective_libset, "V16.2")


class FakeApp:
    def __init__(self, log, fail_archive=False, fail_apx=False):
        self.log, self.fail_archive, self.fail_apx = log, fail_archive, fail_apx

    def OpenArchiveWithLibsetVersion(self, path, libset, pwd):
        self.log.append(("archive", os.path.basename(path), libset, pwd))
        if self.fail_archive:
            raise RuntimeError("archive loader unavailable")

    def OpenAPXWithLibsetVersion(self, apx, apd, libset):
        self.log.append(("apx", apx, apd, libset))
        if self.fail_apx:
            raise RuntimeError("apx failed")

    def OpenApplicationWithPServerBrokerContext(self, *a):  # pragma: no cover
        raise AssertionError

    def ProjectClose(self):
        self.log.append(("close",))


class FakeProject:
    InfoBuildState = 0

    def SaveAs(self, path):
        with open(path, "wb") as fh:
            fh.write(b"stu")


class FakeBroker:
    def __init__(self, log, **flags):
        self.log, self.flags = log, flags

    def NewApplicationWithPServerBrokerContext(self, ctx):
        self.log.append(("context", ctx.LibSetVersion))
        return FakeApp(self.log, **self.flags)

    def OpenApplicationWithPServerBrokerContext(self, path, ctx):
        self.log.append(("open_stu", ctx.LibSetVersion))
        return FakeApp(self.log)


class Bridge(ControlExpertBridge):
    def _init_com(self):
        pass

    def _uninit_com(self):
        pass

    def _project(self, write=True):
        return FakeProject()


class OpenArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = []
        self.archive = os.path.join(self.tmp.name, "demo.STA")
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("BinAppli/Station.apx", b"APX")
            z.writestr("BinAppli/Station.apd", b"APD")
        self.xpdf = os.path.join(self.tmp.name, "ctx.xpdf")
        with open(self.xpdf, "w") as fh:
            fh.write("payload")
        self.original = self.read_archive()

    def read_archive(self):
        with open(self.archive, "rb") as fh:
            return fh.read()

    def open(self, libset="", **flags):
        settings = Settings.from_env({"SEMCP_XPDF_CONTEXT": self.xpdf, "SEMCP_LIBSET_VERSION": libset})
        bridge = Bridge(settings=settings, sta_archives=STA_ARCHIVES)
        self.addCleanup(bridge.shutdown)
        log = self.log

        class Ctx:
            XpdfContext = ""
            LibSetVersion = ""

        win32com = types.ModuleType("win32com")
        client = types.ModuleType("win32com.client")
        client.Dispatch = lambda progid: Ctx()
        win32com.client = client
        broker = FakeBroker(log, **flags)
        with patch.dict(sys.modules, {"win32com": win32com, "win32com.client": client}), \
                patch.dict("os.environ", {"LOCALAPPDATA": self.tmp.name}), \
                patch.object(Bridge, "_broker", staticmethod(lambda profile: broker)):
            result = bridge._do_open_project(self.archive)
            return bridge, result

    def test_default_keep_uses_vendor_archive_open(self):
        _, result = self.open()
        self.assertIn(("context", "KEEP"), self.log)
        self.assertIn(("archive", "demo.STA", "KEEP", ""), self.log)
        self.assertFalse([e for e in self.log if e[0] == "apx"])
        info = result["archive_materialization"]
        self.assertEqual(info["method"], "OpenArchiveWithLibsetVersion")
        self.assertEqual(info["libset"], "KEEP")
        self.assertNotIn("apx", info)
        self.assertEqual(self.read_archive(), self.original)
        self.assertTrue(os.path.isfile(info["materialized_stu"]))

    def test_explicit_version_is_normalised_for_context_and_call(self):
        self.open("16.2")
        self.assertIn(("context", "V16.2"), self.log)
        self.assertIn(("archive", "demo.STA", "V16.2", ""), self.log)

    def test_falls_back_to_apx_with_same_libset(self):
        _, result = self.open("latest", fail_archive=True)
        self.assertIn(("apx", b"APX", b"APD", "LATEST"), self.log)
        info = result["archive_materialization"]
        self.assertEqual(info["method"], "OpenAPXWithLibsetVersion")
        self.assertIn("archive loader unavailable", info["archive_open_error"])

    def test_both_methods_failing_raises(self):
        with self.assertRaisesRegex(CEError, "OpenArchiveWithLibsetVersion.*OpenAPXWithLibsetVersion"):
            self.open(fail_archive=True, fail_apx=True)

    def test_cached_second_open_passes_context_libset_for_stu(self):
        bridge, _ = self.open()
        bridge._app = None
        self.log.clear()
        _, result = self.open()
        self.assertEqual(result["archive_materialization"]["method"], "pristine cache")
        self.assertIn(("open_stu", "KEEP"), self.log)

    def test_status_reports_effective_libset(self):
        settings = Settings.from_env({"SEMCP_XPDF_CONTEXT": self.xpdf, "SEMCP_LIBSET_VERSION": "15.3"})
        bridge = Bridge(settings=settings)
        self.addCleanup(bridge.shutdown)
        self.assertEqual(bridge._do_get_status()["libset_version"], "V15.3")
        bridge2 = Bridge(settings=Settings.from_env({}))
        self.addCleanup(bridge2.shutdown)
        self.assertIsNone(bridge2._do_get_status()["libset_version"])


class FakeBuildProject:
    InfoBuildState = 0

    def __init__(self, build_exc=None, build_all_exc=None, owner=None):
        self.build_exc, self.build_all_exc, self.owner = build_exc, build_all_exc, owner
        self.calls = []

    def Build(self):
        self.calls.append("Build")
        if self.build_exc:
            raise self.build_exc

    def BuildAll(self):
        self.calls.append("BuildAll")
        self.owner.text = LIBSET_LINES + "\nProcess failed : 3 Error(s)"
        if self.build_all_exc:
            raise self.build_all_exc

    def Analyze(self):
        self.calls.append("Analyze")
        self.owner.text = "Analyze : 0 Error(s), 0 Warning(s)"


class BuildBridge(Bridge):
    text = ""

    def _do_read_output_window(self):
        return self.text


class BuildTests(unittest.TestCase):
    def bridge(self, **kw):
        b = BuildBridge()
        self.addCleanup(b.shutdown)
        b.proj = FakeBuildProject(owner=b, **kw)
        b._project = lambda write=True: b.proj
        return b

    def test_pattern_helpers(self):
        self.assertEqual(count_libset_inconsistencies(LIBSET_LINES), 3)
        self.assertEqual(count_libset_inconsistencies(None), 0)
        self.assertEqual(count_reported_errors("x\nProcess failed : 3 Error(s)\n0 Error(s)"), 0)

    def test_libset_inconsistency_is_classified(self):
        b = self.bridge(build_all_exc=RuntimeError("Process failed"))
        result = b._do_build(True)
        self.assertEqual(result["error_kind"], "libset_inconsistent")
        self.assertEqual(result["libset_inconsistent_count"], 3)
        self.assertEqual(result["analysis"], {"passed": True, "error_count": 0})
        self.assertIn("not a logic error", result["guidance"])
        self.assertIn("error", result)
        self.assertIn("Project/Libset inconsistency", result["output"])
        self.assertIn("3 Error(s)", result["output"])
        self.assertEqual(b.proj.calls, ["BuildAll", "Analyze"])

    def test_clean_build_has_no_kind(self):
        b = self.bridge()
        b.proj.BuildAll = lambda: None
        result = b._do_build(True)
        self.assertNotIn("error_kind", result)
        self.assertNotIn("error", result)

    def test_fallback_is_reported_by_default(self):
        b = self.bridge(build_exc=RuntimeError("Build changes function not available"))
        b.proj.BuildAll = lambda: None
        result = b._do_build(False)
        self.assertTrue(result["full_rebuild_fallback"])
        self.assertIn("full rebuild", result["note"])
        self.assertNotIn("error", result)

    def test_fallback_can_be_disabled(self):
        b = self.bridge(build_exc=RuntimeError("Build changes function not available"))
        result = b._do_build(False, allow_full_rebuild_fallback=False)
        self.assertEqual(result["error_kind"], "incremental_build_unavailable")
        self.assertEqual(b.proj.calls, ["Build"])
        self.assertNotIn("full_rebuild_fallback", result)


if __name__ == "__main__":
    unittest.main()
