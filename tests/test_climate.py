"""Tests for ZhongHongClimateEntity, 7 fan modes, RestoreEntity, and suggested_area."""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoredState

from custom_components.zhonghong_local import (
    async_setup_entry as zhl_setup_entry,
)
from custom_components.zhonghong_local import (
    async_unload_entry as zhl_unload_entry,
)
from custom_components.zhonghong_local import climate as climate_mod
from custom_components.zhonghong_local.climate import ZhongHongClimateEntity, _try_float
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
from custom_components.zhonghong_local.core import ZhongHongHub
from custom_components.zhonghong_local.transport import protocol as P
from tests.fake_gateway import FakeUdpGateway, FakeUnit, wait_until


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

        # Cycle all 7 fan modes plus diffuse alias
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
        await ac_master.async_set_temperature(temperature=23, hvac_mode=HVACMode.HEAT)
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
    # Silent gateway lets initial_sync time out so RestoreEntity supplies initial state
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

        # Gateway comes online; live state overrides restored values
        fake.answer_queries = True
        await wait_until(lambda: hub.connected and hub.units[(1, 1)].has_status)
        assert ac.hvac_mode == HVACMode.COOL
        assert ac.target_temperature == 24.0
        assert ac.current_temperature == 25.0
        assert ac.fan_mode == FAN_HIGH

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()


async def test_climate_guards_restore_fallbacks_and_component_cleanup(hass, monkeypatch) -> None:
    entry = ConfigEntry(
        domain=DOMAIN,
        title="t",
        entry_id="clim_guard",
        data={CONF_HOST: "127.0.0.1", CONF_PORT: 0},
    )
    added: list[object] = []
    await climate_mod.async_setup_entry(hass, entry, added.extend)
    assert added == []

    for bad_num in (None, True, float("nan"), "bad"):
        assert _try_float(bad_num) is None

    hub = ZhongHongHub(hass, entry)
    write_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def _rec_hub_write(self: ZhongHongHub, *args: Any, **kwargs: Any) -> None:
        write_calls.append((args, kwargs))

    monkeypatch.setattr(ZhongHongHub, "async_write_unit", _rec_hub_write)
    clim = ZhongHongClimateEntity(hub, 1, 9)
    clim.hass = hass
    writes = 0

    def _rec_write() -> None:
        nonlocal writes
        writes += 1

    clim.async_write_ha_state = _rec_write  # type: ignore[method-assign]

    await clim.async_added_to_hass()
    hass.data["_restored_states"] = {clim.entity_id or "x": RestoredState(state="unavailable")}
    await clim.async_added_to_hass()
    clim.entity_id = "climate.restore_bad"
    hass.data["_restored_states"]["climate.restore_bad"] = RestoredState(
        state="bogus",
        attributes={ATTR_TEMPERATURE: True, "current_temperature": "bad", "fan_mode": 9},
    )
    await clim.async_added_to_hass()

    assert clim.hvac_mode is None
    assert clim._state_signature(None) == (False, None, None, None, None, 0)
    clim._handle_hub_update()
    clim._handle_hub_update()
    assert writes == 1

    unit, _ = hub._ensure_unit(1, 9)
    unit.on = True
    assert clim.hvac_mode == HVACMode.COOL
    clim._restored_hvac_mode = HVACMode.HEAT
    assert clim.hvac_mode == HVACMode.HEAT

    await clim.async_set_hvac_mode(HVACMode.OFF)
    assert write_calls == [((1, 9), {"on": False, "mode": None})]
    with pytest.raises(HomeAssistantError):
        await clim.async_set_hvac_mode(HVACMode.HEAT_COOL)
    with pytest.raises(HomeAssistantError):
        await clim.async_set_temperature(temperature="bad")
    write_calls.clear()
    await clim.async_set_temperature()
    assert write_calls == []

    # Cover __init__.py failure rollback & unload branches
    monkeypatch.setattr(ZhongHongHub, "async_start", AsyncMock(side_effect=RuntimeError("boom")))
    stop_spy = AsyncMock()
    monkeypatch.setattr(ZhongHongHub, "async_stop", stop_spy)
    hass.config_entries.add_entry(entry)
    with pytest.raises(RuntimeError):
        await zhl_setup_entry(hass, entry)
    assert entry.runtime_data is None and stop_spy.await_count == 1
    assert not entry._update_listeners

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False))
    entry.runtime_data = hub
    assert await zhl_unload_entry(hass, entry) is False and entry.runtime_data is hub

    entry.runtime_data = None
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True))
    assert await zhl_unload_entry(hass, entry) is True and entry.runtime_data is None
