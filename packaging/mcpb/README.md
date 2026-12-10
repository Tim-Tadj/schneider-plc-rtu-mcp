# schneider-plc-rtu-mcp for Claude Desktop on Windows

This MCPB includes the server, a Python runtime and dependencies. You do not
need to install Python, enter a command path or edit JSON. Licensed Schneider
Electric software (EcoStruxure Control Expert and/or SCADAPack RemoteConnect)
must already be installed on the Windows x64 workstation. No Schneider Electric
files, licences or projects are included.

## Install

1. Download the Windows `.mcpb` from the
   [releases page](https://github.com/Tim-Tadj/schneider-plc-rtu-mcp/releases).
2. Open the file with Claude Desktop, review the installation dialogue and
   install it.
3. Leave the optional workspace and XPDF settings blank for automatic setup.
   Copy complete project bundles into the workspace before using the server.

This server requires Windows x64. Use the portable Windows ZIP from the same
release for a client that accepts local stdio servers but not MCPB.

## Workspace and SCADAPack context

The default workspace is `%LOCALAPPDATA%\schneider-plc-rtu-mcp\workspace`. The
server creates it when needed. To use another location, choose a separate local
directory in the extension's workspace setting. Keep original engineering
projects outside it and work with complete copies.

The server discovers the installed SCADAPack XPDF context. If it cannot identify
exactly one, select the installed `SCBForSCADAPack.xpdf` file in the optional
XPDF setting. Do not copy vendor files into the extension.

Every launch uses the `offline` profile with online equipment operations
disabled. Reads and writes are confined to the chosen workspace by the server's
policy, which is not an operating system sandbox. Installation and start-up do
not open a project or connect to any device.

## Build validation

The release builder substitutes the version, supplies the frozen executable and
stages the manifest. The [MCPB CLI](https://github.com/modelcontextprotocol/mcpb/blob/main/CLI.md)
can check it:

```powershell
mcpb validate path\to\staged\manifest.json
mcpb info schneider-plc-rtu-mcp-1.1.1-windows-x64.mcpb
```

Manifest validation checks package structure only.
