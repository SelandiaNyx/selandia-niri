# 桌面完善进度

持续目标：增加实用功能、降低常驻开销、统一外观，使 Selandia Niri 更接近完整桌面环境。现有设置中心、壁纸管理、通知、锁屏、启动器和 Rust 顶栏作为基础，保留用户设置及回滚能力。

2026-10-13 批次实现事件驱动的焦点/工作区、减少无变化顶栏刷新、工作区 ID 跳转修复，以及日历主题和日期复制。DeepSeek 分担性能审查与回归测试，Gemini 分担界面审查与日历实现。证据以本批次实际日志为准，不把历史结果当作当前通过。

同日后续批次补齐 AI 停止入口和 Ctrl+. 快捷键。DeepSeek 提交后台初稿，Gemini 提交界面修改后达到命令时间上限；主代理复核并修正历史传输截止时间、取消/错误竞争和现有异步封装的异常转换，完成隔离回归。取消成功后不保存该轮，保留新草稿，已开始保存的回复正常完成；关闭面板仍保留原有后台完成行为。证据见 [验证记录](../.validation/ai-cancel-20261013/REPORT.md)。

同日续做批次完成壁纸页三合一与顶栏独占区（Chrome 客户端最大化避让）：壁纸页不再分“资源库／播放集／播放设置”切页，顶栏预留从 `layout.struts` 改为灵动岛图层声明 layer-shell 独占区，`struts.top` 归零。代码发布后必须重启受管 Eww 才能在正式会话生效；本次已重启并实测预留 67px、真实 Chrome 最大化窗口为输出高减 67、灵动岛展开不改变窗口几何。证据见 [验证记录](../.validation/wallpaper-unified-20261013/REPORT.md)。

本批次进展：

- 2026-10-19 控制中心打磨：修复完整 smoke 对已改为普通窗口的设置页仍等待 layer；display_probe 在缩放后重新读取当前 mode；声音页加入检测占位、Quick 手动刷新按钮忙碌反馈、System 进入时 prime 指标基线并 50ms 后首采、侧栏 190→215px。新增时钟、prime 首样本和音量 N/A 回归；完整 smoke、906 项单元/分享包和 107 项原生交互通过。证据见 [验证记录](../.validation/panel-polish-20261019/REPORT.md)。

- 2026-10-19 控制中心只刷新可见且已映射的页面：quick/media、sound、system 分别门控；声音改为 sink/source/server/card/sink-input/source-output 六类设施的 pactl 事件订阅加 30 秒校准，读取或操作期间到达的事件保留到下一次读取，销毁时异步关闭并回收监听。主代理复核生命周期并修复标题栏时钟在非 quick 页冻结、系统信息隐藏读取与未启动线程 join；Gemini 负责原生探针扩展与视觉审查。证据见 [验证记录](../.validation/panel-refresh-20261019/REPORT.md)。

- 2026-10-19 读取 Gemini 交接并核对原发布校验值；修正 urgency BYTE 越界应为 Normal、缺失或错误类型应为 Low 的分支。DeepSeek 分担字节范围和类型测试，主代理负责真实守护进程复现、修复及发布验证；见 [接手复核](../.validation/notification-urgency-20261019/REPORT.md)。

- 2026-10-18 通知可见性规则批次让灵动岛支持 SwayNC notification-visibility 规则，包括按顺序匹配、静音/忽略应用通知抑制弹出、紧急度覆盖与缺省 Low 规则对齐。DeepSeek (大肥鱼) 分担规则匹配器初稿与单元测试，Gemini 负责整合缺省紧急度、全套真实 SwayNC 冒烟与回归验证；证据见 [验证记录](../.validation/notification-rules-20261018/REPORT.md)。
- 2026-10-18 音量／亮度快捷键改用灵动岛或通知回退，消除两处同时提示；静音状态加入音频事件采样，支持音量数值不变时的静音／取消静音反馈。DeepSeek 编写隔离命令测试，主代理实现并验证 IPC、音频事件与原生顶栏布局；证据见 [验证记录](../.validation/osd-feedback-20261018/REPORT.md)。
- 2026-10-16 通知批次接入 SwayNC 勿扰／抑制／中心可见状态，匹配通知服务返回的 ID 与关闭信号，修复勿扰下仍弹出灵动岛及已关闭预览残留。服务重启、ID 重用和后台监听断线均在隔离会话验证；DeepSeek 分担纯策略与测试，主代理整合真实消息流并核对协议语义。证据见 [验证记录](../.validation/notification-policy-20261015/REPORT.md)。
- 2026-10-15 弹窗修复批次将控制中心从 OVERLAY 图层改为普通浮动窗口，保留圆角、玻璃阴影与低不透明度降噪。隔离桌面复现旧版遮挡和点击失效，修复后独立对话框获得焦点并接收实际指针点击；实际文件／目录／字体选择和分级确认框正常显示，取消保留草稿。DeepSeek 补充使用说明，主代理负责实现与验证；证据见 [验证记录](../.validation/panel-dialogs-20261015/REPORT.md)。
- 2026-10-15 批次把顶栏音量改为 PulseAudio sink/server 订阅，媒体改为 MPRIS 名称、属性与 Seeked 信号订阅，保留 30 秒校准、突发合并与断线重连。进度按 Position、Rate 和单调时钟本地更新；控制中心打开期间的播放器刷新仍沿用原逻辑。
- 同批次日历改用原生 GTK 按钮网格，月份和星期随应用中英文选择切换，支持键盘导航、ISO 周数和日期复制；已验证宽窄屏与明暗主题。证据见 [验证记录](../.validation/event-feeds-20261014/REPORT.md)。

后续工作仍需推进：

- 休眠黑屏尚无真实硬件复现和定位结论。隔离锁屏就绪与用户 PAM 通过不能代替挂起/唤醒验收，按现有 RESUME_DIAGNOSTICS.md 继续采集。
- 顶栏独占区依赖受管 Eww 重启：更新 `bar_backend.py`、`eww_input.py` 或 `eww/input_region.rs` 后按 [维护指南](MAINTENANCE.md) 重启顶栏并复核独占区，否则窗口会再次被顶栏覆盖。
- 完整 DE 体验还需对日常通知、外设连接、会话恢复和长期运行逐项观察；本批次通过不表示总目标全部完成。

开发保持在持久暂存目录；先完成回归和原生渲染，再用明确文件清单增量发布。无需重启 Niri 合成器；需要顶栏独占区生效时只重启受管 Eww 组件。权限只在确需桌面总线/套接字时提权，不改变系统的全局权限策略。

- 2026-10-28 MD3 交付验收：见下方章节。
- 2026-11-23 视觉重塑与运行时优化：默认不透明度调整为 `0.78`，9 套双色渐变主题统一顶栏、灵动岛、控制中心、通知与启动器质感；完成常驻进程降唤醒、stat 缓存、流式 `pci.ids` 读取与 GTK4 CSS `parsing-error` 强校验。
- 2026-11-24 模块解耦重构：将 `panel.py` 拆分为 6 个页面/支持 mixin 模块，`appearance.py:render_files` 拆分为按目标分发的纯渲染器；迁移 `audio_backend`、`brightness`、`display_backend` 至显式 `tr(en, zh)` 并建立 `test_i18n_ratchet.py` 棘轮测试与 9 个 UI 控制模块的直接单元测试（共 1,038 项单测全绿）。
- 2026-11-25 MD3 前端重做与三段式顶栏重构：新增 `sakura`/`sora`/`lavender`/`mint` 4 套深浅预设（正文/容器对比度 ≥ 7:1、`secondary` ≥ 4.5:1）；顶栏重排为左启动器头像+工作区+应用、中可扩展状态岛集成时钟（点击打开日历）、右状态与 `bar-right` Rust 识别；翻新控制中心导航抽屉、抽屉、电源菜单、通知、启动器与锁屏模板。
- 2026-12-01 模块化架构与全栈控制中心重构：将 Niri 配置拆分为 `niri/conf/*.kdl` + `niri/conf/binds/*.kdl`；控制中心 CSS 拆分为 `niri/shell/css/*.css`（6 模块）；主题引擎拆分为 `theme_palettes.py` + `theme_renderers.py` + `appearance.py`；移除旧版 `fuzzel`、`pavucontrol`、`blueman`、`network-manager-applet`、`polkit-kde-agent` 与 `niri/conf/outputs.kdl`；实现 75 项真实后端能力、动态性能调度、`system_audit.py` 7 层体检与事务式 `factory_defaults.py`；托管部署路径扩展至 7 项（含 `niri.service.d/10-gpu-render-guard.conf` 与 `selandia-niri@wallpaper.service.d/10-audio-order.conf`）。
- 2026-12-02 跨生态动态主题、配置文件管理与功能化文案重构：新增第 25 个设置页（系统与 Niri 配置文件管理）、扩展至 18 套深浅主题（4 套初音皮肤 + 14 套调色板）、默认包含 `fcitx5-rime`，并落地跨生态动态主题同步（`Alacritty`、`Fish`、`Bash`、`btop`、`cava`、`Fcitx5+Rime`、`GTK 3/4`、`Qt 6/KDE`、`mpv`）；同步完成全仓界面文案、CLI 文本、KDL 注释与项目文档的功能化重写与事实纠偏。

## 2026-10-28 · MD3 交付验收（历史归档）

- 架构与并发约束：控制中心维持普通浮动对话框层叠形态；当时 17 项分类条目编组为 4 组；左侧挂接 AI 抽屉（宽 440），右侧挂接 Calendar 抽屉（宽 420）；共享 MD3 角色设计与圆角规范、表单草稿支持；后台 worker 线程池并发限制为 3。
- 页面生命周期与渲染：未访问页面一律禁止预构造；已访问页面常驻缓存，但在隐藏状态下挂起只读后台活动（写入通道与安全看门狗不受挂起限制）；单帧时钟负责驱动表面不透明度与抽屉滑动。动态承接当前用户偏好。
- 通知视觉对齐：外宽 420px（内部 386px + 内边距 32px + 边框 2px），顶部除合成器预留顶栏外追加 12px 间隙；归档验证记录于 `.validation/md3-20261028-release/DELIVERY.md`。
- 历史自动化与原生证据：
  - 单元测试（2026-10-25）运行 919 项，0 失败、0 错误、1 跳过；107 项原生面板交互（2026-10-27，历时 27.874s 全部通过）。
  - 历史受控资源 A/B 评测（原暂存目录已清理）：每组 60 周期（Control/AI/Calendar 各 20 次），首映射时间基线 0.115762s vs 候选 0.048003s，关闭态 RSS 249736 KiB vs 151420 KiB；测量采用受控夹具（非真实空闲或零泄漏绝对证明，统计指标为上下文切换而非系统唤醒）。
  - 历史全集成验收：93.458s PASS，产出 27 张 PNG（当时 17 设置页及所有菜单/抽屉），验证隔离会话中的显示设置独立回退看门狗、私有字体选择器、无 PAM 锁屏就绪及 6 次顶栏重启，148 项源码及用户偏好无篡改。
- 发布状态：2026-10-28 归档版本；最终验收与导出记录见 `.validation/md3-20261028-release/DELIVERY.md`。
