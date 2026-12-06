"""Parity tests guarding internal refactors across const, entity, and client."""
from __future__ import annotations

from custom_components.zhonghong_local.client import (
    GatewayConfig,
    ZhongHongTcpClient,
    ZhongHongUdpClient,
)
from custom_components.zhonghong_local.climate import ZhongHongClimateEntity
from custom_components.zhonghong_local.const import (
    CONF_HOST,
    DOMAIN,
    FAN_AUTO,
    FAN_BREEZE,
    FAN_DIFFUSE,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    FAN_MODE_TO_RAW,
    FAN_MODES,
    RAW_TO_FAN_MODE,
    TRANSPORT_TCP,
    TRANSPORT_UDP,
)
from custom_components.zhonghong_local.entity import get_hub
from custom_components.zhonghong_local.hub import ZhongHongHub
from custom_components.zhonghong_local.sensor import ZhongHongFaultSensor
from homeassistant.config_entries import ConfigEntry


def test_fan_mode_tables_parity() -> None:
    assert FAN_MODES == [
        FAN_AUTO,
        FAN_BREEZE,
        FAN_LOW,
        FAN_MEDIUM_LOW,
        FAN_MEDIUM,
        FAN_MEDIUM_HIGH,
        FAN_HIGH,
    ]
    assert RAW_TO_FAN_MODE == {
        0x00: FAN_AUTO,
        0x06: FAN_BREEZE,
        0x04: FAN_LOW,
        0x05: FAN_MEDIUM_LOW,
        0x02: FAN_MEDIUM,
        0x03: FAN_MEDIUM_HIGH,
        0x01: FAN_HIGH,
    }
    assert FAN_MODE_TO_RAW == {
        FAN_AUTO: 0x00,
        FAN_BREEZE: 0x06,
        FAN_DIFFUSE: 0x06,
        FAN_LOW: 0x04,
        FAN_MEDIUM_LOW: 0x05,
        FAN_MEDIUM: 0x02,
        FAN_MEDIUM_HIGH: 0x03,
        FAN_HIGH: 0x01,
    }


def test_get_hub_prefers_runtime_data_then_hass_data(hass) -> None:
    entry = ConfigEntry(domain=DOMAIN, title="ZhongHong VRF", data={CONF_HOST: "127.0.0.1"})
    assert get_hub(hass, entry) is None

    fallback_hub = ZhongHongHub(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = fallback_hub
    assert get_hub(hass, entry) is fallback_hub

    primary_hub = ZhongHongHub(hass, entry)
    entry.runtime_data = primary_hub
    assert get_hub(hass, entry) is primary_hub


def test_udp_and_tcp_client_stats_keys_parity() -> None:
    udp = ZhongHongUdpClient(
        GatewayConfig(host="127.0.0.1", transport=TRANSPORT_UDP),
        on_frame=lambda _f: None,
    )
    tcp = ZhongHongTcpClient(
        GatewayConfig(host="127.0.0.1", transport=TRANSPORT_TCP),
        on_frame=lambda _f: None,
    )

    expected_keys = {
        "sessions",
        "frames",
        "probes",
        "probe_failures",
        "dropped_bytes",
        "active_gateway",
        "connected",
    }
    assert set(udp.stats()) == expected_keys
    assert set(tcp.stats()) == expected_keys

    udp.gateway_uid = "AABBCCDDEEFF00112233445566778899"
    assert set(udp.stats()) == expected_keys | {"gateway_uid"}


def test_unit_entity_unique_ids_and_attributes(hass) -> None:
    entry = ConfigEntry(domain=DOMAIN, title="ZhongHong VRF", data={CONF_HOST: "127.0.0.1"})
    hub = ZhongHongHub(hass, entry)

    climate = ZhongHongClimateEntity(hub, 2, 7)
    fault = ZhongHongFaultSensor(hub, 2, 7)

    assert climate.unique_id == f"{entry.entry_id}_2_7"
    assert fault.unique_id == f"{entry.entry_id}_2_7_fault"
    assert climate.has_entity_name is True and climate.should_poll is False
    assert fault.has_entity_name is True and fault.should_poll is False
