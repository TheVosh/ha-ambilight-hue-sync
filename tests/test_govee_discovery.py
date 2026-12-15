"""Contract tests for the Govee scan transport and packet validation."""

import errno
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.ambilight_hue_sync import govee_discovery as m


def scan(sku="H6038", device="12:34:56:78:90:12:34:56", ip="192.168.10.8"):
    return json.dumps(
        {"msg": {"cmd": "scan", "data": {"sku": sku, "device": device, "ip": ip}}}
    ).encode()


def test_scan_rejects_malformed_and_spoofed_replies():
    result = m._scan_result(scan(), "192.168.10.8")
    assert result and result.sku == "H6038"
    assert result.label.endswith("…34:56")
    assert m._scan_result(scan(), "192.168.10.10") is None
    assert m._scan_result(scan(ip="8.8.8.8"), "8.8.8.8") is None
    assert m._scan_result(scan(device="spoofed"), "192.168.10.8") is None
    assert m._scan_result(scan(sku="<script>"), "192.168.10.8") is None
    assert m._scan_result(b"[]", "192.168.10.8") is None


def test_scan_uses_multicast_and_deduplicates_without_control_writes(monkeypatch):
    net = Mock()
    net.__enter__ = Mock(return_value=net)
    net.__exit__ = Mock(return_value=False)
    net.recvfrom.side_effect = [(scan(), ("192.168.10.8", 4002))] * 2 + [TimeoutError]
    monkeypatch.setattr(m.socket, "socket", lambda *_: net)
    found = m._read_replies(None, "192.168.10.3")
    assert isinstance(found, dict) and len(found) == 1
    net.bind.assert_called_once_with(("", 4002))
    args = net.sendto.call_args.args
    assert args[1] == ("239.255.255.250", 4001)
    assert json.loads(args[0])["msg"]["cmd"] == "scan"


def test_manual_status_checks_sender_and_fails_cleanly_on_port_conflict(monkeypatch):
    net = Mock()
    net.__enter__ = Mock(return_value=net)
    net.__exit__ = Mock(return_value=False)
    status = json.dumps(
        {"msg": {"cmd": "devStatus", "data": {"onOff": 0, "brightness": 70}}}
    ).encode()
    net.recvfrom.side_effect = [
        (status, ("192.168.10.9", 4002)),
        (status, ("192.168.10.8", 4002)),
    ]
    monkeypatch.setattr(m.socket, "socket", lambda *_: net)
    assert m._read_replies("192.168.10.8") is True
    args = net.sendto.call_args.args
    assert args[1] == ("192.168.10.8", 4003)
    assert json.loads(args[0])["msg"]["cmd"] == "devStatus"
    net.bind.side_effect = OSError(errno.EADDRINUSE, "port busy")
    with pytest.raises(m.GoveeDiscoveryError, match="govee_port_busy"):
        m._read_replies(None)


@pytest.mark.asyncio
async def test_reuses_builtin_coordinator_avoiding_socket(monkeypatch):
    device = SimpleNamespace(ip="192.168.10.8", sku="H6038", fingerprint="12:34:56:78:90:12:34:56")
    entries = [SimpleNamespace(runtime_data=SimpleNamespace(devices=[device]))]
    registry = SimpleNamespace(async_get_entity_id=lambda *_: "light.local")
    monkeypatch.setattr(m.er, "async_get", lambda _h: registry)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda domain: entries if domain == "govee_light_local" else []
        ),
        async_add_executor_job=Mock(side_effect=RuntimeError("should not bind discovery socket")),
    )
    lights = await m.async_discover(hass, "192.168.10.3")
    assert lights == [m.LanLight(device.ip, device.sku, device.fingerprint, "light.local")]
    await m.async_validate_device(hass, device.ip, lights[0])
    hass.async_add_executor_job.assert_not_called()


@pytest.mark.asyncio
async def test_reuses_supported_community_lan_client_and_matches_main_entity(monkeypatch):
    from unittest.mock import AsyncMock

    read = AsyncMock(return_value=SimpleNamespace(on=True, brightness_0_100=70))
    info = SimpleNamespace(ip="192.168.10.8", sku="H6038", mac="12:34:56:78:90:12:34:56")
    runtime = SimpleNamespace(
        _lan_client=SimpleNamespace(async_read_one=read),
        _lan_devices={"device": info, "write-only": info},
        _lan_write_only={"write-only"},
    )
    registry = SimpleNamespace(async_get_entity_id=Mock(return_value="light.govee"))
    monkeypatch.setattr(m.er, "async_get", lambda _h: registry)
    plugin = SimpleNamespace(
        version="2026.8.6",
        manifest={
            "documentation": "https://github.com/lasswellt/govee-homeassistant/blob/master/README.md"
        },
    )
    monkeypatch.setattr(m.loader, "async_get_loaded_integration", lambda *_: plugin)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda domain: (
                [SimpleNamespace(runtime_data=runtime)] if domain == "govee" else []
            ),
        ),
        async_add_executor_job=Mock(side_effect=m.GoveeDiscoveryError("govee_port_busy")),
    )
    choices = await m.async_discover(hass, "192.168.10.3")
    assert choices == [m.LanLight(info.ip, info.sku, info.mac, "light.govee")]
    registry.async_get_entity_id.assert_called_once_with(
        "light", "govee", "device_main_light_toggle"
    )
    await m.async_validate_device(hass, info.ip, choices[0])
    read.assert_awaited_once_with(info.ip)
    hass.async_add_executor_job.assert_not_called()
    read.return_value = None
    with pytest.raises(m.GoveeDiscoveryError, match="govee_no_status"):
        await m.async_validate_device(hass, info.ip, choices[0])
    plugin.version = "9999.1"
    with pytest.raises(m.GoveeDiscoveryError, match="govee_port_busy"):
        await m.async_discover(hass, "192.168.10.3")


@pytest.mark.asyncio
async def test_existing_legacy_govee_registry_shape_resolves_exact_main_light(monkeypatch):
    from unittest.mock import AsyncMock

    # Synthetic replacement for the production 23-character colon-form ID.
    identity = "12:34:56:78:90:12:34:56"
    address = "192.168.10.8"
    device_info = SimpleNamespace(ip=address, sku="H6038", mac=identity.lower())
    lan_read = AsyncMock(return_value=SimpleNamespace(on=True, brightness_0_100=100))
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            _lan_devices={identity: device_info},
            _lan_client=SimpleNamespace(async_read_one=lan_read),
            _lan_write_only=set(),
        )
    )

    def only_legacy(domain, platform, uid):
        return (
            "light.example_govee"
            if (domain, platform, uid) == ("light", "govee", identity)
            else None
        )

    registry = SimpleNamespace(async_get_entity_id=Mock(side_effect=only_legacy))
    monkeypatch.setattr(m.er, "async_get", lambda _h: registry)
    plugin = SimpleNamespace(
        version="2026.8.6",
        manifest={
            "documentation": "https://github.com/lasswellt/govee-homeassistant/blob/master/README.md"
        },
    )
    monkeypatch.setattr(m.loader, "async_get_loaded_integration", lambda *_: plugin)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda d: [entry] if d == "govee" else []),
        async_add_executor_job=Mock(side_effect=m.GoveeDiscoveryError("govee_port_busy")),
    )
    choices = await m.async_discover(hass, "192.168.10.3")
    assert choices == [m.LanLight(address, "H6038", identity, "light.example_govee")]
    await m.async_validate_device(hass, address, choices[0])
    lan_read.assert_awaited_once_with(address)
    hass.async_add_executor_job.assert_not_called()
