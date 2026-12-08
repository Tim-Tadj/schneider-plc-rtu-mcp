# Reference

Technical reference moved out of the README: every setting, the classic tool surface and troubleshooting notes. See also [DESIGN.md](DESIGN.md), [API.md](API.md) and [OPERATIONS.md](OPERATIONS.md).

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
| `SEMCP_LIBSET_VERSION` | `KEEP` | Library set for SCADAPack logic: `KEEP` (the project's own libset, as RemoteConnect does), `LATEST` (upgrade) or a version such as `16.2` (normalised to `V16.2`). Used for the broker context and for opening `.STA` archives; `get_status` reports the effective value |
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

[DESIGN.md](DESIGN.md) describes the architecture and
[COMPATIBILITY.md](COMPATIBILITY.md) the vendor compatibility evidence and limits.
