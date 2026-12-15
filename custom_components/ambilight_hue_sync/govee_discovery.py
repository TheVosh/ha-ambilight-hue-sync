"""Bounded read-only discovery and validation via the public Govee LAN API."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass
from typing import Any

from homeassistant import loader
from homeassistant.helpers import entity_registry as er

from .govee import valid_host

_MCAST = "239.255.255.250"
_SCAN_PORT = 4001
_REPLY_PORT = 4002
_CONTROL_PORT = 4003
_CAP = 32
_TIMEOUT = 2.5
_ID = re.compile(r"(?:[\da-fA-F]{2}:){7}[\da-fA-F]{2}")
_SKU = re.compile(r"[A-Z0-9]{4,16}")
_LOCAL_DOMAIN = "govee_light_local"
_COMMUNITY_DOMAIN = "govee"
_COMMUNITY_UPSTREAM = "https://github.com/lasswellt/govee-homeassistant"
_COMMUNITY_TESTED_VERSIONS = {"2026.8.6"}


class GoveeDiscoveryError(Exception):
    """Report a safe translated connection failure."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass(frozen=True)
class LanLight:
    host: str
    sku: str
    device_id: str
    entity_id: str | None = None

    @property
    def label(self) -> str:
        return f"{self.sku} · {self.host} · …{self.device_id[-5:]}"


def _packet(command: str, data: dict | None = None) -> bytes:
    return json.dumps({"msg": {"cmd": command, "data": data or {}}}).encode()


def _message(raw: bytes, command: str) -> dict | None:
    try:
        msg = json.loads(raw)["msg"]
        data = msg["data"]
        if msg["cmd"] == command and isinstance(data, dict):
            return data
    except (ValueError, KeyError, TypeError):
        pass
    return None


def _scan_result(raw: bytes, sender: str) -> LanLight | None:
    data = _message(raw, "scan")
    if data is None or not valid_host(sender) or data.get("ip") != sender:
        return None
    sku, device = data.get("sku"), data.get("device")
    if not isinstance(sku, str) or not _SKU.fullmatch(sku):
        return None
    if not isinstance(device, str) or not _ID.fullmatch(device):
        return None
    return LanLight(sender, sku, device.upper())


def _is_status(raw: bytes) -> bool:
    data = _message(raw, "devStatus")
    if data is None:
        return False
    return (
        type(data.get("onOff")) is int
        and data["onOff"] in (0, 1)
        and (type(data.get("brightness")) is int and 0 <= data["brightness"] <= 100)
    )


def _read_replies(host: str | None, source_ip: str | None = None) -> dict[str, LanLight] | bool:
    if host is not None and not valid_host(host):
        raise GoveeDiscoveryError("govee_host")
    target = (host, _CONTROL_PORT) if host else (_MCAST, _SCAN_PORT)
    payload = _packet("devStatus") if host else _packet("scan", {"account_topic": "reserve"})
    found: dict[str, LanLight] = {}
    seen_hosts: set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            # Do not share a port owned by another integration; use its results instead.
            receiver.bind(("", _REPLY_PORT))
            if host is None:
                interface = socket.inet_aton(source_ip or "0.0.0.0")
                receiver.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_ADD_MEMBERSHIP,
                    socket.inet_aton(_MCAST) + interface,
                )
                receiver.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                if source_ip:
                    receiver.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, interface)
            receiver.sendto(payload, target)
            deadline = time.monotonic() + _TIMEOUT
            while len(found) < _CAP:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                receiver.settimeout(remaining)
                try:
                    raw, (sender, _) = receiver.recvfrom(2048)
                except TimeoutError:
                    break
                if host:
                    if sender == host and _is_status(raw):
                        return True
                elif device := _scan_result(raw, sender):
                    if device.device_id not in found and sender not in seen_hosts:
                        found[device.device_id] = device
                        seen_hosts.add(sender)
    except OSError as err:
        key = "govee_port_busy" if err.errno == errno.EADDRINUSE else "govee_network_error"
        raise GoveeDiscoveryError(key) from None
    return False if host else found


def _native_lights(hass: Any) -> dict[str, LanLight]:
    """Reuse the HA built-in coordinator if already loaded; never import or start it."""
    devices: dict[str, LanLight] = {}
    registry = er.async_get(hass)
    for entry in hass.config_entries.async_entries(_LOCAL_DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        for device in getattr(runtime, "devices", ()):
            ip = str(getattr(device, "ip", ""))
            sku = getattr(device, "sku", "")
            identity = getattr(device, "fingerprint", "")
            if (
                valid_host(ip)
                and isinstance(sku, str)
                and _SKU.fullmatch(sku)
                and isinstance(identity, str)
            ):
                entity = registry.async_get_entity_id("light", _LOCAL_DOMAIN, identity)
                devices[ip] = LanLight(ip, sku, identity, entity)
    return devices


def _community_lights(hass: Any) -> dict[str, tuple[LanLight, Any]]:
    """Reuse the supported community versions' matched cache and existing LAN client."""
    entries = hass.config_entries.async_entries(_COMMUNITY_DOMAIN)
    if not entries:
        return {}
    try:
        integration = loader.async_get_loaded_integration(hass, _COMMUNITY_DOMAIN)
    except (KeyError, loader.IntegrationNotLoaded):
        return {}
    documentation = str(integration.manifest.get("documentation", ""))
    if str(integration.version) not in _COMMUNITY_TESTED_VERSIONS or not (
        documentation == _COMMUNITY_UPSTREAM or documentation.startswith(_COMMUNITY_UPSTREAM + "/")
    ):
        return {}

    registry = er.async_get(hass)
    known: dict[str, tuple[LanLight, Any]] = {}
    for entry in entries:
        runtime = getattr(entry, "runtime_data", None)
        read = getattr(getattr(runtime, "_lan_client", None), "async_read_one", None)
        cache = getattr(runtime, "_lan_devices", None)
        if not callable(read) or not isinstance(cache, dict):
            continue
        write_only: Any = getattr(runtime, "_lan_write_only", set())
        if not isinstance(write_only, (set, frozenset)):
            continue
        for device_id, info in cache.items():
            if not isinstance(device_id, str) or device_id in write_only:
                continue
            ip, sku, identity = (getattr(info, key, "") for key in ("ip", "sku", "mac"))
            if (
                not isinstance(ip, str)
                or not valid_host(ip)
                or not isinstance(sku, str)
                or not _SKU.fullmatch(sku)
                or not isinstance(identity, str)
                or not _ID.fullmatch(identity)
            ):
                continue
            # New installs use the main-light suffix. Upgraded installs may
            # retain the device ID itself as the exact main light unique ID.
            entity = registry.async_get_entity_id(
                "light", _COMMUNITY_DOMAIN, device_id + "_main_light_toggle"
            ) or registry.async_get_entity_id("light", _COMMUNITY_DOMAIN, device_id)
            if entity:
                known[ip] = (LanLight(ip, sku, identity.upper(), entity), read)
    return known


def _source_ipv4(source_ip: str | None) -> str | None:
    try:
        host = ipaddress.ip_address(source_ip or "")
    except ValueError:
        return None
    return str(host) if host.version == 4 else None


async def async_discover(hass: Any, source_ip: str | None) -> list[LanLight]:
    native = _native_lights(hass)
    community = {ip: light for ip, (light, _) in _community_lights(hass).items()}
    existing = {**community, **native}
    if existing:
        # Coordinator with a live listener owns this port and performs discovery.
        return sorted(existing.values(), key=lambda light: (light.sku, light.host))
    found = await hass.async_add_executor_job(_read_replies, None, _source_ipv4(source_ip))
    return (
        sorted(found.values(), key=lambda light: (light.sku, light.host))
        if isinstance(found, dict)
        else []
    )


async def async_validate_device(hass: Any, host: str, discovered: LanLight | None) -> None:
    if not valid_host(host):
        raise GoveeDiscoveryError("govee_host")
    native = _native_lights(hass).get(host)
    if native and (discovered is None or native.device_id == discovered.device_id):
        return
    community = _community_lights(hass).get(host)
    if community and (discovered is None or community[0].device_id == discovered.device_id):
        _, read = community
        try:
            async with asyncio.timeout(_TIMEOUT):
                status = await read(host)
        except (TimeoutError, OSError):
            raise GoveeDiscoveryError("govee_no_status") from None
        brightness = getattr(status, "brightness_0_100", None)
        if (
            type(getattr(status, "on", None)) is bool
            and type(brightness) is int
            and 0 <= brightness <= 100
        ):
            return
        raise GoveeDiscoveryError("govee_no_status")
    if not await hass.async_add_executor_job(_read_replies, host):
        raise GoveeDiscoveryError("govee_no_status")
