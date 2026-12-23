"""主窗口：侧边导航、串口连接栏、五个功能页面与全局状态协调。"""
from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .demo import DemoNavigator, make_demo_protocol
from .frames_page import FramesPage
from .models import ProtocolDef, ProtocolError
from .navigation import NavigationAnalyzer
from .overview_page import OverviewPage
from .protocol import ParseResult, StreamDecoder
from .protocol_page import ProtocolEditorWidget, sanitize_filename
from .records_page import RecordsPage
from .send_page import SendPage
from .serial_worker import SerialSettings, SerialWorker
from .storage import export_navigation_csv, export_records_csv
from .theme import COLORS, FONT_FAMILY
from .widgets import (
    elide_text,
    make_label,
    make_nav_icon,
    page_header,
    status_stylesheet,
)

try:
    from serial.tools import list_ports
except Exception:  # pragma: no cover - pyserial 缺失时仍可使用演示设备
    list_ports = None  # type: ignore[assignment]

APP_TITLE = "NavHost · 协议解析上位机"
DEMO_PORT_LABEL = "演示设备（模拟导航接收机）"
DEMO_DATA = "DEMO"
BAUD_RATES = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
DEFAULT_BAUD = 115200
MAX_RECORDS = 5000
MAX_NAV_SAMPLES = 5000

NAV_ITEMS = [
    ("dashboard", "导航总览"),
    ("frames", "帧解析"),
    ("send", "组帧发送"),
    ("config", "协议配置"),
    ("records", "数据记录"),
]

PARITY_LABELS = [("无校验 (N)", "N"), ("偶校验 (E)", "E"), ("奇校验 (O)", "O"), ("标志校验 (M)", "M"), ("空格校验 (S)", "S")]
FLOW_LABELS = [("无流控", "none"), ("硬件流控 (RTS/CTS)", "rtscts"), ("软件流控 (XON/XOFF)", "xonxoff")]


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def _documents_dir() -> Path:
    docs = Path.home() / "Documents"
    return docs if docs.exists() else Path.home()


def _timestamp_name() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def load_initial_protocol(profiles_dir: Path) -> ProtocolDef:
    profiles_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(profiles_dir.glob("*.json")):
        try:
            return ProtocolDef.load(path)
        except Exception:
            continue
    with_existing_demo = profiles_dir / f"{make_demo_protocol().name}.json"
    if with_existing_demo.exists():
        return make_demo_protocol()
    demo = make_demo_protocol()
    demo.save(with_existing_demo)
    return demo


class SerialSettingsDialog(QDialog):
    """数据位 / 校验位 / 停止位 / 流控配置对话框。"""

    def __init__(self, settings: SerialSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._original = settings
        self.setWindowTitle("串口参数设置")
        self.setModal(True)
        self.setMinimumWidth(410)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        title = QLabel("串口参数")
        title.setObjectName("CardTitle")
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        root.addWidget(title)
        hint = make_label("配置数据位、校验位、停止位与流控方式；端口和波特率在顶部工具栏选择。", "Faint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        grid = QGridLayout()
        grid.setContentsMargins(0, 6, 0, 4)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)
        grid.setColumnMinimumWidth(0, 82)
        grid.setColumnStretch(1, 1)

        self.bytesize_combo = QComboBox()
        for bits in (5, 6, 7, 8):
            self.bytesize_combo.addItem(f"{bits} 位", bits)
        self.parity_combo = QComboBox()
        for label, key in PARITY_LABELS:
            self.parity_combo.addItem(label, key)
        self.stopbits_combo = QComboBox()
        for value, label in ((1.0, "1 位"), (1.5, "1.5 位"), (2.0, "2 位")):
            self.stopbits_combo.addItem(label, value)
        self.flow_combo = QComboBox()
        for label, key in FLOW_LABELS:
            self.flow_combo.addItem(label, key)

        self._select_data(self.bytesize_combo, settings.bytesize)
        self._select_data(self.parity_combo, settings.parity)
        self._select_data(self.stopbits_combo, float(settings.stopbits))
        self._select_data(self.flow_combo, settings.flow)

        for row, (caption, widget) in enumerate(
            (
                ("数据位", self.bytesize_combo),
                ("校验位", self.parity_combo),
                ("停止位", self.stopbits_combo),
                ("流 控", self.flow_combo),
            )
        ):
            grid.addWidget(make_label(caption, "FieldLabel"), row, 0)
            grid.addWidget(widget, row, 1)
        root.addLayout(grid)
        root.addSpacing(6)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("确定")
        btn_ok.setObjectName("Primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        btn_cancel.setMinimumWidth(84)
        btn_ok.setMinimumWidth(84)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)

    @staticmethod
    def _select_data(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def settings(self) -> SerialSettings:
        return replace(
            self._original,
            bytesize=int(self.bytesize_combo.currentData()),
            parity=str(self.parity_combo.currentData()),
            stopbits=float(self.stopbits_combo.currentData()),
            flow=str(self.flow_combo.currentData()),
        )


class MainWindow(QMainWindow):
    def __init__(
        self,
        profiles_dir: Path | None = None,
        *,
        app_name: str | None = None,
        app_version: str | None = None,
        embedded_protocol: Path | None = None,
        enable_demo: bool = True,
    ) -> None:
        super().__init__()
        self.profiles_dir = Path(profiles_dir) if profiles_dir else (Path(__file__).resolve().parent.parent / "profiles")
        self.app_name = (app_name or "").strip() or "NavHost"
        self.app_version = str(app_version or __version__).strip() or __version__
        self.enable_demo = bool(enable_demo)
        self._embedded_protocol = Path(embedded_protocol) if embedded_protocol else None
        self.protocol: ProtocolDef = self._load_initial_protocol()
        self.channel_count = max(1, int(self.protocol.channel_count))
        self.selected_channel = 1
        self.channel_settings: dict[int, SerialSettings] = {
            ch: SerialSettings() for ch in range(1, self.channel_count + 1)
        }
        self.channel_ports: dict[int, str | None] = {
            ch: None for ch in range(1, self.channel_count + 1)
        }
        self.decoders: dict[int, StreamDecoder] = {
            ch: StreamDecoder(self.protocol, channel=ch)
            for ch in range(1, self.channel_count + 1)
        }
        self.decoder = self.decoders[1]
        self.analyzer = NavigationAnalyzer()
        self.records: list[ParseResult] = []
        self.serial_settings = self.channel_settings[1]
        self.serial_workers: dict[int, SerialWorker] = {}
        self.serial_worker: SerialWorker | None = None
        self.demo_mode = False
        self.demo_channels: set[int] = set()
        self.connected_channels: set[int] = set()
        self._connecting_channels: set[int] = set()
        self.connected = False
        self._channel_ui_loading = False
        self._port_scan_items: list[tuple[str, str]] = []
        self._nav_dirty = False
        self.demo_navigator = DemoNavigator(self.protocol)
        self._toast_kind = "info"

        if app_name is None:
            self.setWindowTitle(f"{APP_TITLE} v{self.app_version}")
        else:
            self.setWindowTitle(f"{self.app_name} v{self.app_version}")
        self.setMinimumSize(1360, 900)
        self.resize(1560, 960)

        self._build_ui()
        self._bind_shortcuts()

        self.demo_timer = QTimer(self)
        self.demo_timer.setInterval(100)
        self.demo_timer.timeout.connect(self._on_demo_tick)

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(100)
        self._ui_timer.timeout.connect(self._on_ui_tick)
        self._ui_timer.start()

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(2600)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._refresh_ports()
        self._apply_initial_protocol()
        self._set_connected(False)
        self._update_serial_cfg_button()

    def _load_initial_protocol(self) -> ProtocolDef:
        if self._embedded_protocol is not None and self._embedded_protocol.exists():
            try:
                proto = ProtocolDef.load(self._embedded_protocol)
                proto.validate()
                self.profiles_dir.mkdir(parents=True, exist_ok=True)
                target = self.profiles_dir / f"{sanitize_filename(proto.name)}.json"
                if not target.exists():
                    proto.save(target)
                return proto
            except (OSError, ProtocolError):
                pass
        return load_initial_protocol(self.profiles_dir)

    # ================================================================== 界面构建
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("AppRoot")
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_sidebar())

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)
        right_lay.addWidget(self._build_topbar())

        content = QWidget()
        content_lay = QVBoxLayout(content)
        content_lay.setContentsMargins(22, 18, 22, 18)
        content_lay.setSpacing(0)

        self.stack = QStackedWidget()
        self.overview_page = OverviewPage(enable_demo=self.enable_demo)
        self.frames_page = FramesPage()
        self.send_page = SendPage()
        self.protocol_page = ProtocolEditorWidget(self.profiles_dir, self.protocol)
        self.records_page = RecordsPage()
        for page in (
            self.overview_page,
            self.frames_page,
            self.send_page,
            self.protocol_page,
            self.records_page,
        ):
            self.stack.addWidget(page)
        content_lay.addWidget(self.stack, 1)
        right_lay.addWidget(content, 1)
        outer.addWidget(right, 1)

        # 信号连接
        self.overview_page.exportRequested.connect(self._export_nav_csv)
        self.overview_page.clearRequested.connect(self._clear_all_data)
        self.overview_page.manualReferenceChanged.connect(self._on_manual_reference_changed)
        self.overview_page.notify.connect(self._notify)
        self.send_page.notify.connect(self._notify)
        self.send_page.set_send_handler(self._send_tx_payload)
        self.protocol_page.protocolApplied.connect(self._on_protocol_applied)
        self.protocol_page.notify.connect(self._notify)
        self.records_page.exportRequested.connect(self._export_records_csv)
        self.records_page.clearRequested.connect(self._clear_records)

        # Toast 浮层
        self.toast = QLabel(central)
        self.toast.setVisible(False)
        self.toast.setTextFormat(Qt.TextFormat.PlainText)
        self.toast.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _build_sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(224)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(16, 22, 16, 16)
        lay.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(4, 0, 0, 0)
        brand_row.setSpacing(10)
        badge = QLabel(self.app_name[:1].upper() or "N")
        badge.setObjectName("BrandBadge")
        badge.setFixedSize(40, 40)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_row.addWidget(badge)
        brand_text = QVBoxLayout()
        brand_text.setContentsMargins(0, 0, 0, 0)
        brand_text.setSpacing(1)
        self.brand_title_label = QLabel(self.app_name)
        self.brand_title_label.setObjectName("BrandTitle")
        self.brand_title_label.setToolTip(self.app_name)
        title_units = sum(1.0 if ord(ch) > 127 else 0.58 for ch in self.app_name)
        if title_units > 7.2:
            shown_name = self.app_name if title_units <= 10.2 else elide_text(self.app_name, 10)
            shown_units = sum(1.0 if ord(ch) > 127 else 0.58 for ch in shown_name)
            title_px = max(12, min(18, int(136 / max(shown_units, 1.0)) - 1))
            self.brand_title_label.setText(shown_name)
            self.brand_title_label.setStyleSheet(f"font-size: {title_px}px;")
        self.brand_sub_label = QLabel(
            "专用协议解析上位机" if self.app_name != "NavHost" else "导航协议解析上位机"
        )
        self.brand_sub_label.setObjectName("BrandSub")
        brand_text.addWidget(self.brand_title_label)
        brand_text.addWidget(self.brand_sub_label)
        brand_row.addLayout(brand_text)
        brand_row.addStretch(1)
        lay.addLayout(brand_row)

        lay.addSpacing(22)
        section = QLabel("工 作 台")
        section.setObjectName("Faint")
        section.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 1px; padding-left: 8px;")
        lay.addWidget(section)
        lay.addSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[QPushButton] = []
        for index, (icon_name, label) in enumerate(NAV_ITEMS):
            btn = QPushButton(f"  {label}")
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setIcon(make_nav_icon(icon_name))
            btn.setIconSize(QSize(18, 18))
            btn.setMinimumHeight(42)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.nav_group.addButton(btn, index)
            self.nav_buttons.append(btn)
            lay.addWidget(btn)
        self.nav_group.idClicked.connect(self._switch_page)
        self.nav_buttons[0].setChecked(True)

        lay.addStretch(1)

        info = QFrame()
        info.setObjectName("SidebarInfo")
        info_lay = QVBoxLayout(info)
        info_lay.setContentsMargins(12, 11, 12, 12)
        info_lay.setSpacing(4)
        cap = QLabel("当前协议")
        cap.setObjectName("Faint")
        cap.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 1px;")
        info_lay.addWidget(cap)
        self.side_protocol = QLabel("—")
        self.side_protocol.setWordWrap(True)
        self.side_protocol.setStyleSheet(f"color: {COLORS['text']}; font-size: 13px; font-weight: 700;")
        info_lay.addWidget(self.side_protocol)
        self.side_protocol_meta = QLabel("—")
        self.side_protocol_meta.setObjectName("Faint")
        self.side_protocol_meta.setWordWrap(True)
        self.side_protocol_meta.setStyleSheet("font-size: 11px;")
        info_lay.addWidget(self.side_protocol_meta)
        self.side_stats = QLabel("定位样本 0 · 记录 0")
        self.side_stats.setObjectName("Faint")
        self.side_stats.setStyleSheet("font-size: 11px;")
        info_lay.addWidget(self.side_stats)
        self.version_label = QLabel(f"{self.app_name} v{self.app_version}")
        self.version_label.setObjectName("Faint")
        self.version_label.setStyleSheet("font-size: 10px;")
        info_lay.addWidget(self.version_label)
        lay.addWidget(info)
        return side

    def _build_topbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(64)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(22, 0, 22, 0)
        lay.setSpacing(8)

        lay.addWidget(make_label("通道", "Faint"))
        self.channel_combo = QComboBox()
        self.channel_combo.setMinimumWidth(76)
        self.channel_combo.setToolTip("选择要配置和查看的串口通道；连接时按协议通道数同时连接各已配置通道")
        for ch in range(1, self.channel_count + 1):
            self.channel_combo.addItem(f"CH{ch}", ch)
        self.channel_combo.currentIndexChanged.connect(self._on_channel_selected)
        lay.addWidget(self.channel_combo)

        lay.addWidget(make_label("数据源", "Faint"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(186)
        self.port_combo.setMaximumWidth(246)
        self.port_combo.setToolTip("选择当前通道的串口设备，或使用内置演示设备模拟导航接收机输出")
        self.port_combo.currentIndexChanged.connect(self._on_port_changed)
        lay.addWidget(self.port_combo)

        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setObjectName("Ghost")
        self.btn_refresh.setToolTip("重新扫描可用串口")
        self.btn_refresh.clicked.connect(self._refresh_ports)
        lay.addWidget(self.btn_refresh)

        vdiv1 = QFrame()
        vdiv1.setObjectName("VDivider")
        vdiv1.setFixedSize(1, 26)
        lay.addSpacing(6)
        lay.addWidget(vdiv1)
        lay.addSpacing(6)

        lay.addWidget(make_label("波特率", "Faint"))
        self.baud_combo = QComboBox()
        self.baud_combo.setMinimumWidth(98)
        for rate in BAUD_RATES:
            self.baud_combo.addItem(str(rate), rate)
        self.baud_combo.setCurrentIndex(BAUD_RATES.index(DEFAULT_BAUD))
        self.baud_combo.setToolTip("当前通道串口通信波特率（bps）")
        self.baud_combo.currentIndexChanged.connect(self._on_baud_changed)
        lay.addWidget(self.baud_combo)

        self.btn_serial_cfg = QPushButton("串口参数")
        self.btn_serial_cfg.setToolTip("配置数据位、校验位、停止位与流控")
        self.btn_serial_cfg.clicked.connect(self._open_serial_settings)
        lay.addWidget(self.btn_serial_cfg)

        lay.addStretch(1)

        self.status_pill = QLabel("未连接")
        self.status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_pill.setMinimumWidth(86)
        lay.addWidget(self.status_pill)
        lay.addSpacing(4)

        self.btn_connect = QPushButton("连接")
        self.btn_connect.setObjectName("Primary")
        self.btn_connect.setMinimumWidth(98)
        self.btn_connect.setMinimumHeight(34)
        self.btn_connect.clicked.connect(self._toggle_connection)
        lay.addWidget(self.btn_connect)
        return bar

    def _bind_shortcuts(self) -> None:
        for index in range(len(NAV_ITEMS)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda i=index: self._switch_page(i))

    # ================================================================== 通用 UI
    def _switch_page(self, index: int) -> None:
        if not (0 <= index < self.stack.count()):
            return
        self.stack.setCurrentIndex(index)
        button = self.nav_group.button(index)
        if button is not None and not button.isChecked():
            button.setChecked(True)

    def _notify(self, message: str, kind: str = "info") -> None:
        self._toast_kind = kind
        color = {
            "success": COLORS["green"],
            "warning": COLORS["amber"],
            "danger": COLORS["red"],
        }.get(kind, COLORS["accent"])
        self.toast.setText(message)
        self.toast.setStyleSheet(
            "QLabel {"
            f"background-color: {COLORS['surface_alt']};"
            f"color: {color};"
            f"border: 1px solid {color};"
            "border-radius: 10px;"
            "padding: 9px 18px;"
            "font-size: 12px;"
            "font-weight: 600;"
            "}"
        )
        self._position_toast()
        self.toast.setVisible(True)
        self.toast.raise_()
        self._toast_timer.start()

    def _position_toast(self) -> None:
        if not hasattr(self, "toast"):
            return
        central = self.centralWidget()
        if central is None:
            return
        self.toast.adjustSize()
        x = max(0, (central.width() - self.toast.width()) // 2)
        y = max(0, central.height() - self.toast.height() - 26)
        self.toast.move(x, y)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_toast()

    def _set_status(self, text: str, kind: str = "idle") -> None:
        self.status_pill.setText(text)
        if kind == "idle":
            self.status_pill.setStyleSheet(
                f"color: {COLORS['muted']}; background-color: rgba(255, 255, 255, 0.045);"
                f"border: 1px solid {COLORS['border']}; border-radius: 11px;"
                "padding: 4px 11px; font-size: 11px; font-weight: 600;"
            )
        else:
            self.status_pill.setStyleSheet(status_stylesheet(kind))

    def _update_serial_cfg_button(self) -> None:
        s = self.serial_settings
        stop = f"{s.stopbits:g}"
        summary = f"{s.bytesize}{s.parity}{stop}"
        flow = {"none": "无流控", "rtscts": "RTS/CTS", "xonxoff": "XON/XOFF"}.get(s.flow, s.flow)
        self.btn_serial_cfg.setText(f"串口参数 {summary}")
        self.btn_serial_cfg.setToolTip(
            f"通道 CH{self.selected_channel} 串口帧格式：{s.bytesize} 数据位 · "
            f"{dict(PARITY_LABELS).get(s.parity, s.parity)} · 停止位 {stop} · {flow}\n"
            "点击修改当前通道的数据位 / 校验位 / 停止位 / 流控"
        )

    def _update_sidebar_protocol(self) -> None:
        p = self.protocol
        self.side_protocol.setText(p.name)
        self.side_protocol_meta.setText(
            f"{len(p.rx_frames)} 个接收帧 · {len(p.tx_frames)} 个发送帧 · {p.channel_count} 个串口通道"
        )

    def _update_sidebar_stats(self) -> None:
        self.side_stats.setText(f"定位样本 {len(self.analyzer.samples)} · 记录 {len(self.records)}")

    # ================================================================== 多通道串口与连接
    def _scan_serial_ports(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        if list_ports is None:
            return items
        try:
            ports = sorted(list_ports.comports(), key=lambda p: p.device)
        except Exception:
            ports = []
        for port in ports:
            desc = port.description or ""
            text = f"{port.device} — {desc}" if desc and desc != "n/a" else port.device
            items.append((text, port.device))
        return items

    def _rebuild_port_combo(self, channel: int | None = None) -> None:
        ch = self.selected_channel if channel is None else int(channel)
        saved = self.channel_ports.get(ch)
        items: list[tuple[str, str | None]] = []
        if ch > 1:
            items.append(("请选择串口…", None))
        if self.enable_demo:
            items.append((DEMO_PORT_LABEL, DEMO_DATA))
        items.extend(self._port_scan_items)
        if not self.enable_demo and not self._port_scan_items:
            items.append(("未发现串口，点击「刷新」重试", None))
        self.port_combo.blockSignals(True)
        self.port_combo.clear()
        for text, data in items:
            self.port_combo.addItem(text, data)
        index = -1
        if saved is not None:
            index = self.port_combo.findData(saved)
        if index < 0:
            index = 0 if self.port_combo.count() else -1
        self.port_combo.setCurrentIndex(index)
        data = self.port_combo.currentData() if index >= 0 else None
        self.channel_ports[ch] = data
        self.port_combo.blockSignals(False)
        if ch in self.connected_channels:
            self.port_combo.setToolTip(f"通道 CH{ch} 已连接，断开后可重新配置串口")
        else:
            self.port_combo.setToolTip(
                f"选择通道 CH{ch} 的串口设备"
                + ("，或使用内置演示设备模拟导航接收机输出" if self.enable_demo else "并设置通信参数")
            )

    def _refresh_ports(self) -> None:
        if self.connected or self._connecting_channels:
            return
        self._port_scan_items = self._scan_serial_ports()
        self._rebuild_port_combo(self.selected_channel)

    def _load_channel_ui(self) -> None:
        ch = self.selected_channel
        self.serial_settings = self.channel_settings.setdefault(ch, SerialSettings())
        self._channel_ui_loading = True
        self._rebuild_port_combo(ch)
        baud_index = self.baud_combo.findData(int(self.serial_settings.baudrate))
        if baud_index < 0:
            baud_index = self.baud_combo.findData(DEFAULT_BAUD)
        self.baud_combo.setCurrentIndex(baud_index if baud_index >= 0 else 0)
        self._channel_ui_loading = False
        self._update_serial_cfg_button()

    def _on_channel_selected(self, index: int) -> None:
        if self._channel_ui_loading or index < 0:
            return
        ch = self.channel_combo.itemData(index)
        if ch is None:
            return
        self.selected_channel = int(ch)
        self._load_channel_ui()
        self._update_connection_status()

    def _on_port_changed(self, index: int) -> None:
        if self._channel_ui_loading or index < 0:
            return
        self.channel_ports[self.selected_channel] = self.port_combo.itemData(index)

    def _on_baud_changed(self, index: int) -> None:
        if self._channel_ui_loading or index < 0:
            return
        baud = self.baud_combo.itemData(index)
        if not baud:
            return
        settings = self.channel_settings.setdefault(self.selected_channel, SerialSettings())
        settings.baudrate = int(baud)
        self.serial_settings = settings

    def _fixed_settings_for_connect(self, port: str, channel: int | None = None) -> SerialSettings:
        ch = self.selected_channel if channel is None else int(channel)
        base = self.channel_settings.get(ch, SerialSettings())
        baud = base.baudrate or DEFAULT_BAUD
        return replace(base, port=port, baudrate=int(baud))

    def _open_serial_settings(self) -> None:
        ch = self.selected_channel
        base = self.channel_settings.setdefault(ch, SerialSettings())
        current_port = self.channel_ports.get(ch)
        if current_port and current_port != DEMO_DATA:
            base = replace(base, port=str(current_port))
        dialog = SerialSettingsDialog(base, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.channel_settings[ch] = dialog.settings()
            self.serial_settings = self.channel_settings[ch]
            self._update_serial_cfg_button()
            self._notify(f"通道 CH{ch} 串口参数已更新", "success")

    def _sync_connection_ui(self) -> None:
        busy = bool(self._connecting_channels)
        editable = not self.connected and not busy
        self.port_combo.setEnabled(editable)
        self.baud_combo.setEnabled(editable)
        self.btn_refresh.setEnabled(editable)
        self.btn_serial_cfg.setEnabled(editable)
        self.btn_connect.setEnabled(not busy)
        if busy:
            self.btn_connect.setText("连接中…")
            self.btn_connect.setObjectName("Primary")
        elif self.connected:
            self.btn_connect.setText("断开连接")
            self.btn_connect.setObjectName("Danger")
        else:
            self.btn_connect.setText("连接")
            self.btn_connect.setObjectName("Primary")
        _repolish(self.btn_connect)
        self.send_page.set_connected_channels(self.connected_channels)
        self._update_connection_status()

    def _update_connection_status(self) -> None:
        total = self.channel_count
        active = [ch for ch in range(1, total + 1) if ch in self.connected_channels]
        connected = len(active)
        lines: list[str] = []
        for ch in range(1, total + 1):
            if ch in self.connected_channels:
                if ch in self.demo_channels:
                    state = "演示采集中"
                else:
                    settings = self.channel_settings.get(ch)
                    state = f"已连接 {settings.port if settings else ''}".strip()
            elif ch in self._connecting_channels:
                state = "连接中"
            else:
                state = "未连接"
            lines.append(f"CH{ch}：{state}")
        detail = "\n".join(lines)
        self.channel_combo.setToolTip("选择要配置和查看的串口通道\n" + detail)
        self.status_pill.setToolTip(detail)
        if self._connecting_channels and connected == 0:
            self._set_status("连接中…", "info")
        elif connected:
            demo_only = bool(self.connected_channels) and self.connected_channels <= self.demo_channels
            if total == 1:
                if demo_only:
                    self._set_status("演示采集中", "info")
                else:
                    port = self.channel_settings.get(1).port if self.channel_settings.get(1) else ""
                    self._set_status(f"已连接 {port}".strip(), "success")
            else:
                label = "演示采集中" if demo_only else "已连接"
                self._set_status(f"{label} {connected}/{total}", "info" if demo_only or connected < total else "success")
        else:
            self._set_status("未连接", "idle")

    def _set_connected(self, connected: bool) -> None:
        if not connected:
            self.connected_channels.clear()
            self.demo_channels.clear()
            self.demo_mode = False
        self.connected = bool(self.connected_channels)
        self._sync_connection_ui()

    def _toggle_connection(self) -> None:
        if self.connected:
            self._disconnect()
        elif self._connecting_channels:
            return
        else:
            self._connect()

    def _connect(self) -> None:
        if self.connected or self._connecting_channels:
            return
        demo_channels: set[int] = set()
        targets: list[tuple[int, str]] = []
        skipped: list[int] = []
        for ch in range(1, self.channel_count + 1):
            data = self.channel_ports.get(ch)
            if data == DEMO_DATA:
                if self.enable_demo:
                    demo_channels.add(ch)
                else:
                    skipped.append(ch)
            elif data:
                targets.append((ch, str(data)))
            else:
                skipped.append(ch)
        if not demo_channels and not targets:
            if self.channel_count > 1:
                message = "请先为需要使用的通道选择串口（或演示设备）后再连接"
            elif self.enable_demo:
                message = "未发现可用串口，可使用演示设备体验"
            else:
                message = "未发现可用串口，请检查设备连接后点击「刷新」"
            self._notify(message, "warning")
            return
        if skipped:
            skipped_text = "、".join(f"CH{ch}" for ch in skipped)
            self.frames_page.log(f"以下通道未配置串口，本次跳过：{skipped_text}", "info")

        if demo_channels:
            self.demo_mode = True
            self.demo_channels = set(demo_channels)
            self.connected_channels.update(demo_channels)
            self.demo_navigator = DemoNavigator(self.protocol)
            self.demo_navigator.reset()
            for ch in sorted(demo_channels):
                self.frames_page.log(
                    f"CH{ch} 已连接演示设备（模拟导航接收机），10 Hz 输出模拟定位帧",
                    "success",
                )

        for ch, port in targets:
            settings = self._fixed_settings_for_connect(port, ch)
            self.channel_settings[ch] = settings
            worker = SerialWorker(settings)
            worker.opened.connect(lambda p, c=ch: self._on_serial_opened(c, p))
            worker.bytes_received.connect(lambda data, c=ch: self._handle_rx_bytes(data, c))
            worker.error_occurred.connect(lambda msg, c=ch: self._on_serial_error(c, msg))
            worker.closed.connect(lambda c=ch: self._on_serial_closed(c))
            self.serial_workers[ch] = worker
            self._connecting_channels.add(ch)
        self.serial_worker = self.serial_workers.get(1)
        self.connected = bool(self.connected_channels)
        self._sync_connection_ui()

        if demo_channels and not targets:
            self._notify(f"已连接演示设备（{len(demo_channels)} 个通道），开始模拟输出定位数据", "success")
            self._on_demo_tick()
            self.demo_timer.start()
        elif targets:
            desc = "、".join(f"CH{ch}:{port}" for ch, port in targets)
            self.frames_page.log(f"正在连接串口：{desc}", "info")
        for ch, _port in targets:
            worker = self.serial_workers.get(ch)
            if worker is not None:
                worker.start()
        if demo_channels and targets:
            self._on_demo_tick()
            self.demo_timer.start()

    def _disconnect(self) -> None:
        self.demo_timer.stop()
        had_connection = bool(self.connected_channels or self._connecting_channels or self.demo_channels)
        workers = list(self.serial_workers.items())
        self.serial_workers.clear()
        self._connecting_channels.clear()
        for _ch, worker in workers:
            worker.blockSignals(True)
            try:
                worker.stop()
                worker.wait(1200)
            except Exception:
                pass
            worker.deleteLater()
        self.serial_worker = None
        was_demo = bool(self.demo_channels)
        demo_channels = sorted(self.demo_channels)
        self.demo_channels.clear()
        self.demo_mode = False
        if was_demo:
            self.frames_page.log(f"已断开演示设备：{'、'.join(f'CH{ch}' for ch in demo_channels)}", "info")
        if workers:
            self.frames_page.log("串口已断开", "info")
        self._set_connected(False)
        if had_connection:
            self._notify("已断开连接", "info")

    def _on_serial_opened(self, channel: int, port: str) -> None:
        worker = self.sender()
        if worker is not self.serial_workers.get(channel) or not isinstance(worker, SerialWorker):
            return
        self._connecting_channels.discard(channel)
        self.connected_channels.add(channel)
        self.channel_settings[channel] = worker.settings
        self.serial_worker = self.serial_workers.get(1)
        self.connected = bool(self.connected_channels)
        self._sync_connection_ui()
        self.frames_page.log(
            f"CH{channel} 串口 {port} 已打开：{worker.settings.baudrate} bps，"
            f"{worker.settings.bytesize}{worker.settings.parity}{worker.settings.stopbits:g}，"
            f"流控 {worker.settings.flow}",
            "success",
        )
        self._notify(f"CH{channel} 已连接串口 {port}", "success")

    def _on_serial_error(self, channel: int, message: str) -> None:
        self.frames_page.log(f"CH{channel} 串口错误：{message}", "danger")
        self._notify(f"CH{channel} 串口错误：{message}", "danger")

    def _on_serial_closed(self, channel: int) -> None:
        worker = self.sender()
        if worker is not self.serial_workers.get(channel):
            return
        self.serial_workers.pop(channel, None)
        self._connecting_channels.discard(channel)
        was_connected = channel in self.connected_channels
        self.connected_channels.discard(channel)
        if isinstance(worker, SerialWorker):
            try:
                worker.wait(400)
            except Exception:
                pass
            worker.deleteLater()
        self.serial_worker = self.serial_workers.get(1)
        self.connected = bool(self.connected_channels)
        self._sync_connection_ui()
        if was_connected:
            self._notify(f"CH{channel} 串口连接已断开", "warning")
            self.frames_page.log(f"CH{channel} 串口连接已断开", "warning")

    def _on_demo_tick(self) -> None:
        if not self.demo_mode or not self.demo_channels:
            return
        try:
            frames = self.demo_navigator.next_channel_frames()
        except Exception as exc:
            self.demo_timer.stop()
            lost = set(self.demo_channels)
            self.demo_channels.clear()
            self.demo_mode = False
            self.connected_channels -= lost
            self.frames_page.log(f"演示设备生成数据失败：{exc}", "danger")
            self._notify(f"演示设备生成数据失败：{exc}", "danger")
            self._set_connected(bool(self.connected_channels))
            return
        for channel, raw in frames:
            if channel in self.demo_channels:
                self._handle_rx_bytes(raw, channel)

    # ================================================================== 数据解析入口
    def _handle_rx_bytes(self, data: bytes, channel: int = 1) -> None:
        if not data:
            return
        decoder = self.decoders.get(int(channel))
        if decoder is None:
            return
        frames, errors = decoder.feed(data)
        for error in errors:
            self.frames_page.add_error(error)
        for result in frames:
            self._ingest_result(result)
        self.frames_page.update_stats(
            sum(d.frames_ok for d in self.decoders.values()),
            sum(d.frames_bad for d in self.decoders.values()),
            sum(d.discarded_bytes for d in self.decoders.values()),
        )

    def _ingest_result(self, result: ParseResult) -> None:
        self.records.append(result)
        if len(self.records) > MAX_RECORDS:
            del self.records[: len(self.records) - MAX_RECORDS]
        self.records_page.add_record(result)
        self.frames_page.add_frame(result)
        sample = self.analyzer.add(result)
        if sample is not None:
            samples = self.analyzer.samples
            if len(samples) > MAX_NAV_SAMPLES:
                del samples[: len(samples) - MAX_NAV_SAMPLES]
            self._nav_dirty = True
        self.overview_page.push_stream(result)

    def _send_tx_payload(self, raw: bytes, result: ParseResult) -> bool:
        channel = int(result.channel or (result.frame.channel if result.frame is not None else 1))
        if channel in self.demo_channels:
            self._ingest_result(result)
            return True
        if channel not in self.connected_channels:
            self._notify(f"通道 CH{channel} 未连接，无法下发", "warning")
            return False
        worker = self.serial_workers.get(channel)
        if worker is None or not worker.write(raw):
            return False
        self._ingest_result(result)
        return True

    def _on_ui_tick(self) -> None:
        if self._nav_dirty:
            self._nav_dirty = False
            self.overview_page.refresh(self.analyzer)
        self._update_sidebar_stats()

    def _on_manual_reference_changed(self, reference) -> None:
        self.analyzer.set_manual_reference(reference)
        self._nav_dirty = False
        self.overview_page.refresh(self.analyzer)
        if reference is not None:
            self.frames_page.log(f"已应用手动参考位置：{reference.describe()}", "success")
            self._notify("已应用手动参考位置", "success")
        else:
            self.frames_page.log("已清除手动参考位置，恢复使用帧内参考字段（如有）", "info")
            self._notify("已清除手动参考位置", "info")

    # ================================================================== 协议切换与清空
    def _apply_initial_protocol(self) -> None:
        self.frames_page.set_protocol(self.protocol)
        self.records_page.set_protocol(self.protocol)
        self.send_page.set_protocol(self.protocol)
        self.overview_page.clear()
        self._update_sidebar_protocol()
        self._update_sidebar_stats()

    def _reconfigure_channels_for_protocol(self, protocol: ProtocolDef) -> None:
        new_count = max(1, int(protocol.channel_count))
        had_connection = bool(self.connected_channels or self._connecting_channels or self.demo_channels)
        if had_connection and new_count != self.channel_count:
            self._disconnect()
            self.frames_page.log(
                "协议串口通道数已变化，已断开原有连接，请按新通道重新配置并连接",
                "info",
            )
        self.channel_count = new_count
        for ch in range(1, new_count + 1):
            self.channel_settings.setdefault(ch, SerialSettings())
            self.channel_ports.setdefault(ch, None)
        self.selected_channel = min(self.selected_channel, new_count)
        self.decoders = {ch: StreamDecoder(protocol, channel=ch) for ch in range(1, new_count + 1)}
        self.decoder = self.decoders[1]
        self._channel_ui_loading = True
        self.channel_combo.clear()
        for ch in range(1, new_count + 1):
            self.channel_combo.addItem(f"CH{ch}", ch)
        idx = self.channel_combo.findData(self.selected_channel)
        self.channel_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._channel_ui_loading = False
        self._load_channel_ui()

    def _on_protocol_applied(self, protocol: ProtocolDef) -> None:
        self.protocol = protocol
        self._reconfigure_channels_for_protocol(protocol)
        self.analyzer.reset()
        self.records.clear()
        self._nav_dirty = False
        self.overview_page.clear()
        self.frames_page.set_protocol(protocol)
        self.records_page.set_protocol(protocol)
        self.send_page.set_protocol(protocol)
        self.send_page.set_connected_channels(self.connected_channels)
        self.demo_navigator = DemoNavigator(protocol)
        self.demo_navigator.reset()
        self._update_sidebar_protocol()
        self._update_sidebar_stats()
        self._update_connection_status()
        self.frames_page.log(f"协议「{protocol.name}」已生效，解析缓存、记录与图表已重置", "success")
        if self.demo_mode:
            has_nav = any(
                frame.role_field("lat") is not None and frame.role_field("lon") is not None
                for frame in protocol.rx_frames
            )
            if not has_nav:
                self._notify("新协议未同时定义纬度/经度语义接收字段，演示设备将无法绘制轨迹", "warning")

    def _clear_all_data(self) -> None:
        for decoder in self.decoders.values():
            decoder.reset()
        self.analyzer.reset()
        self.records.clear()
        self._nav_dirty = False
        self.overview_page.clear()
        self.frames_page.clear()
        self.records_page.clear()
        self.frames_page.update_stats(0, 0, 0)
        self.frames_page.log("已清空定位数据与解析记录", "info")
        self._update_sidebar_stats()
        self._notify("已清空定位与记录数据", "info")

    def _clear_records(self) -> None:
        self.records.clear()
        self.records_page.clear()
        self._update_sidebar_stats()
        self._notify("已清空解析记录", "info")

    # ================================================================== CSV 导出
    def _export_nav_csv(self) -> None:
        samples = self.analyzer.samples
        if not samples:
            self._notify("暂无可导出的导航样本", "warning")
            return
        default = _documents_dir() / f"导航分析_{_timestamp_name()}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "导出导航分析 CSV", str(default), "CSV 文件 (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            count = export_navigation_csv(path, samples)
        except Exception as exc:
            self._notify(f"导出失败：{exc}", "danger")
            return
        self.frames_page.log(f"导航分析 CSV 已保存（{count} 条）：{path}", "success")
        self._notify(f"已导出 {count} 条导航样本", "success")

    def _export_records_csv(self) -> None:
        if not self.records:
            self._notify("暂无解析记录可导出", "warning")
            return
        default = _documents_dir() / f"解析记录_{_timestamp_name()}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "导出解析记录 CSV", str(default), "CSV 文件 (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            count = export_records_csv(path, self.records)
        except Exception as exc:
            self._notify(f"导出失败：{exc}", "danger")
            return
        self.frames_page.log(f"解析记录 CSV 已保存（{count} 行）：{path}", "success")
        self._notify(f"已导出 {count} 条解析记录", "success")

    # ================================================================== 关闭
    def closeEvent(self, event) -> None:  # noqa: N802
        self.demo_timer.stop()
        self._ui_timer.stop()
        workers = list(self.serial_workers.values())
        self.serial_workers.clear()
        self._connecting_channels.clear()
        self.serial_worker = None
        for worker in workers:
            worker.blockSignals(True)
            try:
                worker.stop()
                worker.wait(1200)
            except Exception:
                pass
            worker.deleteLater()
        super().closeEvent(event)
