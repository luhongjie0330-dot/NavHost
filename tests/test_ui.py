"""界面集成测试：离屏创建主窗口、演示连接、解析展示、组帧下发与协议应用。"""
from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from navhost.demo import make_demo_protocol
from navhost.detail import FrameDetailWidget
from navhost.main_window import DEMO_DATA, MainWindow, SerialSettingsDialog
from navhost.models import (
    ConditionalGroup,
    FieldDef,
    FrameDef,
    ProtocolDef,
    RepeatGroup,
    SubFrameDef,
    repeat_value_key,
    subframe_value_key,
)
from navhost.protocol import decode_single_frame, encode_frame
from navhost.serial_worker import SerialSettings
from navhost.structure_dialogs import (
    ConditionalGroupDialog,
    RepeatGroupDialog,
    SubFrameDialog,
)
from navhost.theme import apply_theme


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


@pytest.fixture
def window(qapp, tmp_path):
    win = MainWindow(profiles_dir=tmp_path / "profiles")
    win.show()
    _pump(120)
    yield win
    win.close()
    _pump(60)


def _pump(ms: int) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def test_initial_state_populates_protocol_editor(window):
    protocol = window.protocol
    assert [f.name for f in protocol.frames] == ["定位遥测帧", "姿态辅助帧", "控制指令帧"]
    editor = window.protocol_page
    assert editor.working.name == protocol.name
    assert [f.name for f in editor.working.frames] == [f.name for f in protocol.frames]
    assert editor.name_edit.text() == "定位遥测帧"
    assert editor.header_edit.text() == "AA 55"
    assert editor.field_table.rowCount() == 9
    assert editor.protocol_name_edit.text() == "导航演示协议"
    assert window.send_page.frame_combo.count() == 1
    assert not window.connected


def test_demo_connection_feeds_all_pages(window):
    window._toggle_connection()
    _pump(700)
    assert window.connected
    assert window.demo_mode
    assert len(window.records) >= 3
    assert len(window.analyzer.samples) >= 3
    metrics = window.analyzer.metrics()
    assert metrics.with_ref >= 3
    assert metrics.rms_h is not None and metrics.rms_h >= 0

    assert window.frames_page.table.rowCount() >= 3
    assert window.records_page.table.rowCount() >= 3
    assert window.frames_page.table.item(0, 3).text() in ("41", "19")
    assert window.frames_page.filter_combo.count() == 4  # 全部帧 + 2 个接收帧 + 1 个发送帧
    assert window.records_page.filter_combo.count() == 4

    # 总览页流列表与统计卡片已刷新
    assert window.overview_page.stat_total._value.text().replace(",", "").isdigit()
    assert int(window.overview_page.stat_total._value.text().replace(",", "")) >= 3
    visible_stream = [lbl for lbl in window.overview_page.stream_labels if lbl.isVisible()]
    assert visible_stream
    assert "RX" in visible_stream[0].text()
    assert window.overview_page.traj_actual.getData()[0] is not None

    # 切到帧解析页并选中首行 → 详情表填充
    window._switch_page(1)
    _pump(60)
    window.frames_page.table.selectRow(0)
    _pump(40)
    assert window.frames_page.detail.table.rowCount() == 9
    assert window.frames_page.detail.title_label.text() == "定位遥测帧"

    window._toggle_connection()
    _pump(150)
    assert not window.connected


def test_send_frame_encodes_and_records(window):
    window._toggle_connection()
    _pump(260)
    send = window.send_page
    assert send.btn_send.isEnabled()
    window._switch_page(2)
    _pump(60)
    assert "mode" in send._edits and "rate" in send._edits and "mark" in send._edits
    send._edits["mode"].setValue(2)
    send._edits["rate"].setValue(5.0)  # 物理值 5 Hz → 原始值 50
    send._edits["mark"].setValue(1234)
    _pump(40)
    assert send._valid
    before = len(window.records)
    before_tx = sum(1 for r in window.records if r.direction == "tx")
    send._do_send()
    _pump(60)
    assert send.sent_table.rowCount() == 1
    tx_records = [r for r in window.records if r.direction == "tx"]
    assert len(tx_records) == before_tx + 1
    assert len(window.records) >= before + 1
    tx = tx_records[-1]
    assert tx.frame_name == "控制指令帧"
    assert tx.values["mode"] == 2.0
    assert tx.values["rate"] == pytest.approx(5.0)
    assert tx.values["mark"] == 1234.0
    assert tx.raw_hex.startswith("AA 55 07 00 10 02")
    # TX 帧同样进入解析帧列表与记录页
    assert window.frames_page.table.rowCount() >= 1
    assert window.records_page.table.rowCount() >= 1
    window._toggle_connection()
    _pump(80)


def test_protocol_apply_resets_and_takes_effect(window):
    editor = window.protocol_page
    editor.name_edit.setText("修改后的定位帧")
    _pump(30)
    editor._on_apply_clicked()
    _pump(80)
    assert window.protocol.frames[0].name == "修改后的定位帧"
    assert window.overview_page.traj_actual.getData()[0] is None
    assert len(window.records) == 0
    assert window.frames_page.table.rowCount() == 0
    assert editor.working.frames[0].name == "修改后的定位帧"
    # 演示连接后数据仍能被新协议解析
    window._toggle_connection()
    _pump(360)
    assert len(window.analyzer.samples) >= 1
    assert window.records[0].frame_name == "修改后的定位帧"
    window._toggle_connection()
    _pump(80)


def test_serial_settings_dialog_values(qapp):
    dialog = SerialSettingsDialog(SerialSettings(port="COM3", baudrate=57600, bytesize=8))
    assert dialog.settings().baudrate == 57600
    assert dialog.settings().port == "COM3"
    dialog._select_data(dialog.bytesize_combo, 7)
    dialog._select_data(dialog.parity_combo, "E")
    dialog._select_data(dialog.stopbits_combo, 2.0)
    dialog._select_data(dialog.flow_combo, "rtscts")
    s = dialog.settings()
    assert s.bytesize == 7
    assert s.parity == "E"
    assert s.stopbits == 2.0
    assert s.flow == "rtscts"
    dialog.close()


def test_protocol_editor_part_chips_and_bitfield_rows(window):
    editor = window.protocol_page
    frame = editor._collect_frame_from_widgets()
    assert frame.effective_length_parts() == ["payload"]
    assert "帧内容" in editor.length_hint.text()

    # 勾选帧长包含校验、取消帧头：帧长提示与收集结果同步变化
    editor.length_parts_group.set_parts(["header", "length", "id", "payload", "checksum", "tail"])
    editor.length_parts_group.changed.emit()
    frame = editor._collect_frame_from_widgets()
    assert frame.effective_length_parts() == ["header", "length", "id", "payload", "checksum", "tail"]
    assert frame.length_value() == frame.frame_size
    assert "帧尾" in editor.length_hint.text()

    # 校验范围包含校验自身 → 提示 0x00 占位
    editor.checksum_parts_group.set_parts(["payload", "checksum"])
    editor.checksum_parts_group.changed.emit()
    frame = editor._collect_frame_from_widgets()
    assert frame.effective_checksum_parts() == ["payload", "checksum"]
    assert "0x00 占位" in editor.checksum_hint.text()

    # 追加一个位域字段，通过可视化位域对话框设置起始位/位宽与取值含义
    from PySide6.QtWidgets import QDialog

    from navhost.field_dialogs import BitfieldDialog, ValueMapDialog

    editor._on_add_field()
    row = editor._field_rows[-1]
    row.name.setText("mode")
    row.label.setText("工作模式")
    row.dtype.setCurrentIndex(row.dtype.findData("uint8"))
    _pump(20)
    assert row.bits.text() == "普通字段"

    dlg = BitfieldDialog("mode", "工作模式", 0, 0, "uint8", {}, editor)
    assert dlg.meanings.row_count() == 2  # 1 位字段默认给出 0、1 两行
    dlg.width_spin.setValue(2)
    _pump(10)
    raw_edit = dlg.meanings.table.cellWidget(0, 0)
    meaning0 = dlg.meanings.table.cellWidget(0, 1)
    meaning1 = dlg.meanings.table.cellWidget(1, 1)
    assert raw_edit.text() == "0"
    meaning0.setText("待机")
    meaning1.setText("定位")
    dlg.accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    editor._apply_bitfield_result(row, dlg)
    _pump(20)
    assert row.bit_width == 2 and row.bit_offset == 0
    assert row.bits.text() == "位0起·2位"
    assert "0=待机" in row.meanings.text()
    assert row.size.text() == "2b"
    edited = editor._collect_frame_from_widgets()
    fd = next(f for f in edited.fields if f.name == "mode")
    assert (fd.bit_offset, fd.bit_width) == (0, 2)
    assert fd.value_map == {"0": "待机", "1": "定位"}

    # 取值含义对话框：表格化编辑，留空含义的行忽略
    vdlg = ValueMapDialog("mode", "工作模式", "uint8", 2, {"0": "待机", "1": "定位"}, editor)
    vdlg.meanings.add_row(3, "")
    vdlg.meanings.add_row(2, "定向")
    vdlg.accept()
    assert vdlg.result() == QDialog.DialogCode.Accepted
    editor._apply_value_map_result(row, vdlg)
    _pump(20)
    assert row.value_map == {"0": "待机", "1": "定位", "2": "定向"}

    # 位域错误（浮点字段填位域）会展示在预览错误提示中
    row.dtype.setCurrentIndex(row.dtype.findData("float32"))
    _pump(20)
    assert not editor.preview_error.isHidden()
    assert "浮点" in editor.preview_error.text()
    row.dtype.setCurrentIndex(row.dtype.findData("uint8"))
    _pump(20)
    assert editor.preview_error.isHidden()


def test_bitfield_detail_and_send_meaning(qapp):
    from navhost.detail import FrameDetailWidget
    from navhost.protocol import decode_single_frame, encode_frame
    from navhost.send_page import SendPage

    tx_frame = FrameDef(
        name="位域控制帧",
        direction="tx",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[
            FieldDef("mode", "工作模式", "uint8", 1.0, "", "none", 0, 2, {"0": "待机", "1": "定位"}),
            FieldDef("level", "等级", "uint8", 1.0, "", "none", 2, 6),
        ],
    )
    rx_frame = FrameDef(
        name="位域状态帧",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[
            FieldDef("mode", "工作模式", "uint8", 1.0, "", "none", 0, 2, {"0": "待机", "1": "定位"}),
            FieldDef("level", "等级", "uint8", 1.0, "", "none", 2, 6),
        ],
    )
    proto = ProtocolDef("位域测试协议", "", [rx_frame, tx_frame])
    proto.validate()

    send = SendPage()
    send.set_protocol(proto)
    assert send.frame_combo.count() == 1
    assert send._edits["mode"].maximum() == 3
    send._edits["mode"].setValue(1)
    _pump(20)
    assert "定位" in send._meaning_labels["mode"].text()

    detail = FrameDetailWidget()
    raw = encode_frame(rx_frame, {"mode": 1, "level": 5})
    result = decode_single_frame(proto, raw)
    detail.set_result(result)
    _pump(20)
    assert detail.table.rowCount() == 2
    assert detail.table.item(0, 5).text() == "定位"
    assert "位域" in detail.table.item(0, 5).toolTip()
    assert detail.table.item(1, 5).text() == "位域 2+6"
    send.close()
    detail.close()


def test_protocol_editor_section_order_controls(window):
    editor = window.protocol_page
    order_editor = editor.order_editor
    assert order_editor.order() == ["header", "length", "id", "payload", "checksum", "tail"]
    assert not order_editor._buttons["header"].isEnabled()

    # 选中内容并左移两次：帧头, 内容, 帧长, 帧 ID, 校验, 帧尾；帧头保持首位
    order_editor._select("payload")
    order_editor._move(-1)
    order_editor._move(-1)
    order_editor._move(-1)
    assert order_editor.order() == ["header", "payload", "length", "id", "checksum", "tail"]
    editor._preview()
    frame = editor._collect_frame_from_widgets()
    assert frame.effective_section_order() == order_editor.order()
    from navhost.protocol import frame_layout_segments

    segments = [seg[0] for seg in frame_layout_segments(frame)]
    assert segments[:3] == ["header", "payload", "length"]

    # 顺序变化后仍可正常保存/应用，布局条顺序同步
    editor._on_add_field()
    _pump(20)
    order_editor._reset()
    _pump(20)
    assert order_editor.order() == ["header", "length", "id", "payload", "checksum", "tail"]


def test_bitfield_dialog_visual_controls_and_clear(qapp):
    from PySide6.QtWidgets import QDialog

    from navhost.field_dialogs import (
        BitfieldDialog,
        ValueMapDialog,
        ValueMeaningsEditor,
        dtype_for_bits,
        raw_limits,
    )
    from navhost.models import ProtocolError

    assert raw_limits("uint8", 3) == (0, 7)
    assert raw_limits("int8", 3) == (-4, 3)
    assert raw_limits("uint16") == (0, 65535)
    assert dtype_for_bits(False, 12) == "uint16"
    assert dtype_for_bits(True, 4) == "int8"

    meanings = ValueMeaningsEditor()
    meanings.set_range(0, 3)
    meanings.add_row("5", "越界")
    with pytest.raises(ProtocolError, match="超出"):
        meanings.values()
    meanings.set_values({"0": "关", "1": "开"})
    meanings.add_row("1", "重复")
    with pytest.raises(ProtocolError, match="重复"):
        meanings.values()

    # 新建位域：点击位格选择起始位，快速位宽，带符号
    dlg = BitfieldDialog("mode", "模式", 0, 0, "uint8", {}, None)
    assert dlg.meanings.row_count() == 2
    dlg._on_bit_clicked(4)
    assert (dlg.bit_offset(), dlg.bit_width()) == (4, 1)
    dlg._apply_width(4)
    assert (dlg.bit_offset(), dlg.bit_width()) == (4, 4)
    dlg.sign_combo.setCurrentIndex(1)
    assert "-8 ~ 7" in dlg.range_hint.text()
    dlg.meanings.table.cellWidget(0, 1).setText("关")
    dlg.meanings.table.cellWidget(1, 1).setText("开")
    dlg.accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.dtype_key() == "int8"
    assert dlg.value_map() == {"0": "关", "1": "开"}

    # 位宽与起始位互相约束在 64 位以内
    dlg2 = BitfieldDialog("x", "X", 60, 4, "uint8", {"0": "停"}, None)
    dlg2._on_bit_clicked(63)
    assert (dlg2.bit_offset(), dlg2.bit_width()) == (63, 1)
    dlg2.width_spin.setValue(9)
    assert dlg2.bit_offset() + dlg2.bit_width() <= 64

    # 清除位域 → 恢复普通字段，同时保留取值含义
    dlg2._on_clear()
    assert dlg2.cleared and dlg2.bit_width() == 0
    assert dlg2.result() == QDialog.DialogCode.Accepted
    assert dlg2.value_map() == {"0": "停"}

    # 1 位位域的含义对话框默认给出 0、1 两行
    vd = ValueMapDialog("flag", "开关", "uint8", 1, {}, None)
    assert vd.meanings.row_count() == 2
    vd.meanings.table.cellWidget(0, 1).setText("关闭")
    vd.meanings.table.cellWidget(1, 1).setText("开启")
    vd.accept()
    assert vd.value_map() == {"0": "关闭", "1": "开启"}


def test_value_map_decimal_hex_selector(qapp):
    from navhost.field_dialogs import BitfieldDialog, ValueMapDialog, ValueMeaningsEditor
    from navhost.models import ProtocolError

    def raw_texts(editor):
        return [editor.table.cellWidget(row, 0).text() for row in range(editor.table.rowCount())]

    editor = ValueMeaningsEditor()
    editor.set_range(0, 255)
    editor.set_values({"0": "待机", "10": "定向"})
    assert raw_texts(editor) == ["0", "10"]
    editor.set_base(16)
    assert editor.base() == 16
    assert editor.table.horizontalHeaderItem(0).text() == "原始值 (HEX)"
    assert raw_texts(editor) == ["0x0", "0xA"]
    assert "0x0 ~ 0xFF" in editor.range_label.text()
    editor.set_base(10)
    assert raw_texts(editor) == ["0", "10"]
    assert editor.table.horizontalHeaderItem(0).text() == "原始值"

    # 有符号字段：支持 -0x3 写法，也支持直接输入补码 0xFD
    signed = ValueMeaningsEditor()
    signed.set_range(-128, 127)
    signed.set_base(16)
    signed.add_row("0xFD", "补码")
    signed.add_row("-0x2", "负二")
    signed.add_row("0x7F", "最大")
    assert signed.values() == {"-3": "补码", "-2": "负二", "127": "最大"}
    assert "-0x80 ~ 0x7F" in signed.range_label.text()

    bad_hex = ValueMeaningsEditor()
    bad_hex.set_range(0, 255)
    bad_hex.set_base(16)
    bad_hex.add_row("0xZZ", "坏")
    with pytest.raises(ProtocolError, match="不是十六进制整数"):
        bad_hex.values()
    bad_dec = ValueMeaningsEditor()
    bad_dec.set_range(0, 255)
    bad_dec.add_row("2", "坏")
    bad_dec.table.cellWidget(0, 0).setText("0x2")
    with pytest.raises(ProtocolError, match="不是十进制整数"):
        bad_dec.values()

    # 取值含义对话框：默认十进制，可切换十六进制，保存仍为十进制原始值键
    vd = ValueMapDialog("mode", "工作模式", "uint8", 0, {"0": "待机", "10": "定向", "255": "最大"}, None)
    assert vd.meanings.base() == 10
    assert raw_texts(vd.meanings) == ["0", "10", "255"]
    vd.base_segments.set_current(1)
    vd.base_segments.changed.emit(1)
    assert vd.meanings.base() == 16
    assert raw_texts(vd.meanings) == ["0x0", "0xA", "0xFF"]
    assert "原始值范围 0x0 ~ 0xFF" in vd.intro_label.text()
    assert "0x0A → 定向" in vd.intro_label.text()
    vd.meanings.add_row()
    assert raw_texts(vd.meanings)[-1] == "0x1"
    vd.meanings.table.cellWidget(3, 1).setText("一")
    vd.accept()
    assert vd.value_map() == {"0": "待机", "1": "一", "10": "定向", "255": "最大"}

    # 十六进制 ↔ 十进制来回切换不改变含义；补码写法可解析回负原始值
    vd2 = ValueMapDialog("temp", "温度", "int8", 0, {"-3": "负三"}, None)
    vd2.base_segments.set_current(1)
    vd2.base_segments.changed.emit(1)
    assert raw_texts(vd2.meanings) == ["-0x3"]
    vd2.meanings.table.cellWidget(0, 0).setText("0xFD")
    vd2.base_segments.set_current(0)
    vd2.base_segments.changed.emit(0)
    assert raw_texts(vd2.meanings) == ["-3"]
    vd2.accept()
    assert vd2.value_map() == {"-3": "负三"}

    # 位域对话框中的取值含义编辑同样支持进制切换
    bd = BitfieldDialog("mode", "工作模式", 0, 2, "uint8", {"0": "待机", "2": "定向"}, None)
    bd.base_segments.set_current(1)
    bd.base_segments.changed.emit(1)
    assert bd.meanings.base() == 16
    assert raw_texts(bd.meanings) == ["0x0", "0x2"]
    assert "0x0 ~ 0x3" in bd.range_hint.text()
    bd.base_segments.set_current(0)
    bd.base_segments.changed.emit(0)
    assert raw_texts(bd.meanings) == ["0", "2"]
    assert "0 ~ 3" in bd.range_hint.text()


def test_field_table_controls_not_truncated(window):
    editor = window.protocol_page
    _pump(80)
    assert editor.field_table.columnWidth(2) >= 90
    assert editor.field_table.columnWidth(3) >= 90
    assert editor.field_table.columnWidth(5) >= 122
    for row in editor._field_rows:
        assert row.dtype.width() >= row.dtype.sizeHint().width(), row.dtype.currentText()
        assert row.role.width() >= row.role.sizeHint().width(), row.role.currentText()
        # 9 位小数的比例因子（如 0.000000100）要能完整显示
        spin = row.scale
        need = spin.fontMetrics().horizontalAdvance(spin.text()) + 16
        assert spin.width() >= need, spin.text()


def test_detail_raw_value_column_fits_long_numbers(qapp):
    from navhost.detail import FrameDetailWidget
    from navhost.models import FrameDef
    from navhost.protocol import FieldValue, ParseResult

    result = ParseResult(
        timestamp=0.0,
        frame_name="测试帧",
        direction="recv",
        frame_id=1,
        raw=b"\x00",
        field_values=[
            FieldValue(
                name="big_raw",
                label="长原始值",
                value=-123456789012345.0,
                raw_value=-123456789012345.0,
                unit="",
                dtype="int64",
                meaning="0=待机, 1=定位",
            )
        ],
        frame=FrameDef(name="测试帧"),
    )
    detail = FrameDetailWidget()
    detail.resize(560, 420)
    detail.show()
    detail.set_result(result)
    _pump(60)
    try:
        text = detail.table.item(0, 4).text()
        assert text == "-123456789012345"
        need = detail.table.fontMetrics().horizontalAdvance(text) + 24
        assert detail.table.columnWidth(4) >= need
        # 面板较窄时原始值列不被压缩，物理值列保留最小宽度（超出部分横向滚动查看）
        assert detail.table.columnWidth(2) >= 82
        assert text in detail.table.item(0, 4).toolTip()
    finally:
        detail.close()


def test_add_bitfield_field_button_and_apply(window, monkeypatch):
    from PySide6.QtWidgets import QDialog

    import navhost.field_dialogs as fd

    editor = window.protocol_page
    before = editor.field_table.rowCount()

    def fake_exec(self):
        self._on_bit_clicked(2)
        self._apply_width(2)
        self.meanings.table.cellWidget(0, 1).setText("关")
        self.meanings.table.cellWidget(1, 1).setText("开")
        self.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(fd.BitfieldDialog, "exec", fake_exec)
    editor._on_add_bitfield_field()
    _pump(30)
    assert editor.field_table.rowCount() == before + 1
    row = editor._field_rows[-1]
    assert (row.bit_offset, row.bit_width) == (2, 2)
    assert row.bits.text() == "位2起·2位"
    assert row.dtype.currentData() == "uint8"
    assert row.value_map == {"0": "关", "1": "开"}
    fields = editor._collect_fields_from_rows()
    assert fields[-1].bit_offset == 2 and fields[-1].bit_width == 2
    assert fields[-1].value_map == {"0": "关", "1": "开"}


def test_frames_page_live_field_values(qapp):
    from navhost.frames_page import FramesPage
    from navhost.protocol import decode_single_frame, encode_frame

    frame_a = FrameDef(
        name="帧A",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=1,
        id_value=1,
        checksum_algo="none",
        tail_hex="",
        fields=[FieldDef("va", "值A", "uint8")],
    )
    frame_b = FrameDef(
        name="帧B",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=1,
        id_value=2,
        checksum_algo="none",
        tail_hex="",
        fields=[FieldDef("vb", "值B", "uint8")],
    )
    proto = ProtocolDef("实时协议", "", [frame_a, frame_b])
    proto.validate()
    page = FramesPage()
    page.set_protocol(proto)
    assert page.live_combo.count() == 3
    assert page.live_combo.itemData(0) is None
    assert page._live_mode and page.detail_state_label.text().startswith("实时更新中")

    def show(result):
        page.add_frame(result)
        _pump(10)

    a1 = decode_single_frame(proto, encode_frame(frame_a, {"va": 11}))
    b1 = decode_single_frame(proto, encode_frame(frame_b, {"vb": 22}))
    show(a1)
    assert page.detail.title_label.text() == "帧A"
    assert page.detail.table.item(0, 2).text() == "11"
    # 未选中任何行时也会自动显示最新帧字段值
    show(b1)
    assert page.detail.title_label.text() == "帧B"
    assert page.detail.table.item(0, 2).text() == "22"

    # 选择只实时监视「帧B」：后续帧A不影响详情，新的帧B实时刷新
    idx_b = next(
        i
        for i in range(page.live_combo.count())
        if page.live_combo.itemData(i) == ("recv", "帧B")
    )
    assert idx_b > 0
    page.live_combo.setCurrentIndex(idx_b)
    _pump(10)
    assert page._live_key == ("recv", "帧B")
    assert page.detail.table.item(0, 2).text() == "22"
    show(decode_single_frame(proto, encode_frame(frame_a, {"va": 12})))
    assert page.detail.title_label.text() == "帧B"
    assert page.detail.table.item(0, 2).text() == "22"
    show(decode_single_frame(proto, encode_frame(frame_b, {"vb": 33})))
    assert page.detail.table.item(0, 2).text() == "33"

    # 选择某条历史记录：暂停实时显示该帧字段；新帧到达不覆盖
    page.table.selectRow(0)  # 第一条是帧A va=11
    _pump(10)
    assert not page._live_mode
    assert "实时已暂停" in page.detail_state_label.text()
    assert not page.btn_resume_live.isHidden()
    assert page.detail.title_label.text() == "帧A"
    assert page.detail.table.item(0, 2).text() == "11"
    show(decode_single_frame(proto, encode_frame(frame_b, {"vb": 44})))
    assert page.detail.title_label.text() == "帧A"
    assert page.detail.table.item(0, 2).text() == "11"

    # 回到实时：恢复所选帧类型（帧B）的最新字段值
    page._resume_live()
    _pump(10)
    assert page._live_mode
    assert page.btn_resume_live.isHidden()
    assert page.detail.title_label.text() == "帧B"
    assert page.detail.table.item(0, 2).text() == "44"
    show(decode_single_frame(proto, encode_frame(frame_b, {"vb": 55})))
    assert page.detail.table.item(0, 2).text() == "55"

    # 清空后等待数据提示；选择无数据的帧类型也显示等待提示
    page.clear()
    assert not page.detail.empty_label.isHidden()
    assert page.detail._result is None
    assert "等待" in page.detail.empty_label.text()
    page.live_combo.setCurrentIndex(0)
    _pump(10)
    assert "等待实时帧数据" in page.detail.empty_label.text()
    page.close()


def test_per_bit_dialog_and_protocol_page_collection(window):
    from PySide6.QtWidgets import QDialog

    from navhost.field_dialogs import BitfieldDialog

    editor = window.protocol_page
    editor._on_add_field()
    row = editor._field_rows[-1]
    row.name.setText("flags")
    row.label.setText("控制位")
    row.dtype.setCurrentIndex(row.dtype.findData("uint8"))
    _pump(20)

    dlg = BitfieldDialog("flags", "控制位", 0, 0, "uint8", {}, editor)
    dlg.width_spin.setValue(4)
    _pump(10)
    assert not dlg.per_bit()
    assert not dlg.meanings.isHidden()
    assert dlg.per_bit_editor.isHidden()

    dlg.per_bit_check.setChecked(True)
    _pump(10)
    assert dlg.per_bit_editor.table.rowCount() == 4
    assert dlg.per_bit_editor.table.columnCount() == 3
    assert dlg.per_bit_editor.table.horizontalHeaderItem(1).text().startswith("取 0")
    assert dlg.per_bit_editor.table.horizontalHeaderItem(2).text().startswith("取 1")
    assert dlg.meanings.isHidden()
    assert not dlg.per_bit_editor.isHidden()
    dlg.per_bit_editor._zero_edits[0].setText("未使能")
    dlg.per_bit_editor._one_edits[0].setText("使能")
    dlg.per_bit_editor._zero_edits[2].setText("空闲")
    dlg.per_bit_editor._one_edits[2].setText("定位")
    expected_labels = {
        "0": {"0": "未使能", "1": "使能"},
        "2": {"0": "空闲", "1": "定位"},
    }
    dlg.accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert dlg.per_bit() is True
    assert dlg.bit_labels() == expected_labels
    assert dlg.value_map() == {}
    editor._apply_bitfield_result(row, dlg)
    _pump(20)
    assert row.per_bit and row.bit_labels == expected_labels
    assert "逐位" in row.bits.text()
    assert "bit0：0=未使能 / 1=使能" in row.meanings.toolTip()
    fd = next(f for f in editor._collect_frame_from_widgets().fields if f.name == "flags")
    assert fd.per_bit and fd.bit_labels == expected_labels

    # 关闭按 bit 取值后恢复组合值含义编辑，清除位域会同时关闭该开关
    dlg_off = BitfieldDialog("flags", "控制位", 0, 4, "uint8", {}, editor, per_bit=True, bit_labels={"0": "使能"})
    assert dlg_off.per_bit_check.isChecked()
    assert dlg_off.per_bit_editor.table.rowCount() == 4
    dlg_off.per_bit_check.setChecked(False)
    _pump(10)
    assert not dlg_off.per_bit_editor.isVisible() or dlg_off.per_bit_editor.isHidden()
    dlg_off._on_clear()
    assert dlg_off.cleared and dlg_off.per_bit() is False and dlg_off.bit_labels() == {}


def test_per_bit_send_and_detail_display(qapp, tmp_path):
    from navhost.detail import FrameDetailWidget
    from navhost.models import ProtocolError
    from navhost.protocol import decode_single_frame, encode_frame
    from navhost.send_page import SendPage
    from navhost.widgets import first_frame_values

    # 模型校验
    with pytest.raises(ProtocolError, match="未启用位域"):
        FieldDef("bad", dtype="uint8", per_bit=True).validate(0)
    bad_labels = FieldDef("bad", dtype="uint8", bit_offset=0, bit_width=4, per_bit=True, bit_labels={"5": "越界"})
    with pytest.raises(ProtocolError, match="超出位宽"):
        bad_labels.validate(0)
    bad_state = FieldDef(
        "bad_state", dtype="uint8", bit_offset=0, bit_width=4, per_bit=True, bit_labels={"0": {"2": "非法"}}
    )
    with pytest.raises(ProtocolError, match="取 0 或取 1"):
        bad_state.validate(0)

    labels = {
        "0": {"0": "未使能", "1": "使能"},
        "1": {"0": "待机", "1": "运行"},
        "2": {"0": "空闲", "1": "定位"},
    }
    rx_frame = FrameDef(
        name="按位状态帧",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[
            FieldDef(
                "flags",
                "标志位",
                "uint8",
                1.0,
                "",
                "none",
                0,
                4,
                {},
                True,
                labels,
            )
        ],
    )
    proto = ProtocolDef("按位解析协议", "", [rx_frame])
    proto.validate()
    path = tmp_path / "per_bit.json"
    proto.save(path)
    loaded = ProtocolDef.load(path)
    f_loaded = loaded.frames[0].fields[0]
    assert f_loaded.per_bit is True
    assert f_loaded.bit_labels == labels

    # 旧协议中单个 bit 的单文本含义仍可加载，同时作用于 0 和 1
    legacy = FieldDef.from_dict(
        {**rx_frame.fields[0].to_dict(), "bit_labels": {"0": "旧含义"}}
    )
    assert legacy.bit_labels == {"0": {"0": "旧含义", "1": "旧含义"}}

    raw = encode_frame(rx_frame, {"flags": 5})
    assert raw == bytes([0xAA, 0x05])
    result = decode_single_frame(proto, raw)
    fv = result.field_values[0]
    assert fv.per_bit is True and fv.bit_labels == labels
    assert (fv.raw_value, fv.value) == (5, 5.0)

    detail = FrameDetailWidget()
    detail.set_result(result)
    _pump(20)
    assert detail.table.rowCount() == 5  # 1 个整体字段 + 4 个 bit 子行
    assert detail.table.item(0, 5).text() == "按 bit 取值"
    assert "bit0=1（使能）" in detail.table.item(0, 0).toolTip()
    assert "bit1=0（待机）" in detail.table.item(0, 0).toolTip()
    assert detail.table.item(1, 0).text() == "bit0"
    assert detail.table.item(1, 1).text() == "使能"  # bit0=1 → 取 1 的含义
    assert detail.table.item(1, 2).text() == "1"
    assert "0=未使能 / 1=使能" in detail.table.item(1, 0).toolTip()
    assert detail.table.item(2, 0).text() == "bit1"
    assert detail.table.item(2, 1).text() == "待机"  # bit1=0 → 取 0 的含义
    assert detail.table.item(2, 2).text() == "0"
    assert detail.table.item(3, 1).text() == "定位"
    assert detail.table.item(3, 2).text() == "1"
    assert detail.table.item(4, 1).text() == "—"
    assert detail.table.item(4, 2).text() == "0"
    detail.close()

    # 发送页：逐个 bit 赋值 0/1 并自动合成原始值与物理值
    tx_frame = FrameDef.from_dict({**rx_frame.to_dict(), "name": "按位控制帧", "direction": "tx"})
    tx_proto = ProtocolDef("按位发送协议", "", [tx_frame])
    tx_proto.validate()
    send = SendPage()
    send.set_protocol(tx_proto)
    assert send.frame_combo.count() == 1
    boxes = send._bit_edits["flags"]
    assert len(boxes) == 4
    assert "0=未使能 / 1=使能" in boxes[0].toolTip()
    assert "0=待机 / 1=运行" in boxes[1].toolTip()
    for box in boxes:
        box.setChecked(False)
    boxes[0].setChecked(True)
    boxes[2].setChecked(True)
    _pump(20)
    assert send._current_values()["flags"] == 5.0
    assert "原始值 5" in send._bit_summaries["flags"].text()
    assert send._encode_current() == encode_frame(tx_frame, {"flags": 5.0})
    send._restore_defaults()
    _pump(10)
    assert send._current_values()["flags"] == first_frame_values(tx_frame)["flags"]

    # 有符号位域：4 位全 1 合成 -1（二进制补码）
    signed_rx = FrameDef(
        name="有符号位域帧",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[FieldDef("s", "有符号4位", "int8", 1.0, "", "none", 0, 4, {}, True, {})],
    )
    signed_proto = ProtocolDef("有符号按位协议", "", [signed_rx])
    signed_proto.validate()
    raw_signed = encode_frame(signed_rx, {"s": -1.0})
    assert raw_signed == bytes([0xAA, 0x0F])
    res_signed = decode_single_frame(signed_proto, raw_signed)
    assert res_signed.field_values[0].raw_value == -1
    signed_tx = FrameDef.from_dict({**signed_rx.to_dict(), "name": "有符号位域发送", "direction": "tx"})
    send.set_protocol(ProtocolDef("有符号按位发送", "", [signed_tx]))
    signed_boxes = send._bit_edits["s"]
    for box in signed_boxes:
        box.setChecked(True)
    _pump(10)
    assert send._current_values()["s"] == -1.0
    assert send._encode_current() == raw_signed
    send.close()


def test_overview_outputs_values_without_reference(qapp):
    from navhost.navigation import NavigationAnalyzer
    from navhost.overview_page import OverviewPage
    from navhost.protocol import decode_single_frame, encode_frame

    frame = FrameDef(
        name="无参考位置帧",
        direction="recv",
        header_hex="AA",
        length_bytes=0,
        id_bytes=0,
        checksum_algo="none",
        tail_hex="",
        fields=[
            FieldDef("lat", "纬度", "int32", 1e-7, "°", "lat"),
            FieldDef("lon", "经度", "int32", 1e-7, "°", "lon"),
            FieldDef("alt", "海拔", "int16", 0.1, "m", "alt"),
            FieldDef("speed", "速度", "uint16", 0.01, "m/s", "speed"),
        ],
    )
    proto = ProtocolDef("无参考协议", "", [frame])
    proto.validate()
    result = decode_single_frame(proto, encode_frame(frame, {"lat": 30.5, "lon": 114.3, "alt": 50.0, "speed": 4.0}))
    analyzer = NavigationAnalyzer()
    sample = analyzer.add(result)
    assert sample is not None and sample.has_ref is False

    ov = OverviewPage(enable_demo=False)
    ov.manualReferenceChanged.connect(analyzer.set_manual_reference)
    ov.manualReferenceChanged.connect(lambda _ref: ov.refresh(analyzer))
    ov.resize(1180, 860)
    ov.show()
    ov.refresh(analyzer)
    _pump(40)
    try:
        assert "未设置参考" in ov.ref_status.text()
        assert ov.cell_lat.value.text() != "—"
        assert "rad" in ov.cell_lat.value.toolTip()
        assert ov.cell_x.value.text() != "—" and ov.cell_y.value.text() != "—" and ov.cell_z.value.text() != "—"
        assert ov.pos_ref_label.text() == "未设置"
        assert ov.traj_actual.getData()[0] is not None
        assert ov.stat_total._value.text() == "1"
        assert "仍输出定位/XYZ" in ov.stat_total._caption.text()
        assert ov.stat_rms_h._value.text() == "—"
        # 手动输入经纬高（弧度）参考后立即重算误差并显示
        ov.ref_segments.set_current(1)
        ov.ref_segments.changed.emit(1)
        assert ov.ref_caps[0].text() == "纬度 (rad)"
        for edit, value in zip(
            ov.ref_edits,
            (f"{math.radians(30.5):.9f}", f"{math.radians(114.3):.9f}", "50.0"),
        ):
            edit.setText(value)
        ov._apply_manual_reference()
        _pump(40)
        assert analyzer.manual_reference is not None
        assert sample.ref_source == "manual"
        assert sample.err_h == pytest.approx(0.0, abs=0.05)
        assert ov.stat_rms_h._value.text() != "—"
        assert "手动参考" in ov.ref_status.text()
        assert ov.pos_ref_label.text() == "手动参考"
    finally:
        ov.close()


def test_overview_manual_reference_panel_modes_and_clear(window):
    from navhost.navigation import geodetic_to_ecef

    ov = window.overview_page
    assert "未设置参考" in ov.ref_status.text()
    window._toggle_connection()
    _pump(500)
    try:
        assert window.analyzer.samples
        assert "帧内参考" in ov.ref_status.text()
        assert ov.pos_ref_label.text() == "帧内参考"
        assert ov.cell_x.value.text() != "—"

        # XYZ 输入应用为手动参考
        x, y, z = geodetic_to_ecef(30.528, 114.352, 32.8)
        ov.ref_segments.set_current(2)
        ov.ref_segments.changed.emit(2)
        assert [cap.text() for cap in ov.ref_caps] == ["X (m)", "Y (m)", "Z (m)"]
        for edit, value in zip(ov.ref_edits, (f"{x:.3f}", f"{y:.3f}", f"{z:.3f}")):
            edit.setText(value)
        ov._apply_manual_reference()
        _pump(40)
        manual = window.analyzer.manual_reference
        assert manual is not None and manual.source_format == "xyz"
        assert manual.lat == pytest.approx(30.528, abs=1e-4)
        assert manual.lon == pytest.approx(114.352, abs=1e-4)
        assert all(s.ref_source == "manual" for s in window.analyzer.samples)
        assert window.analyzer.metrics().with_ref >= 1
        assert "手动参考" in ov.ref_status.text()
        assert ov.pos_ref_label.text() == "手动参考"
        assert ov.cell_x.value.text() != "—" and ov.cell_y.value.text() != "—" and ov.cell_z.value.text() != "—"

        # 切换到弧度制时自动换算输入值；应用后为弧度制手动参考
        ov.ref_segments.set_current(1)
        ov.ref_segments.changed.emit(1)
        assert [cap.text() for cap in ov.ref_caps] == ["纬度 (rad)", "经度 (rad)", "海拔 (m)"]
        assert float(ov.ref_edits[0].text()) == pytest.approx(math.radians(30.528), abs=1e-6)
        assert float(ov.ref_edits[1].text()) == pytest.approx(math.radians(114.352), abs=1e-6)
        ov._apply_manual_reference()
        _pump(40)
        manual = window.analyzer.manual_reference
        assert manual is not None and manual.source_format == "rad"
        assert manual.lat == pytest.approx(30.528, abs=1e-4)
        assert manual.lon == pytest.approx(114.352, abs=1e-4)

        # 非法弧度值拒绝应用，保留上一次有效手动参考
        ov.ref_edits[0].setText("2.0")
        ov._apply_manual_reference()
        _pump(20)
        assert "输入无效" in ov.ref_status.text()
        assert window.analyzer.manual_reference is manual

        # 清除手动参考后恢复使用帧内参考字段
        ov._clear_manual_reference()
        _pump(40)
        assert window.analyzer.manual_reference is None
        assert all(edit.text() == "" for edit in ov.ref_edits)
        assert all(s.ref_source == "frame" for s in window.analyzer.samples)
        assert "帧内参考" in ov.ref_status.text()
        assert ov.pos_ref_label.text() == "帧内参考"
    finally:
        window._toggle_connection()
        _pump(100)


def test_protocol_editor_channel_count_and_frame_channel(window):
    editor = window.protocol_page
    # 默认 1 个通道，帧默认绑定 CH1
    assert editor.channel_count_spin.value() == 1
    assert editor.channel_combo.count() == 1
    assert editor.channel_combo.currentData() == 1

    # 增加为 2 个通道后，帧表单可选择 CH2
    editor.channel_count_spin.setValue(2)
    _pump(20)
    assert editor.working.channel_count == 2
    assert editor.channel_combo.count() == 2
    assert editor.channel_combo.findData(2) >= 0
    editor.channel_combo.setCurrentIndex(editor.channel_combo.findData(2))
    _pump(20)
    assert "CH2" in editor._frame_buttons[0].text()
    editor._on_apply_clicked()
    _pump(60)
    assert window.protocol.channel_count == 2
    assert [f.channel for f in window.protocol.frames] == [2, 1, 1]
    assert window.channel_combo.count() == 2
    assert sorted(window.decoders) == [1, 2]
    assert window.side_protocol_meta.text().endswith("2 个串口通道")
    assert window.send_page.frame_combo.count() == 1
    assert window.channel_combo.currentData() == 1

    # 新增通道默认未选择串口
    window.channel_combo.setCurrentIndex(window.channel_combo.findData(2))
    _pump(20)
    assert window.port_combo.currentData() is None
    assert window.channel_ports[2] is None

    # 减少通道数时超范围帧自动收敛到有效通道
    editor.channel_count_spin.setValue(1)
    _pump(30)
    assert editor.working.channel_count == 1
    assert all(f.channel == 1 for f in editor.working.frames)
    assert editor.channel_combo.count() == 1


def test_multi_channel_demo_routing_and_send_routing(window):
    proto = make_demo_protocol()
    proto.channel_count = 2
    proto.rx_frames[1].channel = 2  # 姿态辅助帧走 CH2
    proto.tx_frames[0].channel = 2  # 控制指令帧从 CH2 下发
    proto.validate()
    window._on_protocol_applied(proto)
    _pump(60)
    assert window.channel_count == 2
    assert window.channel_ports[1] == DEMO_DATA
    assert "CH2" in window.send_page.frame_combo.itemText(0)

    window.channel_combo.setCurrentIndex(window.channel_combo.findData(2))
    _pump(20)
    assert window.port_combo.currentData() is None

    # 仅连接 CH1 演示通道：CH2 帧无法下发，发送页应禁用并给出通道提示
    window._toggle_connection()
    _pump(320)
    assert window.connected
    assert window.connected_channels == {1}
    send = window.send_page
    assert not send.btn_send.isEnabled()
    assert "CH2" in send.conn_hint.text() and "未连接" in send.conn_hint.text()
    tx_before = sum(1 for r in window.records if r.direction == "tx")
    send._do_send()
    _pump(20)
    assert sum(1 for r in window.records if r.direction == "tx") == tx_before

    # 断开后在 CH2 选择演示设备并同时连接两个通道
    window._toggle_connection()
    _pump(100)
    assert not window.connected
    window.channel_combo.setCurrentIndex(window.channel_combo.findData(2))
    _pump(20)
    demo_index = window.port_combo.findData(DEMO_DATA)
    assert demo_index >= 0
    window.port_combo.setCurrentIndex(demo_index)
    _pump(20)
    assert window.channel_ports[2] == DEMO_DATA
    window._toggle_connection()
    _pump(800)
    assert window.connected_channels == {1, 2}
    assert window.demo_mode
    assert any(r.channel == 2 and r.frame_name == "姿态辅助帧" for r in window.records)
    assert any(
        "CH2" in window.frames_page.table.item(row, 1).text()
        for row in range(window.frames_page.table.rowCount())
    )
    assert send._frame is not None and send._frame.channel == 2
    assert send.btn_send.isEnabled()
    assert "CH2 已连接" in send.conn_hint.text()
    before_tx = sum(1 for r in window.records if r.direction == "tx")
    send._do_send()
    _pump(40)
    txs = [r for r in window.records if r.direction == "tx"]
    assert len(txs) == before_tx + 1
    assert txs[-1].channel == 2
    assert send.sent_table.rowCount() == 1
    assert send.sent_table.item(0, 1).text() == "CH2"
    window._toggle_connection()
    _pump(100)


# ---------------------------------------------------------------------------
# 重复组 / 条件字段 / 子帧 / 取值下拉框
# ---------------------------------------------------------------------------

def _rich_frame(direction: str = "tx") -> FrameDef:
    return FrameDef(
        name="扩展结构帧",
        direction=direction,
        header_hex="AA 55",
        length_bytes=2,
        length_mode="payload",
        id_bytes=1,
        id_value=0x61,
        checksum_algo="sum8",
        checksum_scope="payload",
        tail_hex="0D 0A",
        fields=[
            FieldDef("mode", "工作模式", "uint8", value_map={"1": "定位", "2": "待机"}),
            FieldDef("opt", "扩展值", "uint16", 0.1, "m"),
            FieldDef("x", "点X", "uint16", 0.1, "m"),
            FieldDef("y", "点Y", "uint16", 0.1, "m"),
        ],
        repeat_groups=[RepeatGroup(name="pts", field_names=["x", "y"], count=2)],
        conditional_groups=[
            ConditionalGroup(name="ext_on", controller="mode", operator="==", value=1, field_names=["opt"])
        ],
        subframes=[
            SubFrameDef(
                name="diag",
                after_field="",
                header_hex="EB 90",
                length_bytes=1,
                length_mode="payload",
                id_bytes=1,
                id_value=0x22,
                checksum_algo="sum8",
                checksum_scope="payload",
                tail_hex="",
                fields=[FieldDef("sv", "子帧值", "uint16", 0.5, "V")],
            )
        ],
    )


def test_structure_dialogs_collect_configuration(qapp):
    fields = [
        FieldDef("a", "模式", "uint8"),
        FieldDef("b", "值", "uint16", 0.1, "m"),
        FieldDef("c", "结果", "uint16", 0.1, "m"),
    ]
    dlg = RepeatGroupDialog(fields, None, set())
    for row in range(2):
        item = dlg.list_widget.item(row)
        item.setCheckState(Qt.CheckState.Checked)
    dlg.name_edit.setText("pts")
    dlg.count_spin.setValue(4)
    dlg._on_accept()
    group = dlg.group()
    assert group is not None
    assert group.name == "pts" and group.count == 4
    assert group.field_names == ["a", "b"]

    cond = ConditionalGroupDialog(fields, None, {"pts"})
    cond.name_edit.setText("ext")
    cond.controller_combo.setCurrentIndex(cond.controller_combo.findData("a"))
    cond.operator_combo.setCurrentIndex(cond.operator_combo.findData(">="))
    cond.value_spin.setValue(3)
    for row in range(cond.list_widget.count()):
        item = cond.list_widget.item(row)
        name = item.data(Qt.ItemDataRole.UserRole)
        if name in ("b", "c"):
            item.setCheckState(Qt.CheckState.Checked)
    cond._on_accept()
    cgroup = cond.group()
    assert cgroup is not None
    assert cgroup.controller == "a" and cgroup.operator == ">=" and cgroup.value == 3
    assert cgroup.field_names == ["b", "c"]

    sf_dlg = SubFrameDialog(fields, None, {"pts", "ext"})
    sf_dlg.name_edit.setText("sub1")
    sf_dlg.position_combo.setCurrentIndex(sf_dlg.position_combo.findData("a"))
    sf_dlg.id_edit.setText("0x2A")
    sf_dlg.header_edit.setText("EB 90")
    sf_dlg.fields_table.cellWidget(0, 0).setText("sv")
    sf_dlg.fields_table.cellWidget(0, 1).setText("子帧值")
    sf_dlg._on_accept()
    sf = sf_dlg.subframe()
    assert sf is not None
    assert sf.name == "sub1" and sf.after_field == "a" and sf.id_value == 0x2A
    assert sf.header_hex == "EB 90" and sf.checksum_algo == "sum8"
    assert [fd.name for fd in sf.fields] == ["sv"]


def test_protocol_editor_structures_collect_and_reload(window):
    editor = window.protocol_page
    editor._repeat_groups = [RepeatGroup(name="轨迹点", field_names=["lat", "lon"], count=2)]
    editor._conditional_groups = [
        ConditionalGroup(name="带速度", controller="alt", operator="==", value=1, field_names=["speed"])
    ]
    editor._subframes = [
        SubFrameDef(
            name="诊断子帧",
            after_field="heading",
            header_hex="EB 90",
            length_bytes=1,
            length_mode="payload",
            id_bytes=1,
            id_value=0x22,
            checksum_algo="sum8",
            checksum_scope="payload",
            tail_hex="",
            fields=[FieldDef("v", "子帧值", "uint16")],
        )
    ]
    editor._refresh_structure_tables()
    assert editor.repeat_table.rowCount() == 1
    assert editor.conditional_table.rowCount() == 1
    assert editor.subframe_table.rowCount() == 1
    assert editor.repeat_table.item(0, 0).text() == "轨迹点"
    assert editor.repeat_table.item(0, 2).text() == "2 次"
    assert "诊断子帧" in editor.subframe_table.item(0, 0).text()

    proto = editor._validate_and_commit()
    frame = proto.frames[editor._current_index]
    assert len(frame.repeat_groups) == 1 and frame.repeat_groups[0].count == 2
    assert len(frame.conditional_groups) == 1
    assert frame.conditional_groups[0].controller == "alt"
    assert len(frame.subframes) == 1
    assert frame.subframes[0].after_field == "heading"
    assert frame.payload_size > sum(fd.size for fd in frame.fields)

    editor._populate_editor(keep_index=True)
    _pump(20)
    assert editor.repeat_table.rowCount() == 1
    assert editor.conditional_table.rowCount() == 1
    assert editor.subframe_table.rowCount() == 1
    reloaded = editor._collect_frame_from_widgets()
    assert reloaded.repeat_groups[0].field_names == ["lat", "lon"]
    assert reloaded.subframes[0].fields[0].name == "v"


def test_send_page_meaning_combo_condition_repeat_and_subframe(window):
    protocol = ProtocolDef("扩展发送协议", "", [_rich_frame("tx")])
    protocol.validate()
    send = window.send_page
    send.set_protocol(protocol)
    _pump(30)
    frame = send._frame
    assert frame is not None and frame.name == "扩展结构帧"

    # 取值含义使用下拉框选择
    assert "mode" in send._combo_edits
    combo = send._combo_edits["mode"]
    assert combo.count() == 3  # 定位 / 待机 / 自定义
    assert combo.itemText(0) == "1 · 定位"
    assert combo.itemData(0) == pytest.approx(1.0)
    assert "定位" in send._meaning_labels["mode"].text()

    # 默认 mode=1 → 条件字段 opt 包含并可见
    assert not send._row_widgets["opt"].isHidden()
    assert "pts[0].x" in send._edits and "pts[1].y" in send._edits
    assert "diag.sv" in send._edits

    # 切换为“待机” → opt 被隐藏并从组帧内容中省略
    combo.setCurrentIndex(1)
    _pump(10)
    assert send._current_values()["mode"] == pytest.approx(2.0)
    assert "待机" in send._meaning_labels["mode"].text()
    assert send._row_widgets["opt"].isHidden()
    raw_off = encode_frame(frame, send._current_values())
    parsed_off = decode_single_frame(protocol, raw_off)
    assert "mode" in parsed_off.values and "opt" not in parsed_off.values

    # 自定义输入选项
    combo.setCurrentIndex(combo.count() - 1)
    _pump(10)
    custom_spin = send._custom_spins["mode"]
    assert not custom_spin.isHidden()
    custom_spin.setValue(5)
    _pump(10)
    assert send._current_values()["mode"] == pytest.approx(5.0)
    assert "未定义" in send._meaning_labels["mode"].text()

    # 恢复默认 → 回到首个取值含义
    send._restore_defaults()
    _pump(10)
    assert combo.currentData() == pytest.approx(1.0)
    assert not send._row_widgets["opt"].isHidden()
    values = send._current_values()
    values["opt"] = 12.3
    values[repeat_value_key("pts", 0, "x")] = 1.0
    values[repeat_value_key("pts", 0, "y")] = 2.0
    values[repeat_value_key("pts", 1, "x")] = 3.0
    values[repeat_value_key("pts", 1, "y")] = 4.0
    values[subframe_value_key("diag", "sv")] = 6.5
    raw_on = encode_frame(frame, values)
    parsed_on = decode_single_frame(protocol, raw_on)
    assert parsed_on.values["opt"] == pytest.approx(12.3)
    assert parsed_on.values["diag.sv"] == pytest.approx(6.5)
    repeated = [fv for fv in parsed_on.field_values if fv.repeat_group == "pts"]
    assert len(repeated) == 4 and all(fv.repeat_count == 2 for fv in repeated)
    assert parsed_on.subframes and parsed_on.subframes[0].name == "diag"


def test_detail_repeat_table_and_subframe_sections(window):
    protocol = ProtocolDef("扩展接收协议", "", [_rich_frame("recv")])
    protocol.validate()
    frame = protocol.frames[0]
    values = {
        "mode": 1,
        "opt": 12.3,
        "pts[0].x": 1.0,
        "pts[0].y": 2.0,
        "pts[1].x": 3.0,
        "pts[1].y": 4.0,
        "diag.sv": 6.5,
    }
    raw = encode_frame(frame, values)
    result = decode_single_frame(protocol, raw)

    detail = FrameDetailWidget()
    detail.set_result(result)
    # 主字段表只显示普通单值字段
    assert detail.table.rowCount() == 2
    assert [detail.table.item(r, 0).text() for r in range(2)] == ["mode", "opt"]

    # 重复组以表格形式显示
    assert len(detail._extra_tables) == 2
    repeat_table = detail._extra_tables[0]
    assert repeat_table.rowCount() == 2
    assert repeat_table.columnCount() == 3
    headers = [repeat_table.horizontalHeaderItem(c).text() for c in range(3)]
    assert headers[0] == "次数"
    assert "点X" in headers[1] and "点Y" in headers[2]
    assert repeat_table.item(0, 0).text() == "1"
    assert repeat_table.item(1, 0).text() == "2"
    assert "1" in repeat_table.item(0, 1).text()
    assert "4" in repeat_table.item(1, 2).text()
    assert repeat_table.item(0, 1).toolTip()
    titles = [
        detail.extra_layout.itemAt(i).widget().text()
        for i in range(detail.extra_layout.count())
        if hasattr(detail.extra_layout.itemAt(i).widget(), "text")
    ]
    assert any("重复组 · pts · 共 2 次" in t for t in titles)
    assert any("内嵌子帧 · diag" in t and "校验通过" in t for t in titles)

    # 子帧字段表
    sub_table = detail._extra_tables[1]
    assert sub_table.rowCount() == 1
    assert sub_table.item(0, 0).text() == "sv"
    assert sub_table.columnCount() == 6

    # 条件字段不满足时主表仅剩 mode，但重复组与子帧仍显示
    values_off = dict(values)
    values_off["mode"] = 2
    raw_off = encode_frame(frame, values_off)
    result_off = decode_single_frame(protocol, raw_off)
    detail.set_result(result_off)
    assert detail.table.rowCount() == 1
    assert detail.table.item(0, 0).text() == "mode"
    assert len(detail._extra_tables) == 2
    detail.clear()
    assert detail.table.rowCount() == 0
    assert detail._extra_tables == []
    detail.deleteLater()
