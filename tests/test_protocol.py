"""Unit tests for ZhongHong V2.37 / B17 wire protocol framing, checksums, and naming helpers."""
from __future__ import annotations

from enum import IntEnum

import pytest

from custom_components.zhonghong_local.const import (
    format_unit_names,
    infer_suggested_area,
    parse_unit_names,
)
from custom_components.zhonghong_local.transport import (
    InvalidHostError,
    validate_host,
)
from custom_components.zhonghong_local.transport import (
    protocol as P,
)
from tests.fake_gateway import FakeUnit, bus_frame, status_frame

_SAMPLE_UID = bytes.fromhex("a1b2c3d4e5f60718293a4b5c6d7e8f90")


def test_frame_builders_and_checksums() -> None:
    assert P.query_all(1) == b"\x01\x50\xff\xff\xff\xff\x4d"
    assert P.query_all(0) == b"\x00\x50\xff\xff\xff\xff\x4c"
    assert P.query_bus(1) == b"\x01\x50\x02\xff\xff\xff\x50"
    assert P.query_bus(0) == b"\x00\x50\x02\xff\xff\xff\x4f"
    assert P.query_gateway_id() == b"\xff\xb0\x00\x00\x00\x00\xaf"
    assert P.query_one(1, 1, 2) == b"\x01\x50\x01\x01\x01\x02\x56"
    assert P.command(1, P.FN_POWER, 1, 1, 3) == b"\x01\x31\x01\x01\x01\x03\x38"
    assert P.command(0, P.FN_TARGET, 26, 1, 6) == b"\x00\x32\x1a\x01\x01\x06\x54"
    assert P.command(0, P.FN_FAN, 0x06, 1, 1) == b"\x00\x34\x06\x01\x01\x01\x3d"
    assert P.command(0, P.FN_SWING, 0x0F, 1, 1) == b"\x00\x35\x0f\x01\x01\x01\x47"


@pytest.mark.parametrize(
    ("fn", "args"),
    [
        (P.command, (1, 0x99, 1, 1, 1)),
        (P.command, (1, P.FN_POWER, 256, 1, 1)),
        (P.command, (1, P.FN_POWER, 1, -1, 1)),
        (P.build, (1, P.FN_STATUS, True, 1)),
    ],
)
def test_builders_reject_invalid_values(fn, args) -> None:
    with pytest.raises(P.ZhongHongProtocolError):
        fn(*args)


def test_stream_reader_byte_by_byte_and_power_bit() -> None:
    units = [
        FakeUnit(1, 1, on=3, target=22, mode=P.MODE_HEAT, fan=0x02, room=19),
        FakeUnit(1, 2, on=0, target=26, mode=P.MODE_COOL, fan=0x01, room=28, error=5),
    ]
    raw = status_frame(1, P.ST_ALL, units)
    reader = P.FrameReader(1)
    decoded: list[P.Frame] = []
    for i in range(len(raw)):
        decoded.extend(reader.feed(raw[i : i + 1]))

    assert len(decoded) == 1
    assert reader.pending == 0
    statuses = decoded[0].statuses()
    assert [s.addr for s in statuses] == [(1, 1), (1, 2)]
    assert statuses[0].on is True
    assert statuses[0].target == 22
    assert statuses[0].mode == P.MODE_HEAT
    assert statuses[0].room == 19
    assert statuses[1].on is False
    assert statuses[1].error == 5
    assert decoded[0].presence() == []
    assert decoded[0].addresses() == []


def test_bus_presence_and_control_echo_frames() -> None:
    reader = P.FrameReader(0)
    cmd = P.command(0, P.FN_MODE, P.MODE_FAN_ONLY, 2, 7)
    wire = bus_frame(0, [FakeUnit(1, 1), FakeUnit(2, 7, online=P.ONLINE_OFF)]) + cmd
    frames = reader.feed(wire)
    assert len(frames) == 2
    assert [(p.addr, p.online) for p in frames[0].presence()] == [
        ((1, 1), P.ONLINE_OK),
        ((2, 7), P.ONLINE_OFF),
    ]
    assert frames[0].statuses() == []
    assert frames[1].function == P.FN_MODE
    assert frames[1].control == P.MODE_FAN_ONLY
    assert frames[1].addresses() == [(2, 7)]
    assert frames[1].raw == cmd


def test_heartbeat_reflected_queries_and_resync() -> None:
    good = status_frame(1, P.ST_ONE, [FakeUnit(1, 1, on=1)])
    corrupt = bytearray(good)
    corrupt[-1] ^= 0xFF
    other_gw = status_frame(9, P.ST_ONE, [FakeUnit(1, 1)])

    reader = P.FrameReader(1)
    assert reader.feed(b"\x12\x34" + P.query_all(1) + P.query_bus(1)) == []
    assert reader.dropped == 0
    assert reader.heartbeats == 1

    out = reader.feed(b"\xaa\xbb" + bytes(corrupt) + other_gw + good)
    assert len(out) == 1
    assert out[0].statuses()[0].on is True
    assert reader.dropped > 0
    assert reader.pending == 0


def test_stalled_partial_frame_resync() -> None:
    reader = P.FrameReader(1)
    stalled = bytes((1, P.FN_STATUS, P.ST_ALL, 200, 0, 0))
    good = status_frame(1, P.ST_ONE, [FakeUnit(3, 4)])
    assert reader.feed(stalled + good) == []

    recovered: list[P.Frame] = []
    for _ in range(len(stalled)):
        recovered.extend(reader.resync())
        if recovered:
            break
    assert [s.addr for s in recovered[0].statuses()] == [(3, 4)]


def test_decode_datagram_uid_and_status() -> None:
    uid_bytes = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
    frames, uid, dropped = P.decode_datagram(uid_bytes)
    assert frames == []
    assert uid == "0102030405060708090A0B0C0D0E0F10"
    assert dropped == 0

    dgram = bus_frame(0, [FakeUnit(1, 1), FakeUnit(1, 2)])
    frames, uid, dropped = P.decode_datagram(dgram)
    assert len(frames) == 1
    assert uid is None
    assert dropped == 0
    assert frames[0].gateway == 0


@pytest.mark.parametrize(
    ("unit_name", "expected_area"),
    [
        ("餐厅空调", "餐厅"),
        ("主卧空调", "主卧"),
        ("书房中央空调", "书房"),
        ("客厅室内机", "客厅"),
        ("次卧风管机", "次卧"),
        ("Dining Room AC", "Dining Room"),
        ("Master Bedroom Air Conditioner", "Master Bedroom"),
        ("书房", "书房"),
        ("空调 1-1", None),
        ("AC 1-1", None),
        ("空调1-2", None),
        ("Indoor Unit 1-3", None),
        ("1-4", None),
        ("", None),
        (None, None),
    ],
)
def test_infer_suggested_area(unit_name: str | None, expected_area: str | None) -> None:
    assert infer_suggested_area(unit_name) == expected_area


def test_parse_and_format_unit_names() -> None:
    raw = """
    # Room mapping comment
    1-1 = 餐厅空调
    1-2: 书房空调, 2.3=主卧空调；2_4：次卧空调
    """
    parsed = parse_unit_names(raw)
    assert parsed == {
        (1, 1): "餐厅空调",
        (1, 2): "书房空调",
        (2, 3): "主卧空调",
        (2, 4): "次卧空调",
    }
    formatted = format_unit_names(parsed)
    assert formatted == "1-1=餐厅空调\n1-2=书房空调\n2-3=主卧空调\n2-4=次卧空调"
    assert parse_unit_names(formatted) == parsed
    assert parse_unit_names({"1-5": "老人房空调"}) == {(1, 5): "老人房空调"}
    assert parse_unit_names("") == {}

    for invalid in ("bad_line", "1-999=客厅空调", "1-1="):
        with pytest.raises(ValueError):
            parse_unit_names(invalid)


def test_validate_host() -> None:
    assert validate_host(" 10.0.0.9 ") == "10.0.0.9"
    assert validate_host("192.0.2.10") == "192.0.2.10"
    assert validate_host("[fe80::1]") == "fe80::1"
    assert validate_host("[FE80:0000::1]") == "fe80::1"
    assert validate_host("vrf-gw.local") == "vrf-gw.local"

    for bad in (
        "",
        "   ",
        "http://10.0.0.9",
        "10.0.0.9:43708",
        "999.999.1.1",
        "bad host",
        "[127.0.0.1]",
        "[not-an-ip]",
    ):
        with pytest.raises(InvalidHostError):
            validate_host(bad)


def test_gw18_fan_vs_heartbeat_and_resync() -> None:
    # Gateway address 0x12 (18) + FN_FAN (0x34) shares prefix with HEARTBEAT_BYTES
    fan_frame = P.command(0x12, P.FN_FAN, 0x04, 1, 1)
    assert fan_frame[:2] == P.HEARTBEAT_BYTES

    reader = P.FrameReader(None)
    assert reader.feed(fan_frame[:2]) == []
    out = reader.feed(fan_frame[2:])
    assert len(out) == 1
    assert out[0].gateway == 0x12 and out[0].function == P.FN_FAN
    assert reader.heartbeats == 0 and reader.dropped == 0

    # Trailing 0x12 0x34 heartbeat resolves on resync without dropping bytes
    reader2 = P.FrameReader(None)
    assert reader2.feed(P.HEARTBEAT_BYTES) == []
    assert reader2.resync() == []
    assert reader2.heartbeats == 1 and reader2.dropped == 0 and reader2.pending == 0


def test_fault_frame_broadcast_echo_and_expect_uid() -> None:
    raw_fault = P.build(0, P.FN_STATUS, P.ST_FAULT, 1, b"\x01\x02E04\x00\x00\x00\x00\x00")
    frames, uid, dropped = P.decode_datagram(raw_fault, 0)
    assert uid is None and dropped == 0 and len(frames) == 1
    assert frames[0].statuses() == []
    assert frames[0].faults() == [P.UnitFault(1, 2, "E04")]

    # Multi-unit 7-byte broadcast control echo
    echo = P.build(1, P.FN_POWER, 1, 0xFF, b"\xff\xff")
    echo_frames = P.FrameReader(1).feed(echo)
    assert len(echo_frames) == 1
    assert echo_frames[0].addresses() == []

    # Decode a 16-byte datagram as UID only when expect_uid=True
    assert P.decode_datagram(_SAMPLE_UID, 0, expect_uid=True)[1] == _SAMPLE_UID.hex().upper()
    f_no, u_no, drop_no = P.decode_datagram(_SAMPLE_UID, 0, expect_uid=False)
    assert f_no == [] and u_no is None and drop_no == 16

    # Heartbeat followed immediately by a valid frame must not stall FrameReader
    reader_hb = P.FrameReader(None)
    power_cmd = P.command(1, P.FN_POWER, 1, 1, 1)
    hb_frames = reader_hb.feed(P.HEARTBEAT_BYTES + power_cmd)
    assert [f.raw for f in hb_frames] == [power_cmd]
    assert reader_hb.heartbeats == 1 and reader_hb.dropped == 0 and reader_hb.pending == 0

    # is_empty_status_frame recognizes 5-byte count==0 replies for probe validation
    empty_bus = bytes((2, P.FN_STATUS, P.ST_BUS, 0, (2 + P.FN_STATUS + P.ST_BUS) & 0xFF))
    assert P.is_empty_status_frame(empty_bus) == 2
    assert P.is_empty_status_frame(empty_bus, gateway=1) is None
    assert P.is_empty_status_frame(bytes((2, P.FN_STATUS, P.ST_BUS, 0, 0x00))) is None


def test_haif_hi32_capture_banner_and_offline_slot_decoding() -> None:
    capture = bytes.fromhex(
        "aa550e10001325240eaff2f44c59c32000f50000000000000000"
        "0150020400000100010100020100030161"
        "0150ff04"
        "0000001a010212000000"
        "0001001901020f000000"
        "0002001a040211000000"
        "0003001a010212000000"
        "14"
        "015001010101021a01021200000086"
    )
    reader = P.FrameReader(None)
    frames = reader.feed(capture)
    assert len(frames) == 3

    presence = frames[0].presence()
    assert [(p.addr, p.online) for p in presence] == [
        ((0, 0), P.ONLINE_OK),
        ((0, 1), P.ONLINE_OK),
        ((0, 2), P.ONLINE_OK),
        ((0, 3), P.ONLINE_OK),
    ]

    all_statuses = frames[1].statuses()
    assert [s.addr for s in all_statuses] == [(0, 0), (0, 1), (0, 2), (0, 3)]
    assert all(not s.is_offline for s in all_statuses)
    assert [(s.on, s.target, s.mode, s.room) for s in all_statuses] == [
        (False, 26, P.MODE_COOL, 18),
        (False, 25, P.MODE_COOL, 15),
        (False, 26, P.MODE_FAN_ONLY, 17),
        (False, 26, P.MODE_COOL, 18),
    ]

    empty_slot = frames[2].statuses()
    assert len(empty_slot) == 1
    assert empty_slot[0].addr == (1, 1)
    assert empty_slot[0].raw_power == P.ONLINE_OFF
    assert empty_slot[0].is_offline is True
    assert empty_slot[0].on is False


def test_fixed_query_frames_and_reader_buffer_shrink() -> None:
    for gw in (0, 1, 2):
        assert P.query_all(gw) is P.query_all(gw)
        assert P.query_bus(gw) is P.query_bus(gw)
        assert P.query_faults(gw) is P.query_faults(gw)

    for gw in (3, 127, 255):
        for builder, expected_head in (
            (P.query_all, (gw, P.FN_STATUS, P.ST_ALL, 0xFF, 0xFF, 0xFF)),
            (P.query_bus, (gw, P.FN_STATUS, P.ST_BUS, 0xFF, 0xFF, 0xFF)),
            (P.query_faults, (gw, P.FN_STATUS, P.ST_FAULT, 0xFF, 0xFF, 0xFF)),
        ):
            frame = builder(gw)
            assert len(frame) == 7
            assert tuple(frame[:6]) == expected_head
            assert frame[6] == (sum(expected_head) & 0xFF)

    reader = P.FrameReader(1)
    big = status_frame(1, P.ST_ALL, [FakeUnit(1, 1)] * 120)
    assert len(big) > 1200
    decoded = reader.feed(big)
    assert len(decoded) == 1
    assert len(decoded[0].statuses()) == 120
    assert reader.pending == 0
    assert reader._buf.__sizeof__() <= 256

    hb_reader = P.FrameReader(1)
    hb_reader._buf.extend(P.HEARTBEAT_BYTES + b"\x00" * 1024)
    del hb_reader._buf[2:]
    assert hb_reader._buf == P.HEARTBEAT_BYTES
    assert hb_reader.resync() == []
    assert hb_reader.heartbeats == 1
    assert hb_reader._buf.__sizeof__() <= 256


def test_cursor_scanner_banner_and_memoryview_datagrams() -> None:
    banner = b"\xaa\x55" + b"\x00" * 1500
    f1 = P.query_all(1)
    f2 = status_frame(1, P.ST_ONE, [FakeUnit(1, 1, on=1, room=25)])
    f3 = P.command(1, P.FN_TARGET, 24, 1, 1)
    stream = banner + P.HEARTBEAT_BYTES + f1 + f2 + P.HEARTBEAT_BYTES + f3
    reader = P.FrameReader(1)
    out = reader.feed(memoryview(stream))
    assert len(out) == 2
    assert out[0].statuses()[0].room == 25
    assert out[1].raw == f3
    assert reader.heartbeats == 2
    assert reader.dropped == len(banner)
    assert reader.pending == 0
    assert reader._buf.__sizeof__() <= 256

    frames_mv, uid_mv, drop_mv = P.decode_datagram(memoryview(f2), 1)
    assert len(frames_mv) == 1 and uid_mv is None and drop_mv == 0
    frames_ba, uid_ba, drop_ba = P.decode_datagram(bytearray(_SAMPLE_UID), 0, expect_uid=True)
    assert frames_ba == [] and uid_ba == _SAMPLE_UID.hex().upper() and drop_ba == 0


def test_builder_slow_paths_and_empty_payload() -> None:
    class _ByteEnum(IntEnum):
        GW = 1
        FN = P.FN_POWER
        IND = 2

    assert P.build(1, P.FN_STATUS, P.ST_ALL, 0) == b"\x01\x50\xff\x00\x50"
    with pytest.raises(P.ZhongHongProtocolError):
        P.build(1, P.FN_STATUS, P.ST_ALL, 256)
    with pytest.raises(P.ZhongHongProtocolError):
        P.query_all(256)
    with pytest.raises(P.ZhongHongProtocolError):
        P.command(1, P.FN_POWER, 1, 1, 256)

    assert P.command(_ByteEnum.GW, _ByteEnum.FN, 1, 1, _ByteEnum.IND) == P.command(
        1, P.FN_POWER, 1, 1, 2
    )
    assert P.query_all(_ByteEnum.GW) == P.query_all(1)
    status = P.FrameReader(1).feed(status_frame(1, P.ST_ALL, [FakeUnit(1, 1)]))[0]
    assert status.faults() == []


def test_heartbeat_head_and_scan_edge_cases() -> None:
    r = P.FrameReader(None)
    assert r.feed(b"\x12\x34\x00\x02") == [] and r.pending == 4

    r2 = P.FrameReader(None)
    assert r2.feed(P.HEARTBEAT_BYTES + b"\x00\x50\x02\x00\x52") == []
    assert r2.heartbeats == 1 and r2.pending == 0

    r3 = P.FrameReader(None)
    assert r3.feed(b"\x12\x34\x00\x50\x02\x01\x00") == [] and r3.pending == 7

    r4 = P.FrameReader(None)
    assert r4.feed(P.HEARTBEAT_BYTES + P.query_all(0)) == []
    assert r4.heartbeats == 1 and r4.pending == 0

    r5 = P.FrameReader(None)
    assert r5.feed(b"\x12\x34\x00\x31\x01\xff\x01\x01\x00" + b"\x00" * 95) == []
    assert r5.heartbeats == 1 and r5.dropped >= 7

    r6 = P.FrameReader(None)
    out = r6.feed(P.HEARTBEAT_BYTES + status_frame(0, P.ST_ONE, [FakeUnit(1, 1)]))
    assert len(out) == 1 and r6.heartbeats == 1 and r6.pending == 0

    for bad in (b"\x12\x34\x00\x50\x99\x01\x00\x00\x00", b"\x12\x34\x00\x02\x00\x01\x00\x00\x00"):
        rb = P.FrameReader(None)
        assert rb.feed(bad + b"\x00" * 160) == [] and rb.heartbeats == 1 and rb.dropped >= 7

    assert P.FrameReader(None).feed(b"\x12\x34\x01\x31\x01\x02\x01\x01\x00") == []
    assert P.FrameReader(None).feed(b"\x12\x34\x01\xff\xff") == []
    rhb = P.FrameReader(None)
    assert rhb.feed(b"\x12\x34\x01\xff\x00") == [] and rhb.heartbeats == 1 and rhb.pending == 3
    assert P.FrameReader(None).feed(b"\x12\x34\x01\x01\x01") == []

    re_ok = P.FrameReader(1)
    assert re_ok.feed(bytes((1, P.FN_STATUS, P.ST_BUS, 0, (1 + P.FN_STATUS + P.ST_BUS) & 0xFF))) == []
    assert re_ok.dropped == 0 and re_ok.pending == 0

    for raw_bad in (
        b"\x01\x50\x02\x00\x00",
        b"\x01\x50\xff\xff\xff\xff\x00",
        b"\x01\x31\x01\xff\x00\x00\x00",
        b"\x01\x31\x01\xff\xff\x00\x00",
        b"\x01\x31\x01\xff\xff\xff\x00",
    ):
        rbad = P.FrameReader(1)
        assert rbad.feed(raw_bad) == [] and rbad.dropped > 0

    rshort = P.FrameReader(1)
    assert rshort.feed(b"\x01\x31\x01\x02\x01\x01") == [] and rshort.pending == 6

    rbcast = P.FrameReader(1)
    bcast_out = rbcast.feed(P.build(1, P.FN_POWER, 1, 2, b"\xff\xff"))
    assert len(bcast_out) == 1 and bcast_out[0].addresses() == []


def test_datagram_fast_paths_and_naming_edges() -> None:
    assert P.is_empty_status_frame(b"\x01\x02\x03\x04\x05") is None
    assert P.decode_datagram(P.HEARTBEAT_BYTES) == ([], None, 0)
    empty_bus = bytes((1, P.FN_STATUS, P.ST_BUS, 0, (1 + P.FN_STATUS + P.ST_BUS) & 0xFF))
    assert P.decode_datagram(empty_bus, 1) == ([], None, 0)

    bad_status = bytearray(status_frame(1, P.ST_ONE, [FakeUnit(1, 1)]))
    bad_status[-1] ^= 0xFF
    assert P.decode_datagram(bytes(bad_status), 1) == ([], None, len(bad_status))

    bcast_ctl = P.build(1, P.FN_POWER, 1, 0xFF, b"\xff\xff")
    f_bcast, uid_b, drop_b = P.decode_datagram(bcast_ctl, 1)
    assert len(f_bcast) == 1 and uid_b is None and drop_b == 0 and f_bcast[0].addresses() == []

    multi_ctl = P.build(1, P.FN_POWER, 1, 2, b"\x01\x01\x01\x02")
    f_multi, uid_m, drop_m = P.decode_datagram(multi_ctl, 1)
    assert len(f_multi) == 1 and uid_m is None and drop_m == 0
    assert f_multi[0].addresses() == [(1, 1), (1, 2)]

    trail_hb = status_frame(1, P.ST_ONE, [FakeUnit(1, 1)]) + P.HEARTBEAT_BYTES
    f_thb, uid_t, drop_t = P.decode_datagram(trail_hb, None)
    assert len(f_thb) == 1 and uid_t is None and drop_t == 0

    for text, expected in (
        ("   ", None),
        ("Mac", "Mac"),
        ("Room 101", "Room 101"),
        ("AC", None),
        ("123空调", None),
        ("Living 1-1 AC", None),
        ("Living 1-2 Room", None),
    ):
        assert infer_suggested_area(text) == expected

    assert parse_unit_names({(1, 5): "客厅", "1-6": "   "}) == {(1, 5): "客厅"}
    for bad_map in ({"bad": "客厅"}, {(True, 1): "客厅"}, {"256-1": "客厅"}, {(1, 256): "客厅"}):
        with pytest.raises(ValueError):
            parse_unit_names(bad_map)
