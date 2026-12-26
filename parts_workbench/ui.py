# SPDX-License-Identifier: GPL-3.0-or-later
"""Workspace, overlay UI, event handling and runtime state.

The dedicated workspace has two 3D Viewports at the top-left (assembly and
parts browser/editor), a Timeline beneath both, and a right-hand column with an
Outliner above a Properties editor.  Definitions live in the library collection
and are hidden from the assembly view; placed parts are Collection Instances
(drag cards from the library to create them).  In edit mode the right viewport
isolates the active part definition and its Boolean helper objects using
Blender's contextual local view while the left viewport keeps showing the
assembly.
"""

from __future__ import annotations

import math
import os
import time
import traceback

import bpy
import gpu
from bpy_extras.view3d_utils import region_2d_to_origin_3d, region_2d_to_vector_3d
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Quaternion, Vector

from . import core, gfx, thumbnails

WS_MARKER = core.WS_MARKER
WS_LAYOUT_VERSION_KEY = "parts_workbench_ws_layout_version"
WS_LAYOUT_VERSION = 3

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

COL_BG = (0.050, 0.055, 0.064, 1.0)
COL_HEADER = (0.068, 0.074, 0.086, 1.0)
COL_CARD = (0.090, 0.098, 0.112, 1.0)
COL_CARD_HOVER = (0.122, 0.133, 0.153, 1.0)
COL_BORDER = (0.190, 0.205, 0.230, 1.0)
COL_TEXT = (0.925, 0.935, 0.950, 1.0)
COL_TEXT_DIM = (0.560, 0.590, 0.640, 1.0)
COL_TEXT_FAINT = (0.385, 0.415, 0.465, 1.0)
COL_ACCENT = (1.000, 0.420, 0.120, 1.0)
COL_ACCENT_HOVER = (1.000, 0.520, 0.220, 1.0)
COL_ACCENT_TEXT = (0.055, 0.040, 0.025, 1.0)
COL_ACCENT_GLOW = (1.000, 0.420, 0.120, 0.18)
COL_ACCENT_SOFT = (1.000, 0.420, 0.120, 0.13)
COL_BTN = (0.122, 0.132, 0.150, 1.0)
COL_BTN_HOVER = (0.170, 0.185, 0.210, 1.0)
COL_THUMB_BG = (0.038, 0.043, 0.052, 1.0)
COL_MENU = (0.100, 0.108, 0.124, 1.0)
COL_MENU_BORDER = (0.245, 0.265, 0.300, 1.0)
COL_MENU_HOVER = (0.165, 0.180, 0.205, 1.0)
COL_TOOLBAR = (0.068, 0.075, 0.089, 0.97)
COL_TOOLBAR_BORDER = (0.225, 0.245, 0.280, 1.0)
COL_DANGER = (0.955, 0.365, 0.345, 1.0)
COL_TOAST_BG = (0.080, 0.085, 0.098, 0.97)

MARGIN = 18.0
HEADER_H = 84.0
CARD_MIN_COL_WIDTH = 165.0
MODAL_OP_NAME = "PARTS_WORKBENCH_OT_overlay_modal"


# ---------------------------------------------------------------------------
# Runtime state
# ---------------------------------------------------------------------------

class Runtime:
    def __init__(self):
        self.installed = False
        self.draw_handles = []
        self.gpu_textures = {}          # part_id -> {"path", "image", "texture"}
        self.gpu_mode_textures = {}     # "<part_id>:<mode_id>" -> {"path", "image", "texture"}
        self.highlight_pid = None
        self.highlight_batches = None
        self.hover_id = None
        self.hover_control = None
        self.hover_menu_item = -1
        self.hover_submenu_item = -1
        self.tooltip = None
        self.cursor = None
        self.menu = None
        self.scroll = 0.0
        self.reveal_last = False
        self.toast_text = None
        self.toast_warn = False
        self.toast_until = 0.0
        self.toast_seq = 0
        self.modal_active = False
        self.setup_busy = False
        self.setup_stage = None
        self.setup_token = 0
        self.pending_action = None
        self.draw_error_seen = set()
        self.last_mode = None
        self.auto_repair_local_view = True
        self.repair_guard = 0
        self.dialog_open = False
        self.dialog_token = 0
        self.dialog_owner = None
        self.drag = None
        self.drag_cursor = False
        self.placement_drag = None
        self.placement_preview_dirty = False
        self.placement_preview_due = 0.0
        self.outliner_busy = False
        self.outliner_token = 0
        self.loading = False
        self.watch_token = 0
        self.watch_workspace_ptr = None
        # Placement-mode runtime: the source definition carries the active
        # mode rotation while editing; instances are counter-rotated so their
        # world transforms stay fixed.
        self.placement_part_id = ""
        self.placement_mode_id = ""
        self.placement_rotation = None
        self.placement_scene = None
        self.placement_snapshot = {}
        self.placement_saving = False
        self.placement_restore_pending = False
        self.placement_native_rotate_pending = False
        self.placement_poll_token = 0
        self.placement_save_serial = 0


runtime = Runtime()


# ---------------------------------------------------------------------------
# General helpers
# ---------------------------------------------------------------------------

def _debug_enabled():
    return os.environ.get("PARTS_WORKBENCH_DEBUG", "") not in ("", "0")


def _log_exception(where, exc=None):
    key = where
    if key not in runtime.draw_error_seen or _debug_enabled():
        runtime.draw_error_seen.add(key)
        print(f"[Parts Workbench] Error in {where}: {exc!r}")
        if _debug_enabled():
            traceback.print_exc()


def _get_window():
    try:
        window = bpy.context.window
    except Exception:
        window = None
    if window is not None:
        return window
    try:
        windows = bpy.context.window_manager.windows
        return windows[0] if len(windows) else None
    except Exception:
        return None


def _get_scene(window=None):
    if window is not None:
        try:
            return window.scene
        except Exception:
            pass
    try:
        return bpy.context.scene
    except Exception:
        return None


def _workspace_is_parts(workspace):
    try:
        return bool(workspace and workspace.get(WS_MARKER))
    except Exception:
        return False


def _find_region(area, region_type="WINDOW"):
    if area is None:
        return None
    for region in area.regions:
        if region.type == region_type:
            return region
    return None


def _rect_contains(rect, x, y):
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry <= y <= ry + rh


def _clamp(value, low, high):
    if high < low:
        high = low
    return max(low, min(high, value))


def _split_screen_areas(screen):
    """Return (main, browser) or (None, None) for a two-view layout."""
    if screen is None:
        return None, None
    areas = []
    for area in screen.areas:
        if area.type == "VIEW_3D" and area.width > 20 and area.height > 20:
            areas.append(area)
    if len(areas) < 2:
        return None, None
    areas.sort(key=lambda a: (a.x, a.width))
    browser = areas[-1]
    mains = [a for a in areas[:-1]]
    main = max(mains, key=lambda a: a.width * a.height)
    return main, browser


def _roles_for_window(window=None):
    window = window or _get_window()
    if window is None:
        return None
    try:
        workspace = window.workspace
        if not _workspace_is_parts(workspace):
            return None
        screen = window.screen
    except Exception:
        return None
    main, browser = _split_screen_areas(screen)
    if browser is None:
        return None
    return {
        "window": window,
        "workspace": workspace,
        "screen": screen,
        "main": main,
        "browser": browser,
    }


def _rename_to_parts_workspace(workspace):
    if workspace is None:
        return
    if workspace.name != core.WS_NAME:
        desired = core.WS_NAME
        # WorkSpace.name is made unique by Blender automatically.
        workspace.name = desired


# ---------------------------------------------------------------------------
# Redraw / notifications
# ---------------------------------------------------------------------------

def tag_redraw():
    try:
        window = _get_window()
        if window is None:
            return
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                try:
                    area.tag_redraw()
                except Exception:
                    pass
    except Exception:
        pass


def _invalidate_highlight():
    runtime.highlight_pid = None
    runtime.highlight_batches = None


def _toast_expire(seq):
    if seq == runtime.toast_seq:
        runtime.toast_text = None
        runtime.toast_warn = False
        tag_redraw()
    return None


def begin_dialog(owner=None):
    """Suspend the overlay modal while a native Blender popup is interactive."""
    runtime.dialog_token += 1
    token = runtime.dialog_token
    runtime.dialog_open = True
    runtime.dialog_owner = owner
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    runtime.hover_id = None
    _invalidate_highlight()
    tag_redraw()
    return token


def _restart_modal_after_dialog():
    if not runtime.installed or runtime.dialog_open:
        return None
    window = _get_window()
    if window is not None:
        _ensure_modal(window)
    tag_redraw()
    return None


def end_dialog(token=None):
    if token is None or token == runtime.dialog_token:
        was_open = runtime.dialog_open
        runtime.dialog_open = False
        runtime.dialog_owner = None
        tag_redraw()
        if was_open and runtime.installed:
            try:
                bpy.app.timers.register(_restart_modal_after_dialog, first_interval=0.12)
            except Exception:
                pass


def toast(text, warn=False, seconds=2.4):
    runtime.toast_text = str(text)
    runtime.toast_warn = bool(warn)
    runtime.toast_until = time.monotonic() + seconds
    runtime.toast_seq += 1
    seq = runtime.toast_seq
    try:
        bpy.app.timers.register(lambda: _toast_expire(seq), first_interval=seconds)
    except Exception:
        pass
    tag_redraw()


def on_thumbnails_changed(part_id=None):
    if part_id is None:
        runtime.gpu_textures.clear()
        runtime.gpu_mode_textures.clear()
    else:
        pid = str(part_id)
        runtime.gpu_textures.pop(pid, None)
        prefix = pid + ":"
        for key in list(runtime.gpu_mode_textures.keys()):
            if str(key).startswith(prefix):
                runtime.gpu_mode_textures.pop(key, None)
    tag_redraw()


def _ensure_texture(part):
    image = thumbnails.get_image(part)
    if image is None:
        return None
    pid = core.part_id(part)
    path = str(part.get(core.KEY_THUMB_PATH, ""))
    entry = runtime.gpu_textures.get(pid)
    if entry is not None and entry.get("path") == path and entry.get("image") == image:
        return entry.get("texture")
    try:
        texture = gpu.texture.from_image(image)
    except Exception:
        return None
    runtime.gpu_textures[pid] = {"path": path, "image": image, "texture": texture}
    return texture


def _ensure_mode_texture(part, mode):
    image = thumbnails.get_mode_image(part, mode)
    if image is None:
        return None
    pid = core.part_id(part)
    mode_id = str(mode.get("id", ""))
    key = f"{pid}:{mode_id}"
    path = thumbnails.mode_preview_expected_file(part, mode)
    entry = runtime.gpu_mode_textures.get(key)
    if entry is not None and entry.get("path") == path and entry.get("image") == image:
        return entry.get("texture")
    try:
        texture = gpu.texture.from_image(image)
    except Exception:
        return None
    runtime.gpu_mode_textures[key] = {"path": path, "image": image, "texture": texture}
    return texture


# ---------------------------------------------------------------------------
# Chrome (header/toolbar visibility) for the dedicated workspace
# ---------------------------------------------------------------------------

def _try_set(obj, name, value):
    try:
        if hasattr(obj, name):
            setattr(obj, name, value)
    except Exception:
        pass


def _apply_browser_chrome(area):
    if area is None:
        return
    space = area.spaces.active
    if space is None or space.type != "VIEW_3D":
        return
    _try_set(space, "show_region_header", False)
    _try_set(space, "show_region_tool_header", False)
    _try_set(space, "show_region_toolbar", False)
    _try_set(space, "show_region_ui", False)
    _try_set(space, "show_region_asset_shelf", False)
    _try_set(space, "show_region_hud", False)
    _try_set(space, "show_gizmo", False)
    _try_set(space, "use_local_collections", False)
    try:
        space.overlay.show_overlays = False
    except Exception:
        pass


def _apply_edit_chrome(area):
    if area is None:
        return
    space = area.spaces.active
    if space is None or space.type != "VIEW_3D":
        return
    # Part editing intentionally uses Blender's native viewport header (mode
    # dropdown, View/Select/Add/Object menus, transform controls) so the custom
    # overlay no longer has to provide an Add-Object button or a mode switch.
    _try_set(space, "show_region_header", True)
    _try_set(space, "show_region_tool_header", False)
    _try_set(space, "show_region_toolbar", True)
    _try_set(space, "show_region_ui", False)
    _try_set(space, "show_region_asset_shelf", False)
    _try_set(space, "show_region_hud", False)
    _try_set(space, "show_gizmo", True)
    _try_set(space, "show_gizmo_navigate", True)
    _try_set(space, "use_local_collections", False)
    try:
        space.overlay.show_overlays = True
    except Exception:
        pass


def _apply_default_shading(space):
    if space is None:
        return
    try:
        shading = space.shading
        shading.type = "SOLID"
        shading.light = "STUDIO"
        shading.color_type = "MATERIAL"
        shading.show_shadows = True
        shading.show_cavity = True
        shading.cavity_type = "BOTH"
        shading.show_specular_highlight = True
    except Exception:
        pass


def _apply_workspace_chrome(window, initial=False):
    roles = _roles_for_window(window)
    if roles is None:
        return
    scene = _get_scene(window)
    mode = core.get_mode(scene)
    browser = roles["browser"]
    main = roles["main"]
    if scene is not None:
        core.normalize_scene(scene)
    if initial:
        if main is not None:
            _apply_default_shading(main.spaces.active)
            _try_set(main.spaces.active, "show_region_header", True)
            _try_set(main.spaces.active, "show_region_ui", False)
        _apply_default_shading(browser.spaces.active)
    _apply_edit_chrome(browser) if mode == core.MODE_EDIT else _apply_browser_chrome(browser)
    _show_assembly_only_in_main(window, roles)
    if mode != core.MODE_EDIT:
        _leave_local_view(browser, roles)
        _sanitize_assembly_selection(window)
    tag_redraw()


# ---------------------------------------------------------------------------
# Assembly / library viewport configuration
# ---------------------------------------------------------------------------

def _layer_collection_index(view_layer, target):
    """Return the index used by ``object.hide_collection`` for *target*.

    This mirrors BKE_layer_collection_from_index: every direct child of a
    parent list gets its number before descending into any child subtree.
    """
    if view_layer is None or target is None:
        return None
    master = view_layer.layer_collection
    if master is None:
        return None
    try:
        if master.as_pointer() == target.as_pointer():
            return 0
    except Exception:
        pass
    target_ptr = None
    try:
        target_ptr = target.as_pointer()
    except Exception:
        return None
    counter = 1

    def _walk(children):
        nonlocal counter
        for child in children:
            try:
                if child.as_pointer() == target_ptr:
                    return counter
            except Exception:
                pass
            counter += 1
        for child in children:
            found = _walk(child.children)
            if found is not None:
                return found
        return None

    return _walk(master.children)


def _isolate_view_collection(window, area, collection):
    """Use Blender's per-viewport local collections to show one collection."""
    if window is None or area is None or collection is None:
        return False
    if getattr(area, "type", None) != "VIEW_3D":
        return False
    space = area.spaces.active
    if space is None:
        return False
    layer = window.view_layer
    if layer is None:
        return False
    target = core.find_layer_collection(layer.layer_collection, collection)
    if target is None:
        try:
            layer.update()
        except Exception:
            pass
        target = core.find_layer_collection(layer.layer_collection, collection)
    if target is None:
        return False
    index = _layer_collection_index(layer, target)
    if index is None:
        return False
    region = _find_region(area, "WINDOW")
    try:
        _try_set(space, "use_local_collections", True)
        with _override_for_area(window, area, region):
            result = bpy.ops.object.hide_collection(
                "EXEC_DEFAULT", collection_index=int(index), toggle=False,
            )
        return "FINISHED" in result
    except Exception as exc:
        _log_exception("isolate_view_collection", exc)
        return False


def _show_assembly_only_in_main(window, roles=None):
    """The main viewport is an assembly-only view (local collections mode)."""
    scene = _get_scene(window)
    if scene is None:
        return False
    roles = roles or _roles_for_window(window)
    if roles is None:
        return False
    assembly = core.find_assembly(scene) or core.ensure_assembly(scene)
    main = roles.get("main")
    if main is None or assembly is None:
        return False
    ok = _isolate_view_collection(window, main, assembly)
    try:
        space = main.spaces.active
        _try_set(space, "show_gizmo_object_scale", False)
        _try_set(space, "show_gizmo_object_translate", True)
        _try_set(space, "show_gizmo_object_rotate", True)
    except Exception:
        pass
    try:
        main.tag_redraw()
    except Exception:
        pass
    return ok


def _sync_part_definitions_visibility(window, include_part=None):
    """Keep part definitions hidden except the part currently being edited."""
    scene = _get_scene(window)
    if scene is None or window is None:
        return
    view_layer = window.view_layer
    parts = core.list_parts(scene)
    for part in parts:
        core.set_part_excluded(part, True, scene, view_layer)
    if include_part is not None:
        core.set_part_excluded(include_part, False, scene, view_layer)
    try:
        lib = core.ensure_bool_library(scene)
    except Exception:
        lib = None
    if lib is not None:
        # Keep the library itself visible in the view layer so the owning
        # Boolean collection can be evaluated; only the active part's helper
        # collection should be visible in the 3D views.
        core.set_collection_excluded(lib, False, scene, view_layer)
        for part in parts:
            try:
                core.ensure_part_bool_collection(scene, part)
            except Exception:
                pass
        active_bool = (
            core.part_bool_collection(scene, include_part)
            if include_part is not None else None
        )
        for child in list(lib.children):
            try:
                core.set_collection_excluded(
                    child, child is not active_bool, scene, view_layer,
                )
            except Exception:
                pass


def _sanitize_assembly_selection(window):
    """In browse mode only assembly instances may stay selected.

    The main viewport is isolated to the assembly collection, but selection is
    window-global.  Hidden default/regular objects or excluded part definitions
    could otherwise be transformed by keyboard shortcuts without being visible.
    """
    scene = _get_scene(window)
    if scene is None or window is None:
        return False
    if core.get_mode(scene) == core.MODE_EDIT:
        return False
    assembly = core.find_assembly(scene)
    if assembly is None:
        return False
    allowed = {obj for obj in assembly.objects if core.is_part_instance(obj)}
    view_layer = window.view_layer
    changed = False
    try:
        selected = [obj for obj in view_layer.objects if obj.select_get()]
    except Exception:
        selected = []
    for obj in selected:
        if obj not in allowed:
            try:
                obj.select_set(False)
                changed = True
            except Exception:
                pass
    try:
        active = view_layer.objects.active
        if active is not None and active not in allowed:
            remaining = None
            for obj in allowed:
                try:
                    if obj.select_get():
                        remaining = obj
                        break
                except Exception:
                    continue
            view_layer.objects.active = remaining
            changed = True
    except Exception:
        pass
    return changed


def _selection_has_non_instance(window):
    try:
        view_layer = window.view_layer
        scene = window.scene
    except Exception:
        return False
    if view_layer is None or scene is None:
        return False
    assembly = core.find_assembly(scene)
    allowed = {obj for obj in assembly.objects if core.is_part_instance(obj)} if assembly else set()
    try:
        for obj in view_layer.objects:
            try:
                if obj.select_get() and obj not in allowed:
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _enforce_part_visibility_policy(window):
    """Keep definitions excluded; only the part being edited is included."""
    scene = _get_scene(window)
    if scene is None or window is None:
        return False
    parts = core.list_parts(scene)
    if not parts:
        return False
    active = core.get_active_part(scene) if core.get_mode(scene) == core.MODE_EDIT else None
    view_layer = window.view_layer
    changed = False
    for part in parts:
        should_exclude = part is not active
        current = core.part_is_excluded(part, scene, view_layer)
        if current is None:
            continue
        if current != should_exclude:
            if core.set_part_excluded(part, should_exclude, scene, view_layer):
                changed = True
    try:
        lib = core.ensure_bool_library(scene)
    except Exception:
        lib = None
    if lib is not None:
        if core.collection_is_excluded(lib, scene, view_layer):
            if core.set_collection_excluded(lib, False, scene, view_layer):
                changed = True
        for part in parts:
            try:
                core.ensure_part_bool_collection(scene, part)
            except Exception:
                pass
        active_bool = (
            core.part_bool_collection(scene, active) if active is not None else None
        )
        for child in list(lib.children):
            should_exclude = child is not active_bool
            current = core.collection_is_excluded(child, scene, view_layer)
            if current is not None and current != should_exclude:
                if core.set_collection_excluded(child, should_exclude, scene, view_layer):
                    changed = True
    if changed:
        tag_redraw()
    return changed


def _prepare_workbench_scene(window, migrate=True):
    """Ensure assembly structures exist and the library is hidden by default."""
    scene = _get_scene(window)
    if scene is None:
        return False
    has_library = core.find_library(scene) is not None
    if migrate:
        if has_library or _workspace_is_parts(window.workspace):
            core.migrate_scene(scene)
    elif not has_library:
        return False
    try:
        core.ensure_assembly(scene)
    except Exception:
        pass
    active = core.get_active_part(scene) if core.get_mode(scene) == core.MODE_EDIT else None
    _sync_part_definitions_visibility(window, include_part=active)
    if active is not None:
        try:
            core.set_active_layer_collection(scene, active)
        except Exception:
            pass
    return True


# ---------------------------------------------------------------------------
# Local view / edit mode helpers
# ---------------------------------------------------------------------------

def _override_for_area(window, area, region=None):
    region = region or _find_region(area, "WINDOW")
    return bpy.context.temp_override(
        window=window,
        screen=window.screen,
        area=area,
        region=region,
        view_layer=window.view_layer,
        scene=window.scene,
    )


def _view_is_local(area):
    try:
        space = area.spaces.active
        return space is not None and space.local_view is not None
    except Exception:
        return False


def _leave_local_view(browser, roles=None):
    if browser is None or not _view_is_local(browser):
        return
    window = (roles or {}).get("window") or _get_window()
    if window is None:
        return
    region = _find_region(browser, "WINDOW")
    try:
        with _override_for_area(window, browser, region):
            bpy.ops.view3d.localview(frame_selected=False)
    except Exception as exc:
        _log_exception("leave_local_view", exc)


def _object_mode(context=None):
    """Return a normalized Blender object mode for the active object.

    ``context.mode`` uses legacy names such as ``PAINT_VERTEX`` while
    ``Object.mode`` already exposes the same identifiers as the mode-set
    operator (``VERTEX_PAINT`` etc.).  Prefer Object.mode so paint modes and the
    mode dropdown agree with native Blender.
    """
    context = context or bpy.context
    obj = None
    try:
        obj = getattr(context, "object", None)
    except Exception:
        obj = None
    if obj is None:
        try:
            view_layer = getattr(context, "view_layer", None)
            if view_layer is not None:
                obj = view_layer.objects.active
        except Exception:
            obj = None
    candidates = []
    if obj is not None:
        try:
            candidates.append(str(obj.mode or ""))
        except Exception:
            pass
    try:
        candidates.append(str(getattr(context, "mode", "") or ""))
    except Exception:
        pass
    mapping = {
        "OBJECT": "OBJECT",
        "EDIT": "EDIT",
        "SCULPT": "SCULPT",
        "VERTEX_PAINT": "VERTEX_PAINT",
        "PAINT_VERTEX": "VERTEX_PAINT",
        "WEIGHT_PAINT": "WEIGHT_PAINT",
        "PAINT_WEIGHT": "WEIGHT_PAINT",
        "TEXTURE_PAINT": "TEXTURE_PAINT",
        "PAINT_TEXTURE": "TEXTURE_PAINT",
        "POSE": "POSE",
    }
    for mode in candidates:
        if not mode:
            continue
        if mode in mapping:
            return mapping[mode]
        if mode.startswith("EDIT"):
            return "EDIT"
        if mode.startswith("SCULPT"):
            return "SCULPT"
        if mode.startswith("POSE"):
            return "POSE"
    return "OBJECT"


MODE_MENU_ITEMS = (
    ("OBJECT", "物体模式", "object_mode"),
    ("EDIT", "编辑模式", "pencil"),
    ("SCULPT", "雕刻模式", "sphere"),
    ("VERTEX_PAINT", "顶点绘制", "vertex_paint"),
    ("WEIGHT_PAINT", "权重绘制", "weight_paint"),
    ("TEXTURE_PAINT", "纹理绘制", "texture_paint"),
    ("POSE", "姿态模式", "pose"),
)


def object_mode_label(mode=None):
    mode = mode or _object_mode()
    return {
        "OBJECT": "物体模式",
        "EDIT": "编辑模式",
        "SCULPT": "雕刻模式",
        "VERTEX_PAINT": "顶点绘制",
        "WEIGHT_PAINT": "权重绘制",
        "TEXTURE_PAINT": "纹理绘制",
        "POSE": "姿态模式",
    }.get(mode, "物体模式")


def _is_object_mode_actual():
    """Return True only if Blender is genuinely in Object Mode.

    Relying solely on the normalized display mode could make an unhandled
    special mode look like Object Mode and skip the mode switch.  This checks
    the raw context/Object modes so leaving edit works for every Blender mode.
    """
    try:
        context_mode = str(getattr(bpy.context, "mode", "") or "")
    except Exception:
        context_mode = ""
    if context_mode and context_mode != "OBJECT":
        return False
    try:
        obj = getattr(bpy.context, "object", None)
        if obj is None:
            view_layer = getattr(bpy.context, "view_layer", None)
            if view_layer is not None:
                obj = view_layer.objects.active
        if obj is not None:
            obj_mode = str(getattr(obj, "mode", "") or "")
            if obj_mode and obj_mode != "OBJECT":
                return False
    except Exception:
        pass
    return True


def _switch_to_object_mode(window, browser):
    if window is None or browser is None:
        return False
    if _is_object_mode_actual():
        return True
    region = _find_region(browser, "WINDOW")
    try:
        with _override_for_area(window, browser, region):
            bpy.ops.object.mode_set(mode="OBJECT")
        return True
    except Exception as exc:
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
            return True
        except Exception:
            _log_exception("switch_to_object_mode", exc)
            return False


def _select_edit_objects(scene, part, active=None):
    """Select the part and its Boolean helpers (used for Local View setup)."""
    objects = core.part_edit_objects(scene, part)
    if not objects:
        try:
            core.deselect_all(bpy.context.view_layer)
        except Exception:
            pass
        return []
    if active is not None and active not in objects:
        active = None
    if active is None:
        part_objects = core.part_objects(part)
        active = part_objects[0] if part_objects else objects[0]
    core.select_only(objects, active)
    return objects


def _enter_local_view(window, browser, part, active=None):
    if browser is None or part is None:
        return False
    scene = _get_scene(window)
    objects = core.part_edit_objects(scene, part)
    if not objects:
        _leave_local_view(browser, {"window": window})
        return False
    # Local collections visibility would mask the source objects; the part
    # edit viewport uses local view instead.
    try:
        _try_set(browser.spaces.active, "use_local_collections", False)
    except Exception:
        pass
    # Objects hidden by another local view cannot be selected, so always leave
    # local view first when it is active.
    if _view_is_local(browser):
        _leave_local_view(browser, {"window": window})
    _select_edit_objects(scene, part, active)
    region = _find_region(browser, "WINDOW")
    try:
        with _override_for_area(window, browser, region):
            bpy.ops.view3d.localview(frame_selected=False)
    except Exception as exc:
        _log_exception("enter_local_view", exc)
        return False
    # Keep all part objects and Boolean helpers inside the local view, but leave
    # only one active object selected for editing.
    try:
        if active is not None and active in objects:
            target = active
        else:
            part_objects = core.part_objects(part)
            target = part_objects[0] if part_objects else objects[0]
        core.select_only([target], target)
    except Exception:
        pass
    _frame_local_view(window, browser, part)
    return _view_is_local(browser)


def _frame_local_view(window, browser, part):
    """Frame *part* in the isolated right viewport.

    The regular 'view_all' operator frames very tightly (and did not work
    reliably right after entering local view from a script), so the camera
    distance is computed explicitly from the part bounds and viewport shape.
    """
    if browser is None or part is None:
        return
    try:
        space = browser.spaces.active
        r3d = space.region_3d
        region = _find_region(browser, "WINDOW")
        if r3d is None or region is None:
            return
        depsgraph = bpy.context.evaluated_depsgraph_get()
        scene = _get_scene(window)
        bounds = core.edit_bounds(scene, part, depsgraph=depsgraph, evaluated=True)
        if bounds is None:
            return
        center, radius, _lo, _hi = bounds
        radius = max(float(radius), 0.01)
        # Use the usable viewport area (the native tool shelf overlays the
        # left edge and our floating toolbar overlays the bottom).
        reserved = _edit_reserved_width({"browser": browser, "main": None, "window": window})
        bottom_overlay = _browser_bottom_overlay_height({"browser": browser})
        width = max(80.0, float(region.width) - reserved)
        height = max(80.0, float(region.height) - 68.0 - bottom_overlay)
        aspect = width / height
        lens = max(5.0, float(space.lens))
        sensor = 36.0
        hfov = 2.0 * math.atan(sensor / (2.0 * lens))
        if aspect >= 1.0:
            vfov = 2.0 * math.atan(math.tan(hfov * 0.5) / aspect)
        else:
            vfov = 2.0 * math.atan(math.tan(hfov * 0.5) / aspect)
        fov = min(hfov, vfov)
        distance = radius / max(0.05, math.sin(fov * 0.5)) * 1.45
        r3d.view_location = center
        r3d.view_distance = distance
        try:
            r3d.update()
        except Exception:
            pass
    except Exception as exc:
        _log_exception("frame_local_view", exc)


def _frame_all_in_edit(window, browser, part=None):
    if part is not None and _view_is_local(browser):
        _frame_local_view(window, browser, part)


def refresh_edit_isolation(part, frame=True):
    """Make sure the right viewport isolates *part* (or is empty for no objects)."""
    window = _get_window()
    roles = _roles_for_window(window)
    if roles is None:
        return
    browser = roles["browser"]
    frame = bool(frame)
    if part is None:
        _leave_local_view(browser, roles)
        return
    scene = _get_scene(window)
    objects = core.part_edit_objects(scene, part)
    if not objects:
        _leave_local_view(browser, roles)
        return
    if not _view_is_local(browser):
        _enter_local_view(window, browser, part)
    elif frame:
        _frame_all_in_edit(window, browser, part)
    tag_redraw()


def after_object_added(part, obj=None):
    """Called after an object was added to the active part."""
    window = _get_window()
    roles = _roles_for_window(window)
    if roles is None:
        return
    browser = roles["browser"]
    active_obj = obj
    if active_obj is not None:
        try:
            core.select_only([active_obj], active_obj)
        except Exception:
            pass
    scene = _get_scene(window)
    if part is not None and core.part_edit_objects(scene, part):
        if _view_is_local(browser):
            _frame_local_view(window, browser, part)
        else:
            _enter_local_view(window, browser, part)
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.tooltip = None
    _invalidate_highlight()
    tag_redraw()


def after_object_set_changed(part):
    """Called when native operators add/remove objects in the part."""
    window = _get_window()
    roles = _roles_for_window(window)
    if roles is None:
        return
    browser = roles["browser"]
    if part is None:
        return
    scene = _get_scene(window)
    if core.part_edit_objects(scene, part):
        if not _view_is_local(browser):
            _enter_local_view(window, browser, part)
    else:
        _leave_local_view(browser, roles)
    _invalidate_highlight()
    tag_redraw()


def after_boolean_added(part, obj=None):
    """Called after a Boolean helper was added to the active part."""
    window = _get_window()
    roles = _roles_for_window(window)
    if roles is None:
        return
    scene = _get_scene(window)
    browser = roles["browser"]
    if scene is None or part is None:
        return
    core.ensure_part_bool_collection(scene, part)
    _sync_part_definitions_visibility(window, include_part=part)
    if obj is not None:
        try:
            core.select_only([obj], obj)
        except Exception:
            pass
    # A newly added helper lives in a separate collection.  Rebuild Local View
    # so the cutter and the part are visible together.
    if _view_is_local(browser):
        _leave_local_view(browser, roles)
    _enter_local_view(window, browser, part, active=obj)
    runtime.menu = None
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.tooltip = None
    _invalidate_highlight()
    tag_redraw()


# ---------------------------------------------------------------------------
# Placement modes
# ---------------------------------------------------------------------------

def _placement_identity_quaternion():
    return Quaternion((1.0, 0.0, 0.0, 0.0))


def _placement_reset_runtime():
    runtime.placement_part_id = ""
    runtime.placement_mode_id = ""
    runtime.placement_rotation = None
    runtime.placement_scene = None
    runtime.placement_snapshot = {}
    runtime.placement_saving = False
    runtime.placement_restore_pending = False
    runtime.placement_native_rotate_pending = False
    runtime.placement_preview_dirty = False
    runtime.placement_preview_due = 0.0
    runtime.placement_drag = None


def _placement_matrix_close(a, b, tol=1e-4):
    try:
        for i in range(4):
            for j in range(4):
                av = float(a[i][j])
                bv = float(b[i][j])
                if abs(av - bv) > tol * max(1.0, abs(av), abs(bv)):
                    return False
        return True
    except Exception:
        return False


def _placement_is_pure_rotation(delta):
    """True for a rotation around the library origin, with no translation/scale."""
    try:
        if delta.to_translation().length > 1e-4:
            return False
        rot = delta.to_3x3()
        if abs(float(rot.determinant()) - 1.0) > 1e-3:
            return False
        ortho = rot.transposed() @ rot
        for i in range(3):
            for j in range(3):
                expected = 1.0 if i == j else 0.0
                if abs(float(ortho[i][j]) - expected) > 1e-3:
                    return False
        return True
    except Exception:
        return False


def _placement_snapshot(scene, part):
    roots = core.placement_edit_roots(scene, part, include_bool=True)
    snapshot = {}
    for obj in roots:
        try:
            snapshot[obj] = obj.matrix_world.copy()
        except Exception:
            continue
    return snapshot


def _placement_reset_snapshot(scene, part):
    runtime.placement_snapshot = _placement_snapshot(scene, part)


def _placement_first_mode_id(part):
    try:
        modes = core.placement_modes(part)
    except Exception:
        return ""
    if not modes:
        return ""
    return str(modes[0].get("id", ""))


def _placement_refresh_card_thumbnail(part):
    if part is None:
        return False
    try:
        return thumbnails.ensure_card_thumbnail(part)
    except Exception as exc:
        _log_exception("placement_card_thumbnail", exc)
        return False


def _placement_schedule_previews(part):
    if part is None:
        return
    try:
        thumbnails.schedule_mode_previews(part)
    except Exception as exc:
        _log_exception("placement_mode_previews", exc)


def _placement_mark_previews_dirty(delay=0.4):
    runtime.placement_preview_dirty = True
    runtime.placement_preview_due = time.monotonic() + float(delay)


def _placement_refresh_previews(part):
    runtime.placement_preview_dirty = False
    runtime.placement_preview_due = 0.0
    _placement_refresh_card_thumbnail(part)
    _placement_schedule_previews(part)


def _placement_enter_edit(scene, part):
    """Apply the active placement mode while a part is being edited."""
    if scene is None or part is None:
        return False
    pid = core.part_id(part)
    if runtime.placement_part_id == pid and runtime.placement_rotation is not None:
        runtime.placement_scene = scene
        _placement_reset_snapshot(scene, part)
        _placement_refresh_card_thumbnail(part)
        _placement_schedule_previews(part)
        return True
    if runtime.placement_part_id and runtime.placement_rotation is not None:
        old_scene = runtime.placement_scene or scene
        old_part = core.get_part(old_scene, runtime.placement_part_id)
        if old_part is not None:
            _placement_restore_base(old_scene, old_part)
        else:
            _placement_reset_runtime()
    mode = core.active_placement_mode(part)
    if mode is None:
        return False
    quat = core.active_placement_quaternion(part)
    core.apply_placement_rotation(scene, part, quat, compensate_instances=True, include_bool=True)
    runtime.placement_part_id = pid
    runtime.placement_mode_id = mode["id"]
    runtime.placement_rotation = quat
    runtime.placement_scene = scene
    _placement_reset_snapshot(scene, part)
    _placement_refresh_card_thumbnail(part)
    _placement_schedule_previews(part)
    return True


def _placement_capture_global(scene, part):
    """Capture a whole-part rotation as the active placement mode's rotation.

    Selecting every part root (and root Boolean helper) and rotating them with
    Blender's Rotate tool in Object Mode updates the active placement mode.
    Instance empties are counter-rotated immediately so already placed parts
    stay visually fixed while the part definition is being inspected.
    """
    if scene is None or part is None:
        return False
    if runtime.placement_saving or runtime.placement_part_id != core.part_id(part):
        return False
    if runtime.placement_rotation is None:
        return False
    if core.get_mode(scene) != core.MODE_EDIT:
        return False
    roots = core.placement_edit_roots(scene, part, include_bool=True)
    snapshot = runtime.placement_snapshot
    if set(snapshot.keys()) != set(roots):
        runtime.placement_snapshot = _placement_snapshot(scene, part)
        return False
    if not roots:
        return False
    current = {}
    changed = 0
    deltas = []
    for obj in roots:
        try:
            cur = obj.matrix_world.copy()
        except Exception:
            continue
        current[obj] = cur
        prev = snapshot.get(obj)
        if prev is None:
            continue
        if not _placement_matrix_close(cur, prev):
            changed += 1
            try:
                deltas.append(cur @ prev.inverted_safe())
            except Exception:
                continue
    if changed == 0:
        return False
    if changed != len(roots) or len(current) != len(roots) or len(deltas) != len(roots):
        runtime.placement_snapshot = current
        return False
    first = deltas[0]
    if not all(_placement_matrix_close(first, delta, tol=2e-4) for delta in deltas[1:]):
        runtime.placement_snapshot = current
        return False
    if not _placement_is_pure_rotation(first):
        runtime.placement_snapshot = current
        return False
    mode_id = runtime.placement_mode_id
    if core.get_placement_mode(part, mode_id) is None:
        active = core.active_placement_mode(part)
        if active is None:
            runtime.placement_snapshot = current
            return False
        mode_id = active["id"]
        runtime.placement_mode_id = mode_id
    delta_q = first.to_quaternion()
    if abs(float(delta_q.w)) >= 1.0 - 1e-12:
        runtime.placement_snapshot = current
        return False
    new_q = (delta_q @ runtime.placement_rotation).normalized()
    try:
        core.set_placement_rotation(part, mode_id, new_q)
    except Exception as exc:
        _log_exception("capture_placement_rotation", exc)
        runtime.placement_snapshot = current
        return False
    core.compensate_part_instances(scene, part, delta_q)
    runtime.placement_rotation = new_q
    runtime.placement_snapshot = current
    _placement_mark_previews_dirty()
    tag_redraw()
    return True


def _placement_restore_base(scene, part):
    """Restore the base (mode-less) orientation before leaving part edit."""
    if scene is None or part is None:
        if runtime.placement_part_id:
            _placement_reset_runtime()
        return False
    pid = core.part_id(part)
    if runtime.placement_part_id != pid or runtime.placement_rotation is None:
        if runtime.placement_part_id == pid:
            _placement_reset_runtime()
        return False
    _placement_capture_global(scene, part)
    quat = runtime.placement_rotation
    if quat is not None:
        core.apply_placement_rotation(
            scene, part, quat.inverted(), compensate_instances=True, include_bool=True,
        )
    _placement_reset_runtime()
    return True


def _placement_refresh_view(window, scene, roles, part):
    try:
        if roles is not None and _view_is_local(roles["browser"]):
            _frame_all_in_edit(window, roles["browser"], part)
    except Exception as exc:
        _log_exception("placement_refresh_view", exc)


def _placement_set_mode(window, part, mode_id):
    scene = _get_scene(window) if window is not None else None
    roles = _roles_for_window(window) if window is not None else None
    if scene is None or roles is None or part is None:
        return False
    target = core.get_placement_mode(part, mode_id)
    if target is None:
        toast("找不到这个摆放模式", warn=True)
        return False
    browser = roles["browser"]
    try:
        if not _switch_to_object_mode(window, browser):
            toast("无法切换到物体模式", warn=True)
            return False
    except Exception:
        pass
    _placement_capture_global(scene, part)
    if runtime.placement_part_id != core.part_id(part) or runtime.placement_rotation is None:
        _placement_enter_edit(scene, part)
    old_q = runtime.placement_rotation or core.active_placement_quaternion(part)
    new_q = core._coerce_rotation(target.get("rotation"))
    delta = new_q @ old_q.inverted()
    core.apply_placement_rotation(scene, part, delta, compensate_instances=True, include_bool=True)
    core.set_active_placement_mode(part, target["id"])
    runtime.placement_mode_id = target["id"]
    runtime.placement_rotation = new_q
    _placement_reset_snapshot(scene, part)
    _placement_schedule_previews(part)
    _placement_refresh_view(window, scene, roles, part)
    tag_redraw()
    return True


def _placement_add_mode(window, part):
    scene = _get_scene(window) if window is not None else None
    if scene is None or part is None:
        return None
    _placement_capture_global(scene, part)
    if runtime.placement_part_id != core.part_id(part) or runtime.placement_rotation is None:
        _placement_enter_edit(scene, part)
    try:
        mode = core.add_placement_mode(part, activate=True)
    except Exception as exc:
        _log_exception("add_placement_mode", exc)
        toast("无法新增摆放模式", warn=True)
        return None
    runtime.placement_mode_id = mode["id"]
    runtime.placement_rotation = core._coerce_rotation(mode.get("rotation"))
    _placement_reset_snapshot(scene, part)
    _placement_schedule_previews(part)
    tag_redraw()
    return mode


def _placement_move_mode(window, part, mode_id, delta):
    scene = _get_scene(window) if window is not None else None
    if scene is None or part is None:
        return False
    _placement_capture_global(scene, part)
    old_first = _placement_first_mode_id(part)
    try:
        core.move_placement_mode(part, mode_id, delta)
    except Exception as exc:
        _log_exception("move_placement_mode", exc)
        return False
    new_first = _placement_first_mode_id(part)
    runtime.placement_snapshot = _placement_snapshot(scene, part)
    if old_first != new_first:
        _placement_refresh_card_thumbnail(part)
    _placement_schedule_previews(part)
    tag_redraw()
    return True


def _placement_delete_mode(window, part, mode_id):
    scene = _get_scene(window) if window is not None else None
    roles = _roles_for_window(window) if window is not None else None
    if scene is None or part is None:
        return False
    try:
        if len(core.placement_modes(part)) <= 1:
            toast("至少需要保留一个摆放模式", warn=True)
            return False
    except Exception:
        return False
    browser = roles["browser"] if roles is not None else None
    if browser is not None:
        try:
            _switch_to_object_mode(window, browser)
        except Exception:
            pass
    _placement_capture_global(scene, part)
    old_first = _placement_first_mode_id(part)
    active = core.active_placement_mode(part)
    was_active = active is not None and active["id"] == str(mode_id)
    old_q = runtime.placement_rotation or core._coerce_rotation(active.get("rotation") if active else None)
    try:
        core.delete_placement_mode(part, mode_id)
    except Exception as exc:
        _log_exception("delete_placement_mode", exc)
        toast("无法删除摆放模式", warn=True)
        return False
    if was_active:
        new_active = core.active_placement_mode(part)
        new_q = core.active_placement_quaternion(part) if new_active is not None else _placement_identity_quaternion()
        delta = new_q @ old_q.inverted()
        core.apply_placement_rotation(scene, part, delta, compensate_instances=True, include_bool=True)
        runtime.placement_rotation = new_q
        runtime.placement_mode_id = new_active["id"] if new_active is not None else ""
        _placement_reset_snapshot(scene, part)
        if roles is not None:
            _placement_refresh_view(window, scene, roles, part)
    new_first = _placement_first_mode_id(part)
    if old_first != new_first:
        _placement_refresh_card_thumbnail(part)
    _placement_schedule_previews(part)
    tag_redraw()
    return True


def _placement_mode_index(part, mode_id):
    try:
        return core.placement_mode_ids(part).index(str(mode_id))
    except Exception:
        return -1


def _placement_move_mode_to(window, part, mode_id, target_index):
    if part is None:
        return False
    try:
        count = len(core.placement_modes(part))
        current = _placement_mode_index(part, mode_id)
        target = max(0, min(int(target_index), max(0, count - 1)))
    except Exception:
        return False
    if current < 0 or current == target:
        return False
    return _placement_move_mode(window, part, mode_id, target - current)


def _start_placement_drag(press, event):
    runtime.placement_drag = {
        "part_id": str(press.get("part_id", "")),
        "mode_id": str(press.get("mode_id", "")),
        "start_index": int(press.get("index", 0)),
        "start_x": float(press.get("start_x", getattr(event, "mouse_x", 0.0))),
        "start_y": float(press.get("start_y", getattr(event, "mouse_y", 0.0))),
        "mouse_x": float(getattr(event, "mouse_x", 0.0)),
        "mouse_y": float(getattr(event, "mouse_y", 0.0)),
        "gap": int(press.get("index", 0)),
        "insert_gap": int(press.get("index", 0)),
        "target_index": int(press.get("index", 0)),
    }
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    _invalidate_highlight()
    tag_redraw()


def _placement_mode_drag_update(window, event):
    drag = runtime.placement_drag
    if drag is None:
        return
    try:
        drag["mouse_x"] = float(event.mouse_x)
        drag["mouse_y"] = float(event.mouse_y)
    except Exception:
        pass
    roles, lx, ly = _event_region_coords(window, event)
    runtime.cursor = (lx, ly) if lx is not None else None
    if lx is not None and roles is not None:
        scene = _get_scene(window)
        part = core.get_active_part(scene)
        wsize = _window_region_size(roles)
        if part is not None and wsize is not None and drag.get("part_id") == core.part_id(part):
            has_objects = bool(core.part_edit_objects(scene, part))
            el = _edit_layout(
                wsize[0], wsize[1], has_objects, part=part, scene=scene,
                left_reserved=_edit_reserved_width(roles),
                bottom_reserved=_browser_bottom_overlay_height(roles),
            )
            tiles = el["mode_tiles"]
            target = 0
            if tiles:
                best = None
                for index, tile in enumerate(tiles):
                    cx = tile["rect"][0] + tile["rect"][2] * 0.5
                    distance = abs(lx - cx)
                    if best is None or distance < best:
                        best = distance
                        target = index
            drag["target_index"] = target
    tag_redraw()


def _placement_start_rotate(window, part):
    """Select the whole part and start Blender's native Rotate tool around its origin."""
    scene = _get_scene(window) if window is not None else None
    roles = _roles_for_window(window) if window is not None else None
    if scene is None or roles is None or part is None:
        return False
    browser = roles["browser"]
    try:
        if not _switch_to_object_mode(window, browser):
            toast("无法切换到物体模式", warn=True)
            return False
    except Exception:
        pass
    _placement_capture_global(scene, part)
    if runtime.placement_part_id != core.part_id(part) or runtime.placement_rotation is None:
        _placement_enter_edit(scene, part)
    roots = core.placement_edit_roots(scene, part, include_bool=True)
    if not roots:
        toast("空零件没有可旋转的物体", warn=True)
        return False
    try:
        core.select_only(roots, roots[0], window.view_layer if window is not None else None)
    except Exception as exc:
        _log_exception("placement_select_roots", exc)
        return False
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.tooltip = None

    def _invoke():
        try:
            win = window if window is not None else _get_window()
            current_area = browser
            region = _find_region(current_area, "WINDOW")
            if win is None or region is None:
                return None
            with _override_for_area(win, current_area, region):
                bpy.ops.transform.rotate("INVOKE_DEFAULT", center_override=(0.0, 0.0, 0.0))
        except Exception as exc:
            _log_exception("start_placement_rotate", exc)
            toast("无法开始旋转模式，请直接选择整个零件后按 R", warn=True)
        return None

    try:
        bpy.app.timers.register(_invoke, first_interval=0.06)
    except Exception as exc:
        _log_exception("schedule_placement_rotate", exc)
        return False
    tag_redraw()
    return True


def _placement_watch(token):
    if not runtime.installed or token != runtime.watch_token:
        return None
    try:
        if runtime.loading or runtime.placement_saving:
            return 0.1
        window = _get_window()
        if window is None:
            return 0.1
        scene = _get_scene(window)
        if scene is None or not _workspace_is_parts(window.workspace):
            return 0.1
        if core.get_mode(scene) != core.MODE_EDIT:
            return 0.1
        part = core.get_active_part(scene)
        if part is None:
            return 0.1
        if runtime.placement_part_id != core.part_id(part):
            return 0.1
        _placement_capture_global(scene, part)
        if (
            runtime.placement_preview_dirty
            and time.monotonic() >= runtime.placement_preview_due
            and not runtime.dialog_open
            and not _foreign_modal_running(window)
        ):
            _placement_refresh_previews(part)
    except Exception as exc:
        _log_exception("placement_watch", exc)
    return 0.1


def _placement_suspend_for_save():
    """Write the mode-less base orientation into the .blend file."""
    if runtime.placement_saving:
        return False
    if runtime.placement_part_id == "" or runtime.placement_rotation is None:
        return False
    scene = runtime.placement_scene
    part = core.get_part(scene, runtime.placement_part_id) if scene is not None else None
    if scene is None or part is None:
        _placement_reset_runtime()
        return False
    _placement_capture_global(scene, part)
    quat = runtime.placement_rotation
    runtime.placement_save_serial += 1
    serial = runtime.placement_save_serial
    runtime.placement_saving = True
    runtime.placement_restore_pending = True
    if quat is not None:
        core.apply_placement_rotation(
            scene, part, quat.inverted(), compensate_instances=True, include_bool=True,
        )

    def _fallback():
        if runtime.placement_saving and runtime.placement_save_serial == serial:
            _placement_restore_after_save()
        return None

    try:
        bpy.app.timers.register(_fallback, first_interval=1.5, persistent=True)
    except Exception:
        pass
    return True


def _placement_restore_after_save():
    """Re-apply the transient placement orientation after a successful save."""
    if not runtime.placement_saving:
        return False
    scene = runtime.placement_scene
    part = core.get_part(scene, runtime.placement_part_id) if scene is not None else None
    quat = runtime.placement_rotation
    if scene is not None and part is not None and quat is not None:
        core.apply_placement_rotation(
            scene, part, quat, compensate_instances=True, include_bool=True,
        )
        _placement_reset_snapshot(scene, part)
    runtime.placement_saving = False
    runtime.placement_restore_pending = False
    tag_redraw()
    return True


def enter_edit_now(part, window=None):
    """Enter part-edit mode; requires that the workspace is already active."""
    window = window or _get_window()
    scene = _get_scene(window)
    if window is None or scene is None or part is None:
        return False, "找不到零件"
    if not _workspace_is_parts(window.workspace):
        return False, "当前不在零件工作台中"
    roles = _roles_for_window(window)
    if roles is None:
        return False, "工作区布局不完整"

    browser = roles["browser"]
    # Make sure we are in object mode before changing selection.
    if not _switch_to_object_mode(window, browser):
        return False, "请先退出编辑模式或雕刻模式"

    previous_mode = core.get_mode(scene)
    if previous_mode == core.MODE_EDIT:
        old = core.get_active_part(scene)
        if old is not None and old is not part:
            _finish_edit_logic(window, roles, old, old is not part)
        else:
            _switch_to_object_mode(window, browser)

    # The source collection must be present in the view layer for Local View
    # and mode editing.  The main viewport locally isolates the assembly, so it
    # stays free of the definition objects.
    core.ensure_part_bool_collection(scene, part)
    _sync_part_definitions_visibility(window, include_part=part)
    core.set_active_layer_collection(scene, part)
    _show_assembly_only_in_main(window, roles)
    _apply_edit_chrome(browser)
    objects = core.part_edit_objects(scene, part)
    core.set_mode(scene, core.MODE_EDIT, core.part_id(part))
    try:
        _placement_enter_edit(scene, part)
    except Exception as exc:
        _log_exception("placement_enter_edit", exc)
    runtime.menu = None
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    runtime.scroll = 0.0
    _invalidate_highlight()

    if objects:
        _enter_local_view(window, browser, part)
    else:
        _leave_local_view(browser, roles)
        try:
            core.deselect_all(window.view_layer)
        except Exception:
            pass
    tag_redraw()
    return True, ""


def _finish_edit_logic(window, roles, part, refresh_thumbnail=True):
    scene = _get_scene(window)
    browser = roles["browser"]
    # Leave any mode first.  Tab / sculpt can be active while the toolbar is used.
    _switch_to_object_mode(window, browser)
    try:
        _placement_restore_base(scene, part)
    except Exception as exc:
        _log_exception("placement_restore_base", exc)
    _leave_local_view(browser, roles)
    # Definitions are recentred while they have not been placed yet.  This
    # keeps the drop pivot (bottom center) predictable for the first instance.
    if part is not None:
        try:
            core.recenter_part_if_unplaced(scene, part)
        except Exception:
            pass
    try:
        core.deselect_all(window.view_layer)
    except Exception:
        pass
    try:
        _sync_part_definitions_visibility(window, include_part=None)
    except Exception:
        pass
    _apply_browser_chrome(browser)
    _show_assembly_only_in_main(window, roles)
    core.reset_active_layer_collection()
    core.set_mode(scene, core.MODE_BROWSE, core.part_id(part) if part is not None else "")
    if part is not None and refresh_thumbnail:
        thumbnails.mark_dirty(part)
        thumbnails.schedule(part)
    runtime.menu = None
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    runtime.scroll = 0.0
    _invalidate_highlight()
    tag_redraw()


def exit_edit_now(window=None, refresh_thumbnail=True):
    window = window or _get_window()
    scene = _get_scene(window)
    if window is None or scene is None:
        return False, "找不到窗口"
    if core.get_mode(scene) != core.MODE_EDIT:
        return True, ""
    if not _workspace_is_parts(window.workspace):
        part = core.get_active_part(scene)
        try:
            _placement_restore_base(scene, part)
        except Exception as exc:
            _log_exception("placement_restore_base", exc)
        core.set_mode(scene, core.MODE_BROWSE, core.part_id(part) if part is not None else "")
        if part is not None:
            try:
                _sync_part_definitions_visibility(window, include_part=None)
            except Exception:
                pass
        core.reset_active_layer_collection()
        return True, ""
    roles = _roles_for_window(window)
    if roles is None:
        part = core.get_active_part(scene)
        try:
            _placement_restore_base(scene, part)
        except Exception as exc:
            _log_exception("placement_restore_base", exc)
        core.set_mode(scene, core.MODE_BROWSE)
        return True, ""
    part = core.get_active_part(scene)
    _finish_edit_logic(window, roles, part, refresh_thumbnail=refresh_thumbnail)
    return True, ""


# ---------------------------------------------------------------------------
# Layout helpers: browser
# ---------------------------------------------------------------------------

def _card_metrics(card_w):
    thumb = card_w - 16.0
    card_h = card_w + 42.0
    return thumb, card_h


def browser_layout(w, h, n_parts, scroll):
    margin = MARGIN
    header_h = HEADER_H
    new_w, new_h = 118.0, 36.0
    refresh_size = 34.0
    new_rect = (w - margin - new_w, h - 16.0 - new_h, new_w, new_h)
    refresh_rect = (
        new_rect[0] - 8.0 - refresh_size,
        new_rect[1] + (new_h - refresh_size) * 0.5,
        refresh_size,
        refresh_size,
    )
    header_bottom = h - header_h
    content_top = header_bottom - 12.0
    content_bottom = 34.0
    usable_h = max(24.0, content_top - content_bottom)
    inner_w = max(60.0, w - 2.0 * margin)
    max_cols = 3 if w >= 580.0 else (2 if w >= 345.0 else 1)
    cols = max_cols if n_parts > 0 else 1
    gap = 13.0
    card_w = (inner_w - gap * (cols - 1)) / cols
    # Avoid cards becoming too small on narrow panes.
    card_w = max(card_w, 120.0)
    thumb_size, card_h = _card_metrics(card_w)
    rows = int(math.ceil(n_parts / cols)) if n_parts > 0 else 0
    total_h = rows * card_h + max(0, rows - 1) * gap
    max_scroll = max(0.0, total_h - usable_h)
    scroll_c = _clamp(float(scroll or 0.0), 0.0, max_scroll)
    cards = []
    for index in range(n_parts):
        row = index // cols
        col = index % cols
        x = margin + col * (card_w + gap)
        y_top = content_top + scroll_c - row * (card_h + gap)
        cards.append((x, y_top - card_h, card_w, card_h))

    empty_button = None
    empty_center = None
    if n_parts == 0:
        empty_center_x = w * 0.5
        empty_center_y = content_bottom + usable_h * 0.5
        empty_center = (empty_center_x, empty_center_y)
        bw, bh = 172.0, 38.0
        empty_button = (empty_center_x - bw * 0.5, empty_center_y - 142.0, bw, bh)

    return {
        "w": w, "h": h, "margin": margin,
        "header_h": header_h, "header_bottom": header_bottom,
        "new_rect": new_rect, "refresh_rect": refresh_rect,
        "refresh_enabled": n_parts > 0,
        "cards": cards, "cols": cols, "rows": rows,
        "card_w": card_w, "card_h": card_h, "thumb_size": thumb_size,
        "gap": gap, "content_top": content_top, "content_bottom": content_bottom,
        "usable_h": usable_h, "total_h": total_h, "max_scroll": max_scroll,
        "scroll": scroll_c, "empty_button": empty_button, "empty_center": empty_center,
        "footer_y": 10.0,
    }


# ---------------------------------------------------------------------------
# Layout helpers: edit toolbar / empty state
# ---------------------------------------------------------------------------

def _edit_reserved_width(roles):
    """Width of the native tool shelf overlapping the left edge, if visible."""
    if not roles:
        return 0.0
    try:
        tools = _find_region(roles["browser"], "TOOLS")
        if tools is not None and tools.width > 2:
            return float(tools.width)
    except Exception:
        pass
    return 0.0


def _browser_bottom_overlay_height(roles):
    """Height of native regions docked at the bottom of the browser viewport.

    Sculpt and paint modes show Blender's brush asset shelf in a bottom-docked
    ASSET_SHELF region with an ASSET_SHELF_HEADER strip above it.  Those regions
    are siblings of WINDOW, not part of our overlay region, so the custom
    toolbar must be lifted above them explicitly.
    """
    if not roles:
        return 0.0
    total = 0.0
    try:
        regions = roles["browser"].regions
    except Exception:
        return 0.0
    for region in regions:
        try:
            if region.type not in {"ASSET_SHELF", "ASSET_SHELF_HEADER"}:
                continue
            if float(region.height) <= 2.0:
                continue
            if getattr(region, "alignment", "") != "BOTTOM":
                continue
            total += float(region.height)
        except Exception:
            continue
    return total


def _edit_layout(w, h, has_objects, part=None, scene=None, left_reserved=0.0,
                 bottom_reserved=0.0):
    margin = 12.0
    bar_h = 46.0
    bar_x = margin + left_reserved
    bar_y = 12.0 + max(0.0, float(bottom_reserved or 0.0))
    bar_w = max(100.0, w - 2.0 * margin - left_reserved)
    full = bar_w >= 400.0
    back_label = bar_w >= 280.0
    cy = bar_y + (bar_h - 32.0) * 0.5

    back_w = 62.0 if back_label else 34.0
    bool_w = 82.0 if full else 34.0
    gap = 4.0

    x = bar_x + 8.0
    back_rect = (x, cy, back_w, 32.0)
    x += back_w
    divider_x = x + 8.0
    title_x = divider_x + 1.0 + 8.0

    xr = bar_x + bar_w - 8.0
    bool_rect = (xr - bool_w, cy, bool_w, 32.0)
    title_w = max(24.0, bool_rect[0] - title_x - 6.0)

    # Placement-mode preview strip above the bottom bar.  Tiles shrink a bit
    # when there are many modes so every mode (and the trailing "+") remains
    # visible in a single compact row.
    try:
        modes = core.placement_modes(part) if part is not None else []
    except Exception:
        modes = []
    tile_count = max(1, len(modes) + 1)
    strip_gap = 6.0
    strip_pad = 6.0
    strip_y = bar_y + bar_h + 8.0
    available_w = max(40.0, bar_w - strip_pad * 2.0)
    tile_w = (available_w - strip_gap * max(0, tile_count - 1)) / float(tile_count)
    tile_w = _clamp(tile_w, 26.0, 72.0)
    thumb_size = max(14.0, min(60.0, tile_w - 10.0))
    tile_h = max(50.0, min(84.0, thumb_size + 24.0))
    strip_h = tile_h + 12.0
    tile_y = strip_y + 6.0
    content_bottom = strip_y + strip_h + 12.0

    mode_tiles = []
    cursor_x = bar_x + strip_pad
    for index, mode in enumerate(modes):
        mode_tiles.append({
            "id": str(mode.get("id", "")),
            "name": str(mode.get("name", "")),
            "index": index,
            "rect": (cursor_x, tile_y, tile_w, tile_h),
        })
        cursor_x += tile_w + strip_gap
    mode_add_rect = (cursor_x, tile_y, tile_w, tile_h)

    # The strip and bar live at the bottom so Blender's navigation gizmo can
    # stay visible in the top-right corner of the edit viewport.
    content_top = h - 12.0
    content_h = max(40.0, content_top - content_bottom)
    cx = left_reserved + (w - left_reserved) * 0.5
    cy_empty = content_bottom + content_h * 0.5

    quick_buttons = []
    if not has_objects:
        qb_w, qb_h, qg = 116.0, 36.0, 10.0
        total = qb_w * 3 + qg * 2
        qx = cx - total * 0.5
        qy = cy_empty - 118.0
        for i, kind in enumerate(("CUBE", "SPHERE", "CYLINDER")):
            quick_buttons.append((kind, (qx + i * (qb_w + qg), qy, qb_w, qb_h)))

    return {
        "w": w, "h": h, "bar": (bar_x, bar_y, bar_w, bar_h),
        "bar_y": bar_y, "bar_h": bar_h, "full": full, "back_label": back_label,
        "bottom_reserved": float(bottom_reserved or 0.0),
        "back": back_rect, "divider_x": divider_x, "title_x": title_x,
        "title_w": title_w, "boolean": bool_rect,
        "mode_strip": (bar_x, strip_y, bar_w, strip_h),
        "mode_tiles": mode_tiles, "mode_add": mode_add_rect,
        "mode_tile_w": tile_w, "mode_tile_h": tile_h,
        "mode_thumb_size": thumb_size,
        "content_top": content_top, "content_bottom": content_bottom,
        "center": (cx, cy_empty), "quick_buttons": quick_buttons,
        "has_objects": has_objects,
    }


# ---------------------------------------------------------------------------
# Menu definitions
# ---------------------------------------------------------------------------

def _has_selection_for_new_part():
    try:
        view_layer = bpy.context.view_layer
        if view_layer is None:
            return False
        for obj in view_layer.objects:
            if (obj.library is None and obj.select_get() and not obj.hide_get()
                    and not core.is_part_instance(obj)):
                return True
    except Exception:
        pass
    return False


def _active_object_supports(scene, mode):
    try:
        obj = bpy.context.view_layer.objects.active
    except Exception:
        obj = None
    if obj is None:
        return False
    part = core.get_active_part(scene)
    if part is not None and obj not in core.part_edit_objects(scene, part):
        return False
    if mode == "OBJECT":
        return True
    if mode == "EDIT":
        return obj.type in {
            "MESH", "CURVE", "SURFACE", "FONT", "ARMATURE", "LATTICE", "META", "CURVES",
        }
    if mode == "SCULPT":
        return obj.type == "MESH"
    if mode in {"VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT"}:
        return obj.type == "MESH"
    if mode == "POSE":
        return obj.type == "ARMATURE"
    return False


def _build_menu_items(kind, window, scene, roles, part=None, mode_id=None):
    """Return a list of row definitions for the requested menu."""
    items = []

    if kind == "new_part":
        for key in ("CUBE", "CYLINDER", "SPHERE", "TORUS", "PLANE"):
            items.append({
                "label": core.PRIMITIVE_LABELS[key], "icon": key.lower(),
                "action": ("new_part", key),
            })
        items.append({"separator": True})
        items.append({
            "label": "空零件", "icon": "empty", "action": ("new_part", "EMPTY"),
        })
        items.append({
            "label": "从所选物体", "icon": "selection",
            "action": ("new_part", "SELECTION"),
            "disabled": not _has_selection_for_new_part(),
        })
        return items

    if kind == "add_object":
        for key in core.PRIMITIVE_ORDER:
            items.append({
                "label": core.PRIMITIVE_LABELS[key], "icon": key.lower(),
                "action": ("add_object", key),
            })
        return items

    if kind == "add_boolean":
        for key in core.PRIMITIVE_ORDER:
            items.append({
                "label": core.PRIMITIVE_LABELS[key], "icon": key.lower(),
                "action": ("add_boolean", key),
            })
        return items

    if kind == "placement_mode":
        if part is None:
            return items
        modes = core.placement_modes(part)
        mode = core.get_placement_mode(part, str(mode_id or ""))
        if mode is None:
            return items
        active = core.active_placement_mode(part)
        is_active = active is not None and active.get("id") == mode.get("id")
        roots = []
        try:
            roots = core.placement_edit_roots(scene, part, include_bool=True)
        except Exception:
            pass
        items.append({
            "label": "旋转当前模式" if is_active else "旋转此模式",
            "icon": "refresh", "action": ("placement_rotate", mode["id"]),
            "disabled": not roots,
        })
        items.append({
            "label": "重命名此模式…", "icon": "pencil",
            "action": ("placement_rename", mode["id"]),
        })
        items.append({"separator": True})
        items.append({
            "label": "删除此模式", "icon": "trash",
            "action": ("placement_delete", mode["id"]),
            "disabled": len(modes) <= 1, "danger": True,
        })
        return items

    if kind == "mode":
        mode = _object_mode()
        try:
            active_obj = bpy.context.view_layer.objects.active
        except Exception:
            active_obj = None
        standard_mesh_modes = {
            "OBJECT", "EDIT", "SCULPT", "VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT",
        }
        for code, label, icon in MODE_MENU_ITEMS:
            enabled = code == "OBJECT" or _active_object_supports(scene, code)
            # With no active object (or in an empty part), still show the full
            # standard set disabled so the menu remains discoverable.  For an
            # actual object, only offer modes Blender supports for its type.
            show_disabled = active_obj is None and code in standard_mesh_modes
            if not (enabled or show_disabled or code == mode):
                continue
            items.append({
                "label": label, "icon": icon, "action": ("set_mode", code),
                "checked": mode == code,
                "disabled": not enabled,
            })
        return items

    if kind == "mirror_axis":
        if part is None:
            return items
        pid = core.part_id(part)
        for axis, axis_label in (("X", "沿 X 轴镜像"), ("Y", "沿 Y 轴镜像"), ("Z", "沿 Z 轴镜像")):
            items.append({
                "label": axis_label, "icon": "mirror",
                "action": ("mirror_part", (pid, axis)),
            })
        return items

    if kind == "context":
        pid = core.part_id(part) if part is not None else ""
        items.append({"label": "编辑零件", "icon": "pencil", "action": ("enter_edit", pid)})
        items.append({"label": "重命名…", "icon": "pencil", "action": ("rename", pid)})
        items.append({"label": "复制零件", "icon": "copy", "action": ("duplicate", pid)})
        items.append({"label": "生成镜像零件", "icon": "mirror", "submenu": "mirror_axis"})
        items.append({"label": "刷新预览", "icon": "refresh", "action": ("refresh_part", pid)})
        items.append({"separator": True})
        items.append({"label": "删除零件", "icon": "trash", "action": ("delete", pid),
                      "danger": True})
        return items

    return items


def _menu_width(kind):
    if kind in ("mode", "context", "placement_mode"):
        return 216.0
    return 206.0


def _menu_spec(kind, w, h, window, scene, roles, part=None, click=None, n_parts=0, mode_id=None):
    """Compute geometry + rows for an open menu."""
    items = _build_menu_items(kind, window, scene, roles, part=part, mode_id=mode_id)
    margin = 8.0
    row_h = 34.0
    sep_h = 9.0
    pad = 6.0
    body_h = 0.0
    for item in items:
        body_h += sep_h if item.get("separator") else row_h
    menu_w = _menu_width(kind)
    menu_h = body_h + pad * 2.0

    # Anchor.
    if kind == "new_part":
        bl = browser_layout(w, h, max(n_parts, 1), runtime.scroll)
        anchor = bl["new_rect"]
        x = anchor[0] + anchor[2] - menu_w
        y_top = anchor[1] - 6.0
    elif kind == "add_boolean":
        has_objects = bool(part and core.part_edit_objects(scene, part))
        el = _edit_layout(
            w, h, has_objects, part=part, scene=scene,
            left_reserved=_edit_reserved_width(roles),
            bottom_reserved=_browser_bottom_overlay_height(roles),
        )
        btn = el["boolean"]
        x = btn[0]
        # The edit toolbar is at the bottom, so its menus open upwards.
        y_top = btn[1] + btn[3] + 8.0 + menu_h
    elif kind == "placement_mode":
        cx, cy = click or (w * 0.5, h * 0.5)
        x = cx
        # Mode previews sit just above the bottom bar; open their context menu
        # upward so it does not cover the toolbar.
        y_top = cy + menu_h - 4.0
    elif kind == "context":
        cx, cy = click or (w * 0.5, h * 0.5)
        x = cx
        y_top = cy - 4.0
    else:
        x = w - menu_w - margin
        y_top = h - menu_h - margin

    x = _clamp(x, margin, max(margin, w - margin - menu_w))
    if y_top - menu_h < margin:
        y_top = menu_h + margin
    y_top = _clamp(y_top, menu_h + margin, max(menu_h + margin, h - margin))
    y_bottom = y_top - menu_h
    menu_rect = (x, y_bottom, menu_w, menu_h)

    rows = []
    cursor_top = y_top - pad
    for index, item in enumerate(items):
        if item.get("separator"):
            row_rect = (x + 8.0, cursor_top - sep_h, menu_w - 16.0, sep_h)
            rows.append({"separator": True, "rect": row_rect})
            cursor_top -= sep_h
        else:
            row_rect = (x + 4.0, cursor_top - row_h, menu_w - 8.0, row_h)
            row = dict(item)
            row["rect"] = row_rect
            row["index"] = index
            rows.append(row)
            cursor_top -= row_h

    return {
        "kind": kind, "items": items, "rows": rows, "rect": menu_rect,
        "width": menu_w, "height": menu_h,
    }


def _submenu_spec(kind, parent_spec, row_index, w, h, window, scene, roles, part=None):
    """Compute a fly-out submenu geometry aligned with its parent row."""
    if parent_spec is None:
        return None
    items = _build_menu_items(kind, window, scene, roles, part=part)
    if not items:
        return None
    margin = 8.0
    row_h = 34.0
    sep_h = 9.0
    pad = 6.0
    body_h = 0.0
    for item in items:
        body_h += sep_h if item.get("separator") else row_h
    menu_w = _menu_width(kind)
    menu_h = body_h + pad * 2.0

    px, py, pw, ph = parent_spec["rect"]
    parent_row = None
    for row in parent_spec["rows"]:
        if not row.get("separator") and row.get("index") == row_index:
            parent_row = row
            break
    if parent_row is not None:
        row_rect = parent_row["rect"]
        row_center = row_rect[1] + row_rect[3] * 0.5
        y_top = row_center + pad + row_h * 0.5
    else:
        y_top = py + ph
    if y_top - menu_h < margin:
        y_top = menu_h + margin
    y_top = min(y_top, max(menu_h + margin, h - margin))

    # Flush against the parent so the mouse can slide straight into the flyout.
    x_right = px + pw
    x_left = px - menu_w
    if x_right + menu_w <= w - margin:
        x = x_right
    elif x_left >= margin:
        x = x_left
    elif (w - margin) - (px + pw) >= px - margin:
        x = x_right
    else:
        x = x_left
    x = _clamp(x, margin, max(margin, w - margin - menu_w))
    y_bottom = y_top - menu_h
    menu_rect = (x, y_bottom, menu_w, menu_h)

    rows = []
    cursor_top = y_top - pad
    for index, item in enumerate(items):
        if item.get("separator"):
            row_rect = (x + 8.0, cursor_top - sep_h, menu_w - 16.0, sep_h)
            rows.append({"separator": True, "rect": row_rect})
            cursor_top -= sep_h
        else:
            row_rect = (x + 4.0, cursor_top - row_h, menu_w - 8.0, row_h)
            row = dict(item)
            row["rect"] = row_rect
            row["index"] = index
            rows.append(row)
            cursor_top -= row_h

    return {
        "kind": kind, "items": items, "rows": rows, "rect": menu_rect,
        "width": menu_w, "height": menu_h,
    }


# ---------------------------------------------------------------------------
# Hit testing
# ---------------------------------------------------------------------------

def _menu_row_at(spec, lx, ly):
    for row in spec["rows"]:
        if row.get("separator"):
            continue
        if _rect_contains(row["rect"], lx, ly):
            return row
    return None


def hit_test(lx, ly, window, scene, roles, mode, part):
    """Return (kind, value) for what is under the cursor in the right pane."""
    w = _window_region_size(roles)
    if w is None:
        return None
    rw, rh = w

    if runtime.menu is not None:
        kind = runtime.menu.get("kind")
        menu_part = None
        if kind in ("context", "placement_mode"):
            menu_part = core.get_part(scene, runtime.menu.get("part_id", ""))
        elif part is not None:
            menu_part = part
        n_parts = len(core.list_parts(scene))
        spec = _menu_spec(
            kind, rw, rh, window, scene, roles, part=menu_part,
            click=runtime.menu.get("click"), n_parts=n_parts,
            mode_id=runtime.menu.get("mode_id"),
        )
        submenu = runtime.menu.get("submenu")
        if submenu:
            sub_spec = _submenu_spec(
                submenu.get("kind"), spec, submenu.get("row", -1),
                rw, rh, window, scene, roles, part=menu_part,
            )
            if sub_spec is not None and _rect_contains(sub_spec["rect"], lx, ly):
                row = _menu_row_at(sub_spec, lx, ly)
                if row is None:
                    return ("submenu_bg", None)
                if row.get("disabled"):
                    return ("menu_item_disabled", row)
                return ("submenu_item", row)
        if _rect_contains(spec["rect"], lx, ly):
            row = _menu_row_at(spec, lx, ly)
            if row is None:
                return ("menu_bg", None)
            if row.get("disabled"):
                return ("menu_item_disabled", row)
            return ("menu_item", row)
        return ("menu_outside", None)

    if mode == core.MODE_BROWSE:
        parts = core.list_parts(scene)
        bl = browser_layout(rw, rh, len(parts), runtime.scroll)
        if _rect_contains(bl["new_rect"], lx, ly):
            return ("new_part", None)
        refresh_enabled = bl["refresh_enabled"]
        if refresh_enabled and _rect_contains(bl["refresh_rect"], lx, ly):
            return ("refresh_all", None)
        for index, rect in enumerate(bl["cards"]):
            if index < len(parts) and _rect_contains(rect, lx, ly):
                return ("card", parts[index])
        if bl["empty_button"] is not None and _rect_contains(bl["empty_button"], lx, ly):
            return ("new_part", None)
        return ("browser_bg", None)

    if mode == core.MODE_EDIT:
        has_objects = bool(part and core.part_edit_objects(scene, part))
        el = _edit_layout(
            rw, rh, has_objects, part=part, scene=scene,
            left_reserved=_edit_reserved_width(roles),
            bottom_reserved=_browser_bottom_overlay_height(roles),
        )
        for name, key in (
            ("back", "toolbar_back"), ("boolean", "toolbar_boolean"),
        ):
            if _rect_contains(el[name], lx, ly):
                return (key, None)
        for tile in el["mode_tiles"]:
            if _rect_contains(tile["rect"], lx, ly):
                return ("placement_tile", tile["id"])
        if _rect_contains(el["mode_add"], lx, ly):
            return ("placement_add", None)
        if _rect_contains(el["mode_strip"], lx, ly):
            return ("mode_strip_bg", None)
        if not has_objects:
            for kind, rect in el["quick_buttons"]:
                if _rect_contains(rect, lx, ly):
                    return ("quick_add", kind)
            if _rect_contains(el["bar"], lx, ly):
                return ("toolbar_bg", None)
            return ("empty_bg", None)
    return None


def _window_region_size(roles):
    try:
        region = _find_region(roles["browser"], "WINDOW")
        return float(region.width), float(region.height)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Hover tracking
# ---------------------------------------------------------------------------

def _control_from_target(target):
    if target is None:
        return None, None
    kind, value = target
    if kind == "card":
        return "card", value
    if kind == "new_part":
        return "new", None
    if kind == "refresh_all":
        return "refresh", None
    if kind == "toolbar_back":
        return "back", None
    if kind == "toolbar_boolean":
        return "boolean", None
    if kind == "placement_tile":
        return "placement_tile:" + str(value), None
    if kind == "placement_add":
        return "placement_add", None
    if kind == "quick_add":
        return "quick_" + value, None
    if kind == "menu_item":
        return "menu_item", None
    return kind, None


def _hover_update(window, lx, ly):
    """Recompute hover state from a region-local cursor position (or None)."""
    scene = _get_scene(window)
    if scene is None:
        return
    roles = _roles_for_window(window)
    new_hover_id = None
    new_control = None
    new_menu_item = -1
    new_submenu_item = -1
    new_tooltip = None
    if roles is not None and lx is not None:
        mode = core.get_mode(scene)
        part = core.get_active_part(scene)
        target = hit_test(lx, ly, window, scene, roles, mode, part)
        if runtime.menu is not None:
            kind = runtime.menu.get("kind")
            tkind, row = target if target is not None else (None, None)
            if tkind in {"menu_item", "menu_item_disabled", "submenu_item"}:
                new_menu_item = row.get("index", -1)
                if tkind == "menu_item" and row.get("submenu"):
                    # Hovering a parent with a submenu opens the fly-out.  The
                    # parent row stays highlighted while its child is active.
                    runtime.menu["submenu"] = {
                        "kind": row.get("submenu"),
                        "row": new_menu_item,
                    }
                elif tkind == "submenu_item":
                    new_menu_item = runtime.menu.get("submenu", {}).get("row", -1)
                    new_submenu_item = row.get("index", -1)
                else:
                    runtime.menu.pop("submenu", None)
            elif tkind == "submenu_bg":
                new_menu_item = runtime.menu.get("submenu", {}).get("row", -1)
            else:
                runtime.menu.pop("submenu", None)
                new_menu_item = -1
            # Keep highlight for the context-menu part; other menus clear it.
            if kind == "context":
                new_hover_id = runtime.hover_id
            else:
                new_hover_id = None
            new_control = "menu_item" if new_menu_item >= 0 else None
            if new_submenu_item >= 0:
                new_control = "menu_item"
        else:
            new_control, card_part = _control_from_target(target)
            if new_control == "card" and card_part is not None:
                new_hover_id = core.part_id(card_part)
            else:
                new_hover_id = None
            # Tooltips for compact toolbar buttons.
            if mode == core.MODE_EDIT and new_control in ("back", "boolean"):
                wsize = _window_region_size(roles)
                if wsize is not None:
                    has_objects = bool(part and core.part_edit_objects(scene, part))
                    el = _edit_layout(
                        wsize[0], wsize[1], has_objects, part=part, scene=scene,
                        left_reserved=_edit_reserved_width(roles),
                        bottom_reserved=_browser_bottom_overlay_height(roles),
                    )
                    need_tip = (
                        (new_control == "back" and not el["back_label"])
                        or (new_control == "boolean" and not el["full"])
                    )
                    if need_tip:
                        new_tooltip = {
                            "back": "返回零件库",
                            "boolean": "添加布尔物体",
                        }.get(new_control)
            if new_control in ("browser_bg", "toolbar_bg", "empty_bg", "menu_bg", "submenu_bg", "mode_strip_bg"):
                new_control = None
    changed = (
        new_hover_id != runtime.hover_id
        or new_control != runtime.hover_control
        or new_menu_item != runtime.hover_menu_item
        or new_submenu_item != runtime.hover_submenu_item
        or new_tooltip != runtime.tooltip
    )
    old_hover = runtime.hover_id
    runtime.hover_id = new_hover_id
    runtime.hover_control = new_control
    runtime.hover_menu_item = new_menu_item
    runtime.hover_submenu_item = new_submenu_item
    runtime.tooltip = new_tooltip
    if old_hover != new_hover_id:
        _invalidate_highlight()
    if changed:
        tag_redraw()
    return changed


# ---------------------------------------------------------------------------
# Draw callbacks
# ---------------------------------------------------------------------------

def _draw_toast(runtime, w, h, scene, y=34.0):
    if not runtime.toast_text:
        return
    if time.monotonic() > runtime.toast_until:
        runtime.toast_text = None
        return
    color = COL_DANGER if runtime.toast_warn else COL_ACCENT
    text = gfx.fit_text(runtime.toast_text, max(80.0, w - 60.0), 12.5)
    tw = gfx.text_size(text, 12.5)[0]
    box_w = min(w - 28.0, tw + 32.0)
    box_h = 32.0
    x = (w - box_w) * 0.5
    y = float(y)
    gfx.draw_rect(x, y, box_w, box_h, COL_TOAST_BG, radius=9.0, segments=6)
    gfx.draw_rect(x, y, 3.0, box_h, color, radius=1.5)
    gfx.draw_text(w * 0.5 + 2.0, y + box_h * 0.5, text, 12.5, COL_TEXT, align="CENTER", valign="CENTER")


def _draw_placeholder_icon(part, tx, ty, ts):
    has_objects = bool(part and core.part_objects(part))
    if not has_objects:
        gfx.draw_icon("empty", tx + ts * 0.5, ty + ts * 0.5, ts * 0.52, COL_TEXT_FAINT, 1.6)
        return
    pid = core.part_id(part)
    pending = thumbnails.is_pending(pid) or thumbnails.is_working(pid)
    error = thumbnails.get_error(pid)
    gfx.draw_icon("cube", tx + ts * 0.5, ty + ts * 0.5 + 8.0, ts * 0.52, COL_TEXT_FAINT, 1.6)
    if error:
        gfx.draw_text(tx + ts * 0.5, ty + 13.0, "预览不可用", 10.5, COL_TEXT_FAINT,
                      align="CENTER", valign="CENTER", max_width=ts - 16.0)
    elif pending:
        gfx.draw_text(tx + ts * 0.5, ty + 13.0, "正在生成预览…", 10.5, COL_TEXT_FAINT,
                      align="CENTER", valign="CENTER", max_width=ts - 16.0)


def _draw_card(part, rect, bl, scene, is_hover):
    x, y, w, h = rect
    thumb_size = bl["thumb_size"]
    radius = 12.0
    if is_hover:
        gfx.draw_rect(x - 2.0, y - 2.0, w + 4.0, h + 4.0, COL_ACCENT_GLOW, radius=radius + 2.0)
        gfx.draw_rect(x, y, w, h, COL_ACCENT, radius=radius)
        gfx.draw_rect(x + 2.0, y + 2.0, w - 4.0, h - 4.0, COL_CARD_HOVER, radius=radius - 2.0)
    else:
        gfx.draw_border(x, y, w, h, COL_CARD, COL_BORDER, radius=radius, thickness=1.0)

    tx = x + 8.0
    ty = y + h - 8.0 - thumb_size
    gfx.draw_rect(tx, ty, thumb_size, thumb_size, COL_THUMB_BG, radius=9.0, segments=6)
    texture = _ensure_texture(part)
    if texture is not None:
        inset = 2.0
        gfx.draw_image(texture, tx + inset, ty + inset, thumb_size - inset * 2, thumb_size - inset * 2)
    else:
        _draw_placeholder_icon(part, tx, ty, thumb_size)

    name_top = ty - 7.0
    gfx.draw_text(x + 10.0, name_top, part.name, 14.5, COL_TEXT, valign="TOP", max_width=w - 20.0)

    count, mods = core.part_stats(part)
    if count == 0:
        meta = "空零件"
    else:
        meta = f"{count} 个物体"
        if mods:
            meta += f" · {mods} 个修改器"
    gfx.draw_text(x + 10.0, name_top - 19.0, meta, 10.8, COL_TEXT_DIM, valign="TOP", max_width=w - 20.0)


def _draw_button_primary(rect, label, icon="plus", hovered=False, enabled=True, size=36.0):
    x, y, w, h = rect
    if enabled:
        fill = COL_ACCENT_HOVER if hovered else COL_ACCENT
        text_color = COL_ACCENT_TEXT
    else:
        fill = (0.15, 0.16, 0.18, 1.0)
        text_color = COL_TEXT_FAINT
    gfx.draw_rect(x, y, w, h, fill, radius=9.0, segments=6)
    if icon:
        gfx.draw_icon(icon, x + 18.0, y + h * 0.5, 15.0, text_color, 1.7)
        gfx.draw_text(x + 31.0, y + h * 0.5, label, 13.0, text_color, valign="CENTER",
                      max_width=w - 39.0)
    else:
        gfx.draw_text(x + w * 0.5, y + h * 0.5, label, 13.0, text_color, align="CENTER",
                      valign="CENTER", max_width=w - 14.0)


def _draw_header(scene, parts, bl, runtime, w, h):
    margin = bl["margin"]
    header_h = bl["header_h"]
    header_bottom = bl["header_bottom"]
    gfx.draw_rect(0.0, header_bottom, w, header_h, COL_HEADER)
    gfx.draw_rect(0.0, header_bottom - 1.0, w, 1.0, COL_BORDER)

    title_x = margin
    title_top = h - 16.0
    gfx.draw_text(title_x, title_top, "零件库", 23.0, COL_TEXT, valign="TOP")
    tw = gfx.text_size("零件库", 23.0)[0]
    count = len(parts)
    count_text = f"{count} 个零件" if count else "还没有零件"
    gfx.draw_text(title_x + tw + 11.0, title_top - 10.0, count_text, 11.5, COL_TEXT_DIM, valign="TOP")

    refresh_rect = bl["refresh_rect"]
    desc_max = max(50.0, refresh_rect[0] - margin - 10.0)
    gfx.draw_text(margin, h - 47.0, "悬停高亮 · 左键编辑 · 拖入主体 · 右键更多", 11.2, COL_TEXT_DIM,
                  valign="TOP", max_width=desc_max)

    # Refresh all button.
    refresh_hover = runtime.hover_control == "refresh"
    if bl["refresh_enabled"]:
        if refresh_hover:
            gfx.draw_rect(*refresh_rect, COL_BTN_HOVER, radius=9.0, segments=6)
        gfx.draw_icon("refresh", refresh_rect[0] + refresh_rect[2] * 0.5,
                      refresh_rect[1] + refresh_rect[3] * 0.5, 17.0,
                      COL_ACCENT if refresh_hover else COL_TEXT_DIM, 1.5)
    else:
        gfx.draw_icon("refresh", refresh_rect[0] + refresh_rect[2] * 0.5,
                      refresh_rect[1] + refresh_rect[3] * 0.5, 17.0, COL_TEXT_FAINT, 1.5)

    # New part button.
    _draw_button_primary(bl["new_rect"], "新建零件", icon="plus",
                         hovered=runtime.hover_control == "new", enabled=True)


def _draw_empty_browser(bl, runtime):
    cx, cy = bl["empty_center"]
    gfx.draw_circle(cx, cy + 50.0, 54.0, (1.0, 1.0, 1.0, 0.025), segments=48, fill=True)
    gfx.draw_border(cx - 38.0, cy + 12.0, 76.0, 76.0, (0.075, 0.082, 0.095, 1.0),
                    COL_BORDER, radius=18.0)
    gfx.draw_icon("cube", cx, cy + 50.0, 44.0, COL_TEXT_FAINT, 1.6)
    gfx.draw_text(cx, cy - 36.0, "还没有零件", 20.0, COL_TEXT, align="CENTER", valign="TOP")
    gfx.draw_text(cx, cy - 68.0, "新建一个零件，让它成为装配体的一部分", 12.0, COL_TEXT_DIM,
                  align="CENTER", valign="TOP", max_width=max(80.0, bl["w"] - 60.0))
    _draw_button_primary(bl["empty_button"], "新建第一个零件", icon="plus",
                         hovered=runtime.hover_control == "new", enabled=True)


def _draw_browser(ctx, window, scene, roles, runtime, w, h):
    parts = core.list_parts(scene)
    bl = browser_layout(w, h, len(parts), runtime.scroll)
    runtime.scroll = bl["scroll"]

    gfx.draw_rect(0.0, 0.0, w, h, COL_BG)

    for index, part in enumerate(parts):
        if index >= len(bl["cards"]):
            break
        rect = bl["cards"][index]
        is_hover = (runtime.hover_id == core.part_id(part) and runtime.hover_control == "card")
        _draw_card(part, rect, bl, scene, is_hover)

    # Mask card rows that continue below the scrollable content area so the
    # footer stays crisp (cards can be much taller than the remaining space).
    if parts:
        gfx.draw_rect(0.0, 0.0, w, bl["content_bottom"], COL_BG)
        gfx.draw_rect(bl["margin"], bl["content_bottom"], w - 2.0 * bl["margin"], 1.0,
                      (1.0, 1.0, 1.0, 0.045))

    # Scrollbar.
    if bl["max_scroll"] > 0.0 and bl["total_h"] > 0.0:
        track_x = w - 7.0
        thumb_h = max(30.0, bl["usable_h"] * (bl["usable_h"] / bl["total_h"]))
        ratio = bl["scroll"] / bl["max_scroll"] if bl["max_scroll"] > 0 else 0.0
        thumb_top = bl["content_top"] - ratio * (bl["usable_h"] - thumb_h)
        gfx.draw_rect(track_x, bl["content_bottom"], 3.0, bl["usable_h"],
                      (1.0, 1.0, 1.0, 0.06), radius=1.5)
        gfx.draw_rect(track_x, thumb_top - thumb_h, 3.0, thumb_h,
                      (0.55, 0.58, 0.63, 0.75), radius=1.5)

    if parts:
        gfx.draw_text(w * 0.5, bl["footer_y"], "左键编辑 · 拖入主体 · 右键更多", 11.0, COL_TEXT_FAINT,
                      align="CENTER", valign="BOTTOM")

    _draw_header(scene, parts, bl, runtime, w, h)

    if not parts:
        _draw_empty_browser(bl, runtime)

    _draw_toast(runtime, w, h, scene)

    # Open menus (drawn last, with a dim layer for browser menus).
    if runtime.menu is not None:
        kind = runtime.menu.get("kind")
        part = None
        if kind == "context":
            part = core.get_part(scene, runtime.menu.get("part_id", ""))
        if kind == "new_part":
            gfx.draw_rect(0.0, 0.0, w, h, (0.0, 0.0, 0.0, 0.26))
        _draw_open_menu(window, scene, roles, runtime, part, w, h, len(parts))


def _draw_toolbar_button(rect, label, icon, hovered, full, primary=False, tooltip_icon_size=17.0):
    x, y, w, h = rect
    if primary:
        fill = COL_ACCENT_HOVER if hovered else COL_ACCENT
        fg = COL_ACCENT_TEXT
        gfx.draw_rect(x, y, w, h, fill, radius=9.0, segments=6)
    else:
        if hovered:
            gfx.draw_rect(x, y, w, h, COL_BTN_HOVER, radius=9.0, segments=6)
        fg = COL_ACCENT if hovered else COL_TEXT
    if full and label:
        icon_x = x + 8.0 + 7.0
        gfx.draw_icon(icon, icon_x, y + h * 0.5, tooltip_icon_size, fg, 1.6)
        gfx.draw_text(x + 25.0, y + h * 0.5, label, 12.5, fg, valign="CENTER",
                      max_width=w - 30.0)
    else:
        gfx.draw_icon(icon, x + w * 0.5, y + h * 0.5, tooltip_icon_size, fg, 1.6)


def _draw_tooltip(runtime, el, w, h):
    if not runtime.tooltip:
        return
    text = runtime.tooltip
    tw = gfx.text_size(text, 11.5)[0]
    box_w = tw + 20.0
    box_h = 25.0
    key = runtime.hover_control
    btn = el.get(key)
    if btn is None:
        return
    x = _clamp(btn[0] + btn[2] * 0.5 - box_w * 0.5, 8.0, max(8.0, w - 8.0 - box_w))
    y = el["mode_strip"][1] + el["mode_strip"][3] + 8.0
    gfx.draw_rect(x, y, box_w, box_h, (0.055, 0.06, 0.072, 0.98), radius=7.0, segments=6)
    gfx.draw_text(x + box_w * 0.5, y + box_h * 0.5, text, 11.5, COL_TEXT,
                  align="CENTER", valign="CENTER")


def _draw_mode_control(rect, hovered, mode):
    x, y, w, h = rect
    fill = COL_BTN_HOVER if hovered else COL_BTN
    gfx.draw_rect(x, y, w, h, fill, radius=8.0, segments=6)
    gfx.draw_border(x, y, w, h, fill, (1.0, 1.0, 1.0, 0.08), radius=8.0, thickness=1.0)
    fg = COL_TEXT
    icon = {code: icon_name for code, _label, icon_name in MODE_MENU_ITEMS}.get(
        mode, "object_mode",
    )
    label = object_mode_label(mode)
    gfx.draw_icon(icon, x + 16.0, y + h * 0.5, 16.0, fg, 1.5)
    gfx.draw_text(x + 29.0, y + h * 0.5, label, 12.2, fg, valign="CENTER",
                  max_width=max(20.0, w - 29.0 - 21.0))
    gfx.draw_icon("arrow_down", x + w - 13.0, y + h * 0.5, 12.0, COL_TEXT_DIM, 1.5)


def _draw_placement_control(rect, hovered, part):
    x, y, w, h = rect
    fill = COL_BTN_HOVER if hovered else COL_BTN
    gfx.draw_rect(x, y, w, h, fill, radius=8.0, segments=6)
    gfx.draw_border(x, y, w, h, fill, (1.0, 1.0, 1.0, 0.08), radius=8.0, thickness=1.0)
    active = core.active_placement_mode(part) if part is not None else None
    name = active["name"] if active is not None else "无"
    label = gfx.fit_text(f"摆放：{name}", max(20.0, w - 29.0 - 21.0), 11.4)
    gfx.draw_icon("cube", x + 15.0, y + h * 0.5, 14.0, COL_TEXT, 1.4)
    gfx.draw_text(x + 27.0, y + h * 0.5, label, 11.4, COL_TEXT, valign="CENTER",
                  max_width=max(20.0, w - 27.0 - 20.0))
    gfx.draw_icon("arrow_down", x + w - 12.0, y + h * 0.5, 11.0, COL_TEXT_DIM, 1.4)


def _draw_mode_tile(part, tile, el, runtime, active_id):
    x, y, tw, th = tile["rect"]
    tile_id = tile["id"]
    index = int(tile.get("index", 0))
    hovered = runtime.hover_control == ("placement_tile:" + tile_id)
    active = tile_id == active_id
    drag = runtime.placement_drag
    dragging = bool(drag and drag.get("part_id") == core.part_id(part)
                    and drag.get("mode_id") == tile_id)
    fill = COL_CARD_HOVER if hovered else COL_CARD
    if dragging:
        fill = COL_BTN_HOVER
    gfx.draw_rect(x + 1.0, y - 2.0, tw, th, (0.0, 0.0, 0.0, 0.26), radius=8.0, segments=6)
    gfx.draw_border(
        x, y, tw, th, fill, COL_ACCENT if active else COL_BORDER,
        radius=8.0, thickness=2.0 if active else 1.0,
    )
    thumb = float(el.get("mode_thumb_size", 60.0))
    image_x = x + (tw - thumb) * 0.5
    image_y = y + th - 5.0 - thumb
    gfx.draw_rect(image_x, image_y, thumb, thumb, COL_THUMB_BG, radius=5.0, segments=5)
    mode = core.get_placement_mode(part, tile_id) if part is not None else None
    texture = _ensure_mode_texture(part, mode) if mode is not None else None
    if texture is not None:
        gfx.draw_image(texture, image_x + 1.5, image_y + 1.5, thumb - 3.0, thumb - 3.0)
    else:
        gfx.draw_icon(
            "cube", image_x + thumb * 0.5, image_y + thumb * 0.5,
            max(10.0, thumb * 0.5), COL_TEXT_FAINT, 1.35,
        )
        if thumb >= 30.0 and mode is not None and thumbnails.is_mode_pending(part, mode):
            gfx.draw_text(
                image_x + thumb * 0.5, image_y + 7.0, "生成中", 7.5, COL_TEXT_FAINT,
                align="CENTER", valign="CENTER", max_width=thumb - 6.0,
            )
    radius = 8.0 if thumb >= 26.0 else 6.5
    badge_x = image_x + radius + 2.0
    badge_y = image_y + thumb - radius - 2.0
    gfx.draw_circle(badge_x, badge_y, radius, (0.050, 0.056, 0.068, 0.92),
                    segments=18, fill=True)
    gfx.draw_text(
        badge_x, badge_y, str(index + 1), 8.4 if radius >= 8.0 else 7.2,
        COL_TEXT, align="CENTER", valign="CENTER",
    )
    if index == 0:
        if tw >= 54.0:
            badge_text = "默认"
            bw = gfx.text_size(badge_text, 7.8)[0] + 8.0
            bx = image_x + thumb - bw - 2.0
            by = image_y + thumb - 15.0
            gfx.draw_rect(bx, by, bw, 13.0, COL_ACCENT, radius=4.0, segments=5)
            gfx.draw_text(bx + bw * 0.5, by + 6.5, badge_text, 7.8, COL_ACCENT_TEXT,
                          align="CENTER", valign="CENTER")
        else:
            gfx.draw_circle(image_x + thumb - 6.0, image_y + thumb - 6.0, 2.6,
                            COL_ACCENT, segments=10, fill=True)
    show_name = tw >= 44.0
    if show_name:
        label = gfx.fit_text(str(tile.get("name", "")), tw - 8.0, 9.2)
        gfx.draw_text(
            x + tw * 0.5, y + 9.5, label, 9.2,
            COL_ACCENT if active else COL_TEXT_DIM,
            align="CENTER", valign="CENTER", max_width=tw - 6.0,
        )


def _draw_mode_add_tile(el, runtime):
    x, y, tw, th = el["mode_add"]
    hovered = runtime.hover_control == "placement_add"
    gfx.draw_rect(x + 1.0, y - 2.0, tw, th, (0.0, 0.0, 0.0, 0.22), radius=8.0, segments=6)
    gfx.draw_border(
        x, y, tw, th, COL_BTN_HOVER if hovered else COL_BTN,
        COL_ACCENT if hovered else COL_BORDER, radius=8.0, thickness=1.2,
    )
    icon_y = y + th - 5.0 - float(el.get("mode_thumb_size", 60.0)) * 0.5
    gfx.draw_icon("plus", x + tw * 0.5, icon_y, 22.0,
                  COL_ACCENT if hovered else COL_TEXT_DIM, 1.7)
    if tw >= 44.0:
        gfx.draw_text(
            x + tw * 0.5, y + 9.5, "添加", 9.2,
            COL_ACCENT if hovered else COL_TEXT_DIM,
            align="CENTER", valign="CENTER", max_width=tw - 6.0,
        )


def _draw_placement_strip(part, el, runtime):
    sx, sy, sw, sh = el["mode_strip"]
    gfx.draw_rect(sx + 2.0, sy - 3.0, sw, sh, (0.0, 0.0, 0.0, 0.24),
                  radius=13.0, segments=6)
    gfx.draw_border(sx, sy, sw, sh, COL_TOOLBAR, COL_TOOLBAR_BORDER,
                    radius=12.0, thickness=1.0)
    active = core.active_placement_mode(part) if part is not None else None
    active_id = active.get("id", "") if active is not None else ""
    for tile in el["mode_tiles"]:
        _draw_mode_tile(part, tile, el, runtime, active_id)
    _draw_mode_add_tile(el, runtime)
    drag = runtime.placement_drag
    if drag and part is not None and drag.get("part_id") == core.part_id(part):
        tiles = el["mode_tiles"]
        try:
            target = int(drag.get("target_index", 0))
            start = int(drag.get("start_index", 0))
        except Exception:
            target = start = 0
        if tiles and target != start:
            target = max(0, min(target, len(tiles) - 1))
            target_rect = tiles[target]["rect"]
            if target < start:
                gx = target_rect[0] - 3.5
            else:
                gx = target_rect[0] + target_rect[2] + 3.5
            ty = target_rect[1] - 1.0
            th = target_rect[3] + 2.0
            gfx.draw_rect(gx, ty, 3.0, th, COL_ACCENT, radius=1.5)


def _draw_edit(ctx, window, scene, roles, runtime, w, h, part):
    has_objects = bool(part and core.part_edit_objects(scene, part))
    el = _edit_layout(
        w, h, has_objects, part=part, scene=scene,
        left_reserved=_edit_reserved_width(roles),
        bottom_reserved=_browser_bottom_overlay_height(roles),
    )
    count, mods = core.part_stats(part) if part is not None else (0, 0)
    mode = _object_mode(ctx)
    title = part.name if part is not None else "未选择零件"
    meta = f"{count} 个物体" if count else "空零件"
    meta_max = max(20.0, el["title_w"] - 12.0)
    if gfx.text_size(meta, 10.3)[0] > meta_max:
        meta = str(count) if count else "空零件"

    if not has_objects:
        gfx.draw_rect(0.0, 0.0, w, h, COL_BG)

    bar = el["bar"]
    bx, by, bw, bh = bar
    gfx.draw_rect(bx + 2.0, by + 4.0, bw, bh, (0.0, 0.0, 0.0, 0.24), radius=13.0, segments=6)
    gfx.draw_border(bx, by, bw, bh, COL_TOOLBAR, COL_TOOLBAR_BORDER, radius=12.0, thickness=1.0)

    # Back button.
    _draw_toolbar_button(el["back"], "返回", "arrow_left",
                         runtime.hover_control == "back", el["back_label"], tooltip_icon_size=16.0)
    gfx.draw_rect(el["divider_x"], el["bar_y"] + 9.0, 1.0, el["bar_h"] - 18.0,
                  (1.0, 1.0, 1.0, 0.10))

    # Accent dot + title block.
    title_x = el["title_x"]
    title_top = el["bar_y"] + el["bar_h"] - 8.0
    gfx.draw_circle(title_x + 4.0, title_top - 10.5, 3.0, COL_ACCENT, segments=16, fill=True)
    gfx.draw_text(title_x + 12.0, title_top, title, 14.0, COL_TEXT, valign="TOP",
                  max_width=max(20.0, el["title_w"] - 12.0))
    gfx.draw_text(title_x + 12.0, title_top - 18.0, meta, 10.3, COL_TEXT_DIM, valign="TOP",
                  max_width=max(20.0, el["title_w"] - 12.0))

    # Right side: the remaining Boolean-helper entry.  Adding objects and
    # switching Blender modes now happen in the visible native header.
    _draw_toolbar_button(el["boolean"], "布尔物体" if el["full"] else "", "plus",
                         runtime.hover_control == "boolean", el["full"], tooltip_icon_size=16.0)
    _draw_placement_strip(part, el, runtime)

    if not has_objects:
        cx, cy = el["center"]
        gfx.draw_circle(cx, cy + 42.0, 52.0, (1.0, 1.0, 1.0, 0.025), segments=48, fill=True)
        gfx.draw_border(cx - 36.0, cy + 6.0, 72.0, 72.0, (0.075, 0.082, 0.095, 1.0),
                        COL_BORDER, radius=17.0)
        gfx.draw_icon("plus", cx, cy + 42.0, 34.0, COL_TEXT_FAINT, 1.7)
        gfx.draw_text(cx, cy - 36.0, "空零件", 20.0, COL_TEXT, align="CENTER", valign="TOP")
        gfx.draw_text(cx, cy - 66.0, "添加第一个物体开始建模", 12.0, COL_TEXT_DIM,
                      align="CENTER", valign="TOP", max_width=max(60.0, w - 60.0))
        for kind, rect in el["quick_buttons"]:
            hovered = runtime.hover_control == ("quick_" + kind)
            gfx.draw_border(rect[0], rect[1], rect[2], rect[3],
                            COL_BTN_HOVER if hovered else COL_BTN,
                            COL_ACCENT if hovered else COL_BORDER, radius=9.0, thickness=1.0)
            ix = rect[0] + 24.0
            cyb = rect[1] + rect[3] * 0.5
            gfx.draw_icon(kind.lower() if kind in ("CUBE", "SPHERE", "CYLINDER") else "cube",
                          ix, cyb, 16.0, COL_ACCENT if hovered else COL_TEXT, 1.5)
            gfx.draw_text(rect[0] + 40.0, cyb, core.PRIMITIVE_LABELS[kind], 12.5, COL_TEXT,
                          valign="CENTER", max_width=rect[2] - 48.0)

    _draw_tooltip(runtime, el, w, h)
    _draw_toast(runtime, w, h, scene,
                y=el["mode_strip"][1] + el["mode_strip"][3] + 12.0)

    if runtime.menu is not None:
        kind = runtime.menu.get("kind")
        menu_part = part
        if kind in ("context", "placement_mode"):
            menu_part = core.get_part(scene, runtime.menu.get("part_id", ""))
        _draw_open_menu(window, scene, roles, runtime, menu_part, w, h,
                        len(core.list_parts(scene)))


def _draw_drag_ghost(window, area, region, scene, runtime):
    drag = runtime.drag
    if not drag:
        return
    if getattr(area, "type", None) != "VIEW_3D":
        return
    try:
        mx = float(drag.get("mouse_x", -1.0))
        my = float(drag.get("mouse_y", -1.0))
        rw = float(region.width)
        rh = float(region.height)
        if not (region.x <= mx <= region.x + rw and region.y <= my <= region.y + rh):
            return
        lx = mx - region.x
        ly = my - region.y
    except Exception:
        return
    part = core.get_part(scene, drag.get("part_id", ""))
    if part is None:
        return
    roles = _roles_for_window(window)
    is_main = bool(roles is not None and area.as_pointer() == roles["main"].as_pointer())
    if is_main:
        try:
            gfx.draw_round_outline(
                3.0, 3.0, max(10.0, rw - 6.0), max(10.0, rh - 6.0),
                (1.0, 0.42, 0.12, 0.85), radius=8.0, thickness=2.0,
            )
        except Exception:
            pass
    ghost_w, ghost_h = 104.0, 112.0
    x = _clamp(lx + 18.0, 8.0, max(8.0, rw - ghost_w - 8.0))
    y = _clamp(ly + 18.0, 8.0, max(8.0, rh - ghost_h - 8.0))
    border = COL_ACCENT if is_main else COL_BORDER
    gfx.draw_rect(x + 3.0, y - 3.0, ghost_w, ghost_h, (0.0, 0.0, 0.0, 0.35),
                  radius=14.0, segments=6)
    gfx.draw_border(x, y, ghost_w, ghost_h, COL_CARD, border, radius=12.0, thickness=2.0)
    thumb = 88.0
    tx = x + (ghost_w - thumb) * 0.5
    ty = y + ghost_h - 8.0 - thumb
    gfx.draw_rect(tx, ty, thumb, thumb, COL_THUMB_BG, radius=8.0, segments=6)
    texture = _ensure_texture(part)
    if texture is not None:
        gfx.draw_image(texture, tx + 2.0, ty + 2.0, thumb - 4.0, thumb - 4.0)
    else:
        _draw_placeholder_icon(part, tx, ty, thumb)
    label = gfx.fit_text(part.name, ghost_w - 16.0, 12.0)
    gfx.draw_text(x + ghost_w * 0.5, y + 18.0, label, 12.0, COL_TEXT,
                  align="CENTER", valign="CENTER")


def _draw_menu(spec, runtime, hover_index=None):
    mx, my, mw, mh = spec["rect"]
    # Shadow + border + fill.
    gfx.draw_rect(mx + 2.0, my - 4.0, mw, mh, (0.0, 0.0, 0.0, 0.34), radius=13.0, segments=8)
    gfx.draw_border(mx, my, mw, mh, COL_MENU, COL_MENU_BORDER, radius=11.0, thickness=1.0)
    current_hover = runtime.hover_menu_item if hover_index is None else hover_index

    for row_index, row in enumerate(spec["rows"]):
        if row.get("separator"):
            sx, sy, sw, _sh = row["rect"]
            gfx.draw_rect(sx, sy + 4.0, sw, 1.0, (1.0, 1.0, 1.0, 0.09))
            continue
        rx, ry, rw, rh = row["rect"]
        is_hover = (row.get("index") == current_hover) and not row.get("disabled")
        if is_hover:
            gfx.draw_rect(rx, ry, rw, rh, COL_MENU_HOVER, radius=7.0, segments=5)
        danger = bool(row.get("danger"))
        disabled = bool(row.get("disabled"))
        fg = COL_DANGER if danger else (COL_TEXT_FAINT if disabled else COL_TEXT)
        icon_color = COL_DANGER if danger else (
            COL_TEXT_FAINT if disabled else (COL_ACCENT if is_hover else COL_TEXT_DIM)
        )
        icx = rx + 17.0
        icy = ry + rh * 0.5
        gfx.draw_icon(row.get("icon", "cube"), icx, icy, 16.0, icon_color, 1.5)
        gfx.draw_text(rx + 36.0, icy, row.get("label", ""), 12.6, fg, valign="CENTER",
                      max_width=rw - (64.0 if not row.get("submenu") else 58.0))
        if row.get("checked"):
            gfx.draw_icon("check", rx + rw - 17.0, icy, 15.0, COL_ACCENT, 1.6)
        elif row.get("submenu"):
            gfx.draw_icon("chevron_right", rx + rw - 16.0, icy, 13.0,
                          COL_ACCENT if is_hover else COL_TEXT_DIM, 1.5)


def _draw_open_menu(window, scene, roles, runtime, part, w, h, n_parts):
    """Draw the active menu and, if open, its fly-out submenu."""
    if runtime.menu is None:
        return
    kind = runtime.menu.get("kind")
    spec = _menu_spec(kind, w, h, window, scene, roles, part=part,
                      click=runtime.menu.get("click"), n_parts=n_parts,
                      mode_id=runtime.menu.get("mode_id"))
    submenu = runtime.menu.get("submenu")
    parent_hover = runtime.hover_menu_item
    if submenu:
        parent_hover = submenu.get("row", parent_hover)
    _draw_menu(spec, runtime, hover_index=parent_hover)
    if submenu:
        sub_spec = _submenu_spec(
            submenu.get("kind"), spec, submenu.get("row", -1),
            w, h, window, scene, roles, part=part,
        )
        if sub_spec is not None:
            _draw_menu(sub_spec, runtime, hover_index=runtime.hover_submenu_item)


def _draw_main_hud(ctx, scene, roles, runtime, w, h):
    mode = core.get_mode(scene)
    if mode == core.MODE_EDIT:
        part = core.get_active_part(scene)
        if part is None:
            return
        sub = "右侧隔离显示 · 左侧装配实时同步"
        prefix = "正在编辑"
        title_size = 13.2
        name_w = gfx.text_size(part.name, title_size)[0]
        prefix_w = gfx.text_size(prefix, 11.2)[0]
        sub_w = gfx.text_size(sub, 10.5)[0]
        content_w = max(prefix_w + 8.0 + name_w, sub_w)
        box_w = min(max(220.0, content_w + 34.0), max(120.0, w - 32.0))
        box_h = 48.0
        x, y = 16.0, 16.0
        gfx.draw_rect(x, y, box_w, box_h, (0.050, 0.056, 0.068, 0.95), radius=10.0, segments=6)
        gfx.draw_rect(x, y + 9.0, 3.0, box_h - 18.0, COL_ACCENT, radius=1.5)
        tx = x + 16.0
        top = y + box_h - 8.0
        gfx.draw_text(tx, top, prefix, 11.2, COL_TEXT_DIM, valign="TOP")
        gfx.draw_text(tx + prefix_w + 8.0, top, part.name, title_size, COL_TEXT, valign="TOP",
                      max_width=max(30.0, x + box_w - (tx + prefix_w + 8.0) - 14.0))
        gfx.draw_text(tx, top - 20.0, sub, 10.5, COL_TEXT_DIM, valign="TOP",
                      max_width=max(30.0, box_w - 30.0))
        return

    if runtime.drag is not None:
        part = core.get_part(scene, runtime.drag.get("part_id", ""))
        if part is not None:
            label = part.name
            sub = "松开放置" if runtime.drag.get("over_main") else "拖到左侧主体视图后松开"
            name_w = gfx.text_size(label, 12.8)[0]
            sub_w = gfx.text_size(sub, 10.5)[0]
            box_w = min(16.0 + 10.0 + name_w + 12.0 + sub_w + 16.0, max(150.0, w - 32.0))
            box_h = 34.0
            x, y = 16.0, 16.0
            gfx.draw_rect(x, y, box_w, box_h, (0.050, 0.056, 0.068, 0.94),
                          radius=9.0, segments=6)
            gfx.draw_circle(x + 15.0, y + box_h * 0.5, 3.0, COL_ACCENT, segments=16, fill=True)
            gfx.draw_text(x + 25.0, y + box_h * 0.5, label, 12.8, COL_TEXT, valign="CENTER",
                          max_width=max(30.0, box_w - 25.0 - sub_w - 30.0))
            gfx.draw_text(x + box_w - 14.0, y + box_h * 0.5, sub, 10.5, COL_TEXT_DIM,
                          align="RIGHT", valign="CENTER")
        return

    # A gentle guide while the assembly is still empty.  This does not add any
    # scene objects; it merely explains the drag/drop workflow.
    assembly = core.find_assembly(scene)
    has_instance = False
    if assembly is not None:
        for obj in assembly.objects:
            try:
                if obj.instance_type == "COLLECTION" and obj.instance_collection is not None:
                    has_instance = True
                    break
            except Exception:
                continue
    if not has_instance:
        has_parts = bool(core.list_parts(scene))
        title_text = ("从右侧零件库拖拽零件到这里"
                      if has_parts else "先在右侧新建一个零件")
        sub_text = ("拖入后可用 G 移动、R 旋转；主体视图不会改变零件本身"
                    if has_parts else "然后把卡片拖到这里开始装配")
        box_w = min(max(340.0, gfx.text_size(title_text, 15.0)[0] + 40.0),
                    max(160.0, w - 80.0))
        box_h = 76.0
        bx = (w - box_w) * 0.5
        by = max(90.0, h * 0.5 - box_h * 0.5)
        gfx.draw_rect(bx, by, box_w, box_h, (0.050, 0.056, 0.068, 0.82),
                      radius=13.0, segments=8)
        gfx.draw_round_outline(bx, by, box_w, box_h, (1.0, 1.0, 1.0, 0.12),
                               radius=13.0, thickness=1.0)
        gfx.draw_text(w * 0.5, by + box_h - 20.0, title_text, 15.0, COL_TEXT,
                      align="CENTER", valign="TOP", max_width=box_w - 24.0)
        gfx.draw_text(w * 0.5, by + 20.0, sub_text, 10.8, COL_TEXT_DIM,
                      align="CENTER", valign="BOTTOM", max_width=box_w - 24.0)

    hover_id = runtime.hover_id
    if hover_id:
        part = core.get_part(scene, hover_id)
        if part is None:
            return
        label = part.name
        sub = "悬停高亮" if core.part_instance_count(scene, part) else "尚未放置"
        name_w = gfx.text_size(label, 12.8)[0]
        sub_w = gfx.text_size(sub, 10.5)[0]
        box_w = min(16.0 + 10.0 + name_w + 12.0 + sub_w + 16.0, max(150.0, w - 32.0))
        box_h = 34.0
        x, y = 16.0, 16.0
        gfx.draw_rect(x, y, box_w, box_h, (0.050, 0.056, 0.068, 0.92), radius=9.0, segments=6)
        gfx.draw_circle(x + 15.0, y + box_h * 0.5, 3.0, COL_ACCENT, segments=16, fill=True)
        gfx.draw_text(x + 25.0, y + box_h * 0.5, label, 12.8, COL_TEXT, valign="CENTER",
                      max_width=max(30.0, box_w - 25.0 - sub_w - 30.0))
        gfx.draw_text(x + box_w - 14.0, y + box_h * 0.5, sub, 10.5, COL_TEXT_DIM,
                      align="RIGHT", valign="CENTER")


def _draw_post_pixel(runtime):
    try:
        ctx = bpy.context
        area = getattr(ctx, "area", None)
        region = getattr(ctx, "region", None)
        window = getattr(ctx, "window", None)
        scene = getattr(ctx, "scene", None)
        workspace = getattr(ctx, "workspace", None)
        screen = getattr(ctx, "screen", None)
        if area is None or region is None or window is None or scene is None:
            return
        if not _workspace_is_parts(workspace) or screen is None:
            return
        if area.type != "VIEW_3D" or region.type != "WINDOW":
            return
        main, browser = _split_screen_areas(screen)
        if browser is None:
            return
        roles = {
            "window": window, "workspace": workspace, "screen": screen,
            "main": main, "browser": browser,
        }
        w = float(region.width)
        h = float(region.height)
        if area.as_pointer() == browser.as_pointer():
            mode = core.get_mode(scene)
            if mode == core.MODE_EDIT:
                part = core.get_active_part(scene)
                _draw_edit(ctx, window, scene, roles, runtime, w, h, part)
            else:
                _draw_browser(ctx, window, scene, roles, runtime, w, h)
        elif main is not None and area.as_pointer() == main.as_pointer():
            _draw_main_hud(ctx, scene, roles, runtime, w, h)
        if runtime.drag is not None:
            _draw_drag_ghost(window, area, region, scene, runtime)
    except Exception as exc:
        _log_exception("draw_post_pixel", exc)


# ---------------------------------------------------------------------------
# Highlight geometry (drawn in the main viewport)
# ---------------------------------------------------------------------------

def _build_highlight_batches(part):
    """Build highlight triangles for every assembly instance of *part*.

    Part definitions are excluded from the scene while browsing, so source
    objects are not evaluated as standalone objects.  The evaluated instances
    produced by their Collection Instance empties carry both the modified mesh
    and the final world matrix, which is exactly what the overlay needs.
    """
    if part is None:
        return []
    depsgraph = bpy.context.evaluated_depsgraph_get()
    try:
        depsgraph.update()
    except Exception:
        pass
    source_objects = set(core.part_objects(part))
    if not source_objects:
        return []
    batches = []
    for instance in depsgraph.object_instances:
        ev = None
        temporary = False
        try:
            if not getattr(instance, "is_instance", False):
                continue
            ev = instance.object
            original = getattr(ev, "original", ev)
            if original not in source_objects:
                continue
            type_ = getattr(ev, "type", None)
            if type_ not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
                continue
            mesh = None
            if type_ == "MESH":
                mesh = ev.data
            else:
                mesh = ev.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
                temporary = True
            if mesh is None:
                continue
            try:
                mesh.calc_loop_triangles()
            except Exception:
                pass
            if not mesh.loop_triangles:
                continue
            mw = instance.matrix_world.copy()
            normal_matrix = mw.to_3x3().inverted_safe().transposed()
            try:
                diag = float(ev.dimensions.length)
            except Exception:
                diag = 2.0
            offset = max(diag * 0.007, 0.002)
            try:
                vertex_normals = mesh.vertex_normals
            except Exception:
                vertex_normals = None
            coords = []
            for vi, vert in enumerate(mesh.vertices):
                if vertex_normals is not None:
                    n = vertex_normals[vi].vector
                else:
                    n = vert.normal
                world_normal = normal_matrix @ n
                if world_normal.length_squared > 1e-12:
                    world_normal.normalize()
                p = mw @ vert.co + world_normal * offset
                coords.append((p.x, p.y, p.z))
            indices = []
            for tri in mesh.loop_triangles:
                indices.append((tri.vertices[0], tri.vertices[1], tri.vertices[2]))
            if not coords or not indices:
                continue
            shader = gfx.uniform_shader()
            batch = batch_for_shader(shader, "TRIS", {"pos": coords}, indices=indices)
            batches.append(batch)
        except Exception as exc:
            _log_exception("build_highlight", exc)
        finally:
            if temporary and ev is not None:
                try:
                    ev.to_mesh_clear()
                except Exception:
                    pass
    return batches


def _ensure_highlight(part):
    pid = core.part_id(part)
    if runtime.highlight_pid == pid and runtime.highlight_batches is not None:
        return runtime.highlight_batches
    runtime.highlight_pid = pid
    runtime.highlight_batches = _build_highlight_batches(part)
    return runtime.highlight_batches


def _draw_highlight_post_view(part):
    batches = _ensure_highlight(part)
    if not batches:
        return
    shader = gfx.uniform_shader()
    prev_blend = prev_depth = prev_mask = None
    try:
        prev_blend = gpu.state.blend_get()
        prev_depth = gpu.state.depth_test_get()
        prev_mask = gpu.state.depth_mask_get()
    except Exception:
        pass
    try:
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("LESS_EQUAL")
        gpu.state.depth_mask_set(False)
        shader.uniform_float("color", (1.0, 0.44, 0.12, 0.36))
        for batch in batches:
            batch.draw(shader)
    finally:
        try:
            gpu.state.depth_mask_set(prev_mask if prev_mask is not None else True)
            gpu.state.depth_test_set(prev_depth if prev_depth is not None else "LESS_EQUAL")
            gpu.state.blend_set(prev_blend if prev_blend is not None else "NONE")
        except Exception:
            try:
                gpu.state.depth_mask_set(True)
                gpu.state.depth_test_set("LESS_EQUAL")
                gpu.state.blend_set("NONE")
            except Exception:
                pass


def _draw_post_view(runtime):
    try:
        ctx = bpy.context
        area = getattr(ctx, "area", None)
        window = getattr(ctx, "window", None)
        scene = getattr(ctx, "scene", None)
        workspace = getattr(ctx, "workspace", None)
        screen = getattr(ctx, "screen", None)
        region = getattr(ctx, "region", None)
        if area is None or window is None or scene is None or screen is None:
            return
        if not _workspace_is_parts(workspace):
            return
        if area.type != "VIEW_3D" or region is None or region.type != "WINDOW":
            return
        main, browser = _split_screen_areas(screen)
        if browser is None:
            return
        if area.as_pointer() == browser.as_pointer():
            return
        mode = core.get_mode(scene)
        if mode != core.MODE_BROWSE:
            return
        if not runtime.hover_id:
            return
        part = core.get_part(scene, runtime.hover_id)
        if part is None:
            return
        _draw_highlight_post_view(part)
    except Exception as exc:
        _log_exception("draw_post_view", exc)


# ---------------------------------------------------------------------------
# Actions / operator invocation helpers
# ---------------------------------------------------------------------------

def _call_operator(op_name, invoke=False, **kwargs):
    op = getattr(bpy.ops.parts_workbench, op_name, None)
    if op is None:
        toast(f"未注册操作：{op_name}", warn=True)
        return None
    try:
        if invoke:
            return op("INVOKE_DEFAULT", **kwargs)
        return op("EXEC_DEFAULT", **kwargs)
    except Exception as exc:
        _log_exception(f"operator {op_name}", exc)
        toast(f"操作失败：{exc}", warn=True)
        return None


def _open_menu(kind, part=None, click=None, mode_id=None):
    runtime.menu = {"kind": kind}
    if kind in ("context", "placement_mode") and part is not None:
        runtime.menu["part_id"] = core.part_id(part)
        runtime.menu["click"] = click
    if kind == "placement_mode" and mode_id is not None:
        runtime.menu["mode_id"] = mode_id
    runtime.hover_menu_item = -1
    runtime.hover_submenu_item = -1
    runtime.tooltip = None
    if kind == "context":
        runtime.hover_control = "card"
    else:
        runtime.hover_id = None
        runtime.hover_control = None
        _invalidate_highlight()
    tag_redraw()


def _close_menu(window, lx=None, ly=None):
    if runtime.menu is None:
        return
    was_context = runtime.menu.get("kind") == "context"
    runtime.menu = None
    runtime.hover_menu_item = -1
    runtime.hover_submenu_item = -1
    if window is not None:
        _hover_update(window, lx, ly)
    if was_context:
        _invalidate_highlight()
    tag_redraw()


def _handle_menu_action(window, row):
    if runtime.menu is not None and row.get("submenu"):
        runtime.menu["submenu"] = {
            "kind": row.get("submenu"),
            "row": row.get("index", -1),
        }
        runtime.hover_menu_item = row.get("index", -1)
        runtime.hover_submenu_item = -1
        tag_redraw()
        return
    action = row.get("action")
    if not action:
        return
    kind = action[0]
    value = action[1] if len(action) > 1 else None
    runtime.menu = None
    runtime.hover_menu_item = -1
    runtime.hover_submenu_item = -1
    runtime.tooltip = None

    if kind == "new_part":
        _call_operator("new_part", source=value)
        runtime.scroll = 1e9
        runtime.hover_id = None
        _invalidate_highlight()
    elif kind == "add_object":
        _call_operator("add_object", kind=value)
    elif kind == "add_boolean":
        _call_operator("add_boolean", kind=value)
    elif kind == "add_modifier":
        _call_operator("add_modifier", kind=value)
    elif kind == "enter_edit":
        _call_operator("enter_edit", part_id=value)
    elif kind == "rename":
        _call_operator("rename_part", invoke=True, part_id=value)
    elif kind == "duplicate":
        _call_operator("duplicate_part", part_id=value)
        runtime.scroll = 1e9
    elif kind == "mirror_part":
        try:
            part_id_value, axis = value
        except Exception:
            part_id_value, axis = value, "X"
        _call_operator("mirror_part", part_id=part_id_value, axis=axis)
    elif kind == "refresh_part":
        _call_operator("refresh_thumbnail", part_id=value)
    elif kind == "refresh_all":
        _call_operator("refresh_all_thumbnails")
    elif kind == "delete":
        _call_operator("delete_part", invoke=True, part_id=value)
    elif kind == "set_mode":
        _set_object_mode_ui(window, value)
    elif kind == "placement_select":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            _placement_set_mode(window, part, value)
    elif kind == "placement_add":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            mode = _placement_add_mode(window, part)
            if mode is not None:
                toast(f"已新增摆放模式：{mode['name']}，请用“旋转当前模式”调整朝向")
    elif kind == "placement_rotate":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            if value:
                active = core.active_placement_mode(part)
                if active is None or active.get("id") != value:
                    if not _placement_set_mode(window, part, value):
                        return
            _placement_start_rotate(window, part)
    elif kind == "placement_rename":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            _call_operator(
                "rename_placement_mode", invoke=True,
                part_id=core.part_id(part), mode_id=value,
            )
    elif kind == "placement_delete":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            mode = core.get_placement_mode(part, value)
            name = mode["name"] if mode is not None else ""
            if _placement_delete_mode(window, part, value):
                toast(f"已删除摆放模式：{name}")
    elif kind == "placement_move":
        part = core.get_active_part(_get_scene(window))
        if part is not None:
            try:
                mode_id_value, delta = value
            except Exception:
                mode_id_value, delta = value, 0
            if _placement_move_mode(window, part, mode_id_value, delta):
                toast("已上移当前摆放模式" if int(delta) < 0 else "已下移当前摆放模式")
    elif kind == "set_shading":
        _set_shading_ui(window, value)
    elif kind == "toggle_overlays":
        _toggle_overlays_ui(window)
    runtime.menu = None
    tag_redraw()


def _set_object_mode_ui(window, target_mode):
    roles = _roles_for_window(window)
    if roles is None:
        return False
    browser = roles["browser"]
    scene = _get_scene(window)
    context_mode = _object_mode()
    if target_mode != "OBJECT" and context_mode == target_mode:
        runtime.hover_control = None
        runtime.tooltip = None
        tag_redraw()
        return True
    if target_mode == "OBJECT":
        ok = _switch_to_object_mode(window, browser)
    else:
        try:
            obj = window.view_layer.objects.active
        except Exception:
            obj = None
        if obj is None:
            toast("请先在右侧窗口选择一个物体", warn=True)
            return False
        if not _active_object_supports(scene, target_mode):
            if target_mode in {"VERTEX_PAINT", "WEIGHT_PAINT", "TEXTURE_PAINT"}:
                toast("只有网格物体可以进入绘制模式", warn=True)
            elif target_mode == "SCULPT":
                toast("只有网格物体可以进入雕刻模式", warn=True)
            elif target_mode == "POSE":
                toast("只有骨架物体可以进入姿态模式", warn=True)
            else:
                toast(f"当前物体不支持{object_mode_label(target_mode)}", warn=True)
            return False
        try:
            with _override_for_area(window, browser):
                if context_mode != "OBJECT":
                    bpy.ops.object.mode_set(mode="OBJECT")
                bpy.ops.object.mode_set(mode=target_mode)
            ok = True
        except Exception as exc:
            _log_exception("set_object_mode", exc)
            toast("无法切换模式", warn=True)
            ok = False
    runtime.hover_control = None
    runtime.tooltip = None
    tag_redraw()
    return ok


def _get_right_space():
    window = _get_window()
    roles = _roles_for_window(window)
    if roles is None:
        return None
    try:
        return roles["browser"].spaces.active
    except Exception:
        return None


def _set_shading_ui(window, shading_type):
    roles = _roles_for_window(window)
    if roles is None:
        return
    try:
        space = roles["browser"].spaces.active
        space.shading.type = shading_type
    except Exception as exc:
        _log_exception("set_shading", exc)
        toast("无法切换着色方式", warn=True)
    runtime.menu = None
    tag_redraw()


def _toggle_overlays_ui(window):
    roles = _roles_for_window(window)
    if roles is None:
        return
    try:
        overlay = roles["browser"].spaces.active.overlay
        overlay.show_overlays = not overlay.show_overlays
    except Exception:
        pass
    runtime.menu = None
    tag_redraw()


def _perform_click_target(window, target, lx, ly):
    """Handle a click in the right pane. Returns True if the event is consumed."""
    kind, value = target
    scene = _get_scene(window)
    roles = _roles_for_window(window)
    if scene is None or roles is None:
        return False

    if kind == "card":
        _call_operator("enter_edit", part_id=core.part_id(value))
        return True
    if kind in ("new_part",):
        _open_menu("new_part")
        return True
    if kind == "refresh_all":
        _call_operator("refresh_all_thumbnails")
        return True
    if kind == "new":
        _open_menu("new_part")
        return True
    if kind == "toolbar_back":
        _call_operator("exit_edit")
        return True
    if kind == "toolbar_boolean":
        _open_menu("add_boolean", part=core.get_active_part(scene))
        return True
    if kind == "placement_tile":
        part = core.get_active_part(scene)
        if part is not None:
            _placement_set_mode(window, part, value)
        return True
    if kind == "placement_add":
        part = core.get_active_part(scene)
        if part is not None:
            mode = _placement_add_mode(window, part)
            if mode is not None:
                toast(f"已新增摆放模式：{mode['name']}；右键预览图可旋转、重命名或删除")
        return True
    if kind == "quick_add":
        _call_operator("add_object", kind=value)
        return True
    if kind == "submenu_item":
        _handle_menu_action(window, value)
        return True
    if kind == "menu_item":
        _handle_menu_action(window, value)
        return True
    if kind == "menu_item_disabled":
        row = value
        label = row.get("label", "")
        if runtime.menu and runtime.menu.get("kind") == "new_part" and row.get("action", (None, None))[1] == "SELECTION":
            toast("请先在主视图选择物体", warn=True)
        elif label:
            toast(f"当前不可用：{label}", warn=True)
        return True
    if kind == "menu_bg" or kind == "submenu_bg":
        return True
    if kind == "menu_outside":
        _close_menu(window, lx, ly)
        return True
    if kind == "context":
        # right click on card
        _open_menu("context", part=value, click=(lx, ly))
        return True
    if kind in ("browser_bg", "empty_bg", "toolbar_bg", "mode_strip_bg"):
        return True
    return False


# ---------------------------------------------------------------------------
# Modal operator
# ---------------------------------------------------------------------------

def _modal_operator_names():
    return {"PARTS_WORKBENCH_OT_overlay_modal", "parts_workbench.overlay_modal"}


def _foreign_modal_running(window):
    try:
        count = len(window.modal_operators)
    except Exception:
        return False
    ours = 0
    try:
        for operator in window.modal_operators:
            try:
                name = operator.bl_idname
            except Exception:
                name = ""
            if name in _modal_operator_names():
                ours += 1
    except Exception:
        return False
    return count > ours


def _is_workspace_active(window):
    try:
        return _workspace_is_parts(window.workspace)
    except Exception:
        return False


def _event_region_coords(window, event):
    """Return (roles, lx, ly) if the event is inside the browser WINDOW region."""
    roles = _roles_for_window(window)
    if roles is None:
        return None, None, None
    region = _find_region(roles["browser"], "WINDOW")
    if region is None:
        return roles, None, None
    try:
        mx = float(event.mouse_x)
        my = float(event.mouse_y)
    except Exception:
        return roles, None, None
    if region.x <= mx <= region.x + region.width and region.y <= my <= region.y + region.height:
        return roles, mx - region.x, my - region.y
    return roles, None, None


def _event_main_coords(window, event):
    """Return (roles, lx, ly) if the event is inside the main WINDOW region."""
    roles = _roles_for_window(window)
    if roles is None:
        return None, None, None
    region = _find_region(roles["main"], "WINDOW")
    if region is None:
        return roles, None, None
    try:
        mx = float(event.mouse_x)
        my = float(event.mouse_y)
    except Exception:
        return roles, None, None
    if region.x <= mx <= region.x + region.width and region.y <= my <= region.y + region.height:
        return roles, mx - region.x, my - region.y
    return roles, None, None


def _drop_location_in_main(window, event):
    """Intersect the main-view cursor ray with the ground plane (z=0)."""
    roles, lx, ly = _event_main_coords(window, event)
    if roles is None or lx is None:
        return None
    main = roles["main"]
    region = _find_region(main, "WINDOW")
    if region is None:
        return None
    try:
        space = main.spaces.active
        rv3d = space.region_3d
        if rv3d is None:
            return None
        coord = (float(lx), float(ly))
        origin = Vector(region_2d_to_origin_3d(region, rv3d, coord))
        direction = Vector(region_2d_to_vector_3d(region, rv3d, coord))
    except Exception:
        return None
    point = None
    if abs(direction.z) > 1e-5:
        t = -origin.z / direction.z
        if math.isfinite(t) and 0.02 < t < 1.0e6:
            point = origin + direction * t
            point.z = 0.0
    if point is None:
        # Edge-on view: fall back to the depth of the view focus.
        target = Vector(rv3d.view_location)
        denom = direction.length_squared
        if denom > 1e-9:
            t = (target - origin).dot(direction) / denom
            if math.isfinite(t) and t > 0.02:
                point = origin + direction * t
        if point is None:
            point = target.copy()
    return point


def _clear_drag_state(clear_hover=True):
    runtime.drag = None
    if clear_hover:
        runtime.hover_id = None
        runtime.hover_control = None
        runtime.hover_menu_item = -1
        runtime.tooltip = None
        _invalidate_highlight()
    tag_redraw()


def _start_drag_state(part, event):
    runtime.drag = {
        "part_id": core.part_id(part),
        "part_name": part.name,
        "start_x": float(getattr(event, "mouse_x", 0.0)),
        "start_y": float(getattr(event, "mouse_y", 0.0)),
        "mouse_x": float(getattr(event, "mouse_x", 0.0)),
        "mouse_y": float(getattr(event, "mouse_y", 0.0)),
        "over_main": False,
    }
    runtime.hover_id = core.part_id(part)
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    _invalidate_highlight()
    tag_redraw()


def _drag_instance_drop(window, event):
    drag = runtime.drag
    if drag is None:
        return False
    point = _drop_location_in_main(window, event)
    if point is None:
        _clear_drag_state()
        return False
    part_id_value = drag.get("part_id", "")
    part = core.get_part(_get_scene(window), part_id_value)
    rotation = core.default_placement_euler(part) if part is not None else None
    _clear_drag_state()
    kwargs = {
        "part_id": part_id_value,
        "location": (float(point.x), float(point.y), float(point.z)),
    }
    if rotation is not None:
        kwargs["rotation"] = rotation
    _call_operator("place_instance", **kwargs)
    return True


def _enforce_assembly_constraints(window=None):
    """Scale is not part of assembly placement: revert any stray scale."""
    window = window or _get_window()
    scene = _get_scene(window)
    if scene is None:
        return False
    changed = False
    assembly = core.find_assembly(scene)
    candidates = list(assembly.objects) if assembly is not None else list(scene.objects)
    for obj in candidates:
        try:
            if not core.is_part_instance(obj):
                continue
            try:
                if not all(bool(v) for v in obj.lock_scale):
                    obj.lock_scale = (True, True, True)
            except Exception:
                pass
            scale = obj.scale
            if (abs(scale.x - 1.0) > 1e-5 or abs(scale.y - 1.0) > 1e-5
                    or abs(scale.z - 1.0) > 1e-5):
                obj.scale = (1.0, 1.0, 1.0)
                changed = True
            try:
                delta = obj.delta_scale
                if (abs(delta.x - 1.0) > 1e-5 or abs(delta.y - 1.0) > 1e-5
                        or abs(delta.z - 1.0) > 1e-5):
                    obj.delta_scale = (1.0, 1.0, 1.0)
                    changed = True
            except Exception:
                pass
        except Exception:
            continue
    if changed:
        toast("主体视图只支持移动和旋转零件；缩放请在零件编辑窗口中修改", warn=True)
        tag_redraw()
    return changed


def _modal_mouse_update(operator, window, event):
    if runtime.placement_drag is not None:
        _placement_mode_drag_update(window, event)
        return
    if runtime.drag is not None:
        try:
            runtime.drag["mouse_x"] = float(event.mouse_x)
            runtime.drag["mouse_y"] = float(event.mouse_y)
        except Exception:
            pass
        roles, lx, ly = _event_region_coords(window, event)
        runtime.cursor = (lx, ly) if lx is not None else None
        _roles_main, mlx, _mly = _event_main_coords(window, event)
        runtime.drag["over_main"] = mlx is not None
        target_id = runtime.drag.get("part_id")
        if runtime.hover_id != target_id:
            runtime.hover_id = target_id
            _invalidate_highlight()
        runtime.hover_control = None
        runtime.hover_menu_item = -1
        runtime.tooltip = None
        tag_redraw()
        return
    roles, lx, ly = _event_region_coords(window, event)
    runtime.cursor = (lx, ly) if lx is not None else None
    _hover_update(window, lx, ly)
    # Quick repair if the user manually leaves local view while editing.
    if roles is not None and lx is not None:
        scene = _get_scene(window)
        if scene is not None and core.get_mode(scene) == core.MODE_EDIT:
            part = core.get_active_part(scene)
            if part is not None and core.part_objects(part):
                if not _view_is_local(roles["browser"]):
                    _schedule_repair_local_view(part)


def _schedule_repair_local_view(part):
    if not runtime.auto_repair_local_view:
        return
    part_id = core.part_id(part)
    runtime.repair_guard += 1
    guard = runtime.repair_guard

    def _repair():
        if guard != runtime.repair_guard:
            return None
        window = _get_window()
        scene = _get_scene(window)
        if window is None or scene is None:
            return None
        if core.get_mode(scene) != core.MODE_EDIT or core.get_active_id(scene) != part_id:
            return None
        if not _workspace_is_parts(window.workspace):
            return None
        roles = _roles_for_window(window)
        if roles is None:
            return None
        browser = roles["browser"]
        current = core.get_part(scene, part_id)
        if current is None:
            return None
        if current and core.part_objects(current) and not _view_is_local(browser):
            _enter_local_view(window, browser, current)
            tag_redraw()
        return None

    try:
        bpy.app.timers.register(_repair, first_interval=0.18)
    except Exception:
        pass


class PARTS_WORKBENCH_OT_overlay_modal(bpy.types.Operator):
    """Handle card/list interactions in the parts workspace"""

    bl_idname = "parts_workbench.overlay_modal"
    bl_label = "零件工作台交互"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        runtime.modal_active = True
        self._card_press = None
        self._tile_press = None
        self._consumed_press = False
        runtime.placement_drag = None
        context.window_manager.modal_handler_add(self)
        # Initialise hover state from the current mouse position when possible.
        try:
            window = context.window
            if window is not None:
                _modal_mouse_update(self, window, event)
        except Exception:
            pass
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        runtime.modal_active = False
        self._card_press = None
        self._tile_press = None
        self._consumed_press = False
        runtime.cursor = None
        runtime.menu = None
        runtime.hover_id = None
        runtime.hover_control = None
        runtime.tooltip = None
        runtime.drag = None
        runtime.placement_drag = None

    def modal(self, context, event):
        if not runtime.installed:
            return {"CANCELLED"}
        debug_log = os.environ.get("PW_EVENT_LOG")
        if debug_log:
            try:
                popup = getattr(context, "region_popup", None)
                ops = [getattr(o, "bl_idname", str(o)) for o in context.window_manager.operators]
                active = getattr(context, "active_operator", None)
                with open(debug_log, "a", encoding="utf-8") as handle:
                    handle.write(
                        f"{event.type}/{event.value} at {getattr(event, 'mouse_x', '?')},"
                        f"{getattr(event, 'mouse_y', '?')} popup={popup!r} "
                        f"active_area={getattr(getattr(context, 'area', None), 'type', None)} "
                        f"active_op={getattr(active, 'bl_idname', None)} wm_ops={ops} "
                        f"dialog_open={runtime.dialog_open} dialog_token={runtime.dialog_token}\n"
                    )
            except Exception:
                pass
        window = context.window
        if window is None:
            return {"PASS_THROUGH"}
        # Native header menus and other UI popups own the event loop while
        # open.  Never consume events that belong to them.  Dialogs owned by
        # this add-on are handled below by cancelling the overlay.
        try:
            if (
                not runtime.dialog_open
                and getattr(context, "region_popup", None) is not None
            ):
                return {"PASS_THROUGH"}
        except Exception:
            pass
        if not _is_workspace_active(window):
            self._card_press = None
            self._tile_press = None
            if (
                runtime.drag is not None
                or runtime.placement_drag is not None
                or runtime.hover_id is not None
                or runtime.menu is not None
            ):
                runtime.drag = None
                runtime.placement_drag = None
                runtime.hover_id = None
                runtime.hover_control = None
                runtime.menu = None
                _invalidate_highlight()
            return {"PASS_THROUGH"}
        # A native popup (rename dialog, confirm dialog) must own the event
        # loop.  Cancel ourselves so Blender's UI popup gets mouse clicks.
        if runtime.dialog_open:
            self._card_press = None
            self._tile_press = None
            runtime.drag = None
            runtime.placement_drag = None
            return {"CANCELLED"}
        if _foreign_modal_running(window):
            if (
                self._card_press is not None
                or self._tile_press is not None
                or runtime.drag is not None
                or runtime.placement_drag is not None
            ):
                self._card_press = None
                self._tile_press = None
                _clear_drag_state()
                runtime.placement_drag = None
            return {"PASS_THROUGH"}

        try:
            roles, lx, ly = _event_region_coords(window, event)
            if event.type == "MOUSEMOVE":
                if self._card_press is not None and runtime.drag is None:
                    try:
                        sx = float(self._card_press.get("start_x", event.mouse_x))
                        sy = float(self._card_press.get("start_y", event.mouse_y))
                        dx = float(event.mouse_x) - sx
                        dy = float(event.mouse_y) - sy
                    except Exception:
                        dx = dy = 0.0
                    if dx * dx + dy * dy >= 36.0:
                        press = self._card_press
                        self._card_press = None
                        scene_now = _get_scene(window)
                        part_now = core.get_part(scene_now, press.get("part_id", ""))
                        if part_now is not None:
                            _start_drag_state(part_now, event)
                if self._tile_press is not None and runtime.placement_drag is None:
                    try:
                        sx = float(self._tile_press.get("start_x", event.mouse_x))
                        sy = float(self._tile_press.get("start_y", event.mouse_y))
                        dx = float(event.mouse_x) - sx
                        dy = float(event.mouse_y) - sy
                    except Exception:
                        dx = dy = 0.0
                    if dx * dx + dy * dy >= 25.0:
                        press = self._tile_press
                        self._tile_press = None
                        scene_now = _get_scene(window)
                        part_now = core.get_part(scene_now, press.get("part_id", ""))
                        if part_now is not None and len(core.placement_modes(part_now)) > 1:
                            _start_placement_drag(press, event)
                _modal_mouse_update(self, window, event)
                if runtime.drag is not None or runtime.placement_drag is not None:
                    return {"RUNNING_MODAL"}
                return {"PASS_THROUGH"}

            if event.type == "WINDOW_DEACTIVATE":
                if (
                    self._card_press is not None
                    or self._tile_press is not None
                    or runtime.drag is not None
                    or runtime.placement_drag is not None
                ):
                    self._card_press = None
                    self._tile_press = None
                    runtime.placement_drag = None
                    _clear_drag_state()
                return {"PASS_THROUGH"}

            if event.type == "ESC":
                if (
                    self._card_press is not None
                    or self._tile_press is not None
                    or runtime.drag is not None
                    or runtime.placement_drag is not None
                ):
                    self._card_press = None
                    self._tile_press = None
                    runtime.placement_drag = None
                    _clear_drag_state()
                    return {"RUNNING_MODAL"}
                if runtime.menu is not None:
                    _close_menu(window, lx, ly)
                    return {"RUNNING_MODAL"}
                return {"PASS_THROUGH"}

            scene = _get_scene(window)
            mode = core.get_mode(scene)
            part = core.get_active_part(scene)
            inside = lx is not None

            if event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
                if runtime.drag is not None or runtime.placement_drag is not None:
                    return {"RUNNING_MODAL"}
                if mode == core.MODE_BROWSE:
                    if runtime.menu is not None:
                        _close_menu(window, lx, ly)
                        return {"RUNNING_MODAL"}
                    if inside:
                        rw, rh = _window_region_size(roles)
                        bl = browser_layout(rw, rh, len(core.list_parts(scene)), runtime.scroll)
                        step = 72.0
                        direction = -1.0 if event.type == "WHEELUPMOUSE" else 1.0
                        runtime.scroll = _clamp(bl["scroll"] + direction * step, 0.0, bl["max_scroll"])
                        runtime.cursor = (lx, ly)
                        _hover_update(window, lx, ly)
                        tag_redraw()
                        return {"RUNNING_MODAL"}
                return {"PASS_THROUGH"}

            if event.type in {"LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE"}:
                # Only react to press/release events, not click-drag dummy events.
                if event.value not in {"PRESS", "RELEASE"}:
                    return {"PASS_THROUGH"}

                if event.type == "LEFTMOUSE" and event.value == "RELEASE":
                    if runtime.drag is not None:
                        _drag_instance_drop(window, event)
                        self._card_press = None
                        self._consumed_press = False
                        return {"RUNNING_MODAL"}
                    if runtime.placement_drag is not None:
                        _placement_mode_drag_update(window, event)
                        drag = runtime.placement_drag
                        runtime.placement_drag = None
                        self._tile_press = None
                        self._consumed_press = False
                        part_drag = core.get_part(scene, drag.get("part_id", ""))
                        if part_drag is not None:
                            target_index = drag.get("target_index", drag.get("start_index", 0))
                            if int(target_index) != int(drag.get("start_index", 0)):
                                _placement_move_mode_to(
                                    window, part_drag, drag.get("mode_id", ""), target_index,
                                )
                        runtime.hover_control = None
                        runtime.hover_id = None
                        runtime.tooltip = None
                        tag_redraw()
                        return {"RUNNING_MODAL"}
                    if self._tile_press is not None:
                        press = self._tile_press
                        self._tile_press = None
                        self._consumed_press = False
                        if inside and runtime.menu is None and mode == core.MODE_EDIT:
                            part_pressed = core.get_part(scene, press.get("part_id", ""))
                            if part_pressed is not None:
                                active = core.active_placement_mode(part_pressed)
                                if active is None or active.get("id") != press.get("mode_id"):
                                    _placement_set_mode(window, part_pressed, press.get("mode_id"))
                        tag_redraw()
                        return {"RUNNING_MODAL"}
                    if self._card_press is not None:
                        press = self._card_press
                        self._card_press = None
                        self._consumed_press = False
                        # A press-and-release without crossing the drag threshold
                        # is a click: enter the part editor.
                        if inside and runtime.menu is None:
                            scene_rel = _get_scene(window)
                            target_release = hit_test(
                                lx, ly, window, scene_rel, roles,
                                core.get_mode(scene_rel), core.get_active_part(scene_rel),
                            )
                            if (target_release is not None
                                    and target_release[0] == "card"
                                    and core.part_id(target_release[1]) == press.get("part_id")):
                                _call_operator("enter_edit", part_id=press.get("part_id", ""))
                        return {"RUNNING_MODAL"}
                    if not _is_workspace_active(window):
                        return {"PASS_THROUGH"}
                    if mode == core.MODE_BROWSE and inside:
                        return {"RUNNING_MODAL"}
                    if getattr(self, "_consumed_press", False):
                        self._consumed_press = False
                        if inside:
                            return {"RUNNING_MODAL"}
                    return {"PASS_THROUGH"}

                if event.type == "RIGHTMOUSE" and event.value == "RELEASE":
                    # Opening the context menu happens on PRESS; never close it
                    # again on the matching RELEASE event.
                    if runtime.menu is not None or (mode == core.MODE_BROWSE and inside):
                        return {"RUNNING_MODAL"}
                    return {"PASS_THROUGH"}

                if event.type == "LEFTMOUSE":
                    target = hit_test(lx, ly, window, scene, roles, mode, part) if inside else None
                    if mode == core.MODE_EDIT and runtime.menu is not None and not inside:
                        _close_menu(window, lx, ly)
                        self._consumed_press = False
                        return {"RUNNING_MODAL"}

                    if (inside and runtime.menu is None and mode == core.MODE_BROWSE
                            and target is not None and target[0] == "card"):
                        # Defer card activation until release so the same press
                        # can instead start a drag into the main viewport.
                        self._card_press = {
                            "part_id": core.part_id(target[1]),
                            "start_x": float(event.mouse_x),
                            "start_y": float(event.mouse_y),
                        }
                        self._consumed_press = True
                        return {"RUNNING_MODAL"}

                    if (inside and runtime.menu is None and mode == core.MODE_EDIT
                            and target is not None and target[0] == "placement_tile"
                            and part is not None):
                        index = _placement_mode_index(part, target[1])
                        if index >= 0:
                            self._tile_press = {
                                "part_id": core.part_id(part),
                                "mode_id": str(target[1]),
                                "index": index,
                                "start_x": float(event.mouse_x),
                                "start_y": float(event.mouse_y),
                            }
                            self._consumed_press = True
                            return {"RUNNING_MODAL"}

                    if inside:
                        consumed = False
                        if runtime.menu is not None:
                            consumed = _perform_click_target(window, target, lx, ly)
                        elif target is not None:
                            consumed = _perform_click_target(window, target, lx, ly)
                        if consumed:
                            self._consumed_press = True
                            if runtime.dialog_open:
                                # Hand the event loop over to the native popup.
                                return {"CANCELLED"}
                            return {"RUNNING_MODAL"}
                        self._consumed_press = False
                        if mode == core.MODE_EDIT:
                            return {"PASS_THROUGH"}
                        return {"RUNNING_MODAL"}
                    else:
                        if runtime.menu is not None:
                            _close_menu(window, lx, ly)
                            self._consumed_press = True
                            return {"RUNNING_MODAL"}
                        self._consumed_press = False
                        return {"PASS_THROUGH"}

                if event.type == "RIGHTMOUSE":
                    if runtime.menu is not None:
                        _close_menu(window, lx, ly)
                        return {"RUNNING_MODAL"}
                    if mode == core.MODE_BROWSE and inside:
                        target = hit_test(lx, ly, window, scene, roles, mode, part)
                        if target is not None and target[0] == "card":
                            _open_menu("context", part=target[1], click=(lx, ly))
                        # Consume right clicks to avoid the hidden viewport context menu.
                        return {"RUNNING_MODAL"}
                    if mode == core.MODE_EDIT and inside:
                        target = hit_test(lx, ly, window, scene, roles, mode, part)
                        if target is not None and target[0] == "placement_tile":
                            _open_menu(
                                "placement_mode", part=part, click=(lx, ly),
                                mode_id=target[1],
                            )
                            return {"RUNNING_MODAL"}
                    return {"PASS_THROUGH"}

                if event.type == "MIDDLEMOUSE":
                    if mode == core.MODE_BROWSE and inside:
                        return {"RUNNING_MODAL"}
                    return {"PASS_THROUGH"}

            # Transform keys over the main assembly viewport:
            #  - The assembly view never scales parts.  Parts are scaled in the
            #    part editor and main-view placement is move/rotate only.
            #  - While editing a part, do not let accidental transforms in the
            #    main view manipulate the source definition objects that are
            #    selected/active for the edit viewport.
            plain_key = not (event.ctrl or event.alt or event.oskey or event.hyper)
            if plain_key and event.value in {"PRESS", "RELEASE"} and event.type in {"G", "R", "S"}:
                _roles_main, mlx, _mly = _event_main_coords(window, event)
                if mlx is not None:
                    if event.type == "S":
                        if event.value == "PRESS":
                            if mode == core.MODE_EDIT:
                                toast("正在编辑零件；请先在右侧点击“返回”，再到主体视图操作装配", warn=True)
                            else:
                                toast("主体视图只支持移动和旋转零件；缩放请在零件编辑窗口中修改", warn=True)
                        return {"RUNNING_MODAL"}
                    if mode == core.MODE_EDIT and event.type in {"G", "R"}:
                        if event.value == "PRESS":
                            toast("正在编辑零件；请先在右侧点击“返回”，再到主体视图移动或旋转装配", warn=True)
                        return {"RUNNING_MODAL"}
                    if mode == core.MODE_BROWSE and event.type in {"G", "R"}:
                        if _selection_has_non_instance(window):
                            if event.value == "PRESS":
                                toast("主体视图只操作装配中的零件实例；请先选中装配实例", warn=True)
                            return {"RUNNING_MODAL"}

            # Browser mode behaves like a real UI panel: plain keys must not
            # leak into the hidden 3D Viewport underneath.  Ctrl/Alt/OS
            # combos still reach Blender for global actions (undo, save, ...).
            is_key = event.type not in {
                "MOUSEMOVE", "LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE",
                "WHEELUPMOUSE", "WHEELDOWNMOUSE", "TIMER", "WINDOW_DEACTIVATE",
                "WINDOW_ACTIVATE", "NDOF_MOTION", "NDOF_BUTTON",
            }
            if is_key and mode == core.MODE_BROWSE and inside:
                if runtime.menu is not None and event.type == "ESC":
                    _close_menu(window, lx, ly)
                    return {"RUNNING_MODAL"}
                if not (event.ctrl or event.alt or event.oskey or event.hyper):
                    return {"RUNNING_MODAL"}

            if event.type in {"TAB", "RET", "SPACE", "F3"} and event.value == "PRESS":
                if runtime.menu is not None:
                    _close_menu(window, lx, ly)
                return {"PASS_THROUGH"}

            return {"PASS_THROUGH"}
        except Exception as exc:
            _log_exception("overlay_modal", exc)
            return {"PASS_THROUGH"}


# ---------------------------------------------------------------------------
# Workspace creation (staged timers)
# ---------------------------------------------------------------------------

def _schedule(fn, delay, *args, use_setup_token=True):
    token = runtime.setup_token

    def _wrapper():
        if not runtime.installed:
            return None
        if use_setup_token and token != runtime.setup_token:
            return None
        try:
            fn(*args)
        except Exception as exc:
            _log_exception(f"timer {getattr(fn, '__name__', fn)}", exc)
            if use_setup_token:
                _setup_fail()
        return None

    try:
        bpy.app.timers.register(_wrapper, first_interval=max(0.01, float(delay)))
    except Exception as exc:
        _log_exception("schedule timer", exc)
    return _wrapper


def _find_parts_workspace():
    try:
        for workspace in bpy.data.workspaces:
            if workspace.get(WS_MARKER):
                return workspace
    except Exception:
        pass
    return None


def _setup_fail(message="无法创建零件工作台布局"):
    runtime.setup_busy = False
    runtime.setup_stage = None
    runtime.setup_token += 1
    print(f"[Parts Workbench] {message}")
    try:
        if _find_parts_workspace() is not None:
            toast(message, warn=True)
    except Exception:
        pass


def _close_area(area):
    region = _find_region(area, "HEADER")
    if region is None:
        region = _find_region(area, "WINDOW")
    if region is None and len(area.regions):
        region = area.regions[0]
    window = _get_window()
    if window is None:
        return False
    try:
        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
            bpy.ops.screen.area_close()
        return True
    except Exception as exc:
        _log_exception("close_area", exc)
        return False


def _pick_region(area):
    region = _find_region(area, "WINDOW")
    if region is None:
        region = _find_region(area, "HEADER")
    if region is None and len(area.regions):
        region = area.regions[0]
    return region


def _mark_workspace_layout_version(window):
    try:
        if window is not None and window.workspace is not None:
            window.workspace[WS_LAYOUT_VERSION_KEY] = WS_LAYOUT_VERSION
    except Exception:
        pass


def _add_outliner_area(window, callback):
    """Add an Outliner area below the main 3D viewport.

    *callback(success)* is called once the layout change has been applied (or
    could not be applied).  Returns False only when another layout operation is
    already in progress; callers may retry later.
    """
    if window is None or getattr(window, "screen", None) is None:
        callback(False)
        return True
    screen = window.screen
    if any(area.type == "OUTLINER" for area in screen.areas):
        _mark_workspace_layout_version(window)
        callback(True)
        return True
    if runtime.outliner_busy:
        return False
    main, browser = _split_screen_areas(screen)
    if main is None or browser is None or main.height < 180:
        callback(False)
        return True

    runtime.outliner_token += 1
    token = runtime.outliner_token
    runtime.outliner_busy = True
    region = _pick_region(main)

    def _alive():
        if not runtime.installed or token != runtime.outliner_token or not runtime.outliner_busy:
            return False
        return True

    def _fail():
        if not _alive():
            return None
        runtime.outliner_busy = False
        callback(False)
        return None

    try:
        with bpy.context.temp_override(
            window=window, screen=screen, area=main, region=region,
        ):
            bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.28)
    except Exception as exc:
        _log_exception("add_outliner_split", exc)
        runtime.outliner_busy = False
        callback(False)
        return True

    def _convert(attempts=0):
        if not _alive():
            return None
        w = _get_window()
        if w is None or w.screen is None or not _workspace_is_parts(w.workspace):
            runtime.outliner_busy = False
            callback(False)
            return None
        screen_now = w.screen
        if any(area.type == "OUTLINER" for area in screen_now.areas):
            _mark_workspace_layout_version(w)
            runtime.outliner_busy = False
            callback(True)
            return None
        view3d = [
            area for area in screen_now.areas
            if area.type == "VIEW_3D" and area.width > 20 and area.height > 20
        ]
        if len(view3d) >= 3:
            rightmost = max(view3d, key=lambda area: area.x)
            lefts = [area for area in view3d if area.x < rightmost.x]
            if len(lefts) >= 2:
                bottom = min(lefts, key=lambda area: area.y)
                try:
                    bottom.type = "OUTLINER"
                except Exception as exc:
                    _log_exception("convert_outliner", exc)
                    _fail()
                    return None
                _confirm(0)
                return None
        if attempts < 24:
            bpy.app.timers.register(
                lambda: _convert(attempts + 1), first_interval=0.12,
            )
        else:
            _fail()
        return None

    def _confirm(attempts=0):
        if not _alive():
            return None
        w = _get_window()
        if w is None or w.screen is None:
            _fail()
            return None
        if not _workspace_is_parts(w.workspace):
            runtime.outliner_busy = False
            callback(False)
            return None
        screen_now = w.screen
        has_outliner = any(area.type == "OUTLINER" for area in screen_now.areas)
        view3d = [area for area in screen_now.areas if area.type == "VIEW_3D"]
        if has_outliner and len(view3d) >= 2:
            _mark_workspace_layout_version(w)
            runtime.outliner_busy = False
            callback(True)
            return None
        if attempts < 16:
            bpy.app.timers.register(
                lambda: _confirm(attempts + 1), first_interval=0.1,
            )
        else:
            _fail()
        return None

    # The screen layout may be rebuilt after the split operator returns.
    bpy.app.timers.register(lambda: _convert(0), first_interval=0.15)
    return True


def _is_timeline_area(area):
    if area is None or area.type != "DOPESHEET_EDITOR":
        return False
    try:
        return area.spaces.active.mode == "TIMELINE"
    except Exception:
        return False


def _layout_is_ready(window):
    """Return True when the workspace has the 1.2+ five-area layout."""
    if window is None or getattr(window, "screen", None) is None:
        return False
    if not _workspace_is_parts(window.workspace):
        return False
    try:
        version = int(window.workspace.get(WS_LAYOUT_VERSION_KEY, 0) or 0)
    except Exception:
        version = 0
    if version < WS_LAYOUT_VERSION:
        return False
    screen = window.screen
    main, browser = _split_screen_areas(screen)
    if main is None or browser is None:
        return False
    has_outliner = any(area.type == "OUTLINER" for area in screen.areas)
    has_properties = any(area.type == "PROPERTIES" for area in screen.areas)
    has_timeline = any(_is_timeline_area(area) for area in screen.areas)
    return has_outliner and has_properties and has_timeline


def _layout_capture_view(area):
    """Remember the main assembly view before an async layout rebuild."""
    if area is None:
        return None
    try:
        r3d = area.spaces.active.region_3d
        if r3d is None:
            return None
        return {
            "width": float(area.width),
            "height": float(area.height),
            "location": r3d.view_location.copy(),
            "rotation": r3d.view_rotation.copy(),
            "distance": float(r3d.view_distance),
            "perspective": str(r3d.view_perspective),
        }
    except Exception:
        return None


def _layout_restore_view(area, state):
    if area is None or not state:
        return
    try:
        r3d = area.spaces.active.region_3d
        if r3d is None:
            return
        r3d.view_location = state["location"]
        r3d.view_rotation = state["rotation"]
        r3d.view_distance = float(state["distance"])
        r3d.view_perspective = state["perspective"]
        try:
            r3d.update()
        except Exception:
            pass
    except Exception:
        pass


def _start_layout_build(window, callback=None):
    """Rebuild the active parts workspace into the five-area layout.

    *callback(success)* runs once the layout has been rebuilt (or failed).
    Returns False when a layout job is already running and the caller should
    retry later.
    """
    if runtime.outliner_busy:
        return False
    if window is None or getattr(window, "screen", None) is None:
        if callback is not None:
            callback(False)
        return True
    if not _workspace_is_parts(window.workspace):
        if callback is not None:
            callback(False)
        return True
    if callback is None:
        def callback(_ok):
            return None

    try:
        ws_ptr = window.workspace.as_pointer()
    except Exception:
        callback(False)
        return True

    sample_main, _sample_browser = _split_screen_areas(window.screen)
    main_view = _layout_capture_view(sample_main)

    runtime.outliner_token += 1
    token = runtime.outliner_token
    runtime.outliner_busy = True

    def schedule(fn, delay, *args):
        def _wrapper():
            if (not runtime.installed or not runtime.outliner_busy
                    or token != runtime.outliner_token):
                return None
            try:
                fn(*args)
            except Exception as exc:
                _log_exception("layout_build", exc)
                fail("零件工作台布局构建失败")
            return None
        try:
            bpy.app.timers.register(_wrapper, first_interval=max(0.02, float(delay)))
        except Exception as exc:
            _log_exception("layout_schedule", exc)
            fail("无法调度零件工作台布局构建")

    def guard():
        if (not runtime.installed or not runtime.outliner_busy
                or token != runtime.outliner_token):
            return None
        w = _get_window()
        if w is None or getattr(w, "screen", None) is None:
            cancel()
            return None
        try:
            if w.workspace is None or w.workspace.as_pointer() != ws_ptr:
                cancel()
                return None
        except Exception:
            cancel()
            return None
        return w

    def cancel():
        if token == runtime.outliner_token and runtime.outliner_busy:
            runtime.outliner_busy = False
            runtime.outliner_token += 1
            runtime.setup_busy = False
            runtime.setup_stage = None
            runtime.watch_workspace_ptr = None
            try:
                callback(False)
            except Exception as exc:
                _log_exception("layout_cancel_callback", exc)
        return None

    def fail(message):
        if token != runtime.outliner_token or not runtime.outliner_busy:
            return None
        runtime.outliner_busy = False
        runtime.outliner_token += 1
        try:
            runtime.watch_workspace_ptr = ws_ptr
        except Exception:
            pass
        toast(message, warn=True)
        try:
            callback(False)
        except Exception as exc:
            _log_exception("layout_failure_callback", exc)
        return None

    def finish():
        w = guard()
        if w is None:
            return None
        try:
            new_main, _new_browser = _split_screen_areas(w.screen)
            _layout_restore_view(new_main, main_view)
        except Exception:
            pass
        _mark_workspace_layout_version(w)
        runtime.outliner_busy = False
        runtime.outliner_token += 1
        try:
            runtime.watch_workspace_ptr = ws_ptr
        except Exception:
            pass
        tag_redraw()
        try:
            callback(True)
        except Exception as exc:
            _log_exception("layout_success_callback", exc)
        return None

    def close_extra(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) <= 1:
            schedule(make_single, 0.2)
            return None
        survivor = max(areas, key=lambda a: (a.width * a.height))
        victims = [a for a in areas if a.as_pointer() != survivor.as_pointer()]
        victim = min(victims, key=lambda a: (a.width * a.height))
        if not _close_area(victim):
            if attempts < 20:
                schedule(close_extra, 0.2, attempts + 1)
            else:
                fail("无法整理零件工作台布局")
            return None
        schedule(close_extra, 0.18)
        return None

    def make_single(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) != 1:
            if len(areas) > 1:
                schedule(close_extra, 0.15)
            elif attempts < 20:
                schedule(make_single, 0.15, attempts + 1)
            else:
                fail("无法整理零件工作台布局")
            return None
        area = areas[0]
        if area.type != "VIEW_3D":
            try:
                area.type = "VIEW_3D"
            except Exception:
                if attempts < 20:
                    schedule(make_single, 0.2, attempts + 1)
                else:
                    fail("无法创建 3D 视图")
                return None
            schedule(make_single, 0.2, 0)
            return None
        if _find_region(area, "WINDOW") is None:
            if attempts < 20:
                schedule(make_single, 0.15, attempts + 1)
            else:
                fail("无法创建 3D 视图")
            return None
        schedule(split_root, 0.12)
        return None

    def split_root(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) != 1:
            if attempts < 30:
                schedule(split_root, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        area = areas[0]
        region = _find_region(area, "WINDOW")
        if area.type != "VIEW_3D" or region is None:
            if attempts < 20:
                schedule(make_single, 0.15, 0)
            else:
                fail("无法创建 3D 视图")
            return None
        try:
            with bpy.context.temp_override(
                window=w, screen=w.screen, area=area, region=region,
            ):
                result = bpy.ops.screen.area_split(direction="VERTICAL", factor=0.81)
        except Exception as exc:
            _log_exception("layout_split_root", exc)
            if attempts < 20:
                schedule(split_root, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        if "FINISHED" not in result:
            if attempts < 20:
                schedule(split_root, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        schedule(split_right, 0.3)
        return None

    def split_right(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) < 2:
            if attempts < 30:
                schedule(split_right, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        right = max(areas, key=lambda a: a.x)
        region = _find_region(right, "WINDOW")
        if right.type != "VIEW_3D" or region is None:
            if attempts < 30:
                schedule(split_right, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        try:
            with bpy.context.temp_override(
                window=w, screen=w.screen, area=right, region=region,
            ):
                result = bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.45)
        except Exception as exc:
            _log_exception("layout_split_right", exc)
            if attempts < 20:
                schedule(split_right, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        if "FINISHED" not in result:
            if attempts < 20:
                schedule(split_right, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        schedule(split_left, 0.3)
        return None

    def split_left(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) < 3:
            if attempts < 30:
                schedule(split_left, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        left = min(areas, key=lambda a: a.x)
        region = _find_region(left, "WINDOW")
        if left.type != "VIEW_3D" or region is None:
            if attempts < 30:
                schedule(split_left, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        try:
            with bpy.context.temp_override(
                window=w, screen=w.screen, area=left, region=region,
            ):
                result = bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.18)
        except Exception as exc:
            _log_exception("layout_split_left", exc)
            if attempts < 20:
                schedule(split_left, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        if "FINISHED" not in result:
            if attempts < 20:
                schedule(split_left, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        schedule(split_left_top, 0.3)
        return None

    def split_left_top(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) < 4:
            if attempts < 30:
                schedule(split_left_top, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        left_x = min(a.x for a in areas)
        lefts = [a for a in areas if a.x == left_x]
        top = max(lefts, key=lambda a: a.y) if lefts else None
        region = _find_region(top, "WINDOW") if top is not None else None
        if top is None or top.type != "VIEW_3D" or region is None:
            if attempts < 30:
                schedule(split_left_top, 0.12, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        try:
            with bpy.context.temp_override(
                window=w, screen=w.screen, area=top, region=region,
            ):
                result = bpy.ops.screen.area_split(direction="VERTICAL", factor=0.55)
        except Exception as exc:
            _log_exception("layout_split_left_top", exc)
            if attempts < 20:
                schedule(split_left_top, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        if "FINISHED" not in result:
            if attempts < 20:
                schedule(split_left_top, 0.15, attempts + 1)
            else:
                fail("无法分割零件工作台窗口")
            return None
        schedule(convert_areas, 0.3)
        return None

    def convert_areas(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        if len(areas) < 5:
            if attempts < 30:
                schedule(convert_areas, 0.12, attempts + 1)
            else:
                fail("零件工作台布局创建失败")
            return None
        right_x = max(a.x for a in areas)
        right_areas = [a for a in areas if a.x == right_x]
        right_areas.sort(key=lambda a: a.y)
        if len(right_areas) < 2:
            fail("零件工作台布局创建失败")
            return None
        left_x = min(a.x for a in areas)
        left_areas = [a for a in areas if a.x == left_x]
        left_areas.sort(key=lambda a: a.y)
        if not left_areas:
            fail("零件工作台布局创建失败")
            return None
        timeline = left_areas[0]
        try:
            right_areas[0].type = "PROPERTIES"
            right_areas[-1].type = "OUTLINER"
            timeline.type = "DOPESHEET_EDITOR"
        except Exception as exc:
            _log_exception("layout_convert_areas", exc)
            fail("零件工作台布局创建失败")
            return None
        schedule(set_editor_options, 0.35)
        return None

    def set_editor_options(attempts=0):
        w = guard()
        if w is None:
            return None
        areas = list(w.screen.areas)
        timeline = next((a for a in areas if a.type == "DOPESHEET_EDITOR"), None)
        properties = next((a for a in areas if a.type == "PROPERTIES"), None)
        if timeline is None or properties is None:
            if attempts < 30:
                schedule(set_editor_options, 0.12, attempts + 1)
            else:
                fail("零件工作台布局创建失败")
            return None
        try:
            if timeline.spaces.active.mode != "TIMELINE":
                timeline.spaces.active.mode = "TIMELINE"
        except Exception as exc:
            _log_exception("layout_editor_options", exc)
            if attempts < 30:
                schedule(set_editor_options, 0.12, attempts + 1)
            else:
                fail("零件工作台布局创建失败")
            return None
        finish()
        return None

    close_extra(0)
    return True


def _activate_new_workspace(name, attempts=0):
    window = _get_window()
    if window is None:
        if attempts < 30:
            _schedule(_activate_new_workspace, 0.15, name, attempts + 1)
        else:
            _setup_fail("无法激活新的工作区")
        return
    workspace = bpy.data.workspaces.get(name)
    if workspace is None:
        _setup_fail("创建零件工作台失败")
        return
    try:
        active = window.workspace
    except Exception:
        active = None
    if active is None or active.as_pointer() != workspace.as_pointer():
        try:
            window.workspace = workspace
        except Exception:
            if attempts < 30:
                _schedule(_activate_new_workspace, 0.15, name, attempts + 1)
            else:
                _setup_fail("无法切换到零件工作台")
            return
        _schedule(_mark_and_clean, 0.25, name, 0)
        return
    _mark_and_clean(name, 0)


def _mark_and_clean(name, attempts=0):
    window = _get_window()
    if window is None:
        if attempts < 30:
            _schedule(_mark_and_clean, 0.15, name, attempts + 1)
        else:
            _setup_fail("无法访问窗口")
        return
    workspace = window.workspace
    if workspace is None:
        _setup_fail("无法访问工作区")
        return
    try:
        workspace[WS_MARKER] = True
        workspace[WS_LAYOUT_VERSION_KEY] = 0
    except Exception:
        _setup_fail("无法标记零件工作台")
        return
    _rename_to_parts_workspace(workspace)

    def _layout_done(ok):
        if ok:
            _finalize_workspace(True)
        else:
            _setup_fail("无法创建零件工作台布局")

    started = _start_layout_build(window, _layout_done)
    if not started:
        _schedule(_mark_and_clean, 0.15, name, attempts + 1)


def _close_extra_areas(marker_attempt=0):
    window = _get_window()
    if window is None:
        _setup_fail("无法访问窗口")
        return
    screen = window.screen
    if screen is None:
        _setup_fail("无法访问屏幕")
        return
    areas = [a for a in screen.areas]
    if len(areas) <= 1:
        _prepare_single_area(0)
        return
    areas.sort(key=lambda a: a.width * a.height, reverse=True)
    # Keep the largest area and close all others.
    victim = areas[-1]
    if not _close_area(victim):
        _setup_fail("无法整理零件工作台布局")
        return
    _schedule(_close_extra_areas, 0.22, marker_attempt + 1)


def _prepare_single_area(attempts):
    window = _get_window()
    if window is None:
        _setup_fail("无法访问窗口")
        return
    screen = window.screen
    if screen is None or len(screen.areas) == 0:
        _setup_fail("工作区没有可用区域")
        return
    area = screen.areas[0]
    if area.type != "VIEW_3D":
        try:
            area.type = "VIEW_3D"
        except Exception:
            _setup_fail("无法创建 3D 视图")
            return
    region = _find_region(area, "WINDOW")
    if region is None:
        if attempts < 20:
            _schedule(_prepare_single_area, 0.15, attempts + 1)
        else:
            _setup_fail("无法创建 3D 视图")
        return
    try:
        with bpy.context.temp_override(window=window, screen=screen, area=area, region=region):
            bpy.ops.screen.area_split(direction="VERTICAL", factor=0.62)
    except Exception as exc:
        _log_exception("split_workspace", exc)
        _setup_fail("无法分割零件工作台窗口")
        return
    _schedule(_wait_for_split, 0.25, 0)


def _wait_for_split(attempts=0):
    window = _get_window()
    if window is None:
        _setup_fail("无法访问窗口")
        return
    areas = [
        a for a in window.screen.areas
        if a.type == "VIEW_3D" and a.width > 20 and a.height > 20
    ]
    if len(areas) >= 2:
        # Add the Outliner below the assembly view before finalizing.
        started = _add_outliner_area(window, lambda _ok: _finalize_workspace(True))
        if started:
            return
        if attempts < 20:
            _schedule(_wait_for_split, 0.15, attempts + 1)
        else:
            _setup_fail("工作区大纲视图创建失败")
        return
    if attempts < 20:
        _schedule(_wait_for_split, 0.15, attempts + 1)
    else:
        _setup_fail("工作区布局分割失败")


def _finalize_workspace(initial=False):
    window = _get_window()
    if window is None:
        _setup_fail("无法访问窗口")
        return
    if not _workspace_is_parts(window.workspace):
        # The user switched away while the layout was being assembled.
        runtime.setup_busy = False
        runtime.setup_stage = None
        return
    scene = _get_scene(window)
    if scene is None:
        _setup_fail("无法访问场景")
        return
    try:
        core.normalize_scene(scene)
        core.ensure_library(scene)
        _prepare_workbench_scene(window, migrate=True)
        if initial:
            runtime.scroll = 0.0
            runtime.hover_id = None
            runtime.hover_control = None
            runtime.menu = None
        _apply_workspace_chrome(window, initial=initial)
        active = core.get_active_part(scene) if core.get_mode(scene) == core.MODE_EDIT else None
        if active is not None:
            try:
                _placement_enter_edit(scene, active)
            except Exception as exc:
                _log_exception("placement_enter_edit", exc)
            refresh_edit_isolation(active, frame=False)
        thumbnails.sync_scene(scene)
        runtime.setup_busy = False
        runtime.setup_stage = None
        runtime.setup_token += 1
        _ensure_modal(window)
        tag_redraw()
        _run_pending_action()
    except Exception as exc:
        _log_exception("finalize_workspace", exc)
        runtime.setup_busy = False
        runtime.setup_stage = None
        toast("初始化零件工作台失败", warn=True)


def _run_pending_action():
    action = runtime.pending_action
    if not action:
        return
    runtime.pending_action = None
    if isinstance(action, tuple) and len(action) == 2 and action[0] == "edit":
        _schedule(_invoke_pending_edit, 0.12, action[1], use_setup_token=False)


def _invoke_pending_edit(part_id_value):
    if not runtime.installed:
        return
    part = core.find_part_anywhere(part_id_value)
    if part is None:
        return
    _call_operator("enter_edit", part_id=part_id_value)


def request_open_workspace(window=None, then=None):
    """Switch to or create the dedicated workspace.  May complete asynchronously."""
    window = window or _get_window()
    if window is None:
        return False
    if then:
        runtime.pending_action = then
    workspace = _find_parts_workspace()
    if workspace is not None:
        try:
            if window.workspace.as_pointer() != workspace.as_pointer():
                window.workspace = workspace
                try:
                    runtime.watch_workspace_ptr = workspace.as_pointer()
                except Exception:
                    pass
                # Context is temporarily invalid right after switching.
                _schedule(_after_workspace_switch, 0.25, use_setup_token=False)
            else:
                _after_workspace_switch()
        except Exception as exc:
            _log_exception("request_open_workspace", exc)
            return False
        return True

    if runtime.setup_busy:
        return False

    runtime.setup_busy = True
    runtime.setup_token += 1
    runtime.setup_stage = "duplicate"
    before_names = {ws.name for ws in bpy.data.workspaces}
    current_area = None
    try:
        screen = window.screen
        current_area = bpy.context.area if bpy.context.area is not None else (screen.areas[0] if screen and screen.areas else None)
        region = _pick_region(current_area) if current_area is not None else None
        if current_area is None or region is None:
            raise RuntimeError("没有可用的编辑区域")
        with bpy.context.temp_override(window=window, screen=screen, area=current_area, region=region):
            result = bpy.ops.workspace.duplicate()
        if "FINISHED" not in result:
            raise RuntimeError("workspace.duplicate 未完成")
    except Exception as exc:
        _log_exception("duplicate_workspace", exc)
        _setup_fail("无法创建零件工作台")
        return False

    new_names = [ws.name for ws in bpy.data.workspaces if ws.name not in before_names]
    chosen = None
    if new_names:
        chosen = new_names[-1]
    else:
        # Fall back to the workspace Blender activates next; retry a look-up.
        try:
            for ws in bpy.data.workspaces:
                if ws.name not in before_names:
                    chosen = ws.name
        except Exception:
            pass
    if chosen is None:
        _setup_fail("无法创建零件工作台")
        return False
    _schedule(_activate_new_workspace, 0.15, chosen, 0)
    return True


def _finish_parts_activation(window, initial=False, reset=True):
    """Final synchronization after the parts workspace is active and complete."""
    if window is None or not _workspace_is_parts(getattr(window, "workspace", None)):
        runtime.setup_busy = False
        runtime.setup_stage = None
        return
    scene = _get_scene(window)
    if scene is not None:
        try:
            _prepare_workbench_scene(window, migrate=True)
        except Exception as exc:
            _log_exception("finish_parts_scene", exc)
    if reset:
        runtime.scroll = 0.0
        runtime.menu = None
        runtime.hover_id = None
        runtime.hover_control = None
        runtime.hover_menu_item = -1
        runtime.tooltip = None
        runtime.drag = None
        _invalidate_highlight()
    if scene is not None:
        _apply_workspace_chrome(window, initial=initial)
        active = core.get_active_part(scene) if core.get_mode(scene) == core.MODE_EDIT else None
        if active is not None:
            try:
                _placement_enter_edit(scene, active)
            except Exception as exc:
                _log_exception("placement_enter_edit", exc)
            refresh_edit_isolation(active, frame=False)
        thumbnails.sync_scene(scene)
    runtime.setup_busy = False
    runtime.setup_stage = None
    try:
        runtime.watch_workspace_ptr = (
            window.workspace.as_pointer()
            if window is not None and getattr(window, "workspace", None) is not None else None
        )
    except Exception:
        pass
    _ensure_modal(window)
    tag_redraw()
    _run_pending_action()


def _after_workspace_switch(attempts=0):
    window = _get_window()
    if window is None:
        if attempts < 30:
            _schedule(_after_workspace_switch, 0.15, attempts + 1, use_setup_token=False)
        return
    if not _workspace_is_parts(window.workspace):
        if attempts < 30:
            _schedule(_after_workspace_switch, 0.15, attempts + 1, use_setup_token=False)
        else:
            toast("切换零件工作台失败", warn=True)
        return
    runtime.setup_busy = False
    runtime.setup_stage = None
    screen = window.screen
    if screen is None:
        toast("无法访问零件工作台布局", warn=True)
        return
    if not _layout_is_ready(window):
        if runtime.outliner_busy:
            if attempts < 80:
                _schedule(_after_workspace_switch, 0.15, attempts + 1, use_setup_token=False)
            return

        def _layout_done(ok):
            if ok:
                _finish_parts_activation(window)

        started = _start_layout_build(window, _layout_done)
        if started:
            return
        if attempts < 80:
            _schedule(_after_workspace_switch, 0.15, attempts + 1, use_setup_token=False)
        return
    _mark_workspace_layout_version(window)
    _finish_parts_activation(window)


# ---------------------------------------------------------------------------
# Modal start / lifecycle
# ---------------------------------------------------------------------------

def _ensure_modal(window=None):
    window = window or _get_window()
    if window is None or not runtime.installed:
        return False
    if runtime.dialog_open:
        return False
    if _is_modal_running(window):
        runtime.modal_active = True
        return True
    area = None
    region = None
    try:
        screen = window.screen
        if screen is not None and screen.areas:
            area = bpy.context.area if bpy.context.area is not None else screen.areas[0]
            # Prefer the viewport area when available.
            for candidate in screen.areas:
                if candidate.type == "VIEW_3D":
                    area = candidate
                    break
            region = _pick_region(area)
    except Exception:
        pass
    if area is None or region is None:
        return False
    try:
        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
            result = bpy.ops.parts_workbench.overlay_modal("INVOKE_DEFAULT")
        runtime.modal_active = True
        return True
    except Exception as exc:
        _log_exception("ensure_modal", exc)
        return False


def _is_modal_running(window):
    try:
        for operator in window.modal_operators:
            try:
                name = operator.bl_idname
            except Exception:
                name = ""
            if name in _modal_operator_names():
                return True
    except Exception:
        pass
    return False


def _watchdog(seq):
    if not runtime.installed or seq != runtime.watch_token:
        return None
    try:
        window = _get_window()
        if window is not None and not runtime.loading:
            workspace = getattr(window, "workspace", None)
            ptr = workspace.as_pointer() if workspace is not None else None
            if ptr != runtime.watch_workspace_ptr:
                runtime.watch_workspace_ptr = ptr
                if (_workspace_is_parts(workspace) and not runtime.setup_busy
                        and not runtime.outliner_busy and not runtime.dialog_open
                        and not _foreign_modal_running(window)):
                    _schedule(_after_workspace_switch, 0.05, 0, use_setup_token=False)
            if (not runtime.setup_busy and not runtime.outliner_busy
                    and not runtime.dialog_open and not _foreign_modal_running(window)):
                _enforce_part_visibility_policy(window)
            if (_workspace_is_parts(workspace) and not runtime.setup_busy
                    and not runtime.outliner_busy and not runtime.dialog_open
                    and not _foreign_modal_running(window)):
                if _sanitize_assembly_selection(window):
                    tag_redraw()
                _enforce_assembly_constraints(window)
    except Exception as exc:
        _log_exception("watchdog", exc)
    return 0.35


def _startup_timer(attempt=0):
    if not runtime.installed:
        return None
    window = _get_window()
    if window is not None:
        # Also handles the case where the add-on is enabled while a file with
        # an existing parts workspace is already open.
        _after_load_timer(0)
        return None
    if attempt < 20:
        bpy.app.timers.register(lambda: _startup_timer(attempt + 1), first_interval=0.4)
    return None


def _after_load_timer(attempt=0):
    if not runtime.installed:
        return None
    window = _get_window()
    if window is None:
        if attempt < 20:
            bpy.app.timers.register(lambda: _after_load_timer(attempt + 1), first_interval=0.3)
        return None
    runtime.modal_active = False
    runtime.loading = False
    try:
        runtime.watch_workspace_ptr = (
            window.workspace.as_pointer()
            if getattr(window, "workspace", None) is not None else None
        )
    except Exception:
        runtime.watch_workspace_ptr = None
    runtime.dialog_open = False
    runtime.dialog_token += 1
    runtime.setup_busy = False
    runtime.setup_token += 1
    runtime.outliner_busy = False
    runtime.outliner_token += 1
    runtime.scroll = 0.0
    runtime.cursor = None
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.hover_menu_item = -1
    runtime.tooltip = None
    runtime.menu = None
    runtime.drag = None
    runtime.pending_action = None
    _placement_reset_runtime()
    runtime.gpu_textures.clear()
    runtime.gpu_mode_textures.clear()
    _invalidate_highlight()
    scene = _get_scene(window)
    thumbnails.reset_session()
    if scene is not None:
        core.normalize_scene(scene)
        if _workspace_is_parts(window.workspace):
            _after_workspace_switch(0)
            return None
        try:
            _prepare_workbench_scene(window, migrate=True)
        except Exception as exc:
            _log_exception("after_load_scene", exc)
        thumbnails.sync_scene(scene)
    _ensure_modal(window)
    tag_redraw()
    return None


# ---------------------------------------------------------------------------
# Install / uninstall
# ---------------------------------------------------------------------------

def install():
    if runtime.installed:
        return
    runtime.installed = True
    runtime.modal_active = False
    runtime.draw_error_seen.clear()
    _placement_reset_runtime()
    gfx.load_font()
    try:
        handle = bpy.types.SpaceView3D.draw_handler_add(_draw_post_pixel, (runtime,), "WINDOW", "POST_PIXEL")
        runtime.draw_handles.append(handle)
        handle = bpy.types.SpaceView3D.draw_handler_add(_draw_post_view, (runtime,), "WINDOW", "POST_VIEW")
        runtime.draw_handles.append(handle)
    except Exception as exc:
        print(f"[Parts Workbench] Could not register draw handlers: {exc!r}")
    thumbnails.setup()
    thumbnails.set_change_callback(on_thumbnails_changed)
    runtime.loading = False
    runtime.watch_token += 1
    watch_token = runtime.watch_token
    try:
        window = _get_window()
        runtime.watch_workspace_ptr = (
            window.workspace.as_pointer()
            if window is not None and getattr(window, "workspace", None) is not None else None
        )
    except Exception:
        runtime.watch_workspace_ptr = None
    try:
        bpy.app.timers.register(lambda: _startup_timer(0), first_interval=0.4)
    except Exception:
        pass
    try:
        bpy.app.timers.register(
            lambda token=watch_token: _watchdog(token), first_interval=1.0, persistent=True,
        )
    except Exception:
        pass
    try:
        bpy.app.timers.register(
            lambda token=watch_token: _placement_watch(token), first_interval=0.1, persistent=True,
        )
    except Exception:
        pass


def uninstall():
    global runtime
    try:
        if runtime.placement_part_id and runtime.placement_scene is not None:
            part = core.get_part(runtime.placement_scene, runtime.placement_part_id)
            if part is not None:
                _placement_restore_base(runtime.placement_scene, part)
    except Exception as exc:
        _log_exception("placement_uninstall_restore", exc)
    _placement_reset_runtime()
    runtime.installed = False
    runtime.setup_token += 1
    runtime.setup_busy = False
    runtime.watch_token += 1
    runtime.watch_workspace_ptr = None
    runtime.loading = False
    runtime.pending_action = None
    runtime.toast_seq += 1
    try:
        if _is_modal_running(_get_window()):
            # The modal will cancel itself when the operator class is unregistered.
            pass
    except Exception:
        pass
    for handle in runtime.draw_handles:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(handle, "WINDOW")
        except Exception:
            pass
    runtime.draw_handles.clear()
    thumbnails.set_change_callback(None)
    thumbnails.shutdown()
    runtime.gpu_textures.clear()
    runtime.gpu_mode_textures.clear()
    _invalidate_highlight()
    runtime.modal_active = False
    runtime.dialog_open = False
    runtime.dialog_token += 1
    runtime.hover_id = None
    runtime.hover_control = None
    runtime.menu = None
    runtime.cursor = None
    runtime.tooltip = None
    gfx.unload_font()


# ---------------------------------------------------------------------------
# Native operator / handler glue (kept here to avoid circular imports)
# ---------------------------------------------------------------------------

@bpy.app.handlers.persistent
def on_load_post(*args):
    if not runtime.installed:
        return
    _placement_reset_runtime()
    runtime.loading = True
    try:
        # Timers created while a file is loading are discarded when loading
        # finishes unless they are marked persistent.
        bpy.app.timers.register(lambda: _after_load_timer(0), first_interval=0.2, persistent=True)
    except Exception:
        pass


def on_undo_post(*args):
    # Mode/state may have changed; let the next redraw show the data's state.
    tag_redraw()


@bpy.app.handlers.persistent
def on_save_pre(*args):
    if not runtime.installed:
        return
    try:
        _placement_suspend_for_save()
    except Exception as exc:
        _log_exception("on_save_pre", exc)


@bpy.app.handlers.persistent
def on_save_post(*args):
    if not runtime.installed:
        return
    try:
        _placement_restore_after_save()
    except Exception as exc:
        _log_exception("on_save_post", exc)

