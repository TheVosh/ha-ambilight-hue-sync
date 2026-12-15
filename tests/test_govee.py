"""Contract tests for the optional Govee LAN mirror and session isolation."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from custom_components.ambilight_hue_sync.entertainment import ChannelColor
from custom_components.ambilight_hue_sync.govee import GoveeLanMirror, valid_host


def test_private_numeric_host():
    assert valid_host("192.168.10.31")
    assert valid_host("172.16.0.31")
    for value in ("127.0.0.1", "8.8.8.8", "192.168.0.1@example.com", "localhost"):
        assert not valid_host(value)


def make_mirror(is_on=True, blue_gain=1.0):
    state = SimpleNamespace(
        state="on" if is_on else "off",
        attributes={"color_mode": "color_temp", "color_temp_kelvin": 3000, "brightness": 178},
    )
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _: state))
    primary = SimpleNamespace(
        send_frame=MagicMock(),
        connected=True,
        available=True,
        async_start=AsyncMock(),
        async_stop=AsyncMock(),
        async_close=AsyncMock(),
    )
    return (
        GoveeLanMirror(primary, hass, "192.168.10.31", "light.test", 1, blue_gain=blue_gain),
        primary,
        hass,
    )


async def test_mirror_latest_frame_boost_and_restore_without_power_command(monkeypatch):
    back, primary, _ = make_mirror()
    sent = []
    sender = MagicMock()

    def send(payload, destination):
        sent.append((json.loads(payload)["msg"], destination))

    sender.sendto.side_effect = send
    from custom_components.ambilight_hue_sync import govee

    monkeypatch.setattr(govee.socket, "socket", lambda *_: sender)
    await back.async_start()
    back.send_frame([ChannelColor(1, 123, 123, 123)], 0)
    back.send_frame([ChannelColor(1, 65535, 32768, 0)], 0)
    assert primary.send_frame.call_count == 2
    await asyncio.sleep(0.01)
    assert sent == [
        ({"cmd": "brightness", "data": {"value": 100}}, ("192.168.10.31", 4003)),
        (
            {
                "cmd": "colorwc",
                "data": {
                    "color": {"r": 255, "g": 128, "b": 0},
                    "colorTemInKelvin": 0,
                },
            },
            ("192.168.10.31", 4003),
        ),
    ]
    back.send_frame([ChannelColor(1, 0, 0, 65535)], 0)
    await asyncio.sleep(0.01)
    assert len(sent) == 2
    await back.async_stop()
    await asyncio.sleep(0.21)
    assert len(sent) == 4
    assert sent[-2][0]["data"]["colorTemInKelvin"] == 3000
    assert sent[-1][0] == {"cmd": "brightness", "data": {"value": 70}}
    assert primary.async_stop.await_count == 1
    await back.async_close()


async def test_requires_native_hue_and_never_switches_on_off_light(monkeypatch):
    back, primary, hass = make_mirror(is_on=False)
    sent = MagicMock(return_value=False)
    monkeypatch.setattr(back, "_send", sent)
    back.send_frame([ChannelColor(1, 65535, 0, 0)], 0)
    await asyncio.sleep(0.01)
    assert not sent.called
    hass.states.get("light.test").state = "on"
    primary.connected = False
    back.send_frame([ChannelColor(1, 65535, 0, 0)], 0)
    await asyncio.sleep(0.21)
    assert not sent.called
    primary.connected = True
    back.send_frame([ChannelColor(1, 65535, 0, 0)], 0)
    await asyncio.sleep(0.21)
    assert sent.call_count == 1
    assert back.connected
    assert primary.send_frame.call_count == 3
    await back.async_stop()
    assert sent.call_count == 1


async def test_observed_manual_edit_not_overwritten(monkeypatch):
    back, primary, hass = make_mirror()
    sent = MagicMock(return_value=True)
    monkeypatch.setattr(back, "_send", sent)
    back.send_frame([ChannelColor(1, 65535, 0, 0)], 0)
    await asyncio.sleep(0.01)
    assert sent.call_count == 2
    hass.states.get = lambda _: SimpleNamespace(
        state="on",
        attributes={"rgb_color": (0, 0, 255), "brightness": 178},
        context=SimpleNamespace(id="new", user_id="manual", parent_id=None),
    )
    await back.async_stop()
    assert sent.call_count == 2
    assert primary.send_frame.call_count == 1


async def test_scene_change_is_held_at_100_then_restored(monkeypatch):
    from custom_components.ambilight_hue_sync import govee

    monkeypatch.setattr(govee, "_INTERVAL", 0.01)
    back, _, hass = make_mirror()
    sent = MagicMock(return_value=True)
    monkeypatch.setattr(back, "_send", sent)
    frame = [ChannelColor(1, 65535, 0, 0)]
    back.send_frame(frame, 0)
    await asyncio.sleep(0.02)
    assert sent.call_count == 2
    hass.states.get = lambda _: SimpleNamespace(state="on", attributes={"brightness": 255})
    back.send_frame(frame, 0)
    await asyncio.sleep(0.02)
    back._next_boost = 0
    latest_scene = SimpleNamespace(
        state="on",
        attributes={"color_mode": "color_temp", "color_temp_kelvin": 2730, "brightness": 128},
    )
    hass.states.get = lambda _: latest_scene
    back.send_frame(frame, 0)
    await asyncio.sleep(0.02)
    back.send_frame(frame, 0)
    await asyncio.sleep(0.02)
    assert sent.call_count == 4
    await back.async_stop()
    assert sent.call_args_list[-2].args == (
        "colorwc",
        {"color": {"r": 255, "g": 255, "b": 255}, "colorTemInKelvin": 2730},
    )
    assert sent.call_args_list[-1].args == ("brightness", {"value": 50})


async def test_blue_gain_only_changes_govee_stream_and_not_hue_or_restore(monkeypatch):
    mirror, primary, _ = make_mirror(blue_gain=0.9)
    original = [ChannelColor(1, 25700, 32896, 65535)]
    sent = []
    monkeypatch.setattr(mirror, "_send", lambda cmd, data: sent.append((cmd, data)) or True)
    mirror.send_frame(original, 0)
    await asyncio.sleep(0.01)
    primary.send_frame.assert_called_once_with(original, 0)
    assert sent[-1][1]["color"] == {"r": 100, "g": 128, "b": 230}
    await mirror.async_stop()
    assert sent[-2][1]["colorTemInKelvin"] == 3000
    assert sent[-1] == ("brightness", {"value": 70})


async def test_govee_heartbeat_reasserts_without_cloud_feedback_but_never_turns_on(monkeypatch):
    from custom_components.ambilight_hue_sync import govee

    monkeypatch.setattr(govee, "_BRIGHTNESS_HEARTBEAT", 0.02)
    monkeypatch.setattr(govee, "_MIN_BRIGHTNESS_RETRY", 0.01)
    back, _, hass = make_mirror()
    sent = MagicMock(return_value=True)
    monkeypatch.setattr(back, "_send", sent)
    back._latest = (100, 110, 120)
    back._drain()
    back._drain()
    assert sent.call_count == 2  # Stale spring reports do not cause per-frame retries.
    await asyncio.sleep(0.03)
    back._drain()
    assert sent.call_args_list[-2].args == ("brightness", {"value": 100})
    assert sent.call_count == 4
    hass.states.get = lambda _: SimpleNamespace(state="off", attributes={})
    await asyncio.sleep(0.03)
    back._drain()
    await back.async_stop()
    assert sent.call_count == 4
