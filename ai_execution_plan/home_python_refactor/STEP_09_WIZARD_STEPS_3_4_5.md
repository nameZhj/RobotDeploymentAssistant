# Step 09: 一键部署向导 Step 3 镜像自启、Step 4 授权与 Step 5 就绪

> **前序依赖**：Step 08 已完成。  
> **严格禁止**：严禁改动 `main` 分支；注意 Step 4 自动部署与运维中心手动部署的差异；严禁编写/运行单元测试。

---

## 1. 目标与边界

完成向导后三步：
- **Step 3（镜像与自启配置）**：容器自愈、原 `.tar/.tar.gz` 文件选择（`QFileDialog`）、SFTP 上传 `500ms` 轮询/取消、5 阶段 `docker load` 流式进度（800ms 涨进度至 92%）、Robot ID 写入与 `vsis_g1` 自动重启、右侧 320px 执行终端日志。
- **Step 4（机器码与 License）**：读取硬件 64 位机器码、拖放/选择 `license.json` **自动解析并立即自动部署**、实时展示运控与 HTTP 服务状态、`[PROGRESS XX%]` 进程启动进度与 `1000ms` 自动跳至 Step 5。
- **Step 5（部署就绪）**：居中完成页与 `"进入控制台"` 按钮。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/wizard_modal.html` | L154–441（`#wizard-step-3`、`#wizard-step-4` 含 `#step5-*` ID、`#wizard-step-5`） | Step 3 两模块（Docker 上传导入 + 分配 Robot ID + 右侧终端）与快捷芯片 `A, B, C, D, R1, G1_02`；Step 4 机器码条 + License 拖放区 + 服务状态进度 |
| `upper_computer/web/js/wizard.js` | `autoCheckStep3`、`startImageUpload`（500ms 进度与远端文件免重传判断）、`startDockerLoad`（5 阶段 + 800ms 平滑推进至 92%）、`writeAutostart`、Step 4 选文件后自动 `deployLicense(true)`、`startStep5ProcessesWithProgress`（1000ms 跳 Step 5） | 精确复刻每处防重复提交、取消上传与自动跳转时序 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/wizard_step3_image.py`**（建议 `<= 260` 行）
   - `# @exports: WizardStep3Image`
   - 进入 `on_enter()` 先查容器与进程状态，若容器存在但缺失自启/进程则自动调 `ensure_autostart_and_start_op`；并查询镜像列表若已存在 `vsis_dancer` 则显示顶部绿色跳过引导横幅。
   - **左1（Docker 镜像上传与导入）**：本地 `.tar`/`.tar.gz` 路径 + `"浏览"`（`QFileDialog` 仅选 `.tar/.tar.gz`）、`"开始上传"` + `"取消上传"`、`500ms` 定时轮询 `ssh_manager.upload_progress`（若远端同路径文件大小已匹配直接免传跳 `docker load`）、远端路径默认 `/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz` + `"执行导入并启动"`、5 阶段进度条（`1/5..5/5`）+ `800ms` 平滑涨进度上限 `92%`。
   - **左2（分配 Robot ID）**：大号正则校验输入框（默认 `A`）+ `"写入 ID [A]"`/`"重新写入 ID [A]"`（写入成功后若 `vsis_g1` 存在自动重启容器）+ 6 个快捷芯片 `A/B/C/D/R1/G1_02`。
   - **右栏**：320px 流式日志终端（内置复制与 `"清空"`）。
2. **`upper_computer/src/ui/home/wizard_step4_license.py`**（建议 `<= 250` 行）
   - `# @exports: WizardStep4License`
   - 顶部机器码条：进入自动调 `read_machine_id`（`COPY` / `"重新读取"`）。
   - 左卡（导入与部署 License）：支持点击 `QFileDialog`（`.json`）与鼠标拖放 `license.json`；**文件解析校验通过后立即自动触发部署**（`deploy_license`），无需用户二次点击按钮；右卡展示运控（`g1_ctrl`）与 HTTP 服务（`8090`）双徽章及 `[PROGRESS XX%]` 进程启动进度条，启动成功后 `1000ms` 自动跳转 Step 5。
3. **`upper_computer/src/ui/home/wizard_step5_ready.py`**（建议 `<= 100` 行）
   - `# @exports: WizardStep5Ready`
   - 居中卡片：`"机器人环境部署就绪"` + 主按钮 `"进入控制台"`（关闭向导弹窗并刷新首页机群状态）。
4. 更新 `wizard_modal.py` 挂载 Step 3–5 并确保关闭向导时停止上传轮询与平滑进度定时器。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] Step 3 上传 `500ms` 轮询、`docker load` `800ms` 涨进度、`cancel_upload` 取消按钮均工作正常且切页/关闭向导时立即销毁定时器。
- [ ] Step 4 选择/拖放有效 `license.json` 后自动校验并**直接自动部署与拉起服务**（与 Step 10 运维页签严格区分）。
- [ ] Step 3 写入 Robot ID 后联动更新机群注册表与容器环境，避免 ID 漂移。
- [ ] 支持原生 Qt `dragEnterEvent` / `dropEvent` 拖入 `.json`（校验后缀白名单）。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `wizard_modal.html:154-441`、`wizard.js` Step 3–5 全量分支与三个模块实现。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/wizard_step3_image.py upper_computer/src/ui/home/wizard_step4_license.py upper_computer/src/ui/home/wizard_step5_ready.py upper_computer/src/ui/home/wizard_modal.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="09"` 为 `done` 与 `verified_closure=true`。
