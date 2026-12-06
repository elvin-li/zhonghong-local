"""Tests for per-unit fault code sensor and gateway diagnostic RTT sensor."""
from __future__ import annotations

import asyncio
import time

from custom_components.zhonghong_local.transport import protocol as P
from custom_components.zhonghong_local.const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DOMAIN,
    TRANSPORT_UDP,
)
from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from tests.fake_gateway import FakeUdpGateway, FakeUnit


async def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Condition not met")
        await asyncio.sleep(0.01)


async def test_fault_code_and_gateway_rtt_sensors(hass) -> None:
    fake = await FakeUdpGateway(
        [
            FakeUnit(1, 1, on=1, target=24, mode=P.MODE_COOL, fan=0x04, room=26, error=0),
            FakeUnit(1, 2, on=0, target=24, mode=P.MODE_COOL, fan=0x04, room=26, error=12),
        ],
        gw=0,
    ).start()

    try:
        entry = hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                title="ZhongHong Sensors",
                data={
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "1-1=客厅空调\n1-2=餐厅空调",
                },
            )
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        sensors = hass.config_entries.entities[(entry.entry_id, "sensor")]
        assert len(sensors) == 3  # 1 gateway RTT + 2 indoor unit fault sensors

        by_key = {s.unique_id: s for s in sensors}
        rtt_sensor = by_key[f"{entry.entry_id}_rtt"]
        fault_1 = by_key[f"{entry.entry_id}_1_1_fault"]
        fault_2 = by_key[f"{entry.entry_id}_1_2_fault"]

        assert rtt_sensor.entity_category == EntityCategory.DIAGNOSTIC
        assert rtt_sensor.native_unit_of_measurement == "ms"
        assert rtt_sensor.state_class == SensorStateClass.MEASUREMENT
        assert rtt_sensor.available is True
        assert rtt_sensor.native_value is not None and rtt_sensor.native_value >= 0.0
        assert rtt_sensor.extra_state_attributes["transport"] == TRANSPORT_UDP
        assert "host" not in rtt_sensor.extra_state_attributes

        assert fault_1.entity_category == EntityCategory.DIAGNOSTIC
        assert fault_1.native_value == 0
        assert fault_1.icon == "mdi:check-circle-outline"
        assert fault_1.extra_state_attributes == {
            "fault_code": 0,
            "fault_hex": "0x00",
            "has_fault": False,
            "unit_address": "1-1",
        }

        assert fault_2.native_value == 12
        assert fault_2.icon == "mdi:alert-circle"
        assert fault_2.extra_state_attributes["fault_hex"] == "0x0C"
        assert fault_2.extra_state_attributes["has_fault"] is True

        # Live fault clear & dynamic new unit sensor discovery
        fake.push_unit((1, 2), error=0)
        fake.push_unit((2, 1), on=1, error=7)
        await wait_until(
            lambda: fault_2.native_value == 0
            and len(hass.config_entries.entities[(entry.entry_id, "sensor")]) == 4
        )

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()
