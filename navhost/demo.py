"""内置演示协议与模拟导航接收机（无需硬件即可体验完整链路）。"""
from __future__ import annotations

import math
import random
import time

from .models import FieldDef, FrameDef, ProtocolDef
from .navigation import EARTH_RADIUS_M
from .protocol import encode_frame


def make_demo_protocol() -> ProtocolDef:
    nav_fields = [
        FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat"),
        FieldDef("lon", "经度", "int32", 1e-7, "°", "lon"),
        FieldDef("alt", "海拔高度", "int32", 0.001, "m", "alt"),
        FieldDef("speed", "地面速度", "uint16", 0.01, "m/s", "speed"),
        FieldDef("heading", "航向角", "uint16", 0.01, "°", "heading"),
        FieldDef("ref_lat", "参考纬度", "int32", 1e-7, "°", "ref_lat"),
        FieldDef("ref_lon", "参考经度", "int32", 1e-7, "°", "ref_lon"),
        FieldDef("ref_alt", "参考海拔", "int32", 0.001, "m", "ref_alt"),
        FieldDef("accuracy_h", "水平精度(1σ)", "uint16", 0.01, "m", "accuracy_h"),
    ]
    nav_frame = FrameDef(
        name="定位遥测帧",
        direction="recv",
        byteorder="little",
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=0x01,
        checksum_algo="crc32",
        checksum_scope="header_payload",
        tail_hex="0D 0A",
        fields=nav_fields,
    )
    attitude_frame = FrameDef(
        name="姿态辅助帧",
        direction="recv",
        byteorder="little",
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=0x02,
        checksum_algo="crc32",
        checksum_scope="header_payload",
        tail_hex="0D 0A",
        fields=[
            FieldDef("roll", "横滚角", "int16", 0.01, "°", "none"),
            FieldDef("pitch", "俯仰角", "int16", 0.01, "°", "none"),
            FieldDef("yaw", "偏航角", "uint16", 0.01, "°", "none"),
            FieldDef("temp", "模块温度", "int16", 0.1, "°C", "none"),
        ],
    )
    cmd_frame = FrameDef(
        name="控制指令帧",
        direction="tx",
        byteorder="little",
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=0x10,
        checksum_algo="crc32",
        checksum_scope="header_payload",
        tail_hex="0D 0A",
        fields=[
            FieldDef("mode", "工作模式", "uint8", 1.0, "", "none"),
            FieldDef("rate", "上报频率", "uint16", 0.1, "Hz", "none"),
            FieldDef("mark", "标记序号", "uint32", 1.0, "", "none"),
        ],
    )
    protocol = ProtocolDef(
        name="导航演示协议",
        description="内置示例：帧头 AA 55、2 字节帧长、1 字节帧 ID、CRC32 校验、帧尾 0D 0A。包含定位遥测、姿态辅助与发送控制帧。",
        frames=[nav_frame, attitude_frame, cmd_frame],
    )
    protocol.validate()
    return protocol


class DemoNavigator:
    """模拟一台输出定位/姿态帧的接收机，沿“8”字形参考轨迹运动并叠加测量噪声。"""

    BASE_LAT = 30.5280000
    BASE_LON = 114.3520000
    BASE_ALT = 32.8
    LOOP_SECONDS = 52.0

    def __init__(self, protocol: ProtocolDef, seed: int = 20260118) -> None:
        self.protocol = protocol
        self._rng = random.Random(seed)
        self._t0: float | None = None
        self._count = 0
        rx = protocol.rx_frames
        self.nav_frame: FrameDef | None = None
        for frame in rx:
            if frame.role_field("lat") and frame.role_field("lon"):
                self.nav_frame = frame
                break
        self.att_frame: FrameDef | None = None
        for frame in rx:
            if frame is self.nav_frame:
                continue
            if frame.role_field("lat") is None and len(frame.fields) >= 2:
                self.att_frame = frame
                break

    def reset(self) -> None:
        self._t0 = None
        self._count = 0
        self._rng = random.Random(20260118)

    def _role_values(self, frame: FrameDef) -> dict[str, float]:
        now = time.time()
        if self._t0 is None:
            self._t0 = now
        elapsed = max(0.0, now - self._t0)
        theta = 2.0 * math.pi * elapsed / self.LOOP_SECONDS
        omega = 2.0 * math.pi / self.LOOP_SECONDS

        # 参考轨迹：东向 42 m、北向 24 m 的“8”字形
        ref_e = 42.0 * math.sin(theta)
        ref_n = 24.0 * math.sin(2.0 * theta)
        v_e = 42.0 * math.cos(theta) * omega
        v_n = 48.0 * math.cos(2.0 * theta) * omega
        speed = math.hypot(v_e, v_n)
        heading = math.degrees(math.atan2(v_e, v_n)) % 360.0

        bias_e = 0.52 * math.sin(2.0 * math.pi * elapsed / 23.0) + 0.20 * math.sin(2.0 * math.pi * elapsed / 7.3)
        bias_n = 0.44 * math.cos(2.0 * math.pi * elapsed / 19.0) + 0.18 * math.sin(2.0 * math.pi * elapsed / 5.7)
        meas_e = ref_e + bias_e + self._rng.gauss(0.0, 0.30)
        meas_n = ref_n + bias_n + self._rng.gauss(0.0, 0.30)

        ref_alt = self.BASE_ALT + 2.6 * math.sin(theta * 0.5)
        meas_alt = ref_alt + 0.55 * math.sin(2.0 * math.pi * elapsed / 17.0) + self._rng.gauss(0.0, 0.38)

        cos_lat = math.cos(math.radians(self.BASE_LAT))

        def to_geo(east: float, north: float) -> tuple[float, float]:
            lat = self.BASE_LAT + math.degrees(north / EARTH_RADIUS_M)
            lon = self.BASE_LON + math.degrees(east / (EARTH_RADIUS_M * cos_lat))
            return lat, lon

        ref_lat, ref_lon = to_geo(ref_e, ref_n)
        lat, lon = to_geo(meas_e, meas_n)
        accuracy_h = 0.52 + 0.12 * math.sin(theta * 2.0) + abs(self._rng.gauss(0.0, 0.04))

        pool = {
            "lat": lat,
            "lon": lon,
            "alt": meas_alt,
            "speed": speed,
            "heading": heading,
            "ref_lat": ref_lat,
            "ref_lon": ref_lon,
            "ref_alt": ref_alt,
            "accuracy_h": accuracy_h,
            "accuracy_v": 0.78 + 0.10 * math.cos(theta),
        }
        values: dict[str, float] = {}
        for fd in frame.fields:
            if fd.role in pool:
                values[fd.name] = pool[fd.role]
            elif fd.role == "none":
                values[fd.name] = self._fallback_none_value(fd)
        return values

    def _fallback_none_value(self, fd: FieldDef) -> float:
        name = fd.name.lower()
        if fd.dtype.startswith("float"):
            return 0.0
        if any(k in name for k in ("temp", "温度")):
            return 31.5 + self._rng.gauss(0.0, 0.2)
        if any(k in name for k in ("roll", "pitch", "横滚", "俯仰")):
            return self._rng.gauss(0.0, 1.5)
        if any(k in name for k in ("yaw", "偏航", "heading", "航向")):
            return (self._count * 1.3) % 360.0
        return 0.0

    def next_channel_frames(self) -> list[tuple[int, bytes]]:
        """返回 (通道号, 原始帧字节) 列表，供多通道演示时按帧绑定通道路由。"""
        frames: list[tuple[int, bytes]] = []
        if self.nav_frame is not None:
            values = self._role_values(self.nav_frame)
            frames.append((int(self.nav_frame.channel), encode_frame(self.nav_frame, values)))
        # 每 5 个定位周期附带一帧姿态数据
        if self.att_frame is not None and self._count % 5 == 0:
            values = self._role_values(self.att_frame)
            frames.append((int(self.att_frame.channel), encode_frame(self.att_frame, values)))
        self._count += 1
        return frames

    def next_frames(self) -> list[bytes]:
        return [raw for _channel, raw in self.next_channel_frames()]
