"""字段辅助编辑对话框：可视化位域设置与取值含义表格。

把原先需要手输的「0:2」「0=待机, 1=定位」改为图形化填写：
- BitfieldDialog：点击位格选择起始位，设置位宽/有无符号，并逐行填写每个原始值的含义；
- ValueMapDialog：以「原始值 → 含义」表格管理取值映射。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .models import DTYPE_INFO, ProtocolError, normalize_bit_states
from .theme import COLORS
from .widgets import SegmentedControl


def raw_limits(dtype: str, bit_width: int = 0) -> tuple[int, int]:
    """返回字段原始值可表示范围 (最小值, 最大值)。"""
    info = DTYPE_INFO.get(dtype, DTYPE_INFO["uint8"])
    kind = info["kind"]
    if kind == "float":
        return -(2**63), 2**63 - 1
    width = int(bit_width) if bit_width > 0 else int(info["size"]) * 8
    if kind == "int":
        return -(1 << (width - 1)), (1 << (width - 1)) - 1
    return 0, (1 << width) - 1


def dtype_for_bits(signed: bool, width: int) -> str:
    """按位宽与符号选择最接近的整数数据类型。"""
    prefix = "int" if signed else "uint"
    if width <= 8:
        return f"{prefix}8"
    if width <= 16:
        return f"{prefix}16"
    if width <= 32:
        return f"{prefix}32"
    return f"{prefix}64"


def format_raw_value(value: int, base: int) -> str:
    """按界面选择的数值形式格式化原始值（十进制或十六进制）。"""
    number = int(value)
    if int(base) == 16:
        if number < 0:
            return f"-0x{abs(number):X}"
        return f"0x{number:X}"
    return str(number)


def _fit_dialog_height(widget: QWidget) -> None:
    """表格行数/提示文字变化后，让可见的父对话框按布局建议高度重新适配，避免重叠。"""
    window = widget.window()
    if not isinstance(window, QDialog) or not window.isVisible():
        return
    layout = window.layout()
    if layout is None:
        return
    layout.activate()
    need = max(layout.sizeHint().height(), window.minimumHeight())
    if need > 0 and window.height() != need:
        window.resize(window.width(), need)


class ValueMeaningsEditor(QWidget):
    """「原始值 → 含义」表格编辑器，支持逐行填写、一键补齐及十进制/十六进制切换。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lo, self._hi = 0, 255
        self._width = 8
        self._base = 10
        self._range_note = "可表示 0 ~ 255"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.range_label = QLabel("")
        self.range_label.setObjectName("CardHint")
        top.addWidget(self.range_label)
        top.addStretch(1)
        self.add_btn = QPushButton("+ 添加取值")
        self.add_btn.setObjectName("Small")
        self.add_btn.clicked.connect(lambda *_: self.add_row())
        top.addWidget(self.add_btn)
        self.fill_btn = QPushButton("补齐全部取值")
        self.fill_btn.setObjectName("Small")
        self.fill_btn.clicked.connect(self._fill_all)
        top.addWidget(self.fill_btn)
        layout.addLayout(top)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["原始值", "含义", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setFixedHeight(28)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setColumnWidth(0, 112)
        self.table.setColumnWidth(2, 36)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.table)
        self._sync_table_height()

        self.hint = QLabel("")
        self.hint.setObjectName("Faint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        self.set_range(0, 255)
        self._refresh_texts()

    # ------------------------------------------------------------ 进制与范围
    def base(self) -> int:
        return self._base

    def _parse_raw(self, text: str, base: int | None = None) -> int:
        raw = text.strip()
        if not raw:
            raise ValueError("empty")
        selected = self._base if base is None else int(base)
        if selected != 16:
            return int(raw, 10)
        sign = 1
        body = raw
        if body[0] in "+-":
            sign = -1 if body[0] == "-" else 1
            body = body[1:].strip()
        if body.lower().startswith("0x"):
            body = body[2:]
        if not body:
            raise ValueError("empty hex")
        value = int(body, 16) * sign
        # 有符号字段允许直接填二进制补码（如 int8 的 0xFD 等价于 -3）
        if self._lo < 0 and sign > 0 and value > self._hi and value <= (1 << self._width) - 1:
            value -= 1 << self._width
        return value

    def _format_raw(self, value: int) -> str:
        return format_raw_value(value, self._base)

    def _format_tooltip(self) -> str:
        lo_text = self._format_raw(self._lo)
        hi_text = self._format_raw(self._hi)
        if self._base == 16:
            return f"可填十六进制整数（可带 0x，如 0A、0xFF），范围 {lo_text} ~ {hi_text}"
        return f"可填十进制整数，范围 {lo_text} ~ {hi_text}"

    def _refresh_texts(self) -> None:
        self.table.horizontalHeaderItem(0).setText("原始值 (HEX)" if self._base == 16 else "原始值")
        self.table.setColumnWidth(0, 184 if self._base == 16 else 112)
        if self._base == 16:
            self.hint.setText(
                "每一行填写一个十六进制原始值（可带 0x，如 0x0A）及其含义，例如 0x0 → 待机、0x1 → 定位；含义留空的行不会保存。"
            )
        else:
            self.hint.setText("每一行填写一个原始取值及其含义，例如 0 → 待机、1 → 定位；含义留空的行不会保存。")
        self._refresh_range_text()
        tooltip = self._format_tooltip()
        for row in range(self.table.rowCount()):
            raw_widget = self.table.cellWidget(row, 0)
            if isinstance(raw_widget, QLineEdit):
                raw_widget.setPlaceholderText("如 0x0A" if self._base == 16 else "原始值")
                raw_widget.setToolTip(tooltip)

    def _refresh_range_text(self) -> None:
        lo_text = self._format_raw(self._lo)
        hi_text = self._format_raw(self._hi)
        if self._hi - self._lo <= 15:
            self.range_label.setText(f"可表示 {lo_text} ~ {hi_text}，共 {self._hi - self._lo + 1} 个取值")
            self.fill_btn.setText(f"补齐 {lo_text} ~ {hi_text}")
            self.fill_btn.setEnabled(True)
            self.fill_btn.setVisible(True)
        else:
            self.range_label.setText(f"可表示 {lo_text} ~ {hi_text}，可只填写需要翻译的取值")
            self.fill_btn.setVisible(False)
            self.fill_btn.setEnabled(False)

    def set_base(self, base: int) -> None:
        new_base = 16 if int(base) == 16 else 10
        if new_base == self._base:
            self._refresh_texts()
            return
        old_base = self._base
        for row in range(self.table.rowCount()):
            raw_widget = self.table.cellWidget(row, 0)
            meaning_widget = self.table.cellWidget(row, 1)
            if not isinstance(raw_widget, QLineEdit):
                continue
            text = raw_widget.text().strip()
            if text:
                try:
                    value = self._parse_raw(text, old_base)
                except ValueError:
                    value = None
                if value is not None:
                    raw_widget.setText(format_raw_value(value, new_base))
            if isinstance(meaning_widget, QLineEdit):
                current = raw_widget.text().strip()
                meaning_widget.setPlaceholderText(
                    f"{current} 时的含义" if current else "含义，如 待机"
                )
        self._base = new_base
        self._refresh_texts()
        _fit_dialog_height(self)

    def set_range(self, lo: int, hi: int) -> None:
        self._lo, self._hi = int(lo), int(hi)
        span = self._hi - self._lo + 1
        self._width = max(1, (span - 1).bit_length()) if span > 1 else 1
        self._refresh_range_text()

    def row_count(self) -> int:
        return self.table.rowCount()

    def _sync_table_height(self) -> None:
        rows = max(2, self.table.rowCount())
        self.table.setFixedHeight(min(210, 28 + rows * 32 + 4))
        layout = self.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        self.updateGeometry()
        _fit_dialog_height(self)

    def set_values(self, mapping: dict[str, str] | None) -> None:
        self.table.setRowCount(0)
        self._sync_table_height()
        if not mapping:
            return

        def _key(item: tuple[str, str]) -> tuple[int, int | str]:
            try:
                return (0, int(item[0]))
            except (TypeError, ValueError):
                return (1, str(item[0]))

        for raw, meaning in sorted(mapping.items(), key=_key):
            try:
                value: object = int(str(raw), 0)
            except ValueError:
                value = raw
            self.add_row(value, meaning)

    def add_row(self, raw: object | None = None, meaning: str = "") -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 32)
        if raw is None:
            value = self._next_free_value()
            display_text = self._format_raw(value)
        else:
            try:
                value = int(str(raw), 0)
                display_text = self._format_raw(value)
            except ValueError:
                display_text = str(raw)
        raw_edit = QLineEdit(display_text)
        raw_edit.setPlaceholderText("如 0x0A" if self._base == 16 else "原始值")
        raw_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        raw_edit.setToolTip(self._format_tooltip())
        meaning_edit = QLineEdit(meaning)
        text = raw_edit.text().strip()
        meaning_edit.setPlaceholderText(f"{text} 时的含义" if text else "含义，如 待机")
        raw_edit.textChanged.connect(
            lambda text, edit=meaning_edit: edit.setPlaceholderText(f"{text.strip()} 时的含义" if text.strip() else "含义，如 待机")
        )
        delete = QPushButton("×")
        delete.setObjectName("Ghost")
        delete.setFixedSize(22, 24)
        delete.setToolTip("删除该取值")
        delete.clicked.connect(lambda *_, edit=raw_edit: self._remove_row_by_widget(edit))
        wrap = QWidget()
        wrap_lay = QHBoxLayout(wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)
        wrap_lay.addStretch(1)
        wrap_lay.addWidget(delete)
        wrap_lay.addStretch(1)
        self.table.setCellWidget(row, 0, raw_edit)
        self.table.setCellWidget(row, 1, meaning_edit)
        self.table.setCellWidget(row, 2, wrap)
        self._sync_table_height()
        self.table.scrollToBottom()

    def _remove_row_by_widget(self, widget: QWidget) -> None:
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 0) is widget:
                self.table.removeRow(row)
                self._sync_table_height()
                return

    def _existing_values(self) -> list[int]:
        values: list[int] = []
        for row in range(self.table.rowCount()):
            edit = self.table.cellWidget(row, 0)
            if not isinstance(edit, QLineEdit):
                continue
            text = edit.text().strip()
            if not text:
                continue
            try:
                values.append(self._parse_raw(text))
            except ValueError:
                continue
        return values

    def _next_free_value(self) -> int:
        existing = set(self._existing_values())
        start = 0 if self._lo <= 0 <= self._hi else self._lo
        for candidate in range(start, self._hi + 1):
            if candidate not in existing:
                return candidate
            if candidate - start > 256:
                break
        last = max(existing) if existing else start
        return min(max(last + 1, self._lo), self._hi)

    def _fill_all(self) -> None:
        existing = set(self._existing_values())
        for value in range(self._lo, self._hi + 1):
            if value not in existing:
                self.add_row(value, "")

    # ------------------------------------------------------------ 读取校验结果
    def values(self) -> dict[str, str]:
        result: dict[str, str] = {}
        seen: set[int] = set()
        base_name = "十六进制" if self._base == 16 else "十进制"
        for row in range(self.table.rowCount()):
            raw_widget = self.table.cellWidget(row, 0)
            meaning_widget = self.table.cellWidget(row, 1)
            if not isinstance(raw_widget, QLineEdit) or not isinstance(meaning_widget, QLineEdit):
                continue
            raw_text = raw_widget.text().strip()
            meaning = meaning_widget.text().strip()
            if not raw_text and not meaning:
                continue
            if not raw_text:
                raise ProtocolError(f"第 {row + 1} 行缺少原始值")
            try:
                value = self._parse_raw(raw_text)
            except ValueError as exc:
                raise ProtocolError(
                    f"第 {row + 1} 行的原始值不是{base_name}整数：{raw_text!r}"
                ) from exc
            if not (self._lo <= value <= self._hi):
                raise ProtocolError(
                    f"原始值 {raw_text} 超出可表示范围 {self._format_raw(self._lo)} ~ {self._format_raw(self._hi)}"
                )
            if not meaning:
                continue
            if value in seen:
                raise ProtocolError(f"原始值 {raw_text} 的取值含义重复")
            seen.add(value)
            result[str(value)] = meaning
        return result


class PerBitLabelsEditor(QWidget):
    """按 bit 取值模式下，逐位填写取 0 与取 1 时的含义。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._zero_edits: list[QLineEdit] = []
        self._one_edits: list[QLineEdit] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        hint = QLabel(
            "开启按 bit 取值后，可在发送页逐个勾选每个 bit 的值（1/0）。"
            "下表为每个 bit 分别填写取 0 和取 1 时的含义（可选），解析时按当前值显示对应含义。"
        )
        hint.setObjectName("CardHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["位", "取 0 时的含义（可选）", "取 1 时的含义（可选）"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setFixedHeight(28)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setColumnWidth(0, 58)
        layout.addWidget(self.table)

    def set_bit_count(
        self,
        count: int,
        labels: dict[str, dict[str, str]] | dict[str, str] | None = None,
    ) -> None:
        count = max(1, int(count))
        source = labels if labels is not None else self.labels()
        normalized: dict[str, dict[str, str]] = {}
        for key, value in (source or {}).items():
            try:
                states = normalize_bit_states(value)
            except ProtocolError:
                states = {}
            if states:
                normalized[str(key)] = states
        self.table.setRowCount(0)
        self._zero_edits = []
        self._one_edits = []
        for bit in range(count):
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setRowHeight(row, 30)
            bit_item = QTableWidgetItem(f"bit{bit}")
            bit_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            bit_item.setToolTip(f"第 {bit} 位，原始值权重 {1 << bit}")
            self.table.setItem(row, 0, bit_item)
            states = normalized.get(str(bit), {})
            zero_edit = QLineEdit(states.get("0", ""))
            zero_edit.setPlaceholderText("如 未使能 / 无效")
            one_edit = QLineEdit(states.get("1", ""))
            one_edit.setPlaceholderText("如 使能 / 定位有效")
            self.table.setCellWidget(row, 1, zero_edit)
            self.table.setCellWidget(row, 2, one_edit)
            self._zero_edits.append(zero_edit)
            self._one_edits.append(one_edit)
        rows = max(2, min(count, 6))
        self.table.setFixedHeight(28 + rows * 30 + 4)

    def labels(self) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for bit, (zero_edit, one_edit) in enumerate(zip(self._zero_edits, self._one_edits)):
            zero_text = zero_edit.text().strip()
            one_text = one_edit.text().strip()
            states: dict[str, str] = {}
            if zero_text:
                states["0"] = zero_text
            if one_text:
                states["1"] = one_text
            if states:
                result[str(bit)] = states
        return result


class _BitGridWidget(QWidget):
    """可点击的位格图：每行一个字节，从右向左为 bit0→bit7。"""

    bitClicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._offset = 0
        self._width = 1
        self._total_bits = 16
        self._cell_rects: list[tuple[QRectF, int]] = []
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("点击小格即可把该位设为起始位；每行 8 位，右侧为低位")

    def set_range(self, offset: int, width: int) -> None:
        self._offset = max(0, int(offset))
        self._width = max(1, int(width))
        needed = self._offset + self._width
        rows = max(2, (needed + 7) // 8)
        self._total_bits = min(64, rows * 8)
        self.setFixedHeight(8 + rows * 30 + 4)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(480, self.height())

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        left = 54.0
        gap = 4.0
        top = 4.0
        rows = self._total_bits // 8
        cell_h = 24.0
        usable = max(80.0, self.width() - left - 8.0)
        cell_w = max(22.0, (usable - gap * 7) / 8)
        self._cell_rects = []
        font = painter.font()
        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        for row in range(rows):
            y = top + row * (cell_h + 6)
            painter.setPen(QColor(COLORS["muted"]))
            painter.drawText(
                QRectF(0, y, left - 8, cell_h),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"字节 {row}",
            )
            for col in range(8):
                bit = row * 8 + (7 - col)
                x = left + col * (cell_w + gap)
                rect = QRectF(x, y, cell_w, cell_h)
                self._cell_rects.append((rect, bit))
                selected = self._offset <= bit < self._offset + self._width
                painter.setPen(
                    QPen(QColor(COLORS["accent"] if selected else COLORS["border"]), 1.2)
                )
                painter.setBrush(
                    QColor(45, 212, 191, 58) if selected else QColor("#0C1A2D")
                )
                painter.drawRoundedRect(rect, 5, 5)
                painter.setPen(
                    QColor(COLORS["accent_bright"] if selected else COLORS["muted"])
                )
                font.setBold(selected)
                painter.setFont(font)
                painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), str(bit))
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for rect, bit in self._cell_rects:
                if rect.contains(pos):
                    self.bitClicked.emit(bit)
                    return
        super().mousePressEvent(event)


class BitfieldDialog(QDialog):
    """可视化位域设置对话框。"""

    def __init__(
        self,
        field_name: str,
        label: str,
        bit_offset: int,
        bit_width: int,
        dtype: str,
        value_map: dict[str, str] | None,
        parent: QWidget | None = None,
        per_bit: bool = False,
        bit_labels: dict[str, dict[str, str]] | dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._was_bitfield = bit_width > 0
        self._initial_per_bit = bool(per_bit) and bit_width > 0
        self._initial_map = dict(value_map or {})
        self._initial_bit_labels: dict[str, dict[str, str]] = {}
        for key, value in (bit_labels or {}).items():
            try:
                states = normalize_bit_states(value)
            except ProtocolError:
                states = {}
            if states:
                self._initial_bit_labels[str(key)] = states
        self._cleared = False
        self._per_bit_result = self._initial_per_bit
        self._bit_labels_result = (
            {str(key): dict(value) for key, value in self._initial_bit_labels.items()}
            if self._initial_per_bit
            else {}
        )
        self._map_result: dict[str, str] = {}
        self._dtype_result = dtype
        self.setWindowTitle(f"位域设置 · {field_name or '字段'}")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        title = QLabel(f"为字段「{label or field_name}」设置位域与每个取值的含义")
        title.setObjectName("CardTitle")
        layout.addWidget(title)
        intro = QLabel(
            "先选起始位与位宽（点击下方小格也可直接选起始位）。默认按组合值填写每个原始值的含义；"
            "开启“按 bit 取值”后，可在发送页逐位赋值 0/1、解析时逐位显示，"
            "并可分别设置每个 bit 取 0 与取 1 时的含义。"
            "同一个字节内可再添加其他位域字段，它们从 bit0 开始依次摆放且不能重叠。"
        )
        intro.setObjectName("Faint")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(QLabel("起始位"))
        self.offset_spin = QSpinBox()
        self.offset_spin.setRange(0, 63)
        self.offset_spin.setValue(max(0, min(63, int(bit_offset))))
        self.offset_spin.setToolTip("该字段从位域组的第几个 bit 开始（从 0 计）")
        self.offset_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.offset_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.offset_spin.setFixedWidth(72)
        controls.addWidget(self.offset_spin)
        controls.addSpacing(4)
        controls.addWidget(QLabel("位宽"))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 64)
        self.width_spin.setValue(max(1, min(64, int(bit_width) if bit_width > 0 else 1)))
        self.width_spin.setToolTip("该字段占用几个 bit")
        self.width_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.width_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.width_spin.setFixedWidth(72)
        controls.addWidget(self.width_spin)
        for width in (1, 2, 4, 8):
            btn = QPushButton(f"{width}位")
            btn.setObjectName("Small")
            btn.setToolTip(f"快速设为 {width} 位宽")
            btn.clicked.connect(lambda checked=False, w=width: self._apply_width(w))
            controls.addWidget(btn)
        controls.addStretch(1)
        layout.addLayout(controls)

        sign_row = QHBoxLayout()
        sign_row.setSpacing(8)
        sign_row.addWidget(QLabel("数值符号"))
        self.sign_combo = QComboBox()
        self.sign_combo.addItem("无符号整数（不含负数）", False)
        self.sign_combo.addItem("有符号整数（二进制补码）", True)
        info = DTYPE_INFO.get(dtype, DTYPE_INFO["uint8"])
        signed = info["kind"] == "int"
        self.sign_combo.setCurrentIndex(1 if signed else 0)
        self.sign_combo.setToolTip("有符号时最高位作为符号位，原始值可为负数")
        sign_row.addWidget(self.sign_combo)
        self.range_hint = QLabel("")
        self.range_hint.setObjectName("AccentText")
        sign_row.addWidget(self.range_hint)
        sign_row.addStretch(1)
        layout.addLayout(sign_row)

        per_bit_row = QHBoxLayout()
        per_bit_row.setSpacing(8)
        self.per_bit_check = QCheckBox("按 bit 取值")
        self.per_bit_check.setToolTip(
            "默认关闭：整个位域按组合原始值（如 0~15）赋值和显示含义。\n"
            "开启后：发送页对 bit0~bitN-1 逐个勾选赋值 0/1（勾选=1，未勾选=0）；\n"
            "解析时按 bit 逐位显示每个 bit 的值，并可按 0/1 分别显示不同含义。"
        )
        per_bit_row.addWidget(self.per_bit_check)
        per_bit_hint = QLabel("开启后逐位赋值 0/1，并可分别设置 0/1 含义")
        per_bit_hint.setObjectName("Faint")
        per_bit_row.addWidget(per_bit_hint)
        per_bit_row.addStretch(1)
        layout.addLayout(per_bit_row)

        self.bit_grid = _BitGridWidget()
        self.bit_grid.bitClicked.connect(self._on_bit_clicked)
        layout.addWidget(self.bit_grid)

        self._base = 10
        meanings_head = QHBoxLayout()
        meanings_head.setContentsMargins(0, 0, 0, 0)
        meanings_head.setSpacing(8)
        self.meanings_title = QLabel("取值含义（每个 bit 组合/数值代表什么）")
        self.meanings_title.setObjectName("SectionLabel")
        meanings_head.addWidget(self.meanings_title)
        meanings_head.addStretch(1)
        self.base_label = QLabel("数值形式")
        self.base_label.setObjectName("CardHint")
        self.base_segments = SegmentedControl(["十进制", "十六进制"])
        self.base_segments.setToolTip("切换原始值的显示与输入进制；保存时仍按原始整数值保存，不影响解析结果")
        self.base_segments.changed.connect(self._on_base_changed)
        meanings_head.addWidget(self.base_label)
        meanings_head.addWidget(self.base_segments)
        layout.addLayout(meanings_head)
        self.meanings = ValueMeaningsEditor()
        layout.addWidget(self.meanings)
        self.per_bit_editor = PerBitLabelsEditor()
        layout.addWidget(self.per_bit_editor)

        bottom = QHBoxLayout()
        self.clear_btn = QPushButton("清除位域（改为普通字段）")
        self.clear_btn.setObjectName("Ghost")
        self.clear_btn.clicked.connect(self._on_clear)
        self.clear_btn.setVisible(self._was_bitfield)
        bottom.addWidget(self.clear_btn)
        bottom.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        self.ok_btn = QPushButton("确定")
        self.ok_btn.setObjectName("Primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self.accept)
        bottom.addWidget(self.ok_btn)
        layout.addLayout(bottom)

        self._syncing = False
        self.offset_spin.valueChanged.connect(self._on_offset_spin)
        self.width_spin.valueChanged.connect(self._on_width_spin)
        self.sign_combo.currentIndexChanged.connect(self._on_sign_changed)
        self.per_bit_check.toggled.connect(self._on_per_bit_toggled)

        self.meanings.set_values(value_map or {})
        self._refresh_visuals()
        if self.meanings.row_count() == 0 and self._effective_width() == 1:
            self.meanings.add_row(0, "")
            self.meanings.add_row(1, "")
        self.per_bit_check.setChecked(self._initial_per_bit)
        self._on_per_bit_toggled(self.per_bit_check.isChecked(), initial=True)
        # 位域对话框内容较多，初始化完成后按布局建议高度撑开，避免表格与提示文字重叠
        self.layout().activate()
        need_height = self.layout().sizeHint().height()
        if need_height > 0:
            self.setMinimumHeight(need_height)
        self.ok_btn.setFocus()

    # ------------------------------------------------------------ 数值辅助
    def _effective_width(self) -> int:
        return max(1, int(self.width_spin.value()))

    def _effective_offset(self) -> int:
        return max(0, int(self.offset_spin.value()))

    def _is_signed(self) -> bool:
        return bool(self.sign_combo.currentData())

    def _limits(self) -> tuple[int, int]:
        width = self._effective_width()
        if self._is_signed():
            return -(1 << (width - 1)), (1 << (width - 1)) - 1
        return 0, (1 << width) - 1

    def _refresh_visuals(self) -> None:
        offset, width = self._effective_offset(), self._effective_width()
        self.bit_grid.set_range(offset, width)
        lo, hi = self._limits()
        end = offset + width - 1
        lo_text = format_raw_value(lo, self._base)
        hi_text = format_raw_value(hi, self._base)
        self.range_hint.setText(
            f"占 bit{offset}~bit{end}（{width} 位） · 原始值范围 {lo_text} ~ {hi_text}"
        )
        self.meanings.set_range(lo, hi)
        if hasattr(self, "per_bit_editor") and self.per_bit_check.isChecked():
            self.per_bit_editor.set_bit_count(width)

    def _on_base_changed(self, index: int) -> None:
        self._base = 16 if int(index) == 1 else 10
        self.meanings.set_base(self._base)
        self._refresh_visuals()

    def _on_per_bit_toggled(self, checked: bool, initial: bool = False) -> None:
        self.meanings.setVisible(not checked)
        self.base_label.setVisible(not checked)
        self.base_segments.setVisible(not checked)
        self.per_bit_editor.setVisible(checked)
        if checked:
            self.meanings_title.setText("各位含义（分别设置每个 bit 取 0 / 取 1 时的含义，可选）")
            self.per_bit_editor.set_bit_count(
                self._effective_width(),
                self._initial_bit_labels if initial else None,
            )
        else:
            self.meanings_title.setText("取值含义（每个 bit 组合/数值代表什么）")

    # ------------------------------------------------------------ 交互事件
    def _apply_width(self, width: int) -> None:
        self.width_spin.setValue(max(1, min(64 - self._effective_offset(), width)))

    def _on_bit_clicked(self, bit: int) -> None:
        width = self._effective_width()
        width = min(width, 64 - bit)
        self._syncing = True
        self.offset_spin.setValue(bit)
        self.width_spin.setValue(max(1, width))
        self._syncing = False
        self._refresh_visuals()

    def _on_offset_spin(self, value: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        max_width = max(1, 64 - value)
        if self.width_spin.value() > max_width:
            self.width_spin.setValue(max_width)
        self._syncing = False
        self._refresh_visuals()

    def _on_width_spin(self, value: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        max_offset = max(0, 64 - value)
        if self.offset_spin.value() > max_offset:
            self.offset_spin.setValue(max_offset)
        self._syncing = False
        self._refresh_visuals()
        if value == 1 and self.meanings.row_count() == 0:
            self.meanings.add_row(0, "")
            self.meanings.add_row(1, "")

    def _on_sign_changed(self, *_args) -> None:
        self._refresh_visuals()

    def _on_clear(self) -> None:
        self._cleared = True
        self.accept()

    def accept(self) -> None:  # noqa: D401 - Qt 重载
        if self._cleared:
            self._per_bit_result = False
            self._bit_labels_result = {}
            if self._initial_per_bit:
                self._map_result = dict(self._initial_map)
            else:
                try:
                    self._map_result = self.meanings.values()
                except ProtocolError as exc:
                    QMessageBox.warning(self, "取值含义有误", str(exc))
                    return
        elif self.per_bit_check.isChecked():
            self._per_bit_result = True
            self._bit_labels_result = self.per_bit_editor.labels()
            self._map_result = {}
        else:
            self._per_bit_result = False
            self._bit_labels_result = {}
            try:
                self._map_result = self.meanings.values()
            except ProtocolError as exc:
                QMessageBox.warning(self, "取值含义有误", str(exc))
                return
        width = self._effective_width() if not self._cleared else max(1, int(self.width_spin.value()))
        self._dtype_result = dtype_for_bits(self._is_signed(), width)
        super().accept()

    # ------------------------------------------------------------ 结果读取
    @property
    def cleared(self) -> bool:
        return self._cleared

    def bit_offset(self) -> int:
        return 0 if self._cleared else self._effective_offset()

    def bit_width(self) -> int:
        return 0 if self._cleared else self._effective_width()

    def dtype_key(self) -> str:
        return self._dtype_result

    def value_map(self) -> dict[str, str]:
        return dict(self._map_result)

    def per_bit(self) -> bool:
        return self._per_bit_result

    def bit_labels(self) -> dict[str, dict[str, str]]:
        return {str(key): dict(value) for key, value in self._bit_labels_result.items()}


class ValueMapDialog(QDialog):
    """原始值到含义映射的表格编辑对话框。"""

    def __init__(
        self,
        field_name: str,
        label: str,
        dtype: str,
        bit_width: int,
        value_map: dict[str, str] | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bit_width = int(bit_width)
        self._dtype = dtype
        self._base = 10
        self._map_result: dict[str, str] = {}
        self._lo, self._hi = raw_limits(dtype, self._bit_width)
        self.setWindowTitle(f"取值含义 · {field_name or '字段'}")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        title = QLabel(f"为字段「{label or field_name}」设置每个取值的含义")
        title.setObjectName("CardTitle")
        layout.addWidget(title)

        self.intro_label = QLabel("")
        self.intro_label.setObjectName("Faint")
        self.intro_label.setWordWrap(True)
        self._update_intro()
        layout.addWidget(self.intro_label)

        base_row = QHBoxLayout()
        base_row.setContentsMargins(0, 0, 0, 0)
        base_row.setSpacing(8)
        base_label = QLabel("数值形式")
        base_label.setObjectName("CardHint")
        base_row.addWidget(base_label)
        self.base_segments = SegmentedControl(["十进制", "十六进制"])
        self.base_segments.setToolTip("切换原始值的显示与输入进制；保存时仍按原始整数值保存，不影响解析结果")
        self.base_segments.changed.connect(self._on_base_changed)
        base_row.addWidget(self.base_segments)
        base_row.addStretch(1)
        layout.addLayout(base_row)

        self.meanings = ValueMeaningsEditor()
        layout.addWidget(self.meanings)
        self.meanings.set_range(self._lo, self._hi)
        self.meanings.set_values(value_map or {})
        if self.meanings.row_count() == 0 and self._bit_width == 1:
            self.meanings.add_row(0, "")
            self.meanings.add_row(1, "")

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        ok = QPushButton("确定")
        ok.setObjectName("Primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        bottom.addWidget(ok)
        layout.addLayout(bottom)

    def _update_intro(self) -> None:
        lo_text = format_raw_value(self._lo, self._base)
        hi_text = format_raw_value(self._hi, self._base)
        if self._bit_width > 0:
            desc = f"位域字段 · 位宽 {self._bit_width} 位 · 原始值范围 {lo_text} ~ {hi_text}"
        else:
            info = DTYPE_INFO.get(self._dtype, DTYPE_INFO["uint8"])
            desc = f"{info['label']} · 原始值范围 {lo_text} ~ {hi_text}"
        example = "0x0A → 定向" if self._base == 16 else "0 → 待机、1 → 定位"
        self.intro_label.setText(
            desc + f"；逐行填写「原始值 → 含义」（例如 {example}），解析和发送时会显示对应含义。"
        )

    def _on_base_changed(self, index: int) -> None:
        self._base = 16 if int(index) == 1 else 10
        self.meanings.set_base(self._base)
        self._update_intro()
        _fit_dialog_height(self)

    def accept(self) -> None:  # noqa: D401 - Qt 重载
        try:
            self._map_result = self.meanings.values()
        except ProtocolError as exc:
            QMessageBox.warning(self, "取值含义有误", str(exc))
            return
        super().accept()

    def value_map(self) -> dict[str, str]:
        return dict(self._map_result)
