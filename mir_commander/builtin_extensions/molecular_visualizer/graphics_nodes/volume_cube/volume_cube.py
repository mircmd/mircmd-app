from typing import Any

from mir_commander.builtin_extensions.molecular_visualizer.algebra import Vector3D
from mir_commander.builtin_extensions.molecular_visualizer.entities import (
    VolumeCubeIsosurface,
    VolumeCubeIsosurfaceGroup,
)
from mir_commander.builtin_extensions.molecular_visualizer.errors import EmptyScalarFieldError
from mir_commander.builtin_extensions.molecular_visualizer.graphics.resource_manager import ResourceManager
from mir_commander.builtin_extensions.molecular_visualizer.graphics.scene.node import Node, NodeType
from mir_commander.builtin_extensions.molecular_visualizer.graphics.utils import Color4f
from mir_commander.builtin_extensions.molecular_visualizer.graphics_nodes.volume_cube.isosurface_group import (
    IsosurfaceGroup,
)
from mir_commander.builtin_extensions.utils.chemistry import BOHR2ANGSTROM
from mir_commander.builtin_extensions.utils.data_structures.volume_cube import VolumeCube as VolumeCubeDataStructure


class VolumeCube(Node):
    children: list[IsosurfaceGroup]  # type: ignore[assignment]

    def __init__(
        self,
        resource_manager: ResourceManager,
        volume_cube: VolumeCubeDataStructure = VolumeCubeDataStructure(),
        *args: Any,
        **kwargs: Any,
    ):
        kwargs["node_type"] = NodeType.CONTAINER
        kwargs["visible"] = True
        super().__init__(*args, **kwargs)

        self._resource_manager = resource_manager

        self._volume_cube = volume_cube

    @property
    def is_empty_scalar_field(self) -> bool:
        return self._volume_cube.cube_data is None or self._volume_cube.cube_data.size == 0

    def set_volume_cube(self, volume_cube: VolumeCubeDataStructure):
        position = Vector3D(volume_cube.box_origin[0], volume_cube.box_origin[1], volume_cube.box_origin[2])
        self.set_position(position * BOHR2ANGSTROM)

        scale = Vector3D(volume_cube.steps_size[0][0], volume_cube.steps_size[1][1], volume_cube.steps_size[2][2])
        self.set_scale(scale * BOHR2ANGSTROM)

        for s in self.children:
            s.remove()
        self._volume_cube = volume_cube

    def add_isosurface(
        self, value: float, color_1: Color4f, color_2: Color4f, inverse: bool, unique_id: int
    ) -> VolumeCubeIsosurfaceGroup:
        if self.is_empty_scalar_field:
            raise EmptyScalarFieldError()

        group = IsosurfaceGroup(
            parent=self,
            resource_manager=self._resource_manager,
            value=value,
            cube_data=self._volume_cube.cube_data,
            color_1=color_1,
            color_2=color_2,
            inverse=inverse,
            unique_id=unique_id,
        )
        return self._group_node_to_entity(group)

    def set_isosurface_visible(self, id: int, visible: bool, **kwargs: bool):
        for group in self.children:
            if group.unique_id == id:
                group.set_visible(visible, **kwargs)
                return
            for isosurface in group.children:
                if isosurface.unique_id == id:
                    isosurface.set_visible(visible, **kwargs)
                    return

    def set_isosurface_color(self, id: int, color: Color4f):
        for group in self.children:
            if group.unique_id == id:
                group.set_color(color)
                return
            for isosurface in group.children:
                if isosurface.unique_id == id:
                    isosurface.set_color(color)
                    return

    def remove_isosurface(self, id: int):
        for group in self.children:
            if group.unique_id == id:
                group.remove()
                return
            for isosurface in group.children:
                if isosurface.unique_id == id:
                    isosurface.remove()
                    return

    @property
    def isosurface_groups(self) -> list[VolumeCubeIsosurfaceGroup]:
        return [self._group_node_to_entity(group) for group in self.children]

    def _group_node_to_entity(self, group: IsosurfaceGroup) -> VolumeCubeIsosurfaceGroup:
        return VolumeCubeIsosurfaceGroup(
            id=group.unique_id,
            value=group.value,
            isosurfaces=[
                VolumeCubeIsosurface(
                    id=isosurface.unique_id,
                    inverted=isosurface.inverted,
                    color=isosurface.color,
                    visible=isosurface.visible,
                )
                for isosurface in group.children
            ],
            visible=any(isosurface.visible for isosurface in group.children),
        )
