"""Tests for host- and UID-redacted Home Assistant integration diagnostics."""
from __future__ import annotations

import json

from homeassistant.config_entries import ConfigEntry

from custom_components.zhonghong_local.const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DOMAIN,
    TRANSPORT_UDP,
)
from custom_components.zhonghong_local.core import ZhongHongHub
from custom_components.zhonghong_local.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.zhonghong_local.transport import protocol as P
from tests.fake_gateway import FakeUdpGateway, FakeUnit


async def test_diagnostics_redacts_host_and_reports_protocol_stats(hass) -> None:
    fake = await FakeUdpGateway(
        [FakeUnit(1, 1, on=1, target=25, mode=P.MODE_COOL, fan=0x06, room=27, error=0)],
        gw=0,
    ).start()

    try:
        entry = hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                title="ZhongHong VRF (127.0.0.1)",
                data={
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "1-1=餐厅空调",
                },
            )
        )
        assert await hass.config_entries.async_setup(entry.entry_id)

        diag = await async_get_config_entry_diagnostics(hass, entry)
        serialized = json.dumps(diag, ensure_ascii=False)

        assert "127.0.0.1" not in serialized
        assert "A1B2C3D4E5F60718293A4B5C6D7E8F90" not in serialized
        assert diag["entry"]["data"][CONF_HOST] == "**REDACTED**"
        assert diag["gateway"]["host"] == "**REDACTED**"
        assert diag["protocol_stats"]["gateway_uid"] == "**REDACTED**"
        assert diag["protocol_stats"]["frames"] >= 1
        assert diag["gateway"]["connected"] is True
        assert diag["gateway"]["rtt_ms"] is not None
        assert diag["units_count"] == 1
        assert diag["units"][0] == {
            "address": "1-1",
            "name": "餐厅空调",
            "suggested_area": "餐厅",
            "online": True,
            "has_status": True,
            "on": True,
            "hvac_mode": "cool",
            "fan_mode": "breeze",
            "target_temp": 25,
            "room_temp": 27.0,
            "fault_code": 0,
            "pending_writes": 0,
        }

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()


async def test_diagnostics_without_hub_and_manufacturer_fault(hass) -> None:
    entry = ConfigEntry(
        domain=DOMAIN,
        title="GW (10.0.0.5)",
        entry_id="diag_no_hub",
        data={CONF_HOST: "10.0.0.5"},
    )
    diag_no_hub = await async_get_config_entry_diagnostics(hass, entry)
    assert "gateway" not in diag_no_hub
    assert diag_no_hub["entry"]["title"] == "GW (**REDACTED**)"

    hub = ZhongHongHub(hass, entry)
    entry.runtime_data = hub
    unit, _ = hub._ensure_unit(1, 1)
    unit.error_code = 12
    unit.fault_text = "E12"
    diag_with_fault = await async_get_config_entry_diagnostics(hass, entry)
    assert diag_with_fault["units"][0]["manufacturer_fault_code"] == "E12"
