"""Icons of node types, programs and export formats from the icons packages (docs/extensions/README.md, "Icons")."""

from PySide6.QtGui import QIcon

from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.manifest import IconSection

UNKNOWN_NODE_TYPE = ":/core/icons/unknown_node_type.png"


class Icons:
    """Looks the packages up on every call, so the icons are those of the last reload."""

    def __init__(self, extensions_manager: ExtensionsManager):
        self._extensions_manager = extensions_manager

    def node_type(self, node_type: str) -> QIcon:
        return self._icon("node_types", node_type, UNKNOWN_NODE_TYPE)

    def program(self, program_id: str) -> QIcon:
        return self._icon("programs", program_id)

    def export_format(self, exporter_id: str, format_id: str) -> QIcon:
        return self._icon("export_formats", f"{exporter_id}:{format_id}")

    def _icon(self, section: IconSection, object_id: str, default: str = "") -> QIcon:
        """The icon of the object; without one the default or an empty icon, which takes no place."""
        path = self._extensions_manager.find_icon(section, object_id)
        return QIcon(str(path) if path is not None else default)
