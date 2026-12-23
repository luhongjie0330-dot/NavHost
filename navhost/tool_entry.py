"""由「生成 EXE」打包出的专用协议工具运行入口。"""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from .main_window import MainWindow
from .packaging import sanitize_exe_name
from .theme import apply_theme


def _embedded_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "embedded"
    return Path(__file__).resolve().parent.parent / "embedded"


def _user_profiles_dir(exe_name: str) -> Path:
    import tempfile

    slug = sanitize_exe_name(exe_name or "NavHostTool")
    candidates: list[Path] = []
    override = os.environ.get("NAVHOST_TOOL_DATA_DIR", "").strip()
    if override:
        candidates.append(Path(override) / slug / "profiles")
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    candidates.append(Path(base) / "NavHostTools" / slug / "profiles")
    candidates.append(Path(tempfile.gettempdir()) / "NavHostTools" / slug / "profiles")
    last_error: OSError | None = None
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError as exc:
            last_error = exc
    raise last_error or OSError("无法创建用户数据目录")


def _read_branding(embedded: Path) -> dict[str, str]:
    path = embedded / "branding.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {
        "name": str(data.get("name") or "NavHost 协议解析工具"),
        "version": str(data.get("version") or "1.0.0"),
        "exe_name": str(data.get("exe_name") or "NavHostTool"),
    }


def _write_smoke_log(path_text: str, payload: dict[str, object]) -> None:
    try:
        Path(path_text).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def run_tool() -> int:
    embedded = _embedded_dir()
    branding = _read_branding(embedded)
    protocol_file = embedded / "protocol.json"
    smoke_log = os.environ.get("NAVHOST_SMOKE_LOG", "")
    app = QApplication(sys.argv)
    app.setApplicationName(branding["name"])
    app.setApplicationDisplayName(f"{branding['name']} v{branding['version']}")
    app.setOrganizationName(branding["name"])
    app.setApplicationVersion(branding["version"])
    apply_theme(app)
    try:
        profiles_dir = _user_profiles_dir(branding["exe_name"])
        window = MainWindow(
            profiles_dir=profiles_dir,
            app_name=branding["name"],
            app_version=branding["version"],
            embedded_protocol=protocol_file if protocol_file.exists() else None,
            enable_demo=False,
        )
        window.show()
    except Exception as exc:  # pragma: no cover - 打包后启动失败时留下可诊断信息
        if smoke_log:
            _write_smoke_log(smoke_log, {"error": str(exc), "trace": traceback.format_exc()})
        else:
            QMessageBox.critical(None, "启动失败", f"程序启动失败：{exc}")
        return 1
    if smoke_log:
        def _finish_smoke() -> None:
            payload = {
                "app_name": window.app_name,
                "app_version": window.app_version,
                "window_title": window.windowTitle(),
                "brand_title": window.brand_title_label.text(),
                "brand_sub": window.brand_sub_label.text(),
                "version_label": window.version_label.text(),
                "protocol_name": window.protocol.name,
                "frame_names": [f.name for f in window.protocol.frames],
                "editor_protocol": window.protocol_page.working.name,
                "editor_frame": window.protocol_page.name_edit.text(),
                "filter_count": window.frames_page.filter_combo.count(),
                "demo_enabled": window.enable_demo,
                "send_frames": window.send_page.frame_combo.count(),
            }
            shot = os.environ.get("NAVHOST_SMOKE_SHOT", "")
            if shot:
                try:
                    window.grab().save(shot)
                except Exception:
                    pass
            _write_smoke_log(smoke_log, payload)
            window.close()
            app.quit()

        QTimer.singleShot(1300, _finish_smoke)
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_tool())
