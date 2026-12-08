# Step 12: 运维中心「舞蹈与镜像管理」页签（热更新与容器管理）

> **前序依赖**：Step 01–03、10 已完成。  
> **严格禁止**：严禁改动 `main` 分支；注意动作导入需联动刷新首页动作库；严禁编写/运行单元测试。

---

## 1. 目标与边界

完整迁移运维中心「舞蹈与镜像管理（`#tab-image`）」页签（含原并入其中的动作导入热更新功能 `tab_dance_update`）：2×2 顶部卡片（动作导入热更新、机载服务状态、Docker 镜像上传与加载、Robot ID 与容器控制）+ 底部可展开控制台条。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/ops_tabs/tab_image.html` | 全文（292 行） | 2×2 卡片精确布局与按钮：`动作导入与热更新`、`机载服务状态`、`Docker 镜像加载`、`Robot ID 与容器` |
| `upper_computer/web/components/ops_tabs/tab_dance_update.html` | 全文（4 行注释） | 确认已合并入 `tab_image.html`，无遗留独立界面 |
| `upper_computer/web/js/app.js` | `bindDanceUpdateEvents`（目录/ZIP 拖放、递归打包、`/api/dance/update` 流式重启运控并刷新 `RobotControl` 动作库） | 同时支持拖放 `.zip` 文件和整个文件夹，以及 `QFileDialog` 选择目录或 `.zip` |
| `upper_computer/web/js/tab_panels.js` | `TabImage`（`processPollInterval` 仅激活态 `4000ms`、500ms SFTP 上传 5 次失败熔断、800ms docker load、容器 stop 确认框、ID 写入自动重启 `vsis_g1`、镜像下拉排序 `vsis_dancer` 置顶并排除已运行镜像） | 精确复刻熔断计数器、自动链路串联与确认弹框文案 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/ops_dance_hot_update_card.py`**（建议 `<= 220` 行）
   - `# @exports: OpsDanceHotUpdateCard`
   - 左上卡 1（徽章 `"热生效"`）：拖放区（`dragEnterEvent` / `dropEvent` 同时支持 `.zip` 文件或本机文件夹路径，显示文件名与体积）、`"浏览文件夹"`（`QFileDialog.getExistingDirectory`）与可选 `.zip` 浏览、`"上传并导入"`（触发 `deploy_dance_package_stream_op`，将日志输出至页签底部控制台并在成功后刷新机载进程与首页 `DanceLibraryCard`）。
2. **`upper_computer/src/ui/home/ops_docker_cards.py`**（建议 `<= 260` 行）
   - `# @exports: OpsProcessStatusCard, OpsDockerImageCard, OpsContainerIdCard`
   - `OpsProcessStatusCard`（右上/左2）：总体状态灯（`运行中`/`仅运控`/`仅通信`/`未运行`/`未连接`）、`"刷新"`、`运控 (g1_ctrl)` 与 `HTTP 服务 (8090)` 双子徽章、`"启动服务"`（流式）与 `"停止服务"`（先弹 `QMessageBox` 确认）。
   - `OpsDockerImageCard`：`"刷新列表"`、`.tar/.tar.gz` 浏览（`QFileDialog`）、`"上传"` / `"取消"`（`500ms` 进度轮询 + 连续 5 次异常熔断停止 + 自动串联 `docker load`）、`"执行 docker load"`（`800ms` 平滑涨进度至 92% + 流式输出 + 完成后自动串联 `check_robot_env`）。
   - `OpsContainerIdCard`：运行中容器列表及每项 `"关闭容器"` 按钮（弹确认框）、`A/B/C/D/R1/G1_02` 芯片、Robot ID 框与 `"写入 ID [A]"`/`"更新 ID [A]"`（成功后若 `vsis_g1` 存在自动重启）、镜像下拉（过滤已运行镜像并把 `vsis_dancer` 排最前）与 `"启动容器"`/`"重启 / 更新容器"`（先写 autostart ID 再启容器）。
3. **`upper_computer/src/ui/home/ops_tab_image.py`**（建议 `<= 210` 行）
   - `# @exports: OpsTabImage`
   - 装配上述 4 卡与底部 `ExpandableConsoleStrip`；管理 `4000ms` `process_status` 轮询定时器：**仅在 `on_activated()` 时运行，`on_deactivated()` / 弹窗关闭时立即停止**。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 动作导入支持拖放目录（自动遍历压缩上传）和选择目录 / ZIP，重启运控后自动触发首页动作列表刷新。
- [ ] SFTP 上传失败超过 5 次自动熔断中止轮询并弹出明确故障原因，不会死循环卡死。
- [ ] `process_status` `4000ms` 轮询仅在页签激活期间工作；切至其他页签或关闭运维弹窗立刻停表。
- [ ] 镜像下拉排序优先显示 `vsis_dancer` 并排除正在运行的容器对应镜像。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_image.html:1-292`、`app.js` `bindDanceUpdateEvents` 与 `tab_panels.js` `TabImage`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/ops_dance_hot_update_card.py upper_computer/src/ui/home/ops_docker_cards.py upper_computer/src/ui/home/ops_tab_image.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="12"` 为 `done` 与 `verified_closure=true`。
