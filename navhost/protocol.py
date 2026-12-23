"""帧编解码与字节流解析（支持粘包、拆包和帧同步）。"""
from __future__ import annotations

import math
import struct
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable

from .models import (
    DTYPE_INFO,
    FRAME_PART_LABELS,
    MAX_REPEAT_COUNT,
    ConditionalGroup,
    FieldDef,
    FrameDef,
    ProtocolDef,
    ProtocolError,
    RepeatGroup,
    SubFrameDef,
    checksum_size,
    field_layouts,
    parse_hex_bytes,
    repeat_value_key,
    subframe_value_key,
)

MAX_PAYLOAD_BYTES = 8192

_INT_RAW_LIMITS: dict[str, tuple[int, int]] = {
    "uint8": (0, 2**8 - 1),
    "uint16": (0, 2**16 - 1),
    "uint32": (0, 2**32 - 1),
    "uint64": (0, 2**64 - 1),
    "int8": (-(2**7), 2**7 - 1),
    "int16": (-(2**15), 2**15 - 1),
    "int32": (-(2**31), 2**31 - 1),
    "int64": (-(2**63), 2**63 - 1),
}


def physical_limits(fd: Any) -> tuple[float, float] | None:
    """字段物理量取值范围；浮点字段返回 None。位域字段按位宽与符号计算。"""
    if DTYPE_INFO[fd.dtype]["kind"] == "float":
        return None
    try:
        raw_min, raw_max = fd.raw_limits()
    except AttributeError:
        raw_min, raw_max = _INT_RAW_LIMITS[fd.dtype]
    a, b = raw_min * fd.scale, raw_max * fd.scale
    return (a, b) if a <= b else (b, a)


def format_physical(fd: Any, value: float) -> str:
    """按字段类型与比例因子格式化物理量。"""
    if value is None:
        return "—"
    try:
        if not math.isfinite(float(value)):
            return "NaN" if math.isnan(float(value)) else ("+∞" if value > 0 else "-∞")
    except (TypeError, ValueError):
        return str(value)
    kind = DTYPE_INFO[fd.dtype]["kind"]
    if fd.role in ("lat", "lon", "ref_lat", "ref_lon"):
        return f"{float(value):.7f}"
    scale = abs(float(fd.scale))
    if kind in ("uint", "int") and scale == 1.0:
        return f"{int(round(float(value)))}"
    if kind == "int" and scale < 1:
        decimals = min(8, max(0, math.ceil(-math.log10(scale) - 1e-12)))
        return f"{float(value):.{decimals}f}"
    if kind == "uint" and scale < 1:
        decimals = min(8, max(0, math.ceil(-math.log10(scale) - 1e-12)))
        return f"{float(value):.{decimals}f}"
    # 浮点字段
    if abs(float(value)) >= 10000:
        return f"{float(value):,.3f}"
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _check_value_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"字段 {field_name} 的值不是数字：{value!r}") from exc
    if not math.isfinite(number):
        raise ProtocolError(f"字段 {field_name} 的值必须为有限数")
    return number


def pack_field(fd: Any, value: float, byteorder: str) -> bytes:
    """把物理量按比例因子换算为原始值并打包。"""
    number = _check_value_finite(value, fd.name)
    info = DTYPE_INFO[fd.dtype]
    raw_value = number / float(fd.scale)
    endian = "<" if byteorder == "little" else ">"
    try:
        if info["kind"] in ("int", "uint"):
            raw_int = int(round(raw_value))
            lo, hi = _INT_RAW_LIMITS[fd.dtype]
            if not lo <= raw_int <= hi:
                raise ProtocolError(
                    f"字段 {fd.name} 的值 {number} 超出 {fd.dtype} 可表示范围"
                    f"（原始值 {raw_int} 不在 [{lo}, {hi}]）"
                )
            return struct.pack(endian + info["fmt"], raw_int)
        return struct.pack(endian + info["fmt"], raw_value)
    except OverflowError as exc:
        raise ProtocolError(f"字段 {fd.name} 的值 {number} 超出 {fd.dtype} 的表示范围") from exc
    except struct.error as exc:
        raise ProtocolError(f"字段 {fd.name} 打包失败：{exc}") from exc


def unpack_field(fd: Any, payload: bytes, offset: int, byteorder: str) -> tuple[float, float]:
    """返回 (原始值, 物理量)。"""
    info = DTYPE_INFO[fd.dtype]
    endian = "<" if byteorder == "little" else ">"
    raw_value = struct.unpack_from(endian + info["fmt"], payload, offset)[0]
    if info["kind"] in ("int", "uint"):
        return float(raw_value), raw_value * float(fd.scale)
    return float(raw_value), float(raw_value) * float(fd.scale)


def pack_field_raw_int(fd: Any, value: float) -> int:
    """把物理量换算为整型原始值（用于位域字段），并校验位宽范围。"""
    number = _check_value_finite(value, fd.name)
    raw_value = number / float(fd.scale)
    raw_int = int(round(raw_value))
    lo, hi = fd.raw_limits()
    if not lo <= raw_int <= hi:
        raise ProtocolError(
            f"字段 {fd.name} 的值 {number} 超出位域可表示范围（原始值 {raw_int} 不在 [{lo}, {hi}]）"
        )
    return raw_int


def pack_bitfield_value(fd: Any, value: float) -> tuple[int, int]:
    """返回 (位宽, 二进制补码形式的无符号值)。"""
    raw_int = pack_field_raw_int(fd, value)
    width = int(fd.bit_width)
    return width, raw_int & ((1 << width) - 1)


def unpack_bitfield(fd: Any, payload: bytes, group_offset: int, byteorder: str) -> tuple[float, float]:
    """从位域组容器中读取字段值；位偏移从组首字节 bit0 起按 LSB 递增。"""
    width = int(fd.bit_width)
    offset = int(fd.bit_offset)
    raw_unsigned = 0
    for j in range(width):
        bit = offset + j
        byte_index = group_offset + bit // 8
        if byte_index >= len(payload):
            raise ProtocolError(f"字段 {fd.name} 的位域超出帧内容长度")
        if (payload[byte_index] >> (bit % 8)) & 1:
            raw_unsigned |= 1 << j
    if DTYPE_INFO[fd.dtype]["kind"] == "int" and raw_unsigned >= (1 << (width - 1)):
        raw_unsigned -= 1 << width
    return float(raw_unsigned), raw_unsigned * float(fd.scale)


# ---------------------------------------------------------------------------
# 校验算法
# ---------------------------------------------------------------------------

def _crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def _crc16_ccitt_false(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def compute_checksum(algo: str, data: bytes) -> bytes:
    """计算校验字节（CRC16-MODBUS 小端输出，CRC16-CCITT 与 CRC32 大端输出）。"""
    if algo == "none":
        return b""
    if algo == "sum8":
        return bytes([sum(data) & 0xFF])
    if algo == "xor8":
        result = 0
        for byte in data:
            result ^= byte
        return bytes([result])
    if algo == "crc16_modbus":
        return _crc16_modbus(data).to_bytes(2, "little")
    if algo == "crc16_ccitt":
        return _crc16_ccitt_false(data).to_bytes(2, "big")
    if algo == "crc32":
        return (zlib.crc32(data) & 0xFFFFFFFF).to_bytes(4, "big")
    raise ProtocolError(f"未知校验算法：{algo}")


# ---------------------------------------------------------------------------
# 结果数据结构
# ---------------------------------------------------------------------------

@dataclass
class FieldValue:
    name: str
    label: str
    value: float
    raw_value: float
    unit: str
    dtype: str
    role: str = "none"
    scale: float = 1.0
    meaning: str = ""
    bit_offset: int = 0
    bit_width: int = 0
    per_bit: bool = False
    bit_labels: dict[str, dict[str, str]] = field(default_factory=dict)
    repeat_group: str = ""
    repeat_index: int = 0
    repeat_count: int = 0
    subframe: str = ""


@dataclass
class SubFrameResult:
    name: str
    frame_id: int
    raw: bytes
    checksum_ok: bool = True
    after_field: str = ""


@dataclass
class ParseResult:
    timestamp: float
    frame_name: str
    direction: str
    frame_id: int
    raw: bytes
    field_values: list[FieldValue] = field(default_factory=list)
    checksum_ok: bool = True
    frame: FrameDef | None = None
    channel: int = 1
    subframes: list[SubFrameResult] = field(default_factory=list)

    @property
    def values(self) -> dict[str, float]:
        result: dict[str, float] = {}
        for fv in self.field_values:
            key = f"{fv.subframe}.{fv.name}" if fv.subframe else fv.name
            result[key] = fv.value
        return result

    @property
    def raw_hex(self) -> str:
        return " ".join(f"{b:02X}" for b in self.raw)

    def value_by_role(self, role: str) -> float | None:
        for fv in self.field_values:
            if fv.role == role:
                return float(fv.value)
        return None

    def summary(self) -> str:
        by_role = {fv.role: fv for fv in self.field_values if fv.role != "none"}
        if "lat" in by_role and "lon" in by_role:
            return f"纬度 {by_role['lat'].value:.6f}°  经度 {by_role['lon'].value:.6f}°"
        parts = []
        for fv in self.field_values[:3]:
            label = fv.label or fv.name
            parts.append(f"{label} {self._fmt(fv)}{(' ' + fv.unit) if fv.unit else ''}")
        return "  ·  ".join(parts) if parts else f"{len(self.raw)} 字节"

    @staticmethod
    def _fmt(fv: "FieldValue") -> str:
        return format_physical(fv, fv.value)


@dataclass
class FrameError:
    timestamp: float
    message: str
    raw_prefix: bytes = b""
    frame_name: str = ""
    channel: int = 1

    @property
    def raw_hex(self) -> str:
        return " ".join(f"{b:02X}" for b in self.raw_prefix)


# ---------------------------------------------------------------------------
# 帧编码
# ---------------------------------------------------------------------------

def _length_value_for_encode(frame: FrameDef, payload_len: int, id_len: int) -> int:
    sizes = {
        "header": frame.header_size,
        "length": int(frame.length_bytes),
        "id": id_len,
        "payload": payload_len,
        "checksum": frame.checksum_bytes,
        "tail": frame.tail_size,
    }
    return sum(sizes[p] for p in frame.effective_length_parts())


def _checksum_input(
    frame: FrameDef,
    header: bytes,
    length_field: bytes,
    id_field: bytes,
    payload: bytes,
    tail: bytes | None = None,
) -> bytes:
    """按勾选的帧结构部分拼接校验输入；校验字段自身参与时按 0x00 占位。"""
    if frame.checksum_algo == "none":
        return b""
    if tail is None:
        tail = parse_hex_bytes(frame.tail_hex)
    sections = {
        "header": header,
        "length": length_field,
        "id": id_field,
        "payload": payload,
        "checksum": bytes(frame.checksum_bytes),
        "tail": tail,
    }
    return b"".join(sections[p] for p in frame.effective_checksum_parts())


def _field_raw_for_condition(fd: Any, value: float) -> int:
    number = _check_value_finite(value, fd.name)
    return int(round(number / float(fd.scale)))


def _condition_states(frame: FrameDef, values: dict[str, float]) -> dict[str, bool]:
    by_name = {fd.name: fd for fd in frame.fields}
    states: dict[str, bool] = {}
    for cond in frame.conditional_groups:
        fd = by_name.get(cond.controller)
        if fd is None:
            raise ProtocolError(f"条件组 {cond.name} 的控制字段不存在：{cond.controller}")
        if cond.controller not in values:
            raise ProtocolError(f"缺少条件控制字段值：{fd.display_name}")
        states[cond.name] = cond.matches(_field_raw_for_condition(fd, values[cond.controller]))
    return states


def _fill_layouts(
    layouts: list[Any],
    total: int,
    order: str,
    values: dict[str, float],
    key_lookup: Any,
) -> bytes:
    payload = bytearray(total)
    for lay in layouts:
        fd = lay.fld
        key, description = key_lookup(fd)
        if key not in values:
            raise ProtocolError(f"缺少字段值：{description}")
        if lay.is_bitfield:
            width, unsigned = pack_bitfield_value(fd, values[key])
            for j in range(width):
                if (unsigned >> j) & 1:
                    bit = lay.bit_offset + j
                    payload[lay.byte_offset + bit // 8] |= 1 << (bit % 8)
        else:
            packed = pack_field(fd, values[key], order)
            payload[lay.byte_offset : lay.byte_offset + len(packed)] = packed
    return bytes(payload)


def _encode_subframe(sf: SubFrameDef, values: dict[str, float]) -> bytes:
    """编码一个内嵌子帧（自带帧头/帧长/ID/校验/帧尾）。"""
    order = sf.byteorder
    layouts, total = field_layouts(sf.fields)
    payload = _fill_layouts(
        layouts,
        total,
        order,
        values,
        lambda fd: (
            subframe_value_key(sf.name, fd.name),
            f"{sf.name} · {fd.display_name}",
        ),
    )
    header = parse_hex_bytes(sf.header_hex)
    tail = parse_hex_bytes(sf.tail_hex)
    id_field = int(sf.id_value).to_bytes(int(sf.id_bytes), order) if sf.id_bytes > 0 else b""
    if sf.length_bytes > 0:
        length_value = _length_value_for_encode(sf, len(payload), len(id_field))
        if length_value < 0 or length_value >= 256 ** int(sf.length_bytes):
            raise ProtocolError(
                f"子帧 {sf.name} 帧长值 {length_value} 超出 {sf.length_bytes} 字节范围"
            )
        length_field = length_value.to_bytes(int(sf.length_bytes), order)
    else:
        length_field = b""
    covered = _checksum_input(sf, header, length_field, id_field, payload, tail)
    checksum = compute_checksum(sf.checksum_algo, covered)
    sections = {
        "header": header,
        "length": length_field,
        "id": id_field,
        "payload": payload,
        "checksum": checksum,
        "tail": tail,
    }
    raw = b"".join(sections[key] for key in sf.effective_section_order())
    if len(raw) != sf.frame_size:
        raise ProtocolError(
            f"子帧 {sf.name} 组帧长度异常：期望 {sf.frame_size} 字节，实际 {len(raw)} 字节"
        )
    return raw


def pack_payload(frame: FrameDef, values: dict[str, float]) -> bytes:
    """按字段结构打包帧内容：支持重复组、条件字段与内嵌子帧。"""
    order = frame.byteorder
    fields = frame.fields
    n = len(fields)
    by_name = {fd.name: fd for fd in fields}
    name_index = {fd.name: i for i, fd in enumerate(fields)}

    repeat_starts: dict[int, tuple[int, RepeatGroup]] = {}
    for group in frame.repeat_groups:
        indices = sorted(name_index[name] for name in group.field_names if name in name_index)
        if indices and indices == list(range(indices[0], indices[-1] + 1)):
            repeat_starts[indices[0]] = (indices[-1] + 1, group)

    cond_states = _condition_states(frame, values)
    target_cond: dict[str, ConditionalGroup] = {}
    for cond in frame.conditional_groups:
        for target in cond.field_names:
            target_cond[target] = cond

    after_map: dict[str, list[SubFrameDef]] = {}
    end_subframes: list[SubFrameDef] = []
    for sf in frame.subframes:
        if sf.after_field:
            after_map.setdefault(sf.after_field, []).append(sf)
        else:
            end_subframes.append(sf)

    out = bytearray()
    index = 0
    while index < n:
        if index in repeat_starts:
            end, group = repeat_starts[index]
            layouts, total = field_layouts(fields[index:end])
            count = max(0, int(group.count))
            for rep in range(count):
                out.extend(
                    _fill_layouts(
                        layouts,
                        total,
                        order,
                        values,
                        lambda fd, g=group, r=rep: (
                            repeat_value_key(g.name, r, fd.name),
                            f"{g.name}[{r + 1}] · {fd.display_name}",
                        ),
                    )
                )
            index = end
            continue

        run_end = index
        while run_end < n and run_end not in repeat_starts:
            run_end += 1
        run_fields = fields[index:run_end]
        included = [
            fd
            for fd in run_fields
            if fd.name not in target_cond or cond_states.get(target_cond[fd.name].name, False)
        ]
        layouts, total = field_layouts(included)
        run_bytes = _fill_layouts(
            layouts,
            total,
            order,
            values,
            lambda fd: (fd.name, fd.display_name),
        )
        end_offsets = {
            lay.fld.name: lay.byte_offset + lay.byte_size for lay in layouts
        }
        insertions: list[tuple[int, list[SubFrameDef]]] = []
        for fd in included:
            sfs = after_map.get(fd.name)
            if sfs:
                insertions.append((end_offsets[fd.name], sfs))
        cursor = 0
        for boundary, sfs in sorted(insertions, key=lambda item: item[0]):
            boundary = max(cursor, min(boundary, len(run_bytes)))
            out.extend(run_bytes[cursor:boundary])
            for sf in sfs:
                out.extend(_encode_subframe(sf, values))
            cursor = boundary
        out.extend(run_bytes[cursor:])
        index = run_end

    for sf in end_subframes:
        out.extend(_encode_subframe(sf, values))
    if len(out) > MAX_PAYLOAD_BYTES:
        raise ProtocolError(f"帧 {frame.name} 的内容超过 {MAX_PAYLOAD_BYTES} 字节")
    return bytes(out)


def encode_frame(frame: FrameDef, values: dict[str, float]) -> bytes:
    """按帧定义把物理量字典编码为完整帧。"""
    frame.validate()
    header = parse_hex_bytes(frame.header_hex)
    tail = parse_hex_bytes(frame.tail_hex)
    order = frame.byteorder

    payload = pack_payload(frame, values)

    if frame.id_bytes > 0:
        id_field = int(frame.id_value).to_bytes(frame.id_bytes, order)
    else:
        id_field = b""

    if frame.length_bytes > 0:
        length_value = _length_value_for_encode(frame, len(payload), len(id_field))
        if length_value < 0 or length_value >= 256 ** frame.length_bytes:
            raise ProtocolError(
                f"帧长值 {length_value} 超出 {frame.length_bytes} 字节范围"
            )
        length_field = length_value.to_bytes(frame.length_bytes, order)
    else:
        length_field = b""

    covered = _checksum_input(frame, header, length_field, id_field, payload, tail)
    checksum = compute_checksum(frame.checksum_algo, covered)
    if len(checksum) != frame.checksum_bytes:
        raise ProtocolError("校验字节长度与算法不一致")
    sections = {
        "header": header,
        "length": length_field,
        "id": id_field,
        "payload": payload,
        "checksum": checksum,
        "tail": tail,
    }
    result = b"".join(sections[key] for key in frame.effective_section_order())
    expected = frame.overhead_size + len(payload)
    if len(result) != expected:
        raise ProtocolError(
            f"组帧长度异常：期望 {expected} 字节，实际 {len(result)} 字节"
        )
    return result


# ---------------------------------------------------------------------------
# 帧解析
# ---------------------------------------------------------------------------

def _make_field_value(
    fd: Any,
    raw: float,
    physical: float,
    *,
    bit_offset: int = 0,
    bit_width: int = 0,
    is_bitfield: bool = False,
    repeat_group: str = "",
    repeat_index: int = 0,
    repeat_count: int = 0,
    subframe: str = "",
) -> FieldValue:
    return FieldValue(
        name=fd.name,
        label=fd.label,
        value=physical,
        raw_value=raw,
        unit=fd.unit,
        dtype=fd.dtype,
        role=fd.role,
        scale=fd.scale,
        meaning=fd.meaning_for(raw),
        bit_offset=bit_offset if is_bitfield else 0,
        bit_width=bit_width if is_bitfield else 0,
        per_bit=bool(fd.per_bit) if is_bitfield else False,
        bit_labels=(
            {
                str(key): dict(value) if isinstance(value, dict) else str(value)
                for key, value in fd.bit_labels.items()
            }
            if (is_bitfield and fd.per_bit)
            else {}
        ),
        repeat_group=repeat_group,
        repeat_index=repeat_index,
        repeat_count=repeat_count,
        subframe=subframe,
    )


def _decode_subframe(
    sf: SubFrameDef,
    raw: bytes,
) -> tuple[list[FieldValue], SubFrameResult]:
    order = sf.byteorder
    offsets = sf.section_offsets()
    sections = {
        key: raw[offset : offset + size] for key, (offset, size) in offsets.items()
    }
    if sf.id_bytes > 0:
        actual_id = int.from_bytes(sections["id"], order)
        if actual_id != sf.id_value:
            raise ProtocolError(
                f"子帧 {sf.name} 帧 ID 不匹配（期望 {sf.id_hex}，实际 0x{actual_id:0{sf.id_bytes * 2}X}）"
            )
    if sf.length_bytes > 0:
        actual_length = int.from_bytes(sections["length"], order)
        expected_length = _length_value_for_encode(sf, sf.payload_size, int(sf.id_bytes))
        if actual_length != expected_length:
            raise ProtocolError(
                f"子帧 {sf.name} 帧长字段值 {actual_length} 与帧结构计算值 {expected_length} 不符"
            )
    tail = parse_hex_bytes(sf.tail_hex)
    if sf.tail_size > 0:
        if sections["tail"] != tail:
            raise ProtocolError(
                f"子帧 {sf.name} 帧尾不匹配（期望 {sf.tail_hex.strip()}）"
            )
    if sf.checksum_algo != "none":
        covered = _checksum_input(
            sf,
            sections["header"],
            sections["length"],
            sections["id"],
            sections["payload"],
            sections["tail"],
        )
        expected_cs = compute_checksum(sf.checksum_algo, covered)
        if sections["checksum"] != expected_cs:
            raise ProtocolError(
                f"子帧 {sf.name} 校验失败（收到 {sections['checksum'].hex(' ').upper()}，"
                f"期望 {expected_cs.hex(' ').upper()}）"
            )
    layouts, total = field_layouts(sf.fields)
    sub_payload = sections["payload"]
    if len(sub_payload) != total:
        raise ProtocolError(
            f"子帧 {sf.name} 内容长度 {len(sub_payload)} 与字段定义 {total} 不一致"
        )
    fvs: list[FieldValue] = []
    for lay in layouts:
        fd = lay.fld
        if lay.is_bitfield:
            raw_value, physical = unpack_bitfield(fd, sub_payload, lay.byte_offset, order)
        else:
            raw_value, physical = unpack_field(fd, sub_payload, lay.byte_offset, order)
        fvs.append(
            _make_field_value(
                fd,
                raw_value,
                physical,
                bit_offset=lay.bit_offset,
                bit_width=lay.bit_width,
                is_bitfield=lay.is_bitfield,
                subframe=sf.name,
            )
        )
    info = SubFrameResult(
        name=sf.name,
        frame_id=sf.id_value,
        raw=raw,
        checksum_ok=True,
        after_field=sf.after_field,
    )
    return fvs, info


def _decode_payload(frame: FrameDef, payload: bytes, timestamp: float) -> ParseResult:
    order = frame.byteorder
    fields = frame.fields
    n = len(fields)
    name_index = {fd.name: i for i, fd in enumerate(fields)}

    repeat_starts: dict[int, tuple[int, RepeatGroup]] = {}
    for group in frame.repeat_groups:
        indices = sorted(name_index[name] for name in group.field_names if name in name_index)
        if indices and indices == list(range(indices[0], indices[-1] + 1)):
            repeat_starts[indices[0]] = (indices[-1] + 1, group)

    target_cond: dict[str, ConditionalGroup] = {}
    by_controller: dict[str, list[ConditionalGroup]] = {}
    for cond in frame.conditional_groups:
        by_controller.setdefault(cond.controller, []).append(cond)
        for target in cond.field_names:
            target_cond[target] = cond

    after_map: dict[str, list[SubFrameDef]] = {}
    end_subframes: list[SubFrameDef] = []
    for sf in frame.subframes:
        if sf.after_field:
            after_map.setdefault(sf.after_field, []).append(sf)
        else:
            end_subframes.append(sf)

    fvs: list[FieldValue] = []
    sf_infos: list[SubFrameResult] = []
    states: dict[str, bool] = {}
    pos = 0
    index = 0
    total_len = len(payload)

    while index < n:
        if index in repeat_starts:
            end, group = repeat_starts[index]
            layouts, total = field_layouts(fields[index:end])
            count = max(0, int(group.count))
            for rep in range(count):
                if pos + total > total_len:
                    raise ProtocolError(
                        f"帧 {frame.name} 内容长度 {total_len} 与字段结构解析不一致"
                    )
                for lay in layouts:
                    fd = lay.fld
                    if lay.is_bitfield:
                        raw_value, physical = unpack_bitfield(fd, payload, pos + lay.byte_offset, order)
                    else:
                        raw_value, physical = unpack_field(fd, payload, pos + lay.byte_offset, order)
                    fvs.append(
                        _make_field_value(
                            fd,
                            raw_value,
                            physical,
                            bit_offset=lay.bit_offset,
                            bit_width=lay.bit_width,
                            is_bitfield=lay.is_bitfield,
                            repeat_group=group.name,
                            repeat_index=rep,
                            repeat_count=count,
                        )
                    )
                pos += total
            index = end
            continue

        fd = fields[index]
        if fd.is_bitfield:
            group_fields: list[FieldDef] = []
            j = index
            while j < n and fields[j].is_bitfield:
                if group_fields and int(fields[j].bit_offset) == 0:
                    break
                group_fields.append(fields[j])
                j += 1
            layouts, total = field_layouts(group_fields)
            if pos + total > total_len:
                raise ProtocolError(
                    f"帧 {frame.name} 内容长度 {total_len} 与字段结构解析不一致"
                )
            for lay in layouts:
                member = lay.fld
                raw_value, physical = unpack_bitfield(member, payload, pos + lay.byte_offset, order)
                fvs.append(
                    _make_field_value(
                        member,
                        raw_value,
                        physical,
                        bit_offset=lay.bit_offset,
                        bit_width=lay.bit_width,
                        is_bitfield=True,
                    )
                )
            pos += total
            index = j
            continue

        cond = target_cond.get(fd.name)
        if cond is not None and not states.get(cond.name, False):
            index += 1
            continue
        if pos + fd.size > total_len:
            raise ProtocolError(
                f"帧 {frame.name} 内容长度 {total_len} 与字段结构解析不一致"
            )
        raw_value, physical = unpack_field(fd, payload, pos, order)
        pos += fd.size
        fvs.append(_make_field_value(fd, raw_value, physical))
        for cg in by_controller.get(fd.name, []):
            states[cg.name] = cg.matches(raw_value)
        for sf in after_map.get(fd.name, []):
            if pos + sf.frame_size > total_len:
                raise ProtocolError(
                    f"帧 {frame.name} 内嵌子帧 {sf.name} 内容长度不足"
                )
            raw_sf = payload[pos : pos + sf.frame_size]
            sf_fvs, info = _decode_subframe(sf, raw_sf)
            fvs.extend(sf_fvs)
            sf_infos.append(info)
            pos += sf.frame_size
        index += 1

    for sf in end_subframes:
        if pos + sf.frame_size > total_len:
            raise ProtocolError(f"帧 {frame.name} 内嵌子帧 {sf.name} 内容长度不足")
        raw_sf = payload[pos : pos + sf.frame_size]
        sf_fvs, info = _decode_subframe(sf, raw_sf)
        fvs.extend(sf_fvs)
        sf_infos.append(info)
        pos += sf.frame_size

    if pos != total_len:
        raise ProtocolError(
            f"帧 {frame.name} 内容长度 {total_len} 与字段结构解析 {pos} 不一致"
        )
    return ParseResult(
        timestamp=timestamp,
        frame_name=frame.name,
        direction=frame.direction,
        frame_id=frame.id_value,
        raw=b"",  # 由调用方填入完整原始帧
        field_values=fvs,
        checksum_ok=True,
        frame=frame,
        channel=int(frame.channel),
        subframes=sf_infos,
    )


def _scan_subframe(sf: SubFrameDef, data: bytes, pos: int) -> tuple[str, Any]:
    header = parse_hex_bytes(sf.header_hex)
    available = len(data) - pos
    if header:
        if available < len(header):
            return (
                ("need", None)
                if header.startswith(data[pos : pos + max(0, available)])
                else ("bad", f"子帧 {sf.name} 帧头不匹配")
            )
        if data[pos : pos + len(header)] != header:
            return ("bad", f"子帧 {sf.name} 帧头不匹配")
    if available < sf.frame_size:
        return ("need", None)
    raw = data[pos : pos + sf.frame_size]
    offsets = sf.section_offsets()
    order = sf.byteorder

    def section(key: str) -> bytes:
        offset, size = offsets[key]
        return raw[offset : offset + size]

    if sf.id_bytes > 0:
        actual_id = int.from_bytes(section("id"), order)
        if actual_id != sf.id_value:
            return ("bad", f"子帧 {sf.name} 帧 ID 不匹配")
    if sf.length_bytes > 0:
        actual_length = int.from_bytes(section("length"), order)
        expected = _length_value_for_encode(sf, sf.payload_size, int(sf.id_bytes))
        if actual_length != expected:
            return (
                "bad",
                f"子帧 {sf.name} 帧长字段值 {actual_length} 与帧结构计算值 {expected} 不符",
            )
    tail = parse_hex_bytes(sf.tail_hex)
    if tail and section("tail") != tail:
        return ("bad", f"子帧 {sf.name} 帧尾不匹配")
    return ("ok", None)


def _scan_payload_consumed(frame: FrameDef, data: bytes) -> tuple[str, Any]:
    """按动态字段结构扫描帧内容，返回所需的内容字节数。"""
    order = frame.byteorder
    fields = frame.fields
    n = len(fields)
    name_index = {fd.name: i for i, fd in enumerate(fields)}
    repeat_starts: dict[int, tuple[int, RepeatGroup]] = {}
    for group in frame.repeat_groups:
        indices = sorted(name_index[name] for name in group.field_names if name in name_index)
        if indices and indices == list(range(indices[0], indices[-1] + 1)):
            repeat_starts[indices[0]] = (indices[-1] + 1, group)
    target_cond: dict[str, ConditionalGroup] = {}
    by_controller: dict[str, list[ConditionalGroup]] = {}
    for cond in frame.conditional_groups:
        by_controller.setdefault(cond.controller, []).append(cond)
        for target in cond.field_names:
            target_cond[target] = cond
    after_map: dict[str, list[SubFrameDef]] = {}
    end_subframes: list[SubFrameDef] = []
    for sf in frame.subframes:
        if sf.after_field:
            after_map.setdefault(sf.after_field, []).append(sf)
        else:
            end_subframes.append(sf)

    states: dict[str, bool] = {}
    pos = 0
    index = 0
    available = len(data)

    def consume_subframes(sf_list: list[SubFrameDef]) -> tuple[str, Any]:
        nonlocal pos
        for sf in sf_list:
            status, message = _scan_subframe(sf, data, pos)
            if status != "ok":
                return status, message
            pos += sf.frame_size
        return ("ok", None)

    while index < n:
        if index in repeat_starts:
            end, group = repeat_starts[index]
            _layouts, unit_total = field_layouts(fields[index:end])
            need = unit_total * max(0, int(group.count))
            if pos + need > available:
                return ("need", None)
            pos += need
            index = end
            continue

        fd = fields[index]
        if fd.is_bitfield:
            group_fields: list[FieldDef] = []
            j = index
            while j < n and fields[j].is_bitfield:
                if group_fields and int(fields[j].bit_offset) == 0:
                    break
                group_fields.append(fields[j])
                j += 1
            _layouts, total = field_layouts(group_fields)
            if pos + total > available:
                return ("need", None)
            pos += total
            index = j
            continue

        cond = target_cond.get(fd.name)
        if cond is not None and not states.get(cond.name, False):
            index += 1
            continue
        controllers = by_controller.get(fd.name, [])
        if controllers:
            if pos + fd.size > available:
                return ("need", None)
            raw_value, _physical = unpack_field(fd, data, pos, order)
            for cg in controllers:
                states[cg.name] = cg.matches(raw_value)
        if pos + fd.size > available:
            return ("need", None)
        pos += fd.size
        status, message = consume_subframes(after_map.get(fd.name, []))
        if status != "ok":
            return status, message
        index += 1

    status, message = consume_subframes(end_subframes)
    if status != "ok":
        return status, message
    return ("ok", pos)


def _length_mismatch_message(
    frame: FrameDef, actual_length: int, payload_len: int, expected_length: int
) -> str:
    parts = frame.effective_length_parts()
    if "payload" in parts:
        base = expected_length - payload_len
        actual_payload = actual_length - base
        if actual_payload < 0 or actual_payload > MAX_PAYLOAD_BYTES:
            return f"帧 {frame.name} 帧长字段值 {actual_length} 与帧结构不符"
        return (
            f"帧 {frame.name} 帧长字段表明内容 {actual_payload} 字节，"
            f"与字段结构解析 {payload_len} 字节不一致"
        )
    return (
        f"帧 {frame.name} 帧长字段值 {actual_length} 与所选部分计算值 {expected_length} 不符"
    )


def _probe_frame(
    frame: FrameDef,
    buf: bytes | bytearray,
    timestamp: float,
) -> tuple[str, Any]:
    """尝试在缓冲区起始位置匹配一个帧。

    返回 (status, payload):
      - ("need", None)         数据不完整，等待更多字节
      - ("nomatch", None)      不是该帧
      - ("bad", reason)        帧头/ID 匹配但帧长、帧尾或校验异常
      - ("ok", ParseResult)    完整且校验通过
    """
    header = parse_hex_bytes(frame.header_hex)
    hlen = len(header)
    if hlen:
        if len(buf) < hlen:
            return ("need", None) if header.startswith(bytes(buf)) else ("nomatch", None)
        if bytes(buf[:hlen]) != header:
            return ("nomatch", None)

    order = frame.byteorder
    fixed_sizes = {
        "header": frame.header_size,
        "length": int(frame.length_bytes),
        "id": int(frame.id_bytes),
        "checksum": frame.checksum_bytes,
        "tail": frame.tail_size,
    }
    payload_offset = 0
    early_id_offset: int | None = None
    prefix = 0
    for key in frame.effective_section_order():
        if key == "payload":
            payload_offset = prefix
            break
        if key == "id":
            early_id_offset = prefix
        prefix += fixed_sizes[key]

    # 帧 ID 位于帧内容之前时优先校验，用于快速区分同帧头的多帧
    if frame.id_bytes > 0 and early_id_offset is not None:
        if len(buf) >= early_id_offset + frame.id_bytes:
            id_value = int.from_bytes(
                bytes(buf[early_id_offset : early_id_offset + frame.id_bytes]), order
            )
            if id_value != frame.id_value:
                return ("nomatch", None)

    scan_data = bytes(buf[payload_offset:]) if len(buf) > payload_offset else b""
    scan_status, scan_value = _scan_payload_consumed(frame, scan_data)
    if scan_status == "need":
        return ("need", None)
    if scan_status == "bad":
        return ("bad", str(scan_value))
    payload_len = int(scan_value)

    sizes = {**fixed_sizes, "payload": payload_len}
    offsets: dict[str, tuple[int, int]] = {}
    total = 0
    for key in frame.effective_section_order():
        offsets[key] = (total, sizes[key])
        total += sizes[key]
    if len(buf) < total:
        return ("need", None)

    raw = bytes(buf[:total])
    sections = {
        key: raw[offset : offset + size] for key, (offset, size) in offsets.items()
    }
    payload = sections["payload"]
    checksum_at = sections["checksum"]
    tail_bytes = sections["tail"]

    if frame.id_bytes > 0:
        actual_id = int.from_bytes(sections["id"], order)
        if actual_id != frame.id_value:
            return ("nomatch", None)

    if frame.length_bytes > 0:
        actual_length = int.from_bytes(sections["length"], order)
        expected_length = _length_value_for_encode(frame, payload_len, int(frame.id_bytes))
        if actual_length != expected_length:
            return (
                "bad",
                _length_mismatch_message(frame, actual_length, payload_len, expected_length),
            )

    tail = parse_hex_bytes(frame.tail_hex)
    if tail and tail_bytes != tail:
        return ("bad", f"帧 {frame.name} 帧尾不匹配（期望 {frame.tail_hex.strip()}）")

    if frame.checksum_algo != "none":
        covered = _checksum_input(
            frame, sections["header"], sections["length"], sections["id"], payload, tail_bytes
        )
        expected_cs = compute_checksum(frame.checksum_algo, covered)
        if checksum_at != expected_cs:
            return (
                "bad",
                f"帧 {frame.name} 校验失败（收到 {checksum_at.hex(' ').upper()}，"
                f"期望 {expected_cs.hex(' ').upper()}）",
            )

    try:
        result = _decode_payload(frame, payload, timestamp)
    except (ProtocolError, struct.error) as exc:
        return ("bad", f"帧 {frame.name} 解析失败：{exc}")
    result.raw = raw
    result.checksum_ok = True
    return ("ok", result)


def _validate_length_value(frame: FrameDef, length_value: int, expected_payload: int) -> str | None:
    """校验帧长字段值是否与帧定义一致，返回错误信息或 None。"""
    length_parts = frame.effective_length_parts()
    sizes = frame.part_sizes()
    base = sum(sizes[p] for p in length_parts if p != "payload")
    if "payload" in length_parts:
        payload_len = length_value - base
        if payload_len < 0 or payload_len > MAX_PAYLOAD_BYTES:
            return f"帧 {frame.name} 帧长字段值 {length_value} 与帧结构不符"
        if payload_len != expected_payload:
            return (
                f"帧 {frame.name} 帧长字段表明内容 {payload_len} 字节，"
                f"与字段定义 {expected_payload} 字节不一致"
            )
    else:
        if expected_payload > MAX_PAYLOAD_BYTES:
            return f"帧 {frame.name} 帧长字段值 {length_value} 与帧结构不符"
        if length_value != base:
            return f"帧 {frame.name} 帧长字段值 {length_value} 与所选部分计算值 {base} 不符"
    return None


def decode_single_frame(
    protocol: ProtocolDef,
    raw: bytes,
    timestamp: float | None = None,
) -> ParseResult:
    """解析一段恰好为完整帧的数据，失败时抛出 ProtocolError。"""
    ts = time.time() if timestamp is None else timestamp
    candidates = sorted(protocol.rx_frames + protocol.tx_frames, key=lambda f: -len(parse_hex_bytes(f.header_hex)))
    reasons: list[str] = []
    for frame in candidates:
        status, payload = _probe_frame(frame, raw, ts)
        if status == "ok":
            if len(payload.raw) == len(raw):
                return payload
            reasons.append(f"{frame.name}：原始数据末尾有多余字节")
        elif status == "bad":
            reasons.append(str(payload))
        elif status == "need":
            reasons.append(f"{frame.name}：数据长度不足")
    raise ProtocolError("；".join(reasons) if reasons else "没有匹配的帧定义")


class StreamDecoder:
    """面向字节流的帧同步解析器，处理粘包、拆包、噪声与校验错误。"""

    def __init__(self, protocol: ProtocolDef, channel: int = 1):
        self.protocol = protocol
        self.channel = max(1, int(channel))
        self._buffer = bytearray()
        self.discarded_bytes = 0
        self.frames_ok = 0
        self.frames_bad = 0
        self._rx_frames = self._collect_rx_frames(protocol)

    def _collect_rx_frames(self, protocol: ProtocolDef) -> list[FrameDef]:
        return sorted(
            (f for f in protocol.rx_frames if int(f.channel) == self.channel),
            key=lambda f: -len(parse_hex_bytes(f.header_hex)),
        )

    @property
    def buffered_bytes(self) -> int:
        return len(self._buffer)

    def reset(self) -> None:
        self._buffer.clear()
        self.discarded_bytes = 0
        self.frames_ok = 0
        self.frames_bad = 0

    def set_protocol(self, protocol: ProtocolDef) -> None:
        self.protocol = protocol
        self._rx_frames = self._collect_rx_frames(protocol)
        self.reset()

    def feed(self, data: bytes, timestamp: float | None = None) -> tuple[list[ParseResult], list[FrameError]]:
        if not data:
            return [], []
        ts = time.time() if timestamp is None else timestamp
        self._buffer.extend(data)
        frames: list[ParseResult] = []
        errors: list[FrameError] = []
        buf = self._buffer

        while buf:
            need_more = False
            acted = False
            for frame in self._rx_frames:
                status, payload = _probe_frame(frame, buf, ts)
                if status == "need":
                    need_more = True
                    continue
                if status == "nomatch":
                    continue
                if status == "bad":
                    self.frames_bad += 1
                    errors.append(
                        FrameError(
                            timestamp=ts,
                            message=str(payload),
                            raw_prefix=bytes(buf[:24]),
                            frame_name=frame.name,
                            channel=self.channel,
                        )
                    )
                    del buf[:1]
                    self.discarded_bytes += 1
                    acted = True
                    break
                # status == "ok"
                result: ParseResult = payload
                result.channel = self.channel
                consumed = len(result.raw)
                del buf[:consumed]
                self.frames_ok += 1
                frames.append(result)
                acted = True
                break
            if acted:
                continue
            if need_more:
                break
            del buf[:1]
            self.discarded_bytes += 1
        return frames, errors


def frame_layout_segments(frame: FrameDef) -> list[tuple[str, str, int]]:
    """返回界面布局条所需的 (key, 标签, 字节数) 列表（按帧结构实际顺序）。"""
    sizes = frame.part_sizes()
    segments: list[tuple[str, str, int]] = []
    for key in frame.effective_section_order():
        size = sizes[key]
        if key == "payload":
            segments.append(("payload", f"帧内容 · {len(frame.fields)} 字段", size))
        elif size > 0:
            segments.append((key, FRAME_PART_LABELS[key], size))
    return segments
