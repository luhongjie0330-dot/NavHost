"""生成协议专用 EXE 的对话框与后台打包线程。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal, Qt
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .models import ProtocolDef, ProtocolError
from .packaging import (
    PROJECT_ROOT,
    PreparedBuild,
    build_command,
    default_history_path,
    load_build_history,
    load_last_output_dir,
    normalize_version,
    prepare_build,
    pyinstaller_available,
    record_build_version,
    record_last_output_dir,
    sanitize_exe_name,
    suggest_build_version,
)
from .theme import COLORS, MONO_FAMILY
from .widgets import make_card, make_label


def _derive_exe_name(tool_name: str) -> str:
    try:
        return sanitize_exe_name(tool_name)
    except ValueError:
        return "NavHostTool"


class BuildWorker(QThread):
    log = Signal(str)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, prepared: PreparedBuild, command: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.prepared = prepared
        self.command = command
        self._proc: subprocess.Popen[str] | None = None
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def run(self) -> None:  # noqa: D401
        try:
            if self._cancel:
                self.failed.emit("已取消构建")
                return
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            self._proc = subprocess.Popen(
                self.command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=creationflags,
            )
            tail: list[str] = []
            stdout = self._proc.stdout
            if stdout is not None:
                for line in stdout:
                    text = line.rstrip()
                    if text:
                        self.log.emit(text)
                        tail.append(text)
                        if len(tail) > 20:
                            tail.pop(0)
                    if self._cancel:
                        break
            returncode = self._proc.wait()
            if self._cancel:
                self.failed.emit("已取消构建")
            elif returncode == 0 and self.prepared.exe_path.exists():
                self.succeeded.emit(str(self.prepared.exe_path))
            else:
                detail = "\n".join(tail[-8:])
                message = f"PyInstaller 构建失败（退出码 {returncode}）"
                self.failed.emit(f"{message}\n{detail}" if detail else message)
        except FileNotFoundError as exc:
            self.failed.emit(f"未找到 Python 或 PyInstaller：{exc}")
        except Exception as exc:  # pragma: no cover - 运行环境异常
            self.failed.emit(f"构建过程出错：{exc}")


class BuildExeDialog(QDialog):
    """填写工具名称与版本号，调用 PyInstaller 生成独立 EXE。"""

    built = Signal(str)

    def __init__(
        self,
        protocol: ProtocolDef,
        parent: QWidget | None = None,
        history_path: Path | None = None,
        default_output_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.protocol = protocol.copy()
        self.history_path = Path(history_path) if history_path else default_history_path()
        self._worker: BuildWorker | None = None
        self._prepared: PreparedBuild | None = None
        self._exe_user_edited = False
        self._close_after_cancel = False
        self._cancel_requested = False
        self._last_exe: Path | None = None
        self._default_output = Path(default_output_dir) if default_output_dir else (PROJECT_ROOT / "dist")

        self.setWindowTitle("生成协议工具 EXE")
        self.setModal(True)
        self.setMinimumWidth(720)
        self.resize(760, 660)
        self._build_ui()
        self._fill_defaults()
        self._update_preview()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(3)
        title = QLabel("生成专用协议工具 EXE")
        title.setObjectName("CardTitle")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        title_box.addWidget(title)
        hint = make_label(
            "把当前协议与解析界面打包为独立可执行文件；名称与版本号可自定义，版本号同时写入 EXE 文件属性与程序标题栏。",
            "Faint",
        )
        hint.setWordWrap(True)
        title_box.addWidget(hint)
        head.addLayout(title_box, 1)
        root.addLayout(head)

        form_card = make_card()
        form_lay = QVBoxLayout(form_card)
        form_lay.setContentsMargins(18, 16, 18, 16)
        form_lay.setSpacing(10)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 86)
        grid.setColumnStretch(1, 1)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：XX 导航协议解析工具")
        self.name_edit.setToolTip("显示在程序标题栏、侧边栏与 EXE 文件属性中的产品名称")
        grid.addWidget(make_label("工具名称", "FieldLabel"), 0, 0)
        grid.addWidget(self.name_edit, 0, 1, 1, 3)

        self.version_edit = QLineEdit()
        self.version_edit.setPlaceholderText("例如：1.0.0")
        self.version_edit.setMaximumWidth(170)
        self.version_edit.setToolTip("1~4 段数字；同名工具再次构建时会自动递增最后一段")
        self.version_hint = make_label("", "Faint")
        grid.addWidget(make_label("版本号", "FieldLabel"), 1, 0)
        grid.addWidget(self.version_edit, 1, 1)
        grid.addWidget(self.version_hint, 1, 2, 1, 2)
        self.exe_edit = QLineEdit()
        self.exe_edit.setPlaceholderText("EXE 文件名（不含 .exe）")
        self.exe_edit.setToolTip("生成的可执行文件名，可独立于工具名称自定义")
        exe_suffix = make_label(".exe", "Mono")
        exe_suffix.setStyleSheet(f"color: {COLORS['accent']}; font-size: 12px;")
        grid.addWidget(make_label("EXE 文件名", "FieldLabel"), 2, 0)
        grid.addWidget(self.exe_edit, 2, 1, 1, 2)
        grid.addWidget(exe_suffix, 2, 3)

        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("选择或输入 EXE 输出目录")
        self.output_edit.setToolTip(
            "生成的 EXE 保存目录，可点击「浏览…」选择任意路径，或直接输入路径；\n"
            "构建成功后会记住该目录，下次生成默认使用。"
        )
        btn_browse = QPushButton("浏览…")
        btn_browse.setObjectName("Small")
        btn_browse.setToolTip("选择任意输出目录")
        btn_browse.clicked.connect(self._on_browse_output)
        btn_default = QPushButton("默认目录")
        btn_default.setObjectName("Small")
        btn_default.setToolTip(f"恢复默认输出目录：{self._default_output}")
        btn_default.clicked.connect(self._on_use_default_output)
        output_ops = QWidget()
        output_ops_lay = QHBoxLayout(output_ops)
        output_ops_lay.setContentsMargins(0, 0, 0, 0)
        output_ops_lay.setSpacing(6)
        output_ops_lay.addWidget(btn_browse)
        output_ops_lay.addWidget(btn_default)
        grid.addWidget(make_label("输出目录", "FieldLabel"), 3, 0)
        grid.addWidget(self.output_edit, 3, 1, 1, 2)
        grid.addWidget(output_ops, 3, 3)

        self.protocol_label = QLabel("")
        self.protocol_label.setObjectName("Faint")
        self.protocol_label.setWordWrap(True)
        self.protocol_label.setStyleSheet("font-size: 11px;")
        grid.addWidget(make_label("内置协议", "FieldLabel"), 4, 0)
        grid.addWidget(self.protocol_label, 4, 1, 1, 3)
        form_lay.addLayout(grid)

        self.preview_label = QLabel("")
        self.preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview_label.setWordWrap(True)
        self.preview_label.setStyleSheet(f"color: {COLORS['accent_bright']}; font-size: 12px; font-weight: 600;")
        form_lay.addWidget(self.preview_label)
        root.addWidget(form_card)

        log_card = make_card()
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(18, 14, 18, 14)
        log_lay.setSpacing(8)
        log_head = QHBoxLayout()
        log_head.setContentsMargins(0, 0, 0, 0)
        log_head.addWidget(make_label("构建日志", "CardTitle"))
        log_head.addStretch(1)
        self.state_label = QLabel("就绪")
        self.state_label.setStyleSheet(f"color: {COLORS['muted']}; font-size: 11px; font-weight: 600;")
        log_head.addWidget(self.state_label)
        log_lay.addLayout(log_head)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("点击「开始生成」后显示 PyInstaller 构建输出…")
        self.log_view.setMinimumHeight(190)
        self.log_view.setFont(QFont(MONO_FAMILY, 9))
        self.log_view.setStyleSheet("QPlainTextEdit { font-size: 11px; padding: 8px; }")
        log_lay.addWidget(self.log_view)
        root.addWidget(log_card, 1)

        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result_label.setStyleSheet("font-size: 12px;")
        root.addWidget(self.result_label)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)
        self.btn_open_dir = QPushButton("打开输出目录")
        self.btn_open_dir.setEnabled(False)
        self.btn_open_dir.clicked.connect(self._on_open_output)
        btn_row.addWidget(self.btn_open_dir)
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton("关闭")
        self.btn_cancel.setMinimumWidth(92)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.btn_start = QPushButton("开始生成")
        self.btn_start.setObjectName("Primary")
        self.btn_start.setMinimumWidth(112)
        self.btn_start.clicked.connect(self._on_start)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_start)
        root.addLayout(btn_row)

        self.name_edit.textEdited.connect(self._on_name_edited)
        self.exe_edit.textEdited.connect(self._on_exe_edited)
        self.version_edit.textChanged.connect(self._on_preview_changed)
        self.output_edit.textChanged.connect(self._on_preview_changed)

    def _fill_defaults(self) -> None:
        default_name = f"{self.protocol.name}解析工具"
        self.name_edit.setText(default_name)
        self.exe_edit.setText(_derive_exe_name(default_name))
        history = load_build_history(self.history_path)
        last_version = history.get(default_name)
        suggested = suggest_build_version(default_name, self.history_path)
        self.version_edit.setText(suggested)
        self.version_hint.setText(f"上次版本 v{last_version}，已自动递增" if last_version else "首次构建；同名工具再次构建自动递增")
        last_output = load_last_output_dir(self.history_path)
        self.output_edit.setText(str(last_output if last_output is not None else self._default_output))
        self.output_edit.setCursorPosition(0)
        frames = self.protocol.frames
        largest = 0
        for frame in frames:
            try:
                largest = max(largest, frame.frame_size)
            except ProtocolError:
                pass
        self.protocol_label.setText(
            f"{self.protocol.name} · 共 {len(frames)} 帧 · "
            f"{len(self.protocol.rx_frames)} 接收 / {len(self.protocol.tx_frames)} 发送"
            + (f" · 最大帧 {largest} 字节" if largest else "")
        )

    # ------------------------------------------------------------------ 字段联动
    def _on_name_edited(self, text: str) -> None:
        if not self._exe_user_edited:
            self.exe_edit.blockSignals(True)
            self.exe_edit.setText(_derive_exe_name(text))
            self.exe_edit.blockSignals(False)
        self._on_preview_changed()

    def _on_exe_edited(self, _text: str) -> None:
        self._exe_user_edited = True
        self._on_preview_changed()

    def _on_preview_changed(self, *_args) -> None:
        self._update_preview()

    def _update_preview(self) -> None:
        name = self.name_edit.text().strip() or "（待填写）"
        exe_name = self.exe_edit.text().strip() or "（待填写）"
        out_dir = self.output_edit.text().strip() or "（待选择）"
        version = self.version_edit.text().strip() or "（待填写）"
        self.preview_label.setText(f"工具：{name}    ·    将生成：{out_dir}\\{exe_name}.exe    ·    版本号 v{version}")

    def _on_browse_output(self) -> None:
        start = self.output_edit.text().strip()
        if not start or not Path(start).expanduser().is_dir():
            remembered = load_last_output_dir(self.history_path)
            start = str(remembered if remembered is not None else self._default_output)
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", start)
        if path:
            self.output_edit.setText(path)

    def _on_use_default_output(self) -> None:
        self.output_edit.setText(str(self._default_output))
        self.output_edit.setCursorPosition(0)

    # ------------------------------------------------------------------ 构建
    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _set_state(self, text: str, color: str) -> None:
        self.state_label.setText(text)
        self.state_label.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.name_edit, self.version_edit, self.exe_edit, self.output_edit):
            widget.setEnabled(not busy)
        self.btn_start.setEnabled(not busy)
        self.btn_start.setText("构建中…" if busy else "开始生成")
        self.btn_cancel.setText("取消构建" if busy else "关闭")
        self.btn_cancel.setEnabled(True)

    def _validate_inputs(self) -> tuple[str, str, str, str] | None:
        name = self.name_edit.text().strip()
        if not name:
            self._show_input_error("请填写工具名称")
            return None
        try:
            version = normalize_version(self.version_edit.text())
        except ValueError as exc:
            self._show_input_error(str(exc))
            return None
        try:
            exe_name = sanitize_exe_name(self.exe_edit.text())
        except ValueError as exc:
            self._show_input_error(str(exc))
            return None
        out_text = self.output_edit.text().strip()
        if not out_text:
            self._show_input_error("请选择输出目录")
            return None
        return name, version, exe_name, out_text

    def _show_input_error(self, message: str) -> None:
        self.result_label.setText(message)
        self.result_label.setStyleSheet(f"color: {COLORS['red']}; font-size: 12px;")
        self._set_state("参数有误", COLORS["red"])
        QMessageBox.warning(self, "无法生成", message)

    def _on_start(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if getattr(sys, "frozen", False):
            self._show_input_error("当前程序已是打包后的 EXE，请在源码环境中运行 python main.py 再生成新的 EXE")
            return
        if not pyinstaller_available():
            self._show_input_error("未安装 PyInstaller，请先执行：pip install pyinstaller")
            return
        checked = self._validate_inputs()
        if checked is None:
            return
        name, version, exe_name, out_text = checked
        try:
            prepared = prepare_build(self.protocol, name, version, exe_name, out_text)
        except (ProtocolError, ValueError, RuntimeError, OSError) as exc:
            self._show_input_error(str(exc))
            return
        self.version_edit.setText(version)
        self.exe_edit.setText(exe_name)
        self._prepared = prepared
        self._cancel_requested = False
        self._close_after_cancel = False
        self._last_exe = None
        self.log_view.clear()
        self._append_log(
            f"> 源码目录：{Path(prepared.source_root).name}  ·  PyInstaller --onefile --windowed --name {exe_name}"
        )
        self._append_log(f"> 内置协议：{prepared.protocol_file.name} · 版本资源：v{version}")
        self._append_log("正在启动 PyInstaller，首次打包需要复制 Qt 运行库，请耐心等待…")
        self.result_label.setText("")
        self._set_state("正在构建…", COLORS["amber"])
        self.btn_open_dir.setEnabled(False)
        self._set_busy(True)

        worker = BuildWorker(prepared, build_command(prepared), self)
        worker.log.connect(self._append_log)
        worker.succeeded.connect(self._on_success)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_success(self, path: str) -> None:
        self._last_exe = Path(path)
        if self._prepared is not None:
            record_build_version(self.history_path, self._prepared.tool_name, self._prepared.version)
            record_last_output_dir(self.history_path, self._prepared.output_dir)
        size_mb = 0.0
        try:
            size_mb = self._last_exe.stat().st_size / (1024 * 1024)
        except OSError:
            pass
        self._append_log(f"构建完成：{path}" + (f"（{size_mb:.1f} MB）" if size_mb else ""))
        self.result_label.setText(f"已生成：{path}\n双击即可运行；版本号与工具名称已写入 EXE 属性与程序界面。")
        self.result_label.setStyleSheet(f"color: {COLORS['green']}; font-size: 12px; font-weight: 600;")
        self._set_state("构建成功", COLORS["green"])
        self._set_busy(False)
        self.btn_open_dir.setEnabled(True)
        self.version_hint.setText("同名工具再次构建将自动递增版本号")
        self.built.emit(path)

    def _on_failed(self, message: str) -> None:
        self._append_log(message)
        if self._cancel_requested:
            self.result_label.setText("已取消构建，可修改参数后重新生成。")
            self.result_label.setStyleSheet(f"color: {COLORS['amber']}; font-size: 12px;")
            self._set_state("已取消", COLORS["amber"])
        else:
            self.result_label.setText("构建失败，请查看日志中的错误信息（常见原因：依赖缺失或文件被占用）。")
            self.result_label.setStyleSheet(f"color: {COLORS['red']}; font-size: 12px;")
            self._set_state("构建失败", COLORS["red"])
        self._set_busy(False)

    def _on_worker_finished(self) -> None:
        worker = self._worker
        self._worker = None
        prepared = self._prepared
        self._prepared = None
        if worker is not None:
            worker.deleteLater()
        if prepared is not None:
            shutil.rmtree(prepared.build_dir, ignore_errors=True)
        if self._close_after_cancel:
            self.accept()

    def _on_cancel_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._cancel_requested = True
            self._close_after_cancel = True
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.setText("正在取消…")
            self._set_state("正在取消构建…", COLORS["amber"])
            self._worker.cancel()
            return
        self.reject()

    def _on_open_output(self) -> None:
        target = self._last_exe.parent if self._last_exe is not None else Path(self.output_edit.text().strip() or ".")
        if target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            self._cancel_requested = True
            self._close_after_cancel = True
            self._worker.cancel()
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.setText("正在取消…")
            self._set_state("正在取消构建…", COLORS["amber"])
            event.ignore()
            return
        super().closeEvent(event)
