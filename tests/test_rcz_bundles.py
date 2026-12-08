"""RCZ extraction, discovery and staging with synthetic archives (no vendor files)."""

import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from schneider_plc_rtu_mcp.products.remoteconnect import rcz as rcz_module
from schneider_plc_rtu_mcp.products.remoteconnect.bundle import discover_bundle, inspect_project
from schneider_plc_rtu_mcp.products.remoteconnect.native import client
from schneider_plc_rtu_mcp.products.remoteconnect.native.client import NativeBridgeError, export_configuration
from schneider_plc_rtu_mcp.products.remoteconnect.rcz import RczError, extract_rcz, is_reserved_name
from schneider_plc_rtu_mcp.products.remoteconnect import staging as staging_module
from schneider_plc_rtu_mcp.products.remoteconnect.staging import stage_bundle

PRJ = b'<?xml version="1.0"?><Project ProjectId="p1"><DTMs><DTM Id="d1"/></DTMs></Project>'


def make_rcz(path, entries=None, *, symlink=None):
    entries = entries if entries is not None else {"Site.PRJ": PRJ, "Site.STA": b"logic", "version.txt": b"1.2\n"}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "target")
    return Path(path)


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_extracts_project_files_with_flat_names(self):
        archive = make_rcz(self.root / "Site.RCZ")
        before = archive.read_bytes()
        result = extract_rcz(archive, self.root / "out")
        self.assertEqual(sorted(Path(p).name for p in result["files"].values()), ["Site.prj", "Site.sta", "version.txt"])
        self.assertEqual(result["version"], "1.2")
        self.assertEqual(archive.read_bytes(), before)

    def test_unsafe_names_are_rejected_and_nothing_is_left(self):
        for name in ("../evil.PRJ", "..\\evil.PRJ", "/abs.PRJ", "C:evil.PRJ", "a/../../b.PRJ"):
            with self.subTest(name=name):
                archive = make_rcz(self.root / "bad.RCZ", {"Site.PRJ": PRJ, name: b"x"})
                with self.assertRaisesRegex(RczError, "Unsafe"):
                    extract_rcz(archive, self.root / "bad-out")
                self.assertFalse((self.root / "bad-out").exists())
                self.assertFalse((self.root.parent / "evil.PRJ").exists())

    def test_symlink_duplicate_and_missing_prj_are_rejected(self):
        with self.assertRaisesRegex(RczError, "symbolic link"):
            extract_rcz(make_rcz(self.root / "a.RCZ", symlink="link.STA"), self.root / "o1")
        with self.assertRaisesRegex(RczError, "Duplicate"):
            extract_rcz(make_rcz(self.root / "b.RCZ", {"Site.PRJ": PRJ, "SITE.prj": PRJ}), self.root / "o2")
        with self.assertRaisesRegex(RczError, "does not contain a .PRJ"):
            extract_rcz(make_rcz(self.root / "c.RCZ", {"Site.STA": b"x"}), self.root / "o3")
        with self.assertRaisesRegex(RczError, "both a .STA and a .STU"):
            extract_rcz(make_rcz(self.root / "d.RCZ", {"S.PRJ": PRJ, "S.STA": b"1", "S.STU": b"2"}), self.root / "o4")

    def test_limits_are_enforced(self):
        archive = make_rcz(self.root / "big.RCZ", {"Site.PRJ": PRJ, "Site.STA": b"x" * 4096})
        with patch.object(rcz_module, "MAX_MEMBER_BYTES", 1024), self.assertRaisesRegex(RczError, "size limit"):
            extract_rcz(archive, self.root / "o1")
        with patch.object(rcz_module, "MAX_RCZ_ENTRIES", 1), self.assertRaisesRegex(RczError, "entries"):
            extract_rcz(archive, self.root / "o2")
        bomb = make_rcz(self.root / "bomb.RCZ", {"Site.PRJ": PRJ, "Site.STA": b"\0" * 4_000_000})
        with self.assertRaisesRegex(RczError, "compression ratio"):
            extract_rcz(bomb, self.root / "o3")

    def test_not_a_zip_and_nonempty_destination(self):
        fake = self.root / "fake.RCZ"
        fake.write_bytes(b"not a zip")
        with self.assertRaisesRegex(RczError, "Cannot read"):
            extract_rcz(fake, self.root / "o1")
        full = self.root / "full"
        full.mkdir()
        (full / "x").write_text("x")
        with self.assertRaisesRegex(RczError, "not empty"):
            extract_rcz(make_rcz(self.root / "ok.RCZ"), full)
        self.assertTrue((full / "x").exists())

    def test_reserved_device_names_are_rejected(self):
        for name in ("CON.PRJ", "nul.sta", "Com1.txt", "LPT9", "aux.x.y"):
            with self.subTest(name=name):
                archive = make_rcz(self.root / "r.RCZ", {"Site.PRJ": PRJ, name: b"x"})
                with self.assertRaisesRegex(RczError, "Unsafe"):
                    extract_rcz(archive, self.root / "r-out")
        with self.assertRaisesRegex(RczError, "Unsafe"):
            extract_rcz(make_rcz(self.root / "s.RCZ", {"PRN.PRJ": PRJ}), self.root / "s-out")
        self.assertTrue(is_reserved_name("dir/CON.txt"))
        self.assertFalse(is_reserved_name("CONSOLE.PRJ"))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.archive = make_rcz(self.root / "Site.RCZ")

    def test_default_discovery_does_not_open_the_archive(self):
        bundle = discover_bundle(str(self.archive))
        self.assertEqual(set(bundle["files"]), {"rcz"})
        self.assertFalse(bundle["complete"])

    def test_extracting_discovery_returns_a_complete_pair(self):
        bundle = discover_bundle(str(self.archive), extract_rcz=True, rcz_extract_dir=str(self.root / "x"))
        self.assertTrue(bundle["complete"])
        self.assertTrue(Path(bundle["files"]["prj"]).is_file())
        self.assertEqual(bundle["extracted_from_rcz"], str(self.archive.resolve()))
        self.assertTrue(bundle["logic_file"].lower().endswith(".sta"))

    def test_inspect_project_reads_extracted_prj(self):
        before = set(self.root.iterdir())
        info = inspect_project(str(self.archive))
        self.assertTrue(info["complete"])
        self.assertTrue(info["extraction_removed"])
        self.assertEqual(info["extracted_members"]["prj"], "Site.prj")
        self.assertFalse(Path(info["extracted_directory"] or "nowhere").exists())
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(info["configuration"]["dtm_count"], 1)
        self.assertTrue(info["archive"]["zip_compatible"])

    def test_malicious_rcz_is_a_value_error(self):
        bad = make_rcz(self.root / "Bad.RCZ", {"Bad.PRJ": PRJ, "../x.STA": b"x"})
        with self.assertRaises(ValueError):
            discover_bundle(str(bad), extract_rcz=True, rcz_extract_dir=str(self.root / "x"))
        with self.assertRaises(ValueError):
            discover_bundle(str(self.archive), extract_rcz=True)


class StagingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.source = self.root / "src"
        self.out = self.root / "out"
        self.source.mkdir()

    def test_rcz_is_extracted_into_output_only(self):
        archive = make_rcz(self.source / "Site.RCZ")
        before = archive.read_bytes()
        result = stage_bundle(str(archive), str(self.out))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["Site.prj", "Site.sta", "version.txt"])
        self.assertEqual(result["method"], "rcz_extract")
        self.assertEqual(archive.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.source.iterdir()), ["Site.RCZ"])

    def test_loose_set_and_csv_are_copied(self):
        for name in ("Site.PRJ", "Site.STA", "Site_params.csv", "Other.csv"):
            (self.source / name).write_bytes(name.encode())
        result = stage_bundle(str(self.source / "Site.STA"), str(self.out))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["Site.PRJ", "Site.STA", "Site_params.csv"])
        self.assertEqual((self.out / "Site.PRJ").read_bytes(), b"Site.PRJ")
        self.assertEqual(result["method"], "copy")
        no_csv = stage_bundle(str(self.source / "Site.PRJ"), str(self.root / "out2"), include_csv=False)
        self.assertEqual(len(no_csv["staged"]), 2)

    def test_existing_output_needs_overwrite_and_leaves_files_untouched(self):
        (self.source / "Site.PRJ").write_bytes(b"new")
        self.out.mkdir()
        (self.out / "Site.PRJ").write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            stage_bundle(str(self.source / "Site.PRJ"), str(self.out))
        self.assertEqual((self.out / "Site.PRJ").read_bytes(), b"old")
        stage_bundle(str(self.source / "Site.PRJ"), str(self.out), overwrite=True)
        self.assertEqual((self.out / "Site.PRJ").read_bytes(), b"new")

    def test_staging_into_the_source_directory_never_overwrites_source(self):
        (self.source / "Site.PRJ").write_bytes(b"original")
        with self.assertRaises(ValueError):
            stage_bundle(str(self.source / "Site.PRJ"), str(self.source), overwrite=True)
        self.assertEqual((self.source / "Site.PRJ").read_bytes(), b"original")

    def test_malicious_rcz_writes_nothing(self):
        archive = make_rcz(self.source / "Bad.RCZ", {"Bad.PRJ": PRJ, "..\\..\\escape.STA": b"x"})
        with self.assertRaises(ValueError):
            stage_bundle(str(archive), str(self.out))
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "escape.STA").exists())

    def test_reserved_names_are_not_staged(self):
        from schneider_plc_rtu_mcp.products.remoteconnect.staging import _destination
        self.out.mkdir()
        for name in ("CON.PRJ", "nul", "com3.csv", "x.prj.", "a:b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                _destination(self.out, name)

    def test_failed_copy_rolls_back_new_files_and_created_directory(self):
        for name in ("Site.PRJ", "Site.STA"):
            (self.source / name).write_bytes(name.encode())
        real = staging_module.publish_copy
        calls = []

        def flaky(source, destination, **options):
            calls.append(destination)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(source, destination, **options)

        with patch.object(staging_module, "publish_copy", flaky), self.assertRaisesRegex(OSError, "rolled back"):
            stage_bundle(str(self.source / "Site.PRJ"), str(self.out))
        self.assertFalse(self.out.exists())

    def test_failed_overwrite_restores_previous_files(self):
        for name in ("Site.PRJ", "Site.STA"):
            (self.source / name).write_bytes(b"new")
        self.out.mkdir()
        (self.out / "Site.PRJ").write_bytes(b"old")
        real = staging_module.publish_copy

        def flaky(source, destination, **options):
            if Path(destination).name == "Site.STA":
                raise OSError("disk full")
            return real(source, destination, **options)

        with patch.object(staging_module, "publish_copy", flaky), self.assertRaises(OSError):
            stage_bundle(str(self.source / "Site.PRJ"), str(self.out), overwrite=True)
        self.assertEqual([p.name for p in self.out.iterdir()], ["Site.PRJ"])
        self.assertEqual((self.out / "Site.PRJ").read_bytes(), b"old")

    def test_read_check_is_applied_to_every_member(self):
        for name in ("Site.PRJ", "Site.STA", "Site.csv"):
            (self.source / name).write_bytes(b"x")
        seen = []
        stage_bundle(str(self.source / "Site.PRJ"), str(self.out), check_read=seen.append)
        self.assertEqual(sorted(Path(p).name for p in seen), ["Site.PRJ", "Site.STA", "Site.csv"])

        def refuse(path):
            raise ValueError("outside read roots")

        with self.assertRaises(ValueError):
            stage_bundle(str(self.source / "Site.PRJ"), str(self.root / "out3"), check_read=refuse)
        self.assertFalse((self.root / "out3").exists())


class StageOperationPolicyTests(unittest.TestCase):
    def test_operation_is_declared_with_write_path_output(self):
        from schneider_plc_rtu_mcp.api import load_operations
        from schneider_plc_rtu_mcp.core.paths import typed_arguments
        from schneider_plc_rtu_mcp.core.registry import Effect

        operation = load_operations().get("rc.project.stage")
        self.assertEqual(operation.effect, Effect.EDIT_COPY)
        markers = typed_arguments(operation.signature)
        self.assertFalse(markers["source_path"].write)
        self.assertTrue(markers["output_dir"].write)


class NativeExportResultTests(unittest.TestCase):
    def export(self, native):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.prj"
            output = Path(directory) / "out.xls"
            source.write_bytes(b"original")
            captured = {}

            def fake_run(project, operation, argument, **options):
                captured.update(options)
                argument.write_bytes(b"workbook")
                return native

            sheets = {"sheets": [{"name": "(1) Settings", "row_count": 2}, {"name": "(2) Objects", "row_count": 1883}]}
            with patch.object(client, "_run", side_effect=fake_run), patch.object(client, "inspect_workbook", return_value=sheets):
                result = export_configuration(str(source), str(output), settle_ms=1000)
            self.assertEqual(source.read_bytes(), b"original")
            return result, captured

    def test_result_has_sheet_counts_hash_and_settle_argument(self):
        result, options = self.export({"export_canceled": False, "export_stable": True})
        self.assertEqual(result["sheet_row_counts"], {"(1) Settings": 2, "(2) Objects": 1883})
        self.assertEqual(len(result["export_sha256"]), 64)
        self.assertEqual(options["extra_args"], {"settle_ms": 1000})
        self.assertGreaterEqual(options["timeout"], 600)

    def test_unstable_native_export_is_an_error(self):
        with self.assertRaises(NativeBridgeError) as caught:
            self.export({"export_canceled": False, "export_stable": False, "export_attempts": [1, 2]})
        self.assertEqual(caught.exception.code, "export_unstable")


if __name__ == "__main__":
    unittest.main()
