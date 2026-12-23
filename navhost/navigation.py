"""导航定位转换与精度评估（局部 ENU 平面、RMS / CEP 指标）。"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .protocol import ParseResult

EARTH_RADIUS_M = 6378137.0
WGS84_A = EARTH_RADIUS_M
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
WGS84_B = WGS84_A * (1.0 - WGS84_F)

REFERENCE_FORMATS = (
    ("deg", "经纬高 (°)"),
    ("rad", "经纬高 (rad)"),
    ("xyz", "XYZ (m)"),
)


def _finite(value: float | None) -> bool:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(float(value))


def valid_lat(value: float | None) -> bool:
    return _finite(value) and -90.0 <= float(value) <= 90.0


def valid_lon(value: float | None) -> bool:
    return _finite(value) and -180.0 <= float(value) <= 180.0


def geodetic_to_ecef(lat_deg: float, lon_deg: float, alt_m: float = 0.0) -> tuple[float, float, float]:
    """WGS84 大地坐标（度、米）转地心地固 XYZ（米）。"""
    lat = math.radians(float(lat_deg))
    lon = math.radians(float(lon_deg))
    alt = float(alt_m)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    x = (n + alt) * cos_lat * math.cos(lon)
    y = (n + alt) * cos_lat * math.sin(lon)
    z = (n * (1.0 - WGS84_E2) + alt) * sin_lat
    return x, y, z


def ecef_to_geodetic(x: float, y: float, z: float) -> tuple[float, float, float]:
    """地心地固 XYZ（米）转 WGS84 大地坐标（度、米）。"""
    x = float(x)
    y = float(y)
    z = float(z)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    if p < 1e-9:
        lat = math.copysign(math.pi / 2.0, z) if z else 0.0
        alt = abs(z) - WGS84_B
        return math.degrees(lat), math.degrees(lon), alt
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    alt = 0.0
    for _ in range(8):
        sin_lat = math.sin(lat)
        n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        alt = p / max(math.cos(lat), 1e-12) - n
        lat_new = math.atan2(z, p * (1.0 - WGS84_E2 * n / (n + alt)))
        if abs(lat_new - lat) < 1e-13:
            lat = lat_new
            break
        lat = lat_new
    sin_lat = math.sin(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    alt = p / max(math.cos(lat), 1e-12) - n
    return math.degrees(lat), math.degrees(lon), alt


@dataclass(frozen=True)
class ReferencePosition:
    """规范化的参考位置（内部始终使用十进制度与米）。"""

    lat: float
    lon: float
    alt: float
    source_format: str = "deg"

    def __post_init__(self) -> None:
        if not (valid_lat(self.lat) and valid_lon(self.lon) and _finite(self.alt)):
            raise ValueError("参考位置超出有效范围（纬度 [-90, 90]，经度 [-180, 180]，海拔为有限数）")

    @property
    def lat_rad(self) -> float:
        return math.radians(self.lat)

    @property
    def lon_rad(self) -> float:
        return math.radians(self.lon)

    @property
    def xyz(self) -> tuple[float, float, float]:
        return geodetic_to_ecef(self.lat, self.lon, self.alt)

    @classmethod
    def from_values(cls, fmt: str, first: float, second: float, third: float) -> "ReferencePosition":
        """按输入格式（deg / rad / xyz）校验并构建参考位置。"""
        values = (first, second, third)
        if not all(_finite(v) for v in values):
            raise ValueError("参考位置三个分量都必须是有限数字")
        a, b, c = (float(v) for v in values)
        if fmt == "deg":
            if not valid_lat(a):
                raise ValueError("纬度必须在 [-90, 90]° 范围内")
            if not valid_lon(b):
                raise ValueError("经度必须在 [-180, 180]° 范围内")
            return cls(a, b, c, "deg")
        if fmt == "rad":
            lat_deg = math.degrees(a)
            lon_deg = math.degrees(b)
            if not valid_lat(lat_deg):
                raise ValueError("纬度（弧度）必须在 [-π/2, π/2] 范围内")
            if not valid_lon(lon_deg):
                raise ValueError("经度（弧度）必须在 [-π, π] 范围内")
            return cls(lat_deg, lon_deg, c, "rad")
        if fmt == "xyz":
            lat, lon, alt = ecef_to_geodetic(a, b, c)
            return cls(lat, lon, alt, "xyz")
        raise ValueError(f"未知参考坐标格式：{fmt}")

    def describe(self) -> str:
        x, y, z = self.xyz
        return (
            f"纬度 {self.lat:.7f}° / 经度 {self.lon:.7f}° / 海拔 {self.alt:.2f} m"
            f"（XYZ {x:.2f}, {y:.2f}, {z:.2f} m）"
        )


def geodetic_to_enu(
    lat: float,
    lon: float,
    alt: float,
    origin_lat: float,
    origin_lon: float,
    origin_alt: float,
) -> tuple[float, float, float]:
    """局部切平面近似：把经纬高转换为相对原点的东/北/天米制坐标。"""
    d_lat = math.radians(lat - origin_lat)
    d_lon = math.radians(lon - origin_lon)
    north = d_lat * EARTH_RADIUS_M
    east = d_lon * EARTH_RADIUS_M * math.cos(math.radians(origin_lat))
    up = alt - origin_alt
    return east, north, up


@dataclass
class NavSample:
    seq: int
    timestamp: float
    lat: float
    lon: float
    alt: float | None
    ref_lat: float | None
    ref_lon: float | None
    ref_alt: float | None
    speed: float | None
    heading: float | None
    accuracy_h: float | None
    accuracy_v: float | None
    east: float
    north: float
    up: float | None
    ref_east: float | None
    ref_north: float | None
    err_east: float | None
    err_north: float | None
    err_up: float | None
    err_h: float | None
    err_3d: float | None
    has_ref: bool
    frame_name: str = ""
    # 帧内原始参考字段（用于手动参考切换后重新计算）
    frame_ref_lat: float | None = None
    frame_ref_lon: float | None = None
    frame_ref_alt: float | None = None
    ref_source: str = "none"  # "manual" / "frame" / "none"
    # 地心地固 XYZ（米），无海拔时按 0 m 计算
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    ref_x: float | None = None
    ref_y: float | None = None
    ref_z: float | None = None

    @property
    def elapsed(self) -> float:
        return self.timestamp

    @property
    def lat_rad(self) -> float:
        return math.radians(self.lat)

    @property
    def lon_rad(self) -> float:
        return math.radians(self.lon)


@dataclass
class AccuracyMetrics:
    total: int = 0
    with_ref: int = 0
    rms_h: float | None = None
    rms_v: float | None = None
    rms_3d: float | None = None
    cep50: float | None = None
    cep95: float | None = None
    max_h: float | None = None
    mean_h: float | None = None
    bias_e: float | None = None
    bias_n: float | None = None
    bias_up: float | None = None
    rms_e: float | None = None
    rms_n: float | None = None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


class NavigationAnalyzer:
    """从解析结果中提取导航样本，并计算相对参考轨迹的精度指标。"""

    def __init__(self) -> None:
        self.samples: list[NavSample] = []
        self.origin: tuple[float, float, float] | None = None
        self.origin_from_reference = False
        self.manual_reference: ReferencePosition | None = None

    def reset(self) -> None:
        self.samples.clear()
        self.origin = None
        self.origin_from_reference = False

    def set_manual_reference(self, reference: ReferencePosition | None) -> None:
        """设置或清除手动参考位置；已有样本会按新参考重新计算，无参考时仍保留全部定位值。"""
        self.manual_reference = reference
        self._recompute()

    def _compute_origin(self) -> tuple[tuple[float, float, float], bool]:
        manual = self.manual_reference
        if manual is not None:
            return (manual.lat, manual.lon, manual.alt), True
        if self.samples:
            first = self.samples[0]
            if first.frame_ref_lat is not None and first.frame_ref_lon is not None:
                ref_alt = (
                    first.frame_ref_alt
                    if first.frame_ref_alt is not None
                    else (first.alt if first.alt is not None else 0.0)
                )
                return (float(first.frame_ref_lat), float(first.frame_ref_lon), float(ref_alt)), True
            return (first.lat, first.lon, first.alt if first.alt is not None else 0.0), False
        return (0.0, 0.0, 0.0), False

    def _recompute(self) -> None:
        if not self.samples:
            self.origin = None
            self.origin_from_reference = False
            return
        self.origin, self.origin_from_reference = self._compute_origin()
        for sample in self.samples:
            self._apply_geometry(sample)

    def _apply_geometry(self, sample: NavSample) -> None:
        assert self.origin is not None
        origin_lat, origin_lon, origin_alt = self.origin
        alt = sample.alt
        east, north, up = geodetic_to_enu(
            sample.lat,
            sample.lon,
            alt if alt is not None else origin_alt,
            origin_lat,
            origin_lon,
            origin_alt,
        )
        sample.east = east
        sample.north = north
        sample.up = up if alt is not None else None
        sample.x, sample.y, sample.z = geodetic_to_ecef(sample.lat, sample.lon, alt if alt is not None else 0.0)

        manual = self.manual_reference
        if manual is not None:
            ref_lat: float | None = manual.lat
            ref_lon: float | None = manual.lon
            ref_alt: float | None = manual.alt
            source = "manual"
        elif sample.frame_ref_lat is not None and sample.frame_ref_lon is not None:
            ref_lat = float(sample.frame_ref_lat)
            ref_lon = float(sample.frame_ref_lon)
            ref_alt = sample.frame_ref_alt
            source = "frame"
        else:
            sample.ref_lat = None
            sample.ref_lon = None
            sample.ref_alt = None
            sample.ref_x = None
            sample.ref_y = None
            sample.ref_z = None
            sample.ref_east = None
            sample.ref_north = None
            sample.err_east = None
            sample.err_north = None
            sample.err_up = None
            sample.err_h = None
            sample.err_3d = None
            sample.has_ref = False
            sample.ref_source = "none"
            return

        sample.ref_lat = float(ref_lat)
        sample.ref_lon = float(ref_lon)
        sample.ref_alt = float(ref_alt) if ref_alt is not None else None
        sample.ref_source = source
        sample.has_ref = True
        sample.ref_x, sample.ref_y, sample.ref_z = geodetic_to_ecef(
            sample.ref_lat, sample.ref_lon, sample.ref_alt if sample.ref_alt is not None else 0.0
        )
        ref_east, ref_north, _ = geodetic_to_enu(
            sample.ref_lat,
            sample.ref_lon,
            sample.ref_alt if sample.ref_alt is not None else origin_alt,
            origin_lat,
            origin_lon,
            origin_alt,
        )
        sample.ref_east = ref_east
        sample.ref_north = ref_north
        err_east = east - ref_east
        err_north = north - ref_north
        err_h = math.hypot(err_east, err_north)
        sample.err_east = err_east
        sample.err_north = err_north
        sample.err_h = err_h
        if alt is not None and sample.ref_alt is not None:
            err_up = alt - sample.ref_alt
            sample.err_up = err_up
            sample.err_3d = math.sqrt(err_h * err_h + err_up * err_up)
        else:
            sample.err_up = None
            sample.err_3d = err_h

    def add(self, result: ParseResult) -> NavSample | None:
        lat = result.value_by_role("lat")
        lon = result.value_by_role("lon")
        if not (valid_lat(lat) and valid_lon(lon)):
            return None
        assert lat is not None and lon is not None

        alt = result.value_by_role("alt")
        alt = float(alt) if _finite(alt) else None
        ref_lat = result.value_by_role("ref_lat")
        ref_lon = result.value_by_role("ref_lon")
        ref_lat = float(ref_lat) if valid_lat(ref_lat) else None
        ref_lon = float(ref_lon) if valid_lon(ref_lon) else None
        ref_alt = result.value_by_role("ref_alt")
        ref_alt = float(ref_alt) if _finite(ref_alt) else None

        speed = result.value_by_role("speed")
        heading = result.value_by_role("heading")
        acc_h = result.value_by_role("accuracy_h")
        acc_v = result.value_by_role("accuracy_v")

        sample = NavSample(
            seq=len(self.samples) + 1,
            timestamp=result.timestamp,
            lat=float(lat),
            lon=float(lon),
            alt=alt,
            ref_lat=None,
            ref_lon=None,
            ref_alt=None,
            speed=float(speed) if _finite(speed) else None,
            heading=float(heading) if _finite(heading) else None,
            accuracy_h=float(acc_h) if _finite(acc_h) else None,
            accuracy_v=float(acc_v) if _finite(acc_v) else None,
            east=0.0,
            north=0.0,
            up=None,
            ref_east=None,
            ref_north=None,
            err_east=None,
            err_north=None,
            err_up=None,
            err_h=None,
            err_3d=None,
            has_ref=False,
            frame_name=result.frame_name,
            frame_ref_lat=ref_lat,
            frame_ref_lon=ref_lon,
            frame_ref_alt=ref_alt,
        )
        self.samples.append(sample)
        if self.origin is None:
            self.origin, self.origin_from_reference = self._compute_origin()
        self._apply_geometry(sample)
        return sample

    def metrics(self) -> AccuracyMetrics:
        samples = self.samples
        m = AccuracyMetrics(total=len(samples))
        with_ref = [s for s in samples if s.has_ref and s.err_h is not None]
        m.with_ref = len(with_ref)
        if not with_ref:
            return m
        n = len(with_ref)
        h = [float(s.err_h) for s in with_ref]
        e = [float(s.err_east) for s in with_ref if s.err_east is not None]
        nn = [float(s.err_north) for s in with_ref if s.err_north is not None]
        ups = [float(s.err_up) for s in with_ref if s.err_up is not None]
        h3 = [float(s.err_3d) for s in with_ref if s.err_3d is not None]
        m.rms_h = math.sqrt(sum(v * v for v in h) / n)
        m.mean_h = sum(h) / n
        m.cep50 = _percentile(h, 50)
        m.cep95 = _percentile(h, 95)
        m.max_h = max(h)
        if e:
            m.bias_e = sum(e) / len(e)
            m.rms_e = math.sqrt(sum(v * v for v in e) / len(e))
        if nn:
            m.bias_n = sum(nn) / len(nn)
            m.rms_n = math.sqrt(sum(v * v for v in nn) / len(nn))
        if ups:
            m.bias_up = sum(ups) / len(ups)
            m.rms_v = math.sqrt(sum(v * v for v in ups) / len(ups))
        else:
            m.rms_v = None
        if h3:
            m.rms_3d = math.sqrt(sum(v * v for v in h3) / len(h3))
        return m
