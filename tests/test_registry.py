import inspect
import unittest

from schneider_plc_rtu_mcp.core.errors import RegistrationError, UnknownOperationError
from schneider_plc_rtu_mcp.core.paths import PathArg, ReadPath, WritePath, XmlArg, XmlFilePath, XmlText, marker_of
from schneider_plc_rtu_mcp.core.registry import Effect, Registry, operation


def sample_registry():
    registry = Registry()

    @operation("ce.variables.list", Effect.READ, tool="list_variables", registry=registry)
    def list_variables(ctx, name_filter: str = "") -> dict:
        """List global variables with type, comment and address."""
        return {}

    @operation("ce.variables.create", Effect.EDIT_SESSION, tool="create_variable", registry=registry)
    def create_variable(ctx, name: str, type_name: str) -> dict:
        """Create a global variable in the open project."""
        return {}

    @operation("rc.config.export", Effect.EDIT_COPY, registry=registry)
    def export(ctx, source_path: ReadPath, output_path: WritePath) -> dict:
        """Export the x70 controller configuration to a native workbook."""
        return {}

    return registry


class RegistryTests(unittest.TestCase):
    def test_missing_or_invalid_effect_fails_closed(self):
        registry = Registry()
        with self.assertRaises(TypeError):
            operation("ce.thing.read")  # effect is required

        for effect in (None, "read", 1):
            with self.subTest(effect=effect), self.assertRaises(RegistrationError):
                @operation("ce.thing.read", effect, registry=registry)
                def read(ctx) -> dict:
                    """Read a thing."""
        self.assertEqual(len(registry), 0)

    def test_invalid_names_docstrings_and_parameters_fail(self):
        registry = Registry()
        cases = {
            "Bad.Name": lambda ctx: None,
            "nodots": lambda ctx: None,
        }
        for name, function in cases.items():
            function.__doc__ = "Doc."
            with self.subTest(name=name), self.assertRaises(RegistrationError):
                operation(name, Effect.READ, registry=registry)(function)

        def undocumented(ctx):
            pass
        with self.assertRaises(RegistrationError):
            operation("ce.x.undocumented", Effect.READ, registry=registry)(undocumented)

        def variadic(ctx, **kwargs):
            """Doc."""
        with self.assertRaises(RegistrationError):
            operation("ce.x.variadic", Effect.READ, registry=registry)(variadic)

        def lowered(ctx):
            """Doc."""
        with self.assertRaises(RegistrationError):
            operation("ce.x.lowered", Effect.SAVE, min_profile="inspect", registry=registry)(lowered)

    def test_duplicate_names_and_tools_are_rejected(self):
        registry = sample_registry()

        def again(ctx) -> dict:
            """Again."""
        with self.assertRaisesRegex(RegistrationError, "Duplicate operation"):
            operation("ce.variables.list", Effect.READ, registry=registry)(again)
        with self.assertRaisesRegex(RegistrationError, "Duplicate tool"):
            operation("ce.variables.other", Effect.READ, tool="list_variables", registry=registry)(again)

    def test_lookup_by_name_tool_and_namespace(self):
        registry = sample_registry()
        op = registry.get("ce.variables.list")
        self.assertIs(registry.get("list_variables"), op)
        self.assertIs(registry.by_tool("list_variables"), op)
        self.assertEqual(op.namespace, "ce.variables")
        self.assertEqual(op.tool_name, "list_variables")
        self.assertEqual(registry.get("rc.config.export").tool_name, "rc_config_export")
        self.assertEqual([o.name for o in registry.in_namespace("ce")],
                         ["ce.variables.create", "ce.variables.list"])
        self.assertEqual(registry.namespaces(), ["ce.variables", "rc.config"])

    def test_signature_hides_context_and_keeps_hints(self):
        op = sample_registry().get("rc.config.export")
        self.assertEqual(list(op.signature.parameters), ["source_path", "output_path"])
        self.assertEqual(op.returns, dict)
        self.assertEqual(op.hints["return"], dict)
        self.assertEqual(op.markers, {"source_path": PathArg(), "output_path": PathArg(write=True)})
        self.assertTrue(op.mutation)
        self.assertEqual(op.min_profile, "offline")
        self.assertEqual(op.summary, "Export the x70 controller configuration to a native workbook.")

    def test_unknown_names_list_nearest_matches(self):
        registry = sample_registry()
        for typo, expected in (("ce.variables.lst", "ce.variables.list"),
                               ("list_variable", "ce.variables.list"),
                               ("variables.create", "ce.variables.create")):
            with self.subTest(typo=typo):
                with self.assertRaises(UnknownOperationError) as caught:
                    registry.get(typo)
                self.assertIn(expected, caught.exception.suggestions)
                self.assertIn(expected, str(caught.exception))
                self.assertIsInstance(caught.exception, LookupError)

    def test_search_ranks_name_matches_first(self):
        registry = sample_registry()
        ranked = registry.search("create variable")
        self.assertEqual(ranked[0][1].name, "ce.variables.create")
        self.assertEqual(registry.search("workbook")[0][1].name, "rc.config.export")
        self.assertEqual(registry.search(""), [])
        self.assertEqual(registry.search("zzzz"), [])

    def test_overlay_does_not_change_the_original(self):
        registry = sample_registry()
        overlay = registry.overlay()

        def extra(ctx) -> dict:
            """Extra."""
        operation("ce.extra.op", Effect.READ, registry=overlay)(extra)
        self.assertIn("ce.extra.op", overlay)
        self.assertNotIn("ce.extra.op", registry)


class PathTypingTests(unittest.TestCase):
    def test_markers(self):
        self.assertEqual(marker_of(ReadPath), PathArg())
        self.assertEqual(marker_of(WritePath), PathArg(write=True))
        self.assertEqual(marker_of(XmlFilePath), PathArg(xml_file=True))
        self.assertEqual(marker_of(XmlText), XmlArg())
        self.assertEqual(marker_of(ReadPath | None), PathArg())
        self.assertIsNone(marker_of(str))
        self.assertIsNone(marker_of(inspect.Parameter.empty))

    def test_markers_do_not_change_the_json_schema(self):
        from pydantic import TypeAdapter
        for alias in (ReadPath, WritePath, XmlFilePath, XmlText):
            self.assertEqual(TypeAdapter(alias).json_schema(), TypeAdapter(str).json_schema())


if __name__ == "__main__":
    unittest.main()
