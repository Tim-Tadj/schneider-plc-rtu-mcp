"""Read-only helpers for RemoteConnect project bundles.

RemoteConnect stores controller configuration in a .PRJ XML file (or .RCZ
archive) and IEC logic in a sibling UnitySoControl .STU/.STA file.  This
module deliberately treats opaque DTM EngineeringData as opaque data.
"""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from ...core.xml_safe import parse_xml_file


REMOTE_EXTENSIONS = (".prj", ".rcz", ".stu", ".sta")
LOGIC_EXTENSIONS = (".stu", ".sta")
DEFAULT_LOG_DIR = Path(os.environ.get("APPDATA", "")) / "Schneider Electric" / "RemoteConnect" / "Logs"


def discover_bundle(path: str, *, extract_rcz: bool = False, rcz_extract_dir: str | None = None) -> dict:
    """Locate the PRJ/STU/STA/RCZ files belonging to ``path``.

    With ``extract_rcz`` an ``.RCZ`` source is safely extracted into the empty
    directory ``rcz_extract_dir`` (the caller owns it and removes it after use)
    and the returned ``files`` are the extracted PRJ and logic archive, so audit
    and inspection can proceed on them. The default leaves the archive unopened
    (policy checks must not trigger extraction).
    """
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"File not found: {source}")
    if source.suffix.lower() not in REMOTE_EXTENSIONS:
        raise ValueError(
            f"Unsupported RemoteConnect file extension '{source.suffix}'. "
            "Use .prj, .rcz, .stu, or .sta."
        )

    # RemoteConnect uses the same base name with extensions whose case varies.
    siblings = {p.name.lower(): p for p in source.parent.iterdir() if p.is_file()}
    stem = source.stem.lower()
    files: dict[str, str] = {}
    for ext in REMOTE_EXTENSIONS:
        match = siblings.get(stem + ext)
        if match:
            files[ext[1:]] = str(match)

    extracted_from = None
    if extract_rcz and source.suffix.lower() == ".rcz":
        from .rcz import RczError, extract_rcz as extract_archive
        if not rcz_extract_dir:
            raise ValueError("rcz_extract_dir is required to extract an RCZ")
        try:
            extracted = extract_archive(source, rcz_extract_dir)
        except RczError as exc:
            raise ValueError(f"Cannot use RCZ bundle {source}: {exc}") from exc
        extracted_from = str(source)
        files = {"rcz": str(source), **{k: v for k, v in extracted["files"].items() if k in ("prj", "sta", "stu")}}

    logic = next((files[e[1:]] for e in LOGIC_EXTENSIONS if e[1:] in files), None)
    return {
        **({"extracted_from_rcz": extracted_from, "extracted_directory": extracted["directory"]}
           if extracted_from else {}),
        "source": str(source),
        "base_name": source.stem,
        "directory": str(source.parent),
        "files": files,
        "logic_file": logic,
        "complete": "prj" in files and logic is not None,
    }


def detach_extraction(bundle: dict) -> dict:
    """Replace the paths of a finished temporary RCZ extraction by member names."""
    if not bundle.get("extracted_from_rcz"):
        return bundle
    members = {key: Path(value).name for key, value in bundle["files"].items() if key != "rcz"}
    bundle["files"] = {"rcz": bundle["files"]["rcz"]}
    bundle["logic_file"] = members.get("sta") or members.get("stu")
    bundle["extracted_members"] = members
    bundle["extracted_directory"] = None
    bundle["extraction_removed"] = True
    return bundle


def inspect_project(path: str) -> dict:
    """Inspect a bundle; an RCZ is extracted to a temporary directory that is removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="remoteconnect-rcz-") as directory:
        return detach_extraction(_inspect_project(path, str(Path(directory) / "x")))


def _inspect_project(path: str, extract_dir: str) -> dict:
    bundle = discover_bundle(path, extract_rcz=True, rcz_extract_dir=extract_dir)
    prj = bundle["files"].get("prj")
    if not prj:
        bundle["configuration"] = {"available": False}
        return bundle

    root = parse_xml_file(prj)
    dtms = root.findall(".//DTM")
    records = root.findall(".//InstanceDataRecord")
    bundle["configuration"] = {
        "available": True,
        "format": root.tag,
        "project_id": root.attrib.get("ProjectId", ""),
        "dtm_count": len(dtms),
        "dtm_ids": [item.attrib.get("Id", "") for item in dtms],
        "instance_record_count": len(records),
        "opaque_engineering_data": len(root.findall(".//EngineeringData")),
    }

    rcz = bundle["files"].get("rcz")
    if rcz:
        bundle["archive"] = {
            "path": rcz,
            "zip_compatible": zipfile.is_zipfile(rcz),
            "size": os.path.getsize(rcz),
        }
    return bundle


def inventory_project(path: str) -> dict:
    """Return the safely readable FDT topology and configuration record index.

    RemoteConnect stores record values as opaque vendor serialization.  This
    function deliberately exposes identifiers and record metadata only; it
    never invokes .NET deserialization or interprets/writes payload bytes.
    """
    bundle = discover_bundle(path)
    prj = bundle["files"].get("prj")
    if not prj:
        raise ValueError(f"No paired .PRJ configuration file found for: {path}")
    root = parse_xml_file(prj)
    topology_ids = {
        item.attrib.get("Id", "") for item in root.findall("./Topology/TopologyRecord")
    }
    dtms = []
    all_keys: Counter[str] = Counter()
    for index, dtm in enumerate(root.findall("./DTMs/DTM")):
        records = []
        for record in dtm.findall("./InstanceData/InstanceDataRecord"):
            key = record.attrib.get("Key", "")
            all_keys[key] += 1
            records.append({
                "key": key,
                "descriptor": record.attrib.get("Descriptor", ""),
                "encoded_characters": len((record.text or "").strip()),
            })
        dtm_id = dtm.attrib.get("Id", "")
        dtms.append({
            "index": index,
            "id": dtm_id,
            "in_topology": dtm_id in topology_ids,
            "instance_record_count": len(records),
            "records": records,
        })
    return {
        "bundle": bundle,
        "project_id": root.attrib.get("ProjectId", ""),
        "dtms": dtms,
        "topology_ids": sorted(topology_ids),
        "record_groups": [
            {"key": key, "dtm_count": count}
            for key, count in sorted(all_keys.items())
        ],
        "safety": {
            "mode": "read_only_metadata",
            "opaque_payloads_deserialized": False,
            "write_supported": False,
        },
    }


_OBJECT_LINE = re.compile(r"^OBJECT:\s*(.+?)\s*$", re.IGNORECASE)


def _classify_feedback(message: str) -> str:
    low = message.lower()
    if re.search(r"\b(error|failed|invalid|rejected|cannot|unable|fatal|unsuccessful)\b", low):
        return "error"
    if message.lstrip().startswith("-") or re.search(
        r"\b(warn|automatically|changed because|defaulted)\b", low
    ):
        return "warning"
    if re.search(r"\b(changed|created|deleted|added|removed|updated)\b", low):
        return "change"
    return "info"


def read_feedback(
    log_path: str | None = None,
    *,
    latest: bool = True,
    max_files: int = 20,
) -> dict:
    """Parse RemoteConnect object bulk-edit feedback into structured events."""
    if max_files < 1 or max_files > 200:
        raise ValueError("max_files must be between 1 and 200")
    if log_path:
        source = Path(log_path).expanduser().resolve()
        files = [source]
    else:
        source = DEFAULT_LOG_DIR
        files = sorted(
            source.glob("ObjectBulkEditLog_*.txt"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        files = files[:1] if latest else files[:max_files]
    if not files:
        return {"source": str(source), "files": [], "events": [], "summary": {}}
    for file in files:
        if not file.is_file():
            raise FileNotFoundError(f"Feedback log not found: {file}")

    events = []
    counts: Counter[str] = Counter()
    for file in files:
        current_object = None
        for line_number, raw in enumerate(
            file.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1
        ):
            line = raw.strip()
            if not line:
                continue
            match = _OBJECT_LINE.match(line)
            if match:
                current_object = match.group(1)
                continue
            severity = _classify_feedback(line)
            counts[severity] += 1
            events.append({
                "severity": severity,
                "object": current_object,
                "message": line.lstrip("- "),
                "file": str(file),
                "line": line_number,
            })
    newest = max(files, key=lambda item: item.stat().st_mtime)
    return {
        "source": str(source),
        "files": [str(file) for file in files],
        "latest_timestamp": datetime.fromtimestamp(newest.stat().st_mtime).isoformat(),
        "events": events,
        "summary": dict(sorted(counts.items())),
        "ok": counts["error"] == 0,
    }


_TABLE_VALIDATION = re.compile(
    r"^(?P<object>.+?)\s+Table Validation Error\(s\)\s*-\s*Row\s+(?P<row>\d+)\s*$",
    re.IGNORECASE,
)
_ROW_VALIDATION = re.compile(r"^(?P<object>.+?):(?P<message>.+?)\s+at row \[(?P<row>\d+)\]\.?$", re.IGNORECASE)


def read_import_report(log_path: str) -> dict:
    """Parse the UTF-16 report produced by the x70 DTM's direct XLS importer."""
    source = Path(log_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Import report not found: {source}")
    raw = source.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw[:100]:
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8-sig", errors="replace")

    lines = [(number, value.strip()) for number, value in enumerate(text.splitlines(), 1) if value.strip()]
    events: list[dict] = []
    counts: Counter[str] = Counter()
    index = 0
    while index < len(lines):
        line_number, line = lines[index]
        table = _TABLE_VALIDATION.match(line)
        row_error = _ROW_VALIDATION.match(line)
        if table:
            detail = ""
            if index + 1 < len(lines) and not _TABLE_VALIDATION.match(lines[index + 1][1]) and not _ROW_VALIDATION.match(lines[index + 1][1]):
                detail = lines[index + 1][1]
                index += 1
            event = {
                "severity": "error",
                "object": table.group("object"),
                "row": int(table.group("row")),
                "message": detail or line,
                "file": str(source),
                "line": line_number,
            }
        elif row_error:
            event = {
                "severity": "error",
                "object": row_error.group("object"),
                "row": int(row_error.group("row")),
                "message": row_error.group("message").strip(),
                "file": str(source),
                "line": line_number,
            }
        else:
            severity = _classify_feedback(line)
            event = {
                "severity": severity,
                "object": None,
                "message": line,
                "file": str(source),
                "line": line_number,
            }
        counts[event["severity"]] += 1
        events.append(event)
        index += 1
    return {
        "source": str(source),
        "events": events,
        "summary": dict(sorted(counts.items())),
        "ok": counts["error"] == 0,
    }


def bundle_members(path: str) -> list[str]:
    """Every file a bundle path would pull in, for filesystem-boundary checks."""
    return list(discover_bundle(path)["files"].values())
