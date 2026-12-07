# Contributor and agent instructions

These rules apply to people and AI agents changing this repository.

## Writing

- Use British English. Do not use em dashes in prose you write.
- Keep generated files generated: run `tools/gen_api_doc.py` and `tools/gen_operations_doc.py`
  after changing an operation, and update `tests/snapshots/` deliberately when the classic tool
  surface changes.

## Equipment and vendor software

- Never contact physical equipment from tests or agent sessions: no connecting, downloading,
  starting, stopping or writing values on a PLC, RTU or HMI. Online behaviour is tested with fakes.
- Unit tests must not start vendor software. Mark anything that needs a licensed Control Expert or
  RemoteConnect installation clearly, run it only offline, and report it separately from mocked
  tests and manual checks.
- Use disposable copies for any vendor runtime check. Never modify an original project, and keep
  integration artefacts in the ignored `.tools/` directory.
- Do not commit vendor files (DLLs, catalogues, schemas, XPDF contexts) or real project data
  (`.PRJ`, `.STU`, `.STA`, `.APX`, bulk-edit workbooks, parameter CSVs). Test fixtures must be
  synthetic; `tools/make_bulk_edit_workbook.py` shows the approach. Use documentation addresses
  (RFC 5737, for example `192.0.2.10`) in examples.

## Design rules

- Every operation is declared once in `api/` with an effect; all calls go through the dispatcher.
- Scripts may plan physical and simulator operations but never run or commit them. Do not add a
  path that bypasses tickets and the user's confirmation.
- The server is headless: no GUI automation and no operations that show the vendor window.
- Code mode deliberately has no operating system sandbox; do not add one. The agent harness governs
  local processes and the dispatcher is the safety boundary.
- Prefer native section exports over recovered proprietary database text. A clean logic build alone
  does not prove RemoteConnect object and configuration synchronisation.
