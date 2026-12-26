# Changelog

All notable changes to Parts Workbench are documented here.
Versioning follows Semantic Versioning; the extension manifest and `__version__` always carry the same version.

## 1.5.0 (2026-12-26)

### Added

- **Placement-mode preview strip** in the part editor: every placement mode is represented by a rendered preview tile with index, name, active border and first-mode **默认** marker.
- Preview tiles support left-click switching, press-and-drag reordering, a right-click menu (**旋转当前模式/旋转此模式**, **重命名此模式…**, **删除此模式**) and a trailing **+** tile that copies the active mode rotation and activates the new mode.
- Per-mode thumbnail rendering/cache; previews track each mode's target rotation and regenerate after mode rotation or geometry changes.
- Part-card thumbnails now use the **#1 placement mode** and refresh when the first mode, its rotation, or the mode order changes.
- New screenshots for the native toolbar, the preview strip and the preview context menu.

### Changed

- Part editing now shows Blender's native 3D viewport header by default (mode switch, View/Select/Add/Object, transform controls).
- The custom bottom `+ 物体`, `完成` and mode-switch controls were removed. The bottom bar keeps **返回** and **＋布尔物体**; objects are added through the native Add menu or `Shift+A`.
- Alternate exit entries in the sidebar and View menu were relabeled **返回零件库**, and the `exit_edit` operator label now uses the same wording.
- The old placement pill/menu was replaced by the preview strip and its context menu.
- The card thumbnail cache key now includes the first mode rotation; existing 1.4.0 projects regenerate affected thumbnails automatically.

### Notes

- Scene schema remains 4 and workspace layout version remains 3; no destructive file migration is required.
- Mode previews and card thumbnails are cached in the Blender user cache and are not packed into `.blend` files.
- Mode previews are rendered relative to the active source rotation via camera compensation, so editing a mode does not bake that edit rotation into other preview images.

## 1.4.0 (2026-12-26)

### Added

- **Placement modes** for every part:
  - ordered list of pure rotations around the part origin, persisted in the `.blend`; the first entry is the default rotation for newly dragged instances;
  - a dedicated **摆放: <current mode>** control above the part-editor toolbar, with a menu to switch modes, add a mode (copying the current rotation), rename, move up/down and delete; the first entry is marked as the drag default;
  - switching modes physically rotates the part definition for editing, while all placed instances keep their world transforms (their empty transforms are counter-rotated);
  - **旋转当前模式** selects all part root objects (including Boolean helpers) and invokes Blender's native Rotate with the pivot fixed at the part origin; whole-part rotations around the origin are automatically recorded into the active mode;
  - modes persist across saving and reopening; files are written with the base orientation and the active mode is reapplied on activation;
  - duplicated parts keep all modes; mirrored parts reflect mode rotations; old files automatically gain a unit-rotation “默认” mode;
  - scene schema raised from 3 to 4.
- New example `examples/PartsWorkbench_Placement.blend`: a slanted-top part with a “默认” mode and a “顶面朝上” mode that makes the top flat; the placed instance stays in the default orientation.

### Notes

- Part card thumbnails still render the part's base orientation; placement modes affect edited orientation and the default rotation of new instances.
- Due to the persistent custom modal overlay, the inline Adjust Last Operation panel after `Shift+A` remains hidden; press **F9** for Blender's native operator panel.

## 1.3.1 (2026-12-25)

### Fixed

- Fixed Blender not actually returning to Object Mode after leaving Sculpt, Vertex Paint, Weight Paint or Texture Paint. The previous mode normalization missed `PAINT_VERTEX`, `PAINT_WEIGHT` and `PAINT_TEXTURE`, which also caused later mirror operations to fail with “无法烘焙镜像变换”.
- Fixed mirroring when the top-level `零件库` or `布尔库` collection had its viewport visibility turned off. Mirror now temporarily reveals the required collection path while baking, then restores the original visibility.
- Hardened mirror preparation to force Object Mode, select a suitable active object, use a protected operator context and retain reflected transforms if Blender still cancels scale baking.
- Mode detection now prefers the object's real mode and is aligned with Blender's paint-mode identifiers.

### Added

- Complete mode menu:
  - Mesh: Object, Edit, Sculpt, Vertex Paint, Weight Paint, Texture Paint.
  - Armature: Object, Edit, Pose.
  - Other object types show only the modes Blender supports; with no active object the standard modes remain visible but disabled.
- Dedicated mode icons and accurate checked-state display for the new modes.
- Brush asset shelf avoidance now also applies in Vertex Paint and Texture Paint.

## 1.3.0

### Added

- Part cards now have a **生成镜像零件 / Generate Mirrored Part** context submenu with X, Y and Z axes. Mirrored parts are independent definitions, preserve parent hierarchies and Boolean helper collections, remap manual Boolean modifier references, and regenerate their own thumbnails.
- The editor toolbar now automatically moves above Blender's brush asset shelf (Sculpt and paint modes), and restores its position afterwards.

### Fixed

- Fixed card-list scrolling direction and automatic scrolling to newly created, duplicated or mirrored cards.
- Fixed world-position drift for child objects when duplicating parts with parent hierarchies.
- Maintainer metadata changed to **一根呆猫**.

## 1.2.0

### Added

- New workspace layout with two side-by-side 3D viewports, a Timeline below them, an Outliner on the right and a Properties editor below the Outliner.
- Native-style mode dropdown in the part editor toolbar.
- **＋ 布尔物体** toolbar menu and top-level `布尔库`, with one per-part `布尔·<零件名>` helper collection.
- Boolean helper objects are shown and edited together with their owning part, while assembly instances still contain only the part collection.
- Manual Boolean modifier workflow (the extension does not add modifiers automatically).

### Removed

- Removed the old toolbar `修改器` and `…` buttons; modifiers are now managed in the native Properties editor.

## 1.1.0 and earlier

Initial part-assembly workflow: part definitions as collections, collection-instance assembly in the main view, card drag-and-drop, Local View part editing, hover highlighting, thumbnail caching, rename/duplicate/delete, and the assembly/definition separation used as the foundation for later versions.
