"""Control Expert PLC simulator process."""

from __future__ import annotations

import os
from typing import Any

from .errors import CEError


class SimulatorMixin:
    """Start and stop the PLC simulator.

    Only a simulator this session started is ever stopped: the ``Popen``
    handle is kept and stop terminates that process. A sim.exe started any
    other way is never killed (no ``taskkill /IM``).
    """

    _sim_process: Any = None

    SIM_EXE = (
        r"C:\Program Files (x86)\Schneider Electric\Control Expert 14.0"
        r"\PLC_Simulator\sim.exe"
    )

    def start_simulator(self, enforce_security: bool) -> dict:
        return self._run(self._do_start_simulator, enforce_security)

    def _do_start_simulator(self, enforce_security: bool) -> dict:
        import subprocess
        import time

        import winreg

        result: dict[str, Any] = {}
        if not enforce_security:
            # 'Use default application (enforce security)' panel option; when
            # set with no password-protected default app, sim.exe blocks on a
            # warning dialog at startup. StaLoad=0 disables it (local test use).
            try:
                key = winreg.CreateKey(
                    winreg.HKEY_CURRENT_USER,
                    r"SOFTWARE\Schneider Electric\PLC-Simulator\ProductVersion0\Settings",
                )
                winreg.SetValueEx(key, "StaLoad", 0, winreg.REG_DWORD, 0)
                winreg.CloseKey(key)
                result["enforce_security"] = False
            except OSError as exc:
                result["registry_warning"] = str(exc)

        own = self.simulator_pid()
        if own is not None:
            result.update(simulator="already running", pid=own, started_by_server=True)
            return result
        if self._sim_running():
            result.update(simulator="already running", started_by_server=False,
                          note="This sim.exe was not started by this server, so stop_simulator will not stop it")
            return result
        exe = self.SIM_EXE
        if not os.path.isfile(exe):
            raise CEError(f"Simulator not found at {exe}")
        process = subprocess.Popen([exe])
        self._sim_process = process
        for _ in range(30):
            time.sleep(1)
            if process.poll() is not None:
                self._sim_process = None
                raise CEError(f"sim.exe exited during start-up (code {process.returncode})")
            if self._sim_running():
                result.update(simulator="started", pid=process.pid, started_by_server=True)
                return result
        raise CEError("sim.exe did not come up within 30 s")

    def simulator_pid(self) -> int | None:
        """The PID of the sim.exe this session started, if it is still running."""
        process = self._sim_process
        if process is None:
            return None
        if process.poll() is not None:
            self._sim_process = None
            return None
        return process.pid

    @staticmethod
    def _sim_running() -> bool:
        import subprocess

        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq sim.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
        ).stdout
        return "sim.exe" in out.lower()

    def stop_simulator(self) -> dict:
        return self._run(self._do_stop_simulator)

    def _do_stop_simulator(self) -> dict:
        import subprocess

        process = self._sim_process
        if process is None or process.poll() is not None:
            self._sim_process = None
            raise CEError("This server has not started a running simulator, so it will not stop one. "
                          "Stop sim.exe yourself if it was started another way.")
        pid = process.pid
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            raise CEError(f"sim.exe (PID {pid}) did not exit within 15 s") from None
        self._sim_process = None
        return {"simulator": "stopped", "pid": pid}
