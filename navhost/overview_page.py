"""导航总览页：精度指标卡、定位轨迹图、当前定位、实时帧流与误差分析图。"""
from __future__ import annotations

import html
import math
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .models import ProtocolDef
from .navigation import (
    REFERENCE_FORMATS,
    AccuracyMetrics,
    NavSample,
    NavigationAnalyzer,
    ReferencePosition,
    geodetic_to_ecef,
)
from .protocol import ParseResult
from .theme import COLORS, MONO_FAMILY
from .widgets import (
    SegmentedControl,
    StatCard,
    card_header,
    elide_text,
    make_card,
    make_label,
    page_header,
)


def _time_ms(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - math.floor(ts)) * 1000)
    return time.strftime("%H:%M:%S", local) + f".{ms:03d}"


def _fmt_metric(value: float | None, decimals: int = 3) -> str:
    if value is None or not math.isfinite(float(value)):
        return "—"
    return f"{float(value):.{decimals}f}"


def _style_plot(plot: pg.PlotWidget) -> None:
    plot.setBackground(COLORS["surface"])
    plot.hideButtons()
    plot.setMenuEnabled(False)
    plot.showGrid(x=True, y=True, alpha=0.10)
    for name in ("left", "bottom"):
        axis = plot.getAxis(name)
        axis.setPen(pg.mkPen(COLORS["border"]))
        axis.setTextPen(pg.mkPen(COLORS["muted"]))
    plot.getAxis("left").setWidth(54)
    plot.getAxis("bottom").setHeight(30)
    plot.getPlotItem().layout.setContentsMargins(6, 6, 10, 6)


def _label_axes(plot: pg.PlotWidget, x_text: str, y_text: str) -> None:
    plot.setLabel("bottom", x_text, color=COLORS["muted"], size="9pt")
    plot.setLabel("left", y_text, color=COLORS["muted"], size="9pt")


def _empty_text(plot: pg.PlotWidget, text: str) -> pg.TextItem:
    item = pg.TextItem(text, color=COLORS["muted"], anchor=(0.5, 0.5))
    plot.addItem(item)
    item.setPos(0, 0)
    return item


class _ValueCell(QWidget):
    def __init__(
        self,
        caption: str,
        mono: bool = False,
        parent: QWidget | None = None,
        inline: bool = False,
        value_size: int = 14,
    ) -> None:
        super().__init__(parent)
        self._inline = inline
        self._mono = mono
        self._value_size = value_size
        self.value = make_label("—", "NavValue")
        self.unit = make_label("", "MetricUnit")
        if inline:
            lay = QHBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(4)
            cap = make_label(caption, "Faint")
            cap.setStyleSheet("font-size: 10px;")
            self._style_value()
            self.unit.setStyleSheet("font-size: 10px;")
            lay.addWidget(cap)
            lay.addWidget(self.value)
            lay.addWidget(self.unit)
            lay.addStretch(1)
            self.unit.setVisible(False)
            return
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        cap = make_label(caption, "Faint")
        cap.setStyleSheet("font-size: 11px;")
        lay.addWidget(cap)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self._style_value()
        self.unit.setStyleSheet("font-size: 11px;")
        self.unit.setAlignment(Qt.AlignmentFlag.AlignBottom)
        row.addWidget(self.value)
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        lay.addLayout(row)

    def _style_value(self) -> None:
        if self._mono:
            self.value.setStyleSheet(
                f"font-family: '{MONO_FAMILY}', 'Consolas', monospace; "
                f"font-size: {self._value_size}px; font-weight: 600;"
            )
        else:
            self.value.setStyleSheet(
                f"font-size: {self._value_size}px; font-weight: 600; color: {COLORS['text']};"
            )

    def set(self, value: str, unit: str = "") -> None:
        self.value.setText(value)
        self.unit.setText(unit)
        if self._inline:
            self.unit.setVisible(bool(unit))


class OverviewPage(QWidget):
    exportRequested = Signal()
    clearRequested = Signal()
    manualReferenceChanged = Signal(object)
    notify = Signal(str, str)

    STREAM_ROWS = 4
    REF_PLACEHOLDERS = {
        "deg": ("30.5280000", "114.3520000", "32.80"),
        "rad": ("0.53281440", "1.99582059", "32.80"),
        "xyz": ("-2185712.56", "4845251.35", "3222007.07"),
    }
    REF_CAPTIONS = {
        "deg": ("纬度 (°)", "经度 (°)", "海拔 (m)"),
        "rad": ("纬度 (rad)", "经度 (rad)", "海拔 (m)"),
        "xyz": ("X (m)", "Y (m)", "Z (m)"),
    }

    def __init__(self, parent: QWidget | None = None, enable_demo: bool = True) -> None:
        super().__init__(parent)
        self._stream_entries: list[str] = []
        self._has_origin = False
        self._enable_demo = bool(enable_demo)
        self._ref_format = "deg"
        self._manual_ref: ReferencePosition | None = None
        self._ref_input_error: str | None = None
        self._build_ui()
        self.clear()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        btn_export = QPushButton("导出导航 CSV")
        btn_export.setToolTip("导出全部导航样本、参考轨迹与误差指标")
        btn_export.clicked.connect(self.exportRequested.emit)
        btn_clear = QPushButton("清空数据")
        btn_clear.setObjectName("Danger")
        btn_clear.clicked.connect(self.clearRequested.emit)
        tools = QWidget()
        tools_lay = QHBoxLayout(tools)
        tools_lay.setContentsMargins(0, 0, 0, 0)
        tools_lay.setSpacing(8)
        tools_lay.addWidget(btn_export)
        tools_lay.addWidget(btn_clear)
        root.addWidget(
            page_header(
                "导航总览",
                "实时绘制定位轨迹与参考轨迹的偏差，评估水平 / 高程定位精度（RMS、CEP50、CEP95）。",
                tools,
            )
        )
        root.addWidget(self._build_reference_card())

        # ---------------- 指标卡 ----------------
        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 0, 0, 0)
        stats_row.setSpacing(12)
        self.stat_total = StatCard("定位样本", "accent")
        self.stat_rms_h = StatCard("水平 RMS", "accent")
        self.stat_cep50 = StatCard("水平 CEP50", "blue")
        self.stat_cep95 = StatCard("水平 CEP95", "purple")
        self.stat_max = StatCard("最大水平误差", "amber")
        self.stat_rms_v = StatCard("高程 RMS", "pink")
        for card in (
            self.stat_total,
            self.stat_rms_h,
            self.stat_cep50,
            self.stat_cep95,
            self.stat_max,
            self.stat_rms_v,
        ):
            stats_row.addWidget(card, 1)
        root.addLayout(stats_row)

        # ---------------- 中间：轨迹 + 右侧信息 ----------------
        middle = QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(14)

        traj_card = make_card()
        traj_lay = QVBoxLayout(traj_card)
        traj_lay.setContentsMargins(18, 15, 18, 14)
        traj_lay.setSpacing(10)
        legend = QLabel(
            f'<span style="color:{COLORS["accent"]};">━</span> '
            f'<span style="color:{COLORS["muted"]};">实际轨迹</span>&nbsp;&nbsp;&nbsp;'
            f'<span style="color:{COLORS["muted"]};">┄┄</span> '
            f'<span style="color:{COLORS["muted"]};">参考轨迹</span>&nbsp;&nbsp;&nbsp;'
            f'<span style="color:{COLORS["accent_bright"]};">▲</span> '
            f'<span style="color:{COLORS["muted"]};">当前点</span>'
        )
        legend.setTextFormat(Qt.TextFormat.RichText)
        legend.setStyleSheet("font-size: 12px;")
        traj_lay.addWidget(
            card_header("定位轨迹", "局部切平面（ENU）等比例坐标，单位：米", legend)
        )
        self.traj_plot = pg.PlotWidget()
        _style_plot(self.traj_plot)
        _label_axes(self.traj_plot, "东向 E (m)", "北向 N (m)")
        self.traj_plot.setAspectLocked(True)
        self.traj_plot.setMinimumHeight(240)
        self.traj_ref = self.traj_plot.plot(
            pen=pg.mkPen(COLORS["muted"], width=1.8, style=Qt.PenStyle.DashLine)
        )
        self.traj_actual = self.traj_plot.plot(
            pen=pg.mkPen(COLORS["accent"], width=2.4)
        )
        self.traj_current = self.traj_plot.plot(
            pen=None,
            symbol="t",
            symbolSize=12,
            symbolBrush=COLORS["accent_bright"],
            symbolPen=pg.mkPen(COLORS["surface"], width=1.2),
        )
        self.traj_empty = _empty_text(
            self.traj_plot,
            "连接演示设备或串口后，在此绘制定位轨迹与参考轨迹"
            if self._enable_demo
            else "连接串口并接收定位帧后，在此绘制定位轨迹与参考轨迹",
        )
        self.traj_plot.setXRange(-50, 50, padding=0)
        self.traj_plot.setYRange(-35, 35, padding=0)
        self.traj_plot.disableAutoRange()
        traj_lay.addWidget(self.traj_plot, 1)
        middle.addWidget(traj_card, 1)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(10)

        pos_card = make_card()
        pos_card.setMinimumWidth(332)
        pos_card.setMaximumWidth(352)
        pos_lay = QVBoxLayout(pos_card)
        pos_lay.setContentsMargins(18, 10, 18, 10)
        pos_lay.setSpacing(5)
        pos_head = QHBoxLayout()
        pos_head.setContentsMargins(0, 0, 0, 0)
        pos_head.setSpacing(8)
        pos_head.addWidget(make_label("当前定位", "CardTitle"))
        pos_head.addStretch(1)
        self.pos_ref_label = make_label("未设置", "Faint")
        self.pos_ref_label.setStyleSheet("font-size: 11px; font-weight: 600;")
        pos_head.addWidget(self.pos_ref_label)
        self.pos_time = make_label("等待数据", "Faint")
        self.pos_time.setStyleSheet("font-size: 11px;")
        pos_head.addWidget(self.pos_time)
        pos_lay.addLayout(pos_head)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(3)
        self.cell_lat = _ValueCell("纬度", mono=True, inline=True, value_size=12)
        self.cell_lon = _ValueCell("经度", mono=True, inline=True, value_size=12)
        self.cell_alt = _ValueCell("海拔", inline=True, value_size=12)
        self.cell_speed = _ValueCell("速度", inline=True, value_size=12)
        self.cell_heading = _ValueCell("航向", inline=True, value_size=12)
        self.cell_acc = _ValueCell("水平精度", inline=True, value_size=12)
        grid.addWidget(self.cell_lat, 0, 0)
        grid.addWidget(self.cell_lon, 0, 1)
        grid.addWidget(self.cell_alt, 1, 0)
        grid.addWidget(self.cell_speed, 1, 1)
        grid.addWidget(self.cell_heading, 2, 0)
        grid.addWidget(self.cell_acc, 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        pos_lay.addLayout(grid)

        self.cell_x = _ValueCell("X(m)", mono=True, inline=True, value_size=10)
        self.cell_y = _ValueCell("Y(m)", mono=True, inline=True, value_size=10)
        self.cell_z = _ValueCell("Z(m)", mono=True, inline=True, value_size=10)
        xyz_row = QHBoxLayout()
        xyz_row.setContentsMargins(0, 0, 0, 0)
        xyz_row.setSpacing(8)
        for cell in (self.cell_x, self.cell_y, self.cell_z):
            xyz_row.addWidget(cell, 1)
        pos_lay.addLayout(xyz_row)
        pos_lay.addStretch(1)
        right_col.addWidget(pos_card, 0)

        stream_card = make_card()
        stream_card.setMinimumWidth(332)
        stream_card.setMaximumWidth(352)
        stream_lay = QVBoxLayout(stream_card)
        stream_lay.setContentsMargins(18, 10, 18, 10)
        stream_lay.setSpacing(2)
        stream_head = QHBoxLayout()
        stream_head.setContentsMargins(0, 0, 0, 0)
        stream_head.addWidget(make_label("实时帧流", "CardTitle"))
        stream_head.addStretch(1)
        stream_hint = make_label("最新在上", "Faint")
        stream_hint.setStyleSheet("font-size: 10px;")
        stream_head.addWidget(stream_hint)
        stream_lay.addLayout(stream_head)
        self.stream_labels: list[QLabel] = []
        for _ in range(self.STREAM_ROWS):
            lbl = QLabel("")
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(False)
            lbl.setStyleSheet("font-size: 11px;")
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            lbl.setFixedHeight(18)
            lbl.setVisible(False)
            stream_lay.addWidget(lbl)
            self.stream_labels.append(lbl)
        self.stream_empty = make_label("暂无帧数据", "Faint")
        stream_lay.addWidget(self.stream_empty)
        stream_lay.addStretch(1)
        right_col.addWidget(stream_card, 1)
        middle.addLayout(right_col)
        root.addLayout(middle, 3)

        # ---------------- 底部：误差分析 ----------------
        err_card = make_card()
        err_lay = QVBoxLayout(err_card)
        err_lay.setContentsMargins(18, 15, 18, 14)
        err_lay.setSpacing(10)
        self.err_segments = SegmentedControl(["误差时程", "误差散点"])
        self.err_segments.changed.connect(self._on_error_tab)
        scope_wrap = QWidget()
        scope_lay = QHBoxLayout(scope_wrap)
        scope_lay.setContentsMargins(0, 0, 0, 0)
        scope_lay.setSpacing(10)
        self.error_scope_label = make_label("参考样本 0 / 0", "Faint")
        scope_lay.addWidget(self.error_scope_label)
        scope_lay.addWidget(self.err_segments)
        err_lay.addWidget(
            card_header(
                "定位误差分析",
                "水平误差 = √(ΔE² + ΔN²)，单位：米",
                scope_wrap,
            )
        )
        self.error_stack = QStackedWidget()
        self.error_stack.setMinimumHeight(125)

        self.err_time_plot = pg.PlotWidget()
        _style_plot(self.err_time_plot)
        _label_axes(self.err_time_plot, "相对时间 (s)", "水平误差 (m)")
        self.err_time_curve = self.err_time_plot.plot(
            pen=pg.mkPen(COLORS["accent"], width=2.0),
            fillLevel=0.0,
            brush=pg.mkBrush(45, 212, 191, 34),
        )
        self.err_rms_line = pg.InfiniteLine(
            pos=0.0,
            angle=0,
            pen=pg.mkPen(COLORS["amber"], width=1.2, style=Qt.PenStyle.DashLine),
            label="RMS {value:.2f} m",
            labelOpts={
                "color": COLORS["amber"],
                "position": 0.9,
                "anchors": [(0.0, 1.0), (0.0, 1.0)],
                "fill": None,
            },
        )
        self.err_rms_line.setVisible(False)
        self.err_time_plot.addItem(self.err_rms_line, ignoreBounds=True)
        self.err_time_empty = _empty_text(
            self.err_time_plot, "未设置参考位置：可在上方手动输入，或接收带参考字段的定位帧"
        )
        self.err_time_plot.setYRange(0, 5, padding=0)
        self.error_stack.addWidget(self.err_time_plot)

        self.err_scatter_plot = pg.PlotWidget()
        _style_plot(self.err_scatter_plot)
        _label_axes(self.err_scatter_plot, "东向误差 ΔE (m)", "北向误差 ΔN (m)")
        self.err_scatter_plot.setAspectLocked(True)
        zero_pen = pg.mkPen(COLORS["border_light"], width=1.0)
        self.err_scatter_plot.addItem(
            pg.InfiniteLine(pos=0.0, angle=90, pen=zero_pen), ignoreBounds=True
        )
        self.err_scatter_plot.addItem(
            pg.InfiniteLine(pos=0.0, angle=0, pen=zero_pen), ignoreBounds=True
        )
        self.err_circle = pg.PlotDataItem(
            pen=pg.mkPen(COLORS["amber"], width=1.3, style=Qt.PenStyle.DashLine)
        )
        self.err_circle.setVisible(False)
        self.err_scatter_plot.addItem(self.err_circle)
        self.err_scatter_dots = self.err_scatter_plot.plot(
            pen=None,
            symbol="o",
            symbolSize=5,
            symbolBrush=pg.mkBrush(45, 212, 191, 150),
            symbolPen=None,
        )
        self.err_scatter_current = self.err_scatter_plot.plot(
            pen=None,
            symbol="o",
            symbolSize=9,
            symbolBrush=COLORS["accent_bright"],
            symbolPen=pg.mkPen(COLORS["surface"], width=1.4),
        )
        self.err_scatter_empty = _empty_text(
            self.err_scatter_plot, "未设置参考位置：可在上方手动输入，或接收带参考字段的定位帧"
        )
        self.err_scatter_plot.setXRange(-3, 3, padding=0)
        self.err_scatter_plot.setYRange(-3, 3, padding=0)
        self.error_stack.addWidget(self.err_scatter_plot)
        err_lay.addWidget(self.error_stack, 1)
        root.addWidget(err_card, 0)

    def _build_reference_card(self) -> QFrame:
        card = make_card()
        lay = QHBoxLayout(card)
        lay.setContentsMargins(18, 10, 18, 11)
        lay.setSpacing(12)

        left = QWidget()
        left.setFixedWidth(258)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(2)
        left_lay.addWidget(make_label("参考位置", "CardTitle"))
        self.ref_status = QLabel("未设置参考 · 仅输出定位与坐标")
        self.ref_status.setObjectName("Faint")
        self.ref_status.setStyleSheet("font-size: 11px;")
        self.ref_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left_lay.addWidget(self.ref_status)
        lay.addWidget(left)

        self.ref_segments = SegmentedControl([label for _, label in REFERENCE_FORMATS])
        self.ref_segments.setToolTip(
            "参考位置输入坐标系：经纬高（度）、经纬高（弧度）或地心地固 XYZ（米）"
        )
        self.ref_segments.changed.connect(self._on_ref_format_changed)
        lay.addWidget(self.ref_segments)

        fields = QHBoxLayout()
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(8)
        self.ref_caps: list[QLabel] = []
        self.ref_edits: list[QLineEdit] = []
        for index in range(3):
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(2)
            cap = make_label("", "Faint")
            cap.setStyleSheet("font-size: 10px;")
            edit = QLineEdit()
            edit.setMinimumWidth(102)
            edit.setMaximumWidth(126)
            edit.returnPressed.connect(self._apply_manual_reference)
            edit.textEdited.connect(self._clear_ref_input_error)
            col.addWidget(cap)
            col.addWidget(edit)
            fields.addLayout(col)
            self.ref_caps.append(cap)
            self.ref_edits.append(edit)
        lay.addLayout(fields)

        self.btn_ref_apply = QPushButton("应用")
        self.btn_ref_apply.setObjectName("Primary")
        self.btn_ref_apply.setMinimumWidth(64)
        self.btn_ref_apply.setToolTip("应用手动参考位置（留空字段无效）；不输入时使用帧内参考字段或仅输出定位值")
        self.btn_ref_apply.clicked.connect(self._apply_manual_reference)
        lay.addWidget(self.btn_ref_apply)

        self.btn_ref_clear = QPushButton("清除")
        self.btn_ref_clear.setMinimumWidth(64)
        self.btn_ref_clear.setToolTip("清除手动参考位置，恢复使用帧内参考字段")
        self.btn_ref_clear.clicked.connect(self._clear_manual_reference)
        lay.addWidget(self.btn_ref_clear)
        lay.addStretch(1)

        self._update_ref_fields()
        return card

    # ------------------------------------------------------------------ 参考位置输入
    def _update_ref_fields(self) -> None:
        captions = self.REF_CAPTIONS[self._ref_format]
        placeholders = self.REF_PLACEHOLDERS[self._ref_format]
        for cap, edit, caption, placeholder in zip(self.ref_caps, self.ref_edits, captions, placeholders):
            cap.setText(caption)
            edit.setPlaceholderText(placeholder)

    def _read_reference(self) -> ReferencePosition:
        texts = [edit.text().strip().replace("，", ",") for edit in self.ref_edits]
        if any(not text for text in texts):
            raise ValueError("请填写完整的三个参考位置分量")
        try:
            values = [float(text) for text in texts]
        except ValueError as exc:
            raise ValueError("参考位置分量必须是数字") from exc
        return ReferencePosition.from_values(self._ref_format, values[0], values[1], values[2])

    def _on_ref_format_changed(self, index: int) -> None:
        if not (0 <= index < len(REFERENCE_FORMATS)):
            return
        new_format = REFERENCE_FORMATS[index][0]
        old_format = self._ref_format
        if new_format == old_format:
            return
        converted: tuple[str, str, str] | None = None
        try:
            ref = self._read_reference()
        except ValueError:
            ref = None
        if ref is not None:
            if new_format == "rad":
                converted = (f"{ref.lat_rad:.9f}", f"{ref.lon_rad:.9f}", f"{ref.alt:.3f}")
            elif new_format == "xyz":
                x, y, z = ref.xyz
                converted = (f"{x:.3f}", f"{y:.3f}", f"{z:.3f}")
            else:
                converted = (f"{ref.lat:.7f}", f"{ref.lon:.7f}", f"{ref.alt:.3f}")
        self._ref_format = new_format
        self._update_ref_fields()
        if converted is not None:
            for edit, text in zip(self.ref_edits, converted):
                edit.setText(text)
        self._ref_input_error = None
        self._refresh_reference_status(self._manual_ref, None)

    def _clear_ref_input_error(self) -> None:
        if self._ref_input_error is None:
            return
        self._ref_input_error = None
        self._refresh_reference_status(self._manual_ref, None)

    def _apply_manual_reference(self) -> None:
        try:
            ref = self._read_reference()
        except ValueError as exc:
            self._ref_input_error = str(exc)
            self._set_ref_status(f"输入无效：{exc}", COLORS["red"], str(exc))
            self.notify.emit(f"参考位置无效：{exc}", "warning")
            return
        self._ref_input_error = None
        self._manual_ref = ref
        self._set_ref_status(
            f"待应用 · {ref.lat:.7f}°, {ref.lon:.7f}°, {ref.alt:.2f} m",
            COLORS["accent"],
            ref.describe(),
        )
        self.manualReferenceChanged.emit(ref)

    def _clear_manual_reference(self) -> None:
        self._manual_ref = None
        self._ref_input_error = None
        for edit in self.ref_edits:
            edit.clear()
        self._refresh_reference_status(None, None)
        self.manualReferenceChanged.emit(None)

    def _set_ref_status(self, text: str, color: str, tooltip: str = "") -> None:
        self.ref_status.setText(elide_text(text, 26))
        self.ref_status.setToolTip(tooltip or text)
        self.ref_status.setStyleSheet(f"font-size: 11px; color: {color};")

    def _refresh_reference_status(
        self,
        manual: ReferencePosition | None,
        frame_ref: tuple[float, float, float | None] | None,
    ) -> None:
        self._manual_ref = manual
        if self._ref_input_error:
            self._set_ref_status(f"输入无效：{self._ref_input_error}", COLORS["red"], self._ref_input_error)
            return
        if manual is not None:
            origin = {"deg": "度制", "rad": "弧度制", "xyz": "XYZ"}.get(manual.source_format, "")
            text = f"手动参考({origin}) · {manual.lat:.7f}°, {manual.lon:.7f}°, {manual.alt:.2f} m"
            self._set_ref_status(text, COLORS["accent"], "手动参考位置：" + manual.describe())
        elif frame_ref is not None:
            lat, lon, alt = frame_ref
            alt_text = f"{alt:.2f} m" if alt is not None else "—"
            self._set_ref_status(
                f"帧内参考 · {lat:.7f}°, {lon:.7f}°, {alt_text}",
                COLORS["blue"],
                "参考位置来自接收帧内的参考字段；可在上方输入手动参考位置覆盖",
            )
        else:
            self._set_ref_status(
                "未设置参考 · 仅输出定位与坐标",
                COLORS["faint"],
                "未设置参考时仍会输出经纬度、弧度、XYZ、轨迹、速度与航向；误差指标需参考位置",
            )

    # ------------------------------------------------------------------ 交互
    def _on_error_tab(self, index: int) -> None:
        self.error_stack.setCurrentIndex(index)

    # ------------------------------------------------------------------ 数据更新
    def clear(self) -> None:
        self._stream_entries.clear()
        self._has_origin = False
        self.stat_total.set_value("—", "", "等待连接与数据")
        self.stat_rms_h.set_value("—", "", "相对参考轨迹")
        self.stat_cep50.set_value("—", "", "50% 误差半径")
        self.stat_cep95.set_value("—", "", "95% 分位误差")
        self.stat_max.set_value("—", "", "全部有效样本")
        self.stat_rms_v.set_value("—", "", "相对参考高程")

        self.pos_time.setText("等待数据")
        for cell in (
            self.cell_lat,
            self.cell_lon,
            self.cell_alt,
            self.cell_speed,
            self.cell_heading,
            self.cell_acc,
            self.cell_x,
            self.cell_y,
            self.cell_z,
        ):
            cell.set("—")
        self.pos_ref_label.setText("未设置")
        self.pos_ref_label.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {COLORS['faint']};")
        self.pos_ref_label.setToolTip("")
        self._refresh_reference_status(self._manual_ref, None)

        for lbl in self.stream_labels:
            lbl.clear()
            lbl.setVisible(False)
        self.stream_empty.setVisible(True)

        self.traj_actual.setData([], [])
        self.traj_ref.setData([], [])
        self.traj_current.setData([], [])
        self.traj_empty.setVisible(True)
        self.traj_plot.setXRange(-50, 50, padding=0)
        self.traj_plot.setYRange(-35, 35, padding=0)
        self.traj_plot.disableAutoRange()

        self.error_scope_label.setText("参考样本 0 / 0")
        self.err_time_curve.setData([], [])
        self.err_rms_line.setVisible(False)
        self.err_time_empty.setVisible(True)
        self.err_time_plot.setYRange(0, 5, padding=0)
        self.err_time_plot.disableAutoRange()

        self.err_scatter_dots.setData([], [])
        self.err_scatter_current.setData([], [])
        self.err_circle.setVisible(False)
        self.err_scatter_empty.setVisible(True)
        self.err_scatter_plot.setXRange(-3, 3, padding=0)
        self.err_scatter_plot.setYRange(-3, 3, padding=0)
        self.err_scatter_plot.disableAutoRange()

    def push_stream(self, result: ParseResult) -> None:
        time_text = _time_ms(result.timestamp)
        dir_color = COLORS["accent"] if result.direction == "recv" else COLORS["amber"]
        direction = "RX" if result.direction == "recv" else "TX"
        summary = html.escape(elide_text(result.summary(), 14))
        entry = (
            f'<span style="color:{COLORS["faint"]};">{time_text}</span>&nbsp;'
            f'<span style="color:{dir_color}; font-weight:700;">{direction}</span>&nbsp;'
            f'<span style="color:{COLORS["text_soft"]};">{html.escape(result.frame_name)}</span>'
            f'&nbsp;<span style="color:{COLORS["muted"]};">· {summary}</span>'
        )
        self._stream_entries.insert(0, entry)
        del self._stream_entries[self.STREAM_ROWS:]
        self.stream_empty.setVisible(False)
        for index, lbl in enumerate(self.stream_labels):
            if index < len(self._stream_entries):
                lbl.setText(self._stream_entries[index])
                lbl.setVisible(True)
            else:
                lbl.clear()
                lbl.setVisible(False)

    def refresh(self, analyzer: NavigationAnalyzer) -> None:
        samples = analyzer.samples
        metrics = analyzer.metrics()
        total = metrics.total
        with_ref = metrics.with_ref
        manual = analyzer.manual_reference
        frame_ref: tuple[float, float, float | None] | None = None
        if manual is None:
            for sample in reversed(samples):
                if sample.frame_ref_lat is not None and sample.frame_ref_lon is not None:
                    frame_ref = (
                        float(sample.frame_ref_lat),
                        float(sample.frame_ref_lon),
                        float(sample.frame_ref_alt) if sample.frame_ref_alt is not None else None,
                    )
                    break
        self._refresh_reference_status(manual, frame_ref)

        # ---------- 指标卡 ----------
        if total == 0:
            self.stat_total.set_value("0", "个", "等待连接与数据")
        elif with_ref:
            source_text = "手动参考" if manual is not None else "帧内参考"
            self.stat_total.set_value(str(total), "个", f"有效定位点 · {source_text} {with_ref} 个")
        else:
            self.stat_total.set_value(str(total), "个", "有效定位点 · 无参考（仍输出定位/XYZ）")
        if with_ref:
            self.stat_rms_h.set_value(_fmt_metric(metrics.rms_h), "m", f"相对参考轨迹 · {with_ref} 点")
            self.stat_cep50.set_value(_fmt_metric(metrics.cep50), "m", "50% 误差半径")
            self.stat_cep95.set_value(_fmt_metric(metrics.cep95), "m", "95% 分位误差")
            self.stat_max.set_value(_fmt_metric(metrics.max_h), "m", "最大水平偏差")
            self.stat_rms_v.set_value(_fmt_metric(metrics.rms_v), "m", "相对参考高程")
        else:
            hint = "需设置参考位置" if total else "相对参考轨迹"
            self.stat_rms_h.set_value("—", "", hint)
            self.stat_cep50.set_value("—", "", hint)
            self.stat_cep95.set_value("—", "", hint)
            self.stat_max.set_value("—", "", hint)
            self.stat_rms_v.set_value("—", "", "相对参考高程")

        if not samples:
            return
        last = samples[-1]

        # ---------- 当前定位 ----------
        self.pos_time.setText(_time_ms(last.timestamp))
        self.cell_lat.set(f"{last.lat:.7f}", "°")
        self.cell_lat.value.setToolTip(f"{last.lat_rad:.10f} rad")
        self.cell_lon.set(f"{last.lon:.7f}", "°")
        self.cell_lon.value.setToolTip(f"{last.lon_rad:.10f} rad")
        self.cell_alt.set(f"{last.alt:.2f}" if last.alt is not None else "—", "m")
        self.cell_speed.set(f"{last.speed:.2f}" if last.speed is not None else "—", "m/s")
        self.cell_heading.set(f"{last.heading:.1f}" if last.heading is not None else "—", "°")
        self.cell_acc.set(f"{last.accuracy_h:.2f}" if last.accuracy_h is not None else "—", "m")
        self.cell_x.set(f"{last.x:.3f}")
        self.cell_y.set(f"{last.y:.3f}")
        self.cell_z.set(f"{last.z:.3f}")
        ref_text = {"manual": "手动参考", "frame": "帧内参考", "none": "未设置"}.get(last.ref_source, "未设置")
        ref_color = {
            "manual": COLORS["accent"],
            "frame": COLORS["blue"],
            "none": COLORS["faint"],
        }.get(last.ref_source, COLORS["faint"])
        self.pos_ref_label.setText(ref_text)
        self.pos_ref_label.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {ref_color};")
        if manual is not None:
            ref_tip = "手动参考位置：" + manual.describe()
        elif last.has_ref and last.ref_lat is not None and last.ref_lon is not None:
            alt_text = f"{last.ref_alt:.2f} m" if last.ref_alt is not None else "—"
            ref_tip = f"帧内参考：纬度 {last.ref_lat:.7f}° / 经度 {last.ref_lon:.7f}° / 海拔 {alt_text}"
        else:
            ref_tip = "未设置参考位置；可在上方手动输入参考位置，定位与 XYZ 仍正常输出"
        self.pos_ref_label.setToolTip(ref_tip)

        # ---------- 轨迹图 ----------
        east = np.fromiter((s.east for s in samples), dtype=float, count=len(samples))
        north = np.fromiter((s.north for s in samples), dtype=float, count=len(samples))
        self.traj_actual.setData(east, north)
        ref_pts = [s for s in samples if s.has_ref and s.ref_east is not None and s.ref_north is not None]
        if ref_pts:
            self.traj_ref.setData(
                np.fromiter((s.ref_east for s in ref_pts), dtype=float, count=len(ref_pts)),
                np.fromiter((s.ref_north for s in ref_pts), dtype=float, count=len(ref_pts)),
            )
        else:
            self.traj_ref.setData([], [])
        self.traj_current.setData([last.east], [last.north])
        self.traj_empty.setVisible(False)
        if not self._has_origin:
            self._has_origin = True
            self.traj_plot.enableAutoRange()
        if len(samples) <= 2 or len(samples) % 5 == 0:
            self.traj_plot.autoRange(padding=0.10)

        # ---------- 误差图 ----------
        err_pts = [s for s in samples if s.has_ref and s.err_h is not None]
        self.error_scope_label.setText(f"参考样本 {with_ref} / {total}")
        if not err_pts:
            self.err_time_curve.setData([], [])
            self.err_rms_line.setVisible(False)
            self.err_time_empty.setVisible(True)
            self.err_scatter_dots.setData([], [])
            self.err_scatter_current.setData([], [])
            self.err_circle.setVisible(False)
            self.err_scatter_empty.setVisible(True)
            return

        t0 = samples[0].timestamp
        xs = np.fromiter((s.timestamp - t0 for s in err_pts), dtype=float, count=len(err_pts))
        ys = np.fromiter((float(s.err_h) for s in err_pts), dtype=float, count=len(err_pts))
        self.err_time_curve.setData(xs, ys)
        self.err_time_empty.setVisible(False)
        rms_h = metrics.rms_h
        if rms_h is not None:
            self.err_rms_line.setVisible(True)
            self.err_rms_line.setValue(float(rms_h))
        if len(err_pts) <= 2 or len(err_pts) % 5 == 0:
            self.err_time_plot.autoRange(padding=0.08)
            self.err_time_plot.setYRange(0.0, max(1.0, float(np.max(ys)) * 1.25), padding=0)

        ex = np.fromiter((float(s.err_east) for s in err_pts if s.err_east is not None), dtype=float)
        ny = np.fromiter((float(s.err_north) for s in err_pts if s.err_north is not None), dtype=float)
        self.err_scatter_dots.setData(ex, ny)
        if len(ex):
            self.err_scatter_current.setData([ex[-1]], [ny[-1]])
        self.err_scatter_empty.setVisible(False)
        if rms_h is not None:
            theta = np.linspace(0.0, 2.0 * math.pi, 120)
            radius = float(rms_h)
            self.err_circle.setData(radius * np.cos(theta), radius * np.sin(theta))
            self.err_circle.setVisible(True)
        elif len(ex):
            self.err_circle.setVisible(False)
        if len(err_pts) <= 2 or len(err_pts) % 5 == 0:
            extent = max(
                float(np.max(np.abs(ex))) if len(ex) else 0.0,
                float(np.max(np.abs(ny))) if len(ny) else 0.0,
                float(rms_h) if rms_h is not None else 0.0,
                1.0,
            ) * 1.25
            self.err_scatter_plot.setXRange(-extent, extent, padding=0)
            self.err_scatter_plot.setYRange(-extent, extent, padding=0)
