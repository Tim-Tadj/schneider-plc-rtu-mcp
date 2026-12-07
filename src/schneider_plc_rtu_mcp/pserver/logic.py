"""Program structure, sections, tasks, data types and exchange XML."""

from __future__ import annotations

import os
import re
from typing import Any

from . import constants as C
from .comutil import MAX_INLINE_BYTES, _count, _iter_collection
from .errors import CEError, _format_com_error


# Exchange-file envelope for one ST section; write_st_logic fills it in.
ST_ENVELOPE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<STExchangeFile>
\t<fileHeader company="Schneider Automation" product="Control Expert V14.0 - 190112" dateTime="date_and_time#2026-6-11-12:0:0" content="Structured source file" DTDVersion="41"></fileHeader>
\t<contentHeader name="Project" version="0.0.000"></contentHeader>
\t<program>
\t\t<identProgram name="{name}" type="section" task="{task}"></identProgram>
\t\t<STSource>{source}</STSource>
\t</program>
{datablock}</STExchangeFile>
"""


class LogicMixin:
    """Program structure, section logic and XML import/export."""

    def get_project_structure(self) -> dict:
        return self._run(self._do_structure)

    def _do_structure(self) -> dict:
        proj = self._project(write=False)
        prog = proj.Program
        out: dict[str, Any] = {"tasks": []}
        for task in _iter_collection(prog.Tasks):
            t: dict[str, Any] = {"name": str(task.Name)}
            try:
                t["periodicity_ms"] = int(task.Periodicity)
            except Exception:
                pass
            try:
                t["watchdog_ms"] = int(task.WatchDog)
            except Exception:
                pass
            sections = []
            try:
                for sec in _iter_collection(task.Sections):
                    sections.append(
                        {
                            "name": str(sec.Name),
                            "language": C.LANGUAGE_NAMES.get(int(sec.Language), str(sec.Language)),
                        }
                    )
            except Exception as exc:
                t["sections_error"] = _format_com_error(exc)
            t["sections"] = sections
            try:
                t["sr_count"] = _count(task.Srs)
            except Exception:
                pass
            out["tasks"].append(t)
        for key, getter in (
            ("io_events", lambda: _count(prog.IOEvents)),
            ("timer_events", lambda: _count(prog.TimerEvents)),
            ("fct_modules", lambda: _count(proj.FctModules)),
        ):
            try:
                out[key] = getter()
            except Exception:
                pass
        return out

    def _find_task(self, proj, task_name: str):
        target = task_name.lower()
        for task in _iter_collection(proj.Program.Tasks):
            if str(task.Name).lower() == target:
                return task
        raise CEError(f"Task '{task_name}' not found (use get_project_structure to list tasks).")

    def _find_section(self, task, section_name: str):
        target = section_name.lower()
        for sec in _iter_collection(task.Sections):
            if str(sec.Name).lower() == target:
                return sec
        raise CEError(f"Section '{section_name}' not found in task '{task.Name}'.")

    def read_section(self, task_name: str, section_name: str) -> dict:
        return self._run(self._do_read_section, task_name, section_name)

    def _do_read_section(self, task_name: str, section_name: str) -> dict:
        proj = self._project(write=False)
        task = self._find_task(proj, task_name)
        sec = self._find_section(task, section_name)
        xml = self._export_to_text(sec, ".xpg", C.EXPORT_BASIC)
        return {
            "task": str(task.Name),
            "section": str(sec.Name),
            "language": C.LANGUAGE_NAMES.get(int(sec.Language), str(sec.Language)),
            "xml": xml,
        }

    def create_section(self, task_name: str, section_name: str, language: str) -> dict:
        return self._run(self._do_create_section, task_name, section_name, language)

    def _do_create_section(self, task_name: str, section_name: str, language: str) -> dict:
        lang_code = C.LANGUAGES.get(language.upper())
        if lang_code is None:
            raise CEError(f"Unknown language '{language}'. Use one of {sorted(C.LANGUAGES)}.")
        proj = self._project(write=True)
        task = self._find_task(proj, task_name)
        sec = task.Sections.Add(section_name, lang_code)
        return {"created": str(sec.Name), "task": str(task.Name), "language": language.upper()}

    def delete_section(self, task_name: str, section_name: str) -> dict:
        return self._run(self._do_delete_section, task_name, section_name)

    def _do_delete_section(self, task_name: str, section_name: str) -> dict:
        proj = self._project(write=True)
        task = self._find_task(proj, task_name)
        sec = self._find_section(task, section_name)
        sec.Delete()
        return {"deleted": section_name, "task": task_name}

    def create_task(self, task_type: str, periodicity_ms: int | None) -> dict:
        return self._run(self._do_create_task, task_type, periodicity_ms)

    def _do_create_task(self, task_type: str, periodicity_ms: int | None) -> dict:
        code = C.TASK_TYPES.get(task_type.upper())
        if code is None:
            raise CEError(f"Unknown task type '{task_type}'. Use one of {sorted(C.TASK_TYPES)}.")
        proj = self._project(write=True)
        task = proj.Program.Tasks.Add(code)
        if periodicity_ms is not None:
            task.Periodicity = int(periodicity_ms)
        return {"created": str(task.Name)}

    # -------------------------------------------------- public: types (DFB/DDT)

    def list_data_types(self) -> dict:
        return self._run(self._do_list_data_types)

    def _do_list_data_types(self) -> dict:
        import win32com.client

        proj = self._project(write=False)
        out: dict[str, Any] = {}
        for key, coll_getter in (("dfbs", lambda: proj.Dfbs), ("ddts", lambda: proj.Ddts)):
            entries = []
            try:
                coll = coll_getter()
                for item in coll:
                    item = win32com.client.Dispatch(item)
                    entry = {"name": str(item.Name)}
                    try:
                        version = str(item.InfoVersion)
                        if version:
                            entry["version"] = version
                    except Exception:
                        pass
                    entries.append(entry)
                out[key] = entries
            except Exception as exc:
                out[f"{key}_error"] = _format_com_error(exc)
        return out

    # -------------------------------------------------- public: import/export

    # Control Expert chooses the import parser from the file extension, so the
    # temp-file suffix must match the XML root element.
    _ROOT_TO_SUFFIX = {
        "STExchangeFile": ".xst",
        "ILExchangeFile": ".xil",
        "FBDExchangeFile": ".xbd",
        "LDExchangeFile": ".xld",
        "SFCExchangeFile": ".xsf",
        "FBExchangeFile": ".xdb",
        "DDTExchangeFile": ".xdd",
        "VariablesExchangeFile": ".xsy",
        "PGMExchangeFile": ".xpg",
        "FMExchangeFile": ".xfm",
        "FEFExchangeFile": ".xef",
        "FefExchangeFile": ".xef",
    }

    _KIND_SUFFIX = {
        "section": ".xst",
        "variables": ".xsy",
        "dfb": ".xdb",
        "ddt": ".xdd",
        "program": ".xpg",
        "fct_module": ".xfm",
        "configuration": ".xhw",
        "project": ".xef",
    }

    def _detect_suffix(self, xml_content: str, kind: str) -> str:
        for root, suffix in self._ROOT_TO_SUFFIX.items():
            if f"<{root}" in xml_content[:2000]:
                return suffix
        return self._KIND_SUFFIX.get(kind, ".xml")

    def import_xml(
        self,
        xml_content: str | None,
        file_path: str | None,
        kind: str,
        task_name: str | None,
        import_mode: str,
    ) -> dict:
        return self._run(self._do_import_xml, xml_content, file_path, kind, task_name, import_mode)

    @staticmethod
    def _strip_managed_devddt_decls(xml: str) -> tuple[str, int]:
        """Drop hardware-owned device-DDT instance declarations (the ones
        carrying an <attribute name="Owner"> in a section/program dataBlock)
        from an exchange document. Those instances are created and mapped by
        the I/O configuration; re-declaring them on import spawns unmapped
        '_name_0' duplicates that the section then binds to instead of the real
        device variable (E1061/E1066/E1076 at build). Returns (cleaned, n)."""
        out: list[str] = []
        i = 0
        count = 0
        tag = "<variables"
        close = "</variables>"
        while True:
            j = xml.find(tag, i)
            if j == -1:
                out.append(xml[i:])
                break
            k = xml.find(">", j)
            if k == -1:
                out.append(xml[i:])
                break
            if xml[k - 1] == "/":  # self-closing simple variable: keep
                out.append(xml[i:k + 1])
                i = k + 1
                continue
            end = xml.find(close, k)
            if end == -1:
                out.append(xml[i:])
                break
            block_end = end + len(close)
            block = xml[j:block_end]
            if 'name="Owner"' in block:
                out.append(xml[i:j])  # drop the hardware-owned declaration
                count += 1
            else:
                out.append(xml[i:block_end])
            i = block_end
        return "".join(out), count

    def _do_import_xml(self, xml_content, file_path, kind, task_name, import_mode) -> dict:
        kind = kind.lower()
        mode = C.IMPORT_OPTIONS.get(import_mode, C.IMPORT_OVERWRITE)
        proj = self._project(write=True)

        stripped_devddts = 0
        cleanup = False
        if xml_content:
            if kind in ("section", "program"):
                xml_content, stripped_devddts = self._strip_managed_devddt_decls(xml_content)
            suffix = self._detect_suffix(xml_content, kind)
            file_path = self._temp_path(suffix)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(xml_content)
            cleanup = True
        elif file_path:
            file_path = os.path.abspath(file_path)
            if not os.path.isfile(file_path):
                raise CEError(f"File not found: {file_path}")
            if kind in ("section", "program"):
                with open(file_path, encoding="utf-8", errors="replace") as f:
                    raw = f.read()
                cleaned, stripped_devddts = self._strip_managed_devddt_decls(raw)
                if stripped_devddts:
                    file_path = self._temp_path(os.path.splitext(file_path)[1] or ".xml")
                    with open(file_path, "w", encoding="utf-8") as f:
                        f.write(cleaned)
                    cleanup = True
        else:
            raise CEError("Provide either xml_content or file_path.")

        try:
            errors: list[str] = []

            def attempt() -> dict | None:
                # Project-level import understands every exchange format and
                # routes sections to the task named inside the file. The
                # second parameter is an [out] status in some versions, so try
                # both call shapes.
                for args in ((file_path,), (file_path, mode)):
                    try:
                        proj.Import(*args)
                        return {"imported": kind, "via": "project_import"}
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"project import: {_format_com_error(exc)}")
                        del exc
                coll = None
                if kind == "section":
                    if not task_name:
                        return None
                    task = self._find_task(proj, task_name)
                    coll = task.Sections
                elif kind == "variables":
                    coll = proj.Variables
                elif kind == "dfb":
                    coll = proj.Dfbs
                elif kind == "ddt":
                    coll = proj.Ddts
                elif kind == "configuration":
                    coll = proj.Configuration
                else:
                    return None
                try:
                    coll.Import(file_path)
                    return {"imported": kind, "via": "collection_import"}
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"collection import: {_format_com_error(exc)}")
                    del exc
                # Conflicts (e.g. dataBlock re-declaring existing variables)
                # are resolved by ImportWithStrategy(file, overwrite).
                try:
                    self._get_prop(coll, "ImportWithStrategy", file_path, mode)
                    return {"imported": kind, "via": "import_with_strategy"}
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"import_with_strategy: {_format_com_error(exc)}")
                    del exc
                    return None

            result = attempt()
            if result:
                if stripped_devddts:
                    result["stripped_managed_devddt_decls"] = stripped_devddts
                return result

            # Overwrite path for sections: a 'Conflict during import' means the
            # section already exists — delete it and import again.
            conflict = any("onflict" in e for e in errors)
            if conflict and kind == "section":
                target_task, target_name = task_name, None
                if xml_content:
                    m = re.search(r'<identProgram\s+name="([^"]+)"[^>]*task="([^"]+)"', xml_content)
                    if m:
                        target_name, target_task = m.group(1), target_task or m.group(2)
                if target_task and target_name:
                    try:
                        task = self._find_task(proj, target_task)
                        sec = self._find_section(task, target_name)
                        sec.Delete()
                        del sec, task
                        errors.append(f"deleted existing section '{target_name}' and retried")
                        result = attempt()
                        if result:
                            result["overwrote_existing"] = target_name
                            if stripped_devddts:
                                result["stripped_managed_devddt_decls"] = stripped_devddts
                            return result
                    except CEError as exc:
                        errors.append(str(exc))

            raise CEError(
                "Import failed — " + "; ".join(errors) + ". Hint: the XML must "
                "match the Control Expert exchange schema exactly; export a "
                "similar object first and mirror its structure."
            )
        finally:
            if cleanup:
                try:
                    os.remove(file_path)
                except OSError:
                    pass

    def write_st_logic(
        self, task_name: str, section_name: str, st_source: str,
        declare: dict[str, str] | None,
    ) -> dict:
        return self._run(self._do_write_st_logic, task_name, section_name, st_source, declare)

    def _do_write_st_logic(self, task_name, section_name, st_source, declare) -> dict:
        from xml.sax.saxutils import escape


        datablock = ""
        if declare:
            datablock = f"\t<dataBlock>\n{self._variable_rows(declare)}\t</dataBlock>\n"
        xml = ST_ENVELOPE.format(
            name=escape(section_name, {'"': "&quot;"}),
            task=escape(task_name, {'"': "&quot;"}),
            source=escape(st_source),
            datablock=datablock,
        )
        result = self._do_import_xml(xml, None, "section", task_name, "overwrite")
        return {"section": section_name, "task": task_name, **result}

    @staticmethod
    def _parse_variables(text: str) -> list[tuple[str, str]]:
        """Pull (name, typeName) pairs from <variables> declarations in XML text."""
        return re.findall(r'<variables name="([^"]+)" typeName="([^"]+)"', text)

    @staticmethod
    def _variable_rows(decls: dict[str, str]) -> str:
        """Render {name: type} as XML-escaped <variables> dataBlock rows."""
        from xml.sax.saxutils import escape

        q = {'"': "&quot;"}
        return "".join(
            f'\t\t<variables name="{escape(n, q)}" typeName="{escape(t, q)}"></variables>\n'
            for n, t in decls.items()
        )

    def clone_fb_in_ladder(
        self, task_name: str, template_section: str, new_section: str,
        instance_name: str, bindings: dict[str, str],
    ) -> dict:
        return self._run(
            self._do_clone_fb_in_ladder, task_name, template_section, new_section,
            instance_name, bindings,
        )

    def _do_clone_fb_in_ladder(
        self, task_name, template_section, new_section, instance_name, bindings,
    ) -> dict:
        """Clone a GUID-made FFB-in-LD template section, rebinding the function
        block's instance name and pin variables. The block geometry (which
        Control Expert auto-lays-out and which cannot be hand-authored) is
        copied verbatim; only the section name, the FFBBlock instanceName, the
        bound effectiveParameters and the data declarations change."""
        proj = self._project(write=True)
        task = self._find_task(proj, task_name)
        tsec = self._find_section(task, template_section)
        xml = self._export_to_text(tsec, ".xpg", C.EXPORT_BASIC)

        # type of every variable declared in the template's dataBlock
        var_types = dict(self._parse_variables(xml))

        bmatch = re.search(r"<FFBBlock\b.*?</FFBBlock>", xml, re.S)
        if not bmatch:
            raise CEError(
                f"No FFBBlock found in template section '{template_section}'. "
                "The template must be a GUI-authored LD section containing the block."
            )
        block_xml = bmatch.group(0)
        old_inst = re.search(r'instanceName="([^"]+)"', block_xml).group(1)
        block_type = re.search(r'typeName="([^"]+)"', block_xml).group(1)
        # pin -> original effectiveParameter ('' when unbound). An in-out pin
        # appears twice (input + output) — keep the first NON-empty binding so
        # type inference uses the bound occurrence.
        pin_orig: dict[str, str] = {}
        for m in re.finditer(
            r'formalParameter="([^"]+)"(?:\s+effectiveParameter="([^"]*)")?', block_xml
        ):
            pin, eff = m.group(1), (m.group(2) or "")
            if pin not in pin_orig or (eff and not pin_orig[pin]):
                pin_orig[pin] = eff

        new_xml = xml
        new_xml = re.sub(r'(<identProgram\s+name=")[^"]*(")', rf"\g<1>{new_section}\g<2>",
                         new_xml, count=1)
        new_xml = new_xml.replace(f'instanceName="{old_inst}"', f'instanceName="{instance_name}"', 1)

        def rebind(m) -> str:
            tag = m.group(0)
            fm = re.search(r'formalParameter="([^"]+)"', tag)
            if not fm or fm.group(1) not in bindings:
                return tag
            val = bindings[fm.group(1)]
            if "effectiveParameter=" in tag:
                return re.sub(r'effectiveParameter="[^"]*"', f'effectiveParameter="{val}"', tag)
            return tag.replace(fm.group(0), f'{fm.group(0)} effectiveParameter="{val}"', 1)

        new_xml = re.sub(r"<(?:input|output)Variable\b[^>]*?>", rebind, new_xml)

        # rebuild dataBlock: new instance var + every bound variable (type inferred
        # by pin from the template), skipping literals (0/1, t#..., numbers).
        decls = {instance_name: block_type}
        for pin, orig in pin_orig.items():
            val = bindings.get(pin, orig)
            if not val or not re.fullmatch(r"[A-Za-z_]\w*", val):
                continue  # unbound or a literal/expression — no declaration needed
            typ = var_types.get(orig) or var_types.get(val)
            if typ:
                decls[val] = typ
        dblock = self._variable_rows(decls)
        if "<dataBlock>" in new_xml:
            new_xml = re.sub(r"<dataBlock>.*?</dataBlock>",
                             f"<dataBlock>\n{dblock}\t</dataBlock>", new_xml, flags=re.S)
        else:
            new_xml = new_xml.replace("</program>", f"</program>\n\t<dataBlock>\n{dblock}\t</dataBlock>")

        result = self._do_import_xml(new_xml, None, "section", task_name, "overwrite")
        return {
            "cloned_from": template_section, "new_section": new_section,
            "instance": instance_name, "block_type": block_type,
            "declared": decls, **result,
        }

    def _fb_interface(self, proj, fb_type: str):
        """Ordered (name, type) pins of a DFB: (inputs, outputs, inouts)."""
        item = self._find_in_collection(proj.Dfbs, fb_type, "DFB")
        xml = self._export_to_text(item, ".xdb", C.EXPORT_BASIC)

        def params(sec: str):
            m = re.search(rf"<{sec}>(.*?)</{sec}>", xml, re.S)
            return self._parse_variables(m.group(1)) if m else []

        return params("inputParameters"), params("outputParameters"), params("inOutParameters")

    def place_fb_in_ladder(
        self, task_name: str, section_name: str, fb_type: str, instance_name: str,
        bindings: dict[str, str], rung_input: str | None, rung_contact: str | None,
        pos_x: int = 2,
    ) -> dict:
        return self._run(
            self._do_place_fb_in_ladder, task_name, section_name, fb_type,
            instance_name, bindings, rung_input, rung_contact, pos_x,
        )

    def _do_place_fb_in_ladder(
        self, task_name, section_name, fb_type, instance_name, bindings,
        rung_input, rung_contact, pos_x,
    ) -> dict:
        """Generate (no template) a valid FFB-in-Ladder section for ANY DFB.

        Cracked LD-FFB geometry rule: a block spans height = max(#in,#out)+1 rows;
        each pin sits on its own row at the block edge; the block reaches the left
        rail by ONE boolean input wired on its pin-row (a contact -> col pos_x-1),
        EN left unbound, all other pins bound via effectiveParameter. The pin order
        in descriptionFFB is honoured by CE, so the wired input's row is its index.
        """
        proj = self._project(write=True)
        try:
            ins, outs, inouts = self._fb_interface(proj, fb_type)
        except CEError:
            raise CEError(
                f"Could not read interface of '{fb_type}'. place_fb_in_ladder supports "
                "project DFB types (read automatically). For elementary EFBs (TON, CTU, ...) "
                "author the block in FBD, or use a GUI template with use_fb_in_ladder."
            ) from None

        bool_ins = [n for n, t in ins if t.upper() in ("BOOL", "EBOOL")]
        if rung_input is None:
            if not bool_ins:
                raise CEError(
                    f"'{fb_type}' has no BOOL/EBOOL input to drive from the ladder rung. "
                    "Pass rung_input explicitly, or author the block in FBD."
                )
            rung_input = bool_ins[0]
        rung_contact = rung_contact or f"{instance_name}_EN"

        in_names = ["EN", rung_input] + [n for n, _ in ins if n != rung_input] + [n for n, _ in inouts]
        out_names = ["ENO"] + [n for n, _ in outs] + [n for n, _ in inouts]

        def pin(tag: str, name: str) -> str:
            if name in ("EN", "ENO") or name == rung_input or name not in bindings:
                eff = ""
            else:
                eff = f' effectiveParameter="{bindings[name]}"'
            return (f'\t\t\t\t\t\t\t<{tag} invertedPin="false" formalParameter="{name}"'
                    f"{eff}></{tag}>\n")

        desc = "".join(pin("inputVariable", n) for n in in_names) + \
               "".join(pin("outputVariable", n) for n in out_names)
        height = max(len(in_names), len(out_names)) + 1
        block = (
            f'<FFBBlock instanceName="{instance_name}" typeName="{fb_type}" '
            f'additionnalPinNumber="0" enEnO="true" width="10" height="{height}">\n'
            f'\t\t\t\t\t\t<objPosition posX="{pos_x}" posY="0"></objPosition>\n'
            f'\t\t\t\t\t\t<descriptionFFB execAfter="">\n{desc}\t\t\t\t\t\t</descriptionFFB>\n'
            "\t\t\t\t\t</FFBBlock>"
        )
        # rung_input is always at in_names index 1 (right after EN), so its pin
        # sits on the row directly below the block's top — the feed contact goes
        # on the very next typeLine, no spacer rows needed.
        rows = [f'\t\t\t\t<typeLine><emptyCell nbCells="{pos_x}"></emptyCell>{block}'
                f'<emptyCell nbCells="{11 - pos_x - 2}"></emptyCell></typeLine>']
        feed = (f'<contact typeContact="openContact" contactVariableName="{rung_contact}"></contact>'
                + (f'<HLink nbCells="{pos_x - 1}"></HLink>' if pos_x - 1 > 0 else ""))
        rows.append(f'\t\t\t\t<typeLine>{feed}<emptyCell nbCells="{11 - pos_x}"></emptyCell></typeLine>')
        rows.append('\t\t\t\t<typeLine><emptyLine nbRows="2"></emptyLine></typeLine>')

        decls = {instance_name: fb_type, rung_contact: "BOOL"}
        typemap = dict(ins + outs + inouts)
        for pinname, val in bindings.items():
            if re.fullmatch(r"[A-Za-z_]\w*", str(val)) and pinname in typemap:
                decls[val] = typemap[pinname]
        dblock = self._variable_rows(decls)
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<LDExchangeFile>\n'
            '\t<fileHeader company="Schneider Automation" product="Control Expert V14.0 - 190112" '
            'content="Ladder source file" DTDVersion="41"></fileHeader>\n'
            '\t<contentHeader name="Project" version="0.0.000"></contentHeader>\n\t<program>\n'
            f'\t\t<identProgram name="{section_name}" type="section" task="{task_name}"></identProgram>\n'
            '\t\t<LDSource nbColumns="11">\n\t\t\t<networkLD>\n'
            + "\n".join(rows) +
            '\n\t\t\t</networkLD>\n\t\t</LDSource>\n\t</program>\n'
            f'\t<dataBlock>\n{dblock}\t</dataBlock>\n</LDExchangeFile>\n'
        )
        result = self._do_import_xml(xml, None, "section", task_name, "overwrite")
        return {
            "section": section_name, "instance": instance_name, "block_type": fb_type,
            "rung_input": rung_input, "rung_contact": rung_contact,
            "height": height, "declared": decls, **result,
        }

    def export_xml(self, kind: str, task_name: str | None, name: str | None) -> dict:
        return self._run(self._do_export_xml, kind, task_name, name)

    def _do_export_xml(self, kind: str, task_name: str | None, name: str | None) -> dict:
        kind = kind.lower()
        proj = self._project(write=False)
        if kind == "variables":
            text = self._export_to_text(proj.Variables, ".xsy", C.EXPORT_VAR_ALL)
        elif kind == "program":
            text = self._export_to_text(proj.Program, ".xpg", C.EXPORT_BASIC)
        elif kind == "configuration":
            text = self._export_to_text(proj.Configuration, ".xhw", C.EXPORT_BASIC)
        elif kind == "dfb":
            if not name:
                raise CEError("kind='dfb' requires name.")
            coll = proj.Dfbs
            item = self._find_in_collection(coll, name, "DFB")
            text = self._export_to_text(item, ".xdb", C.EXPORT_BASIC)
        elif kind == "ddt":
            if not name:
                raise CEError("kind='ddt' requires name.")
            coll = proj.Ddts
            item = self._find_in_collection(coll, name, "DDT")
            text = self._export_to_text(item, ".xdd", C.EXPORT_BASIC)
        elif kind == "section":
            if not (task_name and name):
                raise CEError("kind='section' requires task_name and name.")
            task = self._find_task(proj, task_name)
            sec = self._find_section(task, name)
            text = self._export_to_text(sec, ".xpg", C.EXPORT_BASIC)
        else:
            raise CEError("Unknown kind. Use: variables, program, configuration, dfb, ddt, section.")

        if len(text.encode("utf-8", errors="ignore")) > MAX_INLINE_BYTES:
            path = self._temp_path(f"_{kind}.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return {"kind": kind, "too_large_inline": True, "file": path}
        return {"kind": kind, "xml": text}

    def _find_in_collection(self, coll, name: str, what: str):
        import win32com.client

        target = name.lower()
        try:
            item = self._wrap(self._get_prop(coll, "Item", name))
            if item is not None:
                return item
        except Exception:
            pass
        try:
            for item in coll:
                item = win32com.client.Dispatch(item)
                if str(item.Name).lower() == target:
                    return item
        except Exception:
            pass
        raise CEError(f"{what} '{name}' not found.")

    def export_project(self, path: str) -> dict:
        return self._run(self._do_export_project, path)

    def _do_export_project(self, path: str) -> dict:
        path = os.path.abspath(path)
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".xef", ".zef"):
            raise CEError("export_project path must end in .xef or .zef")
        proj = self._project(write=False)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        proj.Export(path, C.EXPORT_PROJECT_FULL)
        return {"exported": path}
