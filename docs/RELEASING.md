# 发布与维护指南

本文件记录维护者发布新版本时的固定流程。用户安装与使用说明见 [README.md](../README.md)。

## 版本规则

- 扩展版本使用语义化版本 `MAJOR.MINOR.PATCH`。
- 同一版本号必须同时写入：
  - `parts_workbench/blender_manifest.toml` 的 `version`
  - `parts_workbench/__init__.py` 的 `__version__`
  - `README.md` / `README_EN.md` 中当前的安装包与版本说明
  - `CHANGELOG.md`
  - `docs/release-notes/v<version>.md`
- 场景数据结构和 workspace 布局版本有变化时，在 `CHANGELOG.md` 中说明兼容影响。

## 构建前

1. 确认工作区干净，没有 `.blend1`、测试配置、`dist/` 构建产物进入版本控制。
2. 更新版本号和 `CHANGELOG.md`。
3. 新建 `docs/release-notes/v<version>.md`，至少包含：
   - 本版亮点与修复；
   - 附件列表和 SHA-256；
   - Blender 兼容范围、已知边界；
   - 安装方式。
4. 如更新了界面或交互，重新生成 `screenshots/` 下相关截图。

## 本地构建与验证

在仓库根目录执行：

```powershell
blender --command extension validate parts_workbench
blender --command extension build --source-dir parts_workbench --output-dir dist
blender --command extension install-file -r user_default -e dist/parts_workbench-<version>.zip
```

建议在干净的 Blender 用户配置中完成安装验证，至少检查：

- 扩展清单版本、`maintainer`、`__version__`；
- 布局升级和示例文件加载（含 `PartsWorkbench_Placement.blend`）；
- 零件卡片新建/编辑/返回、`＋ 布尔物体`、布尔库与手动 Boolean 修改器；
- 零件编辑顶部默认显示 Blender 原生工具栏，旧的 `＋物体`、`完成`、自定义模式切换框不再出现；
- 摆放模式预览条的点击切换、拖动排序、右键旋转/重命名/删除、队尾 `＋` 新增，以及已有实例保持不动；卡片缩略图跟随 1 号位模式；
- 摆放模式预览图在模式旋转/几何变化后刷新，并与当前编辑朝向相互独立；
- 镜像零件、原生模式切换、绘制/雕刻模式工具栏避让；
- 保存并重新打开 `.blend` 后数据、模式顺序、缩略图与预览仍在。

## Git 提交与标签

```powershell
git add .
git commit -m "Release Parts Workbench <version>"
git tag -a v<version> -m "Parts Workbench <version>"
git push origin main
git push origin v<version>
```

构建出来的 zip 与 checksum 不提交到源码仓库。请把 `dist/parts_workbench-<version>.zip` 和对应 `.sha256` 作为 GitHub Release 附件上传。

## 创建 GitHub Release

1. 打开仓库的 **Releases → Draft a new release**。
2. 选择刚推送的标签 `v<version>`，标题例如 `v<version> — Parts Workbench <version>`。
3. 把 `docs/release-notes/v<version>.md` 的内容粘贴到 Release 描述中。
4. 上传构建好的 zip 与 `.sha256` 附件。
5. 核对所有平台的兼容说明，发布 Release。

如果已安装 GitHub CLI，也可以使用：

```powershell
gh release create v<version> dist/parts_workbench-<version>.zip dist/parts_workbench-<version>.zip.sha256 `
  --title "v<version> — Parts Workbench <version>" `
  --notes-file docs/release-notes/v<version>.md
```

发布后，回到 `README.md` / `README_EN.md` 检查当前版本和下载说明是否仍与最新 Release 一致。
