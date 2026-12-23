"""可复用界面组件：卡片、指标卡、帧结构条、十六进制高亮、分段切换与线性图标。"""
from __future__ import annotations

import html
from typing import Any, Iterable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .models import (
    FRAME_PART_LABELS,
    FRAME_PART_ORDER,
    FrameDef,
    parse_hex_bytes,
    repeat_value_key,
    subframe_value_key,
)
from .protocol import frame_layout_segments
from .theme import COLORS, FONT_FAMILY, MONO_FAMILY, qcolor

SEGMENT_COLORS: dict[str, str] = {
    "header": COLORS["blue"],
    "length": COLORS["purple"],
    "id": COLORS["amber"],
    "payload": COLORS["accent"],
    "checksum": COLORS["pink"],
    "tail": "#94A3B8",
}

SEGMENT_SHORT = {
    "header": "帧头",
    "length": "帧长",
    "id": "帧 ID",
    "payload": "帧内容",
    "checksum": "校验",
    "tail": "帧尾",
}


def make_card(parent: QWidget | None = None) -> QFrame:
    card = QFrame(parent)
    card.setObjectName("Card")
    return card


def make_label(text: str, object_name: str = "", parent: QWidget | None = None) -> QLabel:
    label = QLabel(text, parent)
    if object_name:
        label.setObjectName(object_name)
    return label


def make_divider() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


def card_header(title: str, subtitle: str = "", right_widget: QWidget | None = None) -> QWidget:
    """卡片顶部标题行：左标题+副标题，右侧可选操作控件。"""
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)
    text_col = QVBoxLayout()
    text_col.setContentsMargins(0, 0, 0, 0)
    text_col.setSpacing(2)
    text_col.addWidget(make_label(title, "CardTitle"))
    if subtitle:
        text_col.addWidget(make_label(subtitle, "CardHint"))
    row.addLayout(text_col)
    row.addStretch(1)
    if right_widget is not None:
        row.addWidget(right_widget)
    return wrap


class StatCard(QFrame):
    def __init__(self, title: str, accent: str = "accent", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumHeight(106)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 13, 16, 12)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._title = QLabel(title)
        self._title.setObjectName("Muted")
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background-color: {COLORS.get(accent, accent)}; border-radius: 4px;")
        top.addWidget(self._title)
        top.addStretch(1)
        top.addWidget(dot)
        lay.addLayout(top)

        value_row = QHBoxLayout()
        value_row.setContentsMargins(0, 0, 0, 0)
        value_row.setSpacing(6)
        self._value = QLabel("—")
        self._value.setObjectName("BigValue")
        self._unit = QLabel("")
        self._unit.setObjectName("MetricUnit")
        self._unit.setAlignment(Qt.AlignmentFlag.AlignBottom)
        value_row.addWidget(self._value)
        value_row.addWidget(self._unit, 0, Qt.AlignmentFlag.AlignBottom)
        value_row.addStretch(1)
        lay.addLayout(value_row)

        self._caption = QLabel("等待数据")
        self._caption.setObjectName("Faint")
        lay.addWidget(self._caption)

    def set_value(self, value: str, unit: str = "", caption: str = "") -> None:
        self._value.setText(value)
        self._unit.setText(unit)
        if caption:
            self._caption.setText(caption)


class FrameLayoutBar(QWidget):
    """按字节数比例绘制的彩色帧结构条。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[tuple[str, str, int]] = []
        self._frame: FrameDef | None = None
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_frame(self, frame: FrameDef | None) -> None:
        self._frame = frame
        self._segments = frame_layout_segments(frame) if frame is not None else []
        if frame is not None:
            detail = "\n".join(f"{label}：{size} 字节" for _, label, size in self._segments)
            self.setToolTip(f"{frame.name} · 整帧 {frame.frame_size} 字节\n{detail}")
        else:
            self.setToolTip("")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 2, 0, -2)
        if not self._segments:
            pen = QPen(qcolor("border_light"), 1, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(rect), 10, 10)
            painter.setPen(qcolor("faint"))
            painter.setFont(QFont(FONT_FAMILY, 9))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "尚无可预览的帧结构")
            return

        gap = 6
        count = len(self._segments)
        available = max(60.0, rect.width() - gap * (count - 1))
        total_bytes = sum(size for _, _, size in self._segments) or 1
        min_w = min(56.0, available / count)
        widths = [max(min_w, available * size / total_bytes) for _, _, size in self._segments]
        scale = available / sum(widths)
        widths = [w * scale for w in widths]

        x = float(rect.left())
        top = float(rect.top())
        height = float(rect.height())
        for (key, _label, size), width in zip(self._segments, widths):
            color = QColor(SEGMENT_COLORS.get(key, COLORS["accent"]))
            fill = QColor(color)
            fill.setAlpha(36)
            stroke = QColor(color)
            stroke.setAlpha(190)
            box = QRectF(x, top, max(1.0, width - 0.5), height)
            painter.setPen(QPen(stroke, 1.2))
            painter.setBrush(QBrush(fill))
            painter.drawRoundedRect(box, 9, 9)

            inner_w = width - 6
            show_label = inner_w >= 34
            font = QFont(FONT_FAMILY)
            font.setPixelSize(10 if show_label else 9)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(qcolor("text_soft"))
            full = SEGMENT_SHORT.get(key, key)
            label = full if inner_w >= 52 else full.replace(" ", "")
            text_rect = QRectF(x + 3, top + 9, width - 6, 20)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, label)

            font2 = QFont(MONO_FAMILY)
            font2.setPixelSize(11)
            font2.setBold(True)
            painter.setFont(font2)
            painter.setPen(QColor(color).lighter(115))
            painter.drawText(
                QRectF(x + 3, top + 30, width - 6, 20),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                f"{size} B",
            )
            x += width + gap


def _byte_segment_keys(frame: FrameDef, payload_size: int | None = None) -> list[str]:
    sizes = {
        "header": frame.header_size,
        "length": int(frame.length_bytes),
        "id": int(frame.id_bytes),
        "payload": max(0, int(payload_size)) if payload_size is not None else frame.payload_size,
        "checksum": frame.checksum_bytes,
        "tail": frame.tail_size,
    }
    keys: list[str] = []
    for part in frame.effective_section_order():
        keys.extend([part] * sizes[part])
    return keys


def colored_hex_html(raw: bytes, frame: FrameDef | None = None) -> str:
    """按帧结构分段着色的 HTML 十六进制视图。"""
    keys = (
        _byte_segment_keys(frame, max(0, len(raw) - frame.overhead_size))
        if frame is not None
        else []
    )
    if frame is None or len(keys) != len(raw):
        keys = ["payload"] * len(raw)
    parts: list[str] = []
    current_key: str | None = None
    line_len = 0
    for index, byte in enumerate(raw):
        if line_len >= 16:
            if current_key is not None:
                parts.append("</span>")
                current_key = None
            parts.append("<br>")
            line_len = 0
        key = keys[index]
        if key != current_key:
            if current_key is not None:
                parts.append("</span>")
            color = SEGMENT_COLORS.get(key, COLORS["text_soft"])
            parts.append(f'<span style="color:{color};">')
            current_key = key
        parts.append(f"{byte:02X}")
        line_len += 1
        if line_len < 16 and index != len(raw) - 1:
            parts.append(" ")
    if current_key is not None:
        parts.append("</span>")
    body = "".join(parts)
    return (
        '<div style="font-family:\'Cascadia Mono\',\'Consolas\',monospace; font-size:12px; '
        f'color:{COLORS["text_soft"]}; line-height:170%;">' + (body or "—") + "</div>"
    )


def segment_legend_html() -> str:
    items = [
        ("帧头", "header"),
        ("帧长", "length"),
        ("帧 ID", "id"),
        ("帧内容", "payload"),
        ("校验", "checksum"),
        ("帧尾", "tail"),
    ]
    styles = []
    for label, key in items:
        color = SEGMENT_COLORS[key]
        styles.append(
            f'<span style="color:{color};">&#9632;</span> '
            f'<span style="color:{COLORS["muted"]};">{label}</span>'
        )
    return "&nbsp;&nbsp;&nbsp;".join(styles)


def page_header(title: str, subtitle: str, right_widget: QWidget | None = None) -> QWidget:
    """页面顶部：大标题 + 说明 + 右侧操作区。"""
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(12)
    text_col = QVBoxLayout()
    text_col.setContentsMargins(0, 0, 0, 0)
    text_col.setSpacing(3)
    text_col.addWidget(make_label(title, "PageTitle"))
    text_col.addWidget(make_label(subtitle, "PageSubtitle"))
    row.addLayout(text_col)
    row.addStretch(1)
    if right_widget is not None:
        row.addWidget(right_widget, 0, Qt.AlignmentFlag.AlignVCenter)
    return wrap


def configure_hex_edit(edit: QTextEdit) -> None:
    edit.setObjectName("Mono")
    edit.setReadOnly(True)
    edit.setFrameShape(QFrame.Shape.NoFrame)
    edit.setMinimumHeight(64)
    edit.document().setDocumentMargin(2)


class PartChipGroup(QWidget):
    """帧结构片段多选控件：按帧布局顺序勾选参与长度或校验计算的片段。"""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._buttons: dict[str, QPushButton] = {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        for key in FRAME_PART_ORDER:
            btn = QPushButton(FRAME_PART_LABELS[key])
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(26)
            btn.clicked.connect(lambda _checked=False: self.changed.emit())
            lay.addWidget(btn)
            self._buttons[key] = btn
        lay.addStretch(1)
        self.setStyleSheet(
            f"QPushButton {{ padding: 3px 10px; border-radius: 8px; border: 1px solid {COLORS['border_light']}; "
            f"color: {COLORS['muted']}; background-color: transparent; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ color: {COLORS['text_soft']}; border-color: {COLORS['accent_dark']}; }}"
            f"QPushButton:checked {{ color: {COLORS['accent_bright']}; border-color: {COLORS['accent']}; "
            f"background-color: rgba(45, 212, 191, 0.16); }}"
            f"QPushButton:disabled {{ color: {COLORS['faint']}; border-color: {COLORS['border']}; }}"
        )

    def set_parts(self, parts: list[str] | tuple[str, ...]) -> None:
        chosen = set(parts)
        for key, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key in chosen)
            btn.blockSignals(False)

    def parts(self) -> list[str]:
        return [key for key in FRAME_PART_ORDER if self._buttons[key].isChecked()]

    def set_active(self, active: bool) -> None:
        self.setEnabled(active)

    def set_size_hints(self, sizes: dict[str, int]) -> None:
        for key, btn in self._buttons.items():
            btn.setToolTip(f"{FRAME_PART_LABELS[key]}：{sizes.get(key, 0)} 字节")


class SectionOrderEditor(QWidget):
    """帧结构顺序编辑器：帧头固定首位，其余部分选中后可左右移动。"""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._order: list[str] = list(FRAME_PART_ORDER)
        self._selected = "payload"
        self._sizes: dict[str, int] = {}
        self._buttons: dict[str, QPushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self._chips_host = QWidget()
        self._chips_layout = QHBoxLayout(self._chips_host)
        self._chips_layout.setContentsMargins(0, 0, 0, 0)
        self._chips_layout.setSpacing(5)
        for key in FRAME_PART_ORDER:
            btn = QPushButton(FRAME_PART_LABELS[key])
            btn.setCheckable(True)
            btn.setMinimumHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self._select(k))
            self._buttons[key] = btn
        self._chips_host.setStyleSheet(
            f"QPushButton {{ padding: 3px 10px; border-radius: 8px; border: 1px solid {COLORS['border_light']}; "
            f"color: {COLORS['muted']}; background-color: transparent; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ color: {COLORS['text_soft']}; border-color: {COLORS['accent_dark']}; }}"
            f"QPushButton:checked {{ color: {COLORS['accent_bright']}; border-color: {COLORS['accent']}; "
            f"background-color: rgba(45, 212, 191, 0.16); }}"
            f"QPushButton:disabled {{ color: {COLORS['faint']}; border-color: {COLORS['border']}; }}"
        )
        root.addWidget(self._chips_host)

        ops = QHBoxLayout()
        ops.setContentsMargins(0, 0, 0, 0)
        ops.setSpacing(6)
        self.btn_left = QPushButton("◀ 左移")
        self.btn_left.setObjectName("Small")
        self.btn_left.setToolTip("将选中的帧结构部分向左移动一位")
        self.btn_left.clicked.connect(lambda: self._move(-1))
        self.btn_right = QPushButton("右移 ▶")
        self.btn_right.setObjectName("Small")
        self.btn_right.setToolTip("将选中的帧结构部分向右移动一位")
        self.btn_right.clicked.connect(lambda: self._move(1))
        self.btn_reset = QPushButton("默认顺序")
        self.btn_reset.setObjectName("Small")
        self.btn_reset.setToolTip("恢复为：帧头 → 帧长 → 帧 ID → 帧内容 → 校验 → 帧尾")
        self.btn_reset.clicked.connect(self._reset)
        ops.addWidget(self.btn_left)
        ops.addWidget(self.btn_right)
        ops.addWidget(self.btn_reset)
        ops.addStretch(1)
        root.addLayout(ops)

        self._refresh()

    def _normalize(self, order: list[str] | tuple[str, ...] | None) -> list[str]:
        result: list[str] = []
        for item in order or []:
            key = str(item)
            if key in FRAME_PART_LABELS and key not in result:
                result.append(key)
        for key in FRAME_PART_ORDER:
            if key not in result:
                result.append(key)
        # 帧头固定首位
        if "header" in result:
            result.remove("header")
            result.insert(0, "header")
        return result

    def _refresh(self) -> None:
        while self._chips_layout.count():
            item = self._chips_layout.takeAt(0)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widget.setParent(self._chips_host)
        for key in self._order:
            btn = self._buttons[key]
            btn.setChecked(key == self._selected)
            btn.setEnabled(key != "header")
            if key == "header":
                btn.setToolTip("帧头固定位于帧结构首位，用于数据流帧同步（可留空）")
            else:
                size = self._sizes.get(key, 0)
                btn.setToolTip(f"{FRAME_PART_LABELS[key]}：{size} 字节；点击选中后可左右移动")
            self._chips_layout.addWidget(btn)
        self._chips_layout.addStretch(1)
        index = self._order.index(self._selected) if self._selected in self._order else 0
        self.btn_left.setEnabled(index > 1)
        self.btn_right.setEnabled(0 < index < len(self._order) - 1)

    def _select(self, key: str) -> None:
        if key == "header":
            return
        self._selected = key
        self._refresh()

    def _move(self, delta: int) -> None:
        if self._selected == "header" or self._selected not in self._order:
            return
        index = self._order.index(self._selected)
        target = index + delta
        if target <= 0 or target >= len(self._order):
            return
        self._order[index], self._order[target] = self._order[target], self._order[index]
        self._refresh()
        self.changed.emit()

    def _reset(self) -> None:
        self._order = list(FRAME_PART_ORDER)
        self._selected = "payload"
        self._refresh()
        self.changed.emit()

    def set_order(self, order: list[str] | tuple[str, ...] | None) -> None:
        self._order = self._normalize(order)
        if self._selected not in self._order or self._selected == "header":
            self._selected = "payload"
        self._refresh()

    def order(self) -> list[str]:
        return list(self._order)

    def set_size_hints(self, sizes: dict[str, int]) -> None:
        self._sizes = dict(sizes)
        self._refresh()


class SegmentedControl(QFrame):
    changed = Signal(int)

    def __init__(self, items: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            f"QFrame {{ background-color: {COLORS['bg_soft']}; border: 1px solid {COLORS['border']}; border-radius: 9px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QPushButton] = []
        for index, label in enumerate(items):
            btn = QPushButton(label)
            btn.setObjectName("SegButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if index == 0:
                btn.setChecked(True)
            self._group.addButton(btn, index)
            self._buttons.append(btn)
            row.addWidget(btn)
        self._group.idClicked.connect(self.changed.emit)

    def set_current(self, index: int) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)

    def current(self) -> int:
        return self._group.checkedId()


def _draw_nav_icon(painter: QPainter, name: str, color: QColor) -> None:
    pen = QPen(color, 2.4)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if name == "dashboard":
        for x, y in ((7, 7), (22, 7), (7, 22), (22, 22)):
            painter.drawRoundedRect(QRectF(x, y, 11, 11), 2.5, 2.5)
    elif name == "frames":
        for i, y in enumerate((9, 20, 31)):
            painter.drawRoundedRect(QRectF(6, y - 4, 7, 8), 2, 2)
            painter.drawLine(17, y, 34 - i * 4, y)
    elif name == "send":
        path = QPainterPath()
        path.moveTo(7, 33)
        path.lineTo(33, 7)
        path.moveTo(15, 7)
        path.lineTo(33, 7)
        path.lineTo(33, 25)
        painter.drawPath(path)
    elif name == "config":
        for y, kx in ((10, 26), (20, 14), (30, 23)):
            painter.drawLine(6, y, 34, y)
            painter.setBrush(QBrush(QColor(COLORS["sidebar"])))
            painter.drawEllipse(QRectF(kx - 4, y - 4, 8, 8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "records":
        painter.drawRoundedRect(QRectF(8, 7, 24, 26), 8, 8)
        painter.drawLine(8, 15, 32, 15)
        painter.drawLine(8, 25, 32, 25)
        painter.drawLine(9, 31, 31, 31)
    else:
        painter.drawEllipse(QRectF(10, 10, 20, 20))


def make_nav_icon(name: str) -> QIcon:
    icon = QIcon()
    for color_name, state in (("muted", QIcon.State.Off), ("accent_bright", QIcon.State.On)):
        for mode in (QIcon.Mode.Normal, QIcon.Mode.Active):
            pix = QPixmap(40, 40)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            _draw_nav_icon(painter, name, qcolor(color_name))
            painter.end()
            icon.addPixmap(pix, mode, state)
    return icon


def status_stylesheet(kind: str) -> str:
    palette = {
        "info": (COLORS["accent"], "rgba(45, 212, 191, 0.12)"),
        "success": (COLORS["green"], "rgba(61, 220, 151, 0.13)"),
        "warning": (COLORS["amber"], "rgba(246, 180, 92, 0.13)"),
        "danger": (COLORS["red"], "rgba(255, 107, 122, 0.14)"),
    }
    color, bg = palette.get(kind, palette["info"])
    return f"color: {color}; background-color: {bg}; border: 1px solid {color}; border-radius: 11px; padding: 4px 11px; font-size: 11px; font-weight: 600;"


def _field_initial_value(fd) -> float:
    if fd.value_map and not fd.is_bitfield:
        raw_key = next(iter(fd.value_map))
        try:
            return int(str(raw_key), 0) * float(fd.scale)
        except ValueError:
            pass
    low = fd.name.lower()
    if fd.dtype.startswith("float"):
        return 0.0
    if any(k in low for k in ("mode", "模式")):
        return 1.0
    if any(k in low for k in ("rate", "freq", "频率")):
        return max(1.0, round(10.0 / fd.scale) * fd.scale)
    if any(k in low for k in ("mark", "seq", "count", "序号")):
        return max(1.0, fd.scale)
    if fd.role in ("speed", "heading"):
        return 0.0
    return 0.0


def first_frame_values(frame: FrameDef) -> dict[str, float]:
    """为发送表单生成一组合理的初始值（含重复组与子帧字段）。"""
    values: dict[str, float] = {}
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
            for rep in range(max(0, int(group.count))):
                for fd in fields[index:end]:
                    values[repeat_value_key(group.name, rep, fd.name)] = _field_initial_value(fd)
            index = end
            continue
        fd = fields[index]
        values[fd.name] = _field_initial_value(fd)
        index += 1
    for sf in frame.subframes:
        for fd in sf.fields:
            values[subframe_value_key(sf.name, fd.name)] = _field_initial_value(fd)
    return values


def elide_text(text: str, limit: int = 44) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
