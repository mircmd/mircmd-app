from html.parser import HTMLParser
from typing import Literal, Self

from pydantic import Field, model_validator
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ALIGN, ActionName, Align, AlignLeft, Widget

# The markup of a label with format "rich" (docs/extensions/README.md, "UI DSL"): bold, italic, underlined,
# subscript, superscript, a line break and a link. Whatever else the toolkit of the host could show is not part
# of the description, so the look does not depend on that toolkit.
RICH_TAGS = frozenset({"b", "i", "u", "sub", "sup", "br", "a"})


class _MarkupChecker(HTMLParser):
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        if tag not in RICH_TAGS:
            raise ValueError(f"<{tag}> is not in the markup of a label: {', '.join(sorted(RICH_TAGS))}")
        allowed = {"href"} if tag == "a" else set()
        if unknown := {name for name, _ in attrs} - allowed:
            raise ValueError(f"<{tag}> cannot have {', '.join(sorted(unknown))}")


class Label(Widget[QLabel]):
    type: Literal["label"]
    text: str = Field(..., min_length=1)
    # "plain": the text is shown as it is, "<" too; "rich": the text has the markup of RICH_TAGS.
    format: Literal["plain", "rich"] = "plain"
    wrap: bool = Field(default=False)
    align: Align = Field(default=Align.Left)

    # Sent when a link <a href="..."> in a rich text is clicked.
    on_link: ActionName = ""

    @model_validator(mode="after")
    def _check_markup(self) -> Self:
        if self.format == "rich":
            _MarkupChecker().feed(self.text)
        return self

    def create(self, parent: QWidget | None) -> QLabel:
        widget = QLabel(parent=parent)
        widget.linkActivated.connect(lambda href: self.emit(self.on_link, {"href": href}))
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "format" in changed:
            plain = self.format == "plain"
            widget.setTextFormat(Qt.TextFormat.PlainText if plain else Qt.TextFormat.RichText)
        if "text" in changed:
            widget.setText(self.text)
        if "wrap" in changed:
            widget.setWordWrap(self.wrap)
        if "align" in changed:
            widget.setAlignment(ALIGN.get(self.align, AlignLeft))
