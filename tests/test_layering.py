"""Static import-direction checks for the package layers.

Every import statement is parsed with ``ast`` (including imports inside
functions, so lazy imports cannot hide a layering leak) and resolved to an
absolute module name.
"""

import ast
import sys
import unittest
from pathlib import Path

PACKAGE = "schneider_plc_rtu_mcp"
ROOT = Path(__file__).resolve().parents[1] / "src" / PACKAGE

# Layer -> layers it must never import.
FORBIDDEN = {
    "core": {"pserver", "products", "fieldbus", "api", "mcp", "codemode"},
    "pserver": {"api", "mcp", "codemode"},
    "products": {"api", "mcp", "codemode"},
    "fieldbus": {"api", "mcp", "codemode"},
    "api": {"mcp", "codemode"},
    "codemode": {"pserver", "products", "fieldbus", "mcp", "api"},
}
# The code-mode worker runs model-written scripts: standard library only.
WORKER = ROOT / "codemode" / "worker.py"


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path: Path) -> list[tuple[int, str]]:
    """Absolute names of every module imported anywhere in one source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    name = module_name(path)
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                if node.level > 1:
                    base = base[: len(base) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            found.append((node.lineno, target))
            # "from . import api" style imports name submodules directly.
            found.extend((node.lineno, f"{target}.{alias.name}") for alias in node.names)
    return found


def layer_of(module: str) -> str | None:
    parts = module.split(".")
    if len(parts) < 2 or parts[0] != PACKAGE:
        return None
    return parts[1]


class LayeringTests(unittest.TestCase):
    def test_resolver_handles_relative_imports(self):
        sample = ROOT / "mcp" / "app.py"
        targets = {target for _, target in imported_modules(sample)}
        self.assertIn(f"{PACKAGE}.core.settings", targets)

    def test_import_direction(self):
        violations = []
        for path in sorted(ROOT.rglob("*.py")):
            source_layer = layer_of(module_name(path))
            banned = FORBIDDEN.get(source_layer, set())
            for line, target in imported_modules(path):
                if layer_of(target) in banned:
                    violations.append(f"{path.relative_to(ROOT)}:{line} imports {target}")
        self.assertEqual(violations, [])

    def test_worker_imports_only_the_standard_library(self):
        imports = imported_modules(WORKER)
        self.assertTrue(imports)
        problems = [f"worker.py:{line} imports {target}" for line, target in imports
                    if target.split(".")[0] not in sys.stdlib_module_names]
        self.assertEqual(problems, [])
        package = [target for _, target in imports if target.startswith(PACKAGE)]
        self.assertEqual(package, [])


if __name__ == "__main__":
    unittest.main()
