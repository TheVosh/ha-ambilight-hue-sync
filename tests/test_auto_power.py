"""One-shot activation is opt-in and does not undo a manual off."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.ambilight_hue_sync.auto_power import AutoPower


async def test_optional_once_per_connected_session():
    states = {
        name: SimpleNamespace(state=state)
        for name, state in [
            ("light.off", "off"),
            ("light.on", "on"),
            ("light.unavailable", "unavailable"),
        ]
    }
    call = AsyncMock()
    hass = SimpleNamespace(
        states=states,
        services=SimpleNamespace(async_call=call),
        async_create_task=asyncio.create_task,
    )
    passive = AutoPower(hass, tuple(states), False)
    passive.start(True)
    await asyncio.sleep(0)
    call.assert_not_awaited()
    active = AutoPower(hass, tuple(states), True)
    active.start(False)
    await asyncio.sleep(0)
    call.assert_not_awaited()
    active.start(True)
    await asyncio.sleep(0)
    call.assert_awaited_once_with(
        "light", "turn_on", {"entity_id": "light.off", "brightness": 255}, blocking=True
    )
    active.start(True)
    await asyncio.sleep(0)
    assert call.await_count == 1
    await active.stop()
    active.start(True)
    await asyncio.sleep(0)
    assert call.await_count == 2
    await active.stop()
