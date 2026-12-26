# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators backing the Parts Workbench UI."""

from __future__ import annotations

import bpy

from . import core, thumbnails, ui

PRIMITIVE_ENUM_ITEMS = [
    (key, core.PRIMITIVE_LABELS[key], "") for key in core.PRIMITIVE_ORDER
]
NEW_PART_ENUM_ITEMS = (
    [(key, core.PRIMITIVE_LABELS[key], "") for key in core.PRIMITIVE_ORDER]
    + [("EMPTY", "空零件", "创建一个没有物体的零件"),
       ("SELECTION", "从所选物体", "把当前选中的物体移入新零件")]
)
MODIFIER_ENUM_ITEMS = [
    (key, core.MODIFIER_LABELS[key], "") for key in core.MODIFIER_ORDER
]
MIRROR_AXIS_ENUM_ITEMS = [
    ("X", "X 轴", "沿 X 轴镜像（左右翻转）"),
    ("Y", "Y 轴", "沿 Y 轴镜像（前后翻转）"),
    ("Z", "Z 轴", "沿 Z 轴镜像（上下翻转）"),
]


def _window(context):
    return context.window or ui._get_window()


def _part_for_scene(scene, part_id_value):
    return core.get_part(scene, part_id_value) or core.find_part_anywhere(part_id_value)


def _selected_objects(context):
    result = []
    try:
        view_layer = context.view_layer
        for obj in view_layer.objects:
            try:
                if (obj.library is None and obj.select_get() and not obj.hide_get()
                        and not core.is_part_instance(obj)):
                    result.append(obj)
            except Exception:
                pass
    except Exception:
        pass
    return result


def _active_part(scene):
    return core.get_active_part(scene)


def _next_thumbnail_scroll():
    ui.runtime.scroll = 1e9
    ui.runtime.hover_id = None
    ui.runtime.hover_control = None
    ui.runtime.menu = None
    ui._invalidate_highlight()


def _begin_native_dialog(operator):
    try:
        token = ui.begin_dialog(type(operator).__name__)
        operator._pw_dialog_token = token
        return token
    except Exception:
        return None


def _end_native_dialog(operator):
    token = getattr(operator, "_pw_dialog_token", None)
    if token is not None:
        try:
            operator._pw_dialog_token = None
        except Exception:
            pass
        try:
            ui.end_dialog(token)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Workspace
# ---------------------------------------------------------------------------

class PARTS_WORKBENCH_OT_open_workspace(bpy.types.Operator):
    bl_idname = "parts_workbench.open_workspace"
    bl_label = "打开零件工作台"
    bl_description = "切换到零件工作台；如果还没有，则创建一个专属工作区"

    def execute(self, context):
        window = _window(context)
        if window is None:
            self.report({"ERROR"}, "没有可用窗口")
            return {"CANCELLED"}
        ui.request_open_workspace(window)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Part creation / editing
# ---------------------------------------------------------------------------

class PARTS_WORKBENCH_OT_new_part(bpy.types.Operator):
    bl_idname = "parts_workbench.new_part"
    bl_label = "新建零件"
    bl_description = "新建零件（立方体、基本几何体、空零件或从所选物体）"
    bl_options = {"REGISTER", "UNDO"}

    source: bpy.props.EnumProperty(
        name="来源",
        items=NEW_PART_ENUM_ITEMS,
        default="CUBE",
    )
    name: bpy.props.StringProperty(name="名称", default="", maxlen=64)

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if scene is None:
            return {"CANCELLED"}

        if core.get_mode(scene) == core.MODE_EDIT:
            ui.exit_edit_now(window)

        selected = []
        if self.source == "SELECTION":
            selected = _selected_objects(context)
            if not selected:
                self.report({"WARNING"}, "请先在视口中选择物体")
                ui.toast("请先在主视图选择物体", warn=True)
                return {"CANCELLED"}

        try:
            part = core.create_part(
                scene, name=self.name, source=self.source, objects=selected,
            )
        except Exception as exc:
            self.report({"ERROR"}, f"无法新建零件：{exc}")
            ui.toast(f"无法新建零件：{exc}", warn=True)
            return {"CANCELLED"}

        core.set_mode(scene, core.MODE_BROWSE, core.part_id(part))
        core.reset_active_layer_collection()
        thumbnails.schedule(part)
        _next_thumbnail_scroll()
        if window is not None and ui._workspace_is_parts(window.workspace):
            try:
                ui._apply_workspace_chrome(window, initial=False)
            except Exception:
                pass
        ui.tag_redraw()
        self.report({"INFO"}, f"已新建零件：{part.name}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_enter_edit(bpy.types.Operator):
    bl_idname = "parts_workbench.enter_edit"
    bl_label = "编辑零件"
    bl_description = "在右侧独立窗口中只显示并编辑这个零件"

    part_id: bpy.props.StringProperty(name="零件 ID", default="")

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if window is None or scene is None:
            return {"CANCELLED"}
        part = _part_for_scene(scene, self.part_id)
        if part is None:
            self.report({"ERROR"}, "找不到这个零件")
            ui.toast("找不到这个零件", warn=True)
            return {"CANCELLED"}

        roles = ui._roles_for_window(window)
        if roles is None:
            ui.request_open_workspace(window, then=("edit", core.part_id(part)))
            return {"FINISHED"}

        ok, message = ui.enter_edit_now(part, window)
        if not ok:
            self.report({"ERROR"}, message or "无法进入零件编辑")
            ui.toast(message or "无法进入零件编辑", warn=True)
            return {"CANCELLED"}
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_exit_edit(bpy.types.Operator):
    bl_idname = "parts_workbench.exit_edit"
    bl_label = "返回零件库"
    bl_description = "结束当前零件的编辑并返回零件库"

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if window is None or scene is None:
            return {"CANCELLED"}
        if core.get_mode(scene) != core.MODE_EDIT:
            return {"FINISHED"}
        if context.mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
        ui.exit_edit_now(window)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Objects / modifiers
# ---------------------------------------------------------------------------

class PARTS_WORKBENCH_OT_add_object(bpy.types.Operator):
    bl_idname = "parts_workbench.add_object"
    bl_label = "添加物体"
    bl_description = "向当前编辑的零件添加一个基础几何体"
    bl_options = {"REGISTER", "UNDO"}

    kind: bpy.props.EnumProperty(
        name="类型",
        items=PRIMITIVE_ENUM_ITEMS,
        default="CUBE",
    )

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if window is None or scene is None:
            return {"CANCELLED"}
        if core.get_mode(scene) != core.MODE_EDIT:
            self.report({"WARNING"}, "请先进入零件编辑")
            return {"CANCELLED"}
        part = _active_part(scene)
        if part is None:
            self.report({"ERROR"}, "没有正在编辑的零件")
            return {"CANCELLED"}

        roles = ui._roles_for_window(window)
        browser = roles["browser"] if roles is not None else None
        if context.mode != "OBJECT":
            if not ui._switch_to_object_mode(window, browser):
                self.report({"WARNING"}, "请先退出当前编辑模式")
                return {"CANCELLED"}

        core.set_active_layer_collection(scene, part)
        try:
            location = scene.cursor.location.copy()
        except Exception:
            location = None
        try:
            obj = core.add_primitive(scene, part, self.kind, location=location)
        except Exception as exc:
            self.report({"ERROR"}, f"无法添加物体：{exc}")
            ui.toast(f"无法添加物体：{exc}", warn=True)
            return {"CANCELLED"}

        try:
            core.select_only([obj], obj)
        except Exception:
            pass
        ui.after_object_added(part, obj)
        self.report({"INFO"}, f"已添加{core.PRIMITIVE_LABELS.get(self.kind, '物体')}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_add_boolean(bpy.types.Operator):
    bl_idname = "parts_workbench.add_boolean"
    bl_label = "添加布尔物体"
    bl_description = "在当前零件的布尔集合中添加一个用于手动布尔运算的基础几何体"
    bl_options = {"REGISTER", "UNDO"}

    kind: bpy.props.EnumProperty(
        name="类型",
        items=PRIMITIVE_ENUM_ITEMS,
        default="CUBE",
    )

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if window is None or scene is None:
            return {"CANCELLED"}
        if core.get_mode(scene) != core.MODE_EDIT:
            self.report({"WARNING"}, "请先进入零件编辑")
            return {"CANCELLED"}
        part = _active_part(scene)
        if part is None:
            self.report({"ERROR"}, "没有正在编辑的零件")
            return {"CANCELLED"}
        roles = ui._roles_for_window(window)
        browser = roles["browser"] if roles is not None else None
        if context.mode != "OBJECT":
            if not ui._switch_to_object_mode(window, browser):
                self.report({"WARNING"}, "请先退出当前编辑模式")
                return {"CANCELLED"}
        try:
            location = scene.cursor.location.copy()
        except Exception:
            location = None
        try:
            obj = core.add_bool_primitive(scene, part, self.kind, location=location)
        except Exception as exc:
            self.report({"ERROR"}, f"无法添加布尔物体：{exc}")
            ui.toast(f"无法添加布尔物体：{exc}", warn=True)
            return {"CANCELLED"}
        ui.after_boolean_added(part, obj)
        self.report({"INFO"}, f"已添加布尔物体：{obj.name}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_add_modifier(bpy.types.Operator):
    bl_idname = "parts_workbench.add_modifier"
    bl_label = "添加修改器"
    bl_description = "给当前选中的物体添加一个常用修改器"
    bl_options = {"REGISTER", "UNDO"}

    kind: bpy.props.EnumProperty(
        name="修改器",
        items=MODIFIER_ENUM_ITEMS,
        default="BEVEL",
    )

    def execute(self, context):
        window = _window(context)
        scene = context.scene
        if window is None or scene is None:
            return {"CANCELLED"}
        if core.get_mode(scene) != core.MODE_EDIT:
            self.report({"WARNING"}, "请先进入零件编辑")
            return {"CANCELLED"}
        part = _active_part(scene)
        if part is None:
            self.report({"ERROR"}, "没有正在编辑的零件")
            return {"CANCELLED"}
        roles = ui._roles_for_window(window)
        browser = roles["browser"] if roles is not None else None
        try:
            obj = context.view_layer.objects.active
        except Exception:
            obj = None
        if obj is None or obj.name not in part.objects:
            self.report({"WARNING"}, "请先在右侧窗口选中零件中的一个物体")
            ui.toast("请先在右侧窗口选中一个物体", warn=True)
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            if not ui._switch_to_object_mode(window, browser):
                self.report({"WARNING"}, "请先退出当前编辑模式")
                return {"CANCELLED"}

        try:
            modifier = obj.modifiers.new(name=core.MODIFIER_LABELS[self.kind], type=self.kind)
        except Exception as exc:
            self.report({"ERROR"}, f"无法添加修改器：{exc}")
            ui.toast(f"无法添加修改器：{exc}", warn=True)
            return {"CANCELLED"}

        # Friendly starting values for freshly created parts.
        try:
            if self.kind == "BEVEL":
                modifier.width = 0.05
                modifier.segments = 2
            elif self.kind == "SUBSURF":
                modifier.levels = 1
                modifier.render_levels = 2
            elif self.kind == "SOLIDIFY":
                modifier.thickness = 0.05
            elif self.kind == "ARRAY":
                modifier.count = 3
                modifier.relative_offset_displace[0] = 1.2
        except Exception:
            pass

        try:
            core.select_only([obj], obj)
        except Exception:
            pass
        ui.tag_redraw()
        self.report({"INFO"}, f"已为 {obj.name} 添加“{core.MODIFIER_LABELS[self.kind]}”修改器")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Part management
# ---------------------------------------------------------------------------

class PARTS_WORKBENCH_OT_rename_part(bpy.types.Operator):
    bl_idname = "parts_workbench.rename_part"
    bl_label = "重命名零件"
    bl_description = "修改零件名称"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")
    name: bpy.props.StringProperty(name="名称", default="", maxlen=64)

    def invoke(self, context, event):
        part = _part_for_scene(context.scene, self.part_id)
        if part is None:
            self.report({"ERROR"}, "找不到这个零件")
            return {"CANCELLED"}
        self.name = part.name
        _begin_native_dialog(self)
        try:
            return context.window_manager.invoke_props_dialog(self, width=320)
        except Exception:
            try:
                return context.window_manager.invoke_props_dialog(self)
            except Exception:
                _end_native_dialog(self)
                raise

    def draw(self, context):
        layout = self.layout
        layout.label(text="零件名称", icon="OUTLINER_COLLECTION")
        layout.prop(self, "name", text="")

    def execute(self, context):
        try:
            part = _part_for_scene(context.scene, self.part_id)
            if part is None:
                self.report({"ERROR"}, "找不到这个零件")
                return {"CANCELLED"}
            try:
                actual = core.rename_part(context.scene, part, self.name)
            except Exception as exc:
                self.report({"ERROR"}, str(exc))
                ui.toast(str(exc), warn=True)
                return {"CANCELLED"}
            ui.runtime.menu = None
            ui.tag_redraw()
            self.report({"INFO"}, f"已重命名为：{actual}")
            return {"FINISHED"}
        finally:
            _end_native_dialog(self)

    def cancel(self, context):
        _end_native_dialog(self)

    def __del__(self):
        try:
            _end_native_dialog(self)
        except Exception:
            pass


class PARTS_WORKBENCH_OT_rename_placement_mode(bpy.types.Operator):
    bl_idname = "parts_workbench.rename_placement_mode"
    bl_label = "重命名摆放模式"
    bl_description = "修改这个摆放模式的名称"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")
    mode_id: bpy.props.StringProperty(name="摆放模式 ID", default="")
    name: bpy.props.StringProperty(name="名称", default="", maxlen=64)

    def invoke(self, context, event):
        part = _part_for_scene(context.scene, self.part_id)
        if part is None:
            self.report({"ERROR"}, "找不到这个零件")
            return {"CANCELLED"}
        mode = core.get_placement_mode(part, self.mode_id)
        if mode is None:
            self.report({"ERROR"}, "找不到这个摆放模式")
            return {"CANCELLED"}
        self.name = mode["name"]
        _begin_native_dialog(self)
        try:
            return context.window_manager.invoke_props_dialog(self, width=320)
        except Exception:
            try:
                return context.window_manager.invoke_props_dialog(self)
            except Exception:
                _end_native_dialog(self)
                raise

    def draw(self, context):
        layout = self.layout
        layout.label(text="摆放模式名称（第一项为拖出默认）")
        layout.prop(self, "name", text="")

    def execute(self, context):
        try:
            part = _part_for_scene(context.scene, self.part_id)
            if part is None:
                self.report({"ERROR"}, "找不到这个零件")
                return {"CANCELLED"}
            try:
                actual = core.rename_placement_mode(part, self.mode_id, self.name)
            except Exception as exc:
                self.report({"ERROR"}, str(exc))
                ui.toast(str(exc), warn=True)
                return {"CANCELLED"}
            ui.runtime.menu = None
            ui.tag_redraw()
            self.report({"INFO"}, f"已重命名摆放模式：{actual}")
            return {"FINISHED"}
        finally:
            _end_native_dialog(self)

    def cancel(self, context):
        _end_native_dialog(self)

    def __del__(self):
        try:
            _end_native_dialog(self)
        except Exception:
            pass


class PARTS_WORKBENCH_OT_duplicate_part(bpy.types.Operator):
    bl_idname = "parts_workbench.duplicate_part"
    bl_label = "复制零件"
    bl_description = "创建这个零件的独立副本"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")

    def execute(self, context):
        scene = context.scene
        window = _window(context)
        part = _part_for_scene(scene, self.part_id)
        if part is None:
            return {"CANCELLED"}
        if core.get_mode(scene) == core.MODE_EDIT and window is not None:
            ui.exit_edit_now(window)
        try:
            new_part = core.duplicate_part(scene, part)
        except Exception as exc:
            self.report({"ERROR"}, f"无法复制零件：{exc}")
            ui.toast(f"无法复制零件：{exc}", warn=True)
            return {"CANCELLED"}
        thumbnails.inherit_thumbnail(part, new_part)
        core.set_mode(scene, core.MODE_BROWSE, core.part_id(new_part))
        _next_thumbnail_scroll()
        if window is not None and ui._workspace_is_parts(window.workspace):
            try:
                ui._apply_workspace_chrome(window, initial=False)
            except Exception:
                pass
        ui.tag_redraw()
        self.report({"INFO"}, f"已复制为：{new_part.name}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_mirror_part(bpy.types.Operator):
    bl_idname = "parts_workbench.mirror_part"
    bl_label = "生成镜像零件"
    bl_description = "复制这个零件并沿指定轴镜像（保留独立数据与布尔集合）"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")
    axis: bpy.props.EnumProperty(
        name="镜像轴",
        items=MIRROR_AXIS_ENUM_ITEMS,
        default="X",
    )

    def execute(self, context):
        scene = context.scene
        window = _window(context)
        part = _part_for_scene(scene, self.part_id)
        if part is None:
            self.report({"ERROR"}, "找不到这个零件")
            return {"CANCELLED"}
        if core.get_mode(scene) == core.MODE_EDIT and window is not None:
            ui.exit_edit_now(window)
        if window is not None:
            # Don't let a lingering Blender edit/sculpt/paint mode (for example
            # from a native shortcut or mode pie) make transform_apply cancel.
            try:
                roles = ui._roles_for_window(window)
                if roles is not None:
                    ui._switch_to_object_mode(window, roles["browser"])
            except Exception as exc:
                ui._log_exception("mirror_prepare_mode", exc)

        view_layer = getattr(context, "view_layer", None)
        previous_selection = []
        previous_active = None
        if view_layer is not None:
            try:
                previous_selection = [
                    obj for obj in view_layer.objects if obj.select_get()
                ]
                previous_active = view_layer.objects.active
            except Exception:
                previous_selection = []
                previous_active = None

        try:
            new_part = core.mirror_part(scene, part, self.axis)
        except Exception as exc:
            self.report({"ERROR"}, f"无法生成镜像零件：{exc}")
            ui.toast(f"无法生成镜像零件：{exc}", warn=True)
            return {"CANCELLED"}
        finally:
            if view_layer is not None:
                try:
                    core.select_only(previous_selection, previous_active, view_layer)
                except Exception:
                    pass

        # Unlike a plain duplicate, a mirrored part must render its own preview
        # (the old thumbnail is not representative of the flipped geometry).
        thumbnails.mark_dirty(new_part, notify=True)
        core.set_mode(scene, core.MODE_BROWSE, core.part_id(new_part))
        _next_thumbnail_scroll()
        if window is not None and ui._workspace_is_parts(window.workspace):
            try:
                ui._apply_workspace_chrome(window, initial=False)
            except Exception:
                pass
        ui.tag_redraw()
        self.report({"INFO"}, f"已生成镜像零件：{new_part.name}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_delete_part(bpy.types.Operator):
    bl_idname = "parts_workbench.delete_part"
    bl_label = "删除零件"
    bl_description = "删除这个零件以及只属于它的物体"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")

    def invoke(self, context, event):
        part = _part_for_scene(context.scene, self.part_id)
        if part is None:
            return {"CANCELLED"}
        count, _mods = core.part_stats(part)
        instance_count = core.part_instance_count(context.scene, part)
        message = f"确定要删除“{part.name}”吗？它的 {count} 个物体也会被删除"
        if instance_count:
            message = (
                f"确定要删除“{part.name}”吗？它的 {count} 个物体"
                f"和装配中的 {instance_count} 个实例也会被删除"
            )
        _begin_native_dialog(self)
        try:
            return context.window_manager.invoke_confirm(
                self, event,
                title="删除零件",
                message=message,
                confirm_text="删除",
                icon="WARNING",
            )
        except Exception:
            try:
                return context.window_manager.invoke_confirm(self, event)
            except Exception:
                _end_native_dialog(self)
                raise

    def execute(self, context):
        try:
            scene = context.scene
            window = _window(context)
            part = _part_for_scene(scene, self.part_id)
            if part is None:
                return {"CANCELLED"}
            pid = core.part_id(part)
            path = str(part.get(core.KEY_THUMB_PATH, ""))
            if core.get_mode(scene) == core.MODE_EDIT and window is not None:
                if scene is not None and core.get_active_id(scene) == pid:
                    ui.exit_edit_now(window, refresh_thumbnail=False)
            if ui.runtime.hover_id == pid:
                ui.runtime.hover_id = None
                ui.runtime.hover_control = None
                ui._invalidate_highlight()
            if ui.runtime.menu and ui.runtime.menu.get("part_id") == pid:
                ui.runtime.menu = None
            thumbnails.forget(pid, path=path)
            core.delete_part(scene, part)
            if core.get_active_id(scene) == pid:
                core.set_mode(scene, core.MODE_BROWSE, "")
            if window is not None and ui._workspace_is_parts(window.workspace):
                try:
                    ui._apply_workspace_chrome(window, initial=False)
                except Exception:
                    pass
            ui.tag_redraw()
            self.report({"INFO"}, "已删除零件")
            return {"FINISHED"}
        finally:
            _end_native_dialog(self)

    def cancel(self, context):
        _end_native_dialog(self)

    def __del__(self):
        try:
            _end_native_dialog(self)
        except Exception:
            pass


class PARTS_WORKBENCH_OT_place_instance(bpy.types.Operator):
    bl_idname = "parts_workbench.place_instance"
    bl_label = "放置零件实例"
    bl_description = "把零件库中的零件作为独立实例放置到主体装配视图中"
    bl_options = {"REGISTER", "UNDO"}

    part_id: bpy.props.StringProperty(name="零件 ID", default="")
    location: bpy.props.FloatVectorProperty(
        name="位置", subtype="TRANSLATION", size=3, default=(0.0, 0.0, 0.0),
    )
    rotation: bpy.props.FloatVectorProperty(
        name="旋转", subtype="EULER", size=3, default=(0.0, 0.0, 0.0),
    )
    name: bpy.props.StringProperty(name="名称", default="", maxlen=64)

    def execute(self, context):
        scene = context.scene
        window = _window(context)
        part = _part_for_scene(scene, self.part_id)
        if scene is None or part is None:
            self.report({"ERROR"}, "找不到这个零件")
            return {"CANCELLED"}
        if core.get_mode(scene) != core.MODE_BROWSE:
            self.report({"WARNING"}, "请先完成当前零件的编辑")
            return {"CANCELLED"}
        try:
            obj = core.create_instance(
                scene, part, location=self.location, rotation=self.rotation,
                name=(self.name or None),
            )
        except Exception as exc:
            self.report({"ERROR"}, f"无法放置零件：{exc}")
            ui.toast(f"无法放置零件：{exc}", warn=True)
            return {"CANCELLED"}
        try:
            core.deselect_all(window.view_layer if window is not None else context.view_layer)
            core.select_only(
                [obj], obj, window.view_layer if window is not None else context.view_layer,
            )
        except Exception:
            pass
        ui.runtime.drag = None
        ui.runtime.hover_id = None
        ui.runtime.hover_control = None
        ui.runtime.tooltip = None
        ui.runtime.menu = None
        ui._invalidate_highlight()
        if window is not None and ui._workspace_is_parts(window.workspace):
            try:
                ui._show_assembly_only_in_main(window)
            except Exception:
                pass
        ui.tag_redraw()
        self.report({"INFO"}, f"已放置零件：{part.name}")
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_refresh_thumbnail(bpy.types.Operator):
    bl_idname = "parts_workbench.refresh_thumbnail"
    bl_label = "刷新预览"
    bl_description = "重新生成这个零件的缩略图"

    part_id: bpy.props.StringProperty(name="零件 ID", default="")

    def execute(self, context):
        part = _part_for_scene(context.scene, self.part_id)
        if part is None:
            return {"CANCELLED"}
        thumbnails.mark_dirty(part, notify=True)
        thumbnails.schedule(part)
        ui.tag_redraw()
        return {"FINISHED"}


class PARTS_WORKBENCH_OT_refresh_all_thumbnails(bpy.types.Operator):
    bl_idname = "parts_workbench.refresh_all_thumbnails"
    bl_label = "刷新全部预览"
    bl_description = "重新生成所有零件的缩略图"

    def execute(self, context):
        parts = core.list_parts(context.scene)
        for part in parts:
            thumbnails.mark_dirty(part, notify=True)
            thumbnails.schedule(part)
        if parts:
            ui.toast("正在刷新全部零件预览…")
        ui.runtime.hover_control = None
        ui.runtime.menu = None
        ui.tag_redraw()
        return {"FINISHED"}


classes = (
    PARTS_WORKBENCH_OT_open_workspace,
    PARTS_WORKBENCH_OT_new_part,
    PARTS_WORKBENCH_OT_enter_edit,
    PARTS_WORKBENCH_OT_exit_edit,
    PARTS_WORKBENCH_OT_add_object,
    PARTS_WORKBENCH_OT_add_boolean,
    PARTS_WORKBENCH_OT_add_modifier,
    PARTS_WORKBENCH_OT_rename_part,
    PARTS_WORKBENCH_OT_rename_placement_mode,
    PARTS_WORKBENCH_OT_duplicate_part,
    PARTS_WORKBENCH_OT_mirror_part,
    PARTS_WORKBENCH_OT_delete_part,
    PARTS_WORKBENCH_OT_place_instance,
    PARTS_WORKBENCH_OT_refresh_thumbnail,
    PARTS_WORKBENCH_OT_refresh_all_thumbnails,
)
