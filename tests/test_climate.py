"""Tests for ZhongHongClimateEntity, 7 fan modes, RestoreEntity, and suggested_area."""
from __future__ import annotations

import asyncio
import time

import pytest

from custom_components.zhonghong_local.transport import protocol as P
from custom_components.zhonghong_local.const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DOMAIN,
    FAN_AUTO,
    FAN_BREEZE,
    FAN_DIFFUSE,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    FAN_MODES,
    TRANSPORT_UDP,
)
from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoredState
from tests.fake_gateway import FakeUdpGateway, FakeUnit


async def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Condition not met")
        await asyncio.sleep(0.01)


async def test_climate_modes_7_fan_speeds_suggested_area_and_live_discovery(hass) -> None:
    fake = await FakeUdpGateway(
        [
            FakeUnit(1, 1, on=1, target=25, mode=P.MODE_COOL, fan=0x06, room=27),
            FakeUnit(1, 2, on=0, target=22, mode=P.MODE_HEAT, fan=0x04, room=20),
        ],
        gw=0,
    ).start()

    try:
        entry = hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                title="ZhongHong VRF",
                data={
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "1-1=餐厅空调\n1-2=主卧空调",
                },
            )
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        entities = hass.config_entries.entities[(entry.entry_id, "climate")]
        assert len(entities) == 2

        by_addr = {e.extra_state_attributes["unit_address"]: e for e in entities}
        ac_dining = by_addr["1-1"]
        ac_master = by_addr["1-2"]

        assert ac_dining.device_info["name"] == "餐厅空调"
        assert ac_dining.device_info["suggested_area"] == "餐厅"
        assert ac_master.device_info["name"] == "主卧空调"
        assert ac_master.device_info["suggested_area"] == "主卧"

        assert ac_dining.temperature_unit == UnitOfTemperature.CELSIUS
        assert ac_dining.min_temp == 16.0
        assert ac_dining.max_temp == 32.0
        assert ac_dining.target_temperature_step == 1.0
        assert ac_dining.fan_modes == FAN_MODES
        assert ac_dining.hvac_mode == HVACMode.COOL
        assert ac_dining.fan_mode == FAN_BREEZE
        assert ac_dining.target_temperature == 25.0
        assert ac_dining.current_temperature == 27.0
        assert ac_master.hvac_mode == HVACMode.OFF
        assert ac_dining._unrecorded_attributes == frozenset(
            {"outdoor_addr", "indoor_addr", "unit_address"}
        )
        ok_attrs = ac_dining.extra_state_attributes
        assert ok_attrs is ac_dining.extra_state_attributes
        assert ok_attrs["fault_code"] == 0
        ac_dining._unit.error_code = 7
        err_attrs = ac_dining.extra_state_attributes
        assert err_attrs is not ok_attrs
        assert err_attrs["fault_code"] == 7
        assert ok_attrs["fault_code"] == 0
        ac_dining._unit.error_code = 0

        # Cycle HVAC modes
        for mode, expected_raw in (
            (HVACMode.HEAT, P.MODE_HEAT),
            (HVACMode.DRY, P.MODE_DRY),
            (HVACMode.FAN_ONLY, P.MODE_FAN_ONLY),
            (HVACMode.AUTO, P.MODE_AUTO),
            (HVACMode.COOL, P.MODE_COOL),
        ):
            await ac_dining.async_set_hvac_mode(mode)
            assert ac_dining.hvac_mode == mode
            assert fake.units[(1, 1)].mode == expected_raw
            assert fake.units[(1, 1)].on == 1

        # Cycle all 7 fan modes + diffuse alias
        for fan_name, expected_raw in (
            (FAN_AUTO, 0x00),
            (FAN_BREEZE, 0x06),
            (FAN_DIFFUSE, 0x06),
            (FAN_LOW, 0x04),
            (FAN_MEDIUM_LOW, 0x05),
            (FAN_MEDIUM, 0x02),
            (FAN_MEDIUM_HIGH, 0x03),
            (FAN_HIGH, 0x01),
        ):
            await ac_dining.async_set_fan_mode(fan_name)
            assert fake.units[(1, 1)].fan == expected_raw

        with pytest.raises(HomeAssistantError):
            await ac_dining.async_set_fan_mode("turbo_nonexistent")

        # Combined temperature + hvac_mode call and turn_off / turn_on
        await ac_master.async_set_temperature(
            **{ATTR_TEMPERATURE: 23, "hvac_mode": HVACMode.HEAT}
        )
        assert ac_master.hvac_mode == HVACMode.HEAT
        assert ac_master.target_temperature == 23.0
        assert fake.units[(1, 2)].on == 1 and fake.units[(1, 2)].target == 23

        await ac_master.async_turn_off()
        assert ac_master.hvac_mode == HVACMode.OFF and fake.units[(1, 2)].on == 0
        await ac_master.async_turn_on()
        assert fake.units[(1, 2)].on == 1

        # Live auto-discovery of unmapped unit 1-5 -> no suggested_area
        fake.push_unit((1, 5), on=1, target=26, mode=P.MODE_COOL, fan=0x02, room=28)
        await wait_until(
            lambda: len(hass.config_entries.entities[(entry.entry_id, "climate")]) == 3
        )
        ac_new = hass.config_entries.entities[(entry.entry_id, "climate")][-1]
        assert ac_new.device_info["name"] == "AC 1-5"
        assert "suggested_area" not in ac_new.device_info

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()


async def test_climate_restore_entity_before_gateway_answers(hass) -> None:
    # Start a silent gateway so initial_sync times out and RestoreEntity provides initial state
    fake = await FakeUdpGateway(
        [FakeUnit(1, 1, on=1, target=24, mode=P.MODE_COOL, fan=0x01, room=25)]
    ).start()
    fake.answer_queries = False

    try:
        entry = hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                title="ZhongHong Restore",
                entry_id="restore_entry",
                data={
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "1-1=书房空调",
                },
            )
        )
        hass.data["_restored_states"] = {
            "restore_entry_1_1": RestoredState(
                state=HVACMode.HEAT.value,
                attributes={
                    ATTR_TEMPERATURE: 21.0,
                    "current_temperature": 19.5,
                    "fan_mode": FAN_DIFFUSE,
                },
            )
        }

        from custom_components.zhonghong_local.core import ZhongHongHub

        hub = ZhongHongHub(hass, entry)
        hub.cfg.connect_timeout = 0.15
        hub.cfg.backoff_min = 0.05
        hub.cfg.backoff_max = 0.1
        entry.runtime_data = hub
        await hub.async_start(initial_wait=0.1)
        await hass.config_entries.async_forward_entry_setups(entry, ("climate",))
        await asyncio.sleep(0.05)

        ac = hass.config_entries.entities[(entry.entry_id, "climate")][0]
        assert ac.hvac_mode == HVACMode.HEAT
        assert ac.target_temperature == 21.0
        assert ac.current_temperature == 19.5
        assert ac.fan_mode == FAN_BREEZE

        # Now gateway comes online; live state seamlessly overrides restored values!
        fake.answer_queries = True
        await wait_until(lambda: hub.connected and hub.units[(1, 1)].has_status)
        assert ac.hvac_mode == HVACMode.COOL
        assert ac.target_temperature == 24.0
        assert ac.current_temperature == 25.0
        assert ac.fan_mode == FAN_HIGH

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()
