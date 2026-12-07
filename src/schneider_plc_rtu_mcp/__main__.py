"""``python -m schneider_plc_rtu_mcp``: the MCP server, or ``--script-worker`` for code mode.

The worker flag is checked before anything else is imported, so a worker
never loads the server, pywin32 or vendor code.
"""

import sys

if sys.argv[1:2] == ["--script-worker"]:
    from .codemode.worker import main as worker_main

    worker_main()
else:
    from .mcp.app import main

    main()
