# SPDX-License-Identifier: GPL-3.0-or-later
"""Off-screen part thumbnail rendering.

Thumbnails are rendered with Blender's Workbench engine into a temporary scene
and cached as PNGs in the user cache directory.  A small queue keeps the UI
responsive: one thumbnail is rendered per timer tick.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import traceback

import bpy
from mathutils import Vector

from . import core

RENDER_SIZE = 384
RENDERABLE_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES"}
TMP_SCENE_NAME = "__parts_workbench_preview__"
TMP_CAMERA_NAME = "__parts_workbench_camera__"

_queue = []
_queue_ids = set()
_current_id = None
_errors = {}
_images = {}          # part_id -> {"path": str, "image": Image}
_pending = set()
_cache_dir = None
_enabled = True
_rendering = False
_on_change = None
_timer_registered = False
_timer_delay = 0.05
_initialized = False


# ---------------------------------------------------------------------------
# Public callbacks / setup
# ---------------------------------------------------------------------------

def setup():
    global _initialized, _enabled
    if _initialized:
        return
    _initialized = True
    _enabled = True
    ensure_cache_dir()


def shutdown():
    global _enabled, _timer_registered
    _enabled = False
    try:
        if bpy.app.timers.is_registered(_process_queue):
            bpy.app.timers.unregister(_process_queue)
    except Exception:
        pass
    _timer_registered = False
    _queue.clear()
    _queue_ids.clear()
    _pending.clear()
    _current_id = None


def set_change_callback(callback):
    global _on_change
    _on_change = callback


def _notify(part_id=None):
    if _on_change is None:
        return
    try:
        _on_change(part_id)
    except Exception:
        pass


def reset_session():
    """Forget all cached images after loading a different blend file."""
    global _current_id, _timer_registered
    _queue.clear()
    _queue_ids.clear()
    _pending.clear()
    _errors.clear()
    _images.clear()
    _current_id = None
    _timer_registered = False
    try:
        if bpy.app.timers.is_registered(_process_queue):
            bpy.app.timers.unregister(_process_queue)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Cache files
# ---------------------------------------------------------------------------

def ensure_cache_dir():
    global _cache_dir
    if _cache_dir and os.path.isdir(_cache_dir):
        return _cache_dir

    candidates = []
    try:
        user_cache = bpy.utils.user_resource(
            "CACHE", path="parts_workbench", create=True
        )
        if user_cache:
            candidates.append(user_cache)
    except Exception:
        pass
    try:
        candidates.append(os.path.join(tempfile.gettempdir(), "parts_workbench_cache"))
    except Exception:
        pass
    try:
        candidates.append(os.path.join(os.path.expanduser("~"), ".parts_workbench_cache"))
    except Exception:
        pass

    for directory in candidates:
        try:
            os.makedirs(directory, exist_ok=True)
            probe = os.path.join(directory, ".write_test")
            with open(probe, "wb") as handle:
                handle.write(b"ok")
            os.remove(probe)
            _cache_dir = directory
            return directory
        except Exception:
            continue
    return None


def expected_file(part, rev=None):
    """Cache path for the current (or given) revision of *part*."""
    directory = ensure_cache_dir()
    if directory is None:
        return ""
    pid = core.part_id(part) or "noid"
    if rev is None:
        try:
            rev = int(part.get(core.KEY_THUMB_REV, 0) or 0)
        except Exception:
            rev = 1
    rev = max(int(rev), 1)
    return os.path.join(directory, f"thumb_{pid}_{rev:04d}.png")


# ---------------------------------------------------------------------------
# Image cache
# ---------------------------------------------------------------------------

def _load_image_file(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        image = bpy.data.images.load(path, check_existing=True)
        try:
            image.colorspace_settings.name = "sRGB"
        except Exception:
            pass
        return image
    except Exception:
        return None


def _remove_cached_image(pid, keep=None):
    entry = _images.pop(pid, None)
    if not entry:
        return
    image = entry.get("image")
    if image is not None and keep is not image:
        try:
            if image.users == 0:
                bpy.data.images.remove(image)
        except Exception:
            pass


def _store_image(part, path, rev):
    image = _load_image_file(path)
    if image is None:
        _remove_cached_image(core.part_id(part))
        return None
    pid = core.part_id(part)
    old = _images.get(pid, {}).get("image")
    _images[pid] = {"path": path, "rev": rev, "image": image}
    if old is not None and old is not image:
        try:
            if old.users == 0:
                bpy.data.images.remove(old)
        except Exception:
            pass
    return image


def get_image(part):
    """Return the currently cached preview image for *part* (or None).

    This accesses only the in-memory cache and is safe to call from a draw
    handler.  File loading happens in timers/operators.
    """
    if part is None:
        return None
    pid = core.part_id(part)
    entry = _images.get(pid)
    if not entry:
        return None
    path = str(part.get(core.KEY_THUMB_PATH, ""))
    if path and entry.get("path") != path:
        return None
    image = entry.get("image")
    try:
        if image is None or image.name not in bpy.data.images:
            return None
    except Exception:
        return None
    return image


def get_error(part_id_value):
    return _errors.get(part_id_value)


def is_pending(part_id_value):
    return part_id_value in _pending


def is_working(part_id_value):
    return part_id_value == _current_id


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _renderable_objects(part):
    result = []
    for obj in core.part_objects(part):
        if obj.type in RENDERABLE_TYPES:
            result.append(obj)
    return result


def _make_preview_scene():
    tmp = bpy.data.scenes.get(TMP_SCENE_NAME)
    if tmp is not None:
        return tmp
    tmp = bpy.data.scenes.new(TMP_SCENE_NAME)
    try:
        tmp.render.engine = "BLENDER_WORKBENCH"
    except Exception:
        try:
            tmp.render.engine = "BLENDER_WORKBENCH_NEXT"
        except Exception:
            tmp.render.engine = "BLENDER_EEVEE"

    render = tmp.render
    render.resolution_x = RENDER_SIZE
    render.resolution_y = RENDER_SIZE
    render.resolution_percentage = 100
    render.film_transparent = True
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGBA"
    render.image_settings.color_depth = "8"
    render.image_settings.compression = 70
    render.use_file_extension = True

    try:
        view = tmp.view_settings
        view.view_transform = "Standard"
        try:
            view.look = "None"
        except Exception:
            pass
        view.exposure = 0.0
        view.gamma = 1.0
    except Exception:
        pass

    try:
        display = tmp.display
        shading = display.shading
        shading.light = "STUDIO"
        try:
            shading.studio_light = "paint.sl"
        except Exception:
            pass
        shading.color_type = "MATERIAL"
        shading.show_shadows = True
        shading.shadow_intensity = 0.25
        shading.show_cavity = True
        shading.cavity_type = "BOTH"
        shading.cavity_ridge_factor = 1.0
        shading.cavity_valley_factor = 1.0
        shading.show_specular_highlight = True
        shading.show_object_outline = False
        shading.show_backface_culling = False
        try:
            display.render_aa = "8"
        except Exception:
            pass
    except Exception:
        pass

    cam = bpy.data.objects.get(TMP_CAMERA_NAME)
    if cam is None:
        cam_data = bpy.data.cameras.new(TMP_CAMERA_NAME)
        cam = bpy.data.objects.new(TMP_CAMERA_NAME, cam_data)
        tmp.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    cam.data.clip_start = 0.01
    cam.data.clip_end = 1000.0
    tmp.camera = cam
    return tmp


def _cleanup_preview_scene(tmp, linked_objects, flag_backup):
    for obj in linked_objects:
        try:
            if obj.name in tmp.collection.objects:
                tmp.collection.objects.unlink(obj)
        except Exception:
            pass
    for obj, hide_render, hide_viewport in flag_backup:
        try:
            obj.hide_render = hide_render
            obj.hide_viewport = hide_viewport
        except Exception:
            pass
    try:
        cam = tmp.camera
        if cam is not None:
            cam_data = cam.data
            tmp.camera = None
            bpy.data.objects.remove(cam, do_unlink=True)
            if cam_data is not None and cam_data.users == 0:
                bpy.data.cameras.remove(cam_data)
    except Exception:
        pass
    try:
        bpy.data.scenes.remove(tmp)
    except Exception:
        pass


def render_part_thumbnail(part):
    """Render *part* to its current cache path. Returns True on success."""
    objects = _renderable_objects(part)
    if not objects:
        return False

    filepath = expected_file(part)
    if not filepath:
        raise RuntimeError("无法创建零件预览缓存目录")
    directory = os.path.dirname(filepath)
    os.makedirs(directory, exist_ok=True)

    tmp = _make_preview_scene()
    linked = []
    flag_backup = []
    previous_scene_engine = None
    try:
        # Bounds are computed from the evaluated objects in the real scene.
        try:
            bpy.context.view_layer.update()
        except Exception:
            pass
        depsgraph = bpy.context.evaluated_depsgraph_get()
        bounds = core.part_bounds(part, depsgraph=depsgraph, evaluated=True)
        if bounds is None:
            center = Vector((0.0, 0.0, 0.0))
            radius = 1.5
        else:
            center, radius, _lo, _hi = bounds

        for obj in objects:
            try:
                flag_backup.append((obj, bool(obj.hide_render), bool(obj.hide_viewport)))
                obj.hide_render = False
                obj.hide_viewport = False
            except Exception:
                pass
            try:
                tmp.collection.objects.link(obj)
                linked.append(obj)
            except Exception:
                continue

        direction = Vector((1.25, -1.6, 0.95)).normalized()
        cam = tmp.camera
        cam.location = center + direction * (radius * 4.0)
        cam.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
        cam.data.type = "ORTHO"
        cam.data.ortho_scale = max(radius * 2.2, 0.01)
        cam.data.clip_start = max(radius * 0.01, 0.001)
        cam.data.clip_end = radius * 20.0 + 100.0

        # Make sure the camera sits in the preview scene.
        try:
            if cam.name not in tmp.collection.objects:
                tmp.collection.objects.link(cam)
        except Exception:
            pass
        tmp.camera = cam

        tmp.render.filepath = filepath
        previous_scene_engine = tmp.render.engine
        bpy.ops.render.render(write_still=True, scene=tmp.name)
        return os.path.isfile(filepath) and os.path.getsize(filepath) > 0
    finally:
        _cleanup_preview_scene(tmp, linked, flag_backup)


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

def _schedule_timer(delay=0.05):
    global _timer_registered, _timer_delay
    if not _enabled or _timer_registered:
        return
    _timer_delay = delay
    _timer_registered = True
    try:
        bpy.app.timers.register(_process_queue, first_interval=delay)
    except Exception:
        _timer_registered = False


def schedule(part, notify=True):
    """Queue *part* for thumbnail generation if it is not already queued."""
    if part is None or not _enabled:
        return
    pid = core.part_id(part)
    if not pid:
        return
    if int(part.get(core.KEY_THUMB_REV, 0) or 0) < 1:
        try:
            part[core.KEY_THUMB_REV] = 1
        except Exception:
            pass
    if pid in _queue_ids:
        return
    _queue_ids.add(pid)
    _pending.add(pid)
    _queue.append(pid)
    if notify:
        _notify(pid)
    _schedule_timer(0.05)


def mark_dirty(part, notify=True):
    """Bump the thumbnail revision and queue a re-render."""
    if part is None:
        return
    try:
        rev = int(part.get(core.KEY_THUMB_REV, 0) or 0) + 1
        part[core.KEY_THUMB_REV] = rev
    except Exception:
        pass
    _errors.pop(core.part_id(part), None)
    schedule(part, notify=notify)


def mark_dirty_and_render(part):
    mark_dirty(part, notify=True)
    schedule(part, notify=True)


def _part_still_exists(part):
    try:
        return part.name in bpy.data.collections
    except Exception:
        return False


def _process_queue():
    global _timer_registered, _rendering, _current_id
    _timer_registered = False
    if not _enabled:
        return None
    if not _queue:
        return None

    pid = _queue.pop(0)
    _queue_ids.discard(pid)
    _current_id = pid
    _pending.discard(pid)
    _rendering = True
    try:
        part = core.find_part_anywhere(pid)
        if part is None or not _part_still_exists(part):
            _errors.pop(pid, None)
            return None

        rev = int(part.get(core.KEY_THUMB_REV, 0) or 0)
        if rev < 1:
            rev = 1
            try:
                part[core.KEY_THUMB_REV] = rev
            except Exception:
                pass
        if not _renderable_objects(part):
            _errors.pop(pid, None)
            _notify(pid)
            return None

        filepath = expected_file(part, rev)
        try:
            ok = render_part_thumbnail(part)
        except Exception as exc:
            ok = False
            _errors[pid] = "预览生成失败"
            print(f"[Parts Workbench] Thumbnail render failed for {part.name!r}: {exc}")
            traceback.print_exc()
        if ok and _part_still_exists(part):
            old_path = str(part.get(core.KEY_THUMB_PATH, ""))
            try:
                part[core.KEY_THUMB_PATH] = filepath
            except Exception:
                pass
            _store_image(part, filepath, rev)
            if (
                old_path
                and os.path.normcase(old_path) != os.path.normcase(filepath)
                and os.path.isfile(old_path)
            ):
                try:
                    os.remove(old_path)
                except Exception:
                    pass
            _errors.pop(pid, None)
            _notify(pid)
        elif not ok:
            _notify(pid)
    except Exception as exc:
        _errors[pid] = "预览生成失败"
        print(f"[Parts Workbench] Thumbnail queue error: {exc}")
        traceback.print_exc()
        _notify(pid)
    finally:
        _rendering = False
        _current_id = None
        if _queue:
            _schedule_timer(0.05)
    return None


def sync_scene(scene, notify=True):
    """Load available thumbnails and queue missing/outdated ones."""
    if not _enabled:
        return
    parts = core.list_parts(scene)
    for part in parts:
        try:
            rev = int(part.get(core.KEY_THUMB_REV, 0) or 0)
            if rev < 1:
                rev = 1
                part[core.KEY_THUMB_REV] = rev
        except Exception:
            rev = 1
        pid = core.part_id(part)
        path = str(part.get(core.KEY_THUMB_PATH, ""))
        expected = expected_file(part, rev)
        if path and os.path.isfile(path):
            if pid not in _images or _images[pid].get("path") != path:
                _store_image(part, path, rev)
            if not expected or os.path.normcase(path) != os.path.normcase(expected):
                schedule(part, notify=notify)
        else:
            if not _renderable_objects(part):
                continue
            schedule(part, notify=notify)
    if _queue:
        _schedule_timer(0.15)


# ---------------------------------------------------------------------------
# Part lifecycle helpers
# ---------------------------------------------------------------------------

def inherit_thumbnail(source, target):
    """Copy the source preview for a freshly duplicated part."""
    if source is None or target is None:
        return
    source_path = str(source.get(core.KEY_THUMB_PATH, ""))
    if not source_path or not os.path.isfile(source_path):
        schedule(target)
        return
    src_pid = core.part_id(source)
    src_entry = _images.get(src_pid)
    src_image = src_entry.get("image") if src_entry else None
    if src_image is None:
        src_image = _load_image_file(source_path)
    directory = ensure_cache_dir()
    if directory is None:
        schedule(target)
        return
    rev = int(target.get(core.KEY_THUMB_REV, 1) or 1)
    new_path = expected_file(target, rev)
    try:
        if os.path.normcase(source_path) != os.path.normcase(new_path):
            shutil.copyfile(source_path, new_path)
        target[core.KEY_THUMB_PATH] = new_path
        image = _load_image_file(new_path)
        if image is not None:
            _images[core.part_id(target)] = {
                "path": new_path, "rev": rev, "image": image,
            }
        else:
            schedule(target)
    except Exception:
        schedule(target)


def forget(part_id_value, path=None):
    """Drop cached data and the cache file for a deleted part."""
    _queue_ids.discard(part_id_value)
    _pending.discard(part_id_value)
    _errors.pop(part_id_value, None)
    try:
        while part_id_value in _queue:
            _queue.remove(part_id_value)
    except Exception:
        pass
    entry = _images.pop(part_id_value, None)
    if entry:
        image = entry.get("image")
        if image is not None:
            try:
                if image.users == 0:
                    bpy.data.images.remove(image)
            except Exception:
                pass
    if path:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass
