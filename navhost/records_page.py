"""数据记录页：浏览全部解析记录、查看详情并导出 CSV。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .detail import FrameDetailWidget
from .models import DIRECTION_SHORT, ProtocolDef
from .protocol import ParseResult
from .theme import COLORS
from .widgets import (
    card_header,
    make_card,
    make_label,
    page_header,
)

MAX_RECORDS = 5000


def _time_ms(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - int(ts)) * 1000)
    return time.strftime("%H:%M:%S", local) + f".{ms:03d}"


class RecordsPage(QWidget):
    exportRequested = Signal()
    clearRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._records: list[tuple[int, ParseResult]] = []
        self._visible: list[ParseResult] = []
        self._seq_total = 0
        self._filter_name: str | None = None
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        btn_export = QPushButton("导出解析 CSV")
        btn_export.setObjectName("Primary")
        btn_export.setToolTip("将全部解析记录按字段展开导出为 CSV 文件（UTF-8）")
        btn_export.clicked.connect(self.exportRequested.emit)
        btn_clear = QPushButton("清空记录")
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
                "数据记录",
                "保存接收与发送的解析结果，按帧与字段展开导出 CSV，便于事后复盘与精度评估。",
                tools,
            )
        )

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        list_card = make_card()
        list_lay = QVBoxLayout(list_card)
        list_lay.setContentsMargins(18, 14, 18, 14)
        list_lay.setSpacing(10)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(10)
        filter_row.addWidget(make_label("解析记录", "CardTitle"))
        filter_row.addStretch(1)
        self.count_label = make_label("共 0 条记录", "Faint")
        filter_row.addWidget(self.count_label)
        filter_row.addWidget(make_label("帧筛选", "Faint"))
        self.filter_combo = QComboBox()
        self.filter_combo.setMinimumWidth(140)
        self.filter_combo.addItem("全部帧", None)
        self.filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.filter_combo)
        list_lay.addLayout(filter_row)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["序号", "时间", "通道", "方向", "帧名称", "校验", "字节", "摘要"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(32)
        header = self.table.horizontalHeader()
        header.setFixedHeight(32)
        for col, width in ((0, 44), (1, 100), (2, 48), (3, 42), (4, 104), (5, 54), (6, 44)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        list_lay.addWidget(self.table, 1)
        self.empty_hint = make_label("暂无解析记录，连接设备后自动保存；可点击右上角导出 CSV", "Faint")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        list_lay.addWidget(self.empty_hint)
        splitter.addWidget(list_card)

        detail_card = make_card()
        detail_lay = QVBoxLayout(detail_card)
        detail_lay.setContentsMargins(18, 14, 18, 14)
        detail_lay.setSpacing(8)
        detail_lay.addWidget(card_header("记录详情", "点击左侧任意一条记录查看原始字节与字段"))
        self.detail = FrameDetailWidget()
        detail_lay.addWidget(self.detail, 1)
        splitter.addWidget(detail_card)
        splitter.setStretchFactor(0, 11)
        splitter.setStretchFactor(1, 9)
        splitter.setSizes([720, 560])
        root.addWidget(splitter, 1)
        self._update_count()

    # ------------------------------------------------------------------ 协议与筛选
    def set_protocol(self, protocol: ProtocolDef) -> None:
        names: list[str] = []
        for frame in list(protocol.rx_frames) + list(protocol.tx_frames):
            if frame.name not in names:
                names.append(frame.name)
        self.filter_combo.blockSignals(True)
        self.filter_combo.clear()
        self.filter_combo.addItem("全部帧", None)
        for name in names:
            self.filter_combo.addItem(name, name)
        self.filter_combo.setCurrentIndex(0)
        self.filter_combo.blockSignals(False)
        self._filter_name = None
        self.clear()

    def _on_filter_changed(self, *_args) -> None:
        self._filter_name = self.filter_combo.currentData()
        self._rebuild()

    def _matches(self, result: ParseResult) -> bool:
        return not self._filter_name or result.frame_name == self._filter_name

    def _fill_row(self, row: int, seq: int, result: ParseResult) -> None:
        muted = QBrush(QColor(COLORS["faint"]))
        soft = QBrush(QColor(COLORS["text_soft"]))
        dir_color = COLORS["accent"] if result.direction == "recv" else COLORS["amber"]
        cells = [
            str(seq),
            _time_ms(result.timestamp),
            f"CH{result.channel}",
            DIRECTION_SHORT.get(result.direction, result.direction),
            result.frame_name,
            "通过" if result.checksum_ok else "失败",
            str(len(result.raw)),
            result.summary(),
        ]
        colors = [
            muted,
            muted,
            QBrush(QColor(COLORS["muted"])),
            QBrush(QColor(dir_color)),
            soft,
            QBrush(QColor(COLORS["green"] if result.checksum_ok else COLORS["red"])),
            muted,
            soft,
        ]
        for col, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setForeground(colors[col])
            if col in (0, 6):
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, col, item)

    def _rebuild(self) -> None:
        self.table.setRowCount(0)
        self._visible = [r for _, r in self._records if self._matches(r)]
        self.table.setRowCount(len(self._visible))
        for row, (seq, result) in enumerate(
            (item for item in self._records if self._matches(item[1]))
        ):
            self._fill_row(row, seq, result)
        self._update_count()

    def _update_count(self) -> None:
        total = len(self._records)
        shown = len(self._visible)
        if self._filter_name:
            self.count_label.setText(f"显示 {shown} / 共 {total} 条记录")
        else:
            self.count_label.setText(f"共 {total} 条记录 · 最多保留 {MAX_RECORDS} 条")
        self.empty_hint.setVisible(self.table.rowCount() == 0)

    # ------------------------------------------------------------------ 记录追加
    def add_record(self, result: ParseResult) -> None:
        self._seq_total += 1
        entry = (self._seq_total, result)
        self._records.append(entry)
        if len(self._records) > MAX_RECORDS:
            old = self._records.pop(0)
            if self._matches(old[1]) and self.table.rowCount() > 0:
                self.table.removeRow(0)
                if self._visible:
                    self._visible.pop(0)
        if self._matches(result):
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._fill_row(row, entry[0], result)
            self._visible.append(result)
        self._update_count()

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if 0 <= row < len(self._visible):
            self.detail.set_result(self._visible[row])

    def clear(self) -> None:
        self._records.clear()
        self._visible = []
        self._seq_total = 0
        self.table.setRowCount(0)
        self.detail.clear()
        self._update_count()
