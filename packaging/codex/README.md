# schneider-plc-rtu-mcp for Codex on Windows

Windows x64 bundle for native Codex sessions. It contains the server
executable, a Python runtime, locked dependencies and an offline configuration.
Schneider Electric software and projects are installed separately.

Extract the ZIP to a permanent directory on the engineering workstation. In
PowerShell 7.3 or later (`pwsh`), from that directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1
pwsh -NoProfile -ExecutionPolicy Bypass -File .\Start-Codex.ps1
```

Setup checks the bundled runtime and writes absolute local launch paths without
downloading packages. Optional setup arguments are `-Workspace`, `-XpdfContext`
and `-RemoteConnectHome`. The default workspace is the bundle's `workspace`
directory; place disposable project copies there. The generated configuration
uses `SEMCP_TOOL_PROFILE=offline` and `SEMCP_ENABLE_ONLINE=0`.

For the ChatGPT desktop app, double-click `Install-ChatGPT.cmd`, then review
and install the plugin in the app.

`Start-Codex.ps1` passes the generated MCP settings to one Codex session; it
needs PowerShell 7.3 or later to preserve quoted arguments. Setup and the
launcher do not edit global Codex settings. Check `/mcp` in the new session.

To install the plugin persistently, register this bundle as a local marketplace
after setup:

```powershell
codex plugin marketplace add 'C:\path\to\extracted-bundle'
codex plugin add schneider-plc-rtu-mcp@schneider-plc-rtu-local
codex plugin list
```

Use either the plugin or the session launcher, not both, so the server does not
start twice. Keep the bundle in place; after moving it, rerun setup and refresh
the installed plugin. The generated `codex.toml` shows the equivalent direct MCP
configuration.

Keep approval prompts for writes. The workspace boundaries are checks in the
server, which still runs with the Windows account's permissions. Do not place
engineering originals in the workspace.

See [MCP client guidance](https://github.com/Tim-Tadj/schneider-plc-rtu-mcp/blob/main/docs/MCP_CLIENTS.md)
and the [OpenAI plugin documentation](https://developers.openai.com/plugins/build/plugins).
