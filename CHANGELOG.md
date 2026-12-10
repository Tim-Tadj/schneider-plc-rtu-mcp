# Changelog

## 1.1.1 (2026-12-10)

- RemoteConnect online: plans now answer RemoteConnect's own read and write dialogs. A
  configuration read acknowledges "Read ... successful." (the only dialog a read answers); a
  configuration write answers Yes to the write confirmation and OK to the logic restart and Online
  Modification notices and to "Write ... successful.". Caller rules still match first. Before this,
  `rc.online.read_config` tickets aborted at the end of an otherwise successful read.

## 1.1.0 (2026-12-08)

- RemoteConnect online: fix the native bridge so read and write work against real SCADAPack x70
  RTUs. The bridge executable is now `RemoteConnect-fdt-bridge.exe` (the vendor DNP3 stack only
  connects for allow-listed entry assemblies; other names failed with "Device Address 0 is already
  in use"), the build directory links the install's `Firmware` folder (fixes "Unable to read from
  device"), and the bridge runs on an STA thread with a real message pump so large configuration
  writes no longer lose the connection.
- RemoteConnect online read-back: `rc.online.plan_read_config` / `read_config` (configuration,
  optional workbook and logic outputs) and `plan_read_identity` / `read_identity`.
- `rc.workbook.diff` compares two configuration workbooks sheet by sheet; `rc.workbook.inspect`
  pages through any sheet.
- `rc.project.stage` copies a project bundle (PRJ/STU/STA, optional parameter CSV) to a working folder;
  RCZ bundle support; libset handling for logic builds; a more robust `rc.audit`.
- `modbus.read_objects` reads every RemoteConnect object that has a Modbus register, driven by a
  configuration workbook.
- `ws.append_rows` / `ws.read_rows` for tabular workspace data.
- Docs, snapshots and tests updated for the above.

## 1.0.0 (2026-12-07)

First public release.

- MCP server for Schneider Electric EcoStruxure Control Expert (Unity Pro; M340, M580, Premium,
  Quantum) and SCADAPack RemoteConnect (SCADAPack 47x/57x RTUs) on Windows, fully headless.
- Code mode by default: `search_api`, `describe_api`, `run_script` and `get_status` (plus
  `commit_ticket` with online operations enabled) over a typed Python API with namespaces `ce`, `rc`,
  `plc`, `modbus`, `sim`, `session` and `ws`. Scripts run in a child process with time, call and
  mutation limits, and every run is logged; the newest 200 runs are kept (`SEMCP_RUNS_KEEP`).
- Classic surface (`SEMCP_SURFACE=classic` or `both`) with one tool per operation and guided
  workflow prompts.
- One operation registry with declared effects and one dispatcher for every call. Profiles
  (`inspect`, `offline`, `full`), an online opt-in, read and write roots and a call journal.
- Equipment and simulator operations run only through single-use tickets confirmed by the user via
  MCP elicitation or the server's own dialog. A Control Expert download requires a saved, unmodified
  application.
- Control Expert: projects, variables, sections in ST, LD, FBD, SFC and IL, XML exchange, hardware,
  DTMs, networks, animation tables, build, simulator and Modbus TCP live values.
- RemoteConnect: project inspection and audit, configuration export, copy-only bulk-edit workbook
  edits with re-export verification, new projects, parameter CSV copies, logic build copies and
  online operation plans, through a headless native helper compiled on the workstation.
- Portable Windows bundles for Claude Code, Codex, the ChatGPT desktop app and Claude Desktop
  (MCPB), with the frozen executable doubling as the code-mode script worker.
- Settings use the `SEMCP_` prefix; the earlier `CE_MCP_` names are accepted as aliases.
