# SPDX-License-Identifier: GPL-3.0-or-later
"""Parts Workbench — a part-centric modelling workflow for Blender 5.2.

Each part definition is a Blender collection in the part library.  The assembly
view displays independent Collection Instance objects, so moving/rotating a
placed part never edits its definition.  The dedicated workspace presents two
3D viewports (assembly and parts browser/editor) with an Outliner and Properties
editor on the right and a Timeline below the 3D views.  Editing a part also
shows its per-part Boolean helper collection, which is stored separately in the
top-level Boolean library and is never included in assembly instances.
"""

from __future__ import annotations

import bpy

from . import core, gfx, operators, panels, thumbnails, ui

__version__ = "1.5.0"

CLASSES = (
    ui.PARTS_WORKBENCH_OT_overlay_modal,
    *operators.classes,
    *panels.classes,
)


@bpy.app.handlers.persistent
def _on_undo_post(*args):
    try:
        window = ui._get_window()
        scene = ui._get_scene(window)
        if scene is not None:
            core.normalize_scene(scene)
            thumbnails.sync_scene(scene)
    except Exception:
        pass
    ui.on_undo_post(*args)


def register():
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except Exception as exc:
            print(f"[Parts Workbench] Failed to register {cls!r}: {exc!r}")
            raise
    ui.install()
    panels.register_menus()
    try:
        bpy.app.handlers.load_post.append(ui.on_load_post)
    except Exception:
        pass
    try:
        bpy.app.handlers.save_pre.append(ui.on_save_pre)
    except Exception:
        pass
    try:
        bpy.app.handlers.save_post.append(ui.on_save_post)
    except Exception:
        pass
    try:
        bpy.app.handlers.undo_post.append(_on_undo_post)
    except Exception:
        pass


def unregister():
    for handler_list, handler in (
        (bpy.app.handlers.load_post, ui.on_load_post),
        (bpy.app.handlers.save_pre, ui.on_save_pre),
        (bpy.app.handlers.save_post, ui.on_save_post),
        (bpy.app.handlers.undo_post, _on_undo_post),
    ):
        try:
            handler_list.remove(handler)
        except Exception:
            pass
    panels.unregister_menus()
    ui.uninstall()
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
