# schneider-plc-rtu-mcp: MCP server for Schneider Electric Control Expert (Unity Pro) and SCADAPack RemoteConnect

`schneider-plc-rtu-mcp` is a Model Context Protocol (MCP) server that lets AI coding agents such as
Claude Code and Codex work with Schneider Electric automation projects on a Windows engineering
workstation. It drives EcoStruxure Control Expert (formerly Unity Pro) for M340, M580, Premium and
Quantum PLC projects, and SCADAPack RemoteConnect for SCADAPack 474/574 and other SCADAPack 47x/57x
RTU projects. An agent can inspect projects, write IEC 61131-3 logic in Structured Text and the other
languages, edit variables, hardware and RTU configuration, build, and save, all headlessly and on
copies, while anything that would touch a PLC, RTU or simulator waits for a human to confirm it.

> **Not affiliated with, endorsed or supported by Schneider Electric.** Control Expert, EcoStruxure,
> Unity Pro, SCADAPack and RemoteConnect are trademarks of Schneider Electric.

> **This software can affect industrial equipment.** It is provided as is, without warranty of any
> kind (see [LICENSE](LICENSE)). Keep online operations disabled unless you are working on a test
> bench or the simulator, review every confirmation before accepting it, and never point it at
> production equipment without qualified supervision.

## What it does

- **Control Expert projects** (Unity Developer's Edition COM server, `PSBroker.PServerBroker`):
  create a project for a given CPU, open `.stu`/`.sta`, import and export `.xef`/`.zef`, browse
  tasks, sections, variables and types, read and write sections in ST, LD, FBD, SFC and IL (plain
  Structured Text needs no XML), create, update and delete variables, walk and edit the hardware
  topology, add DTMs and Modbus scan lines, analyse and build, and save.
- **SCADAPack RemoteConnect projects**: discover the paired `.PRJ`/`.RCZ`/`.STU`/`.STA` files, audit
  a project, open its logic in the SCADAPack logic editor, export the native configuration to the
  RemoteConnect bulk-edit workbook, patch typed fields or add objects with their Modbus, DNP3,
  physical I/O and browser links, import the result into a new project copy and prove that the
  requested changes survived a native re-export. Create complete new projects, inspect and edit
  runtime parameter CSVs, and build logic copies.
- **Live values** (opt-in): read tags over Modbus TCP from the simulator or a controller. Writing
  values, downloads, run/stop, simulator start and stop and RemoteConnect online transfers are
  planned by the agent and committed only after a person confirms them.

```
AI agent --MCP/stdio--> schneider-plc-rtu-mcp --COM--> Control Expert / SCADAPack logic editor
                                              --x86 .NET child--> RemoteConnect FDT/DTM services
                                              --Modbus TCP--> simulator or controller (opt-in)
```

## Safety model

- **Profiles.** `SEMCP_TOOL_PROFILE` selects `inspect` (reads only), `offline` (the default: reads,
  copy editing, building and saving) or `full` (adds hardware, DTM and network editing and the
  ability to plan equipment operations).
- **Online opt-in.** Anything that talks to a controller or the simulator also needs
  `SEMCP_ENABLE_ONLINE=1` with the `full` profile.
- **Tickets and human confirmation.** Every operation declares an effect. Operations that change
  equipment or the simulator (downloads, run/stop, Modbus writes, simulator start and stop,
  RemoteConnect configuration writes) never run directly. A plan operation returns a single-use,
  ten-minute ticket bound to the target and to the SHA-256 of every project file involved. The
  `commit_ticket` tool then asks the user, through MCP elicitation when the client supports it and
  otherwise through the server's own Windows dialog, and re-checks everything before running.
  Scripts can plan but can never commit. A Control Expert download also requires a saved,
  unmodified application, so the confirmed hash covers exactly what is downloaded.
- **Copy-only editing.** RemoteConnect configuration, workbook, parameter CSV and logic edits write
  new outputs; source projects are never modified. Paths are checked against `SEMCP_READ_ROOTS` and
  `SEMCP_WRITE_ROOTS`.
- **Headless.** The server never shows or automates the vendor user interface. Vendor dialogs are
  answered by a per-request policy and anything unexpected is declined and reported.
- **No operating system sandbox.** Code-mode scripts run in a plain child Python process inside your
  agent harness (Claude Code, Codex and similar), which governs what local processes may do. The
  safety boundary is the server's dispatcher and its confirmed tickets, not a sandbox, and project
  files opened through vendor software must be trusted.

## Requirements

- Windows x64.
- A licensed installation of EcoStruxure Control Expert (or Unity Pro) for PLC projects, and/or
  SCADAPack RemoteConnect for SCADAPack RTU projects, on the same machine as the server. The
  Unity Developer's Edition automation server ships with Control Expert.
- For SCADAPack logic, the installed `SCBForSCADAPack.xpdf` context file (`SEMCP_XPDF_CONTEXT`).
- Python 3.10 or later for a source installation; the portable builds include Python.

Nothing from Schneider Electric is redistributed: no DLLs, catalogues, schemas, licences or
projects. The RemoteConnect helper is compiled on the workstation against the installed assemblies.

## Install

Portable Windows builds include Python and every dependency. See [docs/BUILDS.md](docs/BUILDS.md).

| Client | Route |
|---|---|
| Claude Code | Extract the Claude Code ZIP, run `Setup.ps1`, then `Start-ClaudeCode.ps1` ([guide](packaging/claude-code/README.md)) |
| Codex | Extract the Codex ZIP, run `Setup.ps1`, then `Start-Codex.ps1` with PowerShell 7.3+ ([guide](packaging/codex/README.md)) |
| Claude Desktop | Open the `.mcpb` file and install it ([guide](packaging/mcpb/README.md)) |
| ChatGPT desktop app | Extract the ChatGPT ZIP and double-click `Install-ChatGPT.cmd` ([guide](packaging/chatgpt/README.md)) |

Portable builds always start in the `offline` profile with online operations disabled, confined to
one disposable workspace.

From source:

```powershell
git clone https://github.com/Tim-Tadj/schneider-plc-rtu-mcp
cd schneider-plc-rtu-mcp
uv sync --frozen --no-dev
```

Then point your client at `.venv\Scripts\python.exe -m schneider_plc_rtu_mcp`. Ready-made
configurations are in [samples/](samples/): [Claude Code](samples/claude-code.json),
[Codex](samples/codex.toml), [Claude Desktop](samples/claude_desktop_config.json),
[VS Code](samples/vscode-mcp.json) and a [Claude plugin](samples/claude-plugin/README.md). For
example, for one Claude Code session:

```powershell
claude --mcp-config .\samples\claude-code.json --strict-mcp-config
```

More detail, including Codex and Claude Code registration commands, is in
[docs/MCP_CLIENTS.md](docs/MCP_CLIENTS.md).

## Code mode quick start

By default the server exposes four tools rather than one per operation, and a fifth,
`commit_ticket`, when online operations are enabled:

| Tool | Purpose |
|---|---|
| `search_api` | Find operations by keyword, optionally within a namespace |
| `describe_api` | Typed Python stubs for operations or namespaces |
| `run_script` | Run a short Python script against the API in a fresh child process |
| `get_status` | Open project, last script run and pending tickets |
| `commit_ticket` | Ask the user to confirm a planned equipment operation (online opt-in only) |

Scripts see the namespaces `ce` (Control Expert and SCADAPack logic), `rc` (RemoteConnect), `plc`,
`modbus`, `sim`, `session` and `ws` (data kept between runs). The full generated reference is
[docs/API.md](docs/API.md); [docs/OPERATIONS.md](docs/OPERATIONS.md) lists every operation with its
effect and least profile.

An example script for `run_script` that opens a project copy, adds a variable and an ST section,
builds and saves under a new name:

```python
ce.project.open(r"C:\PLC-Work\Pump.stu")
ce.variables.create("PumpRun", "EBOOL", comment="Pump run command")
ce.logic.write_st("MAST", "PumpControl",
                  "PumpRun := StartPB AND NOT StopPB AND NOT Fault;",
                  declare="StartPB:EBOOL, StopPB:EBOOL, Fault:EBOOL")
build = ce.build.build()
if build.get("build_state") == "built_ok":
    ce.project.save(r"C:\PLC-Work\Pump_edited.stu")
result = {"build": build, "variables": ce.variables.list(name_filter="Pump")}
```

Set `result` to return a JSON value; `print()` output is returned too. Nothing saves automatically,
and a script that fails after editing marks the session dirty. Each run is logged under
`<workspace>/.semcp/runs/<run_id>/`.

To plan an equipment operation, a script calls a `plan_*` operation (for example
`plc.plan_transfer("pc_to_plc")`) and returns the ticket id; the user then commits it with
`commit_ticket` and confirms the dialog.

## Settings

Settings are read once from the environment at start-up. The older `CE_MCP_*` names (and
`REMOTECONNECT_HOME`) are accepted as aliases; the `SEMCP_` name wins when both are set.

| Setting | Default | Purpose |
|---|---|---|
| `SEMCP_TOOL_PROFILE` | `offline` | `inspect`, `offline` or `full` |
| `SEMCP_ENABLE_ONLINE` | off | `1` enables online operations (needs `full`) |
| `SEMCP_READ_ROOTS` | current directory | `;`-separated directories the server may read |
| `SEMCP_WRITE_ROOTS` | current directory | `;`-separated directories the server may write |
| `SEMCP_WORKSPACE` | `%LOCALAPPDATA%\schneider-plc-rtu-mcp` | Journal, script runs and saved script data |
| `SEMCP_SURFACE` | `code` | `code`, `classic` or `both` |
| `SEMCP_RUNS_KEEP` | `200` | Script run directories kept; older ones are pruned at start (`0` keeps all) |
| `SEMCP_XPDF_CONTEXT` | none | Installed `SCBForSCADAPack.xpdf`, for SCADAPack logic projects |
| `SEMCP_LIBSET_VERSION` | none | Library set version for the SCADAPack context |
| `SEMCP_REMOTECONNECT_HOME` | discovered | RemoteConnect installation directory, when several or a non-default one exist |
| `SEMCP_SCHEMA_DIR` | discovered | Control Expert XML exchange schema directory |
| `SEMCP_COM_TIMEOUT_SECONDS` | `120` | Timeout for one COM call |
| `SEMCP_BROKER_PROGID` | `PSBroker.PServerBroker.1` | Automation broker ProgID |
| `SEMCP_BROKER_CONTEXT_PROGID` | `PServerBroker.PServerBrokerContext.1` | Broker context ProgID |

## Classic surface

`SEMCP_SURFACE=classic` exposes one MCP tool per operation instead (for example `open_project`,
`write_st_logic`, `build_project`, `inspect_remoteconnect_project`, `plc_transfer`), with the guided
workflow prompts; `both` exposes both surfaces. The tool sets per profile are fixed by snapshot tests
in `tests/snapshots/`. Classic tools for equipment operations plan and commit in one call, with the
same confirmation.

## Notes and troubleshooting

- **Live values come from Modbus TCP.** The automation API has no live tag access, so
  `modbus.read_tags` reads located `%M`/`%MW` variables (by name or address). The simulator exposes a
  Modbus server on `127.0.0.1:502`. 32-bit values default to low word first.
- **Catalogue references must match exactly.** `ce.project.new` and `ce.hardware.add_module` need the
  part number and version exactly as in your installed hardware catalogue, for example
  `BMX P34 2020` with `02.70`.
- **Write access already reserved.** Close the project in the Control Expert window or any other
  automation client first; the server holds one write token per session.
- **First call is slow.** Opening or creating a project starts the vendor server and can take 30 to
  120 seconds. Allow generous tool timeouts in the client.
- **A clean logic build does not prove RemoteConnect configuration synchronisation**, and a generic
  Control Expert transfer is not a complete SCADAPack download.

[docs/DESIGN.md](docs/DESIGN.md) describes the architecture and
[docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) the vendor compatibility evidence and limits.

## Development and testing

```powershell
uv sync --frozen --group build
.\.venv\Scripts\python.exe -m unittest discover tests
```

The unit tests use fakes and synthetic fixtures and never start vendor software or contact a device.
`tools/gen_api_doc.py` and `tools/gen_operations_doc.py` regenerate the API and operations
references, and tests fail when they drift from the registry. `tools/build_client_bundles.py`
builds the portable bundles from a clean, committed checkout. See [AGENTS.md](AGENTS.md) for
contributor rules and [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

## Licence

MIT. Copyright (c) 2026 Tim Tadj. See [LICENSE](LICENSE).

Not affiliated with, endorsed or supported by Schneider Electric. Control Expert, EcoStruxure,
Unity Pro, SCADAPack and RemoteConnect are trademarks of Schneider Electric.
