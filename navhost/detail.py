"""解析帧详情组件：分段着色十六进制视图 + 字段解析表 + 重复组/子帧表格。"""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .models import DIRECTION_LABELS, DTYPE_INFO, bit_state_label, format_bit_states
from .protocol import FieldValue, ParseResult, SubFrameResult, format_physical
from .theme import COLORS
from .widgets import (
    colored_hex_html,
    configure_hex_edit,
    make_label,
    segment_legend_html,
)

FIELD_TABLE_HEADERS = ["字段名", "含义", "物理值", "单位", "原始值", "取值含义"]


def _time_ms(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - int(ts)) * 1000)
    return time.strftime("%H:%M:%S", local) + f".{ms:03d}"


def raw_value_text(raw_value: float, dtype: str) -> str:
    info = DTYPE_INFO.get(dtype, {})
    if info.get("kind") in ("int", "uint"):
        return str(int(round(raw_value)))
    return f"{raw_value:.7g}"


def _style_field_table(table: QTableWidget) -> None:
    table.setHorizontalHeaderLabels(FIELD_TABLE_HEADERS)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setDefaultSectionSize(34)
    header = table.horizontalHeader()
    header.setFixedHeight(32)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
    header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
    header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)


class FrameDetailWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._result: ParseResult | None = None
        self._extra_tables: list[QTableWidget] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        self.title_label = make_label("帧详情", "CardTitle")
        head.addWidget(self.title_label)
        head.addStretch(1)
        self.meta_label = make_label("", "Faint")
        head.addWidget(self.meta_label)
        lay.addLayout(head)

        hex_frame = QFrame()
        hex_frame.setObjectName("CardSoft")
        hex_lay = QVBoxLayout(hex_frame)
        hex_lay.setContentsMargins(12, 10, 12, 10)
        hex_lay.setSpacing(6)
        self.hex_view = QTextEdit()
        configure_hex_edit(self.hex_view)
        self.hex_view.setMinimumHeight(86)
        self.hex_view.setMaximumHeight(132)
        hex_lay.addWidget(self.hex_view)
        self.legend_label = QLabel(segment_legend_html())
        self.legend_label.setTextFormat(Qt.TextFormat.RichText)
        hex_lay.addWidget(self.legend_label)
        lay.addWidget(hex_frame)

        self.table = QTableWidget(0, 6)
        _style_field_table(self.table)
        self.table.setColumnWidth(0, 78)
        self.table.setColumnWidth(1, 88)
        self.table.setColumnWidth(2, 100)
        self.table.setColumnWidth(3, 40)
        self.table.setColumnWidth(4, 86)
        self.table.setColumnWidth(5, 132)
        self._max_raw_width = 0
        self.table.viewport().installEventFilter(self)
        lay.addWidget(self.table, 1)

        self.extra_container = QWidget()
        self.extra_layout = QVBoxLayout(self.extra_container)
        self.extra_layout.setContentsMargins(0, 0, 0, 0)
        self.extra_layout.setSpacing(8)
        self.extra_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.extra_container)

        self.empty_label = make_label("选择一条解析帧查看原始字节与字段详情", "Faint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty_label)
        self._show_empty(True)

    def _show_empty(self, empty: bool) -> None:
        self.empty_label.setVisible(empty)
        self.hex_view.setVisible(not empty)
        self.legend_label.setVisible(not empty)
        self.table.setVisible(not empty and self.table.rowCount() > 0)
        self.extra_container.setVisible(not empty and bool(self._extra_tables))

    def _fit_columns(self) -> None:
        raw_width = max(86, min(190, self._max_raw_width + 26))
        self.table.setColumnWidth(4, raw_width)
        other = (
            self.table.columnWidth(0)
            + self.table.columnWidth(1)
            + self.table.columnWidth(3)
            + raw_width
            + self.table.columnWidth(5)
        )
        viewport_width = self.table.viewport().width()
        if viewport_width <= 0:
            viewport_width = 509
        self.table.setColumnWidth(2, max(82, viewport_width - other))

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 重载
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self._fit_columns()
        return super().eventFilter(watched, event)

    def set_empty_hint(self, text: str) -> None:
        """设置无数据时显示的提示文本。"""
        self.empty_label.setText(text)

    def _clear_extra(self) -> None:
        while self.extra_layout.count():
            item = self.extra_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._extra_tables = []

    def clear(self) -> None:
        self._result = None
        self._max_raw_width = 0
        self.title_label.setText("帧详情")
        self.meta_label.setText("")
        self.hex_view.clear()
        self.table.setRowCount(0)
        self._clear_extra()
        self._show_empty(True)

    def _build_rows_data(
        self, field_values: list[FieldValue]
    ) -> list[tuple[list[str], str, str, QColor | None]]:
        rows_data: list[tuple[list[str], str, str, QColor | None]] = []
        for fv in field_values:
            bit_tip = (
                f"位域：偏移 {fv.bit_offset}，位宽 {fv.bit_width} bit"
                if fv.bit_width > 0
                else ""
            )
            if fv.per_bit and fv.bit_width > 0:
                raw_int = int(round(fv.raw_value))
                raw_unsigned = raw_int & ((1 << fv.bit_width) - 1)
                breakdown_parts: list[str] = []
                for bit in range(fv.bit_width):
                    bit_value = (raw_unsigned >> bit) & 1
                    bit_label = bit_state_label(fv.bit_labels, bit, bit_value)
                    if bit_label:
                        breakdown_parts.append(f"bit{bit}={bit_value}（{bit_label}）")
                    else:
                        breakdown_parts.append(f"bit{bit}={bit_value}")
                breakdown = "  ".join(breakdown_parts)
                parent_meaning = fv.meaning or "按 bit 取值"
                rows_data.append(
                    (
                        [
                            fv.name,
                            fv.label or "—",
                            format_physical(fv, fv.value),
                            fv.unit or "—",
                            raw_value_text(fv.raw_value, fv.dtype),
                            parent_meaning,
                        ],
                        f"{bit_tip}\n逐位：{breakdown}".strip(),
                        "",
                        None,
                    )
                )
                for bit in range(fv.bit_width):
                    bit_value = (raw_unsigned >> bit) & 1
                    bit_label = bit_state_label(fv.bit_labels, bit, bit_value) or "—"
                    states_text = format_bit_states(fv.bit_labels.get(str(bit)))
                    bit_tip_detail = (
                        f"bit{bit}（权重 {1 << bit}）：{'1（置位）' if bit_value else '0（清零）'}"
                        + (f"\n含义：{states_text}" if states_text else "")
                    )
                    rows_data.append(
                        (
                            [
                                f"bit{bit}",
                                bit_label,
                                str(bit_value),
                                "—",
                                str(bit_value),
                                "—",
                            ],
                            bit_tip_detail,
                            "bit-row",
                            QColor(COLORS["accent_bright"]) if bit_value else QColor(COLORS["muted"]),
                        )
                    )
            else:
                if fv.meaning:
                    meaning_text = fv.meaning
                elif fv.bit_width > 0:
                    meaning_text = f"位域 {fv.bit_offset}+{fv.bit_width}"
                else:
                    meaning_text = "—"
                rows_data.append(
                    (
                        [
                            fv.name,
                            fv.label or "—",
                            format_physical(fv, fv.value),
                            fv.unit or "—",
                            raw_value_text(fv.raw_value, fv.dtype),
                            meaning_text,
                        ],
                        bit_tip,
                        "",
                        None,
                    )
                )
        return rows_data

    def _populate_field_table(
        self,
        table: QTableWidget,
        rows_data: list[tuple[list[str], str, str, QColor | None]],
    ) -> None:
        table.setRowCount(len(rows_data))
        for row, (texts, tip, row_kind, value_color) in enumerate(rows_data):
            values = [QTableWidgetItem(text) for text in texts]
            for col, item in enumerate(values):
                if col in (2, 4):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                else:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                    )
                if col == 2 and row_kind != "bit-row":
                    item.setForeground(Qt.GlobalColor.white)
                if col in (2, 4) and value_color is not None:
                    item.setForeground(value_color)
                full_tip = f"{tip}\n{texts[col]}".strip() if tip else texts[col]
                item.setToolTip(full_tip)
                table.setItem(row, col, item)

    def _add_repeat_table(self, group_name: str, iterations: dict[int, list[FieldValue]]) -> None:
        if not iterations:
            return
        frame = self._result.frame if self._result is not None else None
        ordered_names: list[str] = []
        labels: dict[str, str] = {}
        units: dict[str, str] = {}
        count_hint = 0
        if frame is not None:
            group = next((g for g in frame.repeat_groups if g.name == group_name), None)
            if group is not None:
                for name in group.field_names:
                    fd = next((f for f in frame.fields if f.name == name), None)
                    if fd is not None:
                        ordered_names.append(fd.name)
                        labels[fd.name] = fd.label or fd.name
                        units[fd.name] = fd.unit
        if not ordered_names:
            for rep in sorted(iterations):
                for fv in iterations[rep]:
                    if fv.name not in ordered_names:
                        ordered_names.append(fv.name)
                        labels.setdefault(fv.name, fv.label or fv.name)
                        units.setdefault(fv.name, fv.unit)
        for rep_fvs in iterations.values():
            for fv in rep_fvs:
                count_hint = max(count_hint, int(fv.repeat_count or 0))
        rows = sorted(iterations)
        total = count_hint or len(rows)
        title = make_label(f"重复组 · {group_name} · 共 {total} 次", "FieldLabel")
        title.setToolTip(f"重复组 {group_name}：按循环次数展开显示每次循环的各字段物理值")
        self.extra_layout.addWidget(title)

        headers = ["次数"]
        for name in ordered_names:
            unit_suffix = f"（{units[name]}）" if units.get(name) else ""
            headers.append(f"{labels.get(name, name)}{unit_suffix}")
        table = QTableWidget(len(rows), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setDefaultSectionSize(30)
        header = table.horizontalHeader()
        header.setFixedHeight(30)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(0, 54)
        table.setWordWrap(False)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        for row, rep in enumerate(rows):
            index_item = QTableWidgetItem(str(rep + 1))
            index_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            index_item.setToolTip(f"{group_name} 第 {rep + 1} 次循环")
            table.setItem(row, 0, index_item)
            by_name = {fv.name: fv for fv in iterations[rep]}
            for col, name in enumerate(ordered_names, start=1):
                fv = by_name.get(name)
                if fv is None:
                    item = QTableWidgetItem("—")
                    item.setToolTip("该次循环无此字段值")
                    table.setItem(row, col, item)
                    continue
                text = format_physical(fv, fv.value)
                if fv.unit:
                    text = f"{text} {fv.unit}"
                item = QTableWidgetItem(text)
                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                tip_parts = [
                    f"{fv.label or fv.name}（{fv.name}）· 第 {rep + 1}/{total} 次",
                    f"物理值：{format_physical(fv, fv.value)}{(' ' + fv.unit) if fv.unit else ''}",
                    f"原始值：{raw_value_text(fv.raw_value, fv.dtype)}",
                ]
                if fv.meaning:
                    tip_parts.append(f"取值含义：{fv.meaning}")
                if fv.per_bit and fv.bit_width > 0:
                    raw_int = int(round(fv.raw_value))
                    raw_unsigned = raw_int & ((1 << fv.bit_width) - 1)
                    bits = []
                    for bit in range(fv.bit_width):
                        bv = (raw_unsigned >> bit) & 1
                        bl = bit_state_label(fv.bit_labels, bit, bv)
                        bits.append(f"bit{bit}={bv}" + (f"（{bl}）" if bl else ""))
                    tip_parts.append("逐位：" + "  ".join(bits))
                item.setToolTip("\n".join(tip_parts))
                table.setItem(row, col, item)
        table.setFixedHeight(min(190, 34 + len(rows) * 30))
        table.setMinimumHeight(34 + min(len(rows), 3) * 30)
        table.setAccessibleName(f"重复组 {group_name} 表格")
        self.extra_layout.addWidget(table)
        self._extra_tables.append(table)

    def _add_subframe_table(
        self,
        sf_name: str,
        info: SubFrameResult | None,
        fvs: list[FieldValue],
    ) -> None:
        parts = [f"内嵌子帧 · {sf_name}"]
        id_bytes = None
        if self._result is not None and self._result.frame is not None:
            sf_def = next(
                (s for s in self._result.frame.subframes if s.name == sf_name), None
            )
            if sf_def is not None:
                id_bytes = int(sf_def.id_bytes)
        if info is not None:
            if id_bytes is None:
                id_bytes = max(1, (int(info.frame_id).bit_length() + 7) // 8)
            if id_bytes > 0:
                parts.append(f"ID 0x{int(info.frame_id):0{id_bytes * 2}X}")
            parts.append(f"{len(info.raw)} 字节")
            parts.append("校验通过" if info.checksum_ok else "校验失败")
            if info.after_field:
                parts.append(f"位于「{info.after_field}」之后")
        title = make_label("  ·  ".join(parts), "FieldLabel")
        title.setToolTip("  ·  ".join(parts))
        self.extra_layout.addWidget(title)
        if info is not None:
            raw_hex = " ".join(f"{b:02X}" for b in info.raw)
            raw_label = make_label(f"子帧原始字节：{raw_hex}", "Faint")
            raw_label.setWordWrap(True)
            raw_label.setToolTip(raw_hex)
            self.extra_layout.addWidget(raw_label)

        table = QTableWidget(0, 6)
        _style_field_table(table)
        table.setColumnWidth(0, 78)
        table.setColumnWidth(1, 88)
        table.setColumnWidth(2, 100)
        table.setColumnWidth(3, 40)
        table.setColumnWidth(4, 86)
        table.setColumnWidth(5, 132)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        rows_data = self._build_rows_data(fvs)
        self._populate_field_table(table, rows_data)
        table.setFixedHeight(min(200, 34 + max(1, len(rows_data)) * 34))
        table.setAccessibleName(f"子帧 {sf_name} 字段表格")
        self.extra_layout.addWidget(table)
        self._extra_tables.append(table)

    def set_result(self, result: ParseResult) -> None:
        self._result = result
        self._show_empty(False)
        self.title_label.setText(result.frame_name)
        direction = DIRECTION_LABELS.get(result.direction, result.direction)
        parts = [
            direction,
            f"CH{result.channel}",
            f"ID 0x{result.frame_id:0{max(2, (result.frame_id.bit_length() + 7) // 8) * 2}X}",
            f"{len(result.raw)} 字节",
            _time_ms(result.timestamp),
            "校验通过" if result.checksum_ok else "校验失败",
        ]
        if result.subframes:
            parts.append(f"{len(result.subframes)} 内嵌子帧")
        meta_text = "  ·  ".join(parts)
        self.meta_label.setText(meta_text)
        self.meta_label.setToolTip(meta_text)
        self.hex_view.setHtml(colored_hex_html(result.raw, result.frame))
        self.legend_label.setText(segment_legend_html())

        normal_fvs = [
            fv for fv in result.field_values if not fv.repeat_group and not fv.subframe
        ]
        rows_data = self._build_rows_data(normal_fvs)

        self.table.setRowCount(len(rows_data))
        fm = self.table.fontMetrics()
        self._max_raw_width = max(
            (fm.horizontalAdvance(texts[4]) for texts, *_rest in rows_data), default=0
        )
        # 原始值列按本帧实际文本加宽，避免 int64/uint64 长数值被截断；其余文本过长时可悬停看完整提示
        self._fit_columns()
        self._populate_field_table(self.table, rows_data)
        self.table.setVisible(bool(rows_data))

        self._clear_extra()
        repeat_groups: dict[str, dict[int, list[FieldValue]]] = {}
        repeat_order: list[str] = []
        for fv in result.field_values:
            if not fv.repeat_group:
                continue
            if fv.repeat_group not in repeat_groups:
                repeat_groups[fv.repeat_group] = {}
                repeat_order.append(fv.repeat_group)
            repeat_groups[fv.repeat_group].setdefault(int(fv.repeat_index), []).append(fv)
        for group_name in repeat_order:
            self._add_repeat_table(group_name, repeat_groups[group_name])

        sf_info_map = {info.name: info for info in result.subframes}
        sf_order: list[str] = []
        for info in result.subframes:
            if info.name not in sf_order:
                sf_order.append(info.name)
        for fv in result.field_values:
            if fv.subframe and fv.subframe not in sf_order:
                sf_order.append(fv.subframe)
        for sf_name in sf_order:
            sf_fvs = [fv for fv in result.field_values if fv.subframe == sf_name]
            if sf_fvs or sf_name in sf_info_map:
                self._add_subframe_table(sf_name, sf_info_map.get(sf_name), sf_fvs)

        self.extra_container.setVisible(bool(self._extra_tables))
        if self._extra_tables and rows_data:
            # 存在重复组/子帧表格时，主字段表按实际行数收缩，避免大段空白把下方表格挤出视野
            self.table.setMaximumHeight(min(360, 44 + len(rows_data) * 34))
        else:
            self.table.setMaximumHeight(16777215)
