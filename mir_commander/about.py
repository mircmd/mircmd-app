from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QLabel,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from mir_commander import __version__
from mir_commander.sdk.widgets import Link


class About(QDialog):
    """Dialog with information about the program."""

    def __init__(self, license_text: str, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs | {"modal": True})

        layout = QVBoxLayout(self)
        layout.addLayout(self._header())
        layout.addWidget(self._tab_widget(license_text))

        self.setLayout(layout)

        self.setWindowTitle(self.tr("About Mir Commander"))

    def _header(self) -> QVBoxLayout:
        layout = QVBoxLayout()
        label = QLabel()
        pixmap = QPixmap(":/core/icons/app.png")
        pixmap.setDevicePixelRatio(5.0)
        label.setPixmap(pixmap)
        layout.addWidget(label, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(5)
        title_label = QLabel("Mir Commander")
        title_label.setObjectName("mircmd-about-title-label")
        layout.addWidget(title_label, alignment=Qt.AlignmentFlag.AlignCenter)
        version_label = QLabel(self.tr("Version {}").format(__version__))
        version_label.setObjectName("mircmd-about-version-label")
        layout.addWidget(version_label, alignment=Qt.AlignmentFlag.AlignCenter)
        return layout

    def _tab_widget(self, license_text: str) -> QTabWidget:
        widget = QTabWidget()
        widget.addTab(self._about_page(), self.tr("About"))
        widget.addTab(self._authors_page(), self.tr("Authors"))
        widget.addTab(self._license_page(license_text), self.tr("License"))
        return widget

    def _about_page(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout()
        layout.addStretch(1)
        layout.addWidget(
            QLabel(
                self.tr("An extensible environment for scientific and engineering applications."),
                wordWrap=True,
                textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse,
            ),
        )
        layout.addSpacing(20)
        grid_layout = QGridLayout()
        links = (
            (self.tr("Home Page:"), "https://mircmd.com/"),
            ("GitHub:", "https://github.com/mircmd/mircmd-app"),
            ("Telegram:", "https://t.me/mir_commander"),
        )
        for row, (label, url) in enumerate(links):
            grid_layout.addWidget(QLabel(label), row, 0)
            grid_layout.addWidget(Link(url, url), row, 1)
        grid_layout.setColumnStretch(1, 1)
        layout.addLayout(grid_layout)
        layout.addStretch(1)
        widget.setLayout(layout)
        return widget

    def _authors_page(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout()
        layout.addStretch(1)
        layout.addLayout(self._create_author(self.tr("Yury V. Vishnevskiy"), "yu.v.vishnevskiy@gmail.com"))
        layout.addSpacing(30)
        layout.addLayout(self._create_author(self.tr("Valery V. Vishnevskiy"), "v.v.vishnevskiy@gmail.com"))
        layout.addStretch(1)
        widget.setLayout(layout)
        return widget

    def _license_page(self, license_text: str) -> QPlainTextEdit:
        widget = QPlainTextEdit(license_text)
        widget.setObjectName("mircmd-about-license-text")
        widget.setReadOnly(True)
        return widget

    def _create_author(self, name: str, email: str) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.addWidget(QLabel(name), alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(Link(email, f"mailto:{email}"), alignment=Qt.AlignmentFlag.AlignCenter)
        return layout
