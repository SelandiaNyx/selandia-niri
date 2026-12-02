# 批次交接说明（Handover）

## 2026-12-02 · 跨生态动态主题、配置文件管理与功能化文案重构批次

- **统一跨生态动态主题（18 套深浅配色）与视觉收束**：
  - 构建 `niri/assets/miku/` 39 件实机检验素材并全部登记至 [`tools/deploy.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/deploy.py)（含 7 处托管部署路径：`niri`、`niri.service.d/10-gpu-render-guard.conf`、`selandia-niri.target`、`selandia-niri@.service`、`selandia-niri@wallpaper.service.d/10-audio-order.conf`、`selandia-lock@.service`、`niri-portals.conf`）。
  - [`theme_palettes.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/theme_palettes.py) 与 [`theme_renderers.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/theme_renderers.py) 扩展至 **18 套主题**（4 套初音主题皮肤 `miku_blueprint / miku_cyber / miku_snow / miku_sakura` + 14 套精选深浅调色板，默认深色模式、初音青 `#39C5BB` 与绯红 `#FF4D97` 强调色、紧凑圆角 `10/6/6/4/4/3 px` 与 WCAG AAA ≥ 7:1 文字对比度），同步覆盖控制中心 6 个 CSS 模块、三段式顶栏（顶部居中可扩展状态岛集成时钟）、SwayNC、Anyrun、SwayLock 与 Alacritty。
  - 新增 [`terminal_theme.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/terminal_theme.py)、[`fcitx5_theme.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/fcitx5_theme.py)、[`mpv_theme.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/mpv_theme.py) 并扩展 [`application_theme.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/application_theme.py)，实现跨生态动态同步（`Alacritty`、`Fish`、`Bash`、`btop`、`cava`、`Fcitx5+Rime`、`GTK 3/4`、`Qt 6/KDE`、`mpv`），默认输入法清单包含 `fcitx5-rime`，所有用户配置改动均记录在 0600 状态日志中并支持卸载还原。
- **全仓文案功能化重写与文档事实对齐**：
  - 将控制中心 25 个页面、浮层、主题名称、CLI 脚本、KDL 注释与项目文档全面改写为清晰、准确的功能描述，清除过期版本代号与失效文档链接。
- **左上角工作区顺序编号修复**：
  - 根因：[`niri/conf/workspaces.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/workspaces.kdl) 静态声明 `workspace "1".."10"` 导致 Niri 逆序插入占位工作区并将活跃动态工作区顶至 `11, 12, 13`。改为原生动态编号，实机恢复连续 `1, 2, 3…`。
- **移除顶部依赖条，升级模块内自动识别与一键安装**：
  - 全站 25 个控制中心页面彻底移除顶部 `DependencyStrip` 依赖条与侧栏 `+N` 徽章；[`omni_ui.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/omni_ui.py) 的 `bento_card(..., requires=...)`、控件行与动作网格自动检测系统已装软件包，仅在缺失软件的功能模块内联显示提示与一键安全安装按钮。
- **控制中心内置系统配置文件管理（第 25 页 `configs`）**：
  - 新增 [`config_files_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/config_files_backend.py)、[`panel_configs.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_configs.py) 及 [`polkit_helper.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/polkit_helper.py) 白名单写回机制，支持按「Niri 模块（17 份）/ 桌面组件（7 份）/ Arch 底层 `/etc`（11 份）」分类浏览、保存前强制语法校验（含真实 `niri validate`）、时间戳备份、一键撤销与热重载，并对 `/etc/fstab` 等关键系统文件强制只读保护。
- **系统包安全加固与剪贴板零卡顿+即时粘贴重构**：
  - 实机执行清理冗余包并安装 6 款推荐官方包；捕获并永久修复旧版 `pacman -Rns` 级联误删 `--asdeps` 核心守护进程问题，全仓统一改用 `pacman -Rn`。
  - 修复全仓 10 个模块中 `wl-copy` 误传 `capture_output=True` 导致 5 秒管道阻塞超时的根因；全面重写 [`clipboard_menu.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/clipboard_menu.py)（`size-prepared` 4K 预缩放 + 磁盘缩略图缓存 + 分批加载 + 原生 Wayland `zwp_virtual_keyboard_v1` 自动识别终端 `Ctrl+Shift+V` / 应用 `Ctrl+V` 选中即粘贴，`Shift+Enter` 仅复制）。

## 2026-12-01 · 模块化底层架构与全栈控制中心重构批次

- **精细化多文件配置架构（M1）**：
  - 将原先单文件膨胀的 Niri 配置按职责拆分为 [`niri/conf/00-environment.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/00-environment.kdl)、[`01-startup.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/01-startup.kdl)、[`layout.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/layout.kdl)、[`animations.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/animations.kdl)、[`layer-rules.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/layer-rules.kdl)、[`workspaces.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/workspaces.kdl)、[`windows.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/windows.kdl)、[`window-rules-games.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/window-rules-games.kdl) 及 [`conf/binds/{apps,windows,workspaces,media-system}.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/binds.kdl)；移除已淘汰的 `outputs.kdl`；`shortcuts.py` 升级为递归解析 `include`。
  - 拆分巨型 `appearance.py`（1,415 行）为 [`theme_palettes.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/theme_palettes.py) + [`theme_renderers.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/theme_renderers.py) + [`appearance.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/appearance.py)；拆分 `control_center.css`（1,292 行）为 `niri/shell/css/{shell,navigation,cockpit,components,overlays,motion}.css` 6 模块。
- **原生替代、冗余清理与推荐套件零重复（M2）**：
  - 彻底移除旧版启动器配置与外置 `polkit-kde-agent`、`blueman`、`network-manager-applet` 入口，统一由 Anyrun、Niri 原生截图/取色与控制中心原生 GTK3 页面接管。
  - [`software_deps.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/software_deps.py) 引入功能分类唯一性约束（`find_category_duplicates() == {}`），新增 `REDUNDANT_PACKAGES` 实时检测与 `experience_boost` 推荐增强包（`scx-scheds`、`satty`、`btop`、`gpu-screen-recorder`、`tesseract-data-chi_sim`、`lsp-plugins-lv2`），并配套可审计脚本 [`tools/system_optimize.sh`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/system_optimize.sh)。
- **动态性能调度模块（M3）**：
  - [`performance_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/performance_backend.py) 实现 `eco / balanced / performance / gaming` 四档跨子系统实时联动（`powerprofilesctl` + Niri `vrr` + PipeWire `clock.force-quantum` + SwayNC 自动勿扰 + 真实 Intel Core Ultra 7 270K Plus 与 Arc B580 `xe` `hwmon` 遥测），并由 `DynamicModeController` 在 [`island.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/island.py) 与 `~/.config/gamemode.ini` 中驱动工作 ↔ 游戏无感动态切换。
- **100% 真实后端与 7 层体检 + 一键载入默认配置（M4 & M5）**：
  - 新增 [`system_tweaks_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/system_tweaks_backend.py)、[`system_audit.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/system_audit.py) 与 [`factory_defaults.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/factory_defaults.py)，将 [`capability_registry.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/capability_registry.py) 全量 75 项控制能力升级为 **100% `wired=True`**；控制中心顶栏及「快照备份与引导」页内置事务式「一键载入默认配置」（自动快照、`niri validate` 门禁、一键撤回、默认保留显示器与本地渲染护栏）及 7 层只读系统体检。
- **前端视觉与顶栏升级（M6）**：
  - 全面焕新控制中心、顶栏与居中状态岛（支持实时模块显隐、GPU 温度/频率胶囊与 `· AUTO` 动态性能指示）、电源菜单、视觉剪贴板、Polkit/BlueZ 弹窗、Anyrun、SwayNC、SwayLock 与 Alacritty；全部新文件均已登记至 [`tools/deploy.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/deploy.py)。

## 2026-11-25 · MD3 前端重做与三段式顶栏重构批次

- **设计令牌与高对比体系（M1 & M1b）**：
  - 在 [`niri/shell/appearance.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/appearance.py) 新增 4 套深浅双模预设 `sakura`、`sora`、`lavender`、`mint`，升级 `DEFAULTS` 与 `MD3_SHAPE`，提供 `preset_label()` 显式单语/双语解析，保持 `test_i18n_ratchet.py` 零回退。
  - 提升全量预设的核心文字与容器对比度至 WCAG AAA（`TEXT_CONTRAST = 7.0`），并补齐 `secondary` 的 `4.5:1` 对比度保护。
  - 重写 `_render_panel`、`_render_eww`、`_render_swaync`、`_render_anyrun`、`_render_lock` 为高对比 MD3 Tonal Surface，并加入 GTK3 `@keyframes` 动效（`.reduce-motion` 下全面关闭）。
- **侧栏立绘与 SVG 图标素材（N2）**：
  - 在 `niri/assets/anime/` 新增透明抠图/锁屏 PNG 与 7 套彩色及 `-symbolic.svg` 矢量图标及 [`niri/assets/anime/README.md`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/assets/anime/README.md)，并全部登记至 [`tools/deploy.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/deploy.py) `REQUIRED_SOURCES`。
- **三段式顶栏与居中状态岛时钟重排（M2）**：
  - [`niri/shell/bar_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/bar_backend.py) 左侧升级为头像启动器 + 工作区 + 当前应用；中间可扩展状态岛空闲态集成媒体入口与居中时钟/日期（`.island-clock`，点击打开日历），同步调整 `geometry()` 的 `collapsed` 与右侧宽度并在三层均绑定 `reduce-motion` 开关；右侧移除时钟胶囊并增加 `bar-right` 标记。
  - [`niri/eww/input_region.rs`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/eww/input_region.rs) 扩展为 `clock || bar-right` 识别右侧窗口并经 `rustc` 实测零警告编译通过；新 `eww.yuck` 与 `eww.css` 经真实 Eww 0.6 守护进程解析通过。
- **控制中心、抽屉、电源菜单与外围模板换新（M3, M4, N3）**：
  - [`niri/shell/panel.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel.py) 为每种模式附加 `{mode}-window` 类；[`niri/shell/settings_navigation.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/settings_navigation.py) 升级为 224px MD3 Navigation Drawer；翻新 [`niri/shell/control_center.css`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/control_center.css)、[`niri/shell/style.css`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/style.css) 及外围回退模板（`swaync/style.css`、`swaylock/config`、`anyrun/style.css`）。
- **测试与实机验收（M5）**：
  - 同步更新受影响断言并新增 [`tests/test_sakura_redesign.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tests/test_sakura_redesign.py)；完整 `./check.sh` 与 1,047 项单元测试全绿；完成深/浅色控制中心、AI 抽屉、日历抽屉、电源菜单实机截图评审与细节修整。

## 2026-11-24 · 架构解耦、i18n 棘轮与回归加固批次

- **核心模块解耦（M1 & M2）**：
  - 将 2,400+ 行的 `Panel` 巨型类按职责拆分为 [`niri/shell/panel_ai.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_ai.py)、[`niri/shell/panel_appearance.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_appearance.py)、[`niri/shell/panel_audio.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_audio.py)、[`niri/shell/panel_quick.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_quick.py)、[`niri/shell/panel_system.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_system.py) 与共享工具模块 [`niri/shell/panel_support.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/panel_support.py)，`panel.py` 缩减至 ~850 行并保持所有旧符号重导出兼容；新模块均已登记至 [`tools/deploy.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/deploy.py) `REQUIRED_SOURCES`。
  - 将 [`niri/shell/appearance.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/appearance.py) 中 515 行的 `render_files()` 拆分为共享上下文 `_render_context()` 与按目标组件分发的纯渲染函数（`RENDERERS`），经 2,160 组参数矩阵差分校验输出 **100% 逐字节一致**。
- **回退模板对齐与脚本/Rust 加固（A2, A3, A4, A5, A6.2）**：
  - 同步基础回退模板 [`niri/swaync/config.json`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/swaync/config.json)（386/420 宽度与 `control-center-exclusive-zone: true`）及 [`niri/swaync/style.css`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/swaync/style.css) 顶部 `@define-color` 默认值。
  - [`niri/scripts/desktop`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/scripts/desktop) 将 `power|clipboard|clipboard-clear` 纳入免 `language_settings.py exec` 包装的快速路径；[`niri/conf/binds.kdl`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/conf/binds.kdl) 统一 `hotkey-overlay-title` 为单语中文；[`control.sh`](file:///home/SelandiaNyx/Selandia's%20Niri/control.sh) 在 `paru` 与 `yay` 均缺失时给出明确安装指引；[`niri/eww/input_region.rs`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/eww/input_region.rs) 对 `stacks()` 探测 JSON 的 `selected` 字段转义 `\` 与 `"`。
- **i18n 显式迁移、测试覆盖补齐与静默化（M3, M4, L1, L2）**：
  - 将 [`niri/shell/audio_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/audio_backend.py)、[`niri/shell/brightness.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/brightness.py)、[`niri/shell/display_backend.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/display_backend.py) 中全部 75 处内联 `"English · 中文"` 字符串迁移为显式 `tr(en, zh)`，并新增 [`tests/test_i18n_ratchet.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tests/test_i18n_ratchet.py) 锁定全库剩余双语字面量上限（169 处，严禁回升）。
  - 新增 [`tests/test_shell_controls_coverage.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tests/test_shell_controls_coverage.py) 直接覆盖 `wallpaper_controls`、`quick_controls`、`application_audio`、`bluetooth_controls`、`drawers`、`language_controls`、`scroll_guard`、`surface_registry` 与 `wallpaper_preferences`；拦截壁纸轮播单测中的 `log_rotation` stderr JSON 输出以保持测试输出整洁。
- **已知历史技术债记录（Worktree / Fresh Clone 证据依赖）**：
  - `tests/test_documentation.py` 会校验 `README.md` / `VALIDATION.md` / `docs/*.md` 中的全部相对链接（含 `.validation/daily-improve-*/` 等被 `.gitignore` 忽略的本地验证目录）。在全新 `git clone` 或新建 `git worktree` 中需复制或跳过未跟踪的 `.validation/` 历史目录；后续可考虑在 `test_documentation.py` 中对 gitignored 的历史证据路径按 `PORTABLE` 模式豁免。

## 2026-11-23 · 视觉重塑、事件驱动优化与空间清理批次

- **空间与死代码清理**：清理历史暂存目录（9.2 GB）与未引用的 `.validation/` 历史临时日志/截图，工作区占用由 **11 GB 降至 ~111 MB**；外部完整备份保存在 `~/Selandia-Niri-Backup-20261123/`（含 Git 标签 `backup/pre-optimize-20261123`）。
- **运行时与测试性能优化**：`wallpaper.py` 轮播改为 `select` + `AudioChanges` 事件驱动；`island.py` 与 `niri_events.py` 增加 `DesktopFeed.version` 增量门控与分钟级时钟缓存；`language_settings.py`、`appearance.py`、`wallpaper.py` 增加基于 `(path, mtime_ns, size)` 的 stat 缓存；`metrics.py` 按需流式解析 `pci.ids`（省去 ~4.4 MiB 常驻堆）；单测套件耗时由 **68.4s 降至 ~34.5s**。
- **半透明视觉升级**：当时默认不透明度由 `0.92` 调整为 `0.78`，9 套深浅主题升级为双色渐变与边框高光，修复 GTK3 `style.css` / `panel.css` / `control_center.css` 层叠优先级冲突。

## 2026-11-13 历史批次

Codex负责日常操作状态、资源调度、GPU接口核实、全量集成和发布；Gemini提供快捷入口、日历键盘与导航操作改进并独立审阅。主线随后修正窄屏按钮排布、导航焦点、普通滚轮切月与GPU覆盖表述。当前设置为18页；历史的17页、全项目最多3线程等描述不代表当前实现。

当前验收计数、安静环境资源对照、发布清单、原件与恢复入口见[本轮报告](.validation/daily-improve-20261113-release/REPORT.md)。历史批次记录保留在下方。

**交接时间**：2026-10-18 04:16 CST  
**交接背景**：Codex 在 03:57 因 OpenAI API 额度超限挂起后，由 Gemini 接力并调度本地 DeepSeek 大肥鱼（`dsh headless`）协同完成本轮未竟工作。

---

## 一、 本批次完成并已发布的工作 (`notification-rules-20261018`)

### 1. 核心功能实现
* **新增模块**：[`niri/shell/notification_rules.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/notification_rules.py)
  * 与 SwayNC 0.12.6 `configModel.vala` / `notification-model.vala` 行为完全一致。
  * 纯 Python 实现，使用 `gi.repository.GLib.Regex` 编译 PCRE 正则（支持命名捕获组等）。
  * 严格首规则匹配（First matching rule wins），AND 连接各字符串匹配字段。
  * `body` 禁用 `MULTILINE`，其余字段启用 `MULTILINE`，全部使用 `NOTEMPTY`。
  * `muted` 与 `ignored` 状态的通知完全静默（只进入 SwayNC 通知中心，灵动岛不再弹出预览）。
  * 支持 `override-urgency`（`low` / `normal` / `critical`）覆盖有效紧急程度。
* **缺省紧急度 Bug 修复与对齐**：
  * **根因**：SwayNC 0.12.6 在通知缺少 `urgency` hint 时使用 Vala 枚举缺省值 `Low` (0)。旧版临时代码默认回退至 `1` (Normal)，导致针对缺少 hint 的静默规则（如 `urgency: ^Low$`）无法在灵动岛正确生效并触发了 `AssertionError`。
  * **修复**：在 [`niri/shell/notification_events.py`](file:///home/SelandiaNyx/Selandia's%20Niri/niri/shell/notification_events.py) 与 `notification_rules.py` 中统一将缺失或非法 urgency 对齐为 `0` (`Low`)。
* **动态热重载**：
  * 在 `notification_events.py` 中订阅并响应 SwayNC 的 `ReloadConfig` 和 `ChangeConfigValue` D-Bus 调用与返回，无需重启进程即可即时热重载规则。
* **部署与依赖声明**：
  * 已将 `niri/shell/notification_rules.py` 加入 [`tools/deploy.py`](file:///home/SelandiaNyx/Selandia's%20Niri/tools/deploy.py) 的 `REQUIRED_SOURCES`。

### 2. 团队分工记录
* **DeepSeek 大肥鱼 (`dsh headless`)**：
  * 编写 `niri/shell/notification_rules.py` 初稿与基础单元测试。
  * 针对 SwayNC `urgency: Low (0)` 缺省回退编写全套单元测试用例（覆盖 `None`, `bool`, 负数, 越界等情况）。
* **Gemini**：
  * 定位并解决真实 SwayNC 守护进程中缺省紧急度的对齐问题。
  * 修改 `notification_events.py` 缺省处理与 `test_notification_probe.py` 验证断言。
  * 执行完整验证（`check.sh` 894 项全绿，真实 SwayNC 冒烟测试通过）。
  * 执行发布流程（打包、归档、增量发布与实时验证），维护证据链与文档。

### 3. 验证与发布结果
* **单元与冒烟测试**：
  * `test_notification_rules.py` 13 组测试全部通过。
  * `run_validation.py rules` 真实 SwayNC 冒烟通过（`PASS real SwayNC application rules, ordering, urgency and config reload`）。
  * 全量自检：894 项测试通过（893 通过，1 项环境跳过；分享包 889 通过，5 项环境跳过）。
* **增量发布与运行时激活**：
  * `publish.py` 成功将 10 个文件发布到正式目录，并重启受管 `selandia-niri@waybar.service`。
  * `post_publish.py` 校验全部通过：
    `{"source_matches": true, "supervisor_pid": 202544, "bridge_pid": 202661, "audio_matches_pactl": true, "muted": false, "volume": 100, "audio_subscribers": 1, "notification_policy_matches_swaync": true, "fresh_heartbeat": true, "preferences_unchanged": true}`
* **证据保存**：
  * 完整报告保存在 [`.validation/notification-rules-20261018/`](file:///home/SelandiaNyx/Selandia's%20Niri/.validation/notification-rules-20261018/)。
  * 离线分发包已输出至 `dist/selandia-niri-20261018-rules.tar.gz`。
  * `VALIDATION.md` 与 `docs/DEVELOPMENT.md` 已追加最新进展说明。

---

## 二、 Codex 后续接手推荐事项

1. **当前桌面状态**：
   * 运行极其平稳，用户配置与各项常驻服务保持完好。
   * 灵动岛通知与 SwayNC 过滤规则已完全对齐一致。
2. **待跟进或用户关注的后续任务**：
   * **Chrome 最大化遮挡**：独占区机制已实测生效，可继续留意复杂多屏或缩放切换时的表现。
   * **休眠黑屏排查**：目前尚无真实物理硬件复现日志，可参考 `docs/RESUME_DIAGNOSTICS.md` 继续采集。
   * **桌面整体向完整 DE 靠拢**：继续观察日常通知交互、外设热插拔以及常驻资源占用。


## 2026-10-19 Codex 接手复核补充

上文是 Gemini 在 10 月 18 日的交接快照。接手时已核对该批次正式目录全部 10 个文件的 SHA-256、分发包与发布记录，均一致。

发现并复现一处边界偏差：SwayNC 0.12.6 对缺少或类型不为 BYTE 的 urgency 使用 Low (0)，但对 BYTE 数值 3–255 使用 Normal (1)。此前将两类输入都设为 Low，会让按 Normal 静默的通知仍在灵动岛弹出。10 月 19 日补丁在接收 D-Bus 时统一转换后再匹配规则，保留缺省 Low 行为；DeepSeek 补充全部 256 个 BYTE 值及错误类型测试。

“完全一致”需限定为已验证的输入和场景：桥接进程启动前已存在的、仅驻留 SwayNC 内存中的配置覆盖，当前 API 无有效配置读取接口，不能据磁盘内容保证重建一致。muted/ignored 在此均指抑制灵动岛预览，通知中心是否保留由 SwayNC 自行决定。当前修订的复现、验证及发布结果见 [.validation/notification-urgency-20261019/REPORT.md](.validation/notification-urgency-20261019/REPORT.md)。

## 2026-10-19 panel-refresh 接手

Gemini 留下的 `panel-refresh-20261019` 批次在 DeepSeek 凭证缺失和 4 分钟打印上限处中断。主代理接手三个产品文件的代码复核与生命周期修复，Gemini 补做原生探针与视觉审查；完整检查、分享包、原生证据和发布范围见 [.validation/panel-refresh-20261019/REPORT.md](.validation/panel-refresh-20261019/REPORT.md)。

控制中心现在只刷新可见且已映射的页面；声音页由一个六类设施的 pactl 事件订阅加 30 秒校准驱动，销毁时异步回收。其他设置页仍在窗口构造时执行各自原有的一次性读取，不在本批次懒加载范围内。

## 2026-10-19 panel-polish 收尾

`panel-refresh-20261019` 的后续项已收在 `panel-polish-20261019`：完整 smoke 的普通窗口检测、display_probe 过期 mode、声音页检测占位、Quick 刷新反馈、System 指标首样本基线和侧栏英文宽度。完整 smoke、906 项检查/分享包与 107 项原生交互通过；记录见 [.validation/panel-polish-20261019/REPORT.md](.validation/panel-polish-20261019/REPORT.md)。


## 2026-10-28 · MD3 交付验收

- 交接基准：控制中心维持普通浮动对话框层叠形态，包含 17 项分类（划分为 4 组，默认应用与语言归入 System）；布局设左侧 AI 抽屉（宽 440）与右侧 Calendar 抽屉（宽 420）；共享 MD3 角色与圆角规范、草稿支持；未访问页面免构造、已访问页缓存并在隐藏时挂起只读活动（不阻塞写入），后台 worker 并发上限为 3。外观动态继承用户偏好（font13/.92 仅为审计夹具配置而非默认）。
- 通知视觉对齐：通知视觉对齐已落实，外宽 420px（内部 386px + 内边距 32px + 边框 2px），顶部在合成器预留顶栏基础上追加 12px 间隙；最终原生验证记录于 DELIVERY.md。
- 验收与基准证据：
  - 单元与原生交互：2026-10-25 单元测试运行 919 项，0 失败、0 错误、1 跳过；2026-10-27 原生面板 107 项交互全通（27.874s）；10 项专用原生用例覆盖中文 13 日历、2 项动效几何、Quick 懒加载冷启、Media 隐藏跟随、壁纸积压与跟随、Calendar 20 常规/窄屏/短视口。
  - 历史受控资源 A/B 记录（2026-10-27 归档，原暂存目录已清理）：每分支 60 周期（Control/AI/Calendar 各 20），首映射耗时从基线 0.115762s 降至候选 0.048003s，关闭态 RSS 由 249736 KiB 降至 151420 KiB；数据基于受控测试夹具（非真实空闲或零泄漏证明，计上下文切换而非系统唤醒）。
  - 历史完整集成跑测（2026-10-27 归档）：93.458s PASS，产出 27 张 PNG（当时 17 设置页与全部菜单/抽屉），涵盖隔离会话中的显示设置独立回退看门狗、私有字体选择器、无 PAM 锁屏就绪及 6 次私有顶栏重载，源码 148 文件及偏好无损。
- 发布状态判定：2026-10-28 MD3 交付版本（历史归档）；最终验收及导出结果见 `.validation/md3-20261028-release/DELIVERY.md`。


## 2026-10-30 · MD3 发布后补充审计与排查交接（历史归档）

**交接背景**：
整理发布后两项遗留排查项（内存对象留存与透明背景对比度）的归档结论。

### 一、 遗留问题诊断结果与结论

1. **窗口与测试夹具留存根因（历史归档，原暂存目录已清理）**：
   - **40 个窗口留存**：基线分支与候选分支在强制 GC 后均留存恰好 40 个窗口弱引用（Control 20 + AI 20，Calendar 阶段不再增加），表明窗口包装对象的存活由底层 GTK3/GLib 的 C 引用循环所致，**两分支表现完全相同，非 MD3 新版引入的泄漏**。
   - **1 个测试夹具留存**：候选分支留存的 1 个夹具对象，已确认属于已移除的临时资源探测脚本内部测试夹具的 `self.window` 交叉引用留存，**与产品代码 `panel.py` 的销毁逻辑无关**。
   - **处置决策**：**不修改、不削弱任何正式产品代码**（维持原有正常销毁语义，避免盲目弱化检查）。

2. **半透明背景文本对比度排查（历史归档，原暂存目录已清理）**：
   - **分析纠偏**：确认 GTK CSS 原生支持 `text-shadow`；当时全部 **324 组不透明角色配对达成 100% 合规（$\ge 4.5:1$）**，仅在极值纯黑/纯白叠加条件透明度测试中有 15 组 `on_surface_variant` 处于 4.0853~4.498 之间（后续已在 2026-11-25 全面提升核心文本与容器对比度至 WCAG AAA ≥ 7:1）。

### 二、 正式发布环境与测试核验

- **文件完整性**：正式环境全量 227 个已激活文件校验和与 `.validation/md3-20261028-release/activated-hashes.json` **100% 一致（0 差异）**。
- **全量自检与单元测试**：执行 `./check.sh --tests`，**919 项测试全部通过（耗时 66.324s，0 失败、0 错误、1 项跳过）**，配置校验、JSON 校验、Shell/Python 语法及 GTK 主题校验全绿。
- **运行进程复核**：Niri 混成器、Eww 顶栏、SwayNC 通知服务、壁纸及锁屏服务均保持正常运行，用户外观偏好（909d）完好无损。

### 三、 Codex / ChatGPT 恢复后的接手建议

1. **无需实施回滚或紧急补丁**：对象留存和对比度两项记录均已查明边界与根因，证明现行正式发布版本安全、稳定且符合预期。
2. **后续目标规划（向完整 DE 演进）**：
   - 如需追求极限对比度，可在下一功能迭代期按 `CONTRAST_CAUSE_20261030.md` 采纳微调方案。
   - 关注真实硬件睡眠/唤醒（结合 `docs/RESUME_DIAGNOSTICS.md`）及真实 Polkit 鉴权接入。
   - 推进工作区托盘管理与外设热插拔感知等长程 DE 功能建设。

