# Step 01: 主题令牌、阻塞遮罩、Toast 过滤与通用控件原语

> **前序依赖**：无（本步为首页纯 Python 重构第一块基石）。  
> **严格禁止**：严禁改动 `main` 分支；严禁删除或修改 `upper_computer/web/*` 与 `app.py`；严禁编写/运行单元测试。

---

## 1. 目标与边界

建立与首页 `web/css/style.css` 及 `web/js/api.js` / `web/js/app.js` **100% 视觉及交互一致**的首页原生 PySide6 基础控件层，严格与舞台编导工作台（`src/ui/design_system/ugc_v3_qss.py`）的局部 QSS 隔离（首页控件仅通过专属 `objectName` 与局部样式作用域生效，绝不污染 `MainStudioWindow`）。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/css/style.css` | `:root`（L1–104）、全局滚动条与 `.card`/`.btn-*`、`.ops-console-strip`（`var(--ops-console-h, 126px)`）、`.help-tooltip-*`、`.console-wrapper` | 精确复刻 `#0a0e17` / `#111827` / `#00d2ff` / `#00f0ff` / `#10b981` / `#f59e0b` / `#ef4444` / `#8b5cf6`、渐变按钮、`6/10/16px` 圆角 |
| `upper_computer/web/js/api.js` | `_silentEndpoints`、全局阻塞遮罩（L24–95）、`showToast`（L686–726）、`validateRobotId`、`escapeHtml` | `500ms` 延迟遮罩 + `100ms` 计时；Toast 过滤（抑制不含“复制”的 `success`/`info`）；ID 正则与禁词校验 |
| `upper_computer/web/components/modals.html` | `#toast-container` | 右下角浮层容器层级与最大宽度 |
| `upper_computer/web/js/app.js` | `initGlobalCopyEnhancers`、`opsConsoleExpanded` 本地存储记忆 | 所有控制台右上角悬浮 `"复制控制台输出"` -> `"已复制"`（`1500ms`）；可折叠日志条 `126px` / `62%` 状态记忆 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/__init__.py`**（约 25 行，`# @file: src/ui/home/__init__.py`）
   - 随每步递增导出首页子模块符号。
2. **`upper_computer/src/ui/home/home_theme.py`**（建议 `<= 220` 行）
   - `# @exports: HOME_PALETTE, HOME_RADIUS, build_home_stylesheet, apply_card_shadow, validate_robot_id`
   - 集中定义 `HOME_PALETTE`（一字不差对应 `style.css :root`）与作用域限定的 `build_home_stylesheet()`（通过 `#HomeRoot` / `#WizardModal` / `#OpsModal` 选择器限定，不干扰 `MainStudioWindow`）。
   - 提供 `validate_robot_id(raw: str) -> Tuple[bool, str, str]`：等价移植 `1..20` 位 `^[A-Z0-9_-]{1,20}$`、转大写、拒绝 `ALL`、`,`、`|`。
3. **`upper_computer/src/ui/home/home_overlays.py`**（建议 `<= 260` 行）
   - `# @exports: BlockingProgressOverlay, ToastManager, HelpBubbleIcon`
   - `BlockingProgressOverlay(QWidget)`：`start_wait(label="正在处理")` 启动 `500ms` 单次定时器，未完成才显示半透明深色卡片 + 动画青色进度条 + `100ms` 刷新的 `"已等待 X.Xs"` 标签；`finish_wait()` 停止定时器并隐藏（支持嵌套引用计数，静默请求跳过）。
   - `ToastManager(QObject)`：复刻 `showToast(msg, toast_type="info", duration_ms=4000, show_copy=None)`——**若 `toast_type in ("success", "info")` 且 `"复制" not in msg` 直接静默返回**；仅展示 `error`/`warning` 及复制成功通知，右上角固定堆叠于父窗口右下角并附带 `"复制"` 按钮（写入 `QApplication.clipboard()`）。
   - `HelpBubbleIcon(QWidget)`：圆形 `?` 图标（悬停或聚焦显示单层暗色气泡 `QFrame(ToolTip)`，**严禁调用 `setToolTip()`** 防双弹窗；`hideEvent`/`leaveEvent`/`destroyed` 清理气泡；兼容 `offscreen` 模式下 `screen() is None` 安全定位）。
4. **`upper_computer/src/ui/home/home_console_strip.py`**（建议 `<= 220` 行）
   - `# @exports: ExpandableConsoleStrip, ConsoleCopyMixin`
   - 复刻运维页签底部可展开控制台条：默认紧凑高度 `126px`，点击 `"⤢ 展开"` / `"⤡ 收起"` 切换展开态，持久化至 `get_settings()` 或 `user_settings` 的 `ops_console_expanded` 键。
   - 右上角内置悬浮 `"复制控制台输出"` 按钮，点击复制全部纯文本并在 `1500ms` 内显示 `"已复制"`；提供 `"清空"` 按钮。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 色值完全匹配 `#0a0e17`、`#111827`、`#00d2ff`、`#00f0ff`、`#10b981`、`#f59e0b`、`#ef4444`、`#8b5cf6`，渐变按钮使用 `qlineargradient`。
- [ ] `BlockingProgressOverlay` 小于 `500ms` 完成的请求**零闪烁**（不弹出），超过 `500ms` 后每 `100ms` 精确刷新 `已等待 X.Xs`。
- [ ] `ToastManager` 严格抑制常规 `success`/`info` 提示，避免对用户高频弹窗干扰。
- [ ] `HelpBubbleIcon` 未调用 `setToolTip`，支持 offscreen 无屏幕裁剪不崩溃。
- [ ] 所有非文本按钮设置 `Qt.FocusPolicy.NoFocus`，输入框设置 `ClickFocus`。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：核对 `style.css:1-104`、`api.js:24-95, 686-726` 与 `home_theme.py` / `home_overlays.py`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/__init__.py upper_computer/src/ui/home/home_theme.py upper_computer/src/ui/home/home_overlays.py upper_computer/src/ui/home/home_console_strip.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部文件 `<= 300` 行且输出 `[CLOSURE OK]`，禁止编写或运行单元测试。
3. **更新追踪**：将 `STATE_TRACKER.json` 的 `step_id="01"` 标为 `done` 与 `verified_closure=true`。
