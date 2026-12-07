# MCP clients

Run the server on the Windows machine that has the licensed Schneider Electric software, its COM
registrations, the RemoteConnect DTM catalogue and the SCADAPack XPDF context. A client in WSL, a
Linux container or a cloud executor does not gain those components by receiving a Windows path.

The simplest route is a [portable build](BUILDS.md). For a source installation, create the
environment once from a fixed checkout and point every client at its absolute `python.exe`:

```powershell
uv sync --frozen --no-dev
uv pip check --python .venv\Scripts\python.exe
```

The command is `C:\path\to\schneider-plc-rtu-mcp\.venv\Scripts\python.exe` with arguments
`-m schneider_plc_rtu_mcp`. The samples call the server `schneider-plc-rtu`.

| Client | Sample |
|---|---|
| Claude Code | [claude-code.json](../samples/claude-code.json) |
| Codex CLI and IDE | [codex.toml](../samples/codex.toml) |
| Claude Desktop | [claude_desktop_config.json](../samples/claude_desktop_config.json) |
| VS Code | [vscode-mcp.json](../samples/vscode-mcp.json) |
| Claude plugin (Claude Code, Cowork) | [claude-plugin](../samples/claude-plugin/README.md) |

Replace the example paths consistently. Create a disposable workspace, copy project bundles into it
and keep engineering originals elsewhere. The main settings are:

| Setting | Use |
|---|---|
| `SEMCP_TOOL_PROFILE` | `offline` for inspection and copy editing, `inspect` for reads only, `full` for hardware, DTM and network editing and equipment plans |
| `SEMCP_ENABLE_ONLINE` | `0`; online operations need `full` and `1` |
| `SEMCP_READ_ROOTS`, `SEMCP_WRITE_ROOTS` | The disposable workspace (`;` separates several directories) |
| `SEMCP_WORKSPACE` | Where the journal and script runs are kept |
| `SEMCP_XPDF_CONTEXT` | Installed `SCBForSCADAPack.xpdf`, for SCADAPack logic projects |
| `SEMCP_REMOTECONNECT_HOME` | RemoteConnect installation, when not discovered automatically |

The full list is in the [README](../README.md#settings). Without explicit roots the server uses its
working directory; configure the roots instead of relying on a client's working directory. UNC and
URL paths are rejected. These are checks in the server, not an operating system sandbox.

## Claude Code

For one isolated session:

```powershell
claude --mcp-config .\samples\claude-code.json --strict-mcp-config
```

Or register the server for a project:

```powershell
claude mcp add --scope local --transport stdio --env SEMCP_TOOL_PROFILE=offline --env SEMCP_READ_ROOTS=C:\PLC-Work --env SEMCP_WRITE_ROOTS=C:\PLC-Work schneider-plc-rtu -- "C:\path\to\schneider-plc-rtu-mcp\.venv\Scripts\python.exe" -m schneider_plc_rtu_mcp
claude mcp get schneider-plc-rtu
```

Use `/mcp` to check the connection. See the [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp).

## Codex

Merge [codex.toml](../samples/codex.toml) into `%USERPROFILE%\.codex\config.toml` or a trusted
project's `.codex\config.toml`, or register it directly:

```powershell
codex mcp add schneider-plc-rtu --env SEMCP_TOOL_PROFILE=offline --env SEMCP_READ_ROOTS=C:\PLC-Work --env SEMCP_WRITE_ROOTS=C:\PLC-Work -- "C:\path\to\schneider-plc-rtu-mcp\.venv\Scripts\python.exe" -m schneider_plc_rtu_mcp
codex mcp list
```

The sample keeps approval prompts for writes and a 600 second tool timeout; vendor builds and
exports can be slow. A client timeout does not prove the vendor operation stopped. See the
[OpenAI MCP documentation](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

## Claude Desktop and Cowork

Merge [claude_desktop_config.json](../samples/claude_desktop_config.json) into
`%APPDATA%\Claude\claude_desktop_config.json` and restart, or install the `.mcpb` from a release.
Manual desktop configuration does not carry over to Cowork. Cowork can load local plugins with MCP
servers in local sessions on the device, but not in cloud sessions; the
[plugin sample](../samples/claude-plugin/README.md) is a starting point, and the vendor software has
not been verified inside Cowork.

## VS Code

Use [vscode-mcp.json](../samples/vscode-mcp.json) as `.vscode/mcp.json`, or the Claude Code sample as
a workspace `.mcp.json`. With a remote window, make sure the server process runs on the local
Windows host.

## Keeping results small

- Use code mode (the default). One script can open a project, make several edits, build and return
  only the summary you need, instead of many tool round trips.
- Start with `inspect` or `offline`; the `full` profile adds operations most tasks do not need.
- Read large sections in pages (`ce.logic.read_st` with `offset` and `limit`), inspect workbook
  schemas with `limit=0` before selecting one sheet, and filter parameter CSVs with `tag_filter`.
- Stage related configuration edits in one copy and build once when the candidate is complete.
- Return counts, warnings, changed identifiers and output paths first, and keep build failures and
  truncation markers when summarising.
