# Parts Workbench (Blender 5.2)

[简体中文](README.md) | English

Parts Workbench is a Blender 5.2 extension for **part-centric assembly modeling**. A reusable part is a Blender collection; an assembly instance is a collection instance of that part. Boolean cutters live in a separate helper library, while a dedicated workspace keeps the part library, assembly, part-local editing and native Blender panels in one place.

> The interface and the full manual are currently in Chinese. This page is an English overview; for complete documentation see the [Chinese README](README.md). English UI translations and documentation help are welcome.

![Assembly workspace](screenshots/demo_assembly.png)

## Features

- **Dedicated workbench workspace**: part library on the left, side-by-side 3D viewports, a Timeline below both views, and Blender's Outliner and Properties on the right.
- **Part definition vs. assembly instance**: author a part once as a collection, then drag its card into the main view to place collection instances. Editing the definition updates every instance.
- **Part cards**: thumbnails, hover highlighting, drag-and-drop placement, rename/duplicate/delete, preview refresh and context menus. Card thumbnails use the part's **#1 placement mode**.
- **Local View editing**: enter a part, work on its definition with its Boolean helpers visible, then return to the assembly.
- **Boolean helper library**: the top-level `布尔库` collection and per-part `布尔·<part name>` collections are visible and editable in Outliner during part editing. Boolean modifiers are added manually in Blender's Properties editor; the extension intentionally does not create them automatically.
- **Mirror parts**: right-click a part card and choose X, Y or Z mirroring. The new part is an independent definition, retains parent hierarchies, mirrors Boolean helper collections, remaps manual Boolean modifiers and gets its own thumbnail.
- **Placement modes as a thumbnail strip**: each part can store an ordered list of rotation presets. In part editing, every mode appears as a preview thumbnail in the bottom strip. Click a preview to switch modes (physically rotating the definition while existing instances stay put), drag previews to reorder them, right-click for rotate/rename/delete, and use the trailing **+** to add a mode that copies the current rotation. The first entry is the drag default and drives the part-card thumbnail. A right-click rotate command runs Blender's native Rotate around the part origin. Only pure rotations are stored; modes are copied with duplicated parts, reflected with mirrored parts, and persisted.
- **Native top toolbar in part editing**: the 3D viewport header is shown by default, providing Blender's native Object/Edit/Sculpt/Paint mode switch, View/Select/Add/Object menus and transform controls. The custom old `+ Object`, Done button and mode-switch box were removed; the bottom bar keeps Back and `+ 布尔物体`.
- **Brush asset shelf awareness**: the mode preview strip and bottom bar move above Blender's brush asset shelf in Sculpt and paint modes and return when the shelf disappears.
- **Local and self-contained**: part and Boolean data are stored in the `.blend`; no database, network access or telemetry.

![Placement mode preview strip for a slanted-top part](screenshots/demo_placement_modes.png)

![Placement mode preview context menu](screenshots/demo_placement_menu.png)

![Blender native top toolbar in part editing](screenshots/demo_native_toolbar.png)

## Requirements and installation

- **Blender 5.2 LTS** (manifest minimum: 5.2.0). The current release has been built, installed and tested with **5.2.6 LTS** on Windows.
- UI interaction depends on Blender's GPU drawing and modal operators; headless mode does not show the custom interface, although core data operations and thumbnail rendering work there.

Download `parts_workbench-1.5.0.zip` (and its `.sha256` file) from the repository's **GitHub Releases** page. Build artifacts are not committed to the Git repository.

1. Start Blender 5.2.
2. Open **Edit ▸ Preferences ▸ Get Extensions**.
3. Use the top-right menu and choose **Install from Disk…**, then select the zip.
4. Confirm that **零件工作台 Parts Workbench** is enabled.

Command-line installation is also possible:

```powershell
blender --command extension install-file -r user_default -e parts_workbench-1.5.0.zip
```

To build from source:

```powershell
blender --command extension validate parts_workbench
blender --command extension build --source-dir parts_workbench --output-dir dist
```

## Quick start

1. Open `examples/PartsWorkbench_Start.blend` for an empty assembly with a six-part robot library, then drag part cards into the main 3D view.
2. Open `examples/PartsWorkbench_Demo.blend` for an assembled robot with six instances.
3. Open `examples/PartsWorkbench_Boolean.blend` to inspect the Boolean-helper workflow with a manually added Boolean modifier.
4. Open `examples/PartsWorkbench_Placement.blend` to see a slanted-top part with two placement modes. Enter part editing to see the “顶面朝上” (top face up) mode flatten the top while the placed instance keeps its original orientation.
5. During part editing, use the bottom placement-mode preview strip to click, drag, right-click or add modes, and use Blender's native top toolbar to switch between Object, Edit, Sculpt, paint modes and Add objects.
6. Right-click a part card and use **生成镜像零件** (Generate Mirrored Part) to create a mirrored definition along X, Y or Z.

The interface labels are Chinese; the [Chinese README](README.md) contains the full manual, screenshots and validation notes.

## Known limitations

- Blender 5.2 only; the current release was verified on Windows with 5.2.6 LTS, not yet across every OS or every 5.2.x patch.
- The UI and full documentation are currently Chinese.
- Boolean modifiers are intentionally manual. The `+ 布尔物体` (+ Boolean Object) tool creates a helper object; it does not wire a modifier for you.
- The Boolean library is intentionally a plain Blender collection shown in the Outliner, not a separate card page.
- Placement modes store pure rotations around the part origin only (no translation or scale). A whole-part rotation is recorded only when all root objects rotate together around the origin; use the right-click **旋转当前模式** command for that. Because of the persistent custom modal overlay, Blender's inline Adjust Last Operation panel for `Shift+A` is not shown; press **F9** for the native operator panel.
- Part card thumbnails and each mode preview are rendered asynchronously into the user cache. The card thumbnail follows the #1 mode; mode previews follow their own mode orientation and may update after rotation or geometry changes.
- The mode preview strip shrinks its tiles when a part has many modes and is intended for a single row.
- Mirroring normally bakes the reflection into transforms. In an extreme Blender context where baking is cancelled, the part is still generated but some objects may keep a mirrored negative scale.
- Upgrading a workspace from 1.1 or earlier rebuilds the area layout; custom extra areas are not preserved.
- The design target is one Blender main window and one View Layer. Multi-window and multi-view-layer use are not supported.

## Documentation and project layout

- [Chinese manual](README.md): complete workflow, controls, installation and validation record.
- [Changelog](CHANGELOG.md)
- [1.5.0 release notes](docs/release-notes/v1.5.0.md)
- [Maintainer release checklist](docs/RELEASING.md)

```text
parts-workbench/
├─ README.md / README_EN.md / CHANGELOG.md / LICENSE
├─ parts_workbench/          add-on source (matches the release zip)
├─ examples/                 .blend demo files
├─ screenshots/              documentation images
└─ docs/                     release notes and maintainer notes
```

## Feedback and contributing

Bug reports and feature requests are welcome through GitHub Issues. Please include the Blender version, the Parts Workbench version, reproduction steps and relevant console output. Pull requests and translation help are welcome.

## License

Parts Workbench is released under **GPL-3.0-or-later**. See [LICENSE](LICENSE) for the full text. This project is not affiliated with or endorsed by the Blender Foundation.
