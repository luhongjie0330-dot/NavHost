"""组帧发送页：按发送帧定义填写字段物理量，实时编码预览并下发。"""
from __future__ import annotations

import math
import time
from typing import Any, Callable, Iterable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .models import (
    CHECKSUM_INFO,
    DTYPE_INFO,
    DIRECTION_SHORT,
    FieldDef,
    FrameDef,
    ProtocolDef,
    ProtocolError,
    format_bit_states,
    format_value_map,
    repeat_value_key,
    subframe_value_key,
)
from .protocol import (
    ParseResult,
    decode_single_frame,
    encode_frame,
    format_physical,
    physical_limits,
)
from .theme import COLORS, MONO_FAMILY
from .widgets import (
    FrameLayoutBar,
    card_header,
    colored_hex_html,
    configure_hex_edit,
    first_frame_values,
    make_card,
    make_label,
    page_header,
    segment_legend_html,
)


def _time_ms(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - int(ts)) * 1000)
    return time.strftime("%H:%M:%S", local) + f".{ms:03d}"


def _decimals_for(fd) -> int:
    scale = abs(float(fd.scale))
    kind = DTYPE_INFO[fd.dtype]["kind"]
    if kind in ("int", "uint"):
        if scale >= 1.0:
            return 0
        return min(8, max(0, math.ceil(-math.log10(scale) - 1e-12)))
    if scale < 1.0:
        return min(8, max(0, math.ceil(-math.log10(scale) - 1e-12)))
    return 4 if fd.dtype == "float32" else 6


def _step_for(fd, decimals: int) -> float:
    scale = abs(float(fd.scale))
    if decimals == 0:
        return 1.0 if scale <= 1.0 else scale
    return max(10.0 ** (-decimals), min(scale, 10.0 ** (-decimals) * 10.0))


class SendPage(QWidget):
    notify = Signal(str, str)

    MAX_SENT_ROWS = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._protocol: ProtocolDef | None = None
        self._frame: FrameDef | None = None
        self._edits: dict[str, QDoubleSpinBox] = {}
        self._combo_edits: dict[str, QComboBox] = {}
        self._custom_spins: dict[str, QDoubleSpinBox] = {}
        self._bit_edits: dict[str, list[QCheckBox]] = {}
        self._bit_summaries: dict[str, QLabel] = {}
        self._fields_by_name: dict[str, FieldDef] = {}
        self._row_widgets: dict[str, QWidget] = {}
        self._conditional_rows: dict[str, list[QWidget]] = {}
        self._defaults: dict[str, float] = {}
        self._meaning_labels: dict[str, QLabel] = {}
        self._valid = False
        self._connected_channels: set[int] = set()
        self._send_handler: Callable[[bytes, ParseResult], bool] | None = None
        self._auto_timer = QTimer(self)
        self._auto_timer.timeout.connect(self._on_auto_timeout)
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        root.addWidget(
            page_header(
                "组帧发送",
                "选择发送帧并填写字段物理量，软件按类型与比例因子自动换算原始值、计算校验并组帧下发。",
            )
        )

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(14)

        # ---------------- 左：填写帧内容 ----------------
        form_card = make_card()
        form_lay = QVBoxLayout(form_card)
        form_lay.setContentsMargins(18, 15, 18, 15)
        form_lay.setSpacing(10)

        self.frame_combo = QComboBox()
        self.frame_combo.setMinimumWidth(230)
        self.frame_combo.currentIndexChanged.connect(self._on_frame_selected)
        form_lay.addWidget(
            card_header("填写帧内容", "按字段含义填入物理量，支持比例因子换算", self.frame_combo)
        )
        self.form_info = make_label("—", "Faint")
        form_lay.addWidget(self.form_info)

        self.form_scroll = QScrollArea()
        self.form_scroll.setObjectName("EditorScroll")
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        form_lay.addWidget(self.form_scroll, 1)

        self.form_empty = make_label(
            "当前协议没有定义发送帧（TX）。\n请在「协议配置」中新增发送帧并应用配置。", "Faint"
        )
        self.form_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.form_empty.setWordWrap(True)
        form_lay.addWidget(self.form_empty, 1)
        body.addWidget(form_card, 5)

        # ---------------- 右：预览与下发 ----------------
        preview_card = make_card()
        preview_lay = QVBoxLayout(preview_card)
        preview_lay.setContentsMargins(18, 15, 18, 15)
        preview_lay.setSpacing(10)
        preview_lay.addWidget(card_header("帧预览与下发", "实时展示按当前字段值编码后的完整帧"))
        self.layout_bar = FrameLayoutBar()
        preview_lay.addWidget(self.layout_bar)

        hex_frame = QFrame()
        hex_frame.setObjectName("CardSoft")
        hex_lay = QVBoxLayout(hex_frame)
        hex_lay.setContentsMargins(12, 10, 12, 10)
        hex_lay.setSpacing(6)
        self.hex_view = QTextEdit()
        configure_hex_edit(self.hex_view)
        self.hex_view.setMinimumHeight(62)
        self.hex_view.setMaximumHeight(110)
        hex_lay.addWidget(self.hex_view)
        self.legend_label = QLabel(segment_legend_html())
        self.legend_label.setTextFormat(Qt.TextFormat.RichText)
        hex_lay.addWidget(self.legend_label)
        preview_lay.addWidget(hex_frame)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)
        self.meta_len = make_label("—", "Pill")
        self.meta_id = make_label("—", "Pill")
        self.meta_crc = make_label("—", "Pill")
        for pill in (self.meta_len, self.meta_id, self.meta_crc):
            meta_row.addWidget(pill)
        meta_row.addStretch(1)
        preview_lay.addLayout(meta_row)

        self.error_label = make_label("", "ErrorText")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        preview_lay.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)
        self.btn_send = QPushButton("下发帧")
        self.btn_send.setObjectName("Primary")
        self.btn_send.setMinimumHeight(34)
        self.btn_send.clicked.connect(lambda: self._do_send(auto=False))
        self.btn_defaults = QPushButton("恢复默认值")
        self.btn_defaults.clicked.connect(self._restore_defaults)
        self.conn_hint = make_label("未连接 · 请先在顶部连接串口或演示设备", "Faint")
        self.conn_hint.setStyleSheet(f"color: {COLORS['amber']}; font-size: 11px;")
        btn_row.addWidget(self.btn_send)
        btn_row.addWidget(self.btn_defaults)
        btn_row.addStretch(1)
        btn_row.addWidget(self.conn_hint)
        preview_lay.addLayout(btn_row)

        auto_row = QHBoxLayout()
        auto_row.setContentsMargins(0, 0, 0, 0)
        auto_row.setSpacing(8)
        self.auto_check = QCheckBox("定时自动发送")
        self.auto_check.toggled.connect(self._on_auto_toggled)
        self.auto_interval = QSpinBox()
        self.auto_interval.setRange(100, 60000)
        self.auto_interval.setSingleStep(100)
        self.auto_interval.setValue(500)
        self.auto_interval.setSuffix(" ms")
        self.auto_interval.setFixedWidth(116)
        self.auto_interval.valueChanged.connect(self._on_auto_interval_changed)
        auto_row.addWidget(self.auto_check)
        auto_row.addWidget(make_label("发送周期", "Faint"))
        auto_row.addWidget(self.auto_interval)
        auto_row.addStretch(1)
        preview_lay.addLayout(auto_row)

        preview_lay.addWidget(make_label("最近下发", "SectionLabel"))
        self.sent_table = QTableWidget(0, 5)
        self.sent_table.setHorizontalHeaderLabels(["时间", "通道", "帧名称", "字节", "值摘要"])
        self.sent_table.verticalHeader().setVisible(False)
        self.sent_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sent_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.sent_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sent_table.setShowGrid(False)
        self.sent_table.verticalHeader().setDefaultSectionSize(28)
        sent_header = self.sent_table.horizontalHeader()
        sent_header.setFixedHeight(28)
        for col, width in ((0, 100), (1, 46), (2, 112), (3, 44)):
            sent_header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.sent_table.setColumnWidth(col, width)
        sent_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.sent_table.setFixedHeight(28 + self.MAX_SENT_ROWS * 28 + 4)
        preview_lay.addWidget(self.sent_table)
        self.sent_empty = make_label("暂无下发记录", "Faint")
        preview_lay.addWidget(self.sent_empty)
        preview_lay.addStretch(1)
        body.addWidget(preview_card, 4)
        root.addLayout(body, 1)

    # ------------------------------------------------------------------ 协议与帧
    def set_send_handler(self, handler: Callable[[bytes, ParseResult], bool]) -> None:
        self._send_handler = handler

    def set_protocol(self, protocol: ProtocolDef) -> None:
        self._protocol = protocol
        self.stop_auto_send()
        self.frame_combo.blockSignals(True)
        self.frame_combo.clear()
        for frame in protocol.tx_frames:
            self.frame_combo.addItem(f"{frame.name}  ·  CH{frame.channel}  ·  ID {frame.id_hex}", frame.name)
        self.frame_combo.blockSignals(False)
        self._clear_sent()
        if protocol.tx_frames:
            self.frame_combo.setCurrentIndex(0)
            self._build_form(protocol.tx_frames[0])
        else:
            self._frame = None
            self._edits = {}
            self._combo_edits = {}
            self._custom_spins = {}
            self._bit_edits = {}
            self._bit_summaries = {}
            self._fields_by_name = {}
            self._row_widgets = {}
            self._conditional_rows = {}
            self._meaning_labels = {}
            self._valid = False
            self._set_empty_state(True)

    def _on_frame_selected(self, index: int) -> None:
        if self._protocol is None or index < 0:
            return
        name = self.frame_combo.itemData(index)
        frame = next((f for f in self._protocol.tx_frames if f.name == name), None)
        self.stop_auto_send()
        if frame is None:
            self._set_empty_state(True)
            return
        self._build_form(frame)

    def _set_empty_state(self, empty: bool) -> None:
        self.form_scroll.setVisible(not empty)
        self.form_empty.setVisible(empty)
        self.frame_combo.setEnabled(not empty and self.frame_combo.count() > 0)
        self.form_info.setText("—" if empty else self.form_info.text())
        self.layout_bar.set_frame(None)
        self.hex_view.setHtml("")
        for pill in (self.meta_len, self.meta_id, self.meta_crc):
            pill.setText("—")
        self.error_label.setVisible(False)
        self._valid = False
        self._refresh_controls()

    def _make_spin(self, fd: FieldDef, default_value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        decimals = _decimals_for(fd)
        spin.setDecimals(decimals)
        spin.setSingleStep(_step_for(fd, decimals))
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        spin.setKeyboardTracking(False)
        spin.setMinimumHeight(32)
        spin.setMinimumWidth(130)
        spin.setStyleSheet(
            f"font-family: '{MONO_FAMILY}', 'Consolas', monospace; font-size: 13px;"
        )
        limits = physical_limits(fd)
        if limits is None:
            lo, hi = -1e15, 1e15
        else:
            lo, hi = max(limits[0], -1e18), min(limits[1], 1e18)
        if lo > hi:
            lo, hi = -1e18, 1e18
        spin.setRange(lo, hi)
        spin.setValue(min(max(float(default_value), lo), hi))
        return spin

    def _build_field_row(
        self,
        fd: FieldDef,
        key: str,
        condition_name: str = "",
    ) -> QWidget:
        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(10)

        label_col = QVBoxLayout()
        label_col.setContentsMargins(0, 0, 0, 0)
        label_col.setSpacing(2)
        title = fd.label or fd.name
        name_text = f"{title}  ({fd.name})" if fd.label and fd.label != fd.name else fd.name
        name_label = make_label(name_text, "FieldLabel")
        name_label.setWordWrap(True)
        name_label.setToolTip(name_text)
        label_col.addWidget(name_label)
        dt_label = DTYPE_INFO[fd.dtype]["label"].split(" · ")[0]
        scale_text = f"× {fd.scale:g}"
        if fd.is_bitfield:
            mode_text = " · 逐位" if fd.per_bit else ""
            field_meta = f"位域 {fd.bit_offset}:{fd.bit_width}（{fd.bit_width} 位{mode_text}）"
        else:
            field_meta = f"{fd.size} 字节"
        meta_label = make_label(f"{dt_label}  ·  比例因子 {scale_text}  ·  {field_meta}", "Faint")
        meta_label.setWordWrap(True)
        label_col.addWidget(meta_label)
        meaning_label = make_label("", "Faint")
        meaning_label.setWordWrap(True)
        if fd.value_map:
            meaning_label.setToolTip("取值含义：" + format_value_map(fd.value_map))
        label_col.addWidget(meaning_label)
        label_wrap = QWidget()
        label_wrap.setLayout(label_col)
        label_wrap.setFixedWidth(220)
        row_lay.addWidget(label_wrap)
        self._meaning_labels[key] = meaning_label
        self._fields_by_name[key] = fd
        default_value = self._defaults.get(key, 0.0)

        if fd.is_bitfield and fd.per_bit:
            bit_panel = QWidget()
            bit_lay = QVBoxLayout(bit_panel)
            bit_lay.setContentsMargins(0, 0, 0, 0)
            bit_lay.setSpacing(4)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(4)
            boxes: list[QCheckBox] = []
            columns = 4 if fd.bit_width > 4 else max(1, fd.bit_width)
            for bit in range(fd.bit_width):
                box = QCheckBox(f"bit{bit}")
                states_text = format_bit_states(fd.bit_labels.get(str(bit)))
                tip = f"bit{bit}（权重 {1 << bit}）：勾选 = 1，未勾选 = 0"
                if states_text:
                    tip += f"\n含义：{states_text}"
                box.setToolTip(tip)
                box.toggled.connect(lambda *_args, k=key, f=fd: self._on_bit_changed(k, f))
                grid.addWidget(box, bit // columns, bit % columns)
                boxes.append(box)
            bit_lay.addLayout(grid)
            summary = make_label("", "Faint")
            summary.setWordWrap(True)
            bit_lay.addWidget(summary)
            row_lay.addWidget(bit_panel, 1)
            self._bit_edits[key] = boxes
            self._bit_summaries[key] = summary
            self._set_bits_from_physical(fd, boxes, default_value)
            self._refresh_bit_summary(key, fd)
        elif fd.value_map and not fd.is_bitfield:
            combo = QComboBox()
            combo.setMinimumHeight(32)
            combo.setMinimumWidth(190)
            combo.setToolTip("取值含义：" + format_value_map(fd.value_map))
            for raw_key, meaning in fd.value_map.items():
                try:
                    raw_int = int(str(raw_key), 0)
                except ValueError:
                    continue
                combo.addItem(f"{raw_key} · {meaning}", raw_int * float(fd.scale))
            combo.addItem("自定义输入…", None)
            custom_spin = self._make_spin(fd, default_value)
            custom_spin.setVisible(False)
            control_host = QWidget()
            control_lay = QHBoxLayout(control_host)
            control_lay.setContentsMargins(0, 0, 0, 0)
            control_lay.setSpacing(6)
            control_lay.addWidget(combo, 1)
            control_lay.addWidget(custom_spin, 1)
            self._combo_edits[key] = combo
            self._custom_spins[key] = custom_spin
            self._edits[key] = custom_spin
            self._apply_combo_value(key, fd, default_value)
            combo.currentIndexChanged.connect(
                lambda *_args, k=key, f=fd: self._on_combo_changed(k, f)
            )
            custom_spin.valueChanged.connect(
                lambda *_args, k=key, f=fd, s=custom_spin: self._on_spin_changed(k, f, s)
            )
            row_lay.addWidget(control_host, 1)
        else:
            spin = self._make_spin(fd, default_value)
            spin.valueChanged.connect(
                lambda *_args, k=key, f=fd, s=spin: self._on_spin_changed(k, f, s)
            )
            row_lay.addWidget(spin, 1)
            self._edits[key] = spin
            self._refresh_meaning(key, fd)
        unit_label = make_label(fd.unit, "Muted")
        unit_label.setFixedWidth(48)
        unit_label.setToolTip(fd.unit)
        row_lay.addWidget(unit_label)
        self._row_widgets[key] = row
        if condition_name:
            self._conditional_rows.setdefault(condition_name, []).append(row)
        return row

    def _build_form(self, frame: FrameDef) -> None:
        self._frame = frame
        self._defaults = first_frame_values(frame)
        self._edits = {}
        self._combo_edits = {}
        self._custom_spins = {}
        self._bit_edits = {}
        self._bit_summaries = {}
        self._fields_by_name = {}
        self._row_widgets = {}
        self._conditional_rows = {}
        self._meaning_labels = {}
        self._set_empty_state(False)
        content = QWidget()
        content.setObjectName("ScrollBody")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 2, 6, 2)
        lay.setSpacing(8)

        def _section(text: str, bold: bool = True) -> None:
            label = make_label(text, "FieldLabel" if bold else "Faint")
            label.setWordWrap(True)
            lay.addWidget(label)

        target_cond = {}
        for cond in frame.conditional_groups:
            for target in cond.field_names:
                target_cond[target] = cond

        fields = frame.fields
        name_index = {fd.name: i for i, fd in enumerate(fields)}
        starts: dict[int, tuple[int, Any]] = {}
        for group in frame.repeat_groups:
            indices = sorted(name_index[name] for name in group.field_names if name in name_index)
            if indices and indices == list(range(indices[0], indices[-1] + 1)):
                starts[indices[0]] = (indices[-1] + 1, group)

        index = 0
        while index < len(fields):
            if index in starts:
                end, group = starts[index]
                _section(f"重复组 · {group.name} · 循环 {int(group.count)} 次")
                for rep in range(max(0, int(group.count))):
                    _section(f"{group.name} · 第 {rep + 1} / {int(group.count)} 次", bold=False)
                    for fd in fields[index:end]:
                        key = repeat_value_key(group.name, rep, fd.name)
                        row = self._build_field_row(fd, key)
                        lay.addWidget(row)
                index = end
                continue
            fd = fields[index]
            cond = target_cond.get(fd.name)
            row = self._build_field_row(fd, fd.name, cond.name if cond else "")
            lay.addWidget(row)
            index += 1

        for sf in frame.subframes:
            pos_text = f"位于「{sf.after_field}」之后" if sf.after_field else "位于内容末尾"
            crc = CHECKSUM_INFO[sf.checksum_algo]["label"].split(" · ")[0]
            _section(
                f"内嵌子帧 · {sf.name} · ID {sf.id_hex} · 帧长 {int(sf.length_bytes)} 字节"
                f" · {crc} · 共 {sf.frame_size} 字节 · {pos_text}"
            )
            for fd in sf.fields:
                key = subframe_value_key(sf.name, fd.name)
                row = self._build_field_row(fd, key)
                lay.addWidget(row)

        lay.addStretch(1)
        self.form_scroll.setWidget(content)
        self.layout_bar.set_frame(frame)
        self.hex_view.setHtml("")
        variable = bool(frame.repeat_groups or frame.conditional_groups or frame.subframes)
        meta = [
            f"{DIRECTION_SHORT.get(frame.direction, frame.direction)} 发送帧",
            f"通道 CH{frame.channel}",
            f"整帧 {frame.frame_size} 字节" + ("（最大）" if variable else ""),
            f"内容 {frame.payload_size} 字节" + ("（最大）" if variable else "")
            + f" · {len(frame.fields)} 字段"
            + (f" · {len(frame.subframes)} 子帧" if frame.subframes else ""),
            f"校验 {CHECKSUM_INFO[frame.checksum_algo]['label']}",
        ]
        self.form_info.setText("  ·  ".join(meta))
        self._refresh_condition_visibility()
        self._update_preview()

    def _raw_from_bit_boxes(self, fd: FieldDef, boxes: list[QCheckBox]) -> int:
        raw_unsigned = 0
        for bit, box in enumerate(boxes):
            if box.isChecked():
                raw_unsigned |= 1 << bit
        width = int(fd.bit_width)
        if DTYPE_INFO[fd.dtype]["kind"] == "int" and raw_unsigned >= (1 << (width - 1)):
            raw_unsigned -= 1 << width
        return raw_unsigned

    def _set_bits_from_physical(self, fd: FieldDef, boxes: list[QCheckBox], value: float) -> None:
        width = int(fd.bit_width)
        raw = int(round(float(value) / float(fd.scale)))
        raw_unsigned = raw & ((1 << width) - 1)
        for bit, box in enumerate(boxes):
            box.blockSignals(True)
            box.setChecked(bool((raw_unsigned >> bit) & 1))
            box.blockSignals(False)

    def _refresh_bit_summary(self, key: str, fd: FieldDef) -> None:
        label = self._bit_summaries.get(key)
        boxes = self._bit_edits.get(key)
        if label is None or boxes is None:
            return
        raw = self._raw_from_bit_boxes(fd, boxes)
        raw_unsigned = raw & ((1 << int(fd.bit_width)) - 1)
        physical = raw * float(fd.scale)
        text = f"原始值 {raw}（0x{raw_unsigned:X}） · 物理值 {format_physical(fd, physical)}"
        meaning = fd.meaning_for(raw) if fd.value_map else ""
        if meaning:
            text += f" · {meaning}"
        label.setText(text)
        label.setToolTip(text)

    def _control_value(self, key: str, fd: FieldDef) -> float:
        if key in self._combo_edits:
            combo = self._combo_edits[key]
            data = combo.currentData()
            if data is not None:
                return float(data)
            spin = self._custom_spins.get(key)
            return float(spin.value()) if spin is not None else 0.0
        if key in self._bit_edits:
            raw = self._raw_from_bit_boxes(fd, self._bit_edits[key])
            return raw * float(fd.scale)
        spin = self._edits.get(key)
        return float(spin.value()) if spin is not None else 0.0

    def _apply_combo_value(self, key: str, fd: FieldDef, value: float) -> None:
        combo = self._combo_edits.get(key)
        custom_spin = self._custom_spins.get(key)
        if combo is None or custom_spin is None:
            return
        match = -1
        for idx in range(combo.count()):
            data = combo.itemData(idx)
            if data is None:
                continue
            if abs(float(data) - float(value)) <= max(1e-12, abs(float(fd.scale)) * 0.25):
                match = idx
                break
        combo.blockSignals(True)
        if match >= 0:
            combo.setCurrentIndex(match)
            custom_spin.setVisible(False)
        else:
            combo.setCurrentIndex(combo.count() - 1)
            custom_spin.blockSignals(True)
            custom_spin.setValue(
                min(max(float(value), custom_spin.minimum()), custom_spin.maximum())
            )
            custom_spin.blockSignals(False)
            custom_spin.setVisible(True)
        combo.blockSignals(False)
        self._refresh_meaning(key, fd)

    def _on_bit_changed(self, key: str, fd: FieldDef) -> None:
        self._refresh_bit_summary(key, fd)
        self._refresh_condition_visibility()
        self._update_preview()

    def _on_spin_changed(self, key: str, fd: FieldDef, _spin: QDoubleSpinBox) -> None:
        self._refresh_meaning(key, fd)
        self._refresh_condition_visibility()
        self._update_preview()

    def _on_combo_changed(self, key: str, fd: FieldDef) -> None:
        combo = self._combo_edits.get(key)
        custom_spin = self._custom_spins.get(key)
        if combo is None or custom_spin is None:
            return
        custom = combo.currentData() is None
        custom_spin.setVisible(custom)
        self._refresh_meaning(key, fd)
        self._refresh_condition_visibility()
        self._update_preview()

    def _refresh_meaning(self, key: str, fd: FieldDef) -> None:
        label = self._meaning_labels.get(key)
        if label is None:
            return
        if fd.value_map:
            physical = self._control_value(key, fd)
            raw = int(round(physical / float(fd.scale)))
            meaning = fd.meaning_for(raw)
            text = f"含义：{meaning}" if meaning else f"含义：（未定义 · 原始值 {raw}）"
            label.setText(text)
            label.setToolTip(text)
        else:
            label.setText("")
            label.setToolTip("")

    def _condition_active(self, cond) -> bool:
        fd = self._fields_by_name.get(cond.controller)
        if fd is None:
            return False
        physical = self._control_value(cond.controller, fd)
        raw = int(round(physical / float(fd.scale)))
        return cond.matches(raw)

    def _refresh_condition_visibility(self) -> None:
        if self._frame is None:
            return
        for cond in self._frame.conditional_groups:
            rows = self._conditional_rows.get(cond.name, [])
            if not rows:
                continue
            active = self._condition_active(cond)
            for row in rows:
                row.setVisible(active)

    def _restore_defaults(self) -> None:
        if self._frame is None:
            return
        for key, boxes in self._bit_edits.items():
            fd = self._fields_by_name.get(key)
            if fd is None:
                continue
            self._set_bits_from_physical(fd, boxes, self._defaults.get(key, 0.0))
            self._refresh_bit_summary(key, fd)
        for key, spin in self._edits.items():
            fd = self._fields_by_name.get(key)
            if fd is None:
                continue
            default = self._defaults.get(key, 0.0)
            if key in self._combo_edits:
                self._apply_combo_value(key, fd, default)
                continue
            spin.blockSignals(True)
            spin.setValue(min(max(default, spin.minimum()), spin.maximum()))
            spin.blockSignals(False)
            self._refresh_meaning(key, fd)
        self._refresh_condition_visibility()
        self._update_preview()

    # ------------------------------------------------------------------ 预览与发送
    def _has_controls(self) -> bool:
        return bool(self._edits or self._bit_edits or self._combo_edits)

    def _current_values(self) -> dict[str, float]:
        values = {name: float(spin.value()) for name, spin in self._edits.items()}
        for key, combo in self._combo_edits.items():
            data = combo.currentData()
            if data is not None:
                values[key] = float(data)
            else:
                spin = self._custom_spins.get(key)
                values[key] = float(spin.value()) if spin is not None else 0.0
        for key, boxes in self._bit_edits.items():
            fd = self._fields_by_name.get(key)
            if fd is None:
                continue
            raw = self._raw_from_bit_boxes(fd, boxes)
            values[key] = raw * float(fd.scale)
        return values

    def _encode_current(self) -> bytes:
        if self._frame is None:
            raise ProtocolError("未选择发送帧")
        return encode_frame(self._frame, self._current_values())

    def _update_preview(self, *_args) -> None:
        if self._frame is None:
            return
        try:
            raw = self._encode_current()
        except ProtocolError as exc:
            self._valid = False
            self.error_label.setText(str(exc))
            self.error_label.setVisible(True)
            self.hex_view.setHtml(
                f'<span style="color:{COLORS["faint"]}; font-family: monospace;">无法组帧：请检查字段值</span>'
            )
            self.meta_len.setText("—")
            self.meta_id.setText("—")
            self.meta_crc.setText("—")
            self._refresh_controls()
            return
        self._valid = True
        self.error_label.setVisible(False)
        self.hex_view.setHtml(colored_hex_html(raw, self._frame))
        self.meta_len.setText(f"总长 {len(raw)} 字节")
        self.meta_id.setText(f"帧 ID {self._frame.id_hex}")
        crc = CHECKSUM_INFO[self._frame.checksum_algo]["label"].split(" · ")[0]
        self.meta_crc.setText(f"校验 {crc}")
        self._refresh_controls()

    def _frame_channel(self) -> int:
        return int(self._frame.channel) if self._frame is not None else 1

    def _frame_connected(self) -> bool:
        return self._frame is not None and self._frame_channel() in self._connected_channels

    def _refresh_controls(self) -> None:
        has_frame = self._frame is not None and self._has_controls()
        frame_connected = self._frame_connected()
        self.btn_send.setEnabled(has_frame and self._valid and frame_connected)
        self.btn_defaults.setEnabled(has_frame)
        self.auto_check.setEnabled(has_frame and self._valid and frame_connected)
        self.auto_interval.setEnabled(has_frame and frame_connected)
        if not (has_frame and self._valid and frame_connected) and self.auto_check.isChecked():
            self.stop_auto_send()
        ch = self._frame_channel()
        if frame_connected:
            self.conn_hint.setText(f"通道 CH{ch} 已连接 · 可下发帧")
            self.conn_hint.setStyleSheet(f"color: {COLORS['green']}; font-size: 11px;")
        elif self._connected_channels:
            self.conn_hint.setText(f"通道 CH{ch} 未连接 · 请先连接该通道")
            self.conn_hint.setStyleSheet(f"color: {COLORS['amber']}; font-size: 11px;")
        else:
            self.conn_hint.setText(f"通道 CH{ch} 未连接 · 请先在顶部连接串口或演示设备")
            self.conn_hint.setStyleSheet(f"color: {COLORS['amber']}; font-size: 11px;")

    def set_connected(self, connected: bool) -> None:
        """兼容单通道调用：True 视为协议全部通道已连接，False 为全部断开。"""
        if connected and self._protocol is not None:
            self._connected_channels = set(range(1, int(self._protocol.channel_count) + 1))
        else:
            self._connected_channels = set()
        if not self._frame_connected():
            self.stop_auto_send()
        self._refresh_controls()

    def set_connected_channels(self, channels: Iterable[int]) -> None:
        self._connected_channels = {int(ch) for ch in channels if int(ch) >= 1}
        if not self._frame_connected():
            self.stop_auto_send()
        self._refresh_controls()

    def _do_send(self, auto: bool = False) -> None:
        if self._frame is None or not self._has_controls():
            return
        if not self._valid:
            if not auto:
                self.notify.emit("当前字段值无法组帧，请先修正", "warning")
            else:
                self.stop_auto_send()
            return
        try:
            raw = self._encode_current()
            result = decode_single_frame(self._protocol, raw)  # type: ignore[arg-type]
        except ProtocolError as exc:
            if not auto:
                self.notify.emit(f"组帧失败：{exc}", "danger")
            else:
                self.stop_auto_send()
            return
        if not self._frame_connected() or self._send_handler is None:
            self.notify.emit(f"通道 CH{self._frame_channel()} 未连接，无法下发帧", "warning")
            self.stop_auto_send()
            return
        ok = self._send_handler(raw, result)
        if not ok:
            self.notify.emit("下发失败：目标通道未连接或写入异常", "danger")
            self.stop_auto_send()
            return
        self._push_sent(result)
        if not auto:
            self.notify.emit(
                f"已下发 {self._frame.name}（CH{self._frame_channel()} · {len(raw)} 字节）",
                "success",
            )

    def _on_auto_toggled(self, checked: bool) -> None:
        if checked and self._frame_connected() and self._valid and self._frame is not None:
            self._auto_timer.start(self.auto_interval.value())
        else:
            self._auto_timer.stop()

    def _on_auto_interval_changed(self, value: int) -> None:
        if self._auto_timer.isActive():
            self._auto_timer.setInterval(value)

    def _on_auto_timeout(self) -> None:
        self._do_send(auto=True)

    def stop_auto_send(self) -> None:
        self._auto_timer.stop()
        if self.auto_check.isChecked():
            self.auto_check.blockSignals(True)
            self.auto_check.setChecked(False)
            self.auto_check.blockSignals(False)

    # ------------------------------------------------------------------ 下发记录
    def _push_sent(self, result: ParseResult) -> None:
        self.sent_table.insertRow(0)
        cells = [
            _time_ms(result.timestamp),
            f"CH{result.channel}",
            result.frame_name,
            str(len(result.raw)),
            result.summary(),
        ]
        for col, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setTextAlignment(
                (Qt.AlignmentFlag.AlignRight if col == 3 else Qt.AlignmentFlag.AlignLeft)
                | Qt.AlignmentFlag.AlignVCenter
            )
            if col == 0:
                item.setForeground(Qt.GlobalColor.gray)
            self.sent_table.setItem(0, col, item)
        while self.sent_table.rowCount() > self.MAX_SENT_ROWS:
            self.sent_table.removeRow(self.sent_table.rowCount() - 1)
        self.sent_empty.setVisible(self.sent_table.rowCount() == 0)

    def _clear_sent(self) -> None:
        self.sent_table.setRowCount(0)
        self.sent_empty.setVisible(True)
