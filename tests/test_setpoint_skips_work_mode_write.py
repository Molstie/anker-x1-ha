"""kw44: a setpoint write rewrites 10064 only when the unit is not in VPP (3).

The work mode survives a reboot (likely flash); the setpoint 10071 is RAM only
(Anker, ha-anker-solix-official #91). A load-following caller writes the
setpoint every few seconds, so 10064 must not be rewritten each time.

coordinator.py imports homeassistant, which is not installed here. The method
is lifted out of the source with ``ast`` and run against a fake client, so the
real code path is exercised, not a copy of it.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "custom_components" / "anker_x1"


def _load_method():
    tree = ast.parse((PKG / "coordinator.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_set_battery_power":
            mod = ast.Module(body=[node], type_ignores=[])
            ast.fix_missing_locations(mod)
            ns: dict = {
                "MAX_CHARGE_W": 5000,
                "MAX_DISCHARGE_W": 5000,
                "WORK_MODE_VPP": 3,
                "le_words": lambda w: [w & 0xFFFF, (w >> 16) & 0xFFFF],
            }
            exec(compile(mod, "coordinator.py", "exec"), ns)
            return ns["async_set_battery_power"]
    raise AssertionError("async_set_battery_power not found")


class _Resp:
    def __init__(self, registers=None, error=False):
        self.registers = registers or []
        self._error = error

    def isError(self):
        return self._error


class _Client:
    def __init__(self, mode: int | None):
        self.mode = mode
        self.writes: list[tuple[str, int, object]] = []

    async def read_holding_registers(self, addr, count=1, **_):
        if self.mode is None:
            return _Resp(error=True)
        assert addr == 10064 and count == 1
        return _Resp([self.mode])

    async def write_register(self, addr, value, **_):
        self.writes.append(("write_register", addr, value))
        return _Resp()

    async def write_registers(self, addr, values, **_):
        self.writes.append(("write_registers", addr, values))
        return _Resp()


class _Coord:
    def __init__(self, mode):
        self._client = _Client(mode)
        self._lock = asyncio.Lock()
        self._unit_kwargs: dict = {}
        self.refreshed = 0

    async def _ensure_connected(self):
        return None

    async def _guarded(self, call, *args, **kwargs):
        return await call(*args, **kwargs)

    async def async_request_refresh(self):
        self.refreshed += 1


METHOD = _load_method()


def _run(mode, watts):
    async def go():
        c = _Coord(mode)  # the Lock must be created inside the loop (py3.9)
        await METHOD(c, watts)
        return c
    return asyncio.run(go())


def test_already_vpp_writes_only_the_setpoint():
    c = _run(3, -1200)
    assert [w[1] for w in c._client.writes] == [10071]
    assert c._client.writes[0][2] == [(-1200) & 0xFFFF, ((-1200) >> 16) & 0xFFFF]
    assert c.refreshed == 1


def test_other_mode_writes_vpp_first():
    for mode in (0, 2, 16, 20):
        c = _run(mode, -500)
        assert [w[1] for w in c._client.writes] == [10064, 10071]
        assert c._client.writes[0][2] == 3


def test_failed_read_still_writes_vpp():
    c = _run(None, 0)
    assert [w[1] for w in c._client.writes] == [10064, 10071]


def test_clamped_to_5000():
    c = _run(3, -6000)
    assert c._client.writes[0][2] == [(-5000) & 0xFFFF, ((-5000) >> 16) & 0xFFFF]
    c = _run(3, 6600)
    assert c._client.writes[0][2] == [5000, 0]
