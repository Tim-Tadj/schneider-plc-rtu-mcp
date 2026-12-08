# schneider-plc-rtu-mcp design

MCP server for Schneider Electric automation engineering tools: EcoStruxure Control Expert
(Unity Pro; M340, M580, Premium, Quantum) and SCADAPack RemoteConnect (SCADAPack 47x/57x RTUs).
Windows only. Headless only: no GUI automation of any kind.

## Principles

1. **Code mode is the primary surface.** The model discovers a typed Python API and runs short
   scripts against it. Only a handful of classic tools exist.
2. **One source of truth.** Every operation is a decorated Python function in `api/`. Stubs, the
   search index, classic tools (if any), docs and manifests are generated from the registry.
3. **One dispatcher.** Scripts and classic tools both call `dispatcher.invoke(op, args, caller)`.
   It is the only path to COM, the native bridge or Modbus. Policy lives there.
4. **Physical operations are never executed by a script.** Scripts may *plan* them; a human-visible
   confirmation commits them.
5. **Source projects are never mutated in place.** Edits happen on run-created copies or
   explicitly saved outputs.
6. **Headless.** No `DisplayStart`, no window automation. Vendor dialogs are answered in-process by
   a per-request policy; anything unexpected is declined and reported.

## Layout

```
src/schneider_plc_rtu_mcp/
  core/        settings, registry (@operation, Effect), dispatcher, policy, paths, handles,
               journal (run/call log), tickets, confirm (dialog), errors
  pserver/     shared Unity/UDE PServer engine: STA apartment, broker + BrokerProfile, session,
               iids, constants, variables, logic, hardware, dtm, networks, build, online
  products/
    control_expert/  discovery, profile, schema (XSD), lang_reference, simulator
    remoteconnect/   discovery, profile, bundle (PRJ), workbook (bulk edit XLS), parameter_csv,
                     audit, logic_archive (.STA), native/ (client, protocol, C# sources)
  fieldbus/    modbus
  api/         models + operation modules (ce, rc, logic, variables, hardware, dtm, online,
               modbus, ws) - the only place @operation appears
  codemode/    stubs + search index generation, executor (child-process worker), worker runtime
  mcp/         app factory, code-mode tools, classic tools, confirmation (elicitation), prompts
```

Dependency direction: `mcp -> codemode/api -> products/pserver/fieldbus -> core`. `core` imports no
vendor code. An import-lint test enforces this.

## Products and sessions

- A product is a `BrokerProfile(progid, context_progid, xpdf, libset)` chosen when a project is
  opened (by file type or explicit `product=`), not by import-time environment variables.
- `.STA` archives open through `OpenArchiveWithLibsetVersion(archive, libset, "")`, the vendor path
  (it works from a 64-bit session). If that fails the session falls back to
  `OpenAPXWithLibsetVersion` on the archive's APX/APD payload and records the method in
  `archive_materialization`. The libset is `SEMCP_LIBSET_VERSION`: `KEEP` by default (the
  project's own libset), `LATEST` or an explicit version; the same value is set on the broker
  context. The source archive is never modified.
- A build whose linker output says `Project/Libset inconsistency` returns `error_kind:
  libset_inconsistent`. It means the project's stored libset does not match the one installed on
  this PC (an environment mismatch, not a logic error); libraries are never updated automatically.
- One active PServer application at a time (vendor limit, unverified otherwise), but projects are
  addressed by handle (`proj:1`) so the limit can be lifted without an API break.
- Settings come from one `Settings` object built in `main()`. Environment prefix `SEMCP_`; the old
  `CE_MCP_` names are accepted as aliases.

## Effects and policy

`Effect`: `READ`, `SESSION`, `EDIT_COPY`, `EDIT_SESSION`, `SAVE`, `ONLINE_READ`, `SIMULATOR`,
`PHYSICAL`. Every operation declares exactly one; a missing effect fails at import.

| Caller | Allowed |
|---|---|
| script | READ, SESSION, EDIT_COPY, EDIT_SESSION, SAVE; ONLINE_READ only with online opt-in; `plan_*` for PHYSICAL/SIMULATOR |
| classic | as script, plus `commit_ticket` (and legacy tools that plan and commit in one call) |

Profiles (`inspect`, `offline`, `full`, `full`+online) map to effect sets. Path arguments are typed
(`ReadPath`, `WritePath`, `XmlText`) and checked against read/write roots by the dispatcher.
An operation may raise its least profile (`min_profile`) above its effect's default; v0.20 exposed
some Control Expert hardware, DTM, network and animation operations only in `full`, and the
profile tool sets are kept identical. The generated mapping is in `docs/OPERATIONS.md`.

## Physical operations: tickets

`PHYSICAL` and `SIMULATOR` operations never run on a plain call: the dispatcher refuses them unless a
live `CommitAuthority` for the ticket being committed accompanies the call.

- **Plan.** A `plan_*` operation (`READ`, raised to `full`) validates its input and returns a
  `TicketRequest`; the dispatcher binds the parameters against the operation that would run, stores a
  `Ticket` in the in-process `TicketStore` (`core/tickets.py`) and returns its view. A ticket holds a
  random unguessable id (`secrets.token_urlsafe(24)`), the operation, normalised parameters, the
  target (IP/port/unit, DNP3 address, simulator PID, Control Expert connection and project), SHA-256
  of every project file involved, the profile and online opt-in at plan time, the expected vendor
  dialogs, creation and expiry (10 min) and a state (`pending`, `committing`, `used`, `void`). It is
  single use. Secrets (the logic application password) stay on the ticket outside its view and never
  reach a view, the journal, an error or the confirmation text.
- **Commit.** `commit_ticket(ticket_id)` (classic tool, effect `PHYSICAL`; scripts can never call it)
  re-validates the ticket (not expired, not used or void, profile and online unchanged, file hashes
  unchanged, target unchanged), marks it `committing`, then asks the human **outside the dispatcher
  lock and outside the call limiter**. On acceptance it takes the lock, re-validates again (files can
  change while a dialog is open), marks the ticket used, mints a `CommitAuthority` and runs the
  operation with it; the authority is revoked when the operation returns. The result and the journal
  entries (plan, commit and the operation) carry the ticket id. Declined, cancelled, timed out,
  failed or impossible confirmation voids the ticket and raises `confirmation_declined`.
- **Confirmation: elicit, else dialog.** If the client declared `capabilities.elicitation` at
  `initialize`, the server sends `elicitation/create` (a form with one `confirm` boolean) with the
  ticket description, bounded by the ticket's remaining lifetime. A declined or failed elicitation is
  a refusal; it does not fall back. Otherwise the server shows its own Windows message box
  (`MessageBoxTimeoutW`, Yes/No, warning icon, system modal, topmost, set foreground, default No,
  closing as No at expiry) listing operation, target, project files with SHA-256 prefixes, parameters
  and expiry. Without an interactive window station (service, no desktop) it refuses. There is no
  console or command-line confirmation: a model with a shell could answer it.
- **Authority.** `CommitAuthority()` raises; only `core/tickets.py` mints one (after confirmation)
  and `verify_authority` accepts only minted, unrevoked authorities bound to the right ticket and
  operation. A test checks that no other module references the private minting names.
- **Legacy tools.** `plc_transfer`, `plc_command`, `write_tags`, `start_simulator` and
  `stop_simulator` keep their names and input schemas: each plans through its operation's `planner`
  (`plan_plc_transfer`, `plan_plc_command`, `plan_write_tags`, `plan_start_simulator`,
  `plan_stop_simulator`) and commits the ticket in the same call, so the same confirmation always
  applies. The RemoteConnect executors (`rc.online.download`, `write_config`, `comm_set`) have no
  classic tool; only `commit_ticket` reaches them.
- **Control Expert download binds a saved application.** A ticket hashes project files on disk, but
  `plc.transfer` with `pc_to_plc` downloads the application held in the PServer session. Planning a
  download therefore refuses unless the session has a saved `.stu` path, `IsModified()` is false and no
  failed script has left the session dirty. The ticket target records `unsaved_changes: false`, and
  commit re-checks it with the file hash, so an edit or save after planning voids the ticket.
- **Simulator.** `stop_simulator` stops only the `sim.exe` this server started (the `Popen` handle is
  kept); with none it returns an error instead of killing by image name.
- **Status.** `get_status` lists pending tickets (id, operation, target, expiry) without secrets.

Online operations also require the `full` profile and `SEMCP_ENABLE_ONLINE=1`.

## Code mode

Tools: `search_api(query, detail)`, `describe_api(names)`, `run_script(code, timeout_s)`,
`get_status`, `commit_ticket`.

- Stubs: generated `.pyi`-style text per namespace from the registry (signatures, docstrings, return
  models). Handle types get methods: "first parameter of handle type X becomes a method on X".
- Execution: a fresh child Python per run, launched as `--script-worker` (frozen exe re-entry in
  packaged builds). JSON-RPC over pipes to the host dispatcher, which marshals onto the STA thread.
  The worker never imports pywin32 or vendor code.
- No OS sandbox: code mode runs inside the user's agent harness (Claude Code, Codex and similar),
  which already governs what local processes may do, so the server adds no AppContainer, restricted
  token, Job Object limits or in-worker audit hooks. Scripts run in a plain child process so the
  timeout can kill it and a crashing script cannot take down the host's COM session. The safety
  boundary is the dispatcher and tickets: `Caller.SCRIPT` can never run `PHYSICAL` or `SIMULATOR`
  operations or commit a ticket.
- Limits: 120 s wall clock, 500 operations, per-run mutation budget, 20 000 characters returned
  (overflow to a run file).
- Run log: `<workspace>/.semcp/runs/<run_id>/{script.py, calls.jsonl, result.json}`. `run_script`
  returns the run id, `result`, stdout, and a compact call list itemising every mutation. At server
  start the newest `SEMCP_RUNS_KEEP` run directories (default 200; 0 keeps all) are kept and older
  ones are deleted; only directories named like a run id are touched.
- State: host-owned handles persist across runs; data persists via `ws.save_json` / `ws.load_json`.
- Failure: a script that fails mid-way marks the session dirty; nothing auto-saves. Unknown API
  names return the nearest matches.

### Phase 5 implementation notes

- Surface: `SEMCP_SURFACE=code|classic|both`, default `code` (`search_api`, `describe_api`,
  `run_script`, `get_status`, and `commit_ticket` when online is enabled). The v0.20 snapshots are
  checked with `SEMCP_SURFACE=classic`; `tests/snapshots/code_*.json` hold the code surface. The
  code surface registers the `api-overview` prompt and the `api://overview` resource; the classic
  workflow prompts stay with the classic surface.
- Stubs (`codemode/stubs.py`): one module per script namespace (`ce`, `rc`, `plc`, `modbus`, `sim`,
  `session`, `ws`); sub-namespaces render as classes. Return models are `TypedDict`s with optional
  keys in `api/models.py` (session status, project open, variables list, section read, build, RC
  configuration inventory and export, Modbus read); classic tools still declare `dict`.
  `docs/API.md` is generated by `tools/gen_api_doc.py` and checked by a drift test. Handle:
  `rc.project_at(path)` returns an `RcProject` whose methods are the `rc.project/config/logic/online`
  operations taking that read path first.
- `ws.save_json`, `ws.load_json`, `ws.list` are host operations with no classic tool (`script only`),
  storing `<workspace>/.semcp/data/<name>.json`; names are plain file names.
- Worker start: in development the base interpreter (`sys.base_prefix\python.exe`, not the venv's
  `python.exe`, which is a launcher that starts a second process that a kill would leave running)
  runs `-I -S -B -c <bootstrap>`: no site-packages, no Python environment variables, no bytecode
  writes. `subprocess.Popen` with pipes and `CREATE_NO_WINDOW`; the working directory and `TEMP` are
  the run's `scratch/` directory. `python -m schneider_plc_rtu_mcp --script-worker` and the frozen
  executable with `--script-worker` enter the same `codemode.worker.main`;
  `executor.frozen_worker_command()` is the PyInstaller hook. The worker imports only the standard
  library (a test inspects `sys.modules` in a live worker).
- Limits: the watchdog kills the worker at the deadline; a host call already in flight finishes and
  nothing further is dispatched. The operation limit stops every further call; a spent mutation
  budget refuses further mutating calls only. `run_script` holds the dispatcher's call limiter for
  the whole run, so classic calls never interleave with a script.

## RemoteConnect native bridge

- Separate x86 .NET Framework 4 process per operation (DTM state leaks; kill is the reliable reset).
- Protocol v2: request JSON on stdin; one JSON object per stdout line with `id` and one of
  `event|result|error`. `Console.Out` is redirected to stderr at start-up.
- Compiled once per host process into a private temp directory, held open without write/delete
  sharing. No prebuilt binary (vendor reference DLLs are not redistributed).
- Sources split: Program, Protocol, HeadlessUi, ConfigTransfer, Online, Comm, Diagnose.
- Dialog policy per request: list of expected dialogs (caption/text pattern -> answer); others are
  declined and reported. A thread-level CBT hook covers raw message boxes; a watchdog kills hangs.
- Online verbs (probe, write, read, download, comm set) are `PHYSICAL` / `ONLINE_READ` operations.

### Phase 3 implementation notes

- Sources (`products/remoteconnect/native/`): `Program.cs` (entry, assembly resolution, watchdog),
  `Protocol.cs` (request parsing, JSON lines via `JavaScriptSerializer`), `HeadlessUi.cs` (no-op
  `IEnvironmentGui` windows, dialog policy, thread-level `WH_CBT` hook), `ConfigTransfer.cs` (FDT
  frame session, create/export/import), `Online.cs`, `Comm.cs`, `Diagnose.cs` (offline reflection
  dumps behind the `diagnose` verb). Compiled together by `client.py`.
- Request: `{"v":2,"id","verb","args","dialogs","timeout_s","host":{"install","resolve_dirs"}}`.
  `host` carries the installation from `Settings`; the bridge reads no environment variables and
  refuses command-line arguments. The logic application password travels only in `args` on stdin.
- Dialogs: a vendor dialog is answered only when a rule matches caption and text (case-insensitive
  regex search) and offers the rule's answer; otherwise it is declined (Cancel/No/Abort, or OK
  when that is the only button), an event is emitted, and the request ends with an
  `unexpected_dialog` error at the next checkpoint (before any save and before any online
  transfer starts). The CBT hook covers raw `#32770` dialogs on the bridge's main thread only.
- Timeouts: the bridge's watchdog writes a `timeout` error and terminates itself at `timeout_s`; the
  host kills the job object (the whole process tree) at `timeout_s` plus a 15 s grace, and kills a
  child that lingers more than 30 s after its terminal line.
- Dispatcher lock: held for the whole operation, including while a bridge child runs. Releasing it
  is not safe: `rc.project.create` drives the bridge and the PServer session in one body, and the
  online write starts its own Logic Editor engine, which must not race a host PServer call. The
  host deadline bounds how long a hung child can hold the lock.
- Per-request context: an operation may declare one parameter annotated `RunContext`; the
  registry hides it from every schema and the dispatcher injects caller, run id, dialog rules,
  ticket and an event sink. Callers cannot supply it.
- Online operations are plans only (`rc.online.plan_download`, `plan_write_config`, `plan_comm_set`
  as `READ` raised to `full`; `rc.online.probe` as `ONLINE_READ`). Execution lives in the private
  `native/_online_exec.py` and requires a `CommitAuthority`, which only `commit_ticket` mints
  (Phase 4: the plans now return tickets and commit-only executors run them).
- Journal: under `SEMCP_WORKSPACE` when set, else `%LOCALAPPDATA%\schneider-plc-rtu-mcp\journal`.

## Dropped

`show_ui` and `open_animation_table` (GUI only) were removed in Phase 6. Live values come from Modbus
reads.

## Phase 6 implementation notes

- Names: package and repository `schneider-plc-rtu-mcp`, FastMCP display name `Schneider PLC/RTU`,
  MCP server key `schneider-plc-rtu` in the samples and bundles, frozen executable
  `schneider-plc-rtu-mcp.exe`. Version 1.1.0.
- Frozen worker: `packaging/server_launcher.py` is the PyInstaller entry script. It checks
  `sys.argv[1:2] == ["--script-worker"]` before importing anything except `sys` and runs
  `codemode.worker.main`, so `executor.frozen_worker_command()` (`[sys.executable, "--script-worker"]`)
  works in the onedir build. The builder collects every package submodule because
  `api.load_operations()` imports the operation modules by name.
- Packaging and samples use `SEMCP_` settings; the portable launcher replaces inherited
  `SEMCP_`/`CE_MCP_` profile, online, root and workspace settings with its confined values.
- Tests use a synthetic 25-sheet bulk-edit workbook written by `tools/make_bulk_edit_workbook.py`;
  no vendor or customer file is needed.

## Phases

0. Fresh repo from allowlist, licence, tool-surface snapshots of v0.20.0rc2.
1. Mechanical split into the layout above; `Settings`; app factory; `BrokerProfile`. Behaviour and
   tool snapshots unchanged.
2. Registry, dispatcher, effects, typed paths, journal; classic tools generated from the registry.
   Snapshot equality test against phase 0.
3. Native bridge v2, headless hardening, online verbs wired as tickets-only operations.
4. Tickets, elicitation, else the server's own confirmation dialog (no console confirm).
5. Code mode: stubs, search, child-process executor, run log; becomes the default surface.
6. Rename, packaging, README with search keywords, "not affiliated with Schneider Electric" notice,
   synthetic fixtures, final scrub, publish.
