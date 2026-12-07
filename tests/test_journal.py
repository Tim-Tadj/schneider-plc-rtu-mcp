import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from schneider_plc_rtu_mcp.core.journal import REDACTED, Journal, digest_and_preview, redact


def record(journal, **overrides):
    values = dict(caller="tool", op="ce.variables.list", arguments={"name_filter": "Pump"},
                  effect="read", mutation=False, ok=True, error=None, duration_ms=1.25)
    values.update(overrides)
    return journal.record(**values)


class JournalTests(unittest.TestCase):
    def test_writes_one_jsonl_line_per_call_under_the_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal.for_workspace(directory)
            first = record(journal)
            record(journal, op="ce.variables.create", effect="edit_session", mutation=True,
                   ok=False, error="boom")
            files = list((Path(directory) / ".semcp" / "journal").glob("*.jsonl"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].name, first["ts"][:10] + ".jsonl")
            lines = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
            self.assertEqual([line["op"] for line in lines], ["ce.variables.list", "ce.variables.create"])
            self.assertEqual(lines[1]["mutation"], True)
            self.assertEqual(lines[1]["error"], "boom")
            self.assertEqual(set(lines[0]), {"ts", "caller", "op", "effect", "mutation", "ok", "error",
                                             "duration_ms", "args_sha256", "args_preview"})
            self.assertEqual(len(lines[0]["args_sha256"]), 64)

    def test_secret_arguments_are_redacted_everywhere(self):
        arguments = {"password": "hunter2", "nested": {"API_Key": "abc", "ok": 1},
                     "items": [{"token": "t"}], "plc_secret": "s", "name": "Pump1"}
        safe = redact(arguments)
        self.assertEqual(safe["password"], REDACTED)
        self.assertEqual(safe["nested"], {"API_Key": REDACTED, "ok": 1})
        self.assertEqual(safe["items"], [{"token": REDACTED}])
        self.assertEqual(safe["plc_secret"], REDACTED)
        self.assertEqual(safe["name"], "Pump1")
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal.for_workspace(directory)
            record(journal, arguments=arguments)
            text = next((Path(directory) / ".semcp" / "journal").glob("*.jsonl")).read_text(encoding="utf-8")
        for secret in ("hunter2", "abc", '"t"', '"s"'):
            self.assertNotIn(secret, text)

    def test_digest_is_canonical_and_preview_is_bounded(self):
        a, _ = digest_and_preview({"b": 1, "a": [1, 2]})
        b, _ = digest_and_preview({"a": [1, 2], "b": 1})
        self.assertEqual(a, b)
        _, preview = digest_and_preview({"st_source": "x" * 5000, "more": list(range(100))})
        self.assertLess(len(preview), 300)

    def test_never_throws(self):
        with tempfile.TemporaryDirectory() as directory:
            blocker = Path(directory) / "file"
            blocker.write_text("not a directory")
            journal = Journal(blocker / "journal")
            self.assertIsNone(record(journal))
        journal = Journal(None)
        self.assertIsNotNone(record(journal, arguments={"x": object()}))
        with patch("schneider_plc_rtu_mcp.core.journal.digest_and_preview", side_effect=RuntimeError("bad")):
            self.assertIsNone(record(journal))


if __name__ == "__main__":
    unittest.main()
