"""Contract tests for the optional slow Tuya Local secondary output."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.ambilight_hue_sync import tuya_output as m
from custom_components.ambilight_hue_sync.entertainment import ChannelColor


@pytest.mark.asyncio
async def test_right_channel_native_untouched_latest_coalesced_and_static_restored(monkeypatch):
    monkeypatch.setattr(m, "_INTERVAL", 0.01)
    attrs = {"color_mode": "color_temp", "color_temp_kelvin": 3000, "brightness": 3}
    states = {"light.local": SimpleNamespace(state="on", attributes=attrs)}
    requests = []

    async def call(domain, action, data, **kw):
        assert (domain, action) == ("light", "turn_on")
        requests.append(data)
        states[data["entity_id"]].attributes = {
            "color_mode": "hs" if "hs_color" in data else "color_temp",
            **data,
        }

    hass = SimpleNamespace(
        states=states,
        services=SimpleNamespace(async_call=call),
        async_create_task=asyncio.create_task,
    )
    native = SimpleNamespace(
        connected=True, send_frame=MagicMock(), async_stop=AsyncMock(), async_close=AsyncMock()
    )
    mirror = m.TuyaLocalMirror(native, hass, ("light.local",), 3, lambda: False)
    first = [ChannelColor(1, 0, 0, 65535), ChannelColor(3, 65535, 0, 0)]
    latest = [ChannelColor(1, 0, 0, 65535), ChannelColor(3, 0, 65535, 0)]
    mirror.send_frame(first, 0)
    mirror.send_frame(latest, 0)
    await asyncio.sleep(0.03)
    assert native.send_frame.call_args_list[0].args == (first, 0)
    assert native.send_frame.call_args_list[1].args == (latest, 0)
    assert requests == [{"entity_id": "light.local", "hs_color": (120, 100), "brightness": 255}]
    await mirror.async_stop()
    assert requests[-1] == {"entity_id": "light.local", "color_temp_kelvin": 3000, "brightness": 3}


@pytest.mark.asyncio
async def test_no_motion_on_off_or_override_and_requires_native_stream():
    calls = AsyncMock()
    store = {"light.local": SimpleNamespace(state="off", attributes={})}
    hass = SimpleNamespace(
        states=store,
        services=SimpleNamespace(async_call=calls),
        async_create_task=asyncio.create_task,
    )
    native = SimpleNamespace(
        connected=False, send_frame=MagicMock(), async_stop=AsyncMock(), async_close=AsyncMock()
    )
    mirror = m.TuyaLocalMirror(native, hass, ("light.local",), 3, lambda: False)
    f = [ChannelColor(3, 65535, 0, 0)]
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.01)
    native.connected = True
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.01)
    await mirror.async_stop()
    calls.assert_not_awaited()


def test_only_registered_tuya_local_lights_allowed(monkeypatch):
    entries = {
        "light.valid": SimpleNamespace(platform="tuya_local"),
        "light.cloud": SimpleNamespace(platform="tuya"),
    }
    monkeypatch.setattr(m.er, "async_get", lambda _h: SimpleNamespace(async_get=entries.get))
    assert m.local_tuya_lights(None, "light.valid, light.valid") == ("light.valid",)
    assert not m.local_tuya_lights(None, "light.valid, light.cloud")


@pytest.mark.asyncio
async def test_tuya_new_on_scene_recovers_sync_and_restores_latest_scene(monkeypatch):
    monkeypatch.setattr(m, "_INTERVAL", 0.005)
    store = {
        "light.local": SimpleNamespace(
            state="on",
            attributes={"color_mode": "color_temp", "color_temp_kelvin": 3000, "brightness": 3},
        )
    }
    requests = []

    async def call(_domain, _action, data, **_kw):
        requests.append(data)
        store[data["entity_id"]].attributes = {
            "color_mode": "hs" if "hs_color" in data else "color_temp",
            **data,
        }

    hass = SimpleNamespace(
        states=store,
        services=SimpleNamespace(async_call=call),
        async_create_task=asyncio.create_task,
    )
    native = SimpleNamespace(
        connected=True, send_frame=MagicMock(), async_stop=AsyncMock(), async_close=AsyncMock()
    )
    mirror = m.TuyaLocalMirror(native, hass, ("light.local",), 3, lambda: False)
    f = [ChannelColor(3, 65535, 0, 0)]
    g = [ChannelColor(3, 0, 65535, 0)]
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.02)
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.02)
    assert len(requests) == 1
    store["light.local"].state = "unavailable"
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.02)
    store["light.local"].state = "on"
    store["light.local"].attributes = {
        "color_mode": "color_temp",
        "color_temp_kelvin": 2400,
        "brightness": 75,
    }
    mirror.send_frame(g, 0)
    await asyncio.sleep(0.02)
    assert requests[-1]["brightness"] == 255 and requests[-1]["hs_color"] == (120, 100)
    await mirror.async_stop()
    assert requests[-1] == {"entity_id": "light.local", "color_temp_kelvin": 2400, "brightness": 75}


@pytest.mark.asyncio
async def test_tuya_stale_report_is_not_promoted_and_explicit_off_is_not_reversed(monkeypatch):
    monkeypatch.setattr(m, "_INTERVAL", 0.001)
    monkeypatch.setattr(m, "_RETRY_INTERVAL", 0.002)
    static = {"color_mode": "color_temp", "color_temp_kelvin": 3000, "brightness": 3}
    state = SimpleNamespace(state="on", attributes=static)
    service = AsyncMock()
    hass = SimpleNamespace(
        states={"light.local": state},
        services=SimpleNamespace(async_call=service),
        async_create_task=asyncio.create_task,
    )
    native = SimpleNamespace(connected=True, send_frame=MagicMock(), async_stop=AsyncMock())
    mirror = m.TuyaLocalMirror(native, hass, ("light.local",), 3, lambda: False)
    f = [ChannelColor(3, 65535, 0, 0)]
    for _ in range(6):
        mirror.send_frame(f, 0)
        await asyncio.sleep(0.008)
    assert service.await_count == 3  # First send and two bounded retries.
    state.state = "off"
    mirror.send_frame(f, 0)
    await asyncio.sleep(0.01)
    await mirror.async_stop()
    assert service.await_count == 3
