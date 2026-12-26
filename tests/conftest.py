from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    # A native dialog blocks the event loop until the user answers it: the test could not press its buttons.
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    monkeypatch.setattr(app, "extensions_manager", SimpleNamespace(get_node_type=lambda _: None), raising=False)
    return app
