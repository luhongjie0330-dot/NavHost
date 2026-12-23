"""帧扩展结构配置对话框：重复组、条件字段与内嵌子帧。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from .models import (
    BYTEORDER_LABELS,
    CHECKSUM_INFO,
    CHECKSUM_SCOPE_LABELS,
    CONDITION_OPS,
    DTYPE_INFO,
    LENGTH_MODE_LABELS,
    MAX_CHANNELS,
    MAX_REPEAT_COUNT,
    ConditionalGroup,
    FieldDef,
    ProtocolError,
    RepeatGroup,
    SubFrameDef,
    parse_hex_bytes,
)
from .widgets import SectionOrderEditor


def _label_text(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-size: 11px; font-weight: 600;")
    return label


class RepeatGroupDialog(QDialog):
    """选择连续字段并设置循环次数。"""

    def __init__(
        self,
        fields: list[FieldDef],
        existing: RepeatGroup | None = None,
        used_names: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("重复组配置")
        self.resize(520, 560)
        self._fields = list(fields)
        self._used_names = set(used_names or ())
        self._result: RepeatGroup | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(
            QLabel("勾选需要循环出现的连续字段，并设置循环次数；字段在帧内容中按原顺序排列。")
        )

        form = QFormLayout()
        self.name_edit = QLineEdit(existing.name if existing else f"重复组{len(self._used_names) + 1}")
        form.addRow("组名称", self.name_edit)
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, MAX_REPEAT_COUNT)
        self.count_spin.setValue(int(existing.count) if existing else 2)
        self.count_spin.setSuffix(" 次")
        form.addRow("循环次数", self.count_spin)
        root.addLayout(form)

        root.addWidget(_label_text("包含字段（按帧字段顺序勾选，可按住 Ctrl 多选后批量勾选）"))
        self.list_widget = QListWidget()
        self.list_widget.setMinimumHeight(260)
        selected = set(existing.field_names if existing else [])
        for fd in self._fields:
            item = QListWidgetItem(f"{fd.display_name}  ·  {fd.dtype}" + (f"  [{fd.unit}]" if fd.unit else ""))
            item.setData(Qt.ItemDataRole.UserRole, fd.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if fd.name in selected else Qt.CheckState.Unchecked
            )
            self.list_widget.addItem(item)
        root.addWidget(self.list_widget, 1)

        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("font-size: 11px;")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)
        self.list_widget.itemChanged.connect(self._update_hint)
        self._update_hint()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _selected_names(self) -> list[str]:
        chosen: set[str] = set()
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                chosen.add(str(item.data(Qt.ItemDataRole.UserRole)))
        return [fd.name for fd in self._fields if fd.name in chosen]

    def _update_hint(self, *_args) -> None:
        names = self._selected_names()
        if not names:
            self.hint_label.setText("尚未选择字段")
            return
        indices = [i for i, fd in enumerate(self._fields) if fd.name in set(names)]
        contiguous = indices == list(range(indices[0], indices[-1] + 1))
        if contiguous:
            self.hint_label.setText(
                f"已选择 {len(names)} 个连续字段：{', '.join(names)}；共展开 {len(names) * self.count_spin.value()} 个字段值"
            )
        else:
            self.hint_label.setText("警告：当前选择的字段不连续，请勾选连续的一段字段")
        self.hint_label.setStyleSheet(
            "font-size: 11px;" if contiguous else "font-size: 11px; color: #FF6B7A;"
        )

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "重复组", "请填写组名称")
            return
        if name in self._used_names:
            QMessageBox.warning(self, "重复组", f"结构名称重复：{name}")
            return
        names = self._selected_names()
        if not names:
            QMessageBox.warning(self, "重复组", "请至少选择一个字段")
            return
        indices = [i for i, fd in enumerate(self._fields) if fd.name in set(names)]
        if indices != list(range(indices[0], indices[-1] + 1)):
            QMessageBox.warning(self, "重复组", "请选择连续的字段")
            return
        self._result = RepeatGroup(name=name, field_names=names, count=int(self.count_spin.value()))
        self.accept()

    def group(self) -> RepeatGroup | None:
        return self._result


class ConditionalGroupDialog(QDialog):
    """条件字段：控制字段满足条件时包含指定后续字段。"""

    def __init__(
        self,
        fields: list[FieldDef],
        existing: ConditionalGroup | None = None,
        used_names: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("条件字段配置")
        self.resize(540, 600)
        self._fields = list(fields)
        self._used_names = set(used_names or ())
        self._result: ConditionalGroup | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(
            QLabel("当控制字段的原始值满足条件时，帧内容中才包含勾选的后续字段；否则这些字段会被省略。")
        )

        form = QFormLayout()
        self.name_edit = QLineEdit(existing.name if existing else "条件组1")
        form.addRow("组名称", self.name_edit)
        self.controller_combo = QComboBox()
        for fd in self._fields:
            if fd.is_bitfield:
                continue
            self.controller_combo.addItem(fd.display_name, fd.name)
        if existing and existing.controller:
            idx = self.controller_combo.findData(existing.controller)
            if idx >= 0:
                self.controller_combo.setCurrentIndex(idx)
        form.addRow("控制字段", self.controller_combo)
        self.operator_combo = QComboBox()
        for key, label in CONDITION_OPS.items():
            self.operator_combo.addItem(f"{key} {label}", key)
        if existing and existing.operator in CONDITION_OPS:
            self.operator_combo.setCurrentIndex(self.operator_combo.findData(existing.operator))
        form.addRow("条件", self.operator_combo)
        self.value_spin = QSpinBox()
        self.value_spin.setRange(-2147483648, 2147483647)
        self.value_spin.setValue(int(existing.value) if existing else 1)
        form.addRow("比较原始值", self.value_spin)
        root.addLayout(form)
        self.value_spin.setToolTip("按控制字段的原始整数值进行比较（物理量 ÷ 比例因子）")

        root.addWidget(_label_text("条件成立时包含的后续字段"))
        self.list_widget = QListWidget()
        self.list_widget.setMinimumHeight(240)
        chosen = set(existing.field_names if existing else [])
        for fd in self._fields:
            if fd.is_bitfield:
                continue
            item = QListWidgetItem(fd.display_name)
            item.setData(Qt.ItemDataRole.UserRole, fd.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if fd.name in chosen else Qt.CheckState.Unchecked
            )
            self.list_widget.addItem(item)
        root.addWidget(self.list_widget, 1)

        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("font-size: 11px;")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)
        self.controller_combo.currentIndexChanged.connect(self._sync_targets)
        self.list_widget.itemChanged.connect(self._update_hint)
        self._sync_targets()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _controller_index(self) -> int:
        name = str(self.controller_combo.currentData() or "")
        for i, fd in enumerate(self._fields):
            if fd.name == name:
                return i
        return -1

    def _sync_targets(self, *_args) -> None:
        ctrl_index = self._controller_index()
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            name = str(item.data(Qt.ItemDataRole.UserRole))
            idx = next((i for i, fd in enumerate(self._fields) if fd.name == name), -1)
            allowed = idx > ctrl_index >= 0
            flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            if not allowed:
                flags &= ~Qt.ItemFlag.ItemIsEnabled
                item.setCheckState(Qt.CheckState.Unchecked)
            item.setFlags(flags)
        self._update_hint()

    def _selected_names(self) -> list[str]:
        chosen: set[str] = set()
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.checkState() == Qt.CheckState.Checked and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                chosen.add(str(item.data(Qt.ItemDataRole.UserRole)))
        return [fd.name for fd in self._fields if fd.name in chosen]

    def _update_hint(self, *_args) -> None:
        names = self._selected_names()
        self.hint_label.setText(
            f"已选择 {len(names)} 个被控字段：{', '.join(names)}" if names else "尚未选择被控字段"
        )

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "条件字段", "请填写组名称")
            return
        if name in self._used_names:
            QMessageBox.warning(self, "条件字段", f"结构名称重复：{name}")
            return
        controller = str(self.controller_combo.currentData() or "")
        if not controller:
            QMessageBox.warning(self, "条件字段", "请选择控制字段")
            return
        names = self._selected_names()
        if not names:
            QMessageBox.warning(self, "条件字段", "请至少选择一个被控字段")
            return
        self._result = ConditionalGroup(
            name=name,
            controller=controller,
            operator=str(self.operator_combo.currentData() or "=="),
            value=int(self.value_spin.value()),
            field_names=names,
        )
        self.accept()

    def group(self) -> ConditionalGroup | None:
        return self._result


def _parse_id_value(text: str, id_bytes: int) -> int:
    if id_bytes <= 0:
        return 0
    raw = text.strip()
    if not raw:
        raise ProtocolError("请填写子帧 ID")
    try:
        value = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
    except ValueError as exc:
        raise ProtocolError("子帧 ID 应为十进制整数或 0x 前缀的十六进制数") from exc
    if value < 0:
        raise ProtocolError("子帧 ID 不能为负数")
    if value >= 256 ** id_bytes:
        raise ProtocolError(f"子帧 ID 超出 {id_bytes} 字节范围")
    return value


class SubFrameDialog(QDialog):
    """配置内嵌子帧：插入位置、ID、帧长、校验与数据字段。"""

    def __init__(
        self,
        parent_fields: list[FieldDef],
        existing: SubFrameDef | None = None,
        used_names: set[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("子帧配置")
        self.resize(760, 720)
        self._parent_fields = list(parent_fields)
        self._used_names = set(used_names or ())
        self._result: SubFrameDef | None = None
        self._field_rows: list[dict[str, QWidget]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(
            QLabel("子帧嵌入在父帧内容中，可独立配置帧头、帧长、帧 ID、校验、帧尾与内部数据字段。")
        )

        form = QFormLayout()
        self.name_edit = QLineEdit(existing.name if existing else "子帧1")
        form.addRow("子帧名称", self.name_edit)
        self.position_combo = QComboBox()
        self.position_combo.addItem("父帧内容末尾", "")
        for fd in self._parent_fields:
            if not fd.is_bitfield:
                self.position_combo.addItem(f"字段「{fd.display_name}」之后", fd.name)
        if existing and existing.after_field:
            idx = self.position_combo.findData(existing.after_field)
            if idx >= 0:
                self.position_combo.setCurrentIndex(idx)
        form.addRow("插入位置", self.position_combo)
        self.byteorder_combo = QComboBox()
        for key, label in BYTEORDER_LABELS.items():
            self.byteorder_combo.addItem(label, key)
        if existing:
            self.byteorder_combo.setCurrentIndex(
                max(0, self.byteorder_combo.findData(existing.byteorder))
            )
        form.addRow("字节序", self.byteorder_combo)

        self.header_edit = QLineEdit(existing.header_hex if existing else "AA 55")
        self.header_edit.setPlaceholderText("如 AA 55，可留空")
        form.addRow("子帧帧头 HEX", self.header_edit)
        self.tail_edit = QLineEdit(existing.tail_hex if existing else "")
        self.tail_edit.setPlaceholderText("如 0D 0A，可留空")
        form.addRow("子帧帧尾 HEX", self.tail_edit)

        self.length_spin = QSpinBox()
        self.length_spin.setRange(0, 4)
        self.length_spin.setSuffix(" 字节")
        self.length_spin.setValue(int(existing.length_bytes) if existing else 2)
        form.addRow("帧长字段字节数", self.length_spin)
        self.length_mode_combo = QComboBox()
        for key, label in LENGTH_MODE_LABELS.items():
            self.length_mode_combo.addItem(label, key)
        if existing:
            mode = existing.length_mode if existing.length_mode in LENGTH_MODE_LABELS else "payload"
            self.length_mode_combo.setCurrentIndex(self.length_mode_combo.findData(mode))
        form.addRow("帧长口径", self.length_mode_combo)

        self.id_bytes_spin = QSpinBox()
        self.id_bytes_spin.setRange(0, 4)
        self.id_bytes_spin.setSuffix(" 字节")
        self.id_bytes_spin.setValue(int(existing.id_bytes) if existing else 1)
        form.addRow("子帧 ID 字节数", self.id_bytes_spin)
        self.id_edit = QLineEdit()
        if existing and existing.id_bytes > 0:
            self.id_edit.setText(f"0x{existing.id_value:0{existing.id_bytes * 2}X}")
        else:
            self.id_edit.setText("0x11")
        form.addRow("子帧 ID 值", self.id_edit)
        self.checksum_combo = QComboBox()
        for key, info in CHECKSUM_INFO.items():
            self.checksum_combo.addItem(str(info["label"]), key)
        if existing:
            self.checksum_combo.setCurrentIndex(
                max(0, self.checksum_combo.findData(existing.checksum_algo))
            )
        else:
            self.checksum_combo.setCurrentIndex(max(0, self.checksum_combo.findData("sum8")))
        form.addRow("校验算法", self.checksum_combo)
        self.checksum_scope_combo = QComboBox()
        for key, label in CHECKSUM_SCOPE_LABELS.items():
            self.checksum_scope_combo.addItem(label, key)
        if existing:
            self.checksum_scope_combo.setCurrentIndex(
                max(0, self.checksum_scope_combo.findData(existing.checksum_scope))
            )
        form.addRow("校验范围", self.checksum_scope_combo)
        root.addLayout(form)

        root.addWidget(
            _label_text("子帧结构顺序（帧头固定首位，其余部分选中后可左右移动）")
        )
        self.order_editor = SectionOrderEditor()
        if existing:
            self.order_editor.set_order(existing.effective_section_order())
        root.addWidget(self.order_editor)

        field_head = QHBoxLayout()
        field_head.addWidget(_label_text("子帧数据字段"))
        field_head.addStretch(1)
        btn_add = QPushButton("+ 添加字段")
        btn_add.setObjectName("Small")
        btn_add.clicked.connect(lambda: self._add_field_row())
        field_head.addWidget(btn_add)
        root.addLayout(field_head)

        self.fields_table = QTableWidget(0, 6)
        self.fields_table.setHorizontalHeaderLabels(
            ["字段名", "含义", "类型", "比例因子", "单位", "操作"]
        )
        self.fields_table.verticalHeader().setVisible(False)
        self.fields_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.fields_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 120), (2, 130), (3, 90), (4, 60), (5, 62)):
            self.fields_table.setColumnWidth(col, width)
        root.addWidget(self.fields_table, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        if existing and existing.fields:
            for fd in existing.fields:
                self._add_field_row(fd)
        else:
            self._add_field_row(FieldDef("data", "数据", dtype="uint8"))

    def _add_field_row(self, fd: FieldDef | None = None) -> None:
        row = self.fields_table.rowCount()
        self.fields_table.insertRow(row)
        fd = fd or FieldDef(f"field{row + 1}", f"字段{row + 1}", dtype="uint8")
        name_edit = QLineEdit(fd.name)
        label_edit = QLineEdit(fd.label)
        dtype_combo = QComboBox()
        for key, info in DTYPE_INFO.items():
            dtype_combo.addItem(str(info["label"]), key)
        dtype_combo.setCurrentIndex(max(0, dtype_combo.findData(fd.dtype)))
        scale_spin = QDoubleSpinBox()
        scale_spin.setRange(0.000000001, 1000000.0)
        scale_spin.setDecimals(9)
        scale_spin.setValue(float(fd.scale))
        unit_edit = QLineEdit(fd.unit)
        remove = QPushButton("删除")
        remove.setObjectName("Small")
        remove.clicked.connect(lambda _=False, w=name_edit: self._remove_field_row(w))
        self.fields_table.setCellWidget(row, 0, name_edit)
        self.fields_table.setCellWidget(row, 1, label_edit)
        self.fields_table.setCellWidget(row, 2, dtype_combo)
        self.fields_table.setCellWidget(row, 3, scale_spin)
        self.fields_table.setCellWidget(row, 4, unit_edit)
        self.fields_table.setCellWidget(row, 5, remove)
        self._field_rows.append(
            {
                "name": name_edit,
                "label": label_edit,
                "dtype": dtype_combo,
                "scale": scale_spin,
                "unit": unit_edit,
            }
        )

    def _remove_field_row(self, name_widget: QLineEdit) -> None:
        for idx, widgets in enumerate(self._field_rows):
            if widgets["name"] is name_widget:
                self._field_rows.pop(idx)
                self.fields_table.removeRow(idx)
                return

    def _collect_fields(self) -> list[FieldDef]:
        fields: list[FieldDef] = []
        for widgets in self._field_rows:
            fields.append(
                FieldDef(
                    name=widgets["name"].text().strip(),
                    label=widgets["label"].text().strip(),
                    dtype=widgets["dtype"].currentData() or "uint8",
                    scale=float(widgets["scale"].value()),
                    unit=widgets["unit"].text().strip(),
                )
            )
        return fields

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "子帧配置", "请填写子帧名称")
            return
        if name in self._used_names:
            QMessageBox.warning(self, "子帧配置", f"结构名称重复：{name}")
            return
        try:
            parse_hex_bytes(self.header_edit.text())
            parse_hex_bytes(self.tail_edit.text())
            id_value = _parse_id_value(self.id_edit.text(), int(self.id_bytes_spin.value()))
        except ProtocolError as exc:
            QMessageBox.warning(self, "子帧配置", str(exc))
            return
        fields = self._collect_fields()
        if not fields:
            QMessageBox.warning(self, "子帧配置", "子帧至少需要一个数据字段")
            return
        if any(not fd.name for fd in fields):
            QMessageBox.warning(self, "子帧配置", "子帧字段名不能为空")
            return
        if len({fd.name for fd in fields}) != len(fields):
            QMessageBox.warning(self, "子帧配置", "子帧字段名不能重复")
            return
        checksum_algo = str(self.checksum_combo.currentData() or "none")
        self._result = SubFrameDef(
            name=name,
            after_field=str(self.position_combo.currentData() or ""),
            byteorder=str(self.byteorder_combo.currentData() or "little"),
            header_hex=self.header_edit.text().strip(),
            length_bytes=int(self.length_spin.value()),
            length_mode=str(self.length_mode_combo.currentData() or "payload"),
            id_bytes=int(self.id_bytes_spin.value()),
            id_value=id_value,
            checksum_algo=checksum_algo,
            checksum_scope=str(self.checksum_scope_combo.currentData() or "payload"),
            tail_hex=self.tail_edit.text().strip(),
            fields=fields,
            length_parts=None,
            checksum_parts=None,
            section_order=self.order_editor.order(),
        )
        self.accept()

    def subframe(self) -> SubFrameDef | None:
        return self._result
