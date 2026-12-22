---
description: Unturned 汉化工具（unturned-zh-tool）的项目架构、Unturned 底层踩坑经验、UI/性能规范与测试发布纪律
---

# AGENTS.md — 开发经验与项目规范

本文档沉淀 `unturned-zh-tool`（未转变者汉化）自初版至 `v1.6.0` 的核心开发经验、Unturned 底层机制踩坑记录与工程协作规范，供后续迭代直接遵循。

---

## 1. 项目结构与产品边界

- **技术栈**：Python 3.11+（`.venv`）、PySide6、UnityPy、PyOpenGL、Pillow、PyInstaller（GPL-3.0 开源）。
- **代码分层**：
  - `src/unturned_translator/*.py`：UI 页面与渲染层（6 大主页面：`workshop_page.py` 批量处理、`manual_page.py` 人工汉化、`comparison_page.py` 版本对照、`map_locations_page.py` 地图地名汉化、`asset_browser_page.py` 资产浏览器、`settings_page.py` 设置）。
  - `src/unturned_translator/core/*.py`：纯逻辑与数据解析层（`.dat` 读写、版本对照、Excel 导出/导回、纯 `Schinese` 汉化包导出、地图地名、Steam 路径识别、资产与配方解析、Unity 资产解包与图标路径管理）。
  - `src/UnturnedTranslator.*` 为早期遗留目录，现行功能开发与维护全部在 `src/unturned_translator/` 下进行。
- **产品边界**：
  - 已明确移除 AI 翻译、词库、草稿箱功能，后续迭代不要重新引入。
  - 页面信息密度高时，优先将详情/预览做成弹出面板或独立子窗口（如资产详情底部上滑抽屉 `asset_detail_sheet.py`、地图雷达预览子窗 `map_preview_window.py`），并将全局偏好统一归口至「设置」页。
  - 界面保持克制简洁，避免在页面顶部堆砌长段说明文字卡片。

---

## 2. Unturned 底层机制与避坑指南

### 2.1 地图地名汉化：必须采用原生无侵入 `Schinese.dat` 方案
- **游戏加载机制**（经 `Assembly-CSharp.dll` 与 `UnturnedDat.dll` 实测验证）：
  - `PlayerDashboardInformationUI.createLocationNameLabels()` 会取每个可见 `LocationDevkitNode.locationName`，将空格替换为下划线（`locationName.replace(" ", "_")`），不区分大小写查找 `Level.info.getLocalization()`。
  - `LevelInfo.getLocalization()` 按优先级读取：
    1. `<MapRoot>/Schinese.dat`（通过 `ReadDataWithoutHash` 加载，**不影响联机文件校验**）
    2. `<LocalizationRoot>/Maps/<MapName>.dat`
    3. `<MapRoot>/English.dat`
  - 结果缓存在 `cachedLocalization` 中，持续整个游戏会话（修改后需重启游戏生效）。
- **严格约束**：
  - `Level.hierarchy` 与旧版 `Environment/Nodes.dat` **只能只读解析**（用于提取地名与主地图/非主地图坐标），**严禁直接修改**，否则会导致传送点失效、联机校验失败及 Steam 验证文件后被还原。
  - 写入 `<MapRoot>/Schinese.dat` 时必须保留原有 `Name` / `Description` / `Loading_*` / `Tip_*` 词条与注释，使用 `.bak` 备份 + 原子替换；清空译文时仅移除对应地名键，不得误删 `English.dat` 原有键。
  - 键名中不能包含空格或多余冒号（空格一律转 `_`）。

### 2.2 配方（Blueprints）解析与合成树
- **双格式兼容**：Unturned v3.25+ 绝大多数原版与新模组采用嵌套语法 `Blueprints [ { InputItems ... OutputItems ... CategoryTag ... Operation ... } ]`，同时也存在旧版扁平格式 `Blueprints N` / `Blueprint_i_*`，解析器（`core/assets.py`）必须同时支持两者。
- **关键语义**：
  - `Delete false` 表示非消耗工具，应归入 `extra_tools`，不可当成消耗材料。
  - `OutputItems` / `InputItems` 中的 `this` 指向当前资产自身。
  - 需识别 `Operation`（如 `RepairTargetItem`、`FillTargetItem`）、`Skill_Level`、`RequiresHeat` 与官方 `CategoryTag` GUID 映射。
- **合成树防坑要点**：
  - **副产物返还环路**：例如 `Stacked Logs -> Wall + 9 Logs` 这类拆解/返还配方，当 `owner` 出现在输出列表中且不是该配方的目标主产物（`owner_in_outputs and prod.key != rec.key`）时，不得作为该原材料的 `craft_producers`，否则会导致递归死循环或基础材料数量暴涨。
  - **GUID-only 材料归一**：仅有 GUID 没有 ID 的输入项在递归 `build_crafting_tree()` 和 `aggregate_base_materials()` 前，必须先通过已解析资产补齐统一的 `eff_id` / `eff_guid`，防止重复计数或 `KeyError`。
  - **跨模组依赖**：工坊地图常引用其他模组及原版物品作为合成材料，资产浏览器需保持多选模组/地图能力，并默认支持挂载游戏本体 `Unturned/Bundles` 作为原版底座。

### 2.3 Unity 3D 资产预览与 2D 图标离屏渲染
- **载具/模型透明镂空坑（关键）**：
  - Unturned 的标准/可喷漆载具材质会把 Smoothness / Paintable Mask 存在贴图的 **Alpha 通道**中，而非透明度。
  - 在透明背景 FBO 上离屏渲染 2D 图标时，若用 `GL_RGBA` 作为 `glTexImage2D` 内部格式，会导致车身大面积变透明。**修复方式**：源数据仍按 `GL_RGBA` 传入，但 OpenGL 内部格式必须使用 `gl.GL_RGB`，且不透明几何体固定 `glColor4f(r, g, b, 1.0)`。
- **枪械默认配件装配**：
  - 武器模型本体往往只含裸枪身，3D 预览与图标渲染需结合资产配置自动装配默认弹匣及附件（瞄具/握把/枪口等）。
- **图标存储与命名规范**：
  - 默认保存目录为软件同级 `Icons/`（自动创建，允许在「设置」页自定义与恢复默认）。
  - 采用扁平目录 + `<32位小写GUID>.png` 命名，避免不同工坊模组数字 ID 冲突；无 GUID 的极少数旧资产回退 `noguid_<stem>_<id>_<sha1[:8]>.png`；读取时向下兼容旧版 `<Name>_<ID>.png`。
- **流式加载与高性能渲染架构**：
  - **GUI 线程零阻塞**：扫描完毕后自动启动流式 3D→2D 图标生成；后台工作线程完成 UnityPy 解包与 C-float 顶点打包（`array('f').tobytes()`），并缓存贴图解码（LRU）与 `MasterBundle.dat` 配置、限制已加载 bundle 缓存数量。
  - **单帧预算与视口优先**：主线程仅执行轻量的离屏 OpenGL 绘制（复用 MSAA FBO 缓存，单次定时器 tick 严格限制 `<= 6 ms` 时间预算）；列表滚动或筛选时动态提升当前可见卡片的渲染优先级；PNG 编码落盘交给独立后台线程（`compress_level=1` + 临时文件原子替换）。

---

## 3. UI 交互与工程质量规范

- **大目录防卡死**：目录扫描、批量处理、版本对照、导出等 I/O 密集操作一律使用异步任务（`async_worker.py`）；选定路径自动加载时必须支持取消/忽略过期任务并在加载期间防护重复点击刷新，防止界面未响应。
- **快捷键统一管理**：新增高频操作统一注册到 `shortcuts.py`，并自动接入「设置」页供用户自定义按键绑定。
- **窗口缩放适配**：所有新增面板与表格需支持窗口自由缩放与高 DPI，不写死过宽的固定像素布局。
- **FluentWindow + QOpenGLWidget 避坑**：主窗体基于 `PySide6-Fluent-Widgets` 的 `FluentWindow`，因内嵌了 3D 预览 `QOpenGLWidget`，**必须保持 `setMicaEffectEnabled(False)` 并显式配置 `setCustomBackgroundColor`**；在 Windows 上开启 Mica 会与 `QOpenGLWidget` 的原生合成表面冲突，导致透明底色变成纯黑并使浅色模式下侧边栏与标题栏文字隐身。
- **编码与文件写回**：读写 `.dat` 保持原有格式与注释风格，采用备份或临时文件原子替换避免中途崩溃损坏原文件。

---

## 4. 测试、打包与发布流程

### 4.1 自动化测试
在项目根目录运行（PowerShell 5.1 用 `;` 分隔命令，不使用 `&&`）：
```powershell
.venv\Scripts\python.exe -m unittest test_features -v
$env:QT_QPA_PLATFORM='offscreen'; .venv\Scripts\python.exe -m unittest test_ui -v
```
- `test_ui.py` 在 Windows + Qt `offscreen` 平台下多窗体销毁时偶发退出码抖动；若用例全部 `ok` 仅进程收尾异常，可复跑一次确认稳定通过。
- 测试代码中**严禁硬编码本机绝对路径**，需要引用本地样本时必须使用 `Path(__file__).resolve().parent / "样本" / ...` 并在缺失时自动跳过。

### 4.2 PyInstaller 打包检查（`packaging/build_exe.py`）
- **统一英文命名**：`dist/unturned-zh-tool-v<version>.exe`。
- **发版版本号同步**：
  1. `src/unturned_translator/__init__.py`（`__version__`）
  2. `pyproject.toml`（`version`）
  3. `packaging/version_info.txt`（运行 `packaging/build_exe.py` 时自动更新）
- **3D 资产打包必保依赖**（曾引发 `v1.4.0` 打包后无法读取 3D 资产）：
  - `--collect-data UnityPy`、`--collect-data archspec`
  - `--collect-binaries fmod_toolkit`、`etcpak`、`astc_encoder`、`texture2ddecoder`
  - `--hidden-import OpenGL.platform.win32`、`--collect-submodules OpenGL.arrays`
- 打包完成后建议抽检 `build/*/PKG-00.toc`，确认 `fmod.dll`、`QtOpenGL`、`QtOpenGLWidgets`、`_etcpak_none.pyd`、`_texture2ddecoder.pyd` 均已打入。

### 4.3 文档与 Release 分工
- `README.md` 仅展示**当前版本面向用户的完整功能与使用方式**，不写版本迭代过程或修复口吻（如“彻底解决 XXX 卡顿”“修复了 XXX”）。
- 变更记录、问题修复说明、SHA-256 校验值统一写入 GitHub Release Notes。

---

## 5. 数据安全、隐私与 Git 纪律

- **数据安全**：
  - 严禁修改 `样本/` 下任何测试样本、任何原版 `English.dat` 以及地图结构文件（`Level.hierarchy`、`Environment/Nodes.dat`）。
- **隐私红线**：
  - 每次 `git commit` / `git push` 前检查变更中不得包含个人真实邮箱、本机用户名或盘符绝对路径。
  - Git 提交身份固定使用 GitHub noreply 邮箱，避免泄露个人邮箱。
- **暂存纪律**：
  - 不要盲目使用 `git add -A`，防止将本地测试目录或未跟踪产物（如 `样本/`、`Icons/`、`icon/`、`M0-样本验证记录.md`、`dist/`、`build/`）误提交到公共仓库；优先使用 `git status` 审查后精确 `git add`。
