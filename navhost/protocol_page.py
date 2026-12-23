"""协议配置页：帧结构、字段表、实时布局预览与协议文件管理。"""
from __future__ import annotations

import copy
import re
import sys
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .models import (
    BYTEORDER_LABELS,
    CHECKSUM_INFO,
    DIRECTION_LABELS,
    DIRECTION_SHORT,
    DTYPE_INFO,
    FRAME_PART_LABELS,
    MAX_CHANNELS,
    ROLE_LABELS,
    ConditionalGroup,
    FieldDef,
    FrameDef,
    ProtocolDef,
    ProtocolError,
    RepeatGroup,
    SubFrameDef,
    clone_bit_labels,
    format_bit_states,
    legacy_checksum_scope,
    legacy_length_mode,
)
from .field_dialogs import BitfieldDialog, ValueMapDialog
from .structure_dialogs import (
    ConditionalGroupDialog,
    RepeatGroupDialog,
    SubFrameDialog,
)
from .theme import COLORS
from .widgets import (
    FrameLayoutBar,
    PartChipGroup,
    SectionOrderEditor,
    make_card,
    make_label,
    page_header,
)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name.strip())
    cleaned = cleaned.strip(" .")
    return cleaned or "protocol"


def _form_group(caption: str, widget: QWidget) -> QWidget:
    wrap = QWidget()
    lay = QVBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lay.addWidget(make_label(caption, "SectionLabel"))
    lay.addWidget(widget)
    return wrap


def _parse_id_text(text: str, id_bytes: int) -> int:
    if id_bytes <= 0:
        return 0
    raw = text.strip()
    if not raw:
        raise ProtocolError("请填写帧 ID")
    try:
        if raw.lower().startswith("0x"):
            value = int(raw, 16)
        else:
            value = int(raw, 10)
    except ValueError as exc:
        raise ProtocolError("帧 ID 应为十进制整数，或 0x 前缀的十六进制数（如 0x1A）") from exc
    if value < 0:
        raise ProtocolError("帧 ID 不能为负数")
    if value >= 256 ** id_bytes:
        raise ProtocolError(f"帧 ID {raw} 超出 {id_bytes} 字节范围（最大 0x{256 ** id_bytes - 1:X}）")
    return value


@dataclass
class _FieldRow:
    name: QLineEdit
    label: QLineEdit
    dtype: QComboBox
    scale: QDoubleSpinBox
    unit: QLineEdit
    role: QComboBox
    bits: QPushButton
    meanings: QPushButton
    size: QLabel
    up: QPushButton
    down: QPushButton
    delete: QPushButton
    bit_offset: int = 0
    bit_width: int = 0
    value_map: dict[str, str] = dataclass_field(default_factory=dict)
    per_bit: bool = False
    bit_labels: dict[str, dict[str, str]] = dataclass_field(default_factory=dict)
    origin_name: str = ""


def _chips_form(caption: str, chips: PartChipGroup, hint: QLabel) -> QWidget:
    wrap = QWidget()
    lay = QVBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(5)
    lay.addWidget(make_label(caption, "SectionLabel"))
    lay.addWidget(chips)
    lay.addWidget(hint)
    return wrap


class ProtocolEditorWidget(QWidget):
    protocolApplied = Signal(object)
    notify = Signal(str, str)

    def __init__(self, profiles_dir: Path, initial_protocol: ProtocolDef, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.profiles_dir = Path(profiles_dir)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.working: ProtocolDef = initial_protocol.copy()
        self._current_index = 0
        self._profile_protocols: list[tuple[ProtocolDef, Path]] = []
        self._frame_buttons: list[QPushButton] = []
        self._field_rows: list[_FieldRow] = []
        self._repeat_groups: list[RepeatGroup] = []
        self._conditional_groups: list[ConditionalGroup] = []
        self._subframes: list[SubFrameDef] = []
        self._loading = True
        self._build_ui()
        self._fill_combo_boxes()
        self._refresh_profiles(select_path=None)
        if self._profile_protocols:
            # 若传入协议与磁盘协议同名，优先使用传入内容，不覆盖内存编辑
            self._select_profile_by_name(initial_protocol.name)
        self._populate_editor()
        self._loading = False

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(170)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_selected)
        btn_new = QPushButton("新建")
        btn_new.clicked.connect(self._on_new_protocol)
        btn_import = QPushButton("导入")
        btn_import.clicked.connect(self._on_import_protocol)
        btn_export = QPushButton("导出")
        btn_export.clicked.connect(self._on_export_protocol)
        self.btn_save = QPushButton("保存")
        self.btn_save.clicked.connect(self._on_save_protocol)
        self.btn_apply = QPushButton("应用配置")
        self.btn_apply.setObjectName("Primary")
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        self.btn_build_exe = QPushButton("生成 EXE")
        self.btn_build_exe.setToolTip("将当前协议打包为独立 EXE，可自定义工具名称、EXE 文件名与版本号")
        self.btn_build_exe.clicked.connect(self._on_build_exe)
        if getattr(sys, "frozen", False):
            self.btn_build_exe.setEnabled(False)
            self.btn_build_exe.setToolTip("当前程序已是打包后的 EXE，请在源码环境中生成新的 EXE")
        tools = QHBoxLayout()
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(8)
        tools.addWidget(make_label("协议方案", "SectionLabel"))
        tools.addWidget(self.profile_combo)
        tools.addWidget(btn_new)
        tools.addWidget(btn_import)
        tools.addWidget(btn_export)
        tools.addWidget(self.btn_save)
        tools.addWidget(self.btn_build_exe)
        tools.addWidget(self.btn_apply)
        tools_wrap = QWidget()
        tools_wrap.setLayout(tools)
        root.addWidget(
            page_header(
                "协议配置",
                "定义帧头、帧长、帧 ID、校验与帧尾，并配置帧内容中的字段类型、比例因子和语义含义。",
                tools_wrap,
            )
        )

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(14)

        # ---------------- 左侧：协议名 + 帧列表 ----------------
        left = make_card()
        left.setFixedWidth(292)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(16, 16, 16, 16)
        left_lay.setSpacing(10)
        left_lay.addWidget(make_label("协议名称", "SectionLabel"))
        self.protocol_name_edit = QLineEdit()
        self.protocol_name_edit.setPlaceholderText("输入协议名称")
        self.protocol_name_edit.textChanged.connect(self._on_protocol_name_changed)
        left_lay.addWidget(self.protocol_name_edit)

        channel_head = QHBoxLayout()
        channel_head.setContentsMargins(0, 6, 0, 0)
        channel_head.setSpacing(8)
        channel_head.addWidget(make_label("串口通道数", "SectionLabel"))
        channel_head.addStretch(1)
        self.channel_count_spin = QSpinBox()
        self.channel_count_spin.setRange(1, MAX_CHANNELS)
        self.channel_count_spin.setValue(1)
        self.channel_count_spin.setSuffix(" 个")
        self.channel_count_spin.setFixedWidth(86)
        self.channel_count_spin.setToolTip("协议使用的串口通道数量，默认 1 个；多串口时可增加通道，再为每个帧指定收发通道")
        channel_head.addWidget(self.channel_count_spin)
        left_lay.addLayout(channel_head)
        self.channel_hint = make_label(
            "默认 1 个通道；多串口时可增加通道，并在下方为每帧指定「收发通道」。",
            "Faint",
        )
        self.channel_hint.setWordWrap(True)
        self.channel_hint.setStyleSheet("font-size: 11px;")
        left_lay.addWidget(self.channel_hint)

        head = QHBoxLayout()
        head.setContentsMargins(0, 6, 0, 0)
        head.addWidget(make_label("帧列表", "SectionLabel"))
        head.addStretch(1)
        self.frame_count_label = make_label("0 帧", "Faint")
        head.addWidget(self.frame_count_label)
        left_lay.addLayout(head)

        self.frame_list_host = QWidget()
        self.frame_list_layout = QVBoxLayout(self.frame_list_host)
        self.frame_list_layout.setContentsMargins(0, 0, 0, 0)
        self.frame_list_layout.setSpacing(5)
        self.frame_list_layout.addStretch(1)
        frame_scroll = QScrollArea()
        frame_scroll.setWidgetResizable(True)
        frame_scroll.setFrameShape(QFrame.Shape.NoFrame)
        frame_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        frame_scroll.setWidget(self.frame_list_host)
        frame_scroll.setStyleSheet("QScrollArea{background:transparent;border:none;} QWidget{background:transparent;}")
        frame_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        left_lay.addWidget(frame_scroll, 1)

        frame_ops = QHBoxLayout()
        frame_ops.setSpacing(6)
        btn_add_frame = QPushButton("+ 新增帧")
        btn_add_frame.setObjectName("Small")
        btn_add_frame.setToolTip("新增一个接收帧，沿用当前帧的帧头与校验格式")
        btn_add_frame.clicked.connect(self._on_add_frame)
        self.btn_dup_frame = QPushButton("复制")
        self.btn_dup_frame.setObjectName("Small")
        self.btn_dup_frame.setToolTip("复制当前帧，并自动分配新的帧 ID")
        self.btn_dup_frame.clicked.connect(self._on_duplicate_frame)
        self.btn_del_frame = QPushButton("删除")
        self.btn_del_frame.setObjectName("Small")
        self.btn_del_frame.setToolTip("删除当前帧")
        self.btn_del_frame.clicked.connect(self._on_delete_frame)
        frame_ops.addWidget(btn_add_frame)
        frame_ops.addWidget(self.btn_dup_frame)
        frame_ops.addWidget(self.btn_del_frame)
        frame_ops.addStretch(1)
        left_lay.addLayout(frame_ops)

        tip = make_label(
            "修改后点击「应用配置」立即生效；点击「保存」会写入 profiles 目录并同时应用。",
            "Faint",
        )
        tip.setWordWrap(True)
        left_lay.addWidget(tip)
        body.addWidget(left)

        # ---------------- 右侧：可滚动编辑区 ----------------
        scroll = QScrollArea()
        scroll.setObjectName("EditorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_content = QWidget()
        scroll_content.setObjectName("ScrollBody")
        scroll_lay = QVBoxLayout(scroll_content)
        scroll_lay.setContentsMargins(0, 0, 6, 8)
        scroll_lay.setSpacing(14)

        # 帧结构定义卡片
        frame_card = make_card()
        fc_lay = QVBoxLayout(frame_card)
        fc_lay.setContentsMargins(18, 16, 18, 16)
        fc_lay.setSpacing(10)
        fc_head = QHBoxLayout()
        fc_head.setContentsMargins(0, 0, 0, 0)
        fc_head.addWidget(make_label("帧结构定义", "CardTitle"))
        fc_head.addStretch(1)
        self.frame_info_pill = make_label("—", "Pill")
        fc_head.addWidget(self.frame_info_pill)
        fc_lay.addLayout(fc_head)
        self.layout_bar = FrameLayoutBar()
        fc_lay.addWidget(self.layout_bar)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：定位遥测帧")
        self.name_edit.textChanged.connect(self._on_form_changed)
        self.direction_combo = QComboBox()
        self.channel_combo = QComboBox()
        self.channel_combo.setToolTip("该帧接收/发送使用的串口通道；帧的接收解析与下发均按此通道路由")
        self.byteorder_combo = QComboBox()
        self.header_edit = QLineEdit()
        self.header_edit.setPlaceholderText("如 AA 55，可留空")
        self.header_edit.setObjectName("Mono")
        self.tail_edit = QLineEdit()
        self.tail_edit.setPlaceholderText("如 0D 0A，可留空")
        self.tail_edit.setObjectName("Mono")
        self.length_spin = QSpinBox()
        self.length_spin.setRange(0, 4)
        self.length_spin.setSuffix(" 字节")
        self.id_bytes_spin = QSpinBox()
        self.id_bytes_spin.setRange(0, 4)
        self.id_bytes_spin.setSuffix(" 字节")
        self.id_edit = QLineEdit()
        self.id_edit.setPlaceholderText("十进制或 0x1A")
        self.id_edit.setObjectName("Mono")
        self.checksum_combo = QComboBox()
        self.length_parts_group = PartChipGroup()
        self.checksum_parts_group = PartChipGroup()
        self.order_editor = SectionOrderEditor()
        self.length_hint = make_label("", "Faint")
        self.length_hint.setWordWrap(True)
        self.checksum_hint = make_label("", "Faint")
        self.checksum_hint.setWordWrap(True)

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(_form_group("帧名称", self.name_edit), 0, 0, 1, 2)
        grid.addWidget(_form_group("收发方向", self.direction_combo), 0, 2)
        grid.addWidget(_form_group("字节序", self.byteorder_combo), 0, 3)
        grid.addWidget(_form_group("帧头 HEX", self.header_edit), 1, 0)
        grid.addWidget(_form_group("帧尾 HEX", self.tail_edit), 1, 1)
        grid.addWidget(_form_group("帧长字段字节数", self.length_spin), 1, 2)
        grid.addWidget(_form_group("校验算法（决定校验字节数）", self.checksum_combo), 1, 3)
        grid.addWidget(_form_group("帧 ID 字节数", self.id_bytes_spin), 2, 0)
        grid.addWidget(_form_group("帧 ID 值", self.id_edit), 2, 1, 1, 2)
        grid.addWidget(_form_group("收发通道", self.channel_combo), 2, 3)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        fc_lay.addLayout(grid)
        fc_lay.addWidget(
            _form_group(
                "帧结构顺序（帧头固定首位用于帧同步；选中帧长/ID/内容/校验/帧尾后可左右移动）",
                self.order_editor,
            )
        )
        fc_lay.addWidget(
            _chips_form(
                "帧长字段包含（勾选参与长度值计算的帧结构部分，可任意组合；不含内容时按字段定义长度）",
                self.length_parts_group,
                self.length_hint,
            )
        )
        fc_lay.addWidget(
            _chips_form(
                "校验计算范围（勾选参与校验计算的帧结构部分；勾选「校验」自身时该字段按 0x00 占位）",
                self.checksum_parts_group,
                self.checksum_hint,
            )
        )

        self.preview_error = make_label("", "ErrorText")
        self.preview_error.setWordWrap(True)
        self.preview_error.hide()
        fc_lay.addWidget(self.preview_error)

        # 内容字段卡片
        fields_card = make_card()
        fields_lay = QVBoxLayout(fields_card)
        fields_lay.setContentsMargins(18, 16, 18, 14)
        fields_lay.setSpacing(8)
        fields_head = QHBoxLayout()
        fields_head.setContentsMargins(0, 0, 0, 0)
        fields_head.addWidget(make_label("内容字段", "CardTitle"))
        self.fields_meta_label = make_label("", "CardHint")
        fields_head.addSpacing(8)
        fields_head.addWidget(self.fields_meta_label)
        fields_head.addStretch(1)
        self.btn_add_bitfield = QPushButton("+ 位域字段")
        self.btn_add_bitfield.setObjectName("Small")
        self.btn_add_bitfield.setToolTip("新增一个位域字段，并打开可视化位域设置")
        self.btn_add_bitfield.clicked.connect(self._on_add_bitfield_field)
        fields_head.addWidget(self.btn_add_bitfield)
        self.btn_add_field = QPushButton("+ 添加字段")
        self.btn_add_field.setObjectName("Small")
        self.btn_add_field.clicked.connect(self._on_add_field)
        fields_head.addWidget(self.btn_add_field)
        fields_lay.addLayout(fields_head)

        self.field_table = QTableWidget(0, 10)
        self.field_table.setObjectName("FieldTable")
        # 该表单元格里都是输入控件，缩小左右内边距，给控件留出足够显示宽度（避免类型/比例因子等被截断）
        self.field_table.setStyleSheet("QTableWidget#FieldTable::item { padding: 5px 4px; }")
        self.field_table.setHorizontalHeaderLabels(
            ["字段名", "含义", "类型", "比例因子", "单位", "语义角色", "位域", "取值含义", "字节", "操作"]
        )
        self.field_table.verticalHeader().setVisible(False)
        self.field_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.field_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.field_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.field_table.setShowGrid(False)
        self.field_table.setAlternatingRowColors(True)
        self.field_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.field_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.field_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.field_table.horizontalHeader()
        header.setFixedHeight(32)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for col, width in (
            # 宽度按表格内控件实际字体与内边距留足余量：类型（仅展开下拉时也不截断）、
            # 比例因子（可显示 9 位小数）、语义角色（可显示“地面速度 (m/s)”等最长项）
            (0, 84), (2, 90), (3, 90), (4, 44), (5, 122),
            (6, 100), (7, 130), (8, 40), (9, 76),
        ):
            self.field_table.setColumnWidth(col, width)
        fields_lay.addWidget(self.field_table)
        fields_hint = make_label(
            "帧内容按字段顺序紧密排列；点击「位域」列按钮可可视化选择起始位与位宽，并可在弹窗中开启“按 bit 取值”：开启后可在发送页逐个 bit 赋值 0/1、"
            "解析时逐位显示，并可为每个 bit 填写含义；未开启时填写整体原始值及取值含义。普通字段保持“普通字段”；"
            "位偏移为 0 的位域字段开始一个新的位域组，后续偏移>0 的连续位域字段排在同组内（组占 ceil((最大位偏移+位宽)/8) 字节，"
            "从组首字节 bit0 起按 LSB 递增，不得重叠），组结束后回到字节对齐；比例因子满足：物理量 = 原始值 × 比例因子。",
            "Faint",
        )
        fields_hint.setWordWrap(True)
        fields_lay.addWidget(fields_hint)

        scroll_lay.addWidget(frame_card)
        scroll_lay.addWidget(fields_card)
        scroll_lay.addWidget(self._build_structure_card())
        scroll_lay.addStretch(1)
        scroll.setWidget(scroll_content)
        body.addWidget(scroll, 1)

        root.addLayout(body, 1)

        # 表单信号（初始化已完成，可安全连接）
        self.direction_combo.currentIndexChanged.connect(self._on_form_changed)
        self.byteorder_combo.currentIndexChanged.connect(self._on_form_changed)
        self.header_edit.textChanged.connect(self._on_form_changed)
        self.tail_edit.textChanged.connect(self._on_form_changed)
        self.length_spin.valueChanged.connect(self._on_length_bytes_changed)
        self.id_bytes_spin.valueChanged.connect(self._on_id_bytes_changed)
        self.id_edit.textChanged.connect(self._on_form_changed)
        self.checksum_combo.currentIndexChanged.connect(self._on_checksum_changed)
        self.length_parts_group.changed.connect(self._on_form_changed)
        self.checksum_parts_group.changed.connect(self._on_form_changed)
        self.order_editor.changed.connect(self._on_form_changed)
        self.channel_combo.currentIndexChanged.connect(self._on_form_changed)
        self.channel_count_spin.valueChanged.connect(self._on_channel_count_changed)

    def _build_structure_card(self) -> QWidget:
        card = make_card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(make_label("高级结构", "CardTitle"))
        hint = make_label("重复组 / 条件字段 / 内嵌子帧", "CardHint")
        head.addSpacing(8)
        head.addWidget(hint)
        head.addStretch(1)
        lay.addLayout(head)
        intro = make_label(
            "重复组：选择连续字段并设置循环次数，接收时以表格展示每次循环；条件字段：控制字段满足条件时才包含指定后续字段；"
            "内嵌子帧：在父帧内容中嵌入带独立帧头、帧长、ID、校验与数据字段的子帧。",
            "Faint",
        )
        intro.setWordWrap(True)
        lay.addWidget(intro)

        def _make_table(headers: list[str], widths: dict[int, int], stretch_cols: tuple[int, ...]) -> QTableWidget:
            table = QTableWidget(0, len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            table.setShowGrid(False)
            table.setAlternatingRowColors(True)
            table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            header = table.horizontalHeader()
            header.setFixedHeight(30)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
            for col in stretch_cols:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
            for col, width in widths.items():
                table.setColumnWidth(col, width)
            return table

        # 重复组
        rep_head = QHBoxLayout()
        rep_head.setContentsMargins(0, 6, 0, 0)
        rep_head.addWidget(make_label("重复组（连续字段循环）", "SectionLabel"))
        rep_head.addStretch(1)
        self.btn_add_repeat = QPushButton("+ 添加重复组")
        self.btn_add_repeat.setObjectName("Small")
        self.btn_add_repeat.clicked.connect(self._on_add_repeat_group)
        rep_head.addWidget(self.btn_add_repeat)
        lay.addLayout(rep_head)
        self.repeat_table = _make_table(
            ["组名称", "包含字段", "循环次数", "展开字段", "操作"],
            {0: 110, 2: 74, 3: 74, 4: 112},
            (1,),
        )
        lay.addWidget(self.repeat_table)

        # 条件字段
        cond_head = QHBoxLayout()
        cond_head.setContentsMargins(0, 8, 0, 0)
        cond_head.addWidget(make_label("条件字段（控制后续字段是否包含）", "SectionLabel"))
        cond_head.addStretch(1)
        self.btn_add_conditional = QPushButton("+ 添加条件组")
        self.btn_add_conditional.setObjectName("Small")
        self.btn_add_conditional.clicked.connect(self._on_add_conditional_group)
        cond_head.addWidget(self.btn_add_conditional)
        lay.addLayout(cond_head)
        self.conditional_table = _make_table(
            ["组名称", "控制字段", "条件", "包含字段", "操作"],
            {0: 110, 1: 140, 2: 100, 4: 112},
            (3,),
        )
        lay.addWidget(self.conditional_table)

        # 子帧
        sf_head = QHBoxLayout()
        sf_head.setContentsMargins(0, 8, 0, 0)
        sf_head.addWidget(make_label("内嵌子帧（独立帧头 / 帧长 / ID / 校验 / 数据）", "SectionLabel"))
        sf_head.addStretch(1)
        self.btn_add_subframe = QPushButton("+ 添加子帧")
        self.btn_add_subframe.setObjectName("Small")
        self.btn_add_subframe.clicked.connect(self._on_add_subframe)
        sf_head.addWidget(self.btn_add_subframe)
        lay.addLayout(sf_head)
        self.subframe_table = _make_table(
            ["子帧名称", "插入位置", "结构摘要", "数据字段", "操作"],
            {0: 110, 1: 130, 4: 112},
            (2, 3),
        )
        lay.addWidget(self.subframe_table)
        return card

    @staticmethod
    def _fit_structure_table(table: QTableWidget) -> None:
        rows = table.rowCount()
        table.setFixedHeight(min(186, 36 + max(1, rows) * 34))

    def _refresh_structure_tables(self) -> None:
        # 重复组
        self.repeat_table.setRowCount(0)
        for row, group in enumerate(self._repeat_groups):
            self.repeat_table.insertRow(row)
            self.repeat_table.setRowHeight(row, 32)
            self.repeat_table.setItem(row, 0, QTableWidgetItem(group.name))
            fields_item = QTableWidgetItem("、".join(group.field_names))
            fields_item.setToolTip("、".join(group.field_names))
            self.repeat_table.setItem(row, 1, fields_item)
            self.repeat_table.setItem(row, 2, QTableWidgetItem(f"{int(group.count)} 次"))
            self.repeat_table.setItem(
                row, 3, QTableWidgetItem(f"{len(group.field_names) * int(group.count)} 个")
            )
            self.repeat_table.setCellWidget(row, 4, self._structure_ops(row, "repeat"))
        self._fit_structure_table(self.repeat_table)

        # 条件字段
        self.conditional_table.setRowCount(0)
        for row, cond in enumerate(self._conditional_groups):
            self.conditional_table.insertRow(row)
            self.conditional_table.setRowHeight(row, 32)
            self.conditional_table.setItem(row, 0, QTableWidgetItem(cond.name))
            self.conditional_table.setItem(row, 1, QTableWidgetItem(cond.controller))
            self.conditional_table.setItem(
                row, 2, QTableWidgetItem(f"{cond.operator} {int(cond.value)}（原始值）")
            )
            target_item = QTableWidgetItem("、".join(cond.field_names))
            target_item.setToolTip("、".join(cond.field_names))
            self.conditional_table.setItem(row, 3, target_item)
            self.conditional_table.setCellWidget(row, 4, self._structure_ops(row, "conditional"))
        self._fit_structure_table(self.conditional_table)

        # 子帧
        self.subframe_table.setRowCount(0)
        for row, sf in enumerate(self._subframes):
            self.subframe_table.insertRow(row)
            self.subframe_table.setRowHeight(row, 32)
            self.subframe_table.setItem(row, 0, QTableWidgetItem(sf.name))
            pos_text = f"「{sf.after_field}」之后" if sf.after_field else "内容末尾"
            self.subframe_table.setItem(row, 1, QTableWidgetItem(pos_text))
            summary = (
                f"ID {sf.id_hex} · 帧长{int(sf.length_bytes)}B/{sf.length_mode} · "
                f"{sf.checksum_algo} · {sf.frame_size}B"
            )
            summary_item = QTableWidgetItem(summary)
            summary_item.setToolTip(
                f"帧头：{sf.header_hex or '空'}；帧尾：{sf.tail_hex or '空'}；"
                f"校验范围：{sf.checksum_scope}；子帧总长 {sf.frame_size} 字节"
            )
            self.subframe_table.setItem(row, 2, summary_item)
            names = "、".join(fd.name for fd in sf.fields)
            fields_item = QTableWidgetItem(names)
            fields_item.setToolTip(names)
            self.subframe_table.setItem(row, 3, fields_item)
            self.subframe_table.setCellWidget(row, 4, self._structure_ops(row, "subframe"))
        self._fit_structure_table(self.subframe_table)

    def _structure_ops(self, row: int, kind: str) -> QWidget:
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(4)
        btn_edit = QPushButton("编辑")
        btn_edit.setObjectName("Small")
        btn_del = QPushButton("删除")
        btn_del.setObjectName("Small")
        if kind == "repeat":
            btn_edit.clicked.connect(lambda _=False, i=row: self._on_edit_repeat_group(i))
            btn_del.clicked.connect(lambda _=False, i=row: self._on_delete_repeat_group(i))
        elif kind == "conditional":
            btn_edit.clicked.connect(lambda _=False, i=row: self._on_edit_conditional_group(i))
            btn_del.clicked.connect(lambda _=False, i=row: self._on_delete_conditional_group(i))
        else:
            btn_edit.clicked.connect(lambda _=False, i=row: self._on_edit_subframe(i))
            btn_del.clicked.connect(lambda _=False, i=row: self._on_delete_subframe(i))
        lay.addWidget(btn_edit)
        lay.addWidget(btn_del)
        return host

    def _structure_used_names(self, exclude: str = "") -> set[str]:
        names = (
            {g.name for g in self._repeat_groups}
            | {g.name for g in self._conditional_groups}
            | {s.name for s in self._subframes}
            | {fd.name for fd in self._collect_fields_from_rows()}
        )
        names.discard(exclude)
        return names

    def _on_add_repeat_group(self) -> None:
        fields = self._collect_fields_from_rows()
        dialog = RepeatGroupDialog(fields, None, self._structure_used_names(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.group() is not None:
            self._repeat_groups.append(dialog.group())
            self._refresh_structure_tables()
            self._preview()

    def _on_edit_repeat_group(self, index: int) -> None:
        if not 0 <= index < len(self._repeat_groups):
            return
        existing = self._repeat_groups[index]
        dialog = RepeatGroupDialog(
            self._collect_fields_from_rows(), existing, self._structure_used_names(existing.name), self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.group() is not None:
            self._repeat_groups[index] = dialog.group()
            self._refresh_structure_tables()
            self._preview()

    def _on_delete_repeat_group(self, index: int) -> None:
        if 0 <= index < len(self._repeat_groups):
            self._repeat_groups.pop(index)
            self._refresh_structure_tables()
            self._preview()

    def _on_add_conditional_group(self) -> None:
        fields = self._collect_fields_from_rows()
        used = self._structure_used_names()
        dialog = ConditionalGroupDialog(fields, None, used, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.group() is not None:
            self._conditional_groups.append(dialog.group())
            self._refresh_structure_tables()
            self._preview()

    def _on_edit_conditional_group(self, index: int) -> None:
        if not 0 <= index < len(self._conditional_groups):
            return
        existing = self._conditional_groups[index]
        dialog = ConditionalGroupDialog(
            self._collect_fields_from_rows(), existing, self._structure_used_names(existing.name), self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.group() is not None:
            self._conditional_groups[index] = dialog.group()
            self._refresh_structure_tables()
            self._preview()

    def _on_delete_conditional_group(self, index: int) -> None:
        if 0 <= index < len(self._conditional_groups):
            self._conditional_groups.pop(index)
            self._refresh_structure_tables()
            self._preview()

    def _on_add_subframe(self) -> None:
        fields = self._collect_fields_from_rows()
        dialog = SubFrameDialog(fields, None, self._structure_used_names(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.subframe() is not None:
            self._subframes.append(dialog.subframe())
            self._refresh_structure_tables()
            self._preview()

    def _on_edit_subframe(self, index: int) -> None:
        if not 0 <= index < len(self._subframes):
            return
        existing = self._subframes[index]
        dialog = SubFrameDialog(
            self._collect_fields_from_rows(), existing, self._structure_used_names(existing.name), self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.subframe() is not None:
            self._subframes[index] = dialog.subframe()
            self._refresh_structure_tables()
            self._preview()

    def _on_delete_subframe(self, index: int) -> None:
        if 0 <= index < len(self._subframes):
            self._subframes.pop(index)
            self._refresh_structure_tables()
            self._preview()

    def _fill_combo_boxes(self) -> None:
        was_loading = self._loading
        self._loading = True
        for key, label in DIRECTION_LABELS.items():
            self.direction_combo.addItem(label, key)
        for key, label in BYTEORDER_LABELS.items():
            self.byteorder_combo.addItem(label, key)
        for key, info in CHECKSUM_INFO.items():
            self.checksum_combo.addItem(str(info["label"]), key)
        self._loading = was_loading

    # ------------------------------------------------------- 协议方案管理
    def _refresh_profiles(self, select_path: Path | None) -> None:
        was_loading = self._loading
        self._loading = True
        self._profile_protocols.clear()
        self.profile_combo.clear()
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                proto = ProtocolDef.load(path)
            except ProtocolError:
                continue
            self._profile_protocols.append((proto, path))
            self.profile_combo.addItem(proto.name, str(path))
        if select_path is not None:
            for i, (_proto, path) in enumerate(self._profile_protocols):
                if path.resolve() == Path(select_path).resolve():
                    self.profile_combo.setCurrentIndex(i)
                    break
        elif self._profile_protocols:
            self.profile_combo.setCurrentIndex(0)
        self._loading = was_loading

    def _select_profile_by_name(self, name: str) -> None:
        was_loading = self._loading
        self._loading = True
        for i, (proto, _path) in enumerate(self._profile_protocols):
            if proto.name == name:
                self.profile_combo.setCurrentIndex(i)
                break
        else:
            self.profile_combo.setCurrentIndex(-1)
        self._loading = was_loading

    def _current_profile_path(self) -> Path | None:
        for proto, path in self._profile_protocols:
            if proto.name == self.working.name and path.exists():
                try:
                    if ProtocolDef.load(path).to_dict() == self.working.to_dict():
                        return path
                except ProtocolError:
                    pass
        if 0 <= self.profile_combo.currentIndex() < len(self._profile_protocols):
            return self._profile_protocols[self.profile_combo.currentIndex()][1]
        return None

    def _on_profile_selected(self, index: int) -> None:
        if self._loading or index < 0 or index >= len(self._profile_protocols):
            return
        proto, _path = self._profile_protocols[index]
        self.working = proto.copy()
        self._current_index = 0
        self._populate_editor()
        self.notify.emit(f"已载入协议「{proto.name}」，点击「应用配置」后生效", "info")

    def _on_protocol_name_changed(self, text: str) -> None:
        if self._loading:
            return
        self.working.name = text.strip()
        if not text.strip():
            self.preview_error.setText("协议名称不能为空")
            self.preview_error.show()
        elif self.preview_error.isVisible():
            self._preview()

    def _on_new_protocol(self) -> None:
        name, ok = QInputDialog.getText(self, "新建协议", "协议名称：", text="自定义协议")
        if not ok:
            return
        name = name.strip()
        if not name:
            self.notify.emit("协议名称不能为空", "warning")
            return
        frame = FrameDef(
            name="数据帧",
            direction="recv",
            byteorder="little",
            header_hex="AA 55",
            length_bytes=2,
            length_mode="payload",
            id_bytes=1,
            id_value=0x01,
            checksum_algo="crc16_modbus",
            checksum_scope="header_payload",
            tail_hex="",
            fields=[FieldDef("value", "数值", "float32", 1.0, "", "none")],
        )
        proto = ProtocolDef(name=name, description="", frames=[frame], channel_count=1)
        self.working = proto
        self._current_index = 0
        self._select_profile_by_name("__none__")
        self._populate_editor()
        self.notify.emit("已新建协议草稿，保存后会写入 profiles 目录", "info")

    def _on_import_protocol(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入协议", str(Path.cwd()), "协议文件 (*.json)")
        if not path:
            return
        try:
            proto = ProtocolDef.load(path)
        except ProtocolError as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.working = proto.copy()
        self._current_index = 0
        self._select_profile_by_name("__none__")
        self._populate_editor()
        self.notify.emit(f"已导入协议「{proto.name}」，点击「保存」可存入 profiles 目录", "success")

    def _validate_and_commit(self) -> ProtocolDef:
        if not self.working.frames:
            raise ProtocolError("协议至少需要一帧")
        idx = max(0, min(self._current_index, len(self.working.frames) - 1))
        frame = self._collect_frame_from_widgets()
        self.working.frames[idx] = frame
        proto = ProtocolDef(
            name=self.protocol_name_edit.text().strip(),
            description=self.working.description,
            frames=self.working.frames,
            channel_count=int(self.working.channel_count),
        )
        proto.validate()
        self.working = proto
        self._current_index = idx
        return proto

    def _show_error(self, message: str) -> None:
        self.preview_error.setText(message)
        self.preview_error.show()
        self.notify.emit(message, "danger")

    def _on_apply_clicked(self) -> None:
        try:
            proto = self._validate_and_commit()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        self.preview_error.hide()
        self._populate_editor(keep_index=True)
        self.protocolApplied.emit(proto.copy())
        self.notify.emit(f"协议「{proto.name}」已应用，解析器与导航分析已重置", "success")

    def _on_save_protocol(self) -> None:
        try:
            proto = self._validate_and_commit()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        target = self.profiles_dir / f"{sanitize_filename(proto.name)}.json"
        try:
            proto.save(target)
        except (OSError, ProtocolError) as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.preview_error.hide()
        self._refresh_profiles(select_path=target)
        self._populate_editor(keep_index=True)
        self.protocolApplied.emit(proto.copy())
        self.notify.emit(f"已保存并应用协议「{proto.name}」 → profiles/{target.name}", "success")

    def _on_build_exe(self) -> None:
        try:
            proto = self._validate_and_commit()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        self.preview_error.hide()
        self._populate_editor(keep_index=True)
        from .build_dialog import BuildExeDialog

        dialog = BuildExeDialog(proto.copy(), self)
        dialog.built.connect(lambda path: self.notify.emit(f"EXE 已生成：{path}", "success"))
        dialog.exec()

    def _on_export_protocol(self) -> None:
        try:
            proto = self._validate_and_commit()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        default = self.profiles_dir.parent / f"{sanitize_filename(proto.name)}.json"
        path, _ = QFileDialog.getSaveFileName(self, "导出协议", str(default), "协议文件 (*.json)")
        if not path:
            return
        try:
            proto.save(path)
        except (OSError, ProtocolError) as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.notify.emit(f"协议已导出：{path}", "success")

    # ------------------------------------------------------------ 编辑同步
    def _populate_editor(self, keep_index: bool = False) -> None:
        if not self.working.frames:
            return
        if not keep_index:
            idx = max(0, min(self._current_index, len(self.working.frames) - 1))
        else:
            idx = max(0, min(self._current_index, len(self.working.frames) - 1))
        self._loading = True
        self._current_index = idx
        self.protocol_name_edit.setText(self.working.name)
        self.channel_count_spin.setValue(max(1, int(self.working.channel_count)))
        self._sync_channel_options(self.working.frames[idx].channel, self.working.channel_count)
        self._refresh_frame_list()
        self._load_frame_into_form(self.working.frames[idx])
        self._loading = False

    def _sync_channel_options(self, selected: int = 1, count: int | None = None) -> None:
        """按协议通道数重建帧表单中的「收发通道」下拉项。"""
        total = max(1, int(count if count is not None else self.working.channel_count))
        total = min(total, MAX_CHANNELS)
        current = max(1, min(int(selected or 1), total))
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        for ch in range(1, total + 1):
            self.channel_combo.addItem(f"CH{ch}", ch)
        idx = self.channel_combo.findData(current)
        self.channel_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.channel_combo.blockSignals(False)

    def _on_channel_count_changed(self, value: int) -> None:
        if self._loading:
            return
        value = max(1, min(int(value), MAX_CHANNELS))
        self.working.channel_count = value
        idx = self._current_index
        if 0 <= idx < len(self.working.frames):
            try:
                self.working.frames[idx] = self._collect_frame_from_widgets()
            except (ProtocolError, ValueError):
                pass
        clamped: list[str] = []
        for frame in self.working.frames:
            if int(frame.channel) > value:
                frame.channel = value
                clamped.append(frame.name)
        current_ch = int(self.channel_combo.currentData() or 1)
        self._loading = True
        self._sync_channel_options(min(current_ch, value), value)
        self._loading = False
        self._refresh_frame_list()
        self._preview()
        if clamped:
            self.notify.emit(
                f"串口通道数已调整为 {value}，超出范围的帧已改为 CH{value}：{'、'.join(clamped)}",
                "warning",
            )

    def _frame_button_text(self, index: int, frame: FrameDef) -> str:
        return (
            f"{index + 1:02d}   {frame.name}\n"
            f"       {DIRECTION_SHORT[frame.direction]} · CH{frame.channel} · ID {frame.id_hex} · {frame.frame_size} B"
        )

    def _refresh_frame_list(self) -> None:
        while self.frame_list_layout.count():
            item = self.frame_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._frame_buttons = []
        for i, frame in enumerate(self.working.frames):
            btn = QPushButton(self._frame_button_text(i, frame))
            btn.setObjectName("FrameItem")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(i == self._current_index)
            btn.clicked.connect(lambda checked=False, idx=i: self._select_frame(idx))
            self.frame_list_layout.addWidget(btn)
            self._frame_buttons.append(btn)
        self.frame_list_layout.addStretch(1)
        self.frame_count_label.setText(f"{len(self.working.frames)} 帧")
        self.btn_del_frame.setEnabled(len(self.working.frames) > 1)
        self.btn_dup_frame.setEnabled(len(self.working.frames) > 0)

    def _update_frame_button(self, index: int, frame: FrameDef) -> None:
        if 0 <= index < len(self._frame_buttons):
            self._frame_buttons[index].setText(self._frame_button_text(index, frame))
        self.frame_count_label.setText(f"{len(self.working.frames)} 帧")

    def _load_frame_into_form(self, frame: FrameDef) -> None:
        self._loading = True
        self.name_edit.setText(frame.name)
        self.direction_combo.setCurrentIndex(max(0, self.direction_combo.findData(frame.direction)))
        self._sync_channel_options(frame.channel, self.working.channel_count)
        self.byteorder_combo.setCurrentIndex(max(0, self.byteorder_combo.findData(frame.byteorder)))
        self.header_edit.setText(frame.header_hex)
        self.tail_edit.setText(frame.tail_hex)
        self.length_spin.setValue(int(frame.length_bytes))
        self.length_parts_group.set_parts(frame.effective_length_parts())
        self.id_bytes_spin.setValue(int(frame.id_bytes))
        if frame.id_bytes > 0:
            self.id_edit.setText(f"0x{frame.id_value:0{frame.id_bytes * 2}X}")
        else:
            self.id_edit.setText("0x00")
        self.checksum_combo.setCurrentIndex(max(0, self.checksum_combo.findData(frame.checksum_algo)))
        self.checksum_parts_group.set_parts(frame.effective_checksum_parts())
        self.order_editor.set_order(frame.effective_section_order())
        self.id_edit.setEnabled(frame.id_bytes > 0)
        self._repeat_groups = copy.deepcopy(frame.repeat_groups)
        self._conditional_groups = copy.deepcopy(frame.conditional_groups)
        self._subframes = copy.deepcopy(frame.subframes)
        self._rebuild_field_table(frame.fields)
        self._refresh_structure_tables()
        self._loading = False
        self.preview_error.hide()
        self.layout_bar.set_frame(frame)
        self.frame_info_pill.setText(f"整帧 {frame.frame_size} B  ·  内容 {frame.payload_size} B")
        self.fields_meta_label.setText(f"{len(frame.fields)} 个字段  ·  {frame.payload_size} 字节")
        self._sync_part_hints(frame)

    def _sync_part_hints(self, frame: FrameDef) -> None:
        sizes = {
            "header": frame.header_size,
            "length": int(frame.length_bytes),
            "id": int(frame.id_bytes),
            "payload": frame.payload_size,
            "checksum": frame.checksum_bytes,
            "tail": frame.tail_size,
        }
        self.length_parts_group.set_size_hints(sizes)
        self.checksum_parts_group.set_size_hints(sizes)
        self.order_editor.set_size_hints(sizes)
        self.length_parts_group.set_active(int(frame.length_bytes) > 0)
        self.checksum_parts_group.set_active(frame.checksum_algo != "none")
        if int(frame.length_bytes) > 0:
            parts = frame.effective_length_parts()
            if parts:
                names = " + ".join(FRAME_PART_LABELS[p] for p in parts)
                self.length_hint.setText(
                    f"当前帧长值 = {frame.length_value()}（{names}）；"
                    f"{frame.length_bytes} 字节可表示 0~{256 ** int(frame.length_bytes) - 1}"
                )
            else:
                self.length_hint.setText("未选择任何帧结构部分，请至少勾选一项")
        else:
            self.length_hint.setText("未设置帧长字段（帧长字节数为 0，按定长帧处理）")
        if frame.checksum_algo != "none":
            parts = frame.effective_checksum_parts()
            if parts:
                names = " + ".join(
                    "校验(0x00 占位)" if p == "checksum" else FRAME_PART_LABELS[p] for p in parts
                )
                self.checksum_hint.setText(f"参与校验：{names}；校验字段占 {frame.checksum_bytes} 字节")
            else:
                self.checksum_hint.setText("未选择任何校验范围，请至少勾选一项")
        else:
            self.checksum_hint.setText("当前不添加校验字节")
        self.frame_info_pill.setToolTip(self.length_hint.text() + "\n" + self.checksum_hint.text())

    def _on_form_changed(self, *_args) -> None:
        if self._loading:
            return
        self._preview()

    def _on_length_bytes_changed(self, value: int) -> None:
        if self._loading:
            return
        self.length_parts_group.set_active(value > 0)
        self._preview()

    def _on_id_bytes_changed(self, value: int) -> None:
        if self._loading:
            return
        self.id_edit.setEnabled(value > 0)
        if value > 0:
            try:
                current = int(self.id_edit.text().strip(), 0)
            except ValueError:
                current = 1
            current = max(0, min(current, 256 ** value - 1))
            self._loading = True
            self.id_edit.setText(f"0x{current:0{value * 2}X}")
            self._loading = False
        self._preview()

    def _on_checksum_changed(self, *_args) -> None:
        if self._loading:
            return
        algo = self.checksum_combo.currentData() or "none"
        self.checksum_parts_group.set_active(algo != "none")
        self._preview()

    def _collect_fields_from_rows(self) -> list[FieldDef]:
        fields: list[FieldDef] = []
        for row in self._field_rows:
            fields.append(
                FieldDef(
                    name=row.name.text().strip(),
                    label=row.label.text().strip(),
                    dtype=row.dtype.currentData() or "float32",
                    scale=float(row.scale.value()),
                    unit=row.unit.text().strip(),
                    role=row.role.currentData() or "none",
                    bit_offset=row.bit_offset,
                    bit_width=row.bit_width,
                    value_map=dict(row.value_map),
                    per_bit=row.per_bit,
                    bit_labels=clone_bit_labels(row.bit_labels),
                )
            )
        return fields

    def _collect_frame_from_widgets(self) -> FrameDef:
        id_bytes = int(self.id_bytes_spin.value())
        id_value = _parse_id_text(self.id_edit.text(), id_bytes)
        length_parts = self.length_parts_group.parts()
        checksum_parts = self.checksum_parts_group.parts()
        frame = FrameDef(
            name=self.name_edit.text().strip(),
            direction=self.direction_combo.currentData() or "recv",
            byteorder=self.byteorder_combo.currentData() or "little",
            header_hex=self.header_edit.text().strip(),
            length_bytes=int(self.length_spin.value()),
            length_mode=legacy_length_mode(length_parts),
            id_bytes=id_bytes,
            id_value=id_value,
            checksum_algo=self.checksum_combo.currentData() or "none",
            checksum_scope=legacy_checksum_scope(checksum_parts),
            tail_hex=self.tail_edit.text().strip(),
            fields=self._collect_fields_from_rows(),
            length_parts=length_parts,
            checksum_parts=checksum_parts,
            section_order=self.order_editor.order(),
            channel=int(self.channel_combo.currentData() or 1),
            repeat_groups=copy.deepcopy(self._repeat_groups),
            conditional_groups=copy.deepcopy(self._conditional_groups),
            subframes=copy.deepcopy(self._subframes),
        )
        return frame

    def _preview(self) -> None:
        if self._loading or not self.working.frames:
            return
        try:
            frame = self._collect_frame_from_widgets()
            # 触发十六进制与尺寸检查，但不做完整语义校验
            _ = frame.frame_size
        except (ProtocolError, ValueError) as exc:
            self.preview_error.setText(str(exc))
            self.preview_error.show()
            self.frame_info_pill.setText("帧结构待修正")
            self.layout_bar.set_frame(None)
            return
        self.preview_error.hide()
        idx = self._current_index
        if 0 <= idx < len(self.working.frames):
            self.working.frames[idx] = frame
        self.layout_bar.set_frame(frame)
        self.frame_info_pill.setText(f"整帧 {frame.frame_size} B  ·  内容 {frame.payload_size} B")
        self.fields_meta_label.setText(f"{len(frame.fields)} 个字段  ·  {frame.payload_size} 字节")
        self._sync_part_hints(frame)
        self._update_frame_button(idx, frame)

    # -------------------------------------------------------------- 帧操作
    def _select_frame(self, index: int) -> None:
        if index == self._current_index:
            if 0 <= index < len(self._frame_buttons):
                self._frame_buttons[index].setChecked(True)
            return
        if self.preview_error.isVisible():
            self._show_error("当前帧存在格式错误，请先修正后再切换")
            self._refresh_checked_frame_button()
            return
        self._current_index = index
        self._refresh_checked_frame_button()
        self._load_frame_into_form(self.working.frames[index])

    def _refresh_checked_frame_button(self) -> None:
        for i, btn in enumerate(self._frame_buttons):
            btn.setChecked(i == self._current_index)

    def _next_frame_id(self) -> int:
        used = {
            f.id_value
            for f in self.working.frames
            if f.id_bytes == 1
        }
        for candidate in range(1, 255):
            if candidate not in used:
                return candidate
        raise ProtocolError("没有可用的 1 字节帧 ID，请先调整已有帧 ID")

    def _unique_frame_name(self, base: str) -> str:
        existing = {f.name for f in self.working.frames}
        if base not in existing:
            return base
        i = 2
        while f"{base} {i}" in existing:
            i += 1
        return f"{base} {i}"

    def _on_add_frame(self) -> None:
        if self.preview_error.isVisible():
            self._show_error("当前帧存在格式错误，请先修正")
            return
        try:
            self._preview()
            self._validate_current_silent()
            new_id = self._next_frame_id()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        self._loading = True
        self._current_index = len(self.working.frames)
        current = self._collect_frame_from_widgets()
        frame = FrameDef(
            name=self._unique_frame_name("新数据帧"),
            direction="recv",
            byteorder=current.byteorder,
            header_hex=current.header_hex,
            length_bytes=current.length_bytes if current.length_bytes > 0 else 2,
            length_mode=current.length_mode if current.length_bytes > 0 else "payload",
            id_bytes=current.id_bytes if current.id_bytes > 0 else 1,
            id_value=new_id if current.id_bytes in (0, 1) else 1,
            checksum_algo=current.checksum_algo,
            checksum_scope=current.checksum_scope,
            tail_hex=current.tail_hex,
            fields=[FieldDef("value", "数值", "uint16", 1.0, "", "none")],
            length_parts=current.effective_length_parts() if current.length_bytes > 0 else None,
            checksum_parts=current.effective_checksum_parts(),
            section_order=current.effective_section_order(),
            channel=int(current.channel),
        )
        self.working.frames.append(frame)
        self._refresh_frame_list()
        self._load_frame_into_form(frame)
        self._update_frame_button(self._current_index, frame)
        self._loading = False
        self.notify.emit("已新增数据帧，请完善帧定义后应用配置", "info")

    def _on_duplicate_frame(self) -> None:
        if not self.working.frames:
            return
        try:
            self._preview()
            self._validate_current_silent()
            duplicate = copy.deepcopy(self.working.frames[self._current_index])
            duplicate.name = self._unique_frame_name(duplicate.name + " 副本")
            if duplicate.id_bytes > 0:
                duplicate.id_value = self._next_frame_id() if duplicate.id_bytes == 1 else duplicate.id_value + 1
            duplicate.validate()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        self._loading = True
        self.working.frames.append(duplicate)
        self._current_index = len(self.working.frames) - 1
        self._refresh_frame_list()
        self._load_frame_into_form(duplicate)
        self._loading = False
        self.notify.emit("已复制帧并分配新帧 ID，应用配置后生效", "info")

    def _on_delete_frame(self) -> None:
        if len(self.working.frames) <= 1:
            self.notify.emit("协议至少需要保留一帧", "warning")
            return
        self._loading = True
        self.working.frames.pop(self._current_index)
        self._current_index = min(self._current_index, len(self.working.frames) - 1)
        self._refresh_frame_list()
        self._load_frame_into_form(self.working.frames[self._current_index])
        self._loading = False
        self.notify.emit("已删除帧", "info")

    def _validate_current_silent(self) -> None:
        frame = self._collect_frame_from_widgets()
        frame.validate()
        self.working.frames[self._current_index] = frame

    # ------------------------------------------------------------ 字段操作
    def _rebuild_field_table(self, fields: list[FieldDef]) -> None:
        was_loading = self._loading
        self._loading = True
        self.field_table.setRowCount(0)
        self._field_rows = []
        for i, fd in enumerate(fields):
            self.field_table.insertRow(i)
            self.field_table.setRowHeight(i, 34)
            row = self._create_field_row(i, fd, len(fields))
            self._field_rows.append(row)
        height = 32 + max(2, len(fields)) * 34 + 4
        self.field_table.setFixedHeight(min(height, 32 + 10 * 34 + 4))
        self.btn_add_field.setEnabled(len(fields) < 64)
        self._loading = was_loading

    def _create_field_row(self, index: int, fd: FieldDef, total_rows: int) -> _FieldRow:
        name = QLineEdit(fd.name)
        name.setPlaceholderText("字段名")
        name.setToolTip("字段标识名（同一帧内唯一），用于组帧表单与 CSV 列名")
        label_edit = QLineEdit(fd.label)
        label_edit.setPlaceholderText("含义，如 纬度")
        dtype = QComboBox()
        for key, info in DTYPE_INFO.items():
            dtype.addItem(key, key)
            dtype.setItemData(dtype.count() - 1, str(info["label"]), Qt.ItemDataRole.ToolTipRole)
        dtype.setCurrentIndex(max(0, dtype.findData(fd.dtype)))
        dtype.setToolTip(str(DTYPE_INFO[fd.dtype]["label"]))
        scale = QDoubleSpinBox()
        scale.setDecimals(9)
        scale.setRange(1e-12, 1e12)
        scale.setSingleStep(0.1)
        scale.setValue(float(fd.scale) if float(fd.scale) > 0 else 1.0)
        scale.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        scale.setAlignment(Qt.AlignmentFlag.AlignRight)
        scale.setToolTip("物理量 = 原始值 × 比例因子，例如 1e-7 表示 1 个原始单位 = 0.0000001°")
        unit = QLineEdit(fd.unit)
        unit.setPlaceholderText("单位")
        unit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        role = QComboBox()
        for key, text in ROLE_LABELS.items():
            role.addItem(text, key)
        role.setCurrentIndex(max(0, role.findData(fd.role)))
        role.setToolTip("导航语义角色：用于定位轨迹、精度评估与发送表单。同一帧中每种角色只能出现一次。")
        bits = QPushButton()
        bits.setCursor(Qt.CursorShape.PointingHandCursor)
        meanings = QPushButton()
        meanings.setCursor(Qt.CursorShape.PointingHandCursor)
        size = make_label(self._initial_size_text(fd), "Mono")
        size.setAlignment(Qt.AlignmentFlag.AlignCenter)
        size.setStyleSheet(f"color: {COLORS['accent']}; font-weight: 600;")

        up = QPushButton("↑")
        up.setObjectName("Ghost")
        up.setFixedSize(22, 24)
        up.setToolTip("上移字段")
        up.setEnabled(index > 0)
        down = QPushButton("↓")
        down.setObjectName("Ghost")
        down.setFixedSize(22, 24)
        down.setToolTip("下移字段")
        down.setEnabled(index < total_rows - 1)
        delete = QPushButton("×")
        delete.setObjectName("Ghost")
        delete.setFixedSize(22, 24)
        delete.setToolTip("删除字段")
        delete.setEnabled(total_rows > 1)
        ops = QWidget()
        ops_lay = QHBoxLayout(ops)
        ops_lay.setContentsMargins(0, 0, 0, 0)
        ops_lay.setSpacing(0)
        ops_lay.addWidget(up)
        ops_lay.addWidget(down)
        ops_lay.addStretch(1)
        ops_lay.addWidget(delete)

        self.field_table.setCellWidget(index, 0, name)
        self.field_table.setCellWidget(index, 1, label_edit)
        self.field_table.setCellWidget(index, 2, dtype)
        self.field_table.setCellWidget(index, 3, scale)
        self.field_table.setCellWidget(index, 4, unit)
        self.field_table.setCellWidget(index, 5, role)
        self.field_table.setCellWidget(index, 6, bits)
        self.field_table.setCellWidget(index, 7, meanings)
        self.field_table.setCellWidget(index, 8, size)
        self.field_table.setCellWidget(index, 9, ops)

        row = _FieldRow(
            name,
            label_edit,
            dtype,
            scale,
            unit,
            role,
            bits,
            meanings,
            size,
            up,
            down,
            delete,
            bit_offset=int(fd.bit_offset),
            bit_width=int(fd.bit_width),
            value_map=dict(fd.value_map),
            per_bit=bool(fd.per_bit),
            bit_labels=clone_bit_labels(fd.bit_labels),
            origin_name=fd.name,
        )
        self._refresh_row_buttons(row)
        name.textChanged.connect(lambda *_: self._on_row_changed(row))
        label_edit.textChanged.connect(lambda *_: self._on_row_changed(row))
        unit.textChanged.connect(lambda *_: self._on_row_changed(row))
        dtype.currentIndexChanged.connect(lambda *_: self._on_row_dtype_changed(row))
        scale.valueChanged.connect(lambda *_: self._on_row_changed(row))
        role.currentIndexChanged.connect(lambda *_: self._on_row_changed(row))
        bits.clicked.connect(lambda checked=False, r=row: self._edit_row_bitfield(r))
        meanings.clicked.connect(lambda checked=False, r=row: self._edit_row_meanings(r))
        up.clicked.connect(lambda checked=False, i=index: self._move_field(i, -1))
        down.clicked.connect(lambda checked=False, i=index: self._move_field(i, 1))
        delete.clicked.connect(lambda checked=False, i=index: self._delete_field(i))
        return row

    @staticmethod
    def _summarize_value_map(mapping: dict[str, str]) -> str:
        if not mapping:
            return "设置…"
        parts: list[str] = []
        for key in sorted(mapping, key=lambda k: (0, int(k)) if k.lstrip("-").isdigit() else (1, k)):
            parts.append(f"{key}={mapping[key]}")
        text = ", ".join(parts)
        return text if len(text) <= 12 else text[:11] + "…"

    @staticmethod
    def _summarize_bit_labels(labels: dict[str, dict[str, str]]) -> str:
        if not labels:
            return "逐位赋值"
        parts: list[str] = []
        for key in sorted(labels, key=lambda k: int(k) if str(k).isdigit() else 999):
            entry = labels[key]
            if isinstance(entry, str):
                text = entry
            elif isinstance(entry, dict):
                zero_text = str(entry.get("0", "")).strip()
                one_text = str(entry.get("1", "")).strip()
                if zero_text and one_text:
                    text = f"{zero_text}/{one_text}"
                elif one_text:
                    text = f"1:{one_text}"
                elif zero_text:
                    text = f"0:{zero_text}"
                else:
                    text = ""
            else:
                text = ""
            if text:
                parts.append(f"b{key}={text}")
        if not parts:
            return "逐位赋值"
        joined = ", ".join(parts)
        return joined if len(joined) <= 14 else joined[:13] + "…"

    def _refresh_row_buttons(self, row: _FieldRow) -> None:
        if row.bit_width > 0:
            end = row.bit_offset + row.bit_width - 1
            if row.per_bit:
                row.bits.setText(f"位{row.bit_offset}起·{row.bit_width}位·逐位")
                mode_tip = "已开启按 bit 取值：发送页可逐位赋值 0/1，解析时逐位显示。"
            else:
                row.bits.setText(f"位{row.bit_offset}起·{row.bit_width}位")
                mode_tip = "按组合值取值：发送页填写整体原始值/物理量。"
            row.bits.setToolTip(
                f"位域：从位域组首字节 bit{row.bit_offset} 起，占 {row.bit_width} 位（bit{row.bit_offset}~bit{end}）。\n"
                f"{mode_tip}\n点击打开可视化位域设置。"
            )
        else:
            row.bits.setText("普通字段")
            row.bits.setToolTip("当前为普通字节字段；点击打开可视化位域设置。")
        if row.bit_width > 0 and row.per_bit:
            row.meanings.setText(self._summarize_bit_labels(row.bit_labels))
            if row.bit_labels:
                lines = []
                for key in sorted(row.bit_labels, key=lambda k: int(k) if str(k).isdigit() else 999):
                    states_text = format_bit_states(row.bit_labels[key])
                    if states_text:
                        lines.append(f"bit{key}：{states_text}")
                row.meanings.setToolTip(
                    "按 bit 取值（逐位）：\n" + "\n".join(lines[:12]) + ("\n…" if len(lines) > 12 else "")
                    + "\n点击可在位域设置中编辑每个 bit 取 0 / 取 1 时的含义。"
                )
            else:
                row.meanings.setToolTip(
                    "已开启按 bit 取值：发送页可逐个勾选每个 bit 的值。\n"
                    "点击可在位域设置中分别填写每个 bit 取 0 / 取 1 时的含义。"
                )
        else:
            row.meanings.setText(self._summarize_value_map(row.value_map))
            if row.value_map:
                lines = [
                    f"{key} → {row.value_map[key]}"
                    for key in sorted(
                        row.value_map, key=lambda k: (0, int(k)) if k.lstrip("-").isdigit() else (1, k)
                    )
                ]
                row.meanings.setToolTip(
                    "已配置取值含义：\n" + "\n".join(lines[:12]) + ("\n…" if len(lines) > 12 else "")
                )
            else:
                row.meanings.setToolTip("点击以表格方式填写每个原始值对应的含义（如 0=待机、1=定位）。")

    def _apply_bitfield_result(self, row: _FieldRow, dialog: BitfieldDialog) -> None:
        if dialog.cleared:
            row.bit_offset = 0
            row.bit_width = 0
            row.per_bit = False
            row.bit_labels = {}
        else:
            row.bit_offset = dialog.bit_offset()
            row.bit_width = dialog.bit_width()
            row.per_bit = dialog.per_bit()
            row.bit_labels = dialog.bit_labels()
            dtype_key = dialog.dtype_key()
            idx = row.dtype.findData(dtype_key)
            if idx >= 0 and row.dtype.currentIndex() != idx:
                row.dtype.setCurrentIndex(idx)
        row.value_map = dialog.value_map()
        self._refresh_row_buttons(row)
        self._on_row_changed(row)

    def _apply_value_map_result(self, row: _FieldRow, dialog: ValueMapDialog) -> None:
        row.value_map = dialog.value_map()
        self._refresh_row_buttons(row)
        self._on_row_changed(row)

    def _edit_row_bitfield(self, row: _FieldRow) -> None:
        dialog = BitfieldDialog(
            row.name.text().strip(),
            row.label.text().strip(),
            row.bit_offset,
            row.bit_width,
            row.dtype.currentData() or "uint8",
            dict(row.value_map),
            self,
            per_bit=row.per_bit,
            bit_labels=clone_bit_labels(row.bit_labels),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._apply_bitfield_result(row, dialog)

    def _edit_row_meanings(self, row: _FieldRow) -> None:
        if row.bit_width > 0 and row.per_bit:
            self._edit_row_bitfield(row)
            return
        dialog = ValueMapDialog(
            row.name.text().strip(),
            row.label.text().strip(),
            row.dtype.currentData() or "uint8",
            row.bit_width,
            dict(row.value_map),
            self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._apply_value_map_result(row, dialog)

    @staticmethod
    def _initial_size_text(fd: FieldDef) -> str:
        return f"{int(fd.bit_width)}b" if fd.bit_width > 0 else str(fd.size)

    def _row_size_text(self, row: _FieldRow) -> str:
        if row.bit_width > 0:
            return f"{row.bit_width}b"
        dtype_key = row.dtype.currentData() or "float32"
        return str(DTYPE_INFO.get(dtype_key, {}).get("size", 0))

    def _on_row_dtype_changed(self, row: _FieldRow) -> None:
        if self._loading:
            return
        key = row.dtype.currentData() or "float32"
        row.dtype.setToolTip(str(DTYPE_INFO[key]["label"]))
        self._on_row_changed(row)

    def _rename_field_references(self, old_name: str, new_name: str) -> None:
        if not old_name or not new_name or old_name == new_name:
            return
        changed = False
        for group in self._repeat_groups:
            if old_name in group.field_names:
                group.field_names = [new_name if n == old_name else n for n in group.field_names]
                changed = True
        for cond in self._conditional_groups:
            if cond.controller == old_name:
                cond.controller = new_name
                changed = True
            if old_name in cond.field_names:
                cond.field_names = [new_name if n == old_name else n for n in cond.field_names]
                changed = True
        for sf in self._subframes:
            if sf.after_field == old_name:
                sf.after_field = new_name
                changed = True
        if changed:
            self._refresh_structure_tables()

    def _remove_field_references(self, name: str) -> None:
        removed_any = False
        kept_repeat: list[RepeatGroup] = []
        for group in self._repeat_groups:
            if name in group.field_names:
                removed_any = True
            else:
                kept_repeat.append(group)
        self._repeat_groups = kept_repeat
        kept_cond: list[ConditionalGroup] = []
        for cond in self._conditional_groups:
            if cond.controller == name:
                removed_any = True
                continue
            if name in cond.field_names:
                removed_any = True
                cond.field_names = [n for n in cond.field_names if n != name]
            if cond.field_names:
                kept_cond.append(cond)
            else:
                removed_any = True
        self._conditional_groups = kept_cond
        for sf in self._subframes:
            if sf.after_field == name:
                sf.after_field = ""
                removed_any = True
        if removed_any:
            self._refresh_structure_tables()
            self.notify.emit(f"已删除字段 {name}，相关的高级结构引用已自动调整", "info")

    def _on_row_changed(self, row: _FieldRow) -> None:
        if self._loading:
            return
        new_name = row.name.text().strip()
        if new_name and row.origin_name and new_name != row.origin_name:
            self._rename_field_references(row.origin_name, new_name)
            row.origin_name = new_name
        row.size.setText(self._row_size_text(row))
        self._preview()

    def _on_add_field(self) -> None:
        try:
            self._preview()
            self._validate_current_silent()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        fields = self._collect_fields_from_rows()
        if len(fields) >= 64:
            self.notify.emit("单帧字段数已达到上限 64", "warning")
            return
        existing = {f.name for f in fields}
        n = len(fields) + 1
        while f"field_{n}" in existing:
            n += 1
        fields.append(FieldDef(f"field_{n}", f"字段 {n}", "float32", 1.0, "", "none"))
        self.working.frames[self._current_index].fields = fields
        self._rebuild_field_table(fields)
        self._preview()
        self.field_table.scrollToBottom()
        if self._field_rows:
            self._field_rows[-1].name.setFocus()
            self._field_rows[-1].name.selectAll()

    def _on_add_bitfield_field(self) -> None:
        try:
            self._preview()
            self._validate_current_silent()
        except ProtocolError as exc:
            self._show_error(str(exc))
            return
        fields = self._collect_fields_from_rows()
        if len(fields) >= 64:
            self.notify.emit("单帧字段数已达到上限 64", "warning")
            return
        existing = {f.name for f in fields}
        n = len(fields) + 1
        while f"field_{n}" in existing:
            n += 1
        name = f"field_{n}"
        dialog = BitfieldDialog(name, f"字段 {n}", 0, 1, "uint8", {}, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        fields.append(
            FieldDef(
                name,
                f"字段 {n}",
                dialog.dtype_key(),
                1.0,
                "",
                "none",
                dialog.bit_offset(),
                dialog.bit_width(),
                dialog.value_map(),
                dialog.per_bit(),
                dialog.bit_labels(),
            )
        )
        self.working.frames[self._current_index].fields = fields
        self._rebuild_field_table(fields)
        self._preview()
        self.field_table.scrollToBottom()
        if self._field_rows:
            self._field_rows[-1].name.setFocus()
            self._field_rows[-1].name.selectAll()

    def _delete_field(self, index: int) -> None:
        fields = self._collect_fields_from_rows()
        if len(fields) <= 1:
            self.notify.emit("每帧至少需要一个内容字段", "warning")
            return
        if not 0 <= index < len(fields):
            return
        removed = fields.pop(index)
        self._remove_field_references(removed.name)
        self.working.frames[self._current_index].fields = fields
        self._rebuild_field_table(fields)
        self._preview()

    def _move_field(self, index: int, delta: int) -> None:
        fields = self._collect_fields_from_rows()
        target = index + delta
        if not (0 <= index < len(fields) and 0 <= target < len(fields)):
            return
        fields[index], fields[target] = fields[target], fields[index]
        self.working.frames[self._current_index].fields = fields
        self._rebuild_field_table(fields)
        self._preview()
