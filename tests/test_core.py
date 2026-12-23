"""核心逻辑测试：帧编解码、校验、流式拆包、导航精度与 CSV 导出。"""
from __future__ import annotations

import csv
import io
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from navhost.demo import DemoNavigator, make_demo_protocol
from navhost.models import (
    FRAME_PART_ORDER,
    ConditionalGroup,
    FieldDef,
    FrameDef,
    ProtocolDef,
    ProtocolError,
    RepeatGroup,
    SubFrameDef,
    repeat_value_key,
    subframe_value_key,
    field_layouts,
    parse_bit_spec,
    parse_hex_bytes,
    parse_value_map,
)
from navhost.navigation import (
    NavigationAnalyzer,
    ReferencePosition,
    ecef_to_geodetic,
    geodetic_to_ecef,
    geodetic_to_enu,
)
from navhost.protocol import (
    StreamDecoder,
    compute_checksum,
    decode_single_frame,
    encode_frame,
    format_physical,
)
from navhost.storage import export_navigation_csv, export_records_csv


def make_frame(**kwargs) -> FrameDef:
    base = dict(
        name="测试帧",
        direction="recv",
        byteorder="little",
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=1,
        checksum_algo="crc32",
        checksum_scope="header_payload",
        tail_hex="0D 0A",
        fields=[
            FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat"),
            FieldDef("lon", "经度", "int32", 1e-7, "°", "lon"),
            FieldDef("alt", "高度", "int16", 0.1, "m", "alt"),
            FieldDef("speed", "速度", "float32", 1.0, "m/s", "speed"),
            FieldDef("heading", "航向", "uint16", 0.01, "°", "heading"),
        ],
    )
    base.update(kwargs)
    return FrameDef(**base)


def make_protocol(**kwargs) -> ProtocolDef:
    return ProtocolDef(name="测试协议", frames=[make_frame(**kwargs)])


def sample_values() -> dict[str, float]:
    return {
        "lat": 30.5280039,
        "lon": 114.3520123,
        "alt": 32.8,
        "speed": 7.5,
        "heading": 123.45,
    }


def test_checksum_standard_vectors():
    data = b"123456789"
    assert compute_checksum("none", data) == b""
    assert compute_checksum("sum8", data) == bytes([sum(data) & 0xFF])
    xor = 0
    for b in data:
        xor ^= b
    assert compute_checksum("xor8", data) == bytes([xor])
    assert compute_checksum("crc16_modbus", data) == bytes.fromhex("374B")
    assert compute_checksum("crc16_ccitt", data) == bytes.fromhex("29B1")
    assert compute_checksum("crc32", data) == bytes.fromhex("CBF43926")
    with pytest.raises(ProtocolError):
        compute_checksum("unknown", data)


@pytest.mark.parametrize("byteorder", ["little", "big"])
def test_encode_decode_roundtrip(byteorder):
    frame = make_frame(byteorder=byteorder)
    protocol = ProtocolDef(name="测试协议", frames=[frame])
    raw = encode_frame(frame, sample_values())
    assert len(raw) == frame.frame_size == 2 + 2 + 1 + (4 + 4 + 2 + 4 + 2) + 4 + 2
    result = decode_single_frame(protocol, raw, timestamp=123.0)
    assert result.frame_name == frame.name
    assert result.direction == "recv"
    assert result.frame_id == 1
    assert result.checksum_ok
    assert result.raw == raw
    values = result.values
    assert values["lat"] == pytest.approx(30.5280039, abs=1e-7)
    assert values["lon"] == pytest.approx(114.3520123, abs=1e-7)
    assert values["alt"] == pytest.approx(32.8, abs=1e-9)
    assert values["speed"] == pytest.approx(7.5, abs=1e-6)
    assert values["heading"] == pytest.approx(123.45, abs=1e-9)
    assert result.value_by_role("lat") == pytest.approx(30.5280039, abs=1e-7)
    assert result.value_by_role("none") is None
    assert "纬度" in result.summary()


def test_float64_and_negative_values_roundtrip():
    frame = FrameDef(
        name="双精度帧",
        byteorder="big",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="",
        fields=[
            FieldDef("temp", "温度", "float64", 1.0, "℃"),
            FieldDef("vx", "速度", "int16", 0.001, "m/s"),
            FieldDef("mode", "模式", "uint8", 1.0, ""),
        ],
    )
    protocol = ProtocolDef(name="测试", frames=[frame])
    values = {"temp": -12.3456789, "vx": -3.217, "mode": 7}
    raw = encode_frame(frame, values)
    result = decode_single_frame(protocol, raw)
    assert result.values["temp"] == pytest.approx(-12.3456789, abs=1e-9)
    assert result.values["vx"] == pytest.approx(-3.217, abs=1e-9)
    assert result.values["mode"] == 7.0


@pytest.mark.parametrize("mode", ["payload", "id_payload", "total"])
def test_length_modes_and_checksum_scopes(mode):
    for scope in ("payload", "id_payload", "header_payload"):
        for algo, cs_size in (
            ("none", 0),
            ("sum8", 1),
            ("xor8", 1),
            ("crc16_modbus", 2),
            ("crc16_ccitt", 2),
            ("crc32", 4),
        ):
            frame = make_frame(
                name=f"帧-{mode}-{scope}-{algo}",
                length_mode=mode,
                checksum_algo=algo,
                checksum_scope=scope,
            )
            protocol = ProtocolDef(name="测试", frames=[frame])
            raw = encode_frame(frame, sample_values())
            payload_size = frame.payload_size
            expected_length = {
                "payload": payload_size,
                "id_payload": payload_size + 1,
                "total": len(raw),
            }[mode]
            declared = int.from_bytes(raw[2:4], "little")
            assert declared == expected_length
            assert len(raw) == frame.frame_size
            result = decode_single_frame(protocol, raw)
            assert result.values["lat"] == pytest.approx(30.5280039, abs=1e-7)


def test_no_header_no_tail_zero_id():
    frame = FrameDef(
        name="裸数据帧",
        header_hex="",
        tail_hex="",
        length_bytes=1,
        id_bytes=0,
        length_mode="payload",
        checksum_algo="none",
        fields=[FieldDef("value", "数值", "uint16", 1.0)],
    )
    protocol = ProtocolDef(name="测试", frames=[frame])
    raw = encode_frame(frame, {"value": 513})
    assert raw == bytes([2, 0x01, 0x02])
    result = decode_single_frame(protocol, raw)
    assert result.values["value"] == 513


def test_fixed_length_frame_without_length_field():
    frame = make_frame(
        name="定长帧",
        length_bytes=0,
        checksum_algo="crc16_ccitt",
        checksum_scope="payload",
    )
    protocol = ProtocolDef(name="测试", frames=[frame])
    raw = encode_frame(frame, sample_values())
    result = decode_single_frame(protocol, raw)
    assert result.values["speed"] == pytest.approx(7.5)


def test_validation_errors():
    frame = make_frame()
    frame.fields[1].name = "lat"
    with pytest.raises(ProtocolError, match="字段名重复"):
        frame.validate()

    frame = make_frame()
    frame.fields[1].role = "lat"
    with pytest.raises(ProtocolError, match="语义角色重复"):
        frame.validate()

    frame = make_frame()
    frame.fields[0].scale = 0
    with pytest.raises(ProtocolError, match="比例因子"):
        frame.validate()

    frame = make_frame(id_bytes=1, id_value=256)
    with pytest.raises(ProtocolError, match="帧 ID 超出"):
        frame.validate()

    frame = make_frame()
    values = sample_values()
    del values["lat"]
    with pytest.raises(ProtocolError, match="缺少字段值"):
        encode_frame(frame, values)

    values = sample_values()
    values["heading"] = 1000.0  # uint16 * 0.01 最大 655.35
    with pytest.raises(ProtocolError, match="超出"):
        encode_frame(frame, values)


def test_decode_rejects_bad_checksum_and_tail():
    protocol = make_protocol()
    raw = bytearray(encode_frame(protocol.frames[0], sample_values()))
    raw[-5] ^= 0xFF  # 破坏校验前的最后一字节（帧尾前）
    with pytest.raises(ProtocolError, match="校验失败|帧长|帧尾"):
        decode_single_frame(protocol, bytes(raw))

    raw = bytearray(encode_frame(protocol.frames[0], sample_values()))
    raw[-1] = 0x00  # 破坏帧尾
    with pytest.raises(ProtocolError):
        decode_single_frame(protocol, bytes(raw))


def test_stream_decoder_sticky_and_split_packets():
    protocol = make_protocol()
    frame = protocol.frames[0]
    raw1 = encode_frame(frame, sample_values())
    vals2 = sample_values()
    vals2["lat"] = 30.529
    raw2 = encode_frame(frame, vals2)
    decoder = StreamDecoder(protocol)

    # 逐字节喂入，验证拆包
    frames = []
    errors = []
    for b in raw1:
        got, errs = decoder.feed(bytes([b]), timestamp=10.0)
        frames.extend(got)
        errors.extend(errs)
    assert len(frames) == 1
    assert errors == []
    assert not decoder.buffered_bytes

    # 粘包
    got, errs = decoder.feed(raw1 + raw2)
    assert [round(r.values["lat"], 4) for r in got] == [30.528, 30.529]
    assert errs == []
    assert decoder.frames_ok == 3
    assert decoder.frames_bad == 0


def test_stream_decoder_noise_and_bad_frame_resync():
    protocol = make_protocol()
    frame = protocol.frames[0]
    good = encode_frame(frame, sample_values())
    bad = bytearray(good)
    bad[-6] ^= 0x55  # 破坏校验字节
    decoder = StreamDecoder(protocol)

    got, errs = decoder.feed(b"\x00\x11\x22" + good + bytes(bad) + good)
    assert len(got) == 2
    assert len(errs) == 1
    assert "校验失败" in errs[0].message
    assert decoder.frames_ok == 2
    assert decoder.frames_bad == 1
    assert decoder.discarded_bytes > 0
    assert decoder.buffered_bytes == 0


def test_stream_decoder_multiple_rx_frames():
    protocol = make_demo_protocol()
    nav = protocol.rx_frames[0]
    att = protocol.rx_frames[1]
    demo = DemoNavigator(protocol)
    decoder = StreamDecoder(protocol)
    result_frames = []
    for _ in range(10):
        chunk = b"".join(demo.next_frames())
        got, errs = decoder.feed(chunk)
        assert errs == []
        result_frames.extend(got)
    names = {r.frame_name for r in result_frames}
    assert nav.name in names
    assert att.name in names
    assert len(result_frames) == 12


def test_format_physical():
    fd_int = FieldDef("alt", "高度", "int16", 0.1, "m")
    assert format_physical(fd_int, 32.8) == "32.8"
    fd_lat = FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat")
    assert format_physical(fd_lat, 30.5280039) == "30.5280039"
    fd_float = FieldDef("v", "值", "float32", 1.0)
    assert format_physical(fd_float, 7.5) == "7.5"
    assert format_physical(fd_float, float("nan")) == "NaN"


def test_navigation_enu_and_metrics():
    e, n, u = geodetic_to_enu(30.528, 114.352, 100.0, 30.528, 114.352, 90.0)
    assert e == pytest.approx(0.0, abs=1e-9)
    assert n == pytest.approx(0.0, abs=1e-9)
    assert u == pytest.approx(10.0)

    origin_lat, origin_lon = 30.0, 114.0
    e2, n2, u2 = geodetic_to_enu(
        origin_lat + 0.001,
        origin_lon + 0.001,
        20.0,
        origin_lat,
        origin_lon,
        10.0,
    )
    expected_n = math.radians(0.001) * 6378137.0
    expected_e = expected_n * math.cos(math.radians(origin_lat))
    assert n2 == pytest.approx(expected_n, abs=1e-6)
    assert e2 == pytest.approx(expected_e, abs=1e-6)
    assert u2 == pytest.approx(10.0)


def _nav_result(protocol: ProtocolDef, lat, lon, alt, ref_lat, ref_lon, ref_alt, ts: float):
    frame = protocol.rx_frames[0]
    values = {
        "lat": lat,
        "lon": lon,
        "alt": alt,
        "speed": 5.0,
        "heading": 90.0,
        "ref_lat": ref_lat,
        "ref_lon": ref_lon,
        "ref_alt": ref_alt,
        "accuracy_h": 1.0,
    }
    raw = encode_frame(frame, values)
    return decode_single_frame(protocol, raw, timestamp=ts)


def test_navigation_analyzer_metrics():
    protocol = make_demo_protocol()
    analyzer = NavigationAnalyzer()
    # 参考点始终为 (30, 114, 50)，实测点沿北向偏差 3m、垂直偏差 4m、东向偏差 0
    dlat_3m = math.degrees(3.0 / 6378137.0)
    dlat_1m = math.degrees(1.0 / 6378137.0)
    samples = [
        _nav_result(protocol, 30.0 + dlat_3m, 114.0, 54.0, 30.0, 114.0, 50.0, 1.0),
        _nav_result(protocol, 30.0 + dlat_1m, 114.0, 50.0, 30.0, 114.0, 50.0, 2.0),
    ]
    for raw in samples:
        assert analyzer.add(raw) is not None
    m = analyzer.metrics()
    assert m.total == 2
    assert m.with_ref == 2
    expected_rms_h = math.sqrt((3.0**2 + 1.0**2) / 2)
    # 经纬度按 1e-7° 量化（约 1.1 cm），因此留出量化误差容差
    assert m.rms_h == pytest.approx(expected_rms_h, abs=0.02)
    assert m.max_h == pytest.approx(3.0, abs=0.02)
    assert m.mean_h == pytest.approx(2.0, abs=0.02)
    assert m.bias_n == pytest.approx(2.0, abs=0.02)
    assert m.bias_e == pytest.approx(0.0, abs=1e-6)
    assert m.rms_e == pytest.approx(0.0, abs=1e-6)
    assert m.rms_v == pytest.approx(math.sqrt((4.0**2 + 0.0**2) / 2), abs=1e-4)
    assert m.rms_3d == pytest.approx(math.sqrt((5.0**2 + 1.0**2) / 2), abs=0.02)
    assert m.cep50 == pytest.approx(2.0, abs=0.02)
    assert m.cep95 == pytest.approx(2.9, abs=0.03)
    assert analyzer.origin_from_reference is True
    assert analyzer.origin[0] == pytest.approx(30.0)
    assert analyzer.samples[0].err_up == pytest.approx(4.0, abs=1e-4)

    # 无参考字段的帧不产生误差指标
    plain = ProtocolDef(
        name="无参考",
        frames=[
            FrameDef(
                name="位置帧",
                fields=[
                    FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat"),
                    FieldDef("lon", "经度", "int32", 1e-7, "°", "lon"),
                ],
            )
        ],
    )
    a2 = NavigationAnalyzer()
    raw = encode_frame(plain.frames[0], {"lat": 30.5, "lon": 114.3})
    assert a2.add(decode_single_frame(plain, raw)) is not None
    m2 = a2.metrics()
    assert m2.total == 1 and m2.with_ref == 0
    assert m2.rms_h is None and m2.cep50 is None


def test_navigation_analyzer_ignores_invalid_coordinates():
    protocol = make_demo_protocol()
    analyzer = NavigationAnalyzer()
    bad = _nav_result(protocol, 95.0, 114.0, 10.0, 30.0, 114.0, 10.0, 1.0)
    assert analyzer.add(bad) is None
    assert analyzer.metrics().total == 0


def _plain_nav_protocol() -> ProtocolDef:
    return ProtocolDef(
        name="无参考导航",
        frames=[
            FrameDef(
                name="位置帧",
                fields=[
                    FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat"),
                    FieldDef("lon", "经度", "int32", 1e-7, "°", "lon"),
                    FieldDef("alt", "海拔", "int16", 0.1, "m", "alt"),
                    FieldDef("speed", "速度", "uint16", 0.01, "m/s", "speed"),
                ],
            )
        ],
    )


def test_reference_position_formats_and_ecef_roundtrip():
    lat, lon, alt = 30.528, 114.352, 32.8
    x, y, z = geodetic_to_ecef(lat, lon, alt)
    ref_deg = ReferencePosition.from_values("deg", lat, lon, alt)
    assert ref_deg.xyz == pytest.approx((x, y, z))
    ref_xyz = ReferencePosition.from_values("xyz", x, y, z)
    assert ref_xyz.lat == pytest.approx(lat, abs=1e-9)
    assert ref_xyz.lon == pytest.approx(lon, abs=1e-9)
    assert ref_xyz.alt == pytest.approx(alt, abs=1e-6)
    assert ref_xyz.source_format == "xyz"

    ref_rad = ReferencePosition.from_values("rad", math.radians(lat), math.radians(lon), alt)
    assert ref_rad.lat == pytest.approx(lat, abs=1e-9)
    assert ref_rad.lon == pytest.approx(lon, abs=1e-9)
    assert ref_rad.lat_rad == pytest.approx(math.radians(lat), abs=1e-12)
    assert ref_rad.source_format == "rad"

    lat2, lon2, alt2 = ecef_to_geodetic(x, y, z)
    assert (lat2, lon2, alt2) == pytest.approx((lat, lon, alt), abs=1e-8)

    with pytest.raises(ValueError):
        ReferencePosition.from_values("deg", 91.0, 114.0, 0.0)
    with pytest.raises(ValueError):
        ReferencePosition.from_values("rad", 2.0, 0.0, 0.0)
    with pytest.raises(ValueError):
        ReferencePosition.from_values("xyz", float("nan"), 0.0, 0.0)
    with pytest.raises(ValueError):
        ReferencePosition.from_values("bad", 0.0, 0.0, 0.0)


def test_manual_reference_recomputes_and_values_output_without_reference(tmp_path):
    protocol = _plain_nav_protocol()
    frame = protocol.rx_frames[0]
    dlat_3m = math.degrees(3.0 / 6378137.0)
    raw = encode_frame(
        frame,
        {"lat": 30.0 + dlat_3m, "lon": 114.0, "alt": 54.0, "speed": 3.0},
    )
    result = decode_single_frame(protocol, raw, timestamp=1.0)
    analyzer = NavigationAnalyzer()
    sample = analyzer.add(result)
    assert sample is not None
    # 无参考值：参考与误差列留空，但经纬高、弧度、XYZ、ENU 与速度仍全部输出
    assert sample.has_ref is False and sample.ref_source == "none"
    assert sample.lat == pytest.approx(30.0 + dlat_3m, abs=1e-7)
    assert sample.lat_rad == pytest.approx(math.radians(sample.lat))
    assert sample.lon_rad == pytest.approx(math.radians(114.0))
    expected_xyz = geodetic_to_ecef(sample.lat, sample.lon, 54.0)
    assert (sample.x, sample.y, sample.z) == pytest.approx(expected_xyz)
    assert sample.east == pytest.approx(0.0, abs=1e-6)
    assert sample.north == pytest.approx(0.0, abs=1e-6)
    assert sample.up == pytest.approx(0.0, abs=1e-9)
    assert sample.err_h is None and sample.ref_x is None
    m0 = analyzer.metrics()
    assert m0.total == 1 and m0.with_ref == 0 and m0.rms_h is None

    # 弧度制手动参考（30°, 114°, 50 m）：重算误差，原有样本全部保留
    analyzer.set_manual_reference(
        ReferencePosition.from_values("rad", math.radians(30.0), math.radians(114.0), 50.0)
    )
    assert sample.has_ref is True and sample.ref_source == "manual"
    assert sample.ref_lat == pytest.approx(30.0)
    assert sample.ref_lon == pytest.approx(114.0)
    assert sample.err_north == pytest.approx(3.0, abs=0.02)
    assert sample.err_h == pytest.approx(3.0, abs=0.02)
    assert sample.err_up == pytest.approx(4.0, abs=1e-4)
    assert sample.err_3d == pytest.approx(5.0, abs=0.02)
    assert sample.ref_x == pytest.approx(geodetic_to_ecef(30.0, 114.0, 50.0)[0])
    assert analyzer.origin_from_reference is True
    m1 = analyzer.metrics()
    assert m1.with_ref == 1
    assert m1.rms_h == pytest.approx(3.0, abs=0.02)
    assert m1.rms_v == pytest.approx(4.0, abs=1e-4)

    # XYZ 手动参考同样生效（与经纬高参考等价）
    x, y, z = geodetic_to_ecef(30.0, 114.0, 50.0)
    analyzer.set_manual_reference(ReferencePosition.from_values("xyz", x, y, z))
    assert sample.err_h == pytest.approx(3.0, abs=0.02)
    assert analyzer.manual_reference is not None
    assert analyzer.manual_reference.source_format == "xyz"

    # 清除参考：回到无参考状态，但所有定位值与 XYZ 仍然保留
    analyzer.set_manual_reference(None)
    assert sample.has_ref is False and sample.ref_source == "none"
    assert sample.ref_lat is None and sample.err_h is None
    assert (sample.x, sample.y, sample.z) == pytest.approx(expected_xyz)
    assert sample.lat == pytest.approx(30.0 + dlat_3m, abs=1e-7)
    assert analyzer.metrics().with_ref == 0

    # 无参考样本导出 CSV 仍输出所有可用值，参考/误差列留空
    target = tmp_path / "no_ref.csv"
    assert export_navigation_csv(target, analyzer.samples) == 1
    text = target.read_bytes().decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    assert reader.fieldnames is not None
    for column in ("纬度(deg)", "纬度(rad)", "经度(rad)", "X-ECEF(m)", "Y-ECEF(m)", "Z-ECEF(m)"):
        assert column in reader.fieldnames
    row = next(reader)
    assert row["纬度(deg)"] == f"{sample.lat:.8f}"
    assert row["纬度(rad)"] != "" and row["经度(rad)"] != ""
    assert row["X-ECEF(m)"] != "" and row["Z-ECEF(m)"] != ""
    assert row["参考纬度(deg)"] == "" and row["参考来源"] == ""
    assert row["东向误差(m)"] == "" and row["水平误差(m)"] == ""


def test_manual_reference_overrides_frame_reference_and_restores():
    protocol = make_demo_protocol()
    analyzer = NavigationAnalyzer()
    dlat_3m = math.degrees(3.0 / 6378137.0)
    analyzer.add(_nav_result(protocol, 30.0 + dlat_3m, 114.0, 54.0, 30.0, 114.0, 50.0, 1.0))
    sample = analyzer.samples[0]
    assert sample.ref_source == "frame"
    assert sample.err_h == pytest.approx(3.0, abs=0.02)
    assert sample.err_up == pytest.approx(4.0, abs=1e-4)

    analyzer.set_manual_reference(ReferencePosition.from_values("deg", 30.0, 114.0, 54.0))
    assert sample.ref_source == "manual"
    assert sample.err_h == pytest.approx(3.0, abs=0.02)
    assert sample.err_up == pytest.approx(0.0, abs=1e-6)
    assert sample.err_3d == pytest.approx(3.0, abs=0.02)

    analyzer.set_manual_reference(None)
    assert sample.ref_source == "frame"
    assert sample.ref_lat == pytest.approx(30.0)
    assert sample.ref_alt == pytest.approx(50.0)
    assert sample.err_up == pytest.approx(4.0, abs=1e-4)
    assert analyzer.metrics().with_ref == 1


def test_demo_navigator_and_demo_protocol():
    protocol = make_demo_protocol()
    assert len(protocol.rx_frames) == 2
    assert len(protocol.tx_frames) == 1
    demo = DemoNavigator(protocol)
    analyzer = NavigationAnalyzer()
    decoder = StreamDecoder(protocol)
    frames = []
    for i in range(120):
        chunk = b"".join(demo.next_frames())
        got, errs = decoder.feed(chunk, timestamp=float(i))
        assert errs == []
        frames.extend(got)
        for r in got:
            analyzer.add(r)
    assert len(frames) == 120 + 24  # 每 5 周期附带一帧姿态
    assert decoder.frames_bad == 0
    m = analyzer.metrics()
    assert m.total == 120
    assert m.with_ref == 120
    assert m.rms_h is not None and 0.0 < m.rms_h < 5.0
    assert m.rms_v is not None and m.rms_v < 5.0
    assert m.cep95 is not None and m.cep95 < 8.0


def test_protocol_save_load_roundtrip(tmp_path):
    protocol = make_demo_protocol()
    path = tmp_path / "demo.json"
    protocol.save(path)
    loaded = ProtocolDef.load(path)
    assert loaded.name == protocol.name
    assert len(loaded.frames) == len(protocol.frames)
    for a, b in zip(protocol.frames, loaded.frames):
        assert a.to_dict() == b.to_dict()


def test_csv_exports(tmp_path):
    protocol = make_demo_protocol()
    analyzer = NavigationAnalyzer()
    records = []
    demo = DemoNavigator(protocol)
    for i in range(6):
        raw = b"".join(demo.next_frames())
        got = []
        decoder = StreamDecoder(protocol)
        got, errs = decoder.feed(raw, timestamp=float(i))
        assert errs == []
        for r in got:
            records.append(r)
            if r.direction == "recv":
                analyzer.add(r)
    assert records
    records_path = tmp_path / "records.csv"
    count = export_records_csv(records_path, records)
    assert count == len(records)
    content = records_path.read_bytes()
    assert content.startswith(b"\xef\xbb\xbf")
    text = content.decode("utf-8-sig")
    assert "时间" in text.splitlines()[0]
    assert protocol.rx_frames[0].name in text

    nav_path = tmp_path / "nav.csv"
    nav_count = export_navigation_csv(nav_path, analyzer.samples)
    assert nav_count == len(analyzer.samples)
    nav_text = nav_path.read_bytes().decode("utf-8-sig")
    assert nav_text.startswith("序号") or "序号" in nav_text.splitlines()[0]
    assert len(nav_text.strip().splitlines()) == nav_count + 1


# ---------------------------------------------------------------------------
# 帧长 / 校验范围的任意片段组合
# ---------------------------------------------------------------------------

def test_length_and_checksum_parts_arbitrary_combination():
    frame = FrameDef(
        name="组合口径帧",
        header_hex="EB 90",
        length_bytes=1,
        length_parts=["header", "length", "id", "payload"],
        id_bytes=1,
        id_value=7,
        checksum_algo="sum8",
        checksum_parts=["length", "id", "payload", "checksum", "tail"],
        tail_hex="0D 0A",
        fields=[FieldDef("value", "数值", "uint16", 1.0, "", "none")],
    )
    frame.validate()
    values = {"value": 0x1234}
    raw = encode_frame(frame, values)
    # 帧头(2) + 帧长(1) + ID(1) + 内容(2) + 校验(1) + 帧尾(2) = 9
    assert len(raw) == 9
    # 帧长字段口径 = 帧头 + 帧长 + ID + 内容 = 2+1+1+2 = 6
    assert raw[2] == 6
    # 校验口径 = 帧长 + ID + 内容 + 校验(0x00 占位) + 帧尾
    checksum_source = raw[2:6] + b"\x00" + raw[7:9]
    assert raw[6] == sum(checksum_source) & 0xFF

    protocol = ProtocolDef("组合协议", "", [frame])
    result = decode_single_frame(protocol, raw)
    assert result.checksum_ok is True
    assert result.values["value"] == pytest.approx(0x1234)

    # 修改校验字段会破坏校验（验证确实把校验自身以 0 占位参与）
    bad = bytearray(raw)
    bad[6] = (bad[6] + 1) & 0xFF
    with pytest.raises(ProtocolError):
        decode_single_frame(protocol, bytes(bad))

    # 重同步流程也能解析组合口径
    decoder = StreamDecoder(protocol)
    got, errs = decoder.feed(b"\x00\xEB\x90" + raw)
    assert len(got) == 1 and got[0].values["value"] == pytest.approx(0x1234)


def test_length_parts_without_payload_uses_fixed_payload():
    frame = FrameDef(
        name="定长内容帧",
        header_hex="AA",
        length_bytes=1,
        length_parts=["header", "tail"],
        id_bytes=0,
        checksum_algo="none",
        tail_hex="55",
        fields=[FieldDef("a", dtype="uint8", scale=1.0)],
    )
    frame.validate()
    raw = encode_frame(frame, {"a": 3})
    assert raw == bytes([0xAA, 2, 3, 0x55])
    protocol = ProtocolDef("定长内容协议", "", [frame])
    parsed = decode_single_frame(protocol, raw)
    assert parsed.values["a"] == 3
    # 帧长字段值错误时不能解析
    with pytest.raises(ProtocolError):
        decode_single_frame(protocol, bytes([0xAA, 9, 3, 0x55]))


def test_legacy_length_mode_and_scope_still_decode():
    legacy = {
        "name": "旧协议帧",
        "direction": "recv",
        "byteorder": "little",
        "header_hex": "AA 55",
        "length_bytes": 1,
        "length_mode": "total",
        "id_bytes": 1,
        "id_value": 2,
        "checksum_algo": "sum8",
        "checksum_scope": "id_payload",
        "tail_hex": "0D 0A",
        "fields": [{"name": "a", "dtype": "uint16", "scale": 1, "unit": "", "label": "", "role": "none"}],
    }
    frame = FrameDef.from_dict(legacy)
    assert frame.effective_length_parts() == list(FRAME_PART_ORDER)
    assert frame.effective_checksum_parts() == ["id", "payload"]
    raw = encode_frame(frame, {"a": 0x0102})
    assert raw[2] == len(raw)
    parsed = decode_single_frame(ProtocolDef("旧协议", "", [frame]), raw)
    assert parsed.values["a"] == 0x0102
    assert parsed.checksum_ok is True


# ---------------------------------------------------------------------------
# 字节内位域与取值含义
# ---------------------------------------------------------------------------

def test_bitfield_groups_signed_values_and_meanings():
    frame = FrameDef(
        name="位域帧",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[
            FieldDef("mode", "工作模式", "uint8", 1.0, "", "none", 0, 2, {"0": "待机", "1": "定位", "2": "定向"}),
            FieldDef("valid", "有效标志", "uint8", 1.0, "", "none", 2, 1),
            FieldDef("reserved", "保留", "uint8", 1.0, "", "none", 3, 5),
            FieldDef("alt", "高度", "int16", 0.1, "m", "alt"),
            FieldDef("flags", "标志", "uint8", 1.0, "", "none", 0, 4),
            FieldDef("temp", "温度偏移", "int8", 1.0, "°C", "none", 4, 4),
        ],
    )
    frame.validate()
    layouts, total = field_layouts(frame.fields)
    assert total == 4
    assert frame.payload_size == 4
    assert layouts[0].byte_offset == 0 and layouts[0].byte_size == 1
    assert layouts[3].byte_offset == 1 and layouts[3].byte_size == 2
    assert layouts[4].byte_offset == 3 and layouts[4].byte_size == 1

    raw = encode_frame(frame, {"mode": 2, "valid": 1, "reserved": 0b10101, "alt": 123.4, "flags": 9, "temp": -3})
    # AA + 帧内容(4)
    assert len(raw) == 5
    # 组 1: mode=10b(bit0-1), valid=1(bit2), reserved=10101b(bit3-7)
    assert raw[1] == ((0b10101 << 3) | (1 << 2) | 2) & 0xFF
    # alt = 1234 = 0x04D2 小端  D2 04
    assert raw[2:4] == bytes([0xD2, 0x04])
    # 组 2: flags=9, temp=-3(4 位补码 1101)
    assert raw[4] == (0xD << 4) | 9

    parsed = decode_single_frame(ProtocolDef("位域协议", "", [frame]), raw)
    assert parsed.values["mode"] == 2
    assert parsed.values["valid"] == 1
    assert parsed.values["reserved"] == 0b10101
    assert parsed.values["alt"] == pytest.approx(123.4)
    assert parsed.values["flags"] == 9
    assert parsed.values["temp"] == -3
    by_name = {fv.name: fv for fv in parsed.field_values}
    assert by_name["mode"].meaning == "定向"
    assert by_name["mode"].bit_offset == 0 and by_name["mode"].bit_width == 2
    assert by_name["temp"].raw_value == -3
    assert by_name["temp"].meaning == ""

    # 超出位宽范围报错
    with pytest.raises(ProtocolError):
        encode_frame(frame, {"mode": 4, "valid": 1, "reserved": 0, "alt": 0, "flags": 0, "temp": 0})


def test_bitfield_validation_and_parsers():
    with pytest.raises(ProtocolError):
        field_layouts([
            FieldDef("a", dtype="uint8", bit_offset=0, bit_width=4),
            FieldDef("b", dtype="uint8", bit_offset=3, bit_width=4),
        ])
    with pytest.raises(ProtocolError):
        FieldDef("f", dtype="float32", bit_offset=0, bit_width=2).validate(0)
    with pytest.raises(ProtocolError):
        FieldDef("a", dtype="uint8", bit_offset=0, bit_width=2, value_map={"5": "越界"}).validate(0)
    assert parse_bit_spec("") == (0, 0)
    assert parse_bit_spec("3:2") == (3, 2)
    with pytest.raises(ProtocolError):
        parse_bit_spec("abc")
    assert parse_value_map("0=待机, 1=定位；0x2=定向") == {"0": "待机", "1": "定位", "2": "定向"}
    with pytest.raises(ProtocolError):
        parse_value_map("待机")


def test_protocol_file_roundtrip_custom_parts_and_bitfields(tmp_path):
    frame = FrameDef(
        name="组合位域帧",
        header_hex="AA",
        length_bytes=1,
        length_parts=["header", "id", "payload", "checksum", "tail"],
        id_bytes=1,
        id_value=3,
        checksum_algo="xor8",
        checksum_parts=["length", "payload", "checksum"],
        tail_hex="55",
        fields=[
            FieldDef("mode", "模式", "uint8", 1.0, "", "none", 0, 2, {"0": "待机", "1": "定位"}),
            FieldDef("flags", "标志", "uint8", 1.0, "", "none", 2, 6),
        ],
    )
    proto = ProtocolDef("组合协议", "", [frame])
    proto.validate()
    path = tmp_path / "custom_protocol.json"
    proto.save(path)
    loaded = ProtocolDef.load(path)
    assert loaded.validate() is None
    f = loaded.frames[0]
    assert f.effective_length_parts() == ["header", "id", "payload", "checksum", "tail"]
    assert f.effective_checksum_parts() == ["length", "payload", "checksum"]
    assert f.fields[0].bit_width == 2 and f.fields[0].value_map == {"0": "待机", "1": "定位"}
    assert loaded.to_dict() == proto.to_dict()
    raw = encode_frame(f, {"mode": 1, "flags": 9})
    parsed = decode_single_frame(loaded, raw)
    assert parsed.values == {"mode": 1, "flags": 9}
    assert parsed.field_values[0].meaning == "定位"


# ---------------------------------------------------------------------------
# 帧结构顺序可调
# ---------------------------------------------------------------------------

def test_section_order_reorders_payload_length_and_checksum():
    frame = FrameDef(
        name="自定义顺序帧",
        header_hex="AA",
        length_bytes=1,
        length_parts=["id", "payload", "length", "tail"],
        id_bytes=1,
        id_value=0x05,
        checksum_algo="sum8",
        checksum_parts=["payload", "checksum"],
        tail_hex="0D",
        section_order=["header", "id", "payload", "length", "checksum", "tail"],
        fields=[FieldDef("value", "数值", "uint16", 1.0)],
    )
    frame.validate()
    raw = encode_frame(frame, {"value": 0x1234})
    # 帧头 AA | ID 05 | 内容 34 12 | 帧长 05 | 校验 46 | 帧尾 0D
    assert raw == bytes([0xAA, 0x05, 0x34, 0x12, 0x05, 0x46, 0x0D])
    assert len(raw) == frame.frame_size == 7

    protocol = ProtocolDef("顺序协议", "", [frame])
    result = decode_single_frame(protocol, raw)
    assert result.values["value"] == 0x1234

    decoder = StreamDecoder(protocol)
    got, errs = decoder.feed(b"\x00\x11" + raw)
    assert errs == [] and len(got) == 1 and got[0].values["value"] == 0x1234

    # 帧长字段位于内容之后，篡改后仍能报错
    bad = bytearray(raw)
    bad[4] = 0x06
    with pytest.raises(ProtocolError, match="帧长"):
        decode_single_frame(protocol, bytes(bad))


def test_section_order_checksum_position_and_validation():
    frame = FrameDef(
        name="校验在内容前",
        header_hex="AA",
        length_bytes=1,
        length_parts=["payload"],
        id_bytes=0,
        checksum_algo="xor8",
        checksum_parts=["payload"],
        tail_hex="",
        section_order=["header", "checksum", "length", "payload", "id", "tail"],
        fields=[FieldDef("a", dtype="uint8"), FieldDef("b", dtype="uint8")],
    )
    frame.validate()
    raw = encode_frame(frame, {"a": 0x12, "b": 0x34})
    # 帧头 AA | 校验 26 | 帧长 02 | 内容 12 34
    assert raw == bytes([0xAA, 0x26, 0x02, 0x12, 0x34])
    parsed = decode_single_frame(ProtocolDef("校验在前协议", "", [frame]), raw)
    assert parsed.values == {"a": 0x12, "b": 0x34}

    bad = FrameDef.from_dict({**frame.to_dict(), "section_order": ["length", "header", "id", "payload", "checksum", "tail"]})
    with pytest.raises(ProtocolError, match="帧头必须位于帧结构首位"):
        bad.validate()
    dup = FrameDef.from_dict({**frame.to_dict(), "section_order": ["header", "header", "id", "payload", "checksum", "tail"]})
    with pytest.raises(ProtocolError, match="各一次"):
        dup.validate()


def test_section_order_json_roundtrip(tmp_path):
    frame = FrameDef(
        name="顺序往返帧",
        header_hex="AA",
        length_bytes=1,
        length_parts=["length", "payload"],
        id_bytes=1,
        id_value=2,
        checksum_algo="sum8",
        checksum_parts=["header", "payload"],
        tail_hex="0D",
        section_order=["header", "length", "payload", "id", "checksum", "tail"],
        fields=[FieldDef("x", dtype="uint8")],
    )
    proto = ProtocolDef("顺序往返协议", "", [frame])
    proto.validate()
    path = tmp_path / "order.json"
    proto.save(path)
    loaded = ProtocolDef.load(path)
    f = loaded.frames[0]
    assert f.effective_section_order() == ["header", "length", "payload", "id", "checksum", "tail"]
    assert loaded.to_dict() == proto.to_dict()
    raw = encode_frame(f, {"x": 9})
    assert decode_single_frame(loaded, raw).values == {"x": 9}


# ---------------------------------------------------------------------------
# 多串口通道模型与按通道路由
# ---------------------------------------------------------------------------

def test_protocol_channels_roundtrip_validation_and_legacy_compat(tmp_path):
    f1 = make_frame(name="通道1帧", channel=1, id_value=1)
    f2 = make_frame(name="通道2帧", channel=2, id_value=2)
    proto = ProtocolDef("多通道协议", "两个串口", [f1, f2], channel_count=2)
    proto.validate()
    data = proto.to_dict()
    assert data["channel_count"] == 2
    assert [f["channel"] for f in data["frames"]] == [1, 2]
    loaded = ProtocolDef.from_dict(data)
    loaded.validate()
    assert loaded.channel_count == 2
    assert [f.channel for f in loaded.frames] == [1, 2]
    path = tmp_path / "multi_channel.json"
    proto.save(path)
    from_file = ProtocolDef.load(path)
    assert from_file.channel_count == 2 and from_file.frames[1].channel == 2

    # 旧版协议文件没有通道数和通道字段：默认 1 个通道、全部帧走 CH1
    legacy = {
        "schema": 1,
        "name": "旧协议",
        "description": "",
        "frames": [{k: v for k, v in f1.to_dict().items() if k != "channel"}],
    }
    old = ProtocolDef.from_dict(legacy)
    old.validate()
    assert old.channel_count == 1 and old.frames[0].channel == 1

    # 帧通道超出协议通道数或非法值应报错
    bad_protocol = ProtocolDef("坏协议", "", [f2], channel_count=1)
    with pytest.raises(ProtocolError, match="CH2"):
        bad_protocol.validate()
    with pytest.raises(ProtocolError):
        make_frame(name="非法通道帧", channel=0).validate()
    with pytest.raises(ProtocolError):
        ProtocolDef("超大通道", "", [make_frame(channel=1)], channel_count=99).validate()


def test_stream_decoder_isolated_by_channel_and_tx_channel_tagged(tmp_path):
    f1 = make_frame(name="通道1帧", channel=1, id_value=1)
    f2 = make_frame(name="通道2帧", channel=2, id_value=2)
    proto = ProtocolDef("多通道协议", "", [f1, f2], channel_count=2)
    proto.validate()
    raw1 = encode_frame(f1, sample_values())
    raw2 = encode_frame(f2, sample_values())

    d1 = StreamDecoder(proto, channel=1)
    d2 = StreamDecoder(proto, channel=2)
    # 每个通道的解码器只解析绑定到该通道的帧，避免多串口字节流混合拼接
    got_wrong, errs_wrong = d1.feed(raw2)
    assert got_wrong == []
    assert errs_wrong == []
    got1, errs1 = d1.feed(raw1)
    assert errs1 == [] and len(got1) == 1
    assert got1[0].channel == 1 and got1[0].frame_name == "通道1帧"
    got2, errs2 = d2.feed(raw2)
    assert errs2 == [] and len(got2) == 1
    assert got2[0].channel == 2 and got2[0].frame_name == "通道2帧"

    tx2 = make_frame(name="通道2发送帧", direction="tx", channel=2, id_value=2)
    tx_proto = ProtocolDef("多通道发送协议", "", [tx2], channel_count=2)
    tx_proto.validate()
    tx_raw = encode_frame(tx2, sample_values())
    tx_result = decode_single_frame(tx_proto, tx_raw)
    assert tx_result.channel == 2

    # 导出的解析记录包含通道列
    csv_path = tmp_path / "records.csv"
    export_records_csv(csv_path, [decode_single_frame(proto, raw2)])
    rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8-sig"))))
    assert "通道" in rows[0]
    assert rows[1][rows[0].index("通道")] == "CH2"


# ---------------------------------------------------------------------------
# 重复组 / 条件字段 / 内嵌子帧
# ---------------------------------------------------------------------------

def test_repeat_group_encode_decode_and_roundtrip():
    frame = FrameDef(
        name="重复组帧",
        direction="recv",
        header_hex="AA 55",
        length_bytes=1,
        length_mode="payload",
        id_bytes=1,
        id_value=0x31,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="0D 0A",
        fields=[
            FieldDef("count", "点数", "uint8"),
            FieldDef("x", "坐标X", "uint16", 0.1, "m"),
            FieldDef("y", "坐标Y", "uint16", 0.1, "m"),
            FieldDef("flag", "结束标志", "uint8"),
        ],
        repeat_groups=[RepeatGroup(name="points", field_names=["x", "y"], count=3)],
    )
    frame.validate()
    assert frame.payload_size == 1 + (2 + 2) * 3 + 1
    values = {"count": 3, "flag": 9}
    for rep in range(3):
        values[repeat_value_key("points", rep, "x")] = (rep + 1) * 1.0
        values[repeat_value_key("points", rep, "y")] = (rep + 1) * 2.0
    raw = encode_frame(frame, values)
    assert len(raw) == frame.frame_size
    assert raw[2] == frame.payload_size  # 帧长字段 = 内容长度

    proto = ProtocolDef("重复组协议", "", [frame])
    proto.validate()
    result = decode_single_frame(proto, raw)
    assert result.checksum_ok is True
    repeated = [fv for fv in result.field_values if fv.repeat_group == "points"]
    assert len(repeated) == 6
    assert {fv.repeat_index for fv in repeated} == {0, 1, 2}
    assert all(fv.repeat_count == 3 for fv in repeated)
    first_x = next(
        fv for fv in repeated if fv.name == "x" and fv.repeat_index == 1
    )
    assert first_x.value == pytest.approx(2.0)
    third_y = next(
        fv for fv in repeated if fv.name == "y" and fv.repeat_index == 2
    )
    assert third_y.value == pytest.approx(6.0)
    # 普通字段仍不带重复组元信息
    normal = [fv for fv in result.field_values if not fv.repeat_group]
    assert [fv.name for fv in normal] == ["count", "flag"]

    # JSON 往返保持重复组配置
    restored = FrameDef.from_dict(frame.to_dict())
    restored.validate()
    assert len(restored.repeat_groups) == 1
    assert restored.repeat_groups[0].count == 3
    assert restored.to_dict() == frame.to_dict()

    # 流式解析同样支持
    decoder = StreamDecoder(proto)
    got, errs = decoder.feed(b"\x00\x11" + raw)
    assert errs == [] and len(got) == 1
    assert got[0].values["count"] == 3

    # 校验非法重复组：不连续/次数超限
    bad = FrameDef(
        name="非法重复组",
        fields=[FieldDef("a"), FieldDef("b"), FieldDef("c")],
        repeat_groups=[RepeatGroup("g", ["a", "c"], 2)],
    )
    with pytest.raises(ProtocolError, match="连续"):
        bad.validate()
    bad2 = FrameDef(
        name="非法次数",
        fields=[FieldDef("a")],
        repeat_groups=[RepeatGroup("g", ["a"], 999)],
    )
    with pytest.raises(ProtocolError, match="循环次数"):
        bad2.validate()


def test_conditional_fields_encode_decode_variable_length():
    frame = FrameDef(
        name="条件字段帧",
        direction="recv",
        header_hex="AA",
        length_bytes=1,
        length_mode="payload",
        id_bytes=1,
        id_value=0x41,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="",
        fields=[
            FieldDef("mode", "模式", "uint8"),
            FieldDef("base", "基础值", "uint16"),
            FieldDef("ext", "扩展值", "uint16"),
            FieldDef("status", "状态", "uint8"),
        ],
        conditional_groups=[
            ConditionalGroup(
                name="ext_on",
                controller="mode",
                operator="==",
                value=2,
                field_names=["ext", "status"],
            )
        ],
    )
    frame.validate()
    assert frame.payload_size == 1 + 2 + 2 + 1  # 最大内容长度
    proto = ProtocolDef("条件字段协议", "", [frame])
    proto.validate()

    # 条件不成立：ext/status 被省略
    values_off = {"mode": 1, "base": 0x1234, "ext": 999, "status": 7}
    raw_off = encode_frame(frame, values_off)
    assert len(raw_off) == frame.overhead_size + 3
    result_off = decode_single_frame(proto, raw_off)
    assert result_off.values["mode"] == 1
    assert result_off.values["base"] == 0x1234
    assert "ext" not in result_off.values and "status" not in result_off.values

    # 条件成立：包含后续字段
    values_on = {"mode": 2, "base": 0x1234, "ext": 0x5678, "status": 7}
    raw_on = encode_frame(frame, values_on)
    assert len(raw_on) == frame.overhead_size + 6
    result_on = decode_single_frame(proto, raw_on)
    assert result_on.values == {
        "mode": 2,
        "base": 0x1234,
        "ext": 0x5678,
        "status": 7,
    }

    # 流式解码连续收到两种长度不同的帧
    decoder = StreamDecoder(proto)
    got, errs = decoder.feed(raw_off + raw_on)
    assert errs == []
    assert [r.values.get("ext") for r in got] == [None, 0x5678]

    # JSON 往返
    restored = FrameDef.from_dict(frame.to_dict())
    restored.validate()
    assert restored.conditional_groups[0].controller == "mode"
    assert restored.conditional_groups[0].value == 2

    # 非法：被控字段位于控制字段之前 / 目标不存在
    bad = FrameDef(
        name="非法条件",
        fields=[FieldDef("a"), FieldDef("m")],
        conditional_groups=[ConditionalGroup("c", "m", "==", 1, ["a"])],
    )
    with pytest.raises(ProtocolError, match="之前"):
        bad.validate()
    bad2 = FrameDef(
        name="非法条件2",
        fields=[FieldDef("a")],
        conditional_groups=[ConditionalGroup("c", "a", "==", 1, ["missing"])],
    )
    with pytest.raises(ProtocolError, match="不存在"):
        bad2.validate()


def test_subframe_encode_decode_roundtrip():
    sf = SubFrameDef(
        name="det",
        after_field="kind",
        byteorder="little",
        header_hex="EB 90",
        length_bytes=1,
        length_mode="payload",
        id_bytes=1,
        id_value=0x21,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="0D",
        fields=[FieldDef("sv", "子帧数值", "uint16", 0.5, "V")],
    )
    frame = FrameDef(
        name="父帧",
        direction="recv",
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=0x51,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="",
        fields=[
            FieldDef("kind", "类型", "uint8"),
            FieldDef("before", "前置值", "uint16"),
            FieldDef("after", "后置值", "uint8"),
        ],
        subframes=[sf],
    )
    frame.validate()
    sub_size = sf.frame_size
    assert sub_size == 2 + 1 + 1 + 2 + 1 + 1  # 头2+长1+ID1+内容2+校验1+尾1
    assert frame.payload_size == 1 + sub_size + 2 + 1
    assert frame.frame_size == frame.overhead_size + frame.payload_size

    values = {
        "kind": 5,
        "before": 0xABCD,
        "after": 9,
        subframe_value_key("det", "sv"): 12.5,
    }
    raw = encode_frame(frame, values)
    assert len(raw) == frame.frame_size
    proto = ProtocolDef("子帧协议", "", [frame])
    proto.validate()
    result = decode_single_frame(proto, raw)
    assert result.checksum_ok is True
    assert result.values["kind"] == 5
    assert result.values["before"] == 0xABCD
    assert result.values["after"] == 9
    assert result.values["det.sv"] == pytest.approx(12.5)
    assert len(result.subframes) == 1
    info = result.subframes[0]
    assert info.name == "det" and info.frame_id == 0x21 and info.checksum_ok
    assert len(info.raw) == sub_size
    assert info.raw[:2] == b"\xEB\x90"
    sub_fvs = [fv for fv in result.field_values if fv.subframe == "det"]
    assert len(sub_fvs) == 1 and sub_fvs[0].name == "sv"
    # 子帧应当插入在 kind 字段之后（父帧 payload 偏移 +1）
    payload_offset = frame.section_offsets()["payload"][0]
    assert raw[payload_offset + 1 : payload_offset + 1 + sub_size] == info.raw

    # JSON 往返
    restored = FrameDef.from_dict(frame.to_dict())
    restored.validate()
    assert len(restored.subframes) == 1
    assert restored.subframes[0].to_dict() == sf.to_dict()
    assert encode_frame(restored, values) == raw

    # 流式解析
    decoder = StreamDecoder(proto)
    got, errs = decoder.feed(b"\xFF\x00" + raw)
    assert errs == [] and len(got) == 1
    assert got[0].subframes[0].name == "det"

    # 篡改子帧校验或 ID 应拒绝解析
    bad = bytearray(raw)
    sf_start = payload_offset + 1
    bad[sf_start + 5] ^= 0xFF  # 子帧末字节格（校验）在内容之后，先测 ID
    bad[sf_start + 3] ^= 0x01  # 子帧 ID 字节
    with pytest.raises(ProtocolError):
        decode_single_frame(proto, bytes(bad))

    # 子帧的父帧插入字段不得位于重复组或位域中
    bad_parent = FrameDef(
        name="非法父帧",
        fields=[FieldDef("flag", dtype="uint8", bit_offset=0, bit_width=4)],
        subframes=[SubFrameDef(name="s", after_field="flag", fields=[FieldDef("v")])],
    )
    with pytest.raises(ProtocolError, match="位域"):
        bad_parent.validate()
