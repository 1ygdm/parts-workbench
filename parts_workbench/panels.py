# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Blender menus and sidebar panels for Parts Workbench."""

from __future__ import annotations

import bpy

from . import core, ui

PRIMITIVE_MENU_ICONS = {
    "CUBE": "MESH_CUBE",
    "CYLINDER": "MESH_CYLINDER",
    "SPHERE": "MESH_UVSPHERE",
    "CONE": "MESH_CONE",
    "TORUS": "MESH_TORUS",
    "PLANE": "MESH_PLANE",
}


class PARTS_WORKBENCH_MT_new_part(bpy.types.Menu):
    bl_idname = "PARTS_WORKBENCH_MT_new_part"
    bl_label = "新建零件"

    def draw(self, context):
        layout = self.layout
        for key in core.PRIMITIVE_ORDER:
            layout.operator(
                "parts_workbench.new_part",
                text=core.PRIMITIVE_LABELS[key],
                icon=PRIMITIVE_MENU_ICONS.get(key, "MESH_CUBE"),
            ).source = key
        layout.separator()
        layout.operator("parts_workbench.new_part", text="空零件", icon="EMPTY_AXIS").source = "EMPTY"
        layout.operator(
            "parts_workbench.new_part", text="从所选物体", icon="RESTRICT_SELECT_OFF",
        ).source = "SELECTION"


class PARTS_WORKBENCH_MT_topbar(bpy.types.Menu):
    bl_idname = "PARTS_WORKBENCH_MT_topbar"
    bl_label = "零件"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        layout.operator("parts_workbench.open_workspace", text="打开零件工作台", icon="WORKSPACE")
        if scene is not None and core.get_mode(scene) == core.MODE_EDIT:
            layout.operator("parts_workbench.exit_edit", text="完成当前编辑", icon="CHECKMARK")
        layout.separator()
        layout.menu("PARTS_WORKBENCH_MT_new_part", text="新建零件", icon="ADD")
        layout.operator(
            "parts_workbench.refresh_all_thumbnails", text="刷新全部预览", icon="FILE_REFRESH",
        )


class PARTS_WORKBENCH_PT_main(bpy.types.Panel):
    bl_idname = "PARTS_WORKBENCH_PT_main"
    bl_label = "零件工作台"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "零件"

    def draw(self, context):
        layout = self.layout
        window = context.window
        scene = context.scene
        if scene is None:
            return

        workspace_active = bool(window is not None and ui._workspace_is_parts(window.workspace))
        box = layout.box()
        col = box.column(align=True)
        if workspace_active:
            col.label(text="零件工作台已激活", icon="CHECKMARK")
            mode = core.get_mode(scene)
            part = core.get_active_part(scene)
            if mode == core.MODE_EDIT and part is not None:
                col.label(text=f"正在编辑：{part.name}", icon="MESH_CUBE")
                col.operator("parts_workbench.exit_edit", text="完成编辑", icon="CHECKMARK")
            col.operator("parts_workbench.open_workspace", text="显示零件工作台", icon="WORKSPACE")
        else:
            col.label(text="尚未打开工作区", icon="INFO")
            col.operator("parts_workbench.open_workspace", text="打开零件工作台", icon="WORKSPACE")

        layout.separator()
        row = layout.row(align=True)
        row.menu("PARTS_WORKBENCH_MT_new_part", text="新建零件", icon="ADD")
        row.operator("parts_workbench.refresh_all_thumbnails", text="", icon="FILE_REFRESH")

        parts = core.list_parts(scene)
        box = layout.box()
        col = box.column(align=True)
        col.label(text=f"零件库（{len(parts)}）", icon="OUTLINER_COLLECTION")
        if not parts:
            col.label(text="还没有零件", icon="INFO")
            return
        for part in parts[:12]:
            count, mods = core.part_stats(part)
            text = f"{part.name}  ({count})" if count else f"{part.name}  (空)"
            row = col.row(align=True)
            op = row.operator("parts_workbench.enter_edit", text=text, icon="MESH_CUBE", emboss=False)
            op.part_id = core.part_id(part)
        if len(parts) > 12:
            col.label(text=f"…还有 {len(parts) - 12} 个零件")

        layout.separator()
        layout.operator("parts_workbench.refresh_all_thumbnails", text="刷新全部预览", icon="FILE_REFRESH")


def _draw_parts_topbar_menu(self, context):
    layout = self.layout
    layout.menu(PARTS_WORKBENCH_MT_topbar.bl_idname, text="零件")


def _draw_parts_view_menu(self, context):
    layout = self.layout
    layout.separator()
    layout.operator("parts_workbench.open_workspace", text="打开零件工作台", icon="WORKSPACE")
    layout.menu(PARTS_WORKBENCH_MT_new_part.bl_idname, text="新建零件", icon="ADD")
    if context.scene is not None and core.get_mode(context.scene) == core.MODE_EDIT:
        layout.operator("parts_workbench.exit_edit", text="完成当前编辑", icon="CHECKMARK")


classes = (
    PARTS_WORKBENCH_MT_new_part,
    PARTS_WORKBENCH_MT_topbar,
    PARTS_WORKBENCH_PT_main,
)


def register_menus():
    try:
        bpy.types.TOPBAR_MT_editor_menus.append(_draw_parts_topbar_menu)
    except Exception as exc:
        print(f"[Parts Workbench] Topbar menu unavailable: {exc!r}")
    try:
        bpy.types.VIEW3D_MT_view.append(_draw_parts_view_menu)
    except Exception as exc:
        print(f"[Parts Workbench] View menu unavailable: {exc!r}")


def unregister_menus():
    try:
        bpy.types.TOPBAR_MT_editor_menus.remove(_draw_parts_topbar_menu)
    except Exception:
        pass
    try:
        bpy.types.VIEW3D_MT_view.remove(_draw_parts_view_menu)
    except Exception:
        pass
