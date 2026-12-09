"""Plans for RemoteConnect online bridge operations.

A plan validates its inputs (the project bundle, the target address, the
parameters and the expected vendor dialogs) and records what a later commit
would run, with SHA-256 digests of the project files so the commit can refuse
a project that changed after planning. Building a plan never starts the
bridge and never talks to equipment. A plan travels inside a ticket
(core/tickets.py); execution lives in ``native/_online_exec.py`` and needs the
``CommitAuthority`` that commit_ticket mints for that ticket.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets as _random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ...core.run_context import DialogRule, dialog_rules
from .bundle import discover_bundle

PLAN_TTL = timedelta(minutes=10)
DEFAULT_DNP3_PORT = 20000
MAX_DNP3_ADDRESS = 65519
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_PARAMETER = re.compile(r"^[A-Za-z0-9_.\-\[\]]{1,128}$")

# What commit would run for each planned operation.
OPERATIONS = {
    "probe": {"operation": "rc.online.probe", "effect": "online_read", "verb": "online", "mode": "probe", "timeout_s": 240},
    "download": {"operation": "rc.online.download", "effect": "physical", "verb": "online", "mode": "download", "timeout_s": 1200},
    # Read-only device contact, but ticketed: the executors are PHYSICAL operations (the registry
    # only lets PHYSICAL or SIMULATOR operations name a planner).
    "read_identity": {"operation": "rc.online.read_identity", "effect": "physical", "verb": "online", "mode": "probe", "timeout_s": 240},
    "read_config": {"operation": "rc.online.read_config", "effect": "physical", "verb": "online", "mode": "read", "timeout_s": 2400},
    "write_config": {"operation": "rc.online.write_config", "effect": "physical", "verb": "online", "mode": "write", "timeout_s": 2400},
    "comm_set": {"operation": "rc.online.comm_set", "effect": "physical", "verb": "comm", "mode": None, "timeout_s": 300},
}

# Vendor dialogs that RemoteConnect always raises during an online read or write. Without an answer
# the bridge declines them and the operation aborts, even after the transfer itself succeeded. They
# are added to the plan after any caller rules (first match wins), so they show in the ticket.
READ_SUCCESS = DialogRule(text=r"^Read[A-Za-z ]* successful\.$", answer="ok")
WRITE_DIALOGS = (
    DialogRule(text=r"^Write[A-Za-z ]* successful\.$", answer="ok"),
    DialogRule(text=r"^Are you sure that you want to write the configuration and logic application to the device\?$",
               answer="yes"),
    DialogRule(text=r"^If you applied an Online Modification from the Logic Editor, the old logic source has been "
                    r"removed from the controller\.", answer="ok"),
    DialogRule(text=r"^The Logic Application will be stopped and restarted if this configuration is written\. "
                    r"Click OK to proceed, or Cancel\.", answer="ok"),
)
BUILTIN_DIALOGS = {"read_config": (READ_SUCCESS,), "write_config": WRITE_DIALOGS}

NOTE = ("Plan only. Nothing was sent to any device and there is no executor for this plan.")
TICKET_NOTE = ("Nothing was sent to any device. Executing this plan needs the user to commit its ticket "
               "with commit_ticket and confirm it directly, with the full profile and the online opt-in.")


class PlanError(ValueError):
    """Invalid planning input."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def project_files(path: str) -> dict:
    """The PRJ (and paired STU, if any) of a bundle, with SHA-256 digests."""
    try:
        bundle = discover_bundle(path)
    except (OSError, ValueError) as exc:
        raise PlanError(f"Project bundle not found or unreadable: {path}: {exc}") from None
    files = bundle.get("files", {})
    prj = files.get("prj")
    if not prj or not Path(prj).is_file():
        raise PlanError(f"No paired .PRJ configuration found for: {path}")
    stu = files.get("stu")
    members = [Path(prj)] + ([Path(stu)] if stu and Path(stu).is_file() else [])
    return {
        "prj": str(Path(prj)),
        "stu": str(Path(stu)) if stu and Path(stu).is_file() else None,
        "sha256": {str(member): _sha256(member) for member in members},
    }


def parse_target(target: str, dnp3_address: int) -> dict:
    """``host[:port]`` plus a DNP3 outstation address, as the bridge's address object."""
    if not isinstance(target, str) or not target.strip():
        raise PlanError("target must be 'host' or 'host:port', e.g. '192.0.2.10:20000'")
    text = target.strip()
    if text.count(":") > 1:
        raise PlanError("IPv6 targets are not supported; use an IPv4 address or host name")
    host, separator, port_text = text.partition(":")
    port = DEFAULT_DNP3_PORT
    if separator:
        if not port_text.isdigit():
            raise PlanError(f"Port must be a number: {port_text!r}")
        port = int(port_text)
    if not 1 <= port <= 65535:
        raise PlanError(f"Port must be between 1 and 65535, not {port}")
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        if not _HOSTNAME.match(host) or host.replace(".", "").isdigit():
            raise PlanError(f"Target host is neither an IPv4 address nor a valid host name: {host!r}") from None
    else:
        if address.is_unspecified or address.is_multicast or address == ipaddress.IPv4Address("255.255.255.255"):
            raise PlanError(f"Target address cannot be {address}")
    if isinstance(dnp3_address, bool) or not isinstance(dnp3_address, int) or not 0 <= dnp3_address <= MAX_DNP3_ADDRESS:
        raise PlanError(f"dnp3_address must be an integer between 0 and {MAX_DNP3_ADDRESS}")
    return {"protocol": "TCP", "host": host, "port": port, "dnp3_address": dnp3_address}


def comm_parameters(parameters: dict) -> dict:
    if not isinstance(parameters, dict) or not parameters:
        raise PlanError("parameters must name at least one DTM parameter and its new value")
    clean = {}
    for name, value in parameters.items():
        if not isinstance(name, str) or not _PARAMETER.match(name):
            raise PlanError(f"Invalid DTM parameter name: {name!r}")
        if isinstance(value, (dict, list, tuple)) or value is None:
            raise PlanError(f"Parameter {name} needs a scalar value")
        clean[name] = value
    return clean


def build_plan(kind: str, project_path: str, *, target: dict | None, parameters: dict | None = None,
               secrets: tuple[str, ...] = (), dialogs: list | None = None, run: Any = None) -> dict:
    """A JSON-ready plan. Raises ``PlanError`` on invalid input."""
    spec = OPERATIONS[kind]
    try:
        expected = dialog_rules(dialogs)
    except ValueError as exc:
        raise PlanError(f"Invalid expected dialog: {exc}") from None
    if run is not None:
        expected = tuple(run.dialogs) + expected
    expected += BUILTIN_DIALOGS.get(kind, ())
    now = datetime.now(timezone.utc)
    return {
        "plan_id": _random.token_hex(16),
        "operation": spec["operation"],
        "effect": spec["effect"],
        "verb": spec["verb"],
        "mode": spec["mode"],
        "project": project_files(project_path),
        "target": target,
        "parameters": dict(parameters or {}),
        "secrets": list(secrets),
        "expected_dialogs": [rule.to_wire() for rule in expected],
        "timeout_s": spec["timeout_s"],
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": (now + PLAN_TTL).isoformat(timespec="seconds"),
        "planned_by": None if run is None else {"caller": run.caller, "run_id": run.run_id, "op": run.op},
        "ticket": None,
        "executable": False,
        "note": NOTE,
    }


def expected_dialogs(plan: dict) -> tuple[DialogRule, ...]:
    return dialog_rules(plan.get("expected_dialogs"))
