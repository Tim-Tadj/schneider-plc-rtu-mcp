"""search_api and describe_api: discover the script API from the registry.

Only operations the current profile permits are listed. PHYSICAL and
SIMULATOR operations are shown as plan-only: a script calls the ``plan_*``
operation, returns the ticket id and asks the user to commit it with the
``commit_ticket`` tool.
"""

from __future__ import annotations

from collections.abc import Callable

from ..core.registry import Operation, Registry
from . import stubs

DETAILS = ("names", "summary", "full")
PLAN_NOTE = ("Operations marked plan_only cannot run in a script: call the named planner, put the ticket id in "
             "result, and ask the user to commit it with the commit_ticket tool.")


class ApiIndex:
    """The script-visible part of the registry for one policy."""

    def __init__(self, registry: Registry, allowed: Callable[[Operation], bool], profile: str = "") -> None:
        self.registry = registry
        self.allowed = allowed
        self.profile = profile

    def visible(self) -> list[Operation]:
        return stubs.script_operations(self.registry, self.allowed)

    def _visible_names(self) -> dict[str, Operation]:
        return {op.name: op for op in self.visible()}

    def namespaces(self) -> list[str]:
        found = set()
        for op in self.visible():
            parts = op.namespace.split(".")
            found.update(".".join(parts[: depth + 1]) for depth in range(len(parts)))
        return sorted(found)

    # ------------------------------------------------------------ search

    def entry(self, op: Operation, detail: str) -> dict:
        data: dict = {"name": op.name, "effect": op.effect.name}
        if stubs.plan_only(op):
            data["plan_only"] = True
            if op.planner:
                data["planner"] = op.planner
        if detail == "names":
            return data
        data["signature"] = op.name + stubs.signature_text(op)
        data["summary"] = op.summary
        if op.mutation:
            data["mutation"] = True
        if detail == "full":
            data["stub"] = stubs.function_stub(op)
        return data

    def search(self, query: str = "", detail: str = "names", namespace: str | None = None, limit: int = 20) -> dict:
        if detail not in DETAILS:
            raise ValueError(f"detail must be one of {DETAILS}")
        limit = max(1, min(int(limit), 100))
        visible = self._visible_names()
        prefix = (namespace or "").strip().rstrip(".")
        if prefix and prefix not in self.namespaces():
            hint = stubs_nearest(prefix, self.namespaces())
            return {"query": query, "namespace": prefix, "results": [], "count": 0,
                    "error": f"Unknown namespace {prefix!r}.", "suggestions": hint,
                    "namespaces": self.namespaces()}

        def in_scope(op: Operation) -> bool:
            return not prefix or op.namespace == prefix or op.name.startswith(prefix + ".")

        if query.strip():
            ranked = [op for _, op in self.registry.search(query, limit=len(self.registry))
                      if op.name in visible and in_scope(op)]
        else:
            ranked = [op for op in visible.values() if in_scope(op)]
        results = [self.entry(op, detail) for op in ranked[:limit]]
        out = {"query": query, "count": len(results), "total_matches": len(ranked), "results": results}
        if prefix:
            out["namespace"] = prefix
        if not results:
            out["suggestions"] = self.registry.nearest(query) if query.strip() else []
            out["namespaces"] = self.namespaces()
        if any(item.get("plan_only") for item in results):
            out["note"] = PLAN_NOTE
        return out

    # ------------------------------------------------------------ describe

    def describe(self, names: list[str]) -> str:
        if isinstance(names, str):
            names = [names]
        visible = self._visible_names()
        namespaces = self.namespaces()
        sections: list[str] = []
        for raw in names:
            name = str(raw).strip()
            if name in namespaces:
                ops = [op for op in visible.values() if op.namespace == name or op.name.startswith(name + ".")]
                top = name.split(".", 1)[0]
                text = stubs.module_stub(top, ops)
                sections.append(f"# === {name} ===\n{text}")
                continue
            op = None
            if name in self.registry:
                op = self.registry.get(name)
            if op is not None and op.name in visible:
                models: dict = {}
                stubs.models_in(op.returns, models)
                parts = [stubs.model_stub(models[key]) for key in sorted(models)]
                where = op.namespace
                parts.append(f"# {where}\n" + stubs.function_stub(op))
                sections.append(f"# === {op.name} ===\n" + "\n\n".join(parts) + "\n")
                continue
            if op is not None:
                reason = (f"is not available in the {self.profile or 'current'} profile"
                          if not self.allowed(op) else "is not part of the script API")
                if op.name == "tickets.commit":
                    reason = "is a tool for the user's confirmation, never for scripts; use the commit_ticket tool"
                sections.append(f"# === {name} ===\n# {op.name} {reason}.\n")
                continue
            suggestions = [candidate for candidate in self.registry.nearest(name) if candidate in visible]
            suggestions += [candidate for candidate in stubs_nearest(name, namespaces) if candidate not in suggestions]
            hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
            sections.append(f"# === {name} ===\n# Unknown API name {name!r}.{hint}\n")
        if not sections:
            sections.append("# Pass operation or namespace names, e.g. ['ce.variables', 'rc.config.export'].\n")
        return "\n".join(sections)

    def overview(self) -> str:
        """Namespaces with one-line summaries and operation counts."""
        counts: dict[str, int] = {}
        for op in self.visible():
            counts[op.namespace] = counts.get(op.namespace, 0) + 1
        lines = ["Script API namespaces (pre-imported in run_script as ce, rc, plc, modbus, sim, session, ws).",
                 f"Profile: {self.profile or 'unknown'}. Discover with search_api, read signatures with describe_api.",
                 ""]
        for top in stubs.SCRIPT_NAMESPACES:
            subs = sorted(ns for ns in counts if ns == top or ns.startswith(top + "."))
            if not subs:
                continue
            total = sum(counts[ns] for ns in subs)
            lines.append(f"- {top} ({total}): {stubs.NAMESPACE_SUMMARIES.get(top, '')}")
            for ns in subs:
                if ns != top:
                    lines.append(f"    - {ns} ({counts[ns]})")
        lines += ["", PLAN_NOTE]
        return "\n".join(lines)


def stubs_nearest(name: str, candidates: list[str]) -> list[str]:
    import difflib

    return difflib.get_close_matches(name, candidates, n=3, cutoff=0.5)
