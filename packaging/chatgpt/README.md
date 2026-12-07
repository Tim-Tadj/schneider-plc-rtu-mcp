# schneider-plc-rtu-mcp for the ChatGPT desktop app

1. Extract this ZIP to a permanent local folder on your Windows engineering workstation.
2. Double-click `Install-ChatGPT.cmd`.
3. Review the plugin in ChatGPT and select **Install**. Start a new local chat.

Python and the server dependencies are included. Setup checks the payload
hashes, detects a single installed SCADAPack XPDF context and creates an empty
`workspace` folder. Copy project bundles into it and keep engineering originals
elsewhere. Licensed Schneider Electric software is installed separately.

The server runs in the `offline` profile with online operations disabled. The
workspace boundaries are checks in the server, not an operating system sandbox.

For a different disposable folder or an ambiguous SCADAPack installation:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Install-ChatGPT.ps1 -Workspace 'C:\PLC-Work' -XpdfContext 'C:\Path\To\SCBForSCADAPack.xpdf'
```

The installer opens the local plugin review link; you approve the installation
in the app. It does not change global client settings. Keep this folder in place
because the installed plugin refers to its runtime. Rerun the installer after
moving it and reinstall the refreshed plugin.

For a custom MCP form instead, the command is the absolute path to
`runtime\schneider-plc-rtu-mcp.exe`. Leave arguments, environment and working
directory blank to use `%LOCALAPPDATA%\schneider-plc-rtu-mcp\workspace`. Do not
register the server twice.

The ZIP targets local Windows execution in the ChatGPT desktop app; ChatGPT web
and cloud execution cannot reach this workstation's Schneider Electric
software. The builds are unsigned, so Windows or workplace policy may prompt or
block them.
