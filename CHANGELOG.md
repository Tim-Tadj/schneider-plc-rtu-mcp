# Changelog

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
