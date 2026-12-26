from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "extensions_manager", SimpleNamespace(get_node_type=lambda _: None), raising=False)
    return app
