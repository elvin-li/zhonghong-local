"""Tests for per-unit fault code sensor and gateway diagnostic RTT sensor."""
from __future__ import annotations

from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory

from custom_components.zhonghong_local import sensor as sensor_mod
from custom_components.zhonghong_local.const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DOMAIN,
    TRANSPORT_UDP,
)
from custom_components.zhonghong_local.core import (
    ZhongHongHub,
    ZhongHongUnitEntity,
    async_setup_unit_entities,
)
from custom_components.zhonghong_local.sensor import (
    ZhongHongFaultSensor,
    ZhongHongGatewayRttSensor,
)
from custom_components.zhonghong_local.transport import protocol as P
from tests.fake_gateway import FakeUdpGateway, FakeUnit, fault_frame, status_frame, wait_until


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
        assert rtt_sensor._unrecorded_attributes == frozenset(
            {
                "transport",
                "port",
                "active_gateway",
                "rtt_ewma_ms",
                "frames_received",
                "sessions",
            }
        )
        assert fault_1._unrecorded_attributes == frozenset(
            {"fault_code", "fault_hex", "has_fault", "unit_address"}
        )
        assert fault_1.extra_state_attributes is fault_1.extra_state_attributes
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


async def test_gateway_rtt_throttling_and_manufacturer_fault_attr(hass) -> None:
    now = 100.0
    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Sensor Throttle",
        data={CONF_HOST: "127.0.0.1", CONF_TRANSPORT: TRANSPORT_UDP, CONF_PORT: 43708},
    )
    hub = ZhongHongHub(hass, entry, clock=lambda: now)
    unit, _ = hub._ensure_unit(1, 1)
    unit.error_code = 12
    hub.client.connected = True

    rtt_sensor = ZhongHongGatewayRttSensor(hub)
    rtt_writes = 0

    def _inc() -> None:
        nonlocal rtt_writes
        rtt_writes += 1

    rtt_sensor.async_write_ha_state = _inc  # type: ignore[method-assign]

    hub._on_rtt(1.0)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 1

    # Sub-0.5ms jitter within 60.0s periodic interval is throttled
    now = 101.0
    hub._on_rtt(1.15)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 1

    # >= 0.5ms spike flushes immediately after cooldown
    now = 102.0
    hub._on_rtt(1.8)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 2

    # Subsequent >= 0.5ms spike within 1.0s cooldown is throttled
    now = 102.3
    hub._on_rtt(3.0)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 2

    # Spike after 1.0s cooldown triggers write #3
    now = 103.5
    hub._on_rtt(3.0)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 3

    # Steady value within 60.0s periodic interval is throttled; flushes after 60.0s
    now = 130.0
    hub._on_rtt(3.1)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 3

    now = 165.0
    hub._on_rtt(3.1)
    rtt_sensor._handle_hub_update()
    assert rtt_writes == 4

    # Fault sensor deduplicates non-fault temperature/mode updates and writes immediately on error change
    fault_sensor = ZhongHongFaultSensor(hub, 1, 1)
    fault_writes = 0

    def _inc_fault() -> None:
        nonlocal fault_writes
        fault_writes += 1

    fault_sensor.async_write_ha_state = _inc_fault  # type: ignore[method-assign]
    await fault_sensor.async_added_to_hass()

    unit.error_code = 0
    raw_ok_init = status_frame(
        0, P.ST_ONE, [FakeUnit(1, 1, on=1, target=24, mode=P.MODE_COOL, room=26, error=0)]
    )
    hub._on_frame(P.decode_datagram(raw_ok_init, 0)[0][0])
    assert fault_writes == 1

    # Temperature/mode changes while error remains 0 must not write fault sensor state
    raw_temp_change = status_frame(
        0, P.ST_ONE, [FakeUnit(1, 1, on=1, target=22, mode=P.MODE_HEAT, room=23, error=0)]
    )
    hub._on_frame(P.decode_datagram(raw_temp_change, 0)[0][0])
    assert fault_writes == 1

    # Fault code / manufacturer fault text appears in attribute and writes immediately
    assert fault_sensor.extra_state_attributes is fault_sensor.extra_state_attributes
    raw_f = fault_frame(0, [FakeUnit(1, 1, error=12, fault_text="E12")])
    hub._on_frame(P.decode_datagram(raw_f, 0)[0][0])
    assert fault_writes == 2
    assert fault_sensor.extra_state_attributes["manufacturer_fault_code"] == "E12"
    raw_ok = status_frame(0, P.ST_ONE, [FakeUnit(1, 1, error=0)])
    hub._on_frame(P.decode_datagram(raw_ok, 0)[0][0])
    assert fault_writes == 3
    assert "manufacturer_fault_code" not in fault_sensor.extra_state_attributes


async def test_sensor_missing_unit_and_base_entity_paths(hass) -> None:
    empty_entry = ConfigEntry(
        domain=DOMAIN, title="Empty", entry_id="sensor_empty", data={CONF_HOST: "127.0.0.1"}
    )
    added: list[object] = []
    await sensor_mod.async_setup_entry(hass, empty_entry, added.extend)
    assert added == []

    hub = ZhongHongHub(hass, empty_entry)
    added_units: list[object] = []
    async_setup_unit_entities(hub, empty_entry, added_units.extend, ZhongHongUnitEntity)
    assert added_units == []
    hub._notify_new_unit((1, 2))
    hub._notify_new_unit((1, 2))
    assert len(added_units) == 1

    base_ent = ZhongHongUnitEntity(hub, 1, 1)
    assert base_ent.available is False
    unit, _ = hub._ensure_unit(1, 1)
    assert base_ent.available is True
    unit.online = False
    assert base_ent.available is False
    assert base_ent._state_signature(None) is None
    base_writes = 0

    def _count_base() -> None:
        nonlocal base_writes
        base_writes += 1

    base_ent.async_write_ha_state = _count_base  # type: ignore[method-assign]
    base_ent._handle_hub_update()
    base_ent._handle_hub_update()
    assert base_writes == 2

    missing_fault = ZhongHongFaultSensor(hub, 1, 9)
    assert missing_fault.extra_state_attributes is missing_fault._ok_attrs
    assert missing_fault._state_signature(None) == (False, None, None)
    f_writes = 0

    def _count_f() -> None:
        nonlocal f_writes
        f_writes += 1

    missing_fault.async_write_ha_state = _count_f  # type: ignore[method-assign]
    missing_fault._handle_hub_update()
    missing_fault._handle_hub_update()
    assert f_writes == 1
