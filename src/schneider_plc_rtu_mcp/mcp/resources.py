"""MCP resources: the language references, for clients that browse resources."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..api.logic import language_names, language_reference_text


def register_resources(server: FastMCP) -> None:
    """Expose the language references as MCP resources too, so clients that
    browse resources (rather than call tools) discover the authoring guides.
    The get_language_reference tool remains the primary, tool-calling path."""

    @server.resource(
        "reference://languages",
        name="Control Expert language references",
        mime_type="text/plain",
        description="Index of the per-language authoring guides for writing program "
        "logic (also available via the get_language_reference tool).",
    )
    def _languages_index() -> str:
        lines = [
            "Control Expert program-language authoring references. Read one with the "
            "resource reference://language/<LANG> or the get_language_reference tool:",
        ]
        lines += [f"- reference://language/{lang}" for lang in language_names()]
        return "\n".join(lines)

    @server.resource(
        "reference://language/{language}",
        name="Control Expert language reference",
        mime_type="text/plain",
        description="Authoring guide and a validated, buildable example for one "
        "Control Expert language (ST, LD, FBD, SFC, IL).",
    )
    def _language_reference_resource(language: str) -> str:
        return language_reference_text(language)
