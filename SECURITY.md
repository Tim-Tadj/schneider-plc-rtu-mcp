# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's
[private vulnerability reporting](https://github.com/Tim-Tadj/schneider-plc-rtu-mcp/security/advisories/new)
for this repository. Do not open a public issue for a vulnerability. Include the version, the
client you used, the profile and settings, and the steps to reproduce. Do not include real project
files, credentials or details that identify a site or its equipment.

You should receive an acknowledgement within two weeks. This is a personal open source project
without a support contract.

Problems in Schneider Electric software itself should be reported to Schneider Electric.

## Safety model in brief

- The server runs locally over stdio, with the permissions of the Windows account that starts it.
- Every operation declares an effect. Profiles (`inspect`, `offline`, `full`) and a separate online
  opt-in (`SEMCP_ENABLE_ONLINE=1`) decide which effects are available.
- Operations that change equipment or the simulator never run directly. They are planned into a
  single-use ticket bound to the target and to project file hashes, and run only after the user
  confirms through MCP elicitation or the server's own dialog. Scripts cannot commit tickets.
- Editing produces copies; source projects are not modified. Paths are checked against configured
  read and write roots.
- There is deliberately no operating system sandbox for code-mode scripts; the agent harness
  governs local processes. Path checks are not a sandbox for vendor software, so only open trusted
  project files.

Of particular interest are any way to run a physical or simulator operation without a confirmed
ticket, to commit a ticket from a script, to read or write outside the configured roots, or to
modify a source project in place.
