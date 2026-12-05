from typing import TYPE_CHECKING

from pydantic import Field

from mir_commander.sdk.ui_dsl.widgets.base import Align, StrictModel

if TYPE_CHECKING:
    from mir_commander.sdk.ui_dsl.schema import BOX_ITEMS


class LayoutItem(StrictModel):
    item: "BOX_ITEMS" = Field(..., discriminator="type")
    align: Align = Field(default=Align.Left)
