"""Typed return models for the most-used operations.

These are ``TypedDict`` classes with ``total=False``: the operation bodies
still return plain dictionaries, and a key appears only when the vendor
runtime supplied it. The models document the shape for code-mode stubs and
``docs/API.md``; classic tools keep their v0.20 ``dict`` output schema.
"""

from __future__ import annotations

from typing import Any, TypedDict


class CpuInfo(TypedDict, total=False):
    family: str
    part_number: str
    version: str


class ProjectInfo(TypedDict, total=False):
    """The open Control Expert project."""

    name: str
    comment: str
    file: str
    version: str
    modified: bool
    build_state: str
    cpu: CpuInfo


class TicketBrief(TypedDict, total=False):
    ticket_id: str
    op: str
    target: dict
    expires_at: str


class SessionStatus(TypedDict, total=False):
    """Session status: broker, open application and project, pending tickets, code mode."""

    session: str
    broker_progid: str
    oem_context: str | None
    libset_version: str | None
    server_version: str
    installation_path: str
    project: ProjectInfo
    project_error: str
    pending_tickets: list[TicketBrief]
    code_mode: dict


class ProjectOpened(TypedDict, total=False):
    """Result of opening a project: its info plus how it was opened."""

    opened: str
    project: ProjectInfo
    archive_materialization: dict


class Variable(TypedDict, total=False):
    name: str
    type: str
    comment: str
    address: str
    initial_value: str


class VariableList(TypedDict, total=False):
    total_variables: int
    returned: int
    variables: list[Variable]


class SectionText(TypedDict, total=False):
    """One logic section exported as Control Expert XML."""

    task: str
    section: str
    language: str
    xml: str


class BuildResult(TypedDict, total=False):
    build_state: str
    note: str
    full_rebuild_fallback: bool
    error: str
    error_kind: str  # libset_inconsistent or incremental_build_unavailable
    libset_inconsistent_count: int
    analysis: dict
    guidance: str
    output: str


class ConfigRecord(TypedDict, total=False):
    key: str
    descriptor: str
    encoded_characters: int


class ConfigDtm(TypedDict, total=False):
    index: int
    id: str
    in_topology: bool
    instance_record_count: int
    records: list[ConfigRecord]


class ConfigInventory(TypedDict, total=False):
    """RemoteConnect FDT/DTM topology and configuration-object index (read-only metadata)."""

    bundle: dict
    project_id: str
    dtms: list[ConfigDtm]
    topology_ids: list[str]
    record_groups: list[dict]
    safety: dict


class ConfigExport(TypedDict, total=False):
    """A native RemoteConnect configuration XLS exported from a temporary project copy."""

    source: str
    output: str
    native: dict
    workbook: dict
    source_modified: bool
    ok: bool


class TagValues(TypedDict, total=False):
    """Live Modbus values by tag, and per-tag errors."""

    values: dict[str, Any]
    errors: dict[str, str]


class SavedData(TypedDict):
    name: str
    path: str
    bytes: int


MODELS = (
    CpuInfo, ProjectInfo, TicketBrief, SessionStatus, ProjectOpened, Variable, VariableList, SectionText,
    BuildResult, ConfigRecord, ConfigDtm, ConfigInventory, ConfigExport, TagValues, SavedData,
)
