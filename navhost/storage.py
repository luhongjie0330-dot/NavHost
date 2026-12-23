"""解析记录与导航分析结果的 CSV 导出。"""
from __future__ import annotations

import csv
import math
import time
from pathlib import Path
from typing import Iterable

from .navigation import NavSample
from .protocol import ParseResult, format_physical


def _time_text(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - math.floor(ts)) * 1000)
    return time.strftime("%Y-%m-%d %H:%M:%S", local) + f".{ms:03d}"


def _num(value: float | None, decimals: int = 6) -> str:
    if value is None:
        return ""
    if not math.isfinite(float(value)):
        return ""
    number = float(value)
    if number == int(number) and abs(number) < 1e15:
        return str(int(number))
    return f"{number:.{decimals}f}".rstrip("0").rstrip(".")


def export_records_csv(path: str | Path, records: Iterable[ParseResult]) -> int:
    """把解析记录导出为宽表 CSV：每行一帧，动态展开所有出现过的字段。"""
    rows = list(records)
    field_order: list[tuple[str, str]] = []
    field_meta: dict[tuple[str, str], object] = {}
    for record in rows:
        for fv in record.field_values:
            key = (record.frame_name, fv.name)
            if key not in field_meta:
                field_meta[key] = fv
                field_order.append(key)

    header = ["时间", "时间戳", "通道", "帧名称", "帧ID", "方向", "校验"]
    for frame_name, field_name in field_order:
        fv = field_meta[(frame_name, field_name)]
        label = fv.label or field_name  # type: ignore[attr-defined]
        unit = f" [{fv.unit}]" if fv.unit else ""  # type: ignore[attr-defined]
        header.append(f"{frame_name}.{label}{unit}")

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for record in rows:
            values = {(record.frame_name, fv.name): fv for fv in record.field_values}
            row: list[str] = [
                _time_text(record.timestamp),
                f"{record.timestamp:.3f}",
                f"CH{record.channel}",
                record.frame_name,
                f"0x{record.frame_id:02X}",
                "发送" if record.direction == "tx" else "接收",
                "通过" if record.checksum_ok else "失败",
            ]
            for key in field_order:
                fv = values.get(key)
                if fv is None:
                    row.append("")
                elif fv.dtype.startswith("float"):
                    row.append(_num(fv.value, 9))
                else:
                    row.append(format_physical(fv, fv.value).replace(",", ""))
            writer.writerow(row)
    return len(rows)


def export_navigation_csv(path: str | Path, samples: Iterable[NavSample]) -> int:
    """导出导航样本：经纬高、ENU 坐标、参考值、误差与精度指标。"""
    rows = list(samples)
    header = [
        "序号",
        "时间",
        "相对时间(s)",
        "纬度(deg)",
        "经度(deg)",
        "海拔(m)",
        "东向(m)",
        "北向(m)",
        "参考纬度(deg)",
        "参考经度(deg)",
        "参考海拔(m)",
        "参考东向(m)",
        "参考北向(m)",
        "东向误差(m)",
        "北向误差(m)",
        "高程误差(m)",
        "水平误差(m)",
        "三维误差(m)",
        "速度(m/s)",
        "航向(deg)",
        "设备水平精度(m)",
        "设备垂直精度(m)",
        "纬度(rad)",
        "经度(rad)",
        "X-ECEF(m)",
        "Y-ECEF(m)",
        "Z-ECEF(m)",
        "参考X-ECEF(m)",
        "参考Y-ECEF(m)",
        "参考Z-ECEF(m)",
        "参考来源",
    ]
    ref_source_labels = {"manual": "手动", "frame": "帧内", "none": ""}
    t0 = rows[0].timestamp if rows else 0.0
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for s in rows:
            writer.writerow(
                [
                    s.seq,
                    _time_text(s.timestamp),
                    _num(s.timestamp - t0, 3),
                    f"{s.lat:.8f}",
                    f"{s.lon:.8f}",
                    _num(s.alt, 4),
                    _num(s.east, 4),
                    _num(s.north, 4),
                    f"{s.ref_lat:.8f}" if s.ref_lat is not None else "",
                    f"{s.ref_lon:.8f}" if s.ref_lon is not None else "",
                    _num(s.ref_alt, 4),
                    _num(s.ref_east, 4),
                    _num(s.ref_north, 4),
                    _num(s.err_east, 4),
                    _num(s.err_north, 4),
                    _num(s.err_up, 4),
                    _num(s.err_h, 4),
                    _num(s.err_3d, 4),
                    _num(s.speed, 3),
                    _num(s.heading, 3),
                    _num(s.accuracy_h, 3),
                    _num(s.accuracy_v, 3),
                    _num(s.lat_rad, 10),
                    _num(s.lon_rad, 10),
                    _num(s.x, 4),
                    _num(s.y, 4),
                    _num(s.z, 4),
                    _num(s.ref_x, 4),
                    _num(s.ref_y, 4),
                    _num(s.ref_z, 4),
                    ref_source_labels.get(s.ref_source, s.ref_source),
                ]
            )
    return len(rows)
