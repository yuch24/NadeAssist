"""深色主题与视觉规范。

设计约束（文档第 4 节）：精简深色、四个导航入口、无营销页、无强制登录。
所有颜色集中在此，便于统一调整；不依赖外部图标资源。
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette

# 主色板
BG = "#0d1118"
BG_ALT = "#111822"
PANEL = "#161f2b"
PANEL_HI = "#202c3b"
BORDER = "#303e50"
TEXT = "#f2f6fc"
TEXT_DIM = "#b6c3d5"
TEXT_FAINT = "#94a6bc"
ACCENT = "#38a5ff"
ACCENT_DIM = "#1176db"
SELECTED = "#172e45"
OK = "#42b883"
WARN = "#e0a03a"
DANGER = "#e05a5a"

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FAMILY = "Consolas"


def app_font() -> QFont:
    font = QFont(FONT_FAMILY, 10)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def apply_theme(app) -> None:
    app.setStyle("Fusion")
    app.setFont(app_font())
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(BG_ALT))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(PANEL))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(PANEL))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(PANEL))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(DANGER))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT_DIM))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_FAINT))
    palette.setColor(QPalette.ColorRole.Link, QColor(ACCENT))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)


STYLESHEET = f"""
QWidget {{
    background-color: transparent;
    color: {TEXT};
    selection-background-color: {ACCENT_DIM};
    selection-color: #ffffff;
}}
QMainWindow, QDialog {{ background-color: {BG}; }}
QLabel, QCheckBox {{ background: transparent; border: none; }}
QScrollArea {{ border: none; }}

/* 左侧导航 */
#NavPanel {{
    background-color: {BG_ALT};
    border-right: 1px solid {BORDER};
}}
QToolButton#Rail, QPushButton#Brand {{
    background: transparent; border: none; border-radius: 8px; font-weight: 600; padding: 0;
}}
QToolButton#Rail:hover, QPushButton#Brand:hover {{ background: {PANEL}; }}
QToolButton#Rail:checked {{ background: {SELECTED}; color: white; }}
QToolButton#Primary {{ background: {ACCENT_DIM}; color: white; padding: 6px 14px; font-weight: 600; }}
QToolButton#Primary:hover {{ background: {ACCENT}; }}
QFrame#Hero {{ background: {PANEL}; border-radius: 10px; }}
/* 通用面板 */
QFrame#Card {{
    background-color: {PANEL};
    border: none;
    border-radius: 8px;
}}
QLabel#SectionTitle {{
    font-size: 15px;
    font-weight: 600;
    color: {TEXT};
}}
QLabel#Hint {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel#Faint {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#PageTitle {{ font-size: 21px; font-weight: 700; }}
QLabel#Value {{ color: {TEXT}; }}

/* 按钮 */
QPushButton {{
    background-color: {PANEL_HI};
    border: 1px solid {BORDER};
    border-radius: 5px;
    padding: 6px 12px;
    color: {TEXT};
}}
QPushButton:hover {{ background-color: #2e3542; border-color: #3a4250; }}
QPushButton:pressed {{ background-color: #262c37; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; background-color: {PANEL}; }}
QPushButton#Primary {{
    background-color: {ACCENT_DIM};
    border-color: {ACCENT};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#Primary:hover {{ background-color: {ACCENT}; }}
QPushButton#Primary:disabled, QToolButton#Primary:disabled, QPushButton#Ghost:disabled {{
    background-color: #1a2230; color: #8695a9; border-color: #2c3745;
}}
QPushButton:checked {{ background: {SELECTED}; border-color: {ACCENT}; }}
QPushButton#Danger {{ border-color: {DANGER}; color: {DANGER}; }}
QPushButton#Ghost {{
    background: transparent;
    border: 1px solid {BORDER};
    color: {TEXT_DIM};
}}

/* 弹出菜单独立绘制背景，避免透明菜单退化为黑块。 */
QMenu {{ background-color: {PANEL}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 7px 18px; border-radius: 3px; }}
QMenu::item:selected {{ background-color: {ACCENT_DIM}; }}
QMenu::item:disabled {{ color: {TEXT_FAINT}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QToolButton {{ background-color: {BG_ALT}; border: 1px solid {BORDER}; border-radius: 4px; padding: 4px 6px; }}
QToolButton:hover {{ background-color: {PANEL_HI}; }}
QToolButton:checked {{ background-color: {SELECTED}; border-color: {ACCENT}; border-color: {ACCENT}; }}
QToolButton:disabled {{ color: {TEXT_FAINT}; }}

/* 输入 */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {BG_ALT};
    border: 1px solid {BORDER};
    border-radius: 5px;
    padding: 5px 8px;
    selection-background-color: {ACCENT_DIM};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {ACCENT_DIM};
}}
QComboBox QAbstractItemView {{
    background-color: {PANEL};
    border: 1px solid {BORDER};
    selection-background-color: {ACCENT_DIM};
}}


/* 表格与列表 */
QTableWidget, QTreeWidget, QListWidget {{
    background-color: {BG_ALT};
    border: 1px solid {BORDER};
    border-radius: 6px;
    gridline-color: {BORDER};
    outline: none;
}}
QTableWidget::item, QListWidget::item {{ padding: 6px; }}
QTableWidget::item:selected, QListWidget::item:selected {{
    background-color: {SELECTED};
    color: #ffffff;
}}
QHeaderView::section {{
    background-color: {PANEL};
    color: {TEXT_DIM};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 6px;
    font-weight: 600;
}}
QTableCornerButton::section {{ background-color: {PANEL}; border: none; }}

/* 滑块与进度 */
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {ACCENT};
    width: 12px;
    margin: -5px 0;
    border-radius: 6px;
}}
QProgressBar {{
    background-color: {BG_ALT};
    border: 1px solid {BORDER};
    border-radius: 4px;
    text-align: center;
    color: {TEXT_DIM};
    height: 14px;
    font-size: 10px;
}}
QProgressBar::chunk {{ background-color: {ACCENT_DIM}; border-radius: 3px; }}

/* 滚动条 */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #333a46; border-radius: 5px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #414a5a; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: #333a46; border-radius: 5px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* 其他 */
QSplitter::handle {{ background-color: {BORDER}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QTabWidget::pane {{ border: none; border-radius: 6px; background: {PANEL}; }}
QTabBar::tab {{
    background: transparent;
    color: {TEXT_DIM};
    padding: 7px 16px;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QGroupBox {{
    border: 1px solid {BORDER};
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 8px;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; color: {TEXT_DIM}; }}
QStatusBar {{ background: {BG_ALT}; color: {TEXT_DIM}; border-top: 1px solid {BORDER}; }}
QToolTip {{
    background-color: {PANEL};
    color: {TEXT};
    border: 1px solid {BORDER};
    padding: 4px;
}}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {TEXT_FAINT};
    border-radius: 3px;
    background: {BG_ALT};
}}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border: 3px solid #184975; width: 12px; height: 12px; }}
QCheckBox {{ spacing: 7px; }}
QTabBar::tab:selected {{ font-weight: 600; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QSlider::sub-page:horizontal {{ background: {ACCENT_DIM}; border-radius: 2px; }}
"""

# 间距采用 Qt 逻辑像素，随系统 DPI 缩放。
SPACE_SM = 6
SPACE_MD = 10
SPACE_LG = 16
