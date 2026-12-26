# SPDX-License-Identifier: GPL-3.0-or-later
"""Off-screen part thumbnail rendering.

Thumbnails are rendered with Blender's Workbench engine into a temporary scene
and cached as PNGs in the user cache directory.  A small queue keeps the UI
responsive: one thumbnail is rendered per timer tick.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
import traceback

import bpy
from mathutils import Quaternion, Vector

from . import core

RENDER_SIZE = 384
RENDERABLE_TYPES = {"MESH", "CURVE", "SURFACE", "FONT", "META", "CURVES"}
TMP_SCENE_NAME = "__parts_workbench_preview__"
TMP_CAMERA_NAME = "__parts_workbench_camera__"
MODE_PREVIEW_VERSION = 1
MODE_PREVIEW_PREFIX = "modeprev_"

_queue = []
_queue_ids = set()
_mode_queue = []          # [(part_id, mode_id)] one render per timer tick
_mode_queue_ids = set()
_mode_pending = set()
_mode_images = {}         # cache path -> Image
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
    _mode_queue.clear()
    _mode_queue_ids.clear()
    _mode_pending.clear()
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
    _mode_queue.clear()
    _mode_queue_ids.clear()
    _mode_pending.clear()
    _errors.clear()
    _images.clear()
    _mode_images.clear()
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


def _coerce_quat(value):
    try:
        q = value if isinstance(value, Quaternion) else Quaternion(value)
        if abs(float(q.w))+abs(float(q.x))+abs(float(q.y))+abs(float(q.z)) < 1e-9:
            return None
        return q.normalized()
    except Exception:
        return None


def _rotation_signature(value):
    """Short stable key for a rotation; empty for the identity rotation."""
    q = _coerce_quat(value)
    if q is None:
        return ""
    if abs(abs(float(q.w)) - 1.0) <= 1e-9:
        return ""
    # Canonicalize the quaternion sign so q and -q map to the same key.
    components = [float(q.w), float(q.x), float(q.y), float(q.z)]
    first_nonzero = next((c for c in components if abs(c) > 1e-12), 0.0)
    if first_nonzero < 0.0:
        components = [-c for c in components]
    payload = "|".join(f"{c:.6f}" for c in components)
    return hashlib.sha1(payload.encode("ascii")).hexdigest()[:10]


def _part_revision(part, rev=None):
    if rev is None:
        try:
            rev = int(part.get(core.KEY_THUMB_REV, 0) or 0)
        except Exception:
            rev = 1
    return max(int(rev), 1)


def expected_file(part, rev=None):
    """Cache path for the current (or given) revision of *part*.

    The card thumbnail shows the part in its current #1 placement mode, so a
    non-identity default rotation becomes part of the cache key.  Parts whose
    first mode is the identity keep the historical filename.
    """
    directory = ensure_cache_dir()
    if directory is None:
        return ""
    pid = core.part_id(part) or "noid"
    rev = _part_revision(part, rev)
    signature = ""
    try:
        signature = _rotation_signature(core.default_placement_quaternion(part))
    except Exception:
        signature = ""
    if signature:
        return os.path.join(directory, f"thumb_{pid}_{rev:04d}_m{signature}.png")
    return os.path.join(directory, f"thumb_{pid}_{rev:04d}.png")


def mode_preview_expected_file(part, mode, rev=None):
    """Cache path for one placement mode's preview image."""
    directory = ensure_cache_dir()
    if directory is None:
        return ""
    pid = core.part_id(part) or "noid"
    rev = _part_revision(part, rev)
    try:
        mode_id = str(mode.get("id", "") or "noid")
        q = _coerce_quat(mode.get("rotation"))
        rotation_key = _rotation_signature(q) if q is not None else "bad"
    except Exception:
        mode_id = "bad"
        rotation_key = "bad"
    raw = f"{pid}|{mode_id}|{rev}|{rotation_key}|v{MODE_PREVIEW_VERSION}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return os.path.join(directory, f"{MODE_PREVIEW_PREFIX}{pid}_{digest}.png")


def _mode_preview_prefix(part_id_value):
    return f"{MODE_PREVIEW_PREFIX}{part_id_value}_"


def _prune_mode_previews(part, keep_paths):
    """Remove mode-preview cache files that no longer belong to *part*."""
    directory = ensure_cache_dir()
    if not directory:
        return
    pid = core.part_id(part) or "noid"
    prefix = _mode_preview_prefix(pid)
    keep = {os.path.normcase(os.path.abspath(p)) for p in keep_paths if p}
    try:
        names = os.listdir(directory)
    except Exception:
        return
    for name in names:
        if not name.startswith(prefix):
            continue
        full = os.path.join(directory, name)
        if os.path.normcase(os.path.abspath(full)) in keep:
            continue
        try:
            if os.path.isfile(full):
                os.remove(full)
        except Exception:
            pass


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


def _load_mode_image(path):
    if not path or not os.path.isfile(path):
        return None
    image = _mode_images.get(path)
    if image is not None:
        try:
            if image.name in bpy.data.images:
                return image
        except Exception:
            pass
    image = _load_image_file(path)
    if image is not None:
        _mode_images[path] = image
    return image


def get_mode_image(part, mode):
    """Return the cached preview image for one placement mode (draw-safe)."""
    if part is None or mode is None:
        return None
    path = mode_preview_expected_file(part, mode)
    if not path:
        return None
    image = _mode_images.get(path)
    try:
        if image is None or image.name not in bpy.data.images:
            return None
    except Exception:
        return None
    return image


def is_mode_pending(part, mode):
    if part is None or mode is None:
        return False
    try:
        key = (core.part_id(part), str(mode.get("id", "")))
    except Exception:
        return False
    return key in _mode_pending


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


def _source_rotation_for(part):
    """Rotation currently applied to the part definition while editing it."""
    try:
        from . import ui
        runtime = getattr(ui, "runtime", None)
        if (
            runtime is not None
            and getattr(runtime, "placement_part_id", "") == core.part_id(part)
            and getattr(runtime, "placement_rotation", None) is not None
            and not getattr(runtime, "placement_saving", False)
        ):
            q = _coerce_quat(runtime.placement_rotation)
            if q is not None:
                return q
    except Exception:
        pass
    return Quaternion((1.0, 0.0, 0.0, 0.0))


def _render_preview(part, filepath, target_rotation):
    """Render the part as if rotated by *target_rotation*.

    The part definition is never modified.  A rigid rotation of an object can
    equivalently be shown by rotating the preview camera by the inverse amount
    around the part.  This keeps already placed instances untouched (no
    temporary source or instance transforms).  When the source is currently
    rotated by a placement mode, the camera delta also accounts for that active
    source rotation.
    """
    objects = _renderable_objects(part)
    if not objects:
        return False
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
        base_rotation = (-direction).to_track_quat("-Z", "Y")
        source_q = _source_rotation_for(part)
        target_q = _coerce_quat(target_rotation) or Quaternion((1.0, 0.0, 0.0, 0.0))
        # Desired image is target_q * part.  The current source is source_q *
        # part; rotating the desired scene by source_q * target_q^-1 gives the
        # existing source and tells us how to rotate the camera instead.
        delta_q = (source_q @ target_q.inverted()).normalized()
        cam = tmp.camera
        cam.location = center + delta_q @ (direction * (radius * 4.0))
        cam.rotation_mode = "QUATERNION"
        cam.rotation_quaternion = (delta_q @ base_rotation).normalized()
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


def render_part_thumbnail(part):
    """Render *part* to its card cache path using the #1 placement mode."""
    try:
        target = core.default_placement_quaternion(part)
    except Exception:
        target = Quaternion((1.0, 0.0, 0.0, 0.0))
    return _render_preview(part, expected_file(part), target)


def render_mode_preview(part, mode):
    """Render one placement mode's preview to its deterministic cache path."""
    if mode is None:
        return False
    q = _coerce_quat(mode.get("rotation")) or Quaternion((1.0, 0.0, 0.0, 0.0))
    filepath = mode_preview_expected_file(part, mode)
    if not filepath:
        raise RuntimeError("无法创建零件预览缓存目录")
    return _render_preview(part, filepath, q)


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


def schedule_mode_previews(part, notify=True):
    """Load or queue the preview images for every placement mode of *part*."""
    if part is None or not _enabled:
        return
    pid = core.part_id(part)
    if not pid:
        return
    modes = core.placement_modes(part)
    expected_paths = []
    current_keys = set()
    can_render = bool(_renderable_objects(part))
    loaded = False
    queued = False
    for mode in modes:
        try:
            mode_id = str(mode.get("id", ""))
        except Exception:
            mode_id = ""
        if not mode_id:
            continue
        key = (pid, mode_id)
        current_keys.add(key)
        path = mode_preview_expected_file(part, mode)
        if path:
            expected_paths.append(path)
        if path and os.path.isfile(path) and os.path.getsize(path) > 0:
            had_image = path in _mode_images
            if _load_mode_image(path) is not None:
                if not had_image:
                    loaded = True
                continue
        if not can_render:
            continue
        if key in _mode_queue_ids:
            queued = True
            continue
        _mode_queue.append(key)
        _mode_queue_ids.add(key)
        _mode_pending.add(key)
        queued = True
    if _mode_queue:
        kept = []
        for queued_key in _mode_queue:
            if queued_key[0] == pid and queued_key not in current_keys:
                _mode_queue_ids.discard(queued_key)
                _mode_pending.discard(queued_key)
            else:
                kept.append(queued_key)
        _mode_queue[:] = kept
    _prune_mode_previews(part, expected_paths)
    if queued:
        _schedule_timer(0.05)
    if notify and loaded:
        _notify(pid)


def ensure_card_thumbnail(part, notify=True):
    """Make sure the part-card preview matches the current #1 mode."""
    if part is None or not _enabled:
        return False
    pid = core.part_id(part)
    if not pid:
        return False
    rev = _part_revision(part)
    expected = expected_file(part, rev)
    current = str(part.get(core.KEY_THUMB_PATH, ""))
    if expected and os.path.isfile(expected) and os.path.getsize(expected) > 0:
        if os.path.normcase(current) != os.path.normcase(expected):
            try:
                part[core.KEY_THUMB_PATH] = expected
            except Exception:
                pass
            image = _store_image(part, expected, rev)
            if image is not None:
                if notify:
                    _notify(pid)
                return True
        else:
            entry = _images.get(pid)
            if entry is not None and entry.get("path") == expected:
                return True
            image = _store_image(part, expected, rev)
            if image is not None:
                if notify:
                    _notify(pid)
                return True
    schedule(part, notify=notify)
    return False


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


def _process_part_queue_item():
    global _current_id
    pid = _queue.pop(0)
    _queue_ids.discard(pid)
    _current_id = pid
    _pending.discard(pid)
    try:
        part = core.find_part_anywhere(pid)
        if part is None or not _part_still_exists(part):
            _errors.pop(pid, None)
            return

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
            return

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
        _current_id = None


def _process_mode_queue_item():
    pid, mode_id = _mode_queue.pop(0)
    key = (pid, mode_id)
    _mode_queue_ids.discard(key)
    try:
        part = core.find_part_anywhere(pid)
        if part is None or not _part_still_exists(part):
            return
        mode = core.get_placement_mode(part, mode_id)
        if mode is None:
            return
        if not _renderable_objects(part):
            return
        filepath = mode_preview_expected_file(part, mode)
        if not filepath:
            return
        try:
            ok = render_mode_preview(part, mode)
        except Exception as exc:
            ok = False
            print(f"[Parts Workbench] Mode preview failed for {part.name!r}: {exc}")
            traceback.print_exc()
        if ok and _part_still_exists(part):
            image = _load_mode_image(filepath)
            _notify(pid)
            if image is None:
                return
        else:
            _notify(pid)
    except Exception as exc:
        print(f"[Parts Workbench] Mode preview queue error: {exc}")
        traceback.print_exc()
        _notify(pid)
    finally:
        _mode_pending.discard(key)


def _process_queue():
    global _timer_registered, _rendering, _current_id
    _timer_registered = False
    if not _enabled:
        return None
    if not _queue and not _mode_queue:
        return None
    _rendering = True
    try:
        if _queue:
            _process_part_queue_item()
        elif _mode_queue:
            _process_mode_queue_item()
    finally:
        _rendering = False
        _current_id = None
        if _queue or _mode_queue:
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
    try:
        kept = []
        for key in _mode_queue:
            if key[0] == part_id_value:
                _mode_queue_ids.discard(key)
                _mode_pending.discard(key)
            else:
                kept.append(key)
        _mode_queue[:] = kept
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
    try:
        prefix = _mode_preview_prefix(part_id_value)
        for cache_path in list(_mode_images.keys()):
            if os.path.basename(cache_path).startswith(prefix):
                image = _mode_images.pop(cache_path, None)
                if image is not None and image.users == 0:
                    try:
                        bpy.data.images.remove(image)
                    except Exception:
                        pass
        directory = ensure_cache_dir()
        if directory:
            for name in os.listdir(directory):
                if name.startswith(prefix):
                    try:
                        os.remove(os.path.join(directory, name))
                    except Exception:
                        pass
    except Exception:
        pass
    if path:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass
