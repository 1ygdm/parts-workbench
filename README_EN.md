# Parts Workbench (Blender 5.2)

[简体中文](README.md) | English

Parts Workbench is a Blender 5.2 extension for **part-centric assembly modeling**. A reusable part is a Blender collection; an assembly instance is a collection instance of that part. Boolean cutters live in a separate helper library, while a dedicated workspace keeps the part library, assembly, part-local editing and native Blender panels in one place.

> The interface and the full manual are currently in Chinese. This page is an English overview; for complete documentation see the [Chinese README](README.md). English UI translations and documentation help are welcome.

![Assembly workspace](screenshots/demo_assembly.png)

## Features

- **Dedicated workbench workspace**: part library on the left, side-by-side 3D viewports, a Timeline below both views, and Blender's Outliner and Properties on the right.
- **Part definition vs. assembly instance**: author a part once as a collection, then drag its card into the main view to place collection instances. Editing the definition updates every instance.
- **Part cards**: thumbnails, hover highlighting, drag-and-drop placement, rename/duplicate/delete, preview refresh and context menus.
- **Local View editing**: enter a part, work on its definition with its Boolean helpers visible, then return to the assembly.
- **Boolean helper library**: the top-level `布尔库` collection and per-part `布尔·<part name>` collections are visible and editable in Outliner during part editing. Boolean modifiers are added manually in Blender's Properties editor; the extension intentionally does not create them automatically.
- **Mirror parts**: right-click a part card and choose X, Y or Z mirroring. The new part is an independent definition, retains parent hierarchies, mirrors Boolean helper collections, remaps manual Boolean modifiers and gets its own thumbnail.
- **Placement modes**: each part can store an ordered list of rotation presets. The first entry is used when dragging a new instance from the library. In part editing, switch modes to physically rotate the definition for easier access to a slanted face, while existing assembly instances keep their placement. Add, rename, reorder and delete modes from the placement menu; the menu also runs Blender's native Rotate around the part origin. Only pure rotations are stored. Placement modes are copied with duplicated parts, reflected with mirrored parts, and persisted.
- **Complete mode dropdown**: for meshes it offers Object, Edit, Sculpt, Vertex Paint, Weight Paint and Texture Paint; for armatures it offers Object, Edit and Pose. Unsupported modes are not offered.
- **Brush asset shelf awareness**: the custom toolbar moves above Blender's brush asset shelf in Sculpt and paint modes and returns when the shelf disappears.
- **Local and self-contained**: part and Boolean data are stored in the `.blend`; no database, network access or telemetry.

![Placement modes for a slanted-top part](screenshots/demo_placement_modes.png)

![Complete mode menu](screenshots/demo_mode_menu.png)

## Requirements and installation

- **Blender 5.2 LTS** (manifest minimum: 5.2.0). The current release has been built, installed and tested with **5.2.6 LTS** on Windows.
- UI interaction depends on Blender's GPU drawing and modal operators; headless mode does not show the custom interface, although core data operations and thumbnail rendering work there.

Download `parts_workbench-1.4.0.zip` (and its `.sha256` file) from the repository's **GitHub Releases** page. Build artifacts are not committed to the Git repository.

1. Start Blender 5.2.
2. Open **Edit ▸ Preferences ▸ Get Extensions**.
3. Use the top-right menu and choose **Install from Disk…**, then select the zip.
4. Confirm that **零件工作台 Parts Workbench** is enabled.

Command-line installation is also possible:

```powershell
blender --command extension install-file -r user_default -e parts_workbench-1.4.0.zip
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
5. During part editing, use the button above the toolbar to add/switch/reorder placement modes, and open the mode dropdown to switch between Object, Edit, Sculpt and paint modes.
6. Right-click a part card and use **生成镜像零件** (Generate Mirrored Part) to create a mirrored definition along X, Y or Z.

The interface labels are Chinese; the [Chinese README](README.md) contains the full manual, screenshots and validation notes.

## Known limitations

- Blender 5.2 only; the current release was verified on Windows with 5.2.6 LTS, not yet across every OS or every 5.2.x patch.
- The UI and full documentation are currently Chinese.
- Boolean modifiers are intentionally manual. The `+ 布尔物体` (+ Boolean Object) tool creates a helper object; it does not wire a modifier for you.
- The Boolean library is intentionally a plain Blender collection shown in the Outliner, not a separate card page.
- The custom mode dropdown covers the standard mesh and armature modes. Grease Pencil-specific modes and Particle Edit remain available through Blender's native mode entries.
- Placement modes store pure rotations around the part origin only (no translation or scale). A whole-part rotation is recorded only when all root objects rotate together around the origin; use the menu's **旋转当前模式** command for that. Because of the persistent custom modal overlay, Blender's inline Adjust Last Operation panel for `Shift+A` is not shown; press **F9** for the native operator panel.
- Part card thumbnails are rendered in the part's base orientation. Placement modes control the initial orientation in part editing and the default rotation of newly dragged instances.
- Mirroring normally bakes the reflection into transforms. In an extreme Blender context where baking is cancelled, the part is still generated but some objects may keep a mirrored negative scale.
- Upgrading a workspace from 1.1 or earlier rebuilds the area layout; custom extra areas are not preserved.
- The design target is one Blender main window and one View Layer. Multi-window and multi-view-layer use are not supported.

## Documentation and project layout

- [Chinese manual](README.md): complete workflow, controls, installation and validation record.
- [Changelog](CHANGELOG.md)
- [1.4.0 release notes](docs/release-notes/v1.4.0.md)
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
