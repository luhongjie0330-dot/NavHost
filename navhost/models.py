"""协议数据模型：字段、帧与协议的校验、序列化。"""
from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ProtocolError(ValueError):
    """协议定义或帧编解码错误。"""


DTYPE_INFO: dict[str, dict[str, Any]] = {
    "uint8": {"fmt": "B", "size": 1, "kind": "uint", "label": "uint8 · 无符号 8 位"},
    "uint16": {"fmt": "H", "size": 2, "kind": "uint", "label": "uint16 · 无符号 16 位"},
    "uint32": {"fmt": "I", "size": 4, "kind": "uint", "label": "uint32 · 无符号 32 位"},
    "uint64": {"fmt": "Q", "size": 8, "kind": "uint", "label": "uint64 · 无符号 64 位"},
    "int8": {"fmt": "b", "size": 1, "kind": "int", "label": "int8 · 有符号 8 位"},
    "int16": {"fmt": "h", "size": 2, "kind": "int", "label": "int16 · 有符号 16 位"},
    "int32": {"fmt": "i", "size": 4, "kind": "int", "label": "int32 · 有符号 32 位"},
    "int64": {"fmt": "q", "size": 8, "kind": "int", "label": "int64 · 有符号 64 位"},
    "float32": {"fmt": "f", "size": 4, "kind": "float", "label": "float · 单精度 32 位"},
    "float64": {"fmt": "d", "size": 8, "kind": "float", "label": "double · 双精度 64 位"},
}

BYTEORDER_LABELS = {"little": "小端序 (LE)", "big": "大端序 (BE)"}
DIRECTION_LABELS = {"recv": "接收帧", "tx": "发送帧"}
DIRECTION_SHORT = {"recv": "RX", "tx": "TX"}
MAX_CHANNELS = 8

LENGTH_MODE_LABELS = {
    "payload": "仅帧内容长度",
    "id_payload": "帧 ID + 帧内容长度",
    "total": "整帧总长度",
}

CHECKSUM_INFO: dict[str, dict[str, Any]] = {
    "none": {"size": 0, "label": "无校验"},
    "sum8": {"size": 1, "label": "SUM8 · 1 字节累加和"},
    "xor8": {"size": 1, "label": "XOR8 · 1 字节异或"},
    "crc16_modbus": {"size": 2, "label": "CRC16-MODBUS · 2 字节(小端)"},
    "crc16_ccitt": {"size": 2, "label": "CRC16-CCITT · 2 字节(大端)"},
    "crc32": {"size": 4, "label": "CRC32 · 4 字节(大端)"},
}

CHECKSUM_SCOPE_LABELS = {
    "payload": "仅帧内容",
    "id_payload": "帧 ID + 帧内容",
    "header_payload": "帧头至帧内容",
}

# 帧结构各部分（固定布局顺序），用于帧长字段与校验范围的任意组合
FRAME_PART_ORDER = ("header", "length", "id", "payload", "checksum", "tail")

FRAME_PART_LABELS = {
    "header": "帧头",
    "length": "帧长",
    "id": "帧 ID",
    "payload": "帧内容",
    "checksum": "校验",
    "tail": "帧尾",
}

MAX_REPEAT_COUNT = 64

CONDITION_OPS: dict[str, str] = {
    "==": "等于",
    "!=": "不等于",
    ">": "大于",
    ">=": "大于等于",
    "<": "小于",
    "<=": "小于等于",
}

LENGTH_MODE_PARTS: dict[str, tuple[str, ...]] = {
    "payload": ("payload",),
    "id_payload": ("id", "payload"),
    "total": ("header", "length", "id", "payload", "checksum", "tail"),
}

CHECKSUM_SCOPE_PARTS: dict[str, tuple[str, ...]] = {
    "payload": ("payload",),
    "id_payload": ("id", "payload"),
    "header_payload": ("header", "length", "id", "payload"),
}

_BIT_SPEC_RE = re.compile(r"^(\d+)\s*(?::|：|,|/|\+|-)\s*(\d+)$")
_VALUE_PAIR_RE = re.compile(r"^(-?(?:0[xX][0-9a-fA-F]+|\d+))\s*(?:=|:|：)\s*(.*)$")


def parse_bit_spec(text: str) -> tuple[int, int]:
    """解析位域定义文本：'0:2' 表示从组首 bit0 开始的 2 位；留空表示普通字节字段。"""
    raw = (text or "").strip()
    if not raw:
        return 0, 0
    cleaned = raw.lower().replace("bit", "").replace("位", "").strip()
    match = _BIT_SPEC_RE.match(cleaned)
    if not match:
        raise ProtocolError(f"位域格式应为「偏移:位宽」，例如 0:2（当前：{text!r}）")
    offset, width = int(match.group(1)), int(match.group(2))
    if width <= 0:
        raise ProtocolError("位域的位宽必须大于 0")
    return offset, width


def format_bit_spec(offset: int, width: int) -> str:
    return f"{int(offset)}:{int(width)}" if int(width) > 0 else ""


def parse_value_map(text: str) -> dict[str, str]:
    """解析取值含义文本，如 '0=待机, 1=定位'，返回 {原始值: 含义}。"""
    result: dict[str, str] = {}
    for chunk in re.split(r"[,，;；\n]+", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        match = _VALUE_PAIR_RE.match(chunk)
        if not match:
            raise ProtocolError(f"取值含义格式应为「原始值=含义」，例如 0=待机（当前：{chunk!r}）")
        try:
            key = int(match.group(1), 0)
        except ValueError as exc:
            raise ProtocolError(f"取值含义中的原始值不是整数：{chunk!r}") from exc
        result[str(key)] = match.group(2).strip()
    return result


def format_value_map(mapping: dict[str, str] | None) -> str:
    if not mapping:
        return ""

    def _sort_key(item: tuple[str, str]) -> tuple[int, int | str]:
        try:
            return (0, int(item[0]))
        except (TypeError, ValueError):
            return (1, str(item[0]))

    return ", ".join(f"{key}={value}" for key, value in sorted(mapping.items(), key=_sort_key))


def legacy_length_mode(parts: list[str]) -> str:
    chosen = tuple(p for p in FRAME_PART_ORDER if p in set(parts))
    for mode, preset in LENGTH_MODE_PARTS.items():
        if chosen == tuple(p for p in FRAME_PART_ORDER if p in preset):
            return mode
    return "custom"


def legacy_checksum_scope(parts: list[str]) -> str:
    chosen = tuple(p for p in FRAME_PART_ORDER if p in set(parts))
    for scope, preset in CHECKSUM_SCOPE_PARTS.items():
        if chosen == tuple(p for p in FRAME_PART_ORDER if p in preset):
            return scope
    return "custom"

ROLE_LABELS: dict[str, str] = {
    "none": "普通字段",
    "lat": "纬度 (°)",
    "lon": "经度 (°)",
    "alt": "海拔高度 (m)",
    "ref_lat": "参考纬度 (°)",
    "ref_lon": "参考经度 (°)",
    "ref_alt": "参考海拔 (m)",
    "speed": "地面速度 (m/s)",
    "heading": "航向角 (°)",
    "accuracy_h": "水平精度 (m)",
    "accuracy_v": "垂直精度 (m)",
}

NAV_ROLES = ("lat", "lon", "alt", "ref_lat", "ref_lon", "ref_alt", "speed", "heading", "accuracy_h", "accuracy_v")

_HEX_CLEAN = re.compile(r"0[xX]|[^0-9a-fA-F]")


def parse_hex_bytes(text: str) -> bytes:
    """把 'AA 55' / 'AA55' / '0xAA,0x55' 解析为字节串。"""
    cleaned = _HEX_CLEAN.sub("", text or "")
    if not cleaned:
        return b""
    if len(cleaned) % 2:
        raise ProtocolError(f"十六进制字节串长度必须为偶数：{text!r}")
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ProtocolError(f"无法解析十六进制字节串：{text!r}") from exc


def normalize_hex(text: str) -> str:
    """规范化为大写、空格分隔的十六进制文本。"""
    return " ".join(f"{b:02X}" for b in parse_hex_bytes(text))


def checksum_size(algo: str) -> int:
    if algo not in CHECKSUM_INFO:
        raise ProtocolError(f"未知校验算法：{algo}")
    return int(CHECKSUM_INFO[algo]["size"])


def normalize_bit_states(value: Any) -> dict[str, str]:
    """把单个 bit 的含义规范化为 {"0": ..., "1": ...}；兼容旧的单文本含义（同时作用于 0/1）。"""
    if isinstance(value, str):
        text = value.strip()
        return {"0": text, "1": text} if text else {}
    if isinstance(value, dict):
        states: dict[str, str] = {}
        for state, text in value.items():
            key = str(state).strip()
            if key not in ("0", "1"):
                raise ProtocolError(f"bit 的取值只能是 0 或 1，不能是 {state!r}")
            if isinstance(text, str) and text.strip():
                states[key] = text.strip()
        return states
    raise ProtocolError("bit 含义必须为 {0: 含义, 1: 含义} 映射或文本")


def clone_bit_labels(labels: dict[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in (labels or {}).items():
        result[str(key)] = dict(value) if isinstance(value, dict) else value
    return result


def bit_state_label(bit_labels: dict[str, Any] | None, bit: int, value: int) -> str:
    """读取某个 bit 在指定取值（0 或 1）下的含义；未配置时返回空串。"""
    entry = (bit_labels or {}).get(str(bit))
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        text = entry.get(str(int(value)), "")
        return text.strip() if isinstance(text, str) else ""
    return ""


def format_bit_states(entry: Any) -> str:
    """把一个 bit 的 0/1 含义格式化为文本，例如 “0=未使能 / 1=使能”。"""
    if isinstance(entry, str):
        return entry.strip()
    if not isinstance(entry, dict):
        return ""
    parts: list[str] = []
    for state in ("0", "1"):
        text = entry.get(state)
        if isinstance(text, str) and text.strip():
            parts.append(f"{state}={text.strip()}")
    return " / ".join(parts)


@dataclass
class FieldDef:
    name: str
    label: str = ""
    dtype: str = "float32"
    scale: float = 1.0
    unit: str = ""
    role: str = "none"
    bit_offset: int = 0
    bit_width: int = 0
    value_map: dict[str, str] = field(default_factory=dict)
    per_bit: bool = False
    bit_labels: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def size(self) -> int:
        return int(DTYPE_INFO[self.dtype]["size"])

    @property
    def is_bitfield(self) -> bool:
        return int(self.bit_width) > 0

    @property
    def bit_spec(self) -> str:
        return format_bit_spec(int(self.bit_offset), int(self.bit_width)) if self.is_bitfield else ""

    @property
    def display_name(self) -> str:
        label = (self.label or "").strip()
        return f"{label} ({self.name})" if label and label != self.name else self.name

    def raw_limits(self) -> tuple[int, int]:
        """原始值可表示范围：普通整数字段按数据类型，位域字段按位宽与符号。"""
        info = DTYPE_INFO[self.dtype]
        width = int(self.bit_width) if self.is_bitfield else int(info["size"]) * 8
        if info["kind"] == "int":
            return -(2 ** (width - 1)), 2 ** (width - 1) - 1
        return 0, 2**width - 1

    def meaning_for(self, raw_value: float | int) -> str:
        if not self.value_map:
            return ""
        try:
            key = str(int(round(float(raw_value))))
        except (TypeError, ValueError):
            return ""
        return str(self.value_map.get(key, ""))

    def validate(self, index: int) -> None:
        where = f"第 {index + 1} 个字段"
        if not (self.name or "").strip():
            raise ProtocolError(f"{where}缺少字段名")
        if len(self.name) > 40:
            raise ProtocolError(f"字段名过长：{self.name}")
        if self.dtype not in DTYPE_INFO:
            raise ProtocolError(f"字段 {self.name} 的类型不受支持：{self.dtype}")
        try:
            scale = float(self.scale)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"字段 {self.name} 的比例因子无效") from exc
        if not math.isfinite(scale) or scale == 0:
            raise ProtocolError(f"字段 {self.name} 的比例因子必须为非零有限数")
        if self.role not in ROLE_LABELS:
            raise ProtocolError(f"字段 {self.name} 的语义角色无效：{self.role}")

        bit_offset, bit_width = int(self.bit_offset), int(self.bit_width)
        if bit_offset < 0 or bit_width < 0:
            raise ProtocolError(f"字段 {self.name} 的位偏移与位宽不能为负数")
        if bit_width == 0:
            if bit_offset != 0:
                raise ProtocolError(f"字段 {self.name} 未启用位域时，位偏移应为 0")
            if self.per_bit:
                raise ProtocolError(f"字段 {self.name} 未启用位域，不能开启按 bit 取值")
        else:
            if bit_width > 64:
                raise ProtocolError(f"字段 {self.name} 的位宽不能超过 64 位")
            if DTYPE_INFO[self.dtype]["kind"] == "float":
                raise ProtocolError(f"字段 {self.name} 为浮点类型，不能定义为位域")
            if bit_offset + bit_width > 65536:
                raise ProtocolError(f"字段 {self.name} 的位域超出可表示范围")
            if self.per_bit:
                if not isinstance(self.bit_labels, dict):
                    raise ProtocolError(f"字段 {self.name} 的 bit 含义必须为键值映射")
                for bit_key, states in self.bit_labels.items():
                    try:
                        bit_index = int(str(bit_key), 0)
                    except ValueError as exc:
                        raise ProtocolError(
                            f"字段 {self.name} 的 bit 索引 {bit_key!r} 不是整数"
                        ) from exc
                    if not 0 <= bit_index < bit_width:
                        raise ProtocolError(
                            f"字段 {self.name} 的 bit 索引 {bit_index} 超出位宽范围 0~{bit_width - 1}"
                        )
                    if isinstance(states, str):
                        continue
                    if not isinstance(states, dict):
                        raise ProtocolError(
                            f"字段 {self.name} 的 bit {bit_index} 含义必须为 0/1 取值映射"
                        )
                    for state_key, text in states.items():
                        if str(state_key) not in ("0", "1"):
                            raise ProtocolError(
                                f"字段 {self.name} 的 bit {bit_index} 只能配置取 0 或取 1 的含义"
                            )
                        if not isinstance(text, str):
                            raise ProtocolError(f"字段 {self.name} 的 bit 含义必须为文本")

        if self.value_map:
            if not isinstance(self.value_map, dict):
                raise ProtocolError(f"字段 {self.name} 的取值含义必须为键值映射")
            kind = DTYPE_INFO[self.dtype]["kind"]
            if kind == "float":
                raise ProtocolError(f"字段 {self.name} 为浮点类型，不支持取值含义映射")
            lo, hi = self.raw_limits()
            for raw_key, text in self.value_map.items():
                try:
                    number = int(str(raw_key), 0)
                except ValueError as exc:
                    raise ProtocolError(
                        f"字段 {self.name} 的取值含义键 {raw_key!r} 不是整数"
                    ) from exc
                if not lo <= number <= hi:
                    raise ProtocolError(
                        f"字段 {self.name} 的取值 {number} 超出可表示原始值范围 [{lo}, {hi}]"
                    )
                if not isinstance(text, str):
                    raise ProtocolError(f"字段 {self.name} 的取值含义必须为文本")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "label": self.label,
            "dtype": self.dtype,
            "scale": self.scale,
            "unit": self.unit,
            "role": self.role,
        }
        if self.is_bitfield:
            data["bit_offset"] = int(self.bit_offset)
            data["bit_width"] = int(self.bit_width)
        if self.is_bitfield and self.per_bit:
            data["per_bit"] = True
            normalized_labels: dict[str, dict[str, str]] = {}
            for key, value in sorted(
                self.bit_labels.items(),
                key=lambda kv: (0, int(kv[0])) if str(kv[0]).lstrip("-").isdigit() else (1, str(kv[0])),
            ):
                try:
                    states = normalize_bit_states(value)
                except ProtocolError:
                    states = {}
                if states:
                    normalized_labels[str(key)] = states
            if normalized_labels:
                data["bit_labels"] = normalized_labels
        if self.value_map:
            data["value_map"] = {
                str(key): str(value)
                for key, value in sorted(
                    self.value_map.items(),
                    key=lambda kv: (0, int(kv[0])) if str(kv[0]).lstrip("-").isdigit() else (1, str(kv[0])),
                )
            }
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FieldDef":
        raw_map = data.get("value_map") or {}
        value_map: dict[str, str] = {}
        if isinstance(raw_map, dict):
            for key, value in raw_map.items():
                try:
                    normalized = str(int(str(key), 0)) if str(key).strip() else str(key)
                except ValueError:
                    try:
                        normalized = str(int(str(key)))
                    except ValueError:
                        normalized = str(key)
                value_map[normalized] = str(value)
        elif isinstance(raw_map, str):
            try:
                value_map = parse_value_map(raw_map)
            except ProtocolError:
                value_map = {}
        raw_bit_labels = data.get("bit_labels") or {}
        bit_labels: dict[str, dict[str, str]] = {}
        if isinstance(raw_bit_labels, dict):
            for key, value in raw_bit_labels.items():
                try:
                    normalized_bit = str(int(str(key), 0)) if str(key).strip() else str(key)
                except ValueError:
                    normalized_bit = str(key)
                try:
                    states = normalize_bit_states(value)
                except ProtocolError:
                    states = {}
                if states:
                    bit_labels[normalized_bit] = states
        return cls(
            name=str(data.get("name", "")),
            label=str(data.get("label", "")),
            dtype=str(data.get("dtype", "float32")),
            scale=float(data.get("scale", 1.0) or 0),
            unit=str(data.get("unit", "")),
            role=str(data.get("role", "none")),
            bit_offset=int(data.get("bit_offset", 0) or 0),
            bit_width=int(data.get("bit_width", 0) or 0),
            value_map=value_map,
            per_bit=bool(data.get("per_bit", False)),
            bit_labels=bit_labels,
        )


@dataclass(frozen=True)
class FieldLayout:
    """字段在帧内容中的布局信息；连续位域字段共享一个位域组容器。"""

    fld: FieldDef
    byte_offset: int
    byte_size: int
    is_bitfield: bool = False
    bit_offset: int = 0
    bit_width: int = 0


def field_layouts(fields: list[FieldDef]) -> tuple[list[FieldLayout], int]:
    """计算字段布局与帧内容总字节数。

    普通字段按数据类型字节数紧密排列。位域字段组成位域组：位偏移为 0 的位域字段
    开始一个新的位域组，后续位偏移大于 0 的连续位域字段继续排布在该组容器中；
    组占用 ceil((最大位偏移 + 位宽) / 8) 字节，位偏移从组首字节的 bit0 起算
    （字节内按 LSB 递增），组结束后回到字节对齐。
    """
    layouts: list[FieldLayout] = []
    pos = 0
    index = 0
    total = len(fields)
    while index < total:
        fd = fields[index]
        if fd.is_bitfield:
            group: list[FieldDef] = []
            while index < total and fields[index].is_bitfield:
                if group and int(fields[index].bit_offset) == 0:
                    break
                group.append(fields[index])
                index += 1
            occupied: list[tuple[int, int, str]] = []
            max_end = 0
            for member in group:
                offset, width = int(member.bit_offset), int(member.bit_width)
                if width <= 0 or offset < 0:
                    raise ProtocolError(f"字段 {member.name} 的位域定义无效")
                if width > 64:
                    raise ProtocolError(f"字段 {member.name} 的位宽不能超过 64 位")
                if member.dtype not in DTYPE_INFO:
                    raise ProtocolError(f"字段 {member.name} 的类型不受支持：{member.dtype}")
                if DTYPE_INFO[member.dtype]["kind"] == "float":
                    raise ProtocolError(f"字段 {member.name} 为浮点类型，不能定义为位域")
                end = offset + width
                for begin, other_end, other_name in occupied:
                    if offset < other_end and begin < end:
                        raise ProtocolError(
                            f"帧内容中位域重叠：字段 {member.name}（bit {offset}~{end - 1}）"
                            f"与字段 {other_name}（bit {begin}~{other_end - 1}）"
                        )
                occupied.append((offset, end, member.name))
                max_end = max(max_end, end)
            group_bytes = max(1, (max_end + 7) // 8)
            for member in group:
                layouts.append(
                    FieldLayout(
                        fld=member,
                        byte_offset=pos,
                        byte_size=group_bytes,
                        is_bitfield=True,
                        bit_offset=int(member.bit_offset),
                        bit_width=int(member.bit_width),
                    )
                )
            pos += group_bytes
        else:
            if int(fd.bit_offset) != 0:
                raise ProtocolError(f"字段 {fd.name} 未启用以位域，位偏移应为 0")
            if fd.dtype not in DTYPE_INFO:
                raise ProtocolError(f"字段 {fd.name} 的类型不受支持：{fd.dtype}")
            layouts.append(FieldLayout(fld=fd, byte_offset=pos, byte_size=fd.size))
            pos += fd.size
            index += 1
    return layouts, pos


def repeat_value_key(group_name: str, index: int, field_name: str) -> str:
    """重复组字段在发送值字典中的键名。"""
    return f"{group_name}[{int(index)}].{field_name}"


def subframe_value_key(subframe_name: str, field_name: str) -> str:
    """子帧字段在发送值字典中的键名。"""
    return f"{subframe_name}.{field_name}"


@dataclass
class RepeatGroup:
    """一组按指定次数循环出现的连续字段。"""

    name: str = "重复组1"
    field_names: list[str] = field(default_factory=list)
    count: int = 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "field_names": list(self.field_names),
            "count": int(self.count),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RepeatGroup":
        raw_names = data.get("field_names", []) or []
        if not isinstance(raw_names, (list, tuple)):
            raise ProtocolError("重复组的 field_names 必须为数组")
        return cls(
            name=str(data.get("name", "")).strip(),
            field_names=[str(n) for n in raw_names],
            count=int(data.get("count", 1) or 0),
        )


@dataclass
class ConditionalGroup:
    """当控制字段的原始值满足条件时，才在帧中包含指定的后续字段。"""

    name: str = "条件组1"
    controller: str = ""
    operator: str = "=="
    value: int = 0
    field_names: list[str] = field(default_factory=list)

    def matches(self, raw_value: int) -> bool:
        try:
            actual = int(round(float(raw_value)))
        except (TypeError, ValueError):
            return False
        target = int(self.value)
        if self.operator == "==":
            return actual == target
        if self.operator == "!=":
            return actual != target
        if self.operator == ">":
            return actual > target
        if self.operator == ">=":
            return actual >= target
        if self.operator == "<":
            return actual < target
        if self.operator == "<=":
            return actual <= target
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "controller": self.controller,
            "operator": self.operator,
            "value": int(self.value),
            "field_names": list(self.field_names),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConditionalGroup":
        raw_names = data.get("field_names", []) or []
        if not isinstance(raw_names, (list, tuple)):
            raise ProtocolError("条件组的 field_names 必须为数组")
        return cls(
            name=str(data.get("name", "")).strip(),
            controller=str(data.get("controller", "")),
            operator=str(data.get("operator", "==")),
            value=int(data.get("value", 0) or 0),
            field_names=[str(n) for n in raw_names],
        )


@dataclass
class SubFrameDef:
    """内嵌在父帧内容中的子帧，拥有独立的帧结构配置与字段。"""

    name: str = "子帧1"
    after_field: str = ""
    byteorder: str = "little"
    header_hex: str = "AA 55"
    length_bytes: int = 2
    length_mode: str = "payload"
    id_bytes: int = 1
    id_value: int = 0x11
    checksum_algo: str = "sum8"
    checksum_scope: str = "payload"
    tail_hex: str = ""
    fields: list[FieldDef] = field(default_factory=list)
    length_parts: list[str] | None = None
    checksum_parts: list[str] | None = None
    section_order: list[str] | None = None

    def effective_section_order(self) -> list[str]:
        raw = self.section_order
        if raw is None:
            return list(FRAME_PART_ORDER)
        order: list[str] = []
        for item in raw:
            key = str(item)
            if key in FRAME_PART_LABELS and key not in order:
                order.append(key)
        for key in FRAME_PART_ORDER:
            if key not in order:
                order.append(key)
        return order

    def effective_length_parts(self) -> list[str]:
        source = self.length_parts
        if source is None:
            source = LENGTH_MODE_PARTS.get(self.length_mode, ("payload",))
        chosen = {str(p) for p in source}
        return [p for p in self.effective_section_order() if p in chosen]

    def effective_checksum_parts(self) -> list[str]:
        source = self.checksum_parts
        if source is None:
            source = CHECKSUM_SCOPE_PARTS.get(self.checksum_scope, ("payload",))
        chosen = {str(p) for p in source}
        return [p for p in self.effective_section_order() if p in chosen]

    def part_sizes(self) -> dict[str, int]:
        return {
            "header": self.header_size,
            "length": int(self.length_bytes),
            "id": int(self.id_bytes),
            "payload": self.payload_size,
            "checksum": self.checksum_bytes,
            "tail": self.tail_size,
        }

    def section_offsets(self) -> dict[str, tuple[int, int]]:
        sizes = self.part_sizes()
        offsets: dict[str, tuple[int, int]] = {}
        pos = 0
        for key in self.effective_section_order():
            size = sizes[key]
            offsets[key] = (pos, size)
            pos += size
        return offsets

    def length_value(self) -> int:
        sizes = self.part_sizes()
        return sum(sizes[p] for p in self.effective_length_parts())

    @property
    def payload_size(self) -> int:
        return field_layouts(self.fields)[1]

    @property
    def header_size(self) -> int:
        return len(parse_hex_bytes(self.header_hex))

    @property
    def tail_size(self) -> int:
        return len(parse_hex_bytes(self.tail_hex))

    @property
    def checksum_bytes(self) -> int:
        return checksum_size(self.checksum_algo)

    @property
    def overhead_size(self) -> int:
        return self.header_size + self.length_bytes + self.id_bytes + self.checksum_bytes + self.tail_size

    @property
    def frame_size(self) -> int:
        return self.overhead_size + self.payload_size

    @property
    def id_hex(self) -> str:
        if self.id_bytes <= 0:
            return "—"
        return f"0x{self.id_value:0{self.id_bytes * 2}X}"

    def validate(self, index: int = 0) -> None:
        where = f"第 {index + 1} 个子帧" if index >= 0 else "子帧"
        if not (self.name or "").strip():
            raise ProtocolError(f"{where}缺少名称")
        if self.byteorder not in BYTEORDER_LABELS:
            raise ProtocolError(f"子帧 {self.name} 的字节序无效")
        parse_hex_bytes(self.header_hex)
        parse_hex_bytes(self.tail_hex)
        if self.section_order is not None:
            if not isinstance(self.section_order, (list, tuple)):
                raise ProtocolError(f"子帧 {self.name} 的帧结构顺序必须为数组")
            order_parts = [str(p) for p in self.section_order]
            unknown = [p for p in order_parts if p not in FRAME_PART_LABELS]
            if unknown:
                raise ProtocolError(f"子帧 {self.name} 的帧结构顺序包含未知部分：{', '.join(unknown)}")
            if len(order_parts) != len(FRAME_PART_ORDER) or set(order_parts) != set(FRAME_PART_ORDER):
                raise ProtocolError(
                    f"子帧 {self.name} 的帧结构顺序必须包含帧头、帧长、帧 ID、帧内容、校验、帧尾各一次"
                )
            order = order_parts
        else:
            order = list(FRAME_PART_ORDER)
        if order[0] != "header":
            raise ProtocolError(f"子帧 {self.name} 的帧头必须位于帧结构首位（可为空）")
        if self.length_parts is not None:
            bad_parts = [str(p) for p in self.length_parts if str(p) not in FRAME_PART_LABELS]
            if bad_parts:
                raise ProtocolError(f"子帧 {self.name} 的帧长包含部分无效：{', '.join(bad_parts)}")
            if int(self.length_bytes) > 0 and not self.length_parts:
                raise ProtocolError(f"子帧 {self.name} 的帧长字段至少需要包含一个帧结构部分")
        elif self.length_mode not in LENGTH_MODE_LABELS:
            raise ProtocolError(f"子帧 {self.name} 的帧长口径无效")
        if not 0 <= int(self.length_bytes) <= 4:
            raise ProtocolError(f"子帧 {self.name} 的帧长字节数应为 0~4")
        if not 0 <= int(self.id_bytes) <= 4:
            raise ProtocolError(f"子帧 {self.name} 的帧 ID 字节数应为 0~4")
        if self.checksum_algo not in CHECKSUM_INFO:
            raise ProtocolError(f"子帧 {self.name} 的校验算法无效")
        if self.checksum_parts is not None:
            bad_parts = [str(p) for p in self.checksum_parts if str(p) not in FRAME_PART_LABELS]
            if bad_parts:
                raise ProtocolError(f"子帧 {self.name} 的校验包含部分无效：{', '.join(bad_parts)}")
            if self.checksum_algo != "none" and not self.checksum_parts:
                raise ProtocolError(f"子帧 {self.name} 的校验计算范围至少需要包含一个帧结构部分")
        elif self.checksum_scope not in CHECKSUM_SCOPE_LABELS:
            raise ProtocolError(f"子帧 {self.name} 的校验范围无效")
        if int(self.id_bytes) > 0 and not 0 <= int(self.id_value) < 256 ** int(self.id_bytes):
            raise ProtocolError(f"子帧 {self.name} 的帧 ID 超出 {self.id_bytes} 字节范围")
        if not self.fields:
            raise ProtocolError(f"子帧 {self.name} 至少需要一个字段")

        seen_names: set[str] = set()
        seen_roles: set[str] = set()
        for i, fd in enumerate(self.fields):
            fd.validate(i)
            if fd.name in seen_names:
                raise ProtocolError(f"子帧 {self.name} 中字段名重复：{fd.name}")
            seen_names.add(fd.name)
            if fd.role != "none":
                if fd.role in seen_roles:
                    raise ProtocolError(f"子帧 {self.name} 中语义角色重复：{ROLE_LABELS[fd.role]}")
                seen_roles.add(fd.role)
        _layouts, payload_size = field_layouts(self.fields)
        if payload_size > 8192:
            raise ProtocolError(f"子帧 {self.name} 的内容超过 8192 字节")
        if self.frame_size > 65535:
            raise ProtocolError(f"子帧 {self.name} 总长超过 65535 字节")
        if self.length_bytes > 0:
            max_value = 256 ** self.length_bytes - 1
            if self.length_value() > max_value:
                raise ProtocolError(
                    f"子帧 {self.name} 的帧长值 {self.length_value()} 超出 {self.length_bytes} 字节可表示范围"
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "after_field": self.after_field,
            "byteorder": self.byteorder,
            "header_hex": normalize_hex(self.header_hex) if parse_hex_bytes(self.header_hex) else "",
            "length_bytes": int(self.length_bytes),
            "length_mode": legacy_length_mode(self.effective_length_parts()),
            "length_parts": self.effective_length_parts(),
            "id_bytes": int(self.id_bytes),
            "id_value": int(self.id_value),
            "checksum_algo": self.checksum_algo,
            "checksum_scope": legacy_checksum_scope(self.effective_checksum_parts()),
            "checksum_parts": self.effective_checksum_parts(),
            "section_order": self.effective_section_order(),
            "tail_hex": normalize_hex(self.tail_hex) if parse_hex_bytes(self.tail_hex) else "",
            "fields": [f.to_dict() for f in self.fields],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubFrameDef":
        raw_fields = data.get("fields", []) or []
        if not isinstance(raw_fields, list):
            raise ProtocolError("子帧的 fields 必须为数组")

        def _parts(key: str) -> list[str] | None:
            value = data.get(key, None)
            if value is None:
                return None
            if not isinstance(value, (list, tuple)):
                raise ProtocolError(f"子帧中的 {key} 必须为数组")
            return [str(p) for p in value]

        return cls(
            name=str(data.get("name", "子帧")),
            after_field=str(data.get("after_field", "") or ""),
            byteorder=str(data.get("byteorder", "little")),
            header_hex=str(data.get("header_hex", "")),
            length_bytes=int(data.get("length_bytes", 0) or 0),
            length_mode=str(data.get("length_mode", "payload")),
            id_bytes=int(data.get("id_bytes", 0) or 0),
            id_value=int(data.get("id_value", 0) or 0),
            checksum_algo=str(data.get("checksum_algo", "none")),
            checksum_scope=str(data.get("checksum_scope", "payload")),
            tail_hex=str(data.get("tail_hex", "")),
            fields=[FieldDef.from_dict(f) for f in raw_fields],
            length_parts=_parts("length_parts"),
            checksum_parts=_parts("checksum_parts"),
            section_order=_parts("section_order"),
        )


@dataclass
class FrameDef:
    name: str = "新数据帧"
    direction: str = "recv"
    byteorder: str = "little"
    header_hex: str = "AA 55"
    length_bytes: int = 2
    length_mode: str = "payload"
    id_bytes: int = 1
    id_value: int = 1
    checksum_algo: str = "crc32"
    checksum_scope: str = "header_payload"
    tail_hex: str = "0D 0A"
    fields: list[FieldDef] = field(default_factory=list)
    length_parts: list[str] | None = None
    checksum_parts: list[str] | None = None
    section_order: list[str] | None = None
    channel: int = 1
    repeat_groups: list[RepeatGroup] = field(default_factory=list)
    conditional_groups: list[ConditionalGroup] = field(default_factory=list)
    subframes: list[SubFrameDef] = field(default_factory=list)

    # ---------- 片段组合与顺序 ----------
    def effective_section_order(self) -> list[str]:
        """帧结构各部分的实际排布顺序；未显式指定时为默认顺序，缺失部分按默认顺序补齐。"""
        raw = self.section_order
        if raw is None:
            return list(FRAME_PART_ORDER)
        order: list[str] = []
        for item in raw:
            key = str(item)
            if key in FRAME_PART_LABELS and key not in order:
                order.append(key)
        for key in FRAME_PART_ORDER:
            if key not in order:
                order.append(key)
        return order

    def effective_length_parts(self) -> list[str]:
        """帧长字段值包含的帧结构部分（按实际排布顺序）；未显式指定时由旧 length_mode 推导。"""
        source = self.length_parts
        if source is None:
            source = LENGTH_MODE_PARTS.get(self.length_mode, ("payload",))
        chosen = {str(p) for p in source}
        return [p for p in self.effective_section_order() if p in chosen]

    def effective_checksum_parts(self) -> list[str]:
        """参与校验计算的帧结构部分（按实际排布顺序）；未显式指定时由旧 checksum_scope 推导。"""
        source = self.checksum_parts
        if source is None:
            source = CHECKSUM_SCOPE_PARTS.get(self.checksum_scope, ("header", "length", "id", "payload"))
        chosen = {str(p) for p in source}
        return [p for p in self.effective_section_order() if p in chosen]

    def section_offsets(self) -> dict[str, tuple[int, int]]:
        """返回各帧结构部分在整帧中的 (起始偏移, 字节数)。"""
        sizes = self.part_sizes()
        offsets: dict[str, tuple[int, int]] = {}
        pos = 0
        for key in self.effective_section_order():
            size = sizes[key]
            offsets[key] = (pos, size)
            pos += size
        return offsets

    def part_sizes(self) -> dict[str, int]:
        return {
            "header": self.header_size,
            "length": int(self.length_bytes),
            "id": int(self.id_bytes),
            "payload": self.payload_size,
            "checksum": self.checksum_bytes,
            "tail": self.tail_size,
        }

    def length_value(self) -> int:
        sizes = self.part_sizes()
        return sum(sizes[p] for p in self.effective_length_parts())

    # ---------- 尺寸 ----------
    @property
    def payload_size(self) -> int:
        """帧内容最大长度：重复组按循环次数展开、条件字段全部包含、并计入子帧。"""
        if not self.repeat_groups and not self.subframes:
            return field_layouts(self.fields)[1]
        starts: dict[int, tuple[int, RepeatGroup]] = {}
        names = {fd.name: i for i, fd in enumerate(self.fields)}
        for group in self.repeat_groups:
            indices = sorted(names[n] for n in group.field_names if n in names)
            if not indices or indices != list(range(indices[0], indices[-1] + 1)):
                continue
            if len(indices) != len(group.field_names):
                continue
            starts.setdefault(indices[0], (indices[-1] + 1, group))
        total = 0
        pos = 0
        count = len(self.fields)
        while pos < count:
            if pos in starts:
                end, group = starts[pos]
                total += field_layouts(self.fields[pos:end])[1] * max(0, int(group.count))
                pos = end
                continue
            end = pos
            while end < count and end not in starts:
                end += 1
            total += field_layouts(self.fields[pos:end])[1]
            pos = end
        for sf in self.subframes:
            total += sf.frame_size
        return total

    @property
    def header_size(self) -> int:
        return len(parse_hex_bytes(self.header_hex))

    @property
    def tail_size(self) -> int:
        return len(parse_hex_bytes(self.tail_hex))

    @property
    def checksum_bytes(self) -> int:
        return checksum_size(self.checksum_algo)

    @property
    def overhead_size(self) -> int:
        """除帧内容以外的固定开销：帧头 + 帧长 + 帧 ID + 校验 + 帧尾。"""
        return self.header_size + self.length_bytes + self.id_bytes + self.checksum_bytes + self.tail_size

    @property
    def frame_size(self) -> int:
        return self.overhead_size + self.payload_size

    @property
    def id_hex(self) -> str:
        if self.id_bytes <= 0:
            return "—"
        return f"0x{self.id_value:0{self.id_bytes * 2}X}"

    def role_field(self, role: str) -> FieldDef | None:
        for f in self.fields:
            if f.role == role:
                return f
        return None

    def _validate_structure(self, seen_names: set[str]) -> None:
        """校验重复组、条件字段与子帧定义之间的结构约束。"""
        if not isinstance(self.repeat_groups, list):
            raise ProtocolError(f"帧 {self.name} 的重复组必须为数组")
        if not isinstance(self.conditional_groups, list):
            raise ProtocolError(f"帧 {self.name} 的条件组必须为数组")
        if not isinstance(self.subframes, list):
            raise ProtocolError(f"帧 {self.name} 的子帧必须为数组")

        field_index = {fd.name: i for i, fd in enumerate(self.fields)}
        used_struct_names: set[str] = set()
        repeat_ranges: list[tuple[int, int, RepeatGroup]] = []
        repeat_field_names: set[str] = set()

        for gi, group in enumerate(self.repeat_groups):
            if not isinstance(group, RepeatGroup):
                raise ProtocolError(f"帧 {self.name} 的重复组定义无效")
            where = f"帧 {self.name} 第 {gi + 1} 个重复组"
            if not (group.name or "").strip():
                raise ProtocolError(f"{where}缺少名称")
            if group.name in used_struct_names or group.name in seen_names:
                raise ProtocolError(f"帧 {self.name} 中结构名称重复：{group.name}")
            used_struct_names.add(group.name)
            try:
                count = int(group.count)
            except (TypeError, ValueError) as exc:
                raise ProtocolError(f"重复组 {group.name} 的循环次数必须为整数") from exc
            if not 1 <= count <= MAX_REPEAT_COUNT:
                raise ProtocolError(
                    f"重复组 {group.name} 的循环次数应为 1~{MAX_REPEAT_COUNT}"
                )
            if not group.field_names:
                raise ProtocolError(f"重复组 {group.name} 至少需要选择一个字段")
            missing = [n for n in group.field_names if n not in field_index]
            if missing:
                raise ProtocolError(f"重复组 {group.name} 包含不存在的字段：{', '.join(missing)}")
            if len(set(group.field_names)) != len(group.field_names):
                raise ProtocolError(f"重复组 {group.name} 中字段重复")
            indices = sorted(field_index[n] for n in group.field_names)
            if indices != list(range(indices[0], indices[-1] + 1)):
                raise ProtocolError(f"重复组 {group.name} 选择的字段必须连续")
            start, end = indices[0], indices[-1]
            for other_start, other_end, other in repeat_ranges:
                if not (end < other_start or start > other_end):
                    raise ProtocolError(
                        f"重复组 {group.name} 与重复组 {other.name} 选择的字段重叠"
                    )
            if self.fields[start].is_bitfield and int(self.fields[start].bit_offset) > 0:
                raise ProtocolError(f"重复组 {group.name} 不能从位域组中间开始")
            if end + 1 < len(self.fields):
                nxt = self.fields[end + 1]
                if nxt.is_bitfield and int(nxt.bit_offset) > 0:
                    raise ProtocolError(f"重复组 {group.name} 不能把共享位域组拆分到组外")
            repeat_ranges.append((start, end, group))
            repeat_field_names.update(group.field_names)

        conditional_targets: dict[str, ConditionalGroup] = {}
        for ci, cond in enumerate(self.conditional_groups):
            if not isinstance(cond, ConditionalGroup):
                raise ProtocolError(f"帧 {self.name} 的条件组定义无效")
            where = f"帧 {self.name} 第 {ci + 1} 个条件组"
            if not (cond.name or "").strip():
                raise ProtocolError(f"{where}缺少名称")
            if cond.name in used_struct_names:
                raise ProtocolError(f"帧 {self.name} 中结构名称重复：{cond.name}")
            used_struct_names.add(cond.name)
            if cond.controller not in field_index:
                raise ProtocolError(f"条件组 {cond.name} 的控制字段不存在：{cond.controller}")
            if cond.operator not in CONDITION_OPS:
                raise ProtocolError(f"条件组 {cond.name} 的比较符无效：{cond.operator}")
            try:
                int(cond.value)
            except (TypeError, ValueError) as exc:
                raise ProtocolError(f"条件组 {cond.name} 的比较值必须为整数") from exc
            controller_fd = self.fields[field_index[cond.controller]]
            if controller_fd.is_bitfield:
                raise ProtocolError(f"条件组 {cond.name} 的控制字段不能是位域字段")
            if cond.controller in repeat_field_names:
                raise ProtocolError(f"条件组 {cond.name} 的控制字段不能位于重复组中")
            if not cond.field_names:
                raise ProtocolError(f"条件组 {cond.name} 至少需要选择一个被控字段")
            if len(set(cond.field_names)) != len(cond.field_names):
                raise ProtocolError(f"条件组 {cond.name} 中被控字段重复")
            controller_pos = field_index[cond.controller]
            for target in cond.field_names:
                if target not in field_index:
                    raise ProtocolError(f"条件组 {cond.name} 的被控字段不存在：{target}")
                if target in repeat_field_names:
                    raise ProtocolError(f"条件组 {cond.name} 的被控字段不能位于重复组中：{target}")
                if target in conditional_targets:
                    raise ProtocolError(
                        f"字段 {target} 被多个条件组控制（{conditional_targets[target].name}、{cond.name}）"
                    )
                if target == cond.controller:
                    raise ProtocolError(f"条件组 {cond.name} 的控制字段不能控制自身")
                target_fd = self.fields[field_index[target]]
                if target_fd.is_bitfield:
                    raise ProtocolError(f"条件组 {cond.name} 的被控字段暂不支持位域字段：{target}")
                if field_index[target] <= controller_pos:
                    raise ProtocolError(
                        f"条件组 {cond.name} 的控制字段 {cond.controller} 必须位于被控字段 {target} 之前"
                    )
                conditional_targets[target] = cond
        for target in conditional_targets:
            if target in {c.controller for c in self.conditional_groups}:
                raise ProtocolError(f"条件组不支持链式控制字段：{target}")

        subframe_names: set[str] = set()
        for si, sf in enumerate(self.subframes):
            if not isinstance(sf, SubFrameDef):
                raise ProtocolError(f"帧 {self.name} 的子帧定义无效")
            sf.validate(si)
            if sf.name in subframe_names or sf.name in seen_names:
                raise ProtocolError(f"帧 {self.name} 中子帧名称重复：{sf.name}")
            subframe_names.add(sf.name)
            if sf.name in used_struct_names:
                raise ProtocolError(f"帧 {self.name} 中结构名称重复：{sf.name}")
            if sf.after_field:
                if sf.after_field not in field_index:
                    raise ProtocolError(
                        f"子帧 {sf.name} 的插入字段不存在：{sf.after_field}"
                    )
                if sf.after_field in repeat_field_names:
                    raise ProtocolError(f"子帧 {sf.name} 不能插入到重复组字段之后")
                if sf.after_field in conditional_targets:
                    raise ProtocolError(f"子帧 {sf.name} 不能插入到条件字段之后")
                anchor = self.fields[field_index[sf.after_field]]
                if anchor.is_bitfield:
                    raise ProtocolError(f"子帧 {sf.name} 不能插入到位域字段之后")

        # 检查发送值键名不冲突
        keys: set[str] = set()

        def _add_key(key: str, where: str) -> None:
            if key in keys:
                raise ProtocolError(f"帧 {self.name} 中生成的值键名冲突：{key}（{where}）")
            keys.add(key)

        for group in self.repeat_groups:
            for rep in range(max(1, int(group.count))):
                for name in group.field_names:
                    _add_key(repeat_value_key(group.name, rep, name), f"重复组 {group.name}")
        repeated = set(repeat_field_names)
        for fd in self.fields:
            if fd.name not in repeated:
                _add_key(fd.name, "字段")
        for sf in self.subframes:
            for fd in sf.fields:
                _add_key(subframe_value_key(sf.name, fd.name), f"子帧 {sf.name}")

    def validate(self) -> None:
        if not (self.name or "").strip():
            raise ProtocolError("帧名称不能为空")
        if self.direction not in DIRECTION_LABELS:
            raise ProtocolError(f"帧 {self.name} 的收发方向无效")
        if self.byteorder not in BYTEORDER_LABELS:
            raise ProtocolError(f"帧 {self.name} 的字节序无效")
        try:
            channel = int(self.channel)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"帧 {self.name} 的收发通道无效") from exc
        if not 1 <= channel <= MAX_CHANNELS:
            raise ProtocolError(f"帧 {self.name} 的收发通道应为 CH1~CH{MAX_CHANNELS}")
        parse_hex_bytes(self.header_hex)
        parse_hex_bytes(self.tail_hex)
        if self.section_order is not None:
            if not isinstance(self.section_order, (list, tuple)):
                raise ProtocolError(f"帧 {self.name} 的帧结构顺序必须为数组")
            order_parts = [str(p) for p in self.section_order]
            unknown = [p for p in order_parts if p not in FRAME_PART_LABELS]
            if unknown:
                raise ProtocolError(f"帧 {self.name} 的帧结构顺序包含未知部分：{', '.join(unknown)}")
            if len(order_parts) != len(FRAME_PART_ORDER) or set(order_parts) != set(FRAME_PART_ORDER):
                raise ProtocolError(
                    f"帧 {self.name} 的帧结构顺序必须包含帧头、帧长、帧 ID、帧内容、校验、帧尾各一次"
                )
            order = order_parts
        else:
            order = list(FRAME_PART_ORDER)
        if order[0] != "header":
            raise ProtocolError(f"帧 {self.name} 的帧头必须位于帧结构首位（用于帧同步，可为空）")
        if self.length_parts is not None:
            bad_parts = [str(p) for p in self.length_parts if str(p) not in FRAME_PART_LABELS]
            if bad_parts:
                raise ProtocolError(f"帧 {self.name} 的帧长包含部分无效：{', '.join(bad_parts)}")
            if int(self.length_bytes) > 0 and not self.length_parts:
                raise ProtocolError(f"帧 {self.name} 的帧长字段至少需要包含一个帧结构部分")
        elif self.length_mode not in LENGTH_MODE_LABELS:
            raise ProtocolError(f"帧 {self.name} 的帧长口径无效")
        if not 0 <= int(self.length_bytes) <= 4:
            raise ProtocolError(f"帧 {self.name} 的帧长字节数应为 0~4")
        if not 0 <= int(self.id_bytes) <= 4:
            raise ProtocolError(f"帧 {self.name} 的帧 ID 字节数应为 0~4")
        if self.checksum_algo not in CHECKSUM_INFO:
            raise ProtocolError(f"帧 {self.name} 的校验算法无效")
        if self.checksum_parts is not None:
            bad_parts = [str(p) for p in self.checksum_parts if str(p) not in FRAME_PART_LABELS]
            if bad_parts:
                raise ProtocolError(f"帧 {self.name} 的校验包含部分无效：{', '.join(bad_parts)}")
            if self.checksum_algo != "none" and not self.checksum_parts:
                raise ProtocolError(f"帧 {self.name} 的校验计算范围至少需要包含一个帧结构部分")
        elif self.checksum_scope not in CHECKSUM_SCOPE_LABELS:
            raise ProtocolError(f"帧 {self.name} 的校验范围无效")
        if int(self.id_bytes) > 0 and not 0 <= int(self.id_value) < 256 ** int(self.id_bytes):
            raise ProtocolError(f"帧 {self.name} 的帧 ID 超出 {self.id_bytes} 字节范围")
        if not self.fields:
            raise ProtocolError(f"帧 {self.name} 至少需要一个内容字段")

        seen_names: set[str] = set()
        seen_roles: set[str] = set()
        for i, fd in enumerate(self.fields):
            fd.validate(i)
            if fd.name in seen_names:
                raise ProtocolError(f"帧 {self.name} 中字段名重复：{fd.name}")
            seen_names.add(fd.name)
            if fd.role != "none":
                if fd.role in seen_roles:
                    raise ProtocolError(
                        f"帧 {self.name} 中语义角色重复：{ROLE_LABELS[fd.role]}"
                    )
                seen_roles.add(fd.role)

        self._validate_structure(seen_names)

        # 校验位域分组、重叠与整体尺寸
        _layouts, _flat_payload = field_layouts(self.fields)
        payload_size = self.payload_size
        if self.overhead_size + payload_size <= 0:
            raise ProtocolError(f"帧 {self.name} 长度为 0")
        if payload_size > 8192:
            raise ProtocolError(f"帧 {self.name} 的内容超过 8192 字节")

        if self.length_bytes > 0:
            max_value = 256 ** self.length_bytes - 1
            length_value = sum(
                {
                    "header": self.header_size,
                    "length": int(self.length_bytes),
                    "id": int(self.id_bytes),
                    "payload": payload_size,
                    "checksum": self.checksum_bytes,
                    "tail": self.tail_size,
                }[part]
                for part in self.effective_length_parts()
            )
            if length_value > max_value:
                raise ProtocolError(
                    f"帧 {self.name} 的帧长值 {length_value} 超出 {self.length_bytes} 字节可表示范围"
                )
        if self.frame_size > 65535:
            raise ProtocolError(f"帧 {self.name} 总长超过 65535 字节")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "direction": self.direction,
            "byteorder": self.byteorder,
            "header_hex": normalize_hex(self.header_hex) if parse_hex_bytes(self.header_hex) else "",
            "length_bytes": int(self.length_bytes),
            "length_mode": legacy_length_mode(self.effective_length_parts()),
            "length_parts": self.effective_length_parts(),
            "id_bytes": int(self.id_bytes),
            "id_value": int(self.id_value),
            "checksum_algo": self.checksum_algo,
            "checksum_scope": legacy_checksum_scope(self.effective_checksum_parts()),
            "checksum_parts": self.effective_checksum_parts(),
            "section_order": self.effective_section_order(),
            "tail_hex": normalize_hex(self.tail_hex) if parse_hex_bytes(self.tail_hex) else "",
            "fields": [f.to_dict() for f in self.fields],
            "channel": int(self.channel),
            **(
                {"repeat_groups": [g.to_dict() for g in self.repeat_groups]}
                if self.repeat_groups
                else {}
            ),
            **(
                {"conditional_groups": [g.to_dict() for g in self.conditional_groups]}
                if self.conditional_groups
                else {}
            ),
            **(
                {"subframes": [s.to_dict() for s in self.subframes]}
                if self.subframes
                else {}
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FrameDef":
        raw_fields = data.get("fields", []) or []
        raw_length_parts = data.get("length_parts", None)
        if raw_length_parts is not None:
            if not isinstance(raw_length_parts, (list, tuple)):
                raise ProtocolError("协议文件中的 length_parts 必须为数组")
            raw_length_parts = [str(p) for p in raw_length_parts]
        raw_checksum_parts = data.get("checksum_parts", None)
        if raw_checksum_parts is not None:
            if not isinstance(raw_checksum_parts, (list, tuple)):
                raise ProtocolError("协议文件中的 checksum_parts 必须为数组")
            raw_checksum_parts = [str(p) for p in raw_checksum_parts]
        raw_section_order = data.get("section_order", None)
        if raw_section_order is not None:
            if not isinstance(raw_section_order, (list, tuple)):
                raise ProtocolError("协议文件中的 section_order 必须为数组")
            raw_section_order = [str(p) for p in raw_section_order]
        raw_channel = data.get("channel", 1)
        if raw_channel is None:
            raw_channel = 1
        try:
            channel = int(raw_channel)
        except (TypeError, ValueError) as exc:
            raise ProtocolError("协议文件中的帧收发通道必须为整数") from exc
        if not 1 <= channel <= MAX_CHANNELS:
            raise ProtocolError(f"协议文件中的帧收发通道应为 CH1~CH{MAX_CHANNELS}")

        def _list_of_dicts(key: str) -> list[dict[str, Any]]:
            value = data.get(key, []) or []
            if not isinstance(value, list):
                raise ProtocolError(f"帧中的 {key} 必须为数组")
            return [item for item in value if isinstance(item, dict)]

        raw_repeat = _list_of_dicts("repeat_groups")
        raw_conditional = _list_of_dicts("conditional_groups")
        raw_subframes = _list_of_dicts("subframes")
        try:
            repeat_groups = [RepeatGroup.from_dict(item) for item in raw_repeat]
            conditional_groups = [ConditionalGroup.from_dict(item) for item in raw_conditional]
            subframes = [SubFrameDef.from_dict(item) for item in raw_subframes]
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"协议文件中的帧扩展结构格式错误：{exc}") from exc
        return cls(
            name=str(data.get("name", "数据帧")),
            direction=str(data.get("direction", "recv")),
            byteorder=str(data.get("byteorder", "little")),
            header_hex=str(data.get("header_hex", "")),
            length_bytes=int(data.get("length_bytes", 0) or 0),
            length_mode=str(data.get("length_mode", "payload")),
            id_bytes=int(data.get("id_bytes", 0) or 0),
            id_value=int(data.get("id_value", 0) or 0),
            checksum_algo=str(data.get("checksum_algo", "none")),
            checksum_scope=str(data.get("checksum_scope", "header_payload")),
            tail_hex=str(data.get("tail_hex", "")),
            fields=[FieldDef.from_dict(f) for f in raw_fields],
            length_parts=raw_length_parts,
            checksum_parts=raw_checksum_parts,
            section_order=raw_section_order,
            channel=channel,
            repeat_groups=repeat_groups,
            conditional_groups=conditional_groups,
            subframes=subframes,
        )


@dataclass
class ProtocolDef:
    name: str = "新协议"
    description: str = ""
    frames: list[FrameDef] = field(default_factory=list)
    channel_count: int = 1

    @property
    def rx_frames(self) -> list[FrameDef]:
        return [f for f in self.frames if f.direction == "recv"]

    @property
    def tx_frames(self) -> list[FrameDef]:
        return [f for f in self.frames if f.direction == "tx"]

    def validate(self) -> None:
        if not (self.name or "").strip():
            raise ProtocolError("协议名称不能为空")
        try:
            channel_count = int(self.channel_count)
        except (TypeError, ValueError) as exc:
            raise ProtocolError("协议串口通道数无效") from exc
        if not 1 <= channel_count <= MAX_CHANNELS:
            raise ProtocolError(f"协议串口通道数应为 1~{MAX_CHANNELS}")
        if not self.frames:
            raise ProtocolError("协议至少需要定义一帧")
        names: set[str] = set()
        for frame in self.frames:
            frame.validate()
            if frame.channel > channel_count:
                raise ProtocolError(
                    f"帧 {frame.name} 使用 CH{frame.channel}，超出协议通道数 CH{channel_count}"
                )
            if frame.name in names:
                raise ProtocolError(f"帧名称重复：{frame.name}")
            names.add(frame.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "name": self.name,
            "description": self.description,
            "channel_count": int(self.channel_count),
            "frames": [f.to_dict() for f in self.frames],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProtocolDef":
        if not isinstance(data, dict):
            raise ProtocolError("协议文件内容必须为 JSON 对象")
        raw_frames = data.get("frames", [])
        if not isinstance(raw_frames, list):
            raise ProtocolError("协议文件中的 frames 必须为数组")
        try:
            frames = [FrameDef.from_dict(f) for f in raw_frames]
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"协议文件格式错误：{exc}") from exc
        raw_channel_count = data.get("channel_count", None)
        if raw_channel_count is None:
            # 旧协议文件无通道数字段：默认 1 个通道，并兼容手动写入更高通道的帧
            channel_count = max([1, *(f.channel for f in frames)])
        else:
            if isinstance(raw_channel_count, bool):
                raise ProtocolError("协议文件中的 channel_count 必须为整数")
            try:
                channel_count = int(raw_channel_count)
            except (TypeError, ValueError) as exc:
                raise ProtocolError("协议文件中的 channel_count 必须为整数") from exc
        try:
            protocol = cls(
                name=str(data.get("name", "未命名协议")),
                description=str(data.get("description", "")),
                frames=frames,
                channel_count=channel_count,
            )
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"协议文件格式错误：{exc}") from exc
        protocol.validate()
        return protocol

    def copy(self) -> "ProtocolDef":
        return copy.deepcopy(self)

    def save(self, path: str | Path) -> Path:
        self.validate()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    @classmethod
    def load(cls, path: str | Path) -> "ProtocolDef":
        source = Path(path)
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"协议文件不是有效的 JSON：{exc}") from exc
        except OSError as exc:
            raise ProtocolError(f"无法读取协议文件：{exc}") from exc
        return cls.from_dict(data)
