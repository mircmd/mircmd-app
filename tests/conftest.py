import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.icons import Icons


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    # A native dialog blocks the event loop until the user answers it: the test could not press its buttons.
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    extensions = ExtensionsManager()  # without packages
    monkeypatch.setattr(app, "extensions_manager", extensions, raising=False)
    monkeypatch.setattr(app, "icons", Icons(extensions), raising=False)
    return app
