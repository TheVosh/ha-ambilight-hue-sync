"""Experimental, opt-in local Govee mirror of one Ambilight RGB channel."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
from collections.abc import Callable
from typing import Any

from .auto_power import AutoPower
from .backends import EntertainmentOutputBackend
from .const import COLOR_SPACE_RGB
from .entertainment import ChannelColor

_LOGGER = logging.getLogger(__name__)
_LAN_PORT = 4003
_INTERVAL = 0.2
_BRIGHTNESS_HEARTBEAT = 5.0
_MIN_BRIGHTNESS_RETRY = 2.0
_PRIVATE_NETWORKS = tuple(
    ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _rgb8(value: int) -> int:
    return max(0, min(255, round(value / 257)))


def valid_host(host: str) -> bool:
    """Require a numeric RFC1918 address, with no DNS or public traffic."""
    try:
        addr = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        return False
    return any(addr in network for network in _PRIVATE_NETWORKS)


def _manual_change(current: Any, baseline: Any) -> bool:
    """Distinguish HA/UI/automation actions from ordinary device state updates."""
    if current is baseline:
        return False
    context = getattr(current, "context", None)
    if context is None:
        return False
    old_context = getattr(baseline, "context", None)
    return context.id != getattr(old_context, "id", None) and bool(
        context.user_id or context.parent_id
    )


class GoveeLanMirror(EntertainmentOutputBackend):
    """Preserve native Hue state and mirror RGB to a single already-on light."""

    def __init__(
        self,
        primary: EntertainmentOutputBackend,
        hass: Any,
        host: str,
        entity_id: str,
        channel: int,
        suppressed: Callable[[], bool] = lambda: False,
        *,
        blue_gain: float = 1.0,
        auto_power: bool = False,
    ) -> None:
        self.primary = primary
        self.hass = hass
        self.destination = (host, _LAN_PORT)
        self.entity_id = entity_id
        self.channel = channel
        self._auto_power = AutoPower(hass, (entity_id,), auto_power)
        self.suppressed = suppressed
        self._blue_gain = max(0.75, min(1.0, blue_gain))
        self._socket: socket.socket | None = None
        self._scheduled: asyncio.TimerHandle | None = None
        self._latest: tuple[int, int, int] | None = None
        self._last: tuple[int, int, int] | None = None
        self._restore: dict | None = None
        self._restorable_state: Any = None
        self._boosted = False
        self._before_brightness: int | None = None
        self._manual_override = False
        self._last_ha_state: Any = None
        self._boost_observed = False
        self._next_boost = 0.0
        self._brightness_heartbeat = 0.0
        self._next = 0.0

    @property
    def connected(self) -> bool:
        return self.primary.connected

    @property
    def available(self) -> bool:
        return self.primary.available

    @property
    def stats(self) -> dict[str, Any]:
        return getattr(self.primary, "stats", {"type": type(self.primary).__name__})

    async def async_start(self) -> None:
        await self.primary.async_start()
        self._auto_power.start(self.primary.connected)

    def send_frame(self, channels: list[ChannelColor], color_space: int) -> None:
        self.primary.send_frame(channels, color_space)
        if color_space != COLOR_SPACE_RGB:
            return
        color = next((value for value in channels if value.channel_id == self.channel), None)
        if color is None:
            return
        self._latest = (_rgb8(color.r), _rgb8(color.g), round(_rgb8(color.b) * self._blue_gain))
        if self._scheduled is None:
            loop = asyncio.get_running_loop()
            self._scheduled = loop.call_at(max(loop.time(), self._next), self._drain)

    def _drain(self) -> None:
        self._scheduled = None
        self._next = asyncio.get_running_loop().time() + _INTERVAL
        state = self.hass.states.get(self.entity_id)
        if state is None or state.state == "unavailable":
            return
        if state.state == "off":
            self._manual_override = True
            return
        if state.state != "on":
            return
        if self._manual_override:
            # An explicitly off lamp stays off. A later explicit on starts a new
            # snapshot; no stale restoration from before it was switched off.
            self._manual_override = False
            self._restore = None
            self._boosted = False
            self._boost_observed = False
            self._next_boost = 0.0
            self._brightness_heartbeat = 0.0
            self._last = None
        if not self.primary.connected or self.suppressed() or self._latest is None:
            return
        brightness = state.attributes.get("brightness")
        if not isinstance(brightness, int) or brightness <= 0:
            # A confirmed starting brightness is required for a reversible boost.
            return
        brightness_pct = max(1, min(100, round(brightness * 100 / 255)))
        fresh_state = state is not self._last_ha_state
        if self._restore is None:
            self._snapshot(state, brightness_pct)
        elif fresh_state and (
            _manual_change(state, self._last_ha_state)
            or self._boost_observed
            and brightness_pct < 100
            or (
                state.attributes.get("color_mode") == "color_temp"
                and self._last is not None
                and self._restore["colorTemInKelvin"] != state.attributes.get("color_temp_kelvin")
            )
        ):
            # A newly applied dim scene becomes the restore target. Don't mistake
            # repeated stale device reports for a scene change.
            self._snapshot(state, brightness_pct)
            self._boosted = False
            self._boost_observed = False
            self._last = None
        if self._boosted and brightness_pct == 100:
            self._boost_observed = True
        self._last_ha_state = state
        now = asyncio.get_running_loop().time()
        if (not self._boosted or now >= self._brightness_heartbeat) and now >= self._next_boost:
            self._next_boost = now + _MIN_BRIGHTNESS_RETRY
            if self._send("brightness", {"value": 100}):
                self._boosted = True
                self._brightness_heartbeat = now + _BRIGHTNESS_HEARTBEAT
                self._last = None
        if not self._boosted:
            return
        if self._latest != self._last and self._send("colorwc", self._color(self._latest)):
            self._last = self._latest

    def _snapshot(self, state: Any, brightness_pct: int) -> None:
        attrs = state.attributes
        rgb = attrs.get("rgb_color") or (255, 255, 255)
        kelvin = attrs.get("color_temp_kelvin") if attrs.get("color_mode") == "color_temp" else 0
        self._restore = self._color(rgb, kelvin or 0)
        self._restorable_state = state
        self._before_brightness = brightness_pct

    @staticmethod
    def _color(rgb: tuple[int, int, int], kelvin: int = 0) -> dict:
        return {"color": dict(zip(("r", "g", "b"), rgb, strict=True)), "colorTemInKelvin": kelvin}

    def _send(self, command: str, data: dict) -> bool:
        try:
            if self._socket is None:
                self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._socket.setblocking(False)
            msg = {"msg": {"cmd": command, "data": data}}
            self._socket.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.destination)
        except OSError:
            _LOGGER.debug("Optional Govee LAN output could not send a frame")
            return False
        return True

    async def async_stop(self) -> None:
        await self._auto_power.stop()
        if self._scheduled is not None:
            self._scheduled.cancel()
            self._scheduled = None
        state = self.hass.states.get(self.entity_id)
        if (
            self._boosted
            and self._restore
            and state is not None
            and state.state == "on"
            and not self._manual_override
            and not _manual_change(state, self._last_ha_state)
        ):
            self._send("colorwc", self._restore)
            if self._before_brightness is not None:
                self._send("brightness", {"value": self._before_brightness})
        self._last = None
        self._latest = None
        self._restore = None
        self._restorable_state = None
        self._boosted = False
        self._before_brightness = None
        self._manual_override = False
        self._last_ha_state = None
        self._boost_observed = False
        self._next_boost = 0.0
        self._brightness_heartbeat = 0.0
        self._next = 0.0
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        await self.primary.async_stop()

    async def async_close(self) -> None:
        await self._auto_power.stop()
        await self.primary.async_close()

    def handle_light_command(self, light_id: int, body: dict[str, Any]) -> None:
        self.primary.handle_light_command(light_id, body)
