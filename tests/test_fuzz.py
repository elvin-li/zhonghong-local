"""Deterministic Hypothesis property-based fuzz tests for ZhongHong codecs & helpers."""
from __future__ import annotations

from itertools import pairwise

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.zhonghong_local.const import infer_suggested_area, parse_unit_names
from custom_components.zhonghong_local.transport import (
    InvalidHostError,
    validate_host,
)
from custom_components.zhonghong_local.transport import (
    protocol as P,
)
from tests.fake_gateway import FakeUnit, bus_frame, fault_frame, status_frame

_FUZZ = settings(max_examples=60, deadline=None, derandomize=True, database=None)
_ZERO_PAD = b"\x00" * 640

_unit_st = st.builds(
    FakeUnit,
    outdoor=st.integers(0, 255),
    indoor=st.integers(0, 255),
    on=st.integers(0, 1),
    target=st.integers(P.TEMP_MIN, P.TEMP_MAX),
    mode=st.sampled_from(sorted(P.MODES)),
    fan=st.sampled_from(sorted(P.FANS)),
    room=st.integers(0, 255),
    error=st.integers(0, 255),
    swing=st.integers(0, 255),
    online=st.sampled_from((P.ONLINE_OK, P.ONLINE_OFF)),
    fault_text=st.sampled_from(("", "E04", "P12", "ABCDEF12")),
)


@given(
    gw=st.sampled_from([0, 1, 0x12, 255]),
    units=st.lists(_unit_st, min_size=1, max_size=6),
    fn=st.sampled_from(sorted(P.CONTROL_FUNCTIONS)),
    cuts=st.lists(st.integers(0, 180), max_size=24),
)
@_FUZZ
def test_frame_reader_arbitrary_chunking_round_trip(
    gw: int, units: list[FakeUnit], fn: int, cuts: list[int]
) -> None:
    ctl_val = 0x00 if fn == P.FN_FAN else 1
    f1 = bus_frame(gw, units)
    f2 = status_frame(gw, P.ST_ALL, units)
    f3 = fault_frame(gw, units)
    f4 = P.command(gw, fn, ctl_val, units[0].outdoor, units[0].indoor)
    f5 = P.build(gw, fn, ctl_val, 0xFF, b"\xff\xff")
    wire = P.HEARTBEAT_BYTES + P.query_all(gw) + f1 + P.HEARTBEAT_BYTES + f2 + f3 + f4 + f5
    wire_len = len(wire)
    pts = sorted({0, wire_len, *(c for c in cuts if c < wire_len)})
    reader = P.FrameReader(gw)
    got: list[P.Frame] = []
    for a, b in pairwise(pts):
        got.extend(reader.feed(wire[a:b]))
    assert [f.raw for f in got] == [f1, f2, f3, f4, f5]
    assert reader.pending == 0 and reader.dropped == 0


@given(
    gw=st.one_of(st.none(), st.integers(0, 255)),
    chunks=st.lists(st.one_of(st.binary(max_size=180), st.just(None)), max_size=20),
)
@_FUZZ
def test_frame_reader_arbitrary_bytes_and_bounds(
    gw: int | None, chunks: list[bytes | None]
) -> None:
    reader = P.FrameReader(gw)
    total_in = 0
    out: list[P.Frame] = []
    for item in chunks:
        if item is None:
            out.extend(reader.resync())
        else:
            total_in += len(item)
            out.extend(reader.feed(item))
        assert 0 <= reader.pending <= P.MAX_FRAME
    assert sum(len(f.raw) for f in out) + reader.dropped + reader.pending <= total_in
    for f in out:
        assert f.count >= 1
        assert ((sum(f.raw) - f.raw[-1]) & 0xFF) == f.raw[-1]
        if gw is not None:
            assert f.gateway == gw


@given(
    data=st.one_of(
        st.binary(max_size=200),
        st.binary(min_size=16, max_size=16),
        st.builds(lambda head, n: head + _ZERO_PAD[:n], st.binary(max_size=64), st.integers(550, 640)),
    ),
    gw=st.one_of(st.none(), st.integers(0, 255)),
    expect_uid=st.booleans(),
)
@_FUZZ
def test_decode_datagram_invariants(
    data: bytes, gw: int | None, expect_uid: bool
) -> None:
    frames, uid, dropped = P.decode_datagram(data, gw, expect_uid=expect_uid)
    if uid is not None:
        assert expect_uid and len(data) == P.GW_UID_LEN and frames == [] and dropped == 0
        assert len(uid) == 32
    else:
        assert 0 <= dropped <= len(data)
        assert sum(len(f.raw) for f in frames) + dropped <= len(data)
        for f in frames:
            assert ((sum(f.raw) - f.raw[-1]) & 0xFF) == f.raw[-1]


@given(raw=st.text(max_size=40))
@_FUZZ
def test_naming_and_host_validation_never_crash(raw: str) -> None:
    area = infer_suggested_area(raw)
    assert area is None or isinstance(area, str)
    try:
        parsed = parse_unit_names(raw)
        assert isinstance(parsed, dict)
    except ValueError:
        pass
    try:
        normalized = validate_host(raw)
        assert isinstance(normalized, str) and len(normalized) > 0
    except InvalidHostError:
        pass
