"""帧解析页：解析记录列表、选中帧的字节/字段详情，以及通信与解析日志。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .detail import FrameDetailWidget
from .models import DIRECTION_SHORT, ProtocolDef
from .protocol import FrameError, ParseResult
from .theme import COLORS
from .widgets import (
    configure_hex_edit,
    make_card,
    make_label,
    page_header,
    status_stylesheet,
)

MAX_ROWS = 5000


def _time_ms(ts: float) -> str:
    local = time.localtime(ts)
    ms = int((ts - int(ts)) * 1000)
    return time.strftime("%H:%M:%S", local) + f".{ms:03d}"


class FramesPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[tuple[str, object]] = []
        self._row_entries: list[tuple[str, object]] = []
        self._active_filter: str | None = None
        self._paused = False
        # 实时字段值：按帧类型保存最新一帧，选中帧类型后自动刷新详情
        self._latest_any: ParseResult | None = None
        self._latest_by_key: dict[tuple[str, str], ParseResult] = {}
        self._live_key: tuple[str, str] | None = None
        self._live_mode = True
        self._build_ui()
        self._refresh_detail_state()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        self.pill_ok = make_label("成功 0", "Pill")
        self.pill_bad = make_label("错误 0")

        self.pill_bad.setStyleSheet(status_stylesheet("warning"))
        self.pill_drop = make_label("丢弃 0 字节")
        self.pill_drop.setStyleSheet(status_stylesheet("info"))

        self.btn_pause = QPushButton("暂停滚动")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setToolTip("暂停列表自动滚动；解析与记录仍在后台进行")
        self.btn_pause.toggled.connect(self._on_pause_toggled)
        btn_clear = QPushButton("清空显示")
        btn_clear.clicked.connect(self.clear)

        tools = QWidget()
        tools_lay = QHBoxLayout(tools)
        tools_lay.setContentsMargins(0, 0, 0, 0)
        tools_lay.setSpacing(8)
        for widget in (self.pill_ok, self.pill_bad, self.pill_drop):
            tools_lay.addWidget(widget)
        tools_lay.addSpacing(4)
        tools_lay.addWidget(self.btn_pause)
        tools_lay.addWidget(btn_clear)
        root.addWidget(
            page_header(
                "帧解析",
                "按协议定义从串口字节流中同步帧头、校验帧长与校验和，并解析字段物理量。",
                tools,
            )
        )

        # ---------------- 中部：帧列表 + 详情 ----------------
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        list_card = make_card()
        list_lay = QVBoxLayout(list_card)
        list_lay.setContentsMargins(18, 14, 18, 14)
        list_lay.setSpacing(10)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(10)
        filter_row.addWidget(make_label("解析帧列表", "CardTitle"))
        filter_row.addStretch(1)
        filter_row.addWidget(make_label("帧筛选", "Faint"))
        self.filter_combo = QComboBox()
        self.filter_combo.setMinimumWidth(128)
        self.filter_combo.addItem("全部帧", None)
        self.filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.filter_combo)
        self.only_error_check = QCheckBox("仅看错误")
        self.only_error_check.toggled.connect(self._on_filter_changed)
        filter_row.addWidget(self.only_error_check)
        list_lay.addLayout(filter_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["时间", "方向/通道", "帧名称", "字节", "校验", "摘要"])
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
        for col, width in ((0, 92), (1, 82), (2, 96), (3, 40), (4, 48)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        list_lay.addWidget(self.table, 1)

        self.list_hint = make_label("等待接收帧数据…", "Faint")
        self.list_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        list_lay.addWidget(self.list_hint)

        splitter.addWidget(list_card)

        detail_card = make_card()
        detail_lay = QVBoxLayout(detail_card)
        detail_lay.setContentsMargins(18, 14, 18, 14)
        detail_lay.setSpacing(8)
        detail_head = QHBoxLayout()
        detail_head.setContentsMargins(0, 0, 0, 0)
        detail_head.setSpacing(8)
        detail_head.addWidget(make_label("帧详情", "CardTitle"))
        self.detail_state_label = make_label("实时更新中", "AccentText")
        detail_head.addWidget(self.detail_state_label)
        detail_head.addStretch(1)
        detail_head.addWidget(make_label("实时帧", "Faint"))
        self.live_combo = QComboBox()
        self.live_combo.setMinimumWidth(168)
        self.live_combo.addItem("最新帧（自动）", None)
        self.live_combo.setToolTip(
            "选择要实时监视的帧类型：右侧会自动显示该类型最新一帧的全部字段值；\n"
            "点击左侧任意记录可查看历史帧，点击「回到实时」继续实时刷新。"
        )
        self.live_combo.currentIndexChanged.connect(self._on_live_target_changed)
        detail_head.addWidget(self.live_combo)
        self.btn_resume_live = QPushButton("回到实时")
        self.btn_resume_live.setObjectName("Small")
        self.btn_resume_live.setToolTip("退出历史记录查看，继续实时显示所选帧类型的最新字段值")
        self.btn_resume_live.clicked.connect(self._resume_live)
        self.btn_resume_live.setVisible(False)
        detail_head.addWidget(self.btn_resume_live)
        detail_lay.addLayout(detail_head)
        self.detail = FrameDetailWidget()
        self.detail.set_empty_hint("等待实时帧数据…")
        detail_lay.addWidget(self.detail, 1)
        splitter.addWidget(detail_card)
        splitter.setStretchFactor(0, 11)
        splitter.setStretchFactor(1, 9)
        splitter.setSizes([720, 560])
        root.addWidget(splitter, 1)

        # ---------------- 底部：通信日志 ----------------
        log_card = make_card()
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(18, 12, 18, 12)
        log_lay.setSpacing(6)
        log_head = QHBoxLayout()
        log_head.setContentsMargins(0, 0, 0, 0)
        log_head.addWidget(make_label("通信与解析日志", "CardTitle"))
        log_head.addStretch(1)
        log_head.addWidget(make_label("帧同步失败、校验错误、越界与丢弃字节均会记录在此", "Faint"))
        log_lay.addLayout(log_head)
        self.log_view = QTextEdit()
        configure_hex_edit(self.log_view)
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(74)
        self.log_view.setMaximumHeight(118)
        self.log_view.document().setMaximumBlockCount(400)
        log_lay.addWidget(self.log_view)
        log_card.setMaximumHeight(190)
        root.addWidget(log_card, 0)

    # ------------------------------------------------------------------ 协议与筛选
    def set_protocol(self, protocol: ProtocolDef) -> None:
        names: list[str] = []
        live_options: list[tuple[str, tuple[str, str]]] = []
        seen_live: set[tuple[str, str]] = set()
        for frame in list(protocol.rx_frames) + list(protocol.tx_frames):
            if frame.name not in names:
                names.append(frame.name)
            key = (frame.direction, frame.name)
            if key not in seen_live:
                seen_live.add(key)
                direction = DIRECTION_SHORT.get(frame.direction, frame.direction)
                live_options.append((f"{frame.name} · {direction}", key))
        self.filter_combo.blockSignals(True)
        self.filter_combo.clear()
        self.filter_combo.addItem("全部帧", None)
        for name in names:
            self.filter_combo.addItem(name, name)
        self.filter_combo.setCurrentIndex(0)
        self.filter_combo.blockSignals(False)
        self.live_combo.blockSignals(True)
        self.live_combo.clear()
        self.live_combo.addItem("最新帧（自动）", None)
        for label, key in live_options:
            self.live_combo.addItem(label, key)
        self.live_combo.setCurrentIndex(0)
        self.live_combo.blockSignals(False)
        self._live_key = None
        self._live_mode = True
        self.clear()
        self.log(f"已加载协议「{protocol.name}」，接收帧 {len(protocol.rx_frames)} 个", "info")

    def _on_filter_changed(self, *_args) -> None:
        self._active_filter = self.filter_combo.currentData()
        self._rebuild_table()

    def _entry_matches(self, entry: tuple[str, object]) -> bool:
        if self.only_error_check.isChecked():
            return entry[0] == "error"
        filter_name = self._active_filter
        if not filter_name:
            return True
        return entry[0] == "frame" and isinstance(entry[1], ParseResult) and entry[1].frame_name == filter_name

    def _rebuild_table(self) -> None:
        self.table.setRowCount(0)
        self._row_entries = [e for e in self._entries if self._entry_matches(e)]
        self.table.setRowCount(len(self._row_entries))
        for row, entry in enumerate(self._row_entries):
            self._fill_row(row, entry)
        self._update_list_hint()

    def _update_list_hint(self) -> None:
        if self.table.rowCount() == 0:
            if self._entries:
                self.list_hint.setText("当前筛选条件下没有记录")
            else:
                self.list_hint.setText("等待接收帧数据…")
            self.list_hint.setVisible(True)
        else:
            self.list_hint.setVisible(False)

    def _fill_row(self, row: int, entry: tuple[str, object]) -> None:
        kind, payload = entry
        muted = QBrush(QColor(COLORS["faint"]))
        soft = QBrush(QColor(COLORS["text_soft"]))
        if kind == "frame":
            assert isinstance(payload, ParseResult)
            cells = [
                _time_ms(payload.timestamp),
                f"{DIRECTION_SHORT.get(payload.direction, payload.direction)}·CH{payload.channel}",
                payload.frame_name,
                str(len(payload.raw)),
                "通过" if payload.checksum_ok else "失败",
                payload.summary(),
            ]
            colors = [muted, QBrush(QColor(COLORS["accent"] if payload.direction == "recv" else COLORS["amber"])), soft, muted, QBrush(QColor(COLORS["green"])), soft]
        else:
            assert isinstance(payload, FrameError)
            cells = [
                _time_ms(payload.timestamp),
                "—",
                payload.frame_name or "解析错误",
                "—",
                "失败",
                payload.message,
            ]
            colors = [muted, muted, QBrush(QColor(COLORS["red"])), muted, QBrush(QColor(COLORS["red"])), QBrush(QColor(COLORS["red"]))]
        for col, text in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setForeground(colors[col])
            if col == 3:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, col, item)

    def _scroll_to_bottom(self) -> None:
        if not self._paused:
            self.table.scrollToBottom()

    # ------------------------------------------------------------------ 记录追加
    def add_frame(self, result: ParseResult) -> None:
        entry = ("frame", result)
        self._entries.append(entry)
        trimmed = False
        while len(self._entries) > MAX_ROWS:
            self._entries.pop(0)
            trimmed = True
        if self._entry_matches(entry):
            if trimmed:
                self._rebuild_table()
            else:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._fill_row(row, entry)
                self._row_entries.append(entry)
            self._scroll_to_bottom()
        self._update_list_hint()
        self._update_live_value(result)
        raw_preview = result.raw[:20].hex(" ").upper()
        if len(result.raw) > 20:
            raw_preview += " …"
        self.log(
            f"CH{result.channel} {DIRECTION_SHORT.get(result.direction, 'RX')} {result.frame_name} · {len(result.raw)}B · {raw_preview}",
            "rx" if result.direction == "recv" else "tx",
            timestamp=result.timestamp,
        )

    def add_error(self, error: FrameError) -> None:
        entry = ("error", error)
        self._entries.append(entry)
        trimmed = False
        while len(self._entries) > MAX_ROWS:
            self._entries.pop(0)
            trimmed = True
        if self._entry_matches(entry):
            if trimmed:
                self._rebuild_table()
            else:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._fill_row(row, entry)
                self._row_entries.append(entry)
            self._scroll_to_bottom()
        self._update_list_hint()
        self.log(f"CH{error.channel} 错误 {error.message} · 帧头数据 {error.raw_hex}", "danger", timestamp=error.timestamp)

    # ------------------------------------------------------------------ 实时字段值
    def _update_live_value(self, result: ParseResult) -> None:
        self._latest_any = result
        self._latest_by_key[(result.direction, result.frame_name)] = result
        if not self._live_mode:
            return
        if self._live_key is not None and (result.direction, result.frame_name) != self._live_key:
            return
        self.detail.set_result(result)

    def _live_target_result(self) -> ParseResult | None:
        if self._live_key is None:
            return self._latest_any
        return self._latest_by_key.get(self._live_key)

    def _live_target_name(self) -> str:
        if self._live_key is None:
            return "最新帧"
        return self.live_combo.currentText()

    def _show_latest_live(self) -> None:
        target = self._live_target_result()
        if target is not None:
            self.detail.set_result(target)
            return
        self.detail.clear()
        if self._live_key is None:
            self.detail.set_empty_hint("等待实时帧数据…")
        else:
            self.detail.set_empty_hint(f"等待「{self._live_target_name()}」实时数据…")

    def _refresh_detail_state(self) -> None:
        if self._live_mode:
            self.detail_state_label.setText(f"实时更新中 · {self._live_target_name()}")
            color = COLORS["accent"]
            self.btn_resume_live.setVisible(False)
        else:
            self.detail_state_label.setText("已查看历史记录 · 实时已暂停")
            color = COLORS["amber"]
            self.btn_resume_live.setVisible(True)
        self.detail_state_label.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 600;")

    def _on_live_target_changed(self, *_args) -> None:
        self._live_key = self.live_combo.currentData()
        self._live_mode = True
        self.table.clearSelection()
        self._refresh_detail_state()
        self._show_latest_live()

    def _resume_live(self) -> None:
        self._live_mode = True
        self.table.clearSelection()
        self._refresh_detail_state()
        self._show_latest_live()

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        if not (0 <= row < len(self._row_entries)):
            return
        self._live_mode = False
        self._refresh_detail_state()
        kind, payload = self._row_entries[row]
        if kind == "frame" and isinstance(payload, ParseResult):
            self.detail.set_result(payload)
        else:
            self.detail.clear()
            self.detail.set_empty_hint("该记录为解析错误，无字段值可显示")

    # ------------------------------------------------------------------ 日志与状态
    def log(self, message: str, kind: str = "info", timestamp: float | None = None) -> None:
        ts = time.time() if timestamp is None else timestamp
        color = {
            "danger": COLORS["red"],
            "warning": COLORS["amber"],
            "success": COLORS["green"],
            "rx": COLORS["accent"],
            "tx": COLORS["amber"],
            "info": COLORS["muted"],
        }.get(kind, COLORS["muted"])
        text = (
            f'<span style="color:{COLORS["faint"]};">{_time_ms(ts)}</span>&nbsp;&nbsp;'
            f'<span style="color:{color};">{message}</span>'
        )
        self.log_view.append(text)

    def update_stats(self, ok: int, bad: int, discarded: int) -> None:
        self.pill_ok.setText(f"成功 {ok}")
        self.pill_bad.setText(f"错误 {bad}")
        self.pill_drop.setText(f"丢弃 {discarded} 字节")
        if bad > 0:
            self.pill_bad.setStyleSheet(status_stylesheet("danger"))
        else:
            self.pill_bad.setStyleSheet(status_stylesheet("warning"))

    def _on_pause_toggled(self, checked: bool) -> None:
        self._paused = checked
        self.btn_pause.setText("继续滚动" if checked else "暂停滚动")
        if not checked:
            self.table.scrollToBottom()

    def clear(self) -> None:
        self._entries.clear()
        self._row_entries = []
        self._latest_any = None
        self._latest_by_key.clear()
        self._live_mode = True
        self.table.setRowCount(0)
        self.detail.clear()
        if self._live_key is None:
            self.detail.set_empty_hint("等待实时帧数据…")
        else:
            self.detail.set_empty_hint(f"等待「{self._live_target_name()}」实时数据…")
        self._refresh_detail_state()
        self.log_view.clear()
        self.update_stats(0, 0, 0)
        self._update_list_hint()
