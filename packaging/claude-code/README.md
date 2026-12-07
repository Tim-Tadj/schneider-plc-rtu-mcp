# schneider-plc-rtu-mcp for Claude Code on Windows

Extract this ZIP to a permanent directory on the Windows engineering workstation.
It contains the MCP server executable, a Python runtime, pinned dependencies and
local scripts. It starts in the `offline` profile with online equipment
operations disabled, and exposes the code-mode tools (`search_api`,
`describe_api`, `run_script`, `get_status`).

You need Windows x64, Claude Code installed on Windows and the licensed
Schneider Electric software your projects need (EcoStruxure Control Expert
and/or SCADAPack RemoteConnect). Python is included; vendor software, licences
and projects are installed separately.

## Set up and start

Open PowerShell in the extracted directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ClaudeCode.ps1
```

Setup checks the bundle's file hashes and the included runtime without
downloading anything. It writes the plugin's `.mcp.json` with absolute paths and
does not register anything in Claude settings. The launcher opens Claude Code in
the configured workspace and loads the local plugin with `--plugin-dir`.

The default workspace is the empty `workspace` directory beside these scripts.
Copy complete project bundles into it for inspection and editing, and keep
engineering originals outside it. To use another disposable workspace or
SCADAPack context:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1 -Workspace "C:\PLC-Work" -XpdfContext "C:\Path\To\SCBForSCADAPack.xpdf"
```

Setup discovers a single installed SCADAPack XPDF context automatically. Use
`-RemoteConnectHome "C:\Path\To\RemoteConnect"` for a non-default RemoteConnect
installation. Re-run setup after moving the extracted directory or changing
these paths. The workspace boundaries are checks in the server, not an
operating system sandbox.

Validate the configured plugin, then use `/mcp` in Claude Code to check the
connection:

```powershell
claude plugin validate --strict .\claude-plugin
```

Validation does not prove that the installed Schneider Electric software can
open a project.

## Optional persistent installation

To have Claude Code remember the plugin for one project directory, run these
from that directory (replace the bundle path):

```powershell
claude plugin marketplace add --scope local "C:\Tools\schneider-plc-rtu-mcp-claude-code"
claude plugin install --scope local schneider-plc-rtu-mcp@schneider-plc-rtu-local
```

Keep the extracted bundle in place. Start `claude` normally afterwards, without
also loading `--plugin-dir` or registering a second copy of the server. See
[plugin marketplaces](https://code.claude.com/docs/en/plugin-marketplaces) and
the [plugin reference](https://code.claude.com/docs/en/plugins-reference).
