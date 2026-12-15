"""Optional one-shot secondary-light activation at a real sync session start."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)


class AutoPower:
    """Never re-activate a manually switched-off lamp within a session."""

    def __init__(self, hass: Any, entities: tuple[str, ...], enabled: bool) -> None:
        self.hass = hass
        self.entities = entities
        self.enabled = enabled
        self.started = False
        self.task: asyncio.Task | None = None

    def start(self, connected: bool) -> None:
        if not self.enabled or self.started or not connected:
            return
        self.started = True
        off = tuple(
            e
            for e in self.entities
            if (s := self.hass.states.get(e)) is not None and s.state == "off"
        )
        if off:
            self.task = self.hass.async_create_task(self._turn_on(off))

    async def _turn_on(self, entities: tuple[str, ...]) -> None:
        for entity in entities:
            state = self.hass.states.get(entity)
            if state is None or state.state != "off":
                continue
            try:
                await self.hass.services.async_call(
                    "light", "turn_on", {"entity_id": entity, "brightness": 255}, blocking=True
                )
            except Exception:
                _LOGGER.debug("Optional secondary light could not be activated: %s", entity)

    async def stop(self) -> None:
        self.started = False
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
