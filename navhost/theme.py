"""界面主题：深海军蓝 + 青绿强调色的现代工程工作台风格。"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

COLORS = {
    "bg": "#070E1A",
    "bg_soft": "#0A1424",
    "sidebar": "#091321",
    "surface": "#0F1C2F",
    "surface_alt": "#13233A",
    "surface_hover": "#182B45",
    "border": "#1E3250",
    "border_light": "#2B466A",
    "text": "#E9F1FB",
    "text_soft": "#C3D2E5",
    "muted": "#8DA2BC",
    "faint": "#5F7694",
    "accent": "#2DD4BF",
    "accent_bright": "#5EEAD4",
    "accent_dark": "#0F766E",
    "blue": "#4F8DFF",
    "amber": "#F6B45C",
    "red": "#FF6B7A",
    "green": "#3DDC97",
    "purple": "#A78BFA",
    "pink": "#F472B6",
}

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FAMILY = "Cascadia Mono"


def qcolor(name: str, alpha: int | None = None) -> QColor:
    color = QColor(COLORS.get(name, name))
    if alpha is not None:
        color.setAlpha(alpha)
    return color


def build_stylesheet() -> str:
    c = COLORS
    return f"""
* {{
    outline: none;
}}
QWidget {{
    color: {c['text']};
    font-family: "{FONT_FAMILY}", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog, QWidget#Root {{
    background-color: {c['bg']};
}}
QLabel {{
    background: transparent;
}}
QLabel#Muted {{
    color: {c['muted']};
    font-size: 12px;
}}
QLabel#Faint {{
    color: {c['faint']};
    font-size: 12px;
}}
QLabel#CardTitle {{
    color: {c['text']};
    font-size: 15px;
    font-weight: 600;
}}
QLabel#CardHint {{
    color: {c['muted']};
    font-size: 12px;
}}
QLabel#PageTitle {{
    color: {c['text']};
    font-size: 24px;
    font-weight: 700;
}}
QLabel#PageSubtitle {{
    color: {c['muted']};
    font-size: 13px;
}}
QLabel#SectionLabel {{
    color: {c['muted']};
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
}}
QLabel#FieldLabel {{
    color: {c['text_soft']};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#Mono, QPlainTextEdit#Mono, QTextEdit#Mono {{
    font-family: "{MONO_FAMILY}", "Consolas", "Courier New", monospace;
    font-size: 12px;
}}
QLabel#BigValue {{
    color: {c['text']};
    font-size: 24px;
    font-weight: 700;
}}
QLabel#NavValue {{
    color: {c['text']};
    font-size: 16px;
    font-weight: 600;
}}
QLabel#MetricUnit {{
    color: {c['muted']};
    font-size: 12px;
}}
QLabel#ErrorText {{
    color: {c['red']};
    font-size: 12px;
}}
QLabel#AccentText {{
    color: {c['accent']};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#Pill {{
    background-color: rgba(45, 212, 191, 0.12);
    color: {c['accent']};
    border: 1px solid rgba(45, 212, 191, 0.30);
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}}

/* ---------- 侧边栏 ---------- */
QFrame#Sidebar {{
    background-color: {c['sidebar']};
    border-right: 1px solid {c['border']};
}}
QLabel#BrandBadge {{
    background-color: {c['accent']};
    color: #06221F;
    border-radius: 12px;
    font-size: 20px;
    font-weight: 800;
}}
QLabel#BrandTitle {{
    color: {c['text']};
    font-size: 18px;
    font-weight: 700;
    letter-spacing: 1px;
}}
QLabel#BrandSub {{
    color: {c['faint']};
    font-size: 10px;
    letter-spacing: 2px;
}}
QPushButton#NavButton {{
    background-color: transparent;
    border: none;
    border-radius: 10px;
    color: {c['muted']};
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    padding: 11px 14px;
}}
QPushButton#NavButton:hover {{
    background-color: rgba(255, 255, 255, 0.045);
    color: {c['text_soft']};
}}
QPushButton#NavButton:checked {{
    background-color: rgba(45, 212, 191, 0.13);
    color: {c['accent_bright']};
    font-weight: 700;
    border-left: 3px solid {c['accent']};
    padding-left: 11px;
}}
QFrame#SidebarInfo {{
    background-color: rgba(255, 255, 255, 0.03);
    border: 1px solid {c['border']};
    border-radius: 10px;
}}

/* ---------- 卡片 ---------- */
QFrame#Card {{
    background-color: {c['surface']};
    border: 1px solid {c['border']};
    border-radius: 14px;
}}
QFrame#CardSoft {{
    background-color: {c['surface_alt']};
    border: 1px solid {c['border']};
    border-radius: 10px;
}}
QFrame#TopBar {{
    background-color: {c['bg_soft']};
    border-bottom: 1px solid {c['border']};
}}
QFrame#Divider {{
    background-color: {c['border']};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QFrame#VDivider {{
    background-color: {c['border']};
    max-width: 1px;
    min-width: 1px;
    border: none;
}}

/* ---------- 按钮 ---------- */
QPushButton {{
    background-color: {c['surface_alt']};
    border: 1px solid {c['border_light']};
    border-radius: 8px;
    color: {c['text_soft']};
    padding: 7px 14px;
    font-size: 12px;
    font-weight: 600;
    min-height: 18px;
}}
QPushButton:hover {{
    background-color: {c['surface_hover']};
    border-color: {c['accent_dark']};
    color: {c['text']};
}}
QPushButton:pressed {{
    background-color: #0D1C30;
}}
QPushButton:disabled {{
    color: {c['faint']};
    background-color: #0C1829;
    border-color: {c['border']};
}}
QPushButton#Primary {{
    background-color: {c['accent']};
    border: 1px solid {c['accent']};
    color: #05201D;
    font-weight: 700;
}}
QPushButton#Primary:hover {{
    background-color: {c['accent_bright']};
    border-color: {c['accent_bright']};
    color: #05201D;
}}
QPushButton#Primary:pressed {{
    background-color: #20B8A5;
}}
QPushButton#Primary:disabled {{
    background-color: #17403E;
    border-color: #17403E;
    color: #5E8A86;
}}
QPushButton#Danger {{
    background-color: rgba(255, 107, 122, 0.12);
    border: 1px solid rgba(255, 107, 122, 0.45);
    color: {c['red']};
}}
QPushButton#Danger:hover {{
    background-color: rgba(255, 107, 122, 0.22);
}}
QPushButton#Ghost {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {c['muted']};
    padding: 6px 9px;
}}
QPushButton#Ghost:hover {{
    background-color: rgba(255, 255, 255, 0.06);
    color: {c['text']};
    border-color: {c['border']};
}}
QPushButton#FrameItem {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
    color: {c['muted']};
    font-size: 12px;
    font-weight: 500;
    text-align: left;
    padding: 8px 10px;
}}
QPushButton#FrameItem:hover {{
    background-color: rgba(255, 255, 255, 0.04);
    color: {c['text_soft']};
}}
QPushButton#FrameItem:checked {{
    background-color: rgba(45, 212, 191, 0.11);
    border: 1px solid rgba(45, 212, 191, 0.38);
    color: {c['text']};
    font-weight: 600;
}}
QScrollArea#EditorScroll {{
    background: transparent;
    border: none;
}}
QWidget#ScrollBody {{
    background: transparent;
}}
QPushButton#Small {{
    padding: 4px 10px;
    font-size: 11px;
    border-radius: 6px;
    min-height: 16px;
}}
QPushButton#SegButton {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {c['muted']};
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#SegButton:hover {{
    color: {c['text']};
}}
QPushButton#SegButton:checked {{
    background-color: {c['surface_hover']};
    border-color: {c['border_light']};
    color: {c['accent_bright']};
}}

/* ---------- 输入控件 ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: #0B1728;
    border: 1px solid {c['border']};
    border-radius: 8px;
    padding: 6px 10px;
    color: {c['text']};
    selection-background-color: {c['accent_dark']};
    min-height: 20px;
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
    border-color: {c['border_light']};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {c['accent']};
    background-color: #0C1A2D;
}}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    color: {c['faint']};
    background-color: #0A1322;
    border-color: #162840;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background-color: {c['surface_alt']};
    border: 1px solid {c['border_light']};
    border-radius: 8px;
    selection-background-color: rgba(45, 212, 191, 0.22);
    selection-color: {c['accent_bright']};
    padding: 4px;
    outline: none;
}}
QPlainTextEdit, QTextEdit {{
    background-color: #0B1728;
    border: 1px solid {c['border']};
    border-radius: 10px;
    padding: 10px;
    color: {c['text_soft']};
    selection-background-color: {c['accent_dark']};
}}
QPlainTextEdit:read-only, QTextEdit:read-only {{
    background-color: #0A1526;
}}

/* ---------- 表格 ---------- */
QTableWidget {{
    background-color: transparent;
    alternate-background-color: rgba(255, 255, 255, 0.018);
    border: none;
    gridline-color: transparent;
    selection-background-color: rgba(45, 212, 191, 0.16);
    selection-color: {c['text']};
    outline: none;
}}
QTableWidget::item {{
    padding: 5px 8px;
    border-bottom: 1px solid rgba(30, 50, 80, 0.55);
}}
QTableWidget::item:selected {{
    background-color: rgba(45, 212, 191, 0.14);
    color: {c['text']};
}}
QHeaderView::section {{
    background-color: transparent;
    color: {c['faint']};
    border: none;
    border-bottom: 1px solid {c['border']};
    padding: 7px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QTableCornerButton::section {{
    background-color: transparent;
    border: none;
}}
QTableWidget QComboBox {{
    padding: 2px 6px;
    min-height: 18px;
    border-radius: 5px;
    font-size: 11px;
}}
QTableWidget QPushButton {{
    padding: 2px 6px;
    min-height: 16px;
    border-radius: 5px;
    font-size: 11px;
    font-weight: 500;
    background-color: #0C1A2D;
    border-color: {c['border']};
}}
QTableWidget QPushButton:hover {{
    background-color: {c['surface_hover']};
    border-color: {c['accent_dark']};
    color: {c['text']};
}}
QTableWidget QPushButton#Ghost {{
    background-color: transparent;
    border-color: transparent;
    padding: 2px 4px;
}}
QTableWidget QLineEdit, QTableWidget QDoubleSpinBox {{
    padding: 2px 6px;
    min-height: 18px;
    border-radius: 5px;
    font-size: 11px;
    background-color: #0C1A2D;
    border-color: {c['border']};
}}

/* ---------- 滚动条 / 分割线 ---------- */
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #2A405E;
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: #3B587C;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: #2A405E;
    border-radius: 4px;
    min-width: 28px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0;
    height: 0;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}
QSplitter::handle {{
    background-color: {c['border']};
    width: 1px;
    height: 1px;
}}
QToolTip {{
    background-color: {c['surface_alt']};
    color: {c['text']};
    border: 1px solid {c['border_light']};
    padding: 5px 8px;
    border-radius: 5px;
}}
QCheckBox {{
    color: {c['text_soft']};
    spacing: 7px;
    font-size: 12px;
}}
QMessageBox {{
    background-color: {c['surface']};
}}
QMenu {{
    background-color: {c['surface_alt']};
    border: 1px solid {c['border_light']};
    border-radius: 8px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 18px;
    border-radius: 5px;
}}
QMenu::item:selected {{
    background-color: rgba(45, 212, 191, 0.18);
}}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(COLORS["bg"]))
    palette.setColor(QPalette.WindowText, QColor(COLORS["text"]))
    palette.setColor(QPalette.Base, QColor("#0B1728"))
    palette.setColor(QPalette.AlternateBase, QColor(COLORS["surface"]))
    palette.setColor(QPalette.ToolTipBase, QColor(COLORS["surface_alt"]))
    palette.setColor(QPalette.ToolTipText, QColor(COLORS["text"]))
    palette.setColor(QPalette.Text, QColor(COLORS["text"]))
    palette.setColor(QPalette.Button, QColor(COLORS["surface_alt"]))
    palette.setColor(QPalette.ButtonText, QColor(COLORS["text"]))
    palette.setColor(QPalette.BrightText, QColor(COLORS["red"]))
    palette.setColor(QPalette.Highlight, QColor(COLORS["accent"]))
    palette.setColor(QPalette.HighlightedText, QColor("#05201D"))
    palette.setColor(QPalette.PlaceholderText, QColor(COLORS["faint"]))
    palette.setColor(QPalette.Link, QColor(COLORS["accent"]))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(COLORS["faint"]))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(COLORS["faint"]))
    app.setPalette(palette)
    font = QFont(FONT_FAMILY, 10)
    app.setFont(font)
    app.setStyleSheet(build_stylesheet())
