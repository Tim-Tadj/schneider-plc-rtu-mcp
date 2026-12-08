"""Offline, sheet-by-sheet comparison of two RemoteConnect configuration workbooks.

Typical use: an offline export against a device read-back export. Only the
network-relevant sheets are compared by default. Table sheets are matched by key
columns (a repeated key is disambiguated by its occurrence order); the
key/value sheets ``(1) Project Settings`` and ``(19) Parameters`` are matched by
``Id``. No vendor software is used.
"""

from __future__ import annotations

from .workbook import BulkEditError, _normalize, _open, _sheet_with_prefix

# prefix -> key columns, or None for an Id/Label/Value sheet.
SHEETS: dict[str, tuple[str, ...] | None] = {
    "(1) Project Settings": None,
    "(3) Physical IO": ("ModuleId",),
    "(7) DNP3 Routing": ("SourcePort", "SourceStart", "SourceEnd"),
    "(8) IP Routing": ("DestinationIpAddr", "SubnetMask"),
    "(18) Serial Ports": ("Port",),
    "(19) Parameters": None,
    "(20) Ethernet Ports": ("Port",),
}
DEFAULT_MAX_DIFFERENCES = 500
# Per-project sequence numbers that always differ between two exports; they are not configuration.
IGNORED_FIELDS = frozenset({"ObjSequenceId"})


def _text(value) -> str:
    value = _normalize(value)
    return "" if value is None else str(value).strip()


def _find(book, prefix: str):
    """The sheet whose name starts with ``prefix``, or None when absent."""
    try:
        return _sheet_with_prefix(book, prefix)
    except BulkEditError:
        return None


def _keyed_rows(sheet, keys: tuple[str, ...] | None) -> tuple[dict[str, dict], list[str]]:
    """{key text: {field: value}} for one sheet, plus the compared field names in order."""
    rows: dict[str, dict] = {}
    if keys is None:
        for row in range(1, sheet.nrows):
            name = _text(sheet.cell_value(row, 0))
            if name:
                rows[name] = {"Value": _text(sheet.cell_value(row, 2) if sheet.ncols > 2 else "")}
        return rows, ["Value"]
    fields = [str(sheet.cell_value(1, col)) for col in range(sheet.ncols)] if sheet.nrows > 1 else []
    fields = [field if field not in IGNORED_FIELDS else "" for field in fields]
    present = [field for field in fields if field]
    seen: dict[str, int] = {}
    for row in range(2, sheet.nrows):
        values = {field: _text(sheet.cell_value(row, col)) for col, field in enumerate(fields) if field}
        if not any(values.values()):
            continue
        key = "/".join(values.get(name, "") for name in keys)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            key = f"{key}#{seen[key]}"
        rows[key] = values
    return rows, present


def diff_workbooks(left_path: str, right_path: str, sheets: list[str] | None = None,
                   max_differences: int = DEFAULT_MAX_DIFFERENCES) -> dict:
    """Compare two workbooks. ``left`` is the baseline, ``right`` the comparison.

    Each difference is ``{sheet, kind, key, field, left, right}`` with kind one of
    ``changed`` (a field differs), ``only_left`` (row or setting missing on the right),
    ``only_right`` or ``sheet_missing`` (the sheet is absent from one workbook; ``side``
    names which). Values are compared as trimmed text; 10 and 10.0 are equal. ObjSequenceId is ignored.
    Rows whose key repeats are paired by order (key#2, key#3), so removing an earlier duplicate
    shows later ones as changed.
    """
    if max_differences < 1:
        raise BulkEditError("max_differences must be at least 1")
    chosen = list(SHEETS) if not sheets else list(dict.fromkeys(sheets))
    unknown = [name for name in chosen if name not in SHEETS]
    if unknown:
        raise BulkEditError(f"Unsupported sheet(s) {unknown}; choose from {list(SHEETS)}")
    left_source, left_book = _open(left_path)
    right_source, right_book = _open(right_path)
    differences: list[dict] = []
    summary: dict[str, dict] = {}
    total = 0

    def record(entry: dict) -> None:
        nonlocal total
        total += 1
        if len(differences) < max_differences:
            differences.append(entry)

    for prefix in chosen:
        left_sheet, right_sheet = _find(left_book, prefix), _find(right_book, prefix)
        before = total
        if left_sheet is None or right_sheet is None:
            if left_sheet is not None or right_sheet is not None:
                record({"sheet": prefix, "kind": "sheet_missing", "key": None, "field": None, "left": None,
                        "right": None, "side": "right" if right_sheet is None else "left"})
            summary[prefix] = {"compared": False, "differences": total - before}
            continue
        keys = SHEETS[prefix]
        left_rows, left_fields = _keyed_rows(left_sheet, keys)
        right_rows, right_fields = _keyed_rows(right_sheet, keys)
        fields = list(dict.fromkeys(left_fields + right_fields))
        for key in left_rows:
            if key not in right_rows:
                record({"sheet": prefix, "kind": "only_left", "key": key, "field": None,
                        "left": left_rows[key], "right": None})
                continue
            for field in fields:
                a, b = left_rows[key].get(field, ""), right_rows[key].get(field, "")
                if a != b:
                    record({"sheet": prefix, "kind": "changed", "key": key, "field": field, "left": a, "right": b})
        for key in right_rows:
            if key not in left_rows:
                record({"sheet": prefix, "kind": "only_right", "key": key, "field": None,
                        "left": None, "right": right_rows[key]})
        summary[prefix] = {"compared": True, "left_rows": len(left_rows), "right_rows": len(right_rows),
                           "differences": total - before}
    return {
        "left": str(left_source), "right": str(right_source), "sheets": summary,
        "identical": total == 0, "difference_count": total, "differences": differences,
        "truncated": total > len(differences),
    }
