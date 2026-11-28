from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "icons", SimpleNamespace(get_icon_path=lambda _: None), raising=False)
    return app
