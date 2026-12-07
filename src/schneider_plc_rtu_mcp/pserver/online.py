"""PLC and simulator connection, transfer and run state."""

from __future__ import annotations

from typing import Any

from . import constants as C
from .errors import CEError


class OnlineMixin:
    """Online operations against a PLC or the simulator."""

    def plc_setup_connection(self, target: str, address: str | None, driver: str | None) -> dict:
        return self._run(self._do_plc_setup, target, address, driver)

    def _do_plc_setup(self, target: str, address: str | None, driver: str | None) -> dict:
        app = self._ensure_app()
        proj = self._project(write=True)
        is_sim = target.lower() == "simulator"
        proj_ole = proj._oleobj_

        def put(setter: str, value: str) -> None:
            # The TLB defines Set* as propget-style members taking
            # (value, project) — invoke them like methods, not property-puts.
            try:
                self._get_prop(app, setter, value, proj_ole)
            except Exception:
                self._get_prop(app, setter, value)

        if address:
            put("SetSimulatorConnectionAddress" if is_sim else "SetPlcConnectionAddress", address)
        if driver:
            put("SetSimulatorConnectionDriver" if is_sim else "SetPlcConnectionDriver", driver)
        return {"target": target, "address": address, "driver": driver}

    def plc_connect(self, target: str, mode: str) -> dict:
        return self._run(self._do_plc_connect, target, mode)

    def _do_plc_connect(self, target: str, mode: str) -> dict:
        app = self._ensure_app()
        proj = self._project(write=True)
        mode_code = C.CONNECTION_MODE.get(mode, 1)
        target_code = C.TARGET_SIMULATOR if target.lower() == "simulator" else C.TARGET_PLC
        try:
            self._get_prop(app, "SetSelectTarget", target_code, proj._oleobj_)
        except Exception:
            pass
        app.TargetConnectionOpen(target_code, "", mode_code, proj)
        return self._do_plc_state()

    def plc_disconnect(self) -> dict:
        return self._run(self._do_plc_disconnect)

    def _do_plc_disconnect(self) -> dict:
        app = self._ensure_app()
        proj = self._project(write=False)
        app.TargetConnectionClose(proj)
        return {"connected": False}

    def plc_state(self) -> dict:
        return self._run(self._do_plc_state)

    def _do_plc_state(self) -> dict:
        app = self._ensure_app()
        out: dict[str, Any] = {}
        for key, getter in (
            ("connected", lambda: bool(int(app.IsTargetConnected))),
            ("connection_state", lambda: C.CONNECTION_STATES.get(int(app.TargetConnectionState))),
            ("plc_state", lambda: C.PLC_STATES.get(int(app.TargetState))),
            ("pc_equals_plc", lambda: bool(int(app.IsTargetConnectedEqual))),
        ):
            try:
                out[key] = getter()
            except Exception:
                pass
        return out

    def plc_transfer(self, direction: str) -> dict:
        return self._run(self._do_plc_transfer, direction)

    def _do_plc_transfer(self, direction: str) -> dict:
        app = self._ensure_app()
        if direction == "pc_to_plc":
            proj = self._project(write=True)
            proj.TransferAllPCtoPLC()
        elif direction == "plc_to_pc":
            app.TransferAllPLCToPC()
        else:
            raise CEError("direction must be 'pc_to_plc' or 'plc_to_pc'")
        return {"transferred": direction, **self._do_plc_state()}

    def plc_command(self, command: str) -> dict:
        return self._run(self._do_plc_command, command)

    def _do_plc_command(self, command: str) -> dict:
        code = C.PLC_COMMANDS.get(command.lower())
        if code is None:
            raise CEError(f"Unknown PLC command '{command}'. Use one of {sorted(C.PLC_COMMANDS)}.")
        app = self._ensure_app()
        proj = self._project(write=True)
        app.TargetSendCommand(code, proj)
        # The PLC state lags the command by a beat; re-read until it settles.
        import time

        target = {"run": "run", "stop": "stop", "init": "stop"}.get(command.lower())
        state = self._do_plc_state()
        for _ in range(10):
            if state.get("plc_state") == target:
                break
            time.sleep(0.3)
            state = self._do_plc_state()
        return {"command": command, **state}
