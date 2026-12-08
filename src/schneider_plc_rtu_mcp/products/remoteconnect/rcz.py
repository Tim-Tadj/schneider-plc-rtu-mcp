"""Safe extraction of RemoteConnect ``.RCZ`` bundles.

An RCZ is a zip holding ``<name>.PRJ``, ``<name>.STA`` (or ``.STU``) and a
``version.txt``. Extraction follows the same rules as the logic archive reader:
bounded size and entry counts, no path traversal, no links, no encrypted or
duplicate entries. Only the project files are written, always with flat names
chosen here, never names taken from the archive. The source archive is only
read.
"""

from __future__ import annotations

import os
import shutil
import stat
import zipfile
from pathlib import Path

MAX_RCZ_BYTES = 1024 * 1024 * 1024
MAX_RCZ_ENTRIES = 4096
MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_RATIO = 1000  # uncompressed : compressed, per member

PROJECT_SUFFIXES = (".prj", ".sta", ".stu")


class RczError(ValueError):
    """The archive is unsafe or is not a RemoteConnect bundle."""


_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)),
                       *(f"LPT{n}" for n in range(1, 10))})


def is_reserved_name(name: str) -> bool:
    """Whether a file name is a Windows device name (CON, NUL, COM1 ...), with any extension."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return base.split(".", 1)[0].rstrip(" ").upper() in _RESERVED


def _unsafe_name(name: str) -> bool:
    normalised = name.replace("\\", "/")
    parts = normalised.split("/")
    return (
        not normalised
        or normalised.startswith("/")
        or ".." in parts
        or ":" in normalised
        or "\x00" in normalised
        or any(is_reserved_name(part) for part in parts)
    )


def _validate(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Return the project members by role, after checking every entry."""
    entries = archive.infolist()
    if len(entries) > MAX_RCZ_ENTRIES:
        raise RczError(f"RCZ has more than {MAX_RCZ_ENTRIES} entries")
    seen: set[str] = set()
    total = 0
    members: dict[str, list[zipfile.ZipInfo]] = {}
    for entry in entries:
        if _unsafe_name(entry.filename):
            raise RczError(f"Unsafe RCZ entry name: {entry.filename!r}")
        key = entry.filename.replace("\\", "/").casefold()
        if key in seen:
            raise RczError(f"Duplicate RCZ entry name: {entry.filename!r}")
        seen.add(key)
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise RczError(f"RCZ entry is a symbolic link: {entry.filename!r}")
        if entry.is_dir():
            continue
        if entry.flag_bits & 1:
            raise RczError(f"Encrypted RCZ entry is unsupported: {entry.filename!r}")
        if entry.file_size > MAX_MEMBER_BYTES:
            raise RczError(f"RCZ entry exceeds the size limit: {entry.filename!r}")
        if entry.compress_size and entry.file_size / entry.compress_size > MAX_RATIO:
            raise RczError(f"RCZ entry has an implausible compression ratio: {entry.filename!r}")
        total += entry.file_size
        if total > MAX_TOTAL_BYTES:
            raise RczError("RCZ total uncompressed size exceeds the limit")
        if "/" in entry.filename.replace("\\", "/"):
            continue  # nested files are never extracted
        suffix = Path(entry.filename).suffix.lower()
        if suffix in PROJECT_SUFFIXES:
            members.setdefault(suffix, []).append(entry)
    for suffix, found in members.items():
        if len(found) > 1:
            raise RczError(f"RCZ holds more than one {suffix} file")
    if ".prj" not in members:
        raise RczError("RCZ does not contain a .PRJ configuration file")
    if ".sta" in members and ".stu" in members:
        raise RczError("RCZ holds both a .STA and a .STU logic file")
    return {suffix: found[0] for suffix, found in members.items()}


def _write_member(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, destination: Path) -> int:
    written = 0
    with archive.open(entry) as stream, destination.open("xb") as output:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            written += len(block)
            if written > MAX_MEMBER_BYTES or written > entry.file_size:
                raise RczError(f"RCZ entry is larger than declared: {entry.filename!r}")
            output.write(block)
    return written


def extract_rcz(source: str | os.PathLike, destination: str | os.PathLike) -> dict:
    """Extract the project files of ``source`` into the new directory ``destination``.

    Files are named after the PRJ stem (``<stem>.prj``, ``<stem>.sta``/``.stu``,
    ``version.txt``). Returns the written paths; raises ``RczError`` for any
    unsafe or unsuitable archive, leaving nothing behind in ``destination``.
    """
    archive_path = Path(source).expanduser().resolve()
    target = Path(destination)
    if not archive_path.is_file():
        raise RczError(f"RCZ not found: {archive_path}")
    if archive_path.stat().st_size > MAX_RCZ_BYTES:
        raise RczError(f"RCZ exceeds the {MAX_RCZ_BYTES}-byte size limit: {archive_path}")
    if target.exists() and any(target.iterdir()):
        raise RczError(f"Extraction directory is not empty: {target}")
    created = not target.exists()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = _validate(archive)
            stem = Path(members[".prj"].filename).stem
            if not stem or stem.startswith(".") or is_reserved_name(stem):
                raise RczError("RCZ project file has no usable name")
            target.mkdir(parents=True, exist_ok=True)
            files: dict[str, str] = {}
            for suffix, entry in members.items():
                output = target / f"{stem}{suffix}"
                _write_member(archive, entry, output)
                files[suffix[1:]] = str(output)
            version = next((e for e in archive.infolist() if e.filename.casefold() == "version.txt"), None)
            version_text = None
            if version is not None and not version.is_dir() and version.file_size <= 4096:
                output = target / "version.txt"
                _write_member(archive, version, output)
                version_text = output.read_text(encoding="utf-8-sig", errors="replace").strip()
                files["version"] = str(output)
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError) as exc:
        _discard(target, created)
        raise RczError(f"Cannot read RCZ {archive_path}: {exc}") from exc
    except RczError:
        _discard(target, created)
        raise
    return {"source": str(archive_path), "directory": str(target), "base_name": stem,
            "files": files, "version": version_text, "source_modified": False}


def _discard(target: Path, created: bool) -> None:
    if created:
        shutil.rmtree(target, ignore_errors=True)
    elif target.is_dir():
        for child in target.iterdir():
            if child.is_file():
                child.unlink(missing_ok=True)
