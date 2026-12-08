# Step 13: 运维中心「实时日志与诊断」与「使用教程与图解」页签

> **前序依赖**：Step 01–03、10 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严格保留全部 6 类智能故障一键修复跳转与 4 种日志时间戳解析；严禁编写/运行单元测试。

---

## 1. 目标与边界

完整迁移运维中心最后两个页签：**Tab 6「实时日志与诊断（`#tab-logs`）」** 与 **Tab 7「使用教程与图解（`#tab-tutorial`）」**，包括迁移 `remote_guide.svg` 并使用 `PySide6.QtSvgWidgets.QSvgWidget` 高清渲染。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/ops_tabs/tab_logs.html` | 全文（63 行） | 顶部智能诊断区 `#log-diag-alerts`；左侧 5 类日志源（`容器日志`+容器下拉、`下位机服务`、`运控日志`、`ROS 导航`、`内核日志`）；右栏行数下拉（`100, 300, 500[默认], 1000, 2000`）、`"刷新"`、关键字搜索、4 个复选框（自动换行/时间戳/自动滚底/3s 自动刷新均默认勾选）、`"复制全部"`、`"导出"`、`"全屏"`、`"清空"` |
| `upper_computer/web/js/log_viewer.js` | 全文（461 行） | 1) 去除 ANSI 转义符；2) 解析 Docker ISO-8601、`[YYYY-MM-DD HH:MM:SS]`、`dmesg -T`、`[HH:MM:SS]` 4 种时间戳；3) 4 色行分级（`error`/`success`/`warn`/`info`）；4) 故障诊断卡片与 6 种 `triggerFix`；5) `containers/list` 15 秒节流；6) `3000ms` 自动刷新仅在激活+勾选生效 |
| `upper_computer/web/components/ops_tabs/tab_tutorial.html` + `assets/remote_guide.svg` | 全文（67 + 87 行） | 左卡嵌入 `remote_guide.svg`；右卡展示控制顺序说明与 Wi-Fi HTTP `:8090` 常用指令表（`STAND`, `GAIT`, `FORWARD/BACKWARD`, `DANCE,<别名>`, `STOP`, `PASSIVE`） |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **资产迁移**：拷贝 `upper_computer/web/assets/remote_guide.svg` 至 `upper_computer/assets/remote_guide.svg`（保留矢量图完整 800×480 标注）。
2. **`upper_computer/src/ui/home/log_parser_diag.py`**（建议 `<= 200` 行）
   - `# @exports: strip_ansi_codes, parse_log_entries, build_diag_alert_model`
   - 纯函数实现 ANSI 剥离、4 种时间戳提取与级别分类（`error`/`success`/`warn`/`info`）、关键词过滤与导出文本格式化（文件名 `robot_log_<type>_<YYYYMMDD_HHMM>.txt`）。
3. **`upper_computer/src/ui/home/ops_tab_logs.py`**（建议 `<= 260` 行）
   - `# @exports: OpsTabLogs`
   - 顶部智能诊断区域：无异常时显示绿色 `"智能诊断：未发现异常故障，各组件运行指标正常。"`；有异常时生成 `.diag-alert` 红/黄告警卡，带原文、`"复制诊断"` 与一键修复按钮触发 `fixActionRequested(action)`，覆盖全量 6 种动作：`fix_ch341`、`goto_license`、`restart_processes`、`goto_precheck`、`fix_robot_id`、`fix_port_conflict`。
   - 5 个日志源按钮（含 `container` 默认选中 `vsis_g1` 及 15s 节流容器列表刷新），行数/过滤/4 个复选框/`3000ms` 仅激活态自动刷新/`QFileDialog.getSaveFileName` 导出/`全屏` 独立全屏还原切换。
4. **`upper_computer/src/ui/home/ops_tab_tutorial.py`**（建议 `<= 160` 行）
   - `# @exports: OpsTabTutorial`
   - 左卡 `"宇树物理遥控器按键图解"` 使用 `QSvgWidget` 保持宽高比渲染 `assets/remote_guide.svg`；右卡 `"操作顺序与 Wi-Fi HTTP 指令表"` 1:1 渲染四步顺序与指令对照表。
5. 在 `ops_center_modal.py` 中接通 6 种一键修复跳转逻辑（切至对应页签或拉起对应流程）。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 5 个日志源、默认行数 `500`、4 个默认勾选框、`3000ms` 激活期自动刷新与 15s 容器列表节流全部等价生效。
- [ ] 智能诊断的 6 个 `triggerFix` 动作均可穿透路由至真实修复流或目标页签。
- [ ] 日志导出使用原生 `QFileDialog.getSaveFileName`，默认文件名遵循 `robot_log_<type>_<YYYYMMDD_HHMM>.txt`。
- [ ] `QSvgWidget` 正常显示 `remote_guide.svg`（若 `PySide6.QtSvgWidgets` 缺失则做安全回退提示，同时核查 `requirements.txt` 打包依赖覆盖）。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_logs.html`、`log_viewer.js:1-461`、`tab_tutorial.html` 与三个新模块。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/log_parser_diag.py upper_computer/src/ui/home/ops_tab_logs.py upper_computer/src/ui/home/ops_tab_tutorial.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="13"` 为 `done` 与 `verified_closure=true`。
