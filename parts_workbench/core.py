# SPDX-License-Identifier: GPL-3.0-or-later
"""Data model for Parts Workbench.

A *part* is a Blender collection carrying a handful of custom properties.
All parts live below a library collection, which makes the data survive
save/load without any external database.
"""

from __future__ import annotations

import json
import math
import uuid

import bmesh
import bpy
from mathutils import Matrix, Quaternion, Vector

# ---------------------------------------------------------------------------
# Custom property keys / constants
# ---------------------------------------------------------------------------

LIBRARY_NAME = "零件库"
BOOL_LIBRARY_NAME = "布尔库"
KEY_LIBRARY = "parts_workbench_library"
KEY_BOOL_LIBRARY = "parts_workbench_bool_library"
KEY_IS_BOOL_COLLECTION = "parts_workbench_bool_collection"
KEY_BOOL_PART = "parts_workbench_bool_part"
KEY_BOOL_OBJECT = "parts_workbench_bool_object"
KEY_IS_PART = "parts_workbench_is_part"
KEY_PART_ID = "parts_workbench_part_id"
KEY_ORDER = "parts_workbench_order"
KEY_THUMB_REV = "parts_workbench_thumb_rev"
KEY_THUMB_PATH = "parts_workbench_thumb_path"
KEY_ASSEMBLY = "parts_workbench_assembly"
KEY_INSTANCE_PART = "parts_workbench_instance_part"
KEY_PLACEMENT_MODES = "parts_workbench_placement_modes"
KEY_ACTIVE_PLACEMENT_MODE = "parts_workbench_active_placement_mode"

ASSEMBLY_NAME = "装配"
SCENE_SCHEMA = "parts_workbench_schema"
SCHEMA_VERSION = 4
PLACEMENT_DEFAULT_NAME = "默认"

SCENE_ACTIVE = "parts_workbench_active_id"
SCENE_MODE = "parts_workbench_mode"
SCENE_NAME_COUNTER = "parts_workbench_name_counter"
SCENE_ORDER_COUNTER = "parts_workbench_order_counter"

WS_MARKER = "parts_workbench_ws"
WS_NAME = "零件工作台"

MODE_BROWSE = "BROWSE"
MODE_EDIT = "EDIT"

PRIMITIVE_LABELS = {
    "CUBE": "立方体",
    "CYLINDER": "圆柱体",
    "SPHERE": "UV 球",
    "CONE": "圆锥",
    "TORUS": "圆环",
    "PLANE": "平面",
}
PRIMITIVE_ORDER = ("CUBE", "CYLINDER", "SPHERE", "CONE", "TORUS", "PLANE")

MODIFIER_LABELS = {
    "BEVEL": "倒角",
    "SUBSURF": "表面细分",
    "SOLIDIFY": "实体化",
    "MIRROR": "镜像",
    "ARRAY": "阵列",
    "WEIGHTED_NORMAL": "加权法线",
}
MODIFIER_ORDER = ("BEVEL", "SUBSURF", "SOLIDIFY", "MIRROR", "ARRAY", "WEIGHTED_NORMAL")

DEFAULT_MATERIAL_NAME = "零件默认材质"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _uid() -> str:
    return uuid.uuid4().hex


def _bool_collection_name(part_name):
    """Stable, length-safe collection name for a part's Boolean helpers."""
    candidate = f"布尔·{part_name or ''}"
    data = candidate.encode("utf-8", "replace")
    while len(data) > 63 and candidate:
        candidate = candidate[:-1]
        data = candidate.encode("utf-8", "replace")
    return candidate or "布尔"


def is_part(coll) -> bool:
    return bool(coll and coll.get(KEY_IS_PART))


def part_id(coll) -> str:
    return str(coll.get(KEY_PART_ID, "")) if coll else ""


def part_label(coll) -> str:
    return coll.name if coll is not None else ""


# ---------------------------------------------------------------------------
# Placement modes (named whole-part orientations)
# ---------------------------------------------------------------------------

def _identity_quaternion():
    return Quaternion((1.0, 0.0, 0.0, 0.0))


def _coerce_rotation(value):
    """Return a normalized quaternion from a Quaternion or [w, x, y, z]."""
    try:
        if isinstance(value, Quaternion):
            q = value.copy()
        elif value is not None and len(value) == 4:
            q = Quaternion((float(value[0]), float(value[1]), float(value[2]), float(value[3])))
        else:
            return _identity_quaternion()
        if q.magnitude < 1e-12:
            return _identity_quaternion()
        return q.normalized()
    except Exception:
        return _identity_quaternion()


def _quat_list(q):
    q = _coerce_rotation(q)
    return [float(q.w), float(q.x), float(q.y), float(q.z)]


def _mode_quat(mode):
    return _coerce_rotation(mode.get("rotation") if isinstance(mode, dict) else None)


def _default_mode(rotation=None, name=None):
    return {
        "id": _uid(),
        "name": (name or PLACEMENT_DEFAULT_NAME)[:64],
        "rotation": _quat_list(rotation if rotation is not None else _identity_quaternion()),
    }


def _parse_placement_modes(raw):
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    modes = []
    seen_ids = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            continue
        mode_id = str(item.get("id", "") or "").strip()
        if not mode_id or mode_id in seen_ids:
            mode_id = _uid()
        seen_ids.add(mode_id)
        name = str(item.get("name", "") or "").strip()
        if not name:
            name = PLACEMENT_DEFAULT_NAME if index == 0 else f"摆放 {index + 1}"
        modes.append({
            "id": mode_id,
            "name": name[:64],
            "rotation": _quat_list(item.get("rotation")),
        })
    return modes


def _write_placement_modes(part, modes):
    part[KEY_PLACEMENT_MODES] = json.dumps(modes, ensure_ascii=False, separators=(",", ":"))


def ensure_placement_modes(part):
    """Ensure a part has at least one valid placement mode and a valid active mode."""
    if part is None:
        return []
    raw = part.get(KEY_PLACEMENT_MODES)
    modes = _parse_placement_modes(raw)
    if not modes:
        modes = [_default_mode()]
    encoded = json.dumps(modes, ensure_ascii=False, separators=(",", ":"))
    changed = raw != encoded
    active_id = str(part.get(KEY_ACTIVE_PLACEMENT_MODE, "") or "")
    ids = [mode["id"] for mode in modes]
    if active_id not in ids:
        active_id = ids[0]
        try:
            part[KEY_ACTIVE_PLACEMENT_MODE] = active_id
        except Exception:
            pass
        changed = True
    if changed:
        try:
            _write_placement_modes(part, modes)
        except Exception:
            pass
    return modes


def placement_modes(part):
    return ensure_placement_modes(part)


def placement_mode_ids(part):
    return [mode["id"] for mode in placement_modes(part)]


def get_placement_mode(part, mode_id):
    for mode in placement_modes(part):
        if mode["id"] == str(mode_id):
            return mode
    return None


def active_placement_mode(part):
    modes = placement_modes(part)
    if not modes:
        return None
    active_id = str(part.get(KEY_ACTIVE_PLACEMENT_MODE, "") or "")
    for mode in modes:
        if mode["id"] == active_id:
            return mode
    return modes[0]


def _next_placement_name(modes):
    used = {str(mode.get("name", "")).casefold() for mode in modes}
    number = max(2, len(modes) + 1)
    while True:
        candidate = f"朝向 {number}"
        if candidate.casefold() not in used:
            return candidate
        number += 1


def _unique_placement_name_for_rename(modes, desired, ignore_id=None):
    base = (desired or "").strip()
    if not base:
        raise ValueError("摆放模式名称不能为空")
    base = base[:64]
    used = {
        str(mode.get("name", "")).casefold()
        for mode in modes
        if mode.get("id") != ignore_id
    }
    if base.casefold() not in used:
        return base
    number = 2
    while True:
        candidate = f"{base} {number}"[:64]
        if candidate.casefold() not in used:
            return candidate
        number += 1


def default_placement_quaternion(part):
    modes = placement_modes(part)
    return _mode_quat(modes[0]) if modes else _identity_quaternion()


def default_placement_euler(part):
    return tuple(default_placement_quaternion(part).to_euler("XYZ"))


def active_placement_quaternion(part):
    mode = active_placement_mode(part)
    return _mode_quat(mode) if mode is not None else _identity_quaternion()


def set_active_placement_mode(part, mode_id):
    modes = placement_modes(part)
    mode_id = str(mode_id or "")
    if not any(mode["id"] == mode_id for mode in modes):
        raise ValueError("找不到这个摆放模式")
    part[KEY_ACTIVE_PLACEMENT_MODE] = mode_id
    return mode_id


def add_placement_mode(part, name=None, rotation=None, activate=True):
    modes = placement_modes(part)
    if rotation is None:
        current = active_placement_mode(part)
        rotation = _mode_quat(current) if current is not None else _identity_quaternion()
    if name:
        mode_name = _unique_placement_name_for_rename(modes, name)
    else:
        mode_name = _next_placement_name(modes)
    mode = _default_mode(rotation=rotation, name=mode_name)
    modes.append(mode)
    _write_placement_modes(part, modes)
    if activate:
        part[KEY_ACTIVE_PLACEMENT_MODE] = mode["id"]
    return dict(mode)


def rename_placement_mode(part, mode_id, new_name):
    modes = placement_modes(part)
    mode_id = str(mode_id or "")
    for index, mode in enumerate(modes):
        if mode["id"] != mode_id:
            continue
        mode["name"] = _unique_placement_name_for_rename(modes, new_name, ignore_id=mode_id)
        _write_placement_modes(part, modes)
        return mode["name"]
    raise ValueError("找不到这个摆放模式")


def set_placement_rotation(part, mode_id, rotation):
    modes = placement_modes(part)
    mode_id = str(mode_id or "")
    q = _coerce_rotation(rotation)
    for mode in modes:
        if mode["id"] != mode_id:
            continue
        mode["rotation"] = _quat_list(q)
        _write_placement_modes(part, modes)
        return _mode_quat(mode)
    raise ValueError("找不到这个摆放模式")


def move_placement_mode(part, mode_id, delta):
    modes = placement_modes(part)
    mode_id = str(mode_id or "")
    index = next((i for i, mode in enumerate(modes) if mode["id"] == mode_id), -1)
    if index < 0:
        raise ValueError("找不到这个摆放模式")
    target = max(0, min(len(modes) - 1, index + int(delta)))
    if target != index:
        mode = modes.pop(index)
        modes.insert(target, mode)
        _write_placement_modes(part, modes)
    return target


def delete_placement_mode(part, mode_id):
    modes = placement_modes(part)
    if len(modes) <= 1:
        raise ValueError("至少需要保留一个摆放模式")
    mode_id = str(mode_id or "")
    index = next((i for i, mode in enumerate(modes) if mode["id"] == mode_id), -1)
    if index < 0:
        raise ValueError("找不到这个摆放模式")
    removed = modes.pop(index)
    _write_placement_modes(part, modes)
    active_id = str(part.get(KEY_ACTIVE_PLACEMENT_MODE, "") or "")
    if active_id == mode_id or active_id not in [mode["id"] for mode in modes]:
        new_index = min(index, len(modes) - 1)
        part[KEY_ACTIVE_PLACEMENT_MODE] = modes[new_index]["id"]
    return removed


def _mirror_placement_quaternion(rotation, axis):
    """Reflect a rotation across an axis through the part origin."""
    axis = str(axis or "").upper()
    if axis not in {"X", "Y", "Z"}:
        return _coerce_rotation(rotation)
    signs = [1.0, 1.0, 1.0]
    signs["XYZ".index(axis)] = -1.0
    reflection = Matrix.Diagonal(signs)
    matrix = reflection @ _coerce_rotation(rotation).to_matrix() @ reflection
    return _coerce_rotation(matrix.to_quaternion())


def copy_placement_modes(source, target, mirror_axis=None):
    """Copy placement modes to a duplicated part, remapping the active mode id."""
    source_modes = placement_modes(source)
    if not source_modes:
        return []
    active_source = active_placement_mode(source)
    active_source_id = active_source["id"] if active_source is not None else ""
    copied = []
    active_target_id = ""
    for mode in source_modes:
        new_id = _uid()
        rotation = _mode_quat(mode)
        if mirror_axis is not None:
            rotation = _mirror_placement_quaternion(rotation, mirror_axis)
        copied.append({
            "id": new_id,
            "name": mode["name"],
            "rotation": _quat_list(rotation),
        })
        if mode["id"] == active_source_id:
            active_target_id = new_id
    _write_placement_modes(target, copied)
    if not active_target_id:
        active_target_id = copied[0]["id"]
    target[KEY_ACTIVE_PLACEMENT_MODE] = active_target_id
    return copied


def _iter_collections(root):
    yield root
    for child in root.children:
        yield from _iter_collections(child)


def find_library(scene):
    """Return the part library collection linked to *scene*, if any."""
    if scene is None:
        return None
    for coll in _iter_collections(scene.collection):
        if coll is scene.collection:
            continue
        if coll.get(KEY_LIBRARY):
            return coll
    return None


def _scene_part_collections(scene):
    if scene is None:
        return []
    return [
        coll for coll in _iter_collections(scene.collection)
        if coll is not scene.collection and is_part(coll)
    ]


def ensure_library(scene):
    """Find or create the library collection and normalise stored properties."""
    root = find_library(scene)
    if root is None:
        root = bpy.data.collections.new(LIBRARY_NAME)
        root[KEY_LIBRARY] = True
        scene.collection.children.link(root)
        # Recover part collections that got moved out of the library.
        for coll in _scene_part_collections(scene):
            if coll is root:
                continue
            for parent in list(coll.users_collection):
                if parent is not root:
                    try:
                        parent.children.unlink(coll)
                    except RuntimeError:
                        pass
            if root not in coll.users_collection:
                root.children.link(coll)
    else:
        try:
            if root.name not in scene.collection.children:
                scene.collection.children.link(root)
        except Exception:
            pass
    normalize_scene(scene)
    return root


def normalize_scene(scene):
    """Repair bookkeeping after loading a file or editing collections by hand."""
    if scene is None:
        return
    root = find_library(scene)
    if root is None:
        return

    try:
        order_counter = int(scene.get(SCENE_ORDER_COUNTER, 0))
    except Exception:
        order_counter = 0
    used_orders = set()
    parts = []
    for coll in list(root.children):
        if not is_part(coll):
            continue
        parts.append(coll)
        if not coll.get(KEY_PART_ID):
            try:
                coll[KEY_PART_ID] = _uid()
            except Exception:
                pass
        try:
            order = int(coll.get(KEY_ORDER, -1))
        except Exception:
            order = -1
        if order < 0 or order in used_orders:
            order_counter += 1
            order = order_counter
            try:
                coll[KEY_ORDER] = order
            except Exception:
                pass
        used_orders.add(order)
        if order_counter < order:
            order_counter = order
        if not coll.get(KEY_THUMB_REV):
            try:
                coll[KEY_THUMB_REV] = 1
            except Exception:
                pass
        if KEY_THUMB_PATH not in coll:
            try:
                coll[KEY_THUMB_PATH] = ""
            except Exception:
                pass
        try:
            ensure_placement_modes(coll)
        except Exception:
            pass

    try:
        scene[SCENE_ORDER_COUNTER] = order_counter
    except Exception:
        pass

    mode = scene.get(SCENE_MODE, MODE_BROWSE)
    active_id = str(scene.get(SCENE_ACTIVE, ""))
    if mode not in (MODE_BROWSE, MODE_EDIT):
        scene[SCENE_MODE] = MODE_BROWSE
    if active_id and get_part(scene, active_id) is None:
        scene[SCENE_ACTIVE] = ""
        active_id = ""
    if mode == MODE_EDIT and not active_id:
        scene[SCENE_MODE] = MODE_BROWSE


# ---------------------------------------------------------------------------
# Assembly, instances and per-view-layer visibility
# ---------------------------------------------------------------------------

def find_assembly(scene):
    """Return the assembly collection for *scene*, if it exists."""
    if scene is None:
        return None
    for coll in _iter_collections(scene.collection):
        if coll is scene.collection:
            continue
        if coll.get(KEY_ASSEMBLY):
            return coll
    return None


def ensure_assembly(scene):
    """Find or create the top-level collection holding placed part instances."""
    if scene is None:
        return None
    assembly = find_assembly(scene)
    if assembly is None:
        assembly = bpy.data.collections.new(ASSEMBLY_NAME)
        assembly[KEY_ASSEMBLY] = True
        scene.collection.children.link(assembly)
        return assembly
    # Keep it at the top level of the scene collection and out of the library.
    try:
        if assembly.name not in scene.collection.children:
            scene.collection.children.link(assembly)
    except Exception:
        pass
    for parent in _iter_collections(scene.collection):
        if parent is scene.collection:
            continue
        try:
            if assembly.name in parent.children:
                parent.children.unlink(assembly)
        except Exception:
            pass
    return assembly


def find_bool_library(scene):
    """Return the top-level Boolean helper library for *scene*, if any."""
    if scene is None:
        return None
    for coll in _iter_collections(scene.collection):
        if coll is scene.collection:
            continue
        if coll.get(KEY_BOOL_LIBRARY):
            return coll
    return None


def ensure_bool_library(scene):
    """Find or create the top-level Boolean helper library."""
    if scene is None:
        return None
    root = find_bool_library(scene)
    if root is None:
        root = bpy.data.collections.new(BOOL_LIBRARY_NAME)
        root[KEY_BOOL_LIBRARY] = True
        scene.collection.children.link(root)
        return root
    try:
        if root.name not in scene.collection.children:
            scene.collection.children.link(root)
    except Exception:
        pass
    for parent in _iter_collections(scene.collection):
        if parent is scene.collection or parent is root:
            continue
        try:
            if root.name in parent.children:
                parent.children.unlink(root)
        except Exception:
            pass
    return root


def _active_view_layer(scene=None, view_layer=None):
    if view_layer is not None:
        return view_layer
    try:
        context_layer = bpy.context.view_layer
        context_scene = bpy.context.scene
        if context_layer is not None and (scene is None or context_scene is scene):
            return context_layer
    except Exception:
        pass
    if scene is not None:
        try:
            if len(scene.view_layers):
                return scene.view_layers[0]
        except Exception:
            pass
    return None


def _find_layer_path(layer_collection, target):
    if layer_collection is None or target is None:
        return None
    if layer_collection.collection == target:
        return [layer_collection]
    for child in layer_collection.children:
        path = _find_layer_path(child, target)
        if path is not None:
            return [layer_collection] + path
    return None


def set_collection_excluded(collection, excluded=True, scene=None, view_layer=None):
    """Hide/show a collection in a view layer, including its parent path.

    Part definitions are normally excluded from the scene so that only assembly
    instances are visible.  While editing a part its collection (and the
    matching Boolean library collection) is temporarily included.
    """
    part = collection
    if part is None:
        return False
    if scene is None:
        try:
            scene = bpy.context.scene
        except Exception:
            scene = None
    layer = _active_view_layer(scene, view_layer)
    if layer is None:
        return False
    try:
        layer.update()
    except Exception:
        pass
    path = _find_layer_path(layer.layer_collection, part)
    if path is None:
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        path = _find_layer_path(layer.layer_collection, part)
    if not path:
        return False
    try:
        if excluded:
            path[-1].exclude = True
        else:
            for item in path:
                if item is not layer.layer_collection:
                    item.exclude = False
        return True
    except Exception:
        return False


def collection_is_excluded(collection, scene=None, view_layer=None):
    part = collection
    if part is None:
        return None
    if scene is None:
        try:
            scene = bpy.context.scene
        except Exception:
            scene = None
    layer = _active_view_layer(scene, view_layer)
    if layer is None:
        return None
    path = _find_layer_path(layer.layer_collection, part)
    if not path:
        return None
    try:
        return bool(path[-1].exclude)
    except Exception:
        return None


def set_part_excluded(part, excluded=True, scene=None, view_layer=None):
    return set_collection_excluded(part, excluded=excluded, scene=scene, view_layer=view_layer)


def part_is_excluded(part, scene=None, view_layer=None):
    return collection_is_excluded(part, scene=scene, view_layer=view_layer)


def is_part_instance(obj):
    try:
        return bool(obj and obj.get(KEY_INSTANCE_PART))
    except Exception:
        return False


def part_instances(scene, part):
    if scene is None or part is None:
        return []
    pid = part_id(part)
    result = []
    for obj in scene.objects:
        try:
            if obj.get(KEY_INSTANCE_PART) and str(obj.get(KEY_INSTANCE_PART)) == pid:
                if obj.instance_type == "COLLECTION" and obj.instance_collection == part:
                    result.append(obj)
        except Exception:
            continue
    result.sort(key=lambda o: o.name.lower())
    return result


def part_instance_count(scene, part):
    return len(part_instances(scene, part))


def sync_part_instance_names(scene, part):
    if scene is None or part is None:
        return
    base = f"实例·{part.name}"
    for obj in part_instances(scene, part):
        try:
            obj.name = base
        except Exception:
            pass


def remove_part_instances(scene, part):
    if scene is None or part is None:
        return
    for obj in list(part_instances(scene, part)):
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            pass


def create_instance(scene, part, location=None, rotation=None, name=None):
    """Create an independent assembly instance of *part* and return its empty.

    The instance is a Collection Instance object.  Moving/rotating it therefore
    never edits the source part objects; edits made to the part definition are
    still reflected automatically in every instance.
    """
    if scene is None or part is None:
        raise ValueError("缺少零件或场景")
    assembly = ensure_assembly(scene)
    if not part_instances(scene, part):
        # Establish a useful pivot (bottom center) before the first placement.
        normalize_part_origin(part, scene)
    pid = part_id(part)
    obj = bpy.data.objects.new(name or f"实例·{part.name}", None)
    obj.instance_type = "COLLECTION"
    obj.instance_collection = part
    try:
        obj[KEY_INSTANCE_PART] = pid
    except Exception:
        pass
    obj.location = Vector(location) if location is not None else Vector((0.0, 0.0, 0.0))
    try:
        if rotation is None:
            rotation = default_placement_euler(part)
        obj.rotation_euler = rotation
        obj.rotation_mode = "XYZ"
    except Exception:
        pass
    obj.scale = (1.0, 1.0, 1.0)
    try:
        obj.lock_scale = (True, True, True)
    except Exception:
        pass
    try:
        obj.empty_display_type = "PLAIN_AXES"
    except Exception:
        pass
    try:
        obj.empty_display_size = 0.12
    except Exception:
        pass
    assembly.objects.link(obj)
    return obj


def migrate_scene(scene):
    """Upgrade a file saved before the assembly-instance architecture."""
    if scene is None:
        return False
    try:
        schema = int(scene.get(SCENE_SCHEMA, 0) or 0)
    except Exception:
        schema = 0
    ensure_library(scene)
    ensure_assembly(scene)
    changed = bool(schema < SCHEMA_VERSION)
    if schema < 2:
        # Old files had part definitions directly in the assembly view.  Preserve
        # that visible arrangement by normalising each definition to a bottom-center
        # pivot and placing one assembly instance at the pivot's former location.
        for part in list_parts(scene):
            if part_instances(scene, part):
                continue
            if not part_objects(part):
                continue
            pivot = normalize_part_origin(part, scene)
            if pivot is None:
                continue
            try:
                create_instance(scene, part, location=pivot)
            except Exception:
                pass
            changed = True
    ensure_bool_library(scene)
    for part in list_parts(scene):
        before = part_bool_collection(scene, part)
        after = ensure_part_bool_collection(scene, part)
        if before is None and after is not None:
            changed = True
        try:
            ensure_placement_modes(part)
        except Exception:
            pass
    if schema < SCHEMA_VERSION:
        try:
            scene[SCENE_SCHEMA] = SCHEMA_VERSION
        except Exception:
            pass
    return changed


def ensure_scene_schema(scene):
    """Ensure new structures exist without re-running the destructive migration."""
    if scene is None:
        return
    ensure_library(scene)
    ensure_assembly(scene)
    try:
        if int(scene.get(SCENE_SCHEMA, 0) or 0) < SCHEMA_VERSION:
            migrate_scene(scene)
        else:
            ensure_bool_collections(scene)
    except Exception:
        pass


def list_parts(scene):
    root = find_library(scene)
    if root is None:
        return []
    parts = [coll for coll in root.children if is_part(coll)]
    parts.sort(key=lambda c: (int(c.get(KEY_ORDER, 0) or 0), c.name))
    return parts


def get_part(scene, part_id_value):
    if not part_id_value:
        return None
    for coll in list_parts(scene):
        if part_id(coll) == part_id_value:
            return coll
    return None


def find_part_anywhere(part_id_value):
    if not part_id_value:
        return None
    for coll in bpy.data.collections:
        if is_part(coll) and part_id(coll) == part_id_value:
            return coll
    return None


def part_from_collection(coll):
    if is_part(coll):
        return coll
    for parent in coll.users_collection:
        if is_part(parent):
            return parent
    return None


def part_objects(part):
    if part is None:
        return []
    return sorted(part.objects, key=lambda o: o.name.lower())


def is_bool_object(obj):
    try:
        return bool(obj is not None and obj.get(KEY_BOOL_OBJECT))
    except Exception:
        return False


def part_bool_collection(scene, part):
    """Return the Boolean helper collection paired with *part*."""
    if scene is None or part is None:
        return None
    pid = part_id(part)
    if not pid:
        return None
    lib = find_bool_library(scene)
    if lib is not None:
        for child in lib.children:
            if (child.get(KEY_IS_BOOL_COLLECTION)
                    and str(child.get(KEY_BOOL_PART, "")) == pid):
                return child
    # Recover a helper collection that was moved elsewhere in the scene.
    for coll in _iter_collections(scene.collection):
        if coll is scene.collection:
            continue
        if (coll.get(KEY_IS_BOOL_COLLECTION)
                and str(coll.get(KEY_BOOL_PART, "")) == pid):
            return coll
    return None


def ensure_part_bool_collection(scene, part):
    """Find or create the Boolean helper collection for *part*."""
    if scene is None or part is None:
        return None
    pid = part_id(part)
    if not pid:
        try:
            part[KEY_PART_ID] = _uid()
        except Exception:
            pass
        pid = part_id(part)
    lib = ensure_bool_library(scene)
    existing = part_bool_collection(scene, part)
    if existing is not None:
        try:
            if lib is not None and existing.name not in lib.children:
                lib.children.link(existing)
        except Exception:
            pass
        if lib is not None:
            for parent in list(_iter_collections(scene.collection)):
                if parent is lib or parent is existing:
                    continue
                try:
                    if existing.name in parent.children:
                        parent.children.unlink(existing)
                except Exception:
                    pass
        try:
            existing[KEY_IS_BOOL_COLLECTION] = True
            existing[KEY_BOOL_PART] = pid
        except Exception:
            pass
        return existing
    try:
        name = _bool_collection_name(part.name)
    except Exception:
        name = "布尔"
    coll = bpy.data.collections.new(name)
    coll[KEY_IS_BOOL_COLLECTION] = True
    coll[KEY_BOOL_PART] = pid
    try:
        lib.children.link(coll)
    except Exception:
        return None
    return coll


def ensure_bool_collections(scene):
    """Make sure the Boolean library and every part's helper collection exist."""
    if scene is None:
        return
    ensure_bool_library(scene)
    for part in list_parts(scene):
        ensure_part_bool_collection(scene, part)


def part_bool_objects(scene, part):
    coll = part_bool_collection(scene, part)
    if coll is None:
        return []
    return sorted(list(coll.objects), key=lambda o: o.name.lower())


def part_edit_objects(scene, part):
    """Objects shown in the part editor: the part plus its Boolean helpers."""
    result = list(part_objects(part))
    seen = {obj.as_pointer() for obj in result}
    for obj in part_bool_objects(scene, part):
        try:
            if obj.as_pointer() not in seen:
                result.append(obj)
                seen.add(obj.as_pointer())
        except Exception:
            continue
    return result


def part_stats(part):
    objects = part_objects(part)
    mods = sum(len(o.modifiers) for o in objects)
    return len(objects), mods


# ---------------------------------------------------------------------------
# Scene state
# ---------------------------------------------------------------------------

def get_mode(scene) -> str:
    return str(scene.get(SCENE_MODE, MODE_BROWSE)) if scene else MODE_BROWSE


def set_mode(scene, mode, active_id=None):
    if scene is None:
        return
    if mode not in (MODE_BROWSE, MODE_EDIT):
        mode = MODE_BROWSE
    try:
        scene[SCENE_MODE] = mode
    except Exception:
        pass
    if active_id is not None:
        try:
            scene[SCENE_ACTIVE] = active_id
        except Exception:
            pass


def get_active_id(scene) -> str:
    return str(scene.get(SCENE_ACTIVE, "")) if scene else ""


def get_active_part(scene):
    return get_part(scene, get_active_id(scene))


# ---------------------------------------------------------------------------
# Layers / selection
# ---------------------------------------------------------------------------

def find_layer_collection(layer_coll, target):
    if layer_coll.collection == target:
        return layer_coll
    for child in layer_coll.children:
        found = find_layer_collection(child, target)
        if found is not None:
            return found
    return None


def set_active_layer_collection(scene, coll):
    view_layer = bpy.context.view_layer
    if view_layer is None:
        return False
    layer = find_layer_collection(view_layer.layer_collection, coll)
    if layer is None:
        return False
    try:
        view_layer.active_layer_collection = layer
        return True
    except Exception:
        return False


def reset_active_layer_collection():
    view_layer = bpy.context.view_layer
    if view_layer is None:
        return
    try:
        view_layer.active_layer_collection = view_layer.layer_collection
    except Exception:
        pass


def select_only(objects, active=None, view_layer=None):
    view_layer = view_layer or bpy.context.view_layer
    if view_layer is None:
        return
    try:
        visible = set(view_layer.objects)
    except Exception:
        visible = set()
    for obj in visible:
        try:
            obj.select_set(False)
        except Exception:
            pass
    for obj in objects:
        if obj in visible:
            try:
                obj.select_set(True)
            except Exception:
                pass
    target = active if active in visible else None
    try:
        view_layer.objects.active = target
    except Exception:
        pass


def deselect_all(view_layer=None):
    select_only([], None, view_layer=view_layer)


# ---------------------------------------------------------------------------
# Materials and primitives
# ---------------------------------------------------------------------------

def get_default_material():
    mat = bpy.data.materials.get(DEFAULT_MATERIAL_NAME)
    if mat is None:
        mat = bpy.data.materials.new(DEFAULT_MATERIAL_NAME)
        mat.use_nodes = True
        mat.diffuse_color = (0.46, 0.50, 0.56, 1.0)
        mat.metallic = 0.0
        mat.roughness = 0.45
        try:
            bsdf = next(
                (n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"),
                None,
            )
            if bsdf is not None:
                color = (0.46, 0.50, 0.56, 1.0)
                for name in ("Base Color", "Metallic", "Roughness"):
                    if name not in bsdf.inputs:
                        continue
                    if name == "Base Color":
                        bsdf.inputs[name].default_value = color
                    elif name == "Metallic":
                        bsdf.inputs[name].default_value = 0.0
                    elif name == "Roughness":
                        bsdf.inputs[name].default_value = 0.45
        except Exception:
            pass
    return mat


def _build_torus(mesh, major_segments=48, minor_segments=16,
                 major_radius=1.0, minor_radius=0.25):
    verts = []
    for i in range(major_segments):
        theta = 2.0 * math.pi * i / major_segments
        cos_t = math.cos(theta)
        sin_t = math.sin(theta)
        for j in range(minor_segments):
            phi = 2.0 * math.pi * j / minor_segments
            radius = major_radius + minor_radius * math.cos(phi)
            verts.append((radius * cos_t, radius * sin_t, minor_radius * math.sin(phi)))
    faces = []
    for i in range(major_segments):
        nxt = (i + 1) % major_segments
        for j in range(minor_segments):
            jn = (j + 1) % minor_segments
            faces.append((
                i * minor_segments + j,
                nxt * minor_segments + j,
                nxt * minor_segments + jn,
                i * minor_segments + jn,
            ))
    mesh.from_pydata(verts, [], faces)
    mesh.validate(clean_customdata=False)
    mesh.update()


def _build_primitive_mesh(kind):
    label = PRIMITIVE_LABELS.get(kind, "网格")
    mesh = bpy.data.meshes.new(label)
    smooth = kind in {"SPHERE", "TORUS"}

    if kind == "TORUS":
        _build_torus(mesh)
    else:
        bm = bmesh.new()
        try:
            if kind == "CUBE":
                bmesh.ops.create_cube(bm, size=2.0)
            elif kind == "CYLINDER":
                bmesh.ops.create_cone(
                    bm, cap_ends=True, cap_tris=False, segments=32,
                    radius1=1.0, radius2=1.0, depth=2.0,
                )
            elif kind == "SPHERE":
                bmesh.ops.create_uvsphere(
                    bm, u_segments=32, v_segments=16, radius=1.0,
                )
            elif kind == "CONE":
                bmesh.ops.create_cone(
                    bm, cap_ends=True, cap_tris=True, segments=32,
                    radius1=1.0, radius2=0.0, depth=2.0,
                )
            elif kind == "PLANE":
                bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=1.0)
            else:
                bmesh.ops.create_cube(bm, size=2.0)
            bm.to_mesh(mesh)
        finally:
            bm.free()
        mesh.update()

    if smooth:
        for poly in mesh.polygons:
            poly.use_smooth = True
    return mesh


def add_primitive(scene, part, kind, location=None, name=None):
    """Create a primitive, add it to *part* and return the new object."""
    kind = str(kind).upper()
    if kind not in PRIMITIVE_LABELS:
        raise ValueError(f"Unknown primitive: {kind}")
    if location is None:
        location = scene.cursor.location.copy()
    else:
        location = Vector(location)

    mesh = _build_primitive_mesh(kind)
    try:
        mesh.materials.append(get_default_material())
    except Exception:
        pass

    obj_name = name or PRIMITIVE_LABELS.get(kind, kind)
    obj = bpy.data.objects.new(obj_name, mesh)
    obj.location = location
    part.objects.link(obj)
    return obj


def add_bool_primitive(scene, part, kind, location=None, name=None):
    """Create a cutter primitive in *part*'s Boolean helper collection.

    The object is deliberately *not* linked into the part collection: dragging
    a part card into the assembly must only instance the part itself.  Boolean
    helpers are made visible while the owning part is being edited.
    """
    kind = str(kind).upper()
    if kind not in PRIMITIVE_LABELS:
        raise ValueError(f"Unknown primitive: {kind}")
    coll = ensure_part_bool_collection(scene, part)
    if coll is None:
        raise RuntimeError("无法创建零件布尔集合")
    if location is None:
        try:
            location = scene.cursor.location.copy()
        except Exception:
            location = Vector((0.0, 0.0, 0.0))
    else:
        location = Vector(location)
    mesh = _build_primitive_mesh(kind)
    obj_name = name or f"布尔·{PRIMITIVE_LABELS.get(kind, kind)}"
    obj = bpy.data.objects.new(obj_name, mesh)
    obj.location = location
    try:
        obj.display_type = "WIRE"
        obj.show_in_front = True
        obj.hide_render = True
    except Exception:
        pass
    try:
        obj[KEY_BOOL_OBJECT] = True
        obj[KEY_BOOL_PART] = part_id(part)
    except Exception:
        pass
    coll.objects.link(obj)
    return obj


# ---------------------------------------------------------------------------
# Creating / deleting / duplicating parts
# ---------------------------------------------------------------------------

def _unique_part_display_name(scene):
    """Return the next free auto-generated part name."""
    try:
        counter = int(scene.get(SCENE_NAME_COUNTER, 0))
    except Exception:
        counter = 0
    while True:
        counter += 1
        candidate = f"零件 {counter:02d}"
        if bpy.data.collections.get(candidate) is None:
            break
    try:
        scene[SCENE_NAME_COUNTER] = counter
    except Exception:
        pass
    return candidate


def _new_part_collection(scene, root, display_name):
    part = bpy.data.collections.new(display_name)
    root.children.link(part)
    part[KEY_IS_PART] = True
    part[KEY_PART_ID] = _uid()
    try:
        order = int(scene.get(SCENE_ORDER_COUNTER, 0)) + 1
    except Exception:
        order = 1
    scene[SCENE_ORDER_COUNTER] = order
    part[KEY_ORDER] = order
    part[KEY_THUMB_REV] = 1
    part[KEY_THUMB_PATH] = ""
    return part


def move_objects_to_part(objects, part):
    """Move objects into *part*, making part membership exclusive."""
    moved = []
    for obj in list(objects):
        if obj is None or obj.name not in bpy.data.objects:
            continue
        if obj.library is not None:
            continue
        if part not in obj.users_collection:
            try:
                part.objects.link(obj)
            except Exception:
                continue
        if is_part_instance(obj):
            continue
        for coll in list(obj.users_collection):
            if coll is part:
                continue
            try:
                coll.objects.unlink(obj)
            except Exception:
                pass
        moved.append(obj)
    return moved


def create_part(scene, name=None, source="CUBE", objects=None):
    """Create a part.

    source: one of CUBE/CYLINDER/SPHERE/CONE/TORUS/PLANE, EMPTY or SELECTION.
    For SELECTION, *objects* must contain at least one object.
    """
    source = str(source).upper()
    if source not in set(PRIMITIVE_ORDER) | {"EMPTY", "SELECTION"}:
        raise ValueError(f"Unknown part source: {source}")

    selected = []
    if source == "SELECTION":
        selected = [o for o in (objects or []) if o is not None and o.name in bpy.data.objects]
        selected = [
            o for o in selected
            if o.library is None and not is_part_instance(o)
        ]
        if not selected:
            raise ValueError("没有可用于创建零件的所选物体")

    root = ensure_library(scene)
    explicit = (name or "").strip()
    display_name = explicit or _unique_part_display_name(scene)
    part = _new_part_collection(scene, root, display_name)

    if source in PRIMITIVE_LABELS:
        add_primitive(scene, part, source, location=Vector((0.0, 0.0, 0.0)))
    elif source == "SELECTION":
        move_objects_to_part(selected, part)

    normalize_part_origin(part, scene)
    set_part_excluded(part, True, scene)
    ensure_assembly(scene)
    ensure_bool_library(scene)
    ensure_part_bool_collection(scene, part)
    try:
        scene[SCENE_SCHEMA] = SCHEMA_VERSION
    except Exception:
        pass
    normalize_scene(scene)
    return part


def create_empty_part(scene, name=None):
    return create_part(scene, name=name, source="EMPTY")


def rename_part(scene, part, new_name):
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("名称不能为空")
    if len(new_name) > 64:
        new_name = new_name[:64]
    part.name = new_name
    try:
        sync_part_instance_names(scene, part)
    except Exception:
        pass
    try:
        bool_coll = part_bool_collection(scene, part)
        if bool_coll is not None:
            bool_coll.name = _bool_collection_name(new_name)
    except Exception:
        pass
    return part.name


def _log_mirror_warning(message):
    print(f"[Parts Workbench] {message}")


def _temporarily_show_collections(scene, collections, view_layer=None):
    """Temporarily clear data-level visibility blockers on collection paths.

    A hidden top-level library (``Collection.hide_viewport``) keeps its newly
    copied child objects out of the view layer, which makes object-mode
    operators such as transform_apply fail.  Mirroring needs the copies visible
    only while it bakes their reflected transforms; the original visibility is
    restored immediately afterwards.
    """
    layer = view_layer or _active_view_layer(scene)
    if layer is None:
        return []
    states = []
    seen_layers = set()
    seen_collections = set()

    def _show_layer(layer_coll):
        if layer_coll is None or layer_coll in seen_layers:
            return
        seen_layers.add(layer_coll)
        try:
            if bool(getattr(layer_coll, "hide_viewport", False)):
                states.append(("layer", layer_coll, True))
                layer_coll.hide_viewport = False
        except Exception:
            pass
        collection = getattr(layer_coll, "collection", None)
        if collection is None or collection in seen_collections:
            return
        seen_collections.add(collection)
        try:
            if bool(collection.hide_viewport):
                states.append(("collection", collection, True))
                collection.hide_viewport = False
        except Exception:
            pass

    for collection in collections or []:
        if collection is None:
            continue
        path = _find_layer_path(layer.layer_collection, collection)
        if path:
            for layer_coll in path:
                _show_layer(layer_coll)
        else:
            try:
                if collection not in seen_collections:
                    seen_collections.add(collection)
                    if bool(collection.hide_viewport):
                        states.append(("collection", collection, True))
                        collection.hide_viewport = False
            except Exception:
                pass
    return states


def _restore_collection_visibility(states):
    for kind, target, old_value in reversed(states or []):
        try:
            target.hide_viewport = old_value
        except Exception:
            pass


def _mirror_objects_in_view(scene, objects, axis):
    """Reflect the transforms and mesh data of *objects* across the part origin.

    Blender's ``transform_apply`` handles negative scales, parent hierarchies and
    mesh normals correctly, so the reflected world matrices are baked with it.
    Objects are temporarily made visible/selectable and restored afterwards.
    """
    axis = str(axis or "").upper()
    if axis not in {"X", "Y", "Z"}:
        raise ValueError("镜像轴只能是 X、Y 或 Z")
    objects = [obj for obj in objects if obj is not None]
    if not objects:
        return
    view_layer = _active_view_layer(scene)
    if view_layer is None:
        raise RuntimeError("没有可用的视图层")
    factors = {
        "X": (-1.0, 1.0, 1.0),
        "Y": (1.0, -1.0, 1.0),
        "Z": (1.0, 1.0, -1.0),
    }[axis]
    reflection = Matrix.Diagonal((factors[0], factors[1], factors[2], 1.0))

    # Mirroring has to happen parent-before-child when several objects in the
    # copied set are parented to each other.
    object_set = set(objects)

    def _depth(obj):
        depth = 0
        parent = obj.parent
        while parent in object_set and depth < 256:
            depth += 1
            parent = parent.parent
        return depth

    ordered = sorted(objects, key=_depth)
    originals = {obj: obj.matrix_world.copy() for obj in ordered}
    visibility = []
    hidden_states = []
    try:
        for obj in ordered:
            try:
                visibility.append((obj, bool(obj.hide_viewport), bool(obj.hide_select)))
                if obj.hide_viewport:
                    obj.hide_viewport = False
                if obj.hide_select:
                    obj.hide_select = False
            except Exception:
                pass
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        for obj in ordered:
            try:
                hidden = bool(obj.hide_get())
                hidden_states.append((obj, hidden))
                if hidden:
                    obj.hide_set(False)
            except Exception:
                pass
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        for obj in ordered:
            try:
                obj.matrix_world = reflection @ originals[obj]
            except Exception:
                continue
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        try:
            visible = set(view_layer.objects)
        except Exception:
            visible = set(ordered)
        candidates = [obj for obj in ordered if obj in visible]
        active = None
        for obj_type in (
            "MESH", "CURVE", "SURFACE", "FONT", "LATTICE", "META",
            "ARMATURE", "CURVES", "POINTCLOUD", "GREASEPENCIL",
        ):
            active = next((obj for obj in candidates if obj.type == obj_type), None)
            if active is not None:
                break
        if active is None and candidates:
            active = candidates[0]
        if active is None and ordered:
            active = ordered[0]
        select_only(ordered, active, view_layer=view_layer)

        overrides = {"view_layer": view_layer}
        if active is not None:
            overrides["object"] = active
            overrides["active_object"] = active
        if candidates:
            overrides["selected_objects"] = list(candidates)
            overrides["selected_editable_objects"] = list(candidates)
        try:
            with bpy.context.temp_override(**overrides):
                result = bpy.ops.object.transform_apply(
                    location=False, rotation=False, scale=True,
                )
        except Exception as exc:
            _log_mirror_warning(f"mirror bake exception: {exc!r}")
            result = {"CANCELLED"}
        if "FINISHED" not in result:
            # transform_apply can be cancelled when Blender's context is
            # temporarily unsuitable (an unusual editor/mode state, etc.).
            # The mirrored world matrices set above are already valid, so keep
            # them as an un-baked mirror instead of failing the whole operation.
            for obj in ordered:
                try:
                    obj.matrix_world = reflection @ originals[obj]
                except Exception:
                    pass
            try:
                bpy.context.view_layer.update()
            except Exception:
                pass
            _log_mirror_warning(
                f"transform_apply returned {result} (active="
                f"{active.name if active is not None else '-'}); "
                "keeping reflected world transforms"
            )
    finally:
        for obj, hidden in reversed(hidden_states):
            try:
                if hidden:
                    obj.hide_set(True)
            except Exception:
                pass
        for obj, hide_viewport, hide_select in reversed(visibility):
            try:
                obj.hide_select = hide_select
                obj.hide_viewport = hide_viewport
            except Exception:
                pass
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass


def duplicate_part(scene, part, name=None, mirror_axis=None):
    """Deep-copy a part (objects, data, modifiers) into a new independent part.

    When *mirror_axis* is X, Y or Z the copied part (including its Boolean
    helpers) is reflected across the matching axis through the part origin and
    rebased to the usual bottom-center pivot.  The source part is untouched.
    """
    root = find_library(scene)
    if root is None:
        root = ensure_library(scene)

    mirror_axis = str(mirror_axis).upper() if mirror_axis else None
    if mirror_axis is not None and mirror_axis not in {"X", "Y", "Z"}:
        raise ValueError("镜像轴只能是 X、Y 或 Z")
    if name is None:
        if mirror_axis is not None:
            name = f"{part.name} 镜像 {mirror_axis}"
        else:
            name = f"{part.name} 副本"
    new_part = bpy.data.collections.new(name)
    root.children.link(new_part)
    new_part[KEY_IS_PART] = True
    new_part[KEY_PART_ID] = _uid()
    try:
        order = int(scene.get(SCENE_ORDER_COUNTER, 0)) + 1
    except Exception:
        order = 1
    scene[SCENE_ORDER_COUNTER] = order
    new_part[KEY_ORDER] = order
    new_part[KEY_THUMB_REV] = int(part.get(KEY_THUMB_REV, 1) or 1)
    new_part[KEY_THUMB_PATH] = ""
    try:
        copy_placement_modes(part, new_part, mirror_axis=mirror_axis)
    except Exception:
        ensure_placement_modes(new_part)

    source_bool = ensure_part_bool_collection(scene, part)
    new_bool = ensure_part_bool_collection(scene, new_part)

    mapping = {}

    def _copy_objects(src_objects, dst_collection):
        for src in list(src_objects):
            try:
                cp = src.copy()
            except Exception:
                continue
            data = cp.data
            if data is not None:
                try:
                    cp.data = data.copy()
                except Exception:
                    pass
            try:
                dst_collection.objects.link(cp)
            except Exception:
                try:
                    bpy.data.objects.remove(cp, do_unlink=True)
                except Exception:
                    pass
                continue
            mapping[src] = cp

    _copy_objects(part_objects(part), new_part)
    if source_bool is not None and new_bool is not None:
        _copy_objects(list(source_bool.objects), new_bool)

    # Keep parent links inside the duplicated part and its hidden cutters.
    # Reparenting can change a child's world transform when the copied parent is
    # not yet evaluated, so save each copy's world matrix first and restore it
    # parent-before-child after the new hierarchy exists.
    internal_parents = [
        (src, cp) for src, cp in mapping.items()
        if src.parent in mapping
    ]
    if internal_parents:
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        saved_world = {}
        for src, cp in internal_parents:
            try:
                saved_world[cp] = cp.matrix_world.copy()
            except Exception:
                pass
        for src, cp in internal_parents:
            try:
                cp.parent = mapping[src.parent]
            except Exception:
                pass
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

        copied_set = set(mapping.values())

        def _copy_depth(obj):
            depth = 0
            parent = obj.parent
            while parent in copied_set and depth < 256:
                depth += 1
                parent = parent.parent
            return depth

        for cp in sorted(saved_world, key=_copy_depth):
            try:
                cp.matrix_world = saved_world[cp]
            except Exception:
                pass
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass

    # Remap common object references to the new copies.
    for src, cp in mapping.items():
        for mod in cp.modifiers:
            for attr in (
                "object", "mirror_object", "offset_object", "start_cap",
                "end_cap", "curve", "collection",
            ):
                if not hasattr(mod, attr):
                    continue
                try:
                    value = getattr(mod, attr)
                except Exception:
                    continue
                if attr == "collection":
                    if source_bool is not None and value is source_bool:
                        try:
                            setattr(mod, attr, new_bool)
                        except Exception:
                            pass
                    continue
                if value in mapping:
                    try:
                        setattr(mod, attr, mapping[value])
                    except Exception:
                        pass
        for con in cp.constraints:
            try:
                target = getattr(con, "target", None)
                if target in mapping:
                    con.target = mapping[target]
            except Exception:
                pass

    if mirror_axis is not None:
        reveal_states = []
        try:
            # New collections are visible while being copied; make sure they are
            # present in the view layer so transform_apply can access every
            # object (including any helper that was hidden in the source).
            set_part_excluded(new_part, False, scene)
            if new_bool is not None:
                set_collection_excluded(new_bool, False, scene)
            # A hidden top-level library (Outliner viewport visibility) would
            # otherwise keep the copied objects out of the view layer.
            reveal_states = _temporarily_show_collections(
                scene, [component for component in (new_part, new_bool) if component is not None],
            )
            _mirror_objects_in_view(scene, list(mapping.values()), mirror_axis)
            normalize_part_origin(new_part, scene)
        except Exception:
            try:
                delete_part(scene, new_part)
            except Exception:
                pass
            raise
        finally:
            _restore_collection_visibility(reveal_states)

    set_part_excluded(new_part, True, scene)
    if new_bool is not None:
        set_collection_excluded(new_bool, True, scene)
    try:
        scene[SCENE_SCHEMA] = SCHEMA_VERSION
    except Exception:
        pass
    normalize_scene(scene)
    return new_part


def mirror_part(scene, part, axis):
    """Create and return a mirrored independent copy of *part*."""
    axis = str(axis or "").upper()
    if axis not in {"X", "Y", "Z"}:
        raise ValueError("镜像轴只能是 X、Y 或 Z")
    return duplicate_part(
        scene, part, name=f"{part.name} 镜像 {axis}", mirror_axis=axis,
    )


def delete_part(scene, part):
    """Delete a part, its assembly instances and all objects owned by it."""
    if part is None:
        return
    remove_part_instances(scene, part)
    objects = list(part.objects)
    for obj in objects:
        others = [c for c in obj.users_collection if c is not part]
        if others:
            try:
                part.objects.unlink(obj)
            except Exception:
                pass
        else:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass

    for child in list(part.children):
        try:
            part.children.unlink(child)
        except Exception:
            pass

    bool_coll = part_bool_collection(scene, part)
    if bool_coll is not None:
        for obj in list(bool_coll.objects):
            others = [c for c in obj.users_collection if c is not bool_coll]
            if others:
                try:
                    bool_coll.objects.unlink(obj)
                except Exception:
                    pass
            else:
                try:
                    bpy.data.objects.remove(obj, do_unlink=True)
                except Exception:
                    pass
        try:
            bpy.data.collections.remove(bool_coll)
        except Exception:
            pass

    if get_active_id(scene) == part_id(part):
        scene[SCENE_ACTIVE] = ""
        if get_mode(scene) == MODE_EDIT:
            scene[SCENE_MODE] = MODE_BROWSE

    try:
        bpy.data.collections.remove(part)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

_RENDERABLE_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES"}


def objects_bounds(objects, depsgraph=None, evaluated=True):
    """World-space bounding box of a list of renderable objects."""
    depsgraph = depsgraph or bpy.context.evaluated_depsgraph_get()
    lo = Vector((float("inf"),) * 3)
    hi = Vector((float("-inf"),) * 3)
    found = False
    for obj in objects or []:
        if obj.type not in _RENDERABLE_TYPES:
            continue
        try:
            eo = obj.evaluated_get(depsgraph) if evaluated else obj
            mw = eo.matrix_world
            corners = eo.bound_box
            if not corners:
                continue
            for corner in corners:
                p = mw @ Vector(corner)
                found = True
                for i in range(3):
                    if p[i] < lo[i]:
                        lo[i] = p[i]
                    if p[i] > hi[i]:
                        hi[i] = p[i]
        except Exception:
            continue
    if not found:
        return None
    center = (lo + hi) * 0.5
    radius = 0.0
    for obj in objects or []:
        if obj.type not in _RENDERABLE_TYPES:
            continue
        try:
            eo = obj.evaluated_get(depsgraph) if evaluated else obj
            mw = eo.matrix_world
            for corner in eo.bound_box:
                p = mw @ Vector(corner)
                d = (p - center).length
                if d > radius:
                    radius = d
        except Exception:
            continue
    if radius < 1e-6:
        radius = 1.0
    return center, radius, lo, hi


def part_bounds(part, depsgraph=None, evaluated=True):
    """World-space bounding box of a part's renderable geometry.

    Returns (center, radius, min_corner, max_corner) or None for empty parts.
    """
    if part is None:
        return None
    return objects_bounds(part_objects(part), depsgraph=depsgraph, evaluated=evaluated)


def edit_bounds(scene, part, depsgraph=None, evaluated=True):
    """Bounds of everything visible in the part editor (part + cutters)."""
    if part is None:
        return None
    return objects_bounds(
        part_edit_objects(scene, part), depsgraph=depsgraph, evaluated=evaluated,
    )


def part_origin(part):
    """Base-geometry bottom-center of a part in its current library space."""
    if part is None:
        return None
    lo = Vector((float("inf"),) * 3)
    hi = Vector((float("-inf"),) * 3)
    found = False
    for obj in part_objects(part):
        if obj.type not in _RENDERABLE_TYPES:
            continue
        try:
            if not obj.bound_box:
                continue
            mw = obj.matrix_world
            for corner in obj.bound_box:
                p = mw @ Vector(corner)
                found = True
                for i in range(3):
                    if p[i] < lo[i]:
                        lo[i] = p[i]
                    if p[i] > hi[i]:
                        hi[i] = p[i]
        except Exception:
            continue
    if not found:
        return None
    return Vector(((lo.x + hi.x) * 0.5, (lo.y + hi.y) * 0.5, lo.z))


def normalize_part_origin(part, scene=None):
    """Move a part definition so its bottom-center is the library origin.

    Collection instances take their pivot from the source collection origin.
    Keeping definitions centred like this makes drag/drop placement and rotation
    in the main viewport behave predictably.  Boolean helper collections paired
    with the part are shifted by the same offset so their cutters stay aligned.
    """
    if part is None:
        return None
    if scene is None:
        try:
            scene = bpy.context.scene
        except Exception:
            scene = None
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    pivot = part_origin(part)
    if pivot is None:
        return None
    members = part_objects(part)
    if not members:
        return pivot
    if pivot.length < 1e-9:
        return pivot
    all_members = list(members)
    try:
        all_members.extend(part_bool_objects(scene, part))
    except Exception:
        pass
    member_set = set(all_members)
    roots = [o for o in all_members if o.parent is None or o.parent not in member_set]
    if not roots:
        return pivot
    offset = Matrix.Translation(-pivot)
    for obj in roots:
        try:
            obj.matrix_world = offset @ obj.matrix_world
        except Exception:
            continue
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    return pivot


def placement_edit_roots(scene, part, include_bool=True):
    """Root objects of the part (+ its Boolean helpers) for whole-part rotation."""
    if part is None:
        return []
    members = list(part_objects(part))
    if include_bool:
        try:
            members.extend(part_bool_objects(scene, part))
        except Exception:
            pass
    deduped = []
    seen = set()
    for obj in members:
        if obj is None:
            continue
        try:
            ptr = obj.as_pointer()
        except Exception:
            ptr = id(obj)
        if ptr in seen:
            continue
        seen.add(ptr)
        deduped.append(obj)
    member_set = set(deduped)
    return [obj for obj in deduped if obj.parent is None or obj.parent not in member_set]


def _rotation_is_identity(q):
    try:
        return abs(float(q.w)) >= 1.0 - 1e-12
    except Exception:
        return True


def _compensate_instances(scene, part, source_matrix):
    """Right-multiply the inverse of a source rotation onto each instance empty."""
    if scene is None or part is None:
        return 0
    inverse = source_matrix.inverted()
    count = 0
    for obj in part_instances(scene, part):
        try:
            obj.matrix_world = obj.matrix_world @ inverse
            count += 1
        except Exception:
            continue
    return count


def compensate_part_instances(scene, part, source_rotation):
    """Keep assembly instances fixed while the source definition is rotated."""
    q = _coerce_rotation(source_rotation)
    if _rotation_is_identity(q):
        return 0
    count = _compensate_instances(scene, part, q.to_matrix().to_4x4())
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    return count


def apply_placement_rotation(scene, part, rotation, compensate_instances=True,
                             include_bool=True):
    """Rotate the whole part source around the library origin.

    The scene instances are counter-rotated by default so the assembly remains
    visually unchanged.  This is the primitive used for entering, leaving and
    switching placement modes.
    """
    q = _coerce_rotation(rotation)
    if _rotation_is_identity(q):
        return 0
    matrix = q.to_matrix().to_4x4()
    roots = placement_edit_roots(scene, part, include_bool=include_bool)
    rotated = 0
    for obj in roots:
        try:
            obj.matrix_world = matrix @ obj.matrix_world
            rotated += 1
        except Exception:
            continue
    if compensate_instances:
        _compensate_instances(scene, part, matrix)
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass
    return rotated


def recenter_part_if_unplaced(scene, part):
    """Recentre a part definition while it has no assembly instances yet."""
    if part is None:
        return False
    if part_instances(scene, part):
        return False
    normalize_part_origin(part, scene)
    return True


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def add_selected_objects(scene, part, objects):
    """Public wrapper used by the selection-source menu path."""
    valid = [o for o in objects if o is not None and o.name in bpy.data.objects]
    return move_objects_to_part(valid, part)


def selectable_new_part_objects(context):
    """Objects that would be consumed by 'new part from selection'."""
    try:
        selected = list(context.selected_objects)
    except Exception:
        selected = []
    return [o for o in selected if o.library is None]
