"""docs/OPERATIONS.md must match what the registry generates."""

import importlib.util
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
GENERATOR = REPOSITORY / "tools" / "gen_operations_doc.py"


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_operations_doc", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OperationsDocTests(unittest.TestCase):
    def test_operations_doc_matches_the_registry(self):
        generator = load_generator()
        expected = generator.render()
        actual = (REPOSITORY / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
        self.assertEqual(actual.replace("\r\n", "\n"), expected,
                         "docs/OPERATIONS.md is out of date; run tools/gen_operations_doc.py")

    def test_every_operation_appears_once(self):
        from schneider_plc_rtu_mcp.api import load_operations

        text = (REPOSITORY / "docs" / "OPERATIONS.md").read_text(encoding="utf-8")
        for op in load_operations():
            self.assertEqual(text.count(f"| `{op.name}` |"), 1, op.name)


if __name__ == "__main__":
    unittest.main()
