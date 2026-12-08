"""Stage a RemoteConnect bundle into a writable directory.

Copies a PRJ/STA/STU (and same-name CSV) set, or extracts an RCZ, into an
output directory. Sources are only read. Every destination name is built here
from a sanitised stem and checked to stay inside the output directory.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from ...core.atomic_file import publish_copy
from .bundle import discover_bundle
from .rcz import RczError, extract_rcz, is_reserved_name

_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _destination(output: Path, name: str) -> Path:
    if name in {"", ".", ".."} or _UNSAFE_NAME.search(name) or name.endswith((".", " ")) or is_reserved_name(name):
        raise ValueError(f"Unsafe staged file name: {name!r}")
    destination = output / name
    if destination.resolve().parent != output.resolve():
        raise ValueError(f"Staged file would leave the output directory: {destination}")
    return destination


def _sibling_csvs(bundle: dict) -> list[Path]:
    directory = Path(bundle["directory"])
    stem = bundle["base_name"].lower()
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() == ".csv" and p.stem.lower().startswith(stem)
    )


def stage_bundle(
    source_path: str,
    output_dir: str,
    *,
    overwrite: bool = False,
    include_csv: bool = True,
    check_read: Callable[[str], object] | None = None,
) -> dict:
    """Copy or extract the bundle at ``source_path`` into ``output_dir``."""
    source = Path(source_path).expanduser().resolve()
    output = Path(output_dir).expanduser().resolve()
    if output.exists() and not output.is_dir():
        raise ValueError(f"output_dir is not a directory: {output}")
    output_created = not output.exists()
    output.mkdir(parents=True, exist_ok=True)

    sources: list[tuple[Path, str]] = []
    scratch = None
    failed = False
    try:
        if source.suffix.lower() == ".rcz":
            if not source.is_file():
                raise FileNotFoundError(f"File not found: {source}")
            scratch = Path(tempfile.mkdtemp(prefix=".stage-", dir=output))
            try:
                extracted = extract_rcz(source, scratch / "x")
            except RczError as exc:
                raise ValueError(f"Cannot stage RCZ {source}: {exc}") from exc
            sources = [(Path(path), Path(path).name) for key, path in extracted["files"].items()]
            method = "rcz_extract"
        else:
            bundle = discover_bundle(str(source))
            members = [Path(bundle["files"][k]) for k in ("prj", "sta", "stu") if k in bundle["files"]]
            if not members:
                raise ValueError(f"No PRJ/STA/STU files found for: {source}")
            if include_csv:
                members.extend(_sibling_csvs(bundle))
            if check_read is not None:
                for member in members:
                    check_read(str(member))
            sources = [(member, member.name) for member in members]
            method = "copy"
        staged = []
        backups: dict[Path, Path] = {}
        created: list[Path] = []
        for member, name in sources:
            destination = _destination(output, name)
            if destination.exists() and not overwrite:
                raise FileExistsError(f"Output exists (set overwrite=true to replace it): {destination}")
        try:
            for member, name in sources:
                destination = _destination(output, name)
                if destination.exists():
                    if scratch is None:
                        scratch = Path(tempfile.mkdtemp(prefix=".stage-", dir=output))
                    backup = scratch / f"backup-{len(backups)}"
                    shutil.copy2(destination, backup)
                    backups[destination] = backup
                else:
                    created.append(destination)
                publish_copy(member, destination, overwrite=overwrite)
                staged.append(str(destination))
        except Exception as exc:
            for destination in created:
                destination.unlink(missing_ok=True)
            for destination, backup in backups.items():
                shutil.copy2(backup, destination)
            kind = ValueError if isinstance(exc, ValueError) else OSError
            raise kind(f"{exc} (staging failed; files written by this call were rolled back)") from exc
    except BaseException:
        failed = True
        raise
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
        if failed and output_created:
            with contextlib.suppress(OSError):
                output.rmdir()
    return {
        "source": str(source),
        "output_dir": str(output),
        "method": method,
        "staged": staged,
        "source_modified": False,
        "ok": True,
    }
