# Portable Windows builds

Portable releases target Windows x64 and include CPython 3.12, the server and its locked
dependencies, so no Python installation or dependency download is needed. Licensed Schneider
Electric software and projects are installed separately. The builds are unsigned.

Each release contains:

| File | For |
|---|---|
| `schneider-plc-rtu-mcp-claude-code-<version>-windows-x64.zip` | Claude Code ([guide](../packaging/claude-code/README.md)) |
| `schneider-plc-rtu-mcp-codex-<version>-windows-x64.zip` | Codex ([guide](../packaging/codex/README.md)) |
| `schneider-plc-rtu-mcp-chatgpt-<version>-windows-x64.zip` | ChatGPT desktop app ([guide](../packaging/chatgpt/README.md)) |
| `schneider-plc-rtu-mcp-<version>-windows-x64.mcpb` | Claude Desktop ([guide](../packaging/mcpb/README.md)) |
| `schneider_plc_rtu_mcp-<version>-py3-none-any.whl` | Installation into an existing Python |
| `SHA256SUMS.txt` | Checksums of the above |

Every bundle contains `runtime\schneider-plc-rtu-mcp.exe`, a PyInstaller onedir build of
`packaging/server_launcher.py`. The same executable serves three roles:

- with no arguments it confines its settings to one disposable workspace in the `offline` profile
  with online operations disabled, then starts the MCP server over stdio;
- with `--script-worker` it is the code-mode script worker: the server re-enters its own executable
  for every `run_script`, and the flag is handled before anything else is imported;
- with `--self-check` or `--configure-bundle` it supports `Setup.ps1`.

The default workspace is the bundle's `workspace` folder for the ZIP bundles and
`%LOCALAPPDATA%\schneider-plc-rtu-mcp\workspace` for the MCPB and for direct launches. The
workspace boundaries are checks in the server, not an operating system sandbox.

## Build from source

Use a clean, committed checkout on Windows x64:

```powershell
uv sync --frozen --group build --python 3.12
.\.venv\Scripts\python.exe tools\build_client_bundles.py
```

The build needs `uv`, `git`, CPython 3.12 x64 and package index access. The builder refuses a
dirty tree, records the commit, checks that the server wheel contains only package sources and
metadata, freezes the launcher, runs `--self-check`, and writes the bundles, the wheel and
`SHA256SUMS.txt` to `dist/<version>`. It refuses an existing output directory and fails if the
source changes during the build.
