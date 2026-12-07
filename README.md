# schneider-plc-rtu-mcp: MCP server for Schneider Electric Control Expert (Unity Pro) and SCADAPack RemoteConnect

Let an AI assistant such as **Claude Code** or **Codex** work on your Schneider Electric PLC and RTU
projects for you. You ask in plain English; it opens the project, reads and writes the logic,
edits variables and configuration, builds it and saves a copy, using the real vendor software
installed on your Windows engineering PC.

Works with:

- **EcoStruxure Control Expert** (formerly **Unity Pro**): M340, M580, Premium and Quantum PLCs
- **SCADAPack RemoteConnect**: SCADAPack 474, 574 and other 47x/57x RTUs

It is a [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server, so it plugs into
any MCP-capable assistant.

> **Not affiliated with, endorsed or supported by Schneider Electric.** Control Expert, EcoStruxure,
> Unity Pro, SCADAPack and RemoteConnect are trademarks of Schneider Electric.

## What you can ask it

Some examples of requests it handles end to end:

- "Open `Pump.stu` and tell me what every section in MAST does."
- "Add a pump run interlock in Structured Text: run only if start is pressed, stop is not and there
  is no fault. Build it and save it as `Pump_v2.stu`."
- "List every variable with no comment and suggest comments for them."
- "Add a BMX DDI 1602 to slot 4 of the main rack."
- "Export the RemoteConnect configuration for `Station12.PRJ` and give me a table of all the DNP3
  points."
- "Give every analog input without a DNP3 point number the next free number, and make me a new
  project copy with that change."
- "Check this RTU parameter CSV against the project and tell me what's missing."
- "Read the live values of `Level` and `PumpRun` from the simulator." *(online mode only)*
- "Download this application to the test PLC." *(online mode only, and you must confirm it)*

## What it looks like

The assistant doesn't get a hundred separate buttons. It gets a few tools: it **searches** for the
operations it needs, **reads** their descriptions, then **writes a short script** that does the job
in one go. You see every step.

A typical exchange, abridged:

> **You:** Add a run interlock for pump 1 to Pump.stu, build it and save it as a new file.

**1. The assistant looks up what it can do**

```text
search_api(query="write structured text section")
  -> ce.logic.write_st      Write a Structured Text section
     ce.logic.read_st       Read a section as Structured Text
     ce.logic.create_section ...
```

**2. It checks the exact details**

```text
describe_api(names=["ce.logic.write_st", "ce.build.build"])
  -> def write_st(task: str, section: str, st_source: str, declare: str = '') -> dict
     def build(rebuild_all: bool = False) -> BuildResult
```

**3. It runs one script that does the work**

```python
ce.project.open(r"C:\PLC-Work\Pump.stu")
ce.variables.create("P1_Run", "EBOOL", comment="Pump 1 run command")
ce.logic.write_st("MAST", "Pump1Control",
                  "P1_Run := P1_StartPB AND NOT P1_StopPB AND NOT P1_Fault;",
                  declare="P1_StartPB:EBOOL, P1_StopPB:EBOOL, P1_Fault:EBOOL")
build = ce.build.build()
if build["build_state"] == "built_ok":
    ce.project.save(r"C:\PLC-Work\Pump_v2.stu")
result = build
```

**4. It gets back a report listing every change it made** (simplified)

```text
ok: true
result: {"build_state": "built_ok"}
changes made:
  ce.variables.create   P1_Run
  ce.logic.write_st     MAST/Pump1Control
  ce.project.save       C:\PLC-Work\Pump_v2.stu
```

> **Assistant:** Done. I added `P1_Run` and a new section `Pump1Control` in MAST. The project built
> with no errors and is saved as `Pump_v2.stu`. The original file is unchanged.

## The tools

| Tool | What it does |
|---|---|
| `search_api` | Finds the right operations by keyword ("dnp3 points", "add module", "build") |
| `describe_api` | Shows exactly how to call them |
| `run_script` | Runs a short script that does the actual work, and reports every change it made |
| `get_status` | Shows the open project, the last run and anything waiting for your confirmation |
| `commit_ticket` | Asks **you** to approve a download or other equipment action (online mode only) |

Behind those tools there are about 100 operations. In short:

| Area | Examples |
|---|---|
| **Control Expert projects** | create a project for a CPU, open `.stu`/`.sta`, import/export `.xef`/`.zef`, save |
| **Logic** | read and write sections in ST, LD, FBD, SFC and IL; create tasks and sections |
| **Variables and types** | list, create, update and delete variables; browse data types |
| **Hardware** | read the rack layout; add, remove or replace modules, racks and drops; change CPU; CPU Ethernet |
| **Fieldbus and DTMs** | add devices, set addresses, edit Modbus scan lines and datasets |
| **Build** | analyse and build, with errors returned as a list |
| **RemoteConnect projects** | inspect and audit a project, export its configuration, edit DNP3/Modbus/IO points and objects, create new projects, build logic copies |
| **RTU parameter CSVs** | inspect them and make edited copies |
| **Live values** *(online mode)* | read tags over Modbus TCP from the simulator or a controller |
| **Equipment actions** *(online mode, confirmed by you)* | download, run/stop, write values, start/stop the simulator, RemoteConnect downloads |

The full list is in [docs/OPERATIONS.md](docs/OPERATIONS.md).

Prefer one tool per operation (`open_project`, `write_st_logic`, `build_project` ...)? Set
`SEMCP_SURFACE=classic`. See [docs/REFERENCE.md](docs/REFERENCE.md).

## Is it safe?

It is built so it can't surprise you:

- **Your originals are never changed.** RemoteConnect edits always produce a new copy, and
  Control Expert projects are only written when the assistant saves, to the path it names.
- **It only touches the folders you allow** (`SEMCP_READ_ROOTS` / `SEMCP_WRITE_ROOTS`).
- **It starts offline.** By default it cannot talk to any PLC, RTU or simulator at all. You have
  to switch online mode on yourself.
- **Even online, it can't act on equipment by itself.** A download, run/stop, value write or
  simulator start only gets *planned*. Before anything happens, a confirmation pops up for you
  showing exactly what will happen and to which device. Nothing runs unless you click **Yes**, and
  the approval is for that one action only and expires after 10 minutes. If the project changes after
  you approve, the approval is cancelled.
- **It runs in the background.** It never clicks around the Control Expert or RemoteConnect
  windows.
- **Everything is logged.** Every script and every call it made is kept so you can check what
  happened.

> **This software can affect industrial equipment.** It is provided as is, without warranty (see
> [LICENSE](LICENSE)). Keep online mode off unless you are on a test bench or the simulator, read
> every confirmation before accepting it, and never use it on live plant without qualified
> supervision.

## What you need

- A Windows PC with **Control Expert** (or Unity Pro) and/or **SCADAPack RemoteConnect** installed
  and licensed. This tool uses your installation; it doesn't include any Schneider software.
- An AI assistant that supports MCP: Claude Code, Codex, Claude Desktop, ChatGPT desktop, VS Code
  and others.
- [uv](https://docs.astral.sh/uv/) (or Python 3.10+) to install it from source.

## Install

**1. Download and set up**

```powershell
git clone https://github.com/Tim-Tadj/schneider-plc-rtu-mcp
cd schneider-plc-rtu-mcp
uv sync --frozen --no-dev
```

**2. Make a working folder** for the projects you want the assistant to work on, for example
`C:\PLC-Work`, and copy your projects into it.

**3. Add it to your assistant**

Claude Code:

```powershell
claude mcp add schneider-plc-rtu --env SEMCP_READ_ROOTS=C:\PLC-Work --env SEMCP_WRITE_ROOTS=C:\PLC-Work -- "C:\path\to\schneider-plc-rtu-mcp\.venv\Scripts\python.exe" -m schneider_plc_rtu_mcp
```

Codex:

```powershell
codex mcp add schneider-plc-rtu --env SEMCP_READ_ROOTS=C:\PLC-Work --env SEMCP_WRITE_ROOTS=C:\PLC-Work -- "C:\path\to\schneider-plc-rtu-mcp\.venv\Scripts\python.exe" -m schneider_plc_rtu_mcp
```

Claude Desktop, VS Code and others: copy the matching file from [samples/](samples/) and change the
paths. More detail is in [docs/MCP_CLIENTS.md](docs/MCP_CLIENTS.md).

**4. Try it.** Ask: *"What can the Schneider PLC/RTU tools do? Open C:\PLC-Work\MyProject.stu and
summarise it."*

The first time a project opens it can take a minute or two while the vendor software starts.

> Portable builds with Python included (Claude Code, Codex, Claude Desktop `.mcpb`, ChatGPT) can be
> built with `tools/build_client_bundles.py`; see [docs/BUILDS.md](docs/BUILDS.md).

## Common settings

Add these as `--env NAME=value` (or in the `env` section of your client's config).

| Setting | What it's for |
|---|---|
| `SEMCP_READ_ROOTS` / `SEMCP_WRITE_ROOTS` | Folders it may read / write. Separate several with `;` |
| `SEMCP_TOOL_PROFILE` | `inspect` (look only), `offline` (default: edit, build, save) or `full` (adds hardware, DTM and network editing) |
| `SEMCP_ENABLE_ONLINE` | `1` to allow talking to a PLC, RTU or simulator (needs `full`). Off by default |
| `SEMCP_XPDF_CONTEXT` | Path to `SCBForSCADAPack.xpdf`, needed to edit SCADAPack logic |

Every other setting is in [docs/REFERENCE.md](docs/REFERENCE.md).

## Tips

- **Close the project in Control Expert first.** Only one program can have it open for writing.
- **Hardware part numbers must match your catalogue exactly**, e.g. `BMX P34 2020` version `02.70`.
- **Live values need the PLC variable to be located** (`%M`/`%MW`), because they're read over Modbus.
- **Save before downloading.** A download is refused while the project has unsaved changes, so what
  you approve is exactly what gets sent.

## For developers

```powershell
uv sync --frozen --group build
.\.venv\Scripts\python.exe -m unittest discover tests
```

The tests use fakes and never start vendor software or contact a device. Architecture:
[docs/DESIGN.md](docs/DESIGN.md). Full API reference: [docs/API.md](docs/API.md). Contributing:
[AGENTS.md](AGENTS.md). Security issues: [SECURITY.md](SECURITY.md).

## Licence

MIT. Copyright (c) 2026 Tim Tadj. See [LICENSE](LICENSE).

Not affiliated with, endorsed or supported by Schneider Electric. Control Expert, EcoStruxure,
Unity Pro, SCADAPack and RemoteConnect are trademarks of Schneider Electric.
