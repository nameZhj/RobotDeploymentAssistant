# Step 07: 右栏动作库（共有交集/同步日志）与命令终端监视器

> **前序依赖**：Step 04–06 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严禁破坏首页已有动作交互契约；严禁编写/运行单元测试。

---

## 1. 目标与边界

实现首页下半区右栏（55% 宽，最小 420px）`.dance-terminal-panel`：上部分为 **「动作库」**（`200ms` 选区变更防抖、多机共有交集、`[差异]` 兼容告警、双阶段齐步执行日志），下部分为 **「日志监视器」**（`200` 条上限、`[HH:MM:SS]` 四色着色、悬浮一键复制、清空），并将 Step 05–07 全部装配进 `HomeMainWindow`。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/tab_robot_control.html` | L150–182（`.workspace-right` / `.dance-terminal-panel`） | 动作库标题/数量徽章 `#ctrl-dance-count-tag` / `"刷新"`；滚动画布高度 `110..210px`；日志监视器标题与 `"清空"` |
| `upper_computer/web/css/style.css` | `.dance-category`, `.category-title`, `.dance-grid`, `.btn-dance`, `.btn-opening`, `.terminal-section`, `.terminal-output` | 紫色动作药丸按钮样式、四色日志高亮（`tx=#38bdf8`, `rx=#4ade80`, `system=#94a3b8`, `error=#f87171`） |
| `upper_computer/web/js/robot_control.js` | `fetchAndRenderDanceList`（200ms 防抖 + `_danceRequestId`）、`renderDanceGrid`、`appendTerminalLog`（200 行裁剪） | 多机交集标签（`待同步` / `正在同步 [X] 动作...` / `[A] 动作 (N 项)` / `共有动作 (N 项)` / `[A,B] 无共有动作` / `网络连接失败`）；离线快照提醒；`[差异]` 提示；`TWO_PHASE_EXEC_AT` 日志 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/dance_library_card.py`**（建议 `<= 250` 行）
   - `# @exports: DanceLibraryCard`
   - 顶栏：`"动作库"` + 状态数量标签 + `"刷新"` 按钮（`NoFocus`）。
   - 选区变动时启动 `200ms` 防抖定时器请求 `http_lower_bridge.fetch_dance_list_multi(...)`（后台线程执行），递增 `_dance_request_id` 丢弃过期回包。
   - 按分类（`.dance-category`）渲染自适应流式网格紫色 `.btn-dance` 按钮（若 `compatibility_warning` 非空则附加 `[差异]` 并设 Tooltip 显示详因；空交集时展示各机独立动作数量提示与离线快照提示）。
   - 点击动作按钮发射 `danceTriggered(cmd_str, alias, label)`；发送回调收到 `TWO_PHASE_EXEC_AT` 调度模式时，向日志监视器输出 `[SYNC DANCE] ... 两阶段齐步调度` 系统日志。
2. **`upper_computer/src/ui/home/command_log_monitor.py`**（建议 `<= 190` 行）
   - `# @exports: CommandLogMonitor`
   - 顶栏：`"日志监视器"` + `"清空"` 按钮；主体自带右上角悬浮 `"复制控制台输出"`（复用 Step 01 `ConsoleCopyMixin`）。
   - 内部保留最大 `200` 条记录环形缓冲（超出从头部裁剪），每条格式化 `[HH:MM:SS] <message>` 并按级别着四色：`tx` (`#38bdf8`)、`rx` (`#4ade80`)、`system` (`#94a3b8`)、`error` (`#f87171`)，自动滚动至底部。
3. **装配进 `upper_computer/src/ui/home/home_main_window.py`**（控制总行数 `<= 280` 行）
   - 完成顶部 `FleetTargetBanner` + 底部 45:55 两栏主工作区（`QSplitter` 或自适应 `QGridLayout` 比例 `9:11`，窄窗口自适应折叠安全）装配，接通全部指令回执、350ms 操作后状态复刷与弹窗触发。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 多机选 2 台以上自动切换为“共有动作交集”，单选切换回单机全量动作，提示文案与 `robot_control.js` 完全一致。
- [ ] `200ms` 防抖期间快速切换多台机器不会出现旧响应反向覆盖新列表。
- [ ] 日志监视器严格保留最多 `200` 条、按四色展示、支持右上角一键复制且 `1500ms` 恢复按钮文案。
- [ ] 首页主界面（顶部横幅 + 左栏姿态/方向盘/自定义命令 + 右栏动作库/监视终端）至此完成全部 1:1 等价拼装。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_robot_control.html:150-182`、`robot_control.js` 动作库与终端方法实现。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/dance_library_card.py upper_computer/src/ui/home/command_log_monitor.py upper_computer/src/ui/home/home_main_window.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="07"` 为 `done` 与 `verified_closure=true`。
