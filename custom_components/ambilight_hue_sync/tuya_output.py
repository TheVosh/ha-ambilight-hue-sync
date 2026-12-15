"""Optional, rate-limited right-side output for registered Tuya Local lights."""

from __future__ import annotations

import asyncio
import colorsys
from collections.abc import Callable
from typing import Any

from homeassistant.helpers import entity_registry as er

from .auto_power import AutoPower
from .backends import EntertainmentOutputBackend
from .const import COLOR_SPACE_RGB
from .entertainment import ChannelColor

_INTERVAL = 0.75
_RETRY_INTERVAL = 2.0
_MAX_UNCONFIRMED_RETRIES = 2
_SCENE_KEYS = ("brightness", "color_temp_kelvin", "hs_color", "rgb_color")


def local_tuya_lights(hass, configured: str) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(x.strip() for x in configured.split(",") if x.strip()))
    if not names or len(names) > 3:
        return ()
    registry = er.async_get(hass)
    for name in names:
        entity = registry.async_get(name)
        if entity is None or entity.platform != "tuya_local" or not name.startswith("light."):
            return ()
    return names


class TuyaLocalMirror(EntertainmentOutputBackend):
    """Keep Hue first; coalesce frames while allowing only one local batch in flight."""

    def __init__(
        self,
        primary,
        hass,
        lights: tuple[str, ...],
        channel: int,
        suppressed: Callable[[], bool],
        *,
        auto_power: bool = False,
    ) -> None:
        self.primary = primary
        self.hass = hass
        self.lights = lights
        self.channel = channel
        self._auto_power = AutoPower(hass, lights, auto_power)
        self.suppressed = suppressed
        self._previous: dict[str, dict[str, Any]] = {}
        self._last: dict[str, tuple[float, float]] = {}
        self._confirmed: set[str] = set()
        self._previous_color: dict[str, tuple[float, float]] = {}
        self._retries: dict[str, int] = {}
        self._last_send: dict[str, float] = {}
        self._latest: tuple[float, float] | None = None
        self._task: asyncio.Task | None = None
        self._accepting = True
        self._next = 0.0

    @property
    def connected(self) -> bool:
        return self.primary.connected

    @property
    def available(self) -> bool:
        return self.primary.available

    @property
    def stats(self) -> dict[str, Any]:
        return self.primary.stats

    async def async_start(self) -> None:
        await self.primary.async_start()
        self._auto_power.start(self.primary.connected)
        self._accepting = True

    def send_frame(self, channels: list[ChannelColor], color_space: int) -> None:
        self.primary.send_frame(channels, color_space)
        if not self._accepting or self.suppressed() or color_space != COLOR_SPACE_RGB:
            return
        color = next((value for value in channels if value.channel_id == self.channel), None)
        if color is None or max(color.r, color.g, color.b) == 0:
            return  # Never turn off for a black TV frame.
        hue, sat, _ = colorsys.rgb_to_hsv(color.r / 65535, color.g / 65535, color.b / 65535)
        self._latest = (round(hue * 360, 1) % 360, round(sat * 100, 1))
        if self._task is None:
            self._task = self.hass.async_create_task(self._drain())

    async def _drain(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self._accepting and self._latest is not None:
                await asyncio.sleep(max(0, self._next - loop.time()))
                color, self._latest = self._latest, None
                if not self._accepting or self.suppressed() or not self.primary.connected:
                    continue
                self._next = loop.time() + _INTERVAL
                if color is not None:
                    await asyncio.gather(*(self._set(entity, color) for entity in self.lights))
        finally:
            self._task = None

    def _drop(self, entity: str) -> None:
        self._confirmed.discard(entity)
        for record in (
            self._previous,
            self._last,
            self._previous_color,
            self._retries,
            self._last_send,
        ):
            record.pop(entity, None)

    def _is_ours(self, entity: str, attributes: dict[str, Any]) -> bool:
        if (attributes.get("brightness") or 0) < 253:
            return False
        return any(
            value is not None and _matches(attributes, value)
            for value in (self._last.get(entity), self._previous_color.get(entity))
        )

    async def _set(self, entity: str, color: tuple[float, float]) -> None:
        state = self.hass.states.get(entity)
        if state is None or state.state == "unavailable":
            return
        if state.state == "off":
            self._drop(entity)
            return
        if state.state != "on":
            return
        static = _snapshot(state.attributes)
        bright = static.get("brightness")
        if len(static) < 2 or not isinstance(bright, int) or bright <= 0:
            return
        prior = self._last.get(entity)
        now = asyncio.get_running_loop().time()
        original = self._previous.get(entity)
        if prior is None:
            self._previous[entity] = static
        elif self._is_ours(entity, state.attributes):
            self._confirmed.add(entity)
            self._retries.pop(entity, None)
            if prior == color:
                return
        elif entity in self._confirmed:
            # An on-scene applied during sync becomes the new restoration target.
            # Continue dynamic output instead of permanently disabling this head.
            self._drop(entity)
            self._previous[entity] = static
            prior = None
        else:
            # The first command may not be reflected yet. Never treat an older
            # status as a new restore target or send unlimited repeats.
            if static != original:
                self._previous[entity] = static
                self._retries.pop(entity, None)
            retries = self._retries.get(entity, 0)
            if (
                retries >= _MAX_UNCONFIRMED_RETRIES
                or now - self._last_send.get(entity, 0.0) < _RETRY_INTERVAL
            ):
                return
            self._retries[entity] = retries + 1
        self._last_send[entity] = now
        try:
            await self.hass.services.async_call(
                "light",
                "turn_on",
                {"entity_id": entity, "hs_color": color, "brightness": 255},
                blocking=True,
            )
        except Exception:
            pass  # The next eligible batch can retry without blocking native Hue.
        else:
            if prior is not None:
                self._previous_color[entity] = prior
            self._last[entity] = color

    async def async_stop(self) -> None:
        await self._auto_power.stop()
        self._accepting = False
        self._latest = None
        # Release native Hue immediately while the isolated local writes drain.
        try:
            await self.primary.async_stop()
        finally:
            task = self._task
            if task is not None:
                await task
            for entity, original in self._previous.items():
                state = self.hass.states.get(entity)
                if (
                    state is not None
                    and state.state == "on"
                    and self._is_ours(entity, state.attributes)
                ):
                    try:
                        await self.hass.services.async_call(
                            "light", "turn_on", {"entity_id": entity, **original}, blocking=True
                        )
                    except Exception:
                        pass
            self._previous.clear()
            self._last.clear()
            self._previous_color.clear()
            self._confirmed.clear()
            self._retries.clear()
            self._last_send.clear()
            self._next = 0.0

    async def async_close(self) -> None:
        await self._auto_power.stop()
        try:
            if self._task is not None or self._previous:
                await self.async_stop()
        finally:
            await self.primary.async_close()


def _snapshot(attrs: dict[str, Any]) -> dict[str, Any]:
    controls = {"color_temp": "color_temp_kelvin", "hs": "hs_color", "rgb": "rgb_color"}
    return {
        key: attrs[key]
        for key in _SCENE_KEYS
        if key in {"brightness", controls.get(str(attrs.get("color_mode", "")))}
        and attrs.get(key) is not None
    }


def _matches(attrs: dict[str, Any], color: tuple[float, float]) -> bool:
    current = attrs.get("hs_color")
    if attrs.get("color_mode") not in {"hs", "rgb"} or current is None:
        return False
    hue, sat = current
    return abs(sat - color[1]) <= 3 and (
        color[1] < 3 or abs((hue - color[0] + 180) % 360 - 180) <= 3
    )
