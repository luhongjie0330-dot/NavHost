"""协议工具 EXE 生成：名称/版本校验、版本资源、暂存构建与自定义品牌窗口测试。"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import pytest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from navhost.build_dialog import BuildExeDialog
from navhost.demo import make_demo_protocol
from navhost.main_window import MainWindow
from navhost.models import FieldDef, FrameDef, ProtocolDef, ProtocolError
from navhost.packaging import (
    build_command,
    build_version_info_text,
    increment_version,
    load_build_history,
    normalize_version,
    prepare_build,
    record_build_version,
    sanitize_exe_name,
    suggest_build_version,
    version_tuple,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def _pump(ms: int) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def test_version_rules_and_increment():
    assert normalize_version("1") == "1"
    assert normalize_version(" v1.2.3 ") == "1.2.3"
    assert normalize_version("1.2.3.4") == "1.2.3.4"
    assert version_tuple("1.2") == (1, 2, 0, 0)
    assert version_tuple("2.0.1.9") == (2, 0, 1, 9)
    assert increment_version("1.0.0") == "1.0.1"
    assert increment_version("1.2") == "1.2.1"
    assert increment_version("2") == "2.0.1"
    assert increment_version("1.2.3.4") == "1.2.3.5"
    for bad in ("", "v", "1..2", "1.2a", "1.2.3.4.5", "-1.0", "70000.1", "1,2"):
        with pytest.raises(ValueError):
            normalize_version(bad)


def test_exe_name_sanitizing():
    assert sanitize_exe_name("  定位解析器  ") == "定位解析器"
    cleaned = sanitize_exe_name('a<b>c:d"e/f\\g|h?i*j')
    assert cleaned == "a_b_c_d_e_f_g_h_i_j"
    assert sanitize_exe_name("CON") == "CON_tool"
    assert sanitize_exe_name("nav  tool.exe") == "nav tool.exe"
    with pytest.raises(ValueError):
        sanitize_exe_name("   ")
    with pytest.raises(ValueError):
        sanitize_exe_name("...")


def test_build_history_suggests_and_increments(tmp_path):
    history = tmp_path / "history.json"
    assert suggest_build_version("工具A", history) == "1.0.0"
    record_build_version(history, "工具A", "1.0.0")
    assert suggest_build_version("工具A", history) == "1.0.1"
    assert suggest_build_version("工具B", history) == "1.0.0"
    record_build_version(history, "工具A", "1.0.1")
    assert load_build_history(history)["工具A"] == "1.0.1"
    assert suggest_build_version("工具A", history) == "1.0.2"
    # 记录时规范化版本号
    record_build_version(history, "工具C", "v2.3")
    assert load_build_history(history)["工具C"] == "2.3"
    assert suggest_build_version("工具C", history) == "2.3.1"


def test_version_info_resource_contains_versions():
    text = build_version_info_text("导航定位工具", "1.2.3", "定位工具")
    assert "filevers=(1, 2, 3, 0)" in text
    assert "prodvers=(1, 2, 3, 0)" in text
    assert 'StringStruct("ProductName", "导航定位工具")' in text
    assert 'StringStruct("FileVersion", "1.2.3")' in text
    assert 'StringStruct("ProductVersion", "1.2.3")' in text
    assert 'StringStruct("OriginalFilename", "定位工具.exe")' in text
    assert "080404b0" in text


def test_prepare_build_stages_embedded_files(tmp_path):
    proto = make_demo_protocol()
    prepared = prepare_build(
        proto,
        tool_name="我的定位解析工具",
        version="v2.1.0",
        exe_name="MyLocTool",
        output_dir=tmp_path / "dist",
        build_root=tmp_path / "staging",
    )
    assert prepared.tool_name == "我的定位解析工具"
    assert prepared.version == "2.1.0"
    assert prepared.exe_name == "MyLocTool"
    assert prepared.exe_path == tmp_path / "dist" / "MyLocTool.exe"
    assert prepared.output_dir.is_dir()
    assert prepared.protocol_file.exists()
    assert prepared.branding_file.exists()
    assert prepared.version_file.exists()
    assert prepared.entry_script.exists()
    loaded = ProtocolDef.load(prepared.protocol_file)
    assert loaded.name == proto.name
    assert [f.name for f in loaded.frames] == [f.name for f in proto.frames]
    branding = json.loads(prepared.branding_file.read_text(encoding="utf-8"))
    assert branding["name"] == "我的定位解析工具"
    assert branding["version"] == "2.1.0"
    assert branding["exe_name"] == "MyLocTool"
    entry = prepared.entry_script.read_text(encoding="utf-8")
    assert "run_tool" in entry and "navhost.tool_entry" in entry
    assert "filevers=(2, 1, 0, 0)" in prepared.version_file.read_text(encoding="utf-8")

    cmd = build_command(prepared, python_exe="python")
    assert cmd[:3] == ["python", "-m", "PyInstaller"]
    for flag in ("--onefile", "--windowed", "--noconfirm", "--clean"):
        assert flag in cmd
    assert cmd[cmd.index("--name") + 1] == "MyLocTool"
    assert cmd[cmd.index("--distpath") + 1] == str(prepared.output_dir)
    assert cmd[cmd.index("--version-file") + 1] == str(prepared.version_file)
    add_data = [cmd[i + 1] for i, item in enumerate(cmd) if item == "--add-data"]
    assert any(item.startswith(str(prepared.protocol_file)) and item.endswith("embedded") for item in add_data)
    assert any(item.startswith(str(prepared.branding_file)) and item.endswith("embedded") for item in add_data)
    assert cmd[-1] == str(prepared.entry_script)


def test_prepare_build_validation_errors(tmp_path):
    proto = make_demo_protocol()
    with pytest.raises(ValueError, match="工具名称"):
        prepare_build(proto, "  ", "1.0.0", "Tool", tmp_path / "dist", tmp_path / "st")
    with pytest.raises(ValueError, match="版本号"):
        prepare_build(proto, "工具", "x.y", "Tool", tmp_path / "dist", tmp_path / "st")
    with pytest.raises(ValueError, match="EXE"):
        prepare_build(proto, "工具", "1.0.0", "...", tmp_path / "dist", tmp_path / "st")

    bad = ProtocolDef(
        name="坏协议",
        frames=[FrameDef(name="帧", fields=[FieldDef("v", "值", "uint8", 0)])],
    )
    with pytest.raises(ProtocolError):
        prepare_build(bad, "工具", "1.0.0", "Tool", tmp_path / "dist", tmp_path / "st")


def test_build_dialog_defaults_and_linkage(qapp, tmp_path):
    proto = make_demo_protocol()
    history = tmp_path / "history.json"
    dlg = BuildExeDialog(proto, history_path=history, default_output_dir=tmp_path / "dist")
    assert dlg.name_edit.text() == "导航演示协议解析工具"
    assert dlg.exe_edit.text() == "导航演示协议解析工具"
    assert dlg.version_edit.text() == "1.0.0"
    assert "1.0.0" in dlg.preview_label.text()
    assert str(tmp_path / "dist") in dlg.preview_label.text()
    assert dlg.btn_start.isEnabled()
    assert not dlg.btn_open_dir.isEnabled()
    assert "PyInstaller" in dlg.log_view.placeholderText()

    # 修改工具名称时，未手改过的 EXE 文件名自动跟随
    dlg.name_edit.setText("我的解析器")
    dlg.name_edit.textEdited.emit("我的解析器")
    assert dlg.exe_edit.text() == "我的解析器"
    assert "我的解析器.exe" in dlg.preview_label.text()
    # 手动修改 EXE 文件名后，再改工具名称不覆盖自定义 EXE 名
    dlg.exe_edit.setText("MyParser")
    dlg.exe_edit.textEdited.emit("MyParser")
    dlg.name_edit.setText("新工具名")
    dlg.name_edit.textEdited.emit("新工具名")
    assert dlg.exe_edit.text() == "MyParser"
    assert "我的解析器" not in dlg.preview_label.text()
    assert "新工具名" in dlg.preview_label.text()

    # 历史版本自动递增
    record_build_version(history, "导航演示协议解析工具", "1.4.2")
    dlg2 = BuildExeDialog(proto, history_path=history, default_output_dir=tmp_path / "dist")
    assert dlg2.version_edit.text() == "1.4.3"
    assert "1.4.2" in dlg2.version_hint.text()
    dlg.close()
    dlg2.close()


def test_branded_main_window_uses_embedded_protocol_and_version(qapp, tmp_path):
    proto = make_demo_protocol()
    embedded = tmp_path / "embedded_protocol.json"
    proto.save(embedded)
    profiles = tmp_path / "user_profiles"
    win = MainWindow(
        profiles_dir=profiles,
        app_name="我的导航工具",
        app_version="2.3.4",
        embedded_protocol=embedded,
        enable_demo=False,
    )
    try:
        win.show()
        _pump(80)
        assert win.windowTitle() == "我的导航工具 v2.3.4"
        assert win.brand_title_label.text() == "我的导航工具"
        assert win.brand_sub_label.text() == "专用协议解析上位机"
        assert win.version_label.text() == "我的导航工具 v2.3.4"
        assert win.protocol.name == proto.name
        assert win.protocol_page.working.name == proto.name
        assert win.protocol_page.name_edit.text() == proto.frames[0].name
        # 独立工具不提供演示设备入口
        assert win.enable_demo is False
        assert win.port_combo.findData("DEMO") == -1
        assert win.port_combo.count() == 1
        assert win.port_combo.currentData() is None
        assert win.frames_page.filter_combo.count() == 4
        assert win.send_page.frame_combo.count() == 1
        win._toggle_connection()
        _pump(60)
        assert not win.connected
    finally:
        win.close()
        _pump(40)


def test_tool_entry_profiles_dir_respects_override(tmp_path, monkeypatch):
    from navhost.tool_entry import _user_profiles_dir

    target = tmp_path / "portable_data"
    monkeypatch.setenv("NAVHOST_TOOL_DATA_DIR", str(target))
    result = _user_profiles_dir("导航解析工具")
    assert result == target / "导航解析工具" / "profiles"
    assert result.is_dir()


def test_default_main_window_keeps_demo_and_title(qapp, tmp_path):
    win = MainWindow(profiles_dir=tmp_path / "profiles")
    try:
        assert win.windowTitle() == "NavHost · 协议解析上位机 v1.0"
        assert win.brand_title_label.text() == "NavHost"
        assert win.version_label.text() == "NavHost v1.0"
        assert win.enable_demo is True
        assert win.port_combo.itemData(0) == "DEMO"
        assert win.protocol_page.btn_build_exe.isEnabled()
    finally:
        win.close()
        _pump(40)


def test_last_output_dir_is_remembered_and_used_by_dialog(tmp_path):
    from navhost.packaging import load_last_output_dir, record_last_output_dir

    history = tmp_path / "NavHost" / "build_history.json"
    assert load_last_output_dir(history) is None
    custom = tmp_path / "my_out"
    custom.mkdir()
    record_last_output_dir(history, custom)
    assert load_last_output_dir(history) == custom.resolve()

    proto = make_demo_protocol()
    dlg = BuildExeDialog(proto, history_path=history, default_output_dir=tmp_path / "default_dist")
    try:
        assert Path(dlg.output_edit.text()) == custom.resolve()
        dlg._on_use_default_output()
        assert Path(dlg.output_edit.text()) == (tmp_path / "default_dist").resolve()
    finally:
        dlg.close()


def test_prepare_build_rejects_file_as_output_dir(tmp_path):
    proto = make_demo_protocol()
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        prepare_build(proto, "工具", "1.0.0", "tool", blocker, build_root=tmp_path / "stage")
