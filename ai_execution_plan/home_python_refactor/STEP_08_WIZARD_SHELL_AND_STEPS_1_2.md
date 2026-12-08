# Step 08: 一键部署向导外壳及 Step 1 连接发现、Step 2 环境预检

> **前序依赖**：Step 01–04 已完成。  
> **严格禁止**：严禁改动 `main` 分支；注意实际向导一共 **5 步**（不是 6 步）；严禁编写/运行单元测试。

---

## 1. 目标与边界

实现「VSISLAB 机器人自动化部署向导」模态弹窗外壳（`1200×92%` 最大尺寸、5 步可点击进度栏、已部署跳过提示横幅）及向导前两步：**Step 1（连接与发现）** 与 **Step 2（环境预检）**，100% 复刻自动跳步逻辑（网线已连自动跳过 Step 2 直达 Step 3）。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/wizard_modal.html` | L1–153（头部、`.wizard-steps` 5 步圆圈、`#wizard-already-ready-banner`、`#wizard-step-1`、`#wizard-step-2`） | 精准文案：`1 连接与发现`、`2 环境预检`、`3 镜像与自启配置`、`4 机器码与License`、`5 部署就绪`；已就绪绿色横幅 `"直接返回控制台"` |
| `upper_computer/web/js/wizard.js` | `totalSteps = 5`、`openModal`、`autoCheckStep1`、`nextStep`（已连接直跳 Step 3）、Step 1 NIC/DHCP/静态 IP `192.168.123.200`/全网扫描、`runPrecheck`、`serial_ch341` 网线隐藏、`900ms` 自动跳转 | 关闭弹窗清理全部进度条轮询；修复弹窗接管 `#fix-stream-modal` |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/wizard_modal.py`**（建议 `<= 250` 行）
   - `# @exports: DeploymentWizardModal`
   - 顶栏标题 `"VSISLAB 机器人自动化部署向导"` + 右上角 `✕`（`Escape` 或外部安全关闭；关闭时清理 Step 1–4 全部定时器）。
   - 顶部 5 个可点击步骤指示节点（`active` 青色光晕、`completed` 绿色已完成、`QStackedWidget` 切换 Step 1..5）。
   - 挂载 `#wizard-already-ready-banner`：打开弹窗即异步调 `run_startup_check_op`，若 `connected && !first_time && has_license && license_valid && is_container_running && is_ctrl_running`，显示绿色提示横幅与 `"直接返回控制台"` 按钮。
2. **`upper_computer/src/ui/home/wizard_step1_connect.py`**（建议 `<= 260` 行）
   - `# @exports: WizardStep1Connect`
   - 左栏卡片（`"机器人连接参数"` / 徽章 `"标准有线网段"`）：主机 IP（默认 `192.168.123.164`）、端口（`22`）、SSH 用户名（默认占位 `SSH 用户名`）、SSH 密码（`Password` 模式）、`"连接机器人"`、`"下一步"`。
   - 右栏卡片（`"本机网卡直连与自愈"` / `"常驻守护中"`）：本机网卡下拉、`"刷新"`、`"恢复 DHCP"`、网卡状态徽章、`"设为 192.168.123.200"`（仅显式点击执行）、`"探测并连接机器人"`、全网扫描区 `"全网扫描"`（默认扫描 `192.168.123.`）及结果列表每项 `"连接此设备"` 按钮。
   - 自动流：进入 Step 1 自动查状态后调 `auto_connect_op(True)`；若连通，延迟 `400ms` 自动跳过 Step 2 直达 Step 3；点 `"下一步"` 时若网络已连通同样跳过 Step 2 直达 Step 3。
3. **`upper_computer/src/ui/home/wizard_step2_precheck.py`**（建议 `<= 220` 行）
   - `# @exports: WizardStep2Precheck`
   - 顶栏 `"重新检测"`，主体 2 列预检项目卡列表（`正常`/`异常`/`关注`/`可选` 徽章、版本标签、说明、`"复制"` 按钮、按需显示 `"修复"` 按钮触发 `FixStreamModal` 流式执行 `fix_lora_stream_op` / `fix_docker_stream_op`）。
   - 若当前网络已连接，自动隐藏 `serial_ch341` 项；检测返回 `all_passed` 且非手工留停时，延迟 `900ms` 自动推进至 Step 3。
   - 底栏 `"上一步"` / `"下一步：镜像与自启配置"`。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 步骤条数量严格为 **5 步**，序号、标题与配色（青/绿）1:1 匹配 `wizard_modal.html`。
- [ ] `设为 192.168.123.200` 与 `恢复 DHCP` 绝对不会在自动检测中擅自修改用户 PC 网卡，仅响应用户显式点击。
- [ ] 扫描结果每条设备卡片均展示独立 `"连接此设备"` 按钮并能回填连接参数。
- [ ] Step 2 触发修复时弹窗接管 `FixStreamModal`，关闭/重试不会叠加多条 SSE 流订阅。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `wizard_modal.html:1-153`、`wizard.js` 前两步状态机与 `wizard_modal.py` / `wizard_step1_connect.py` / `wizard_step2_precheck.py`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/wizard_modal.py upper_computer/src/ui/home/wizard_step1_connect.py upper_computer/src/ui/home/wizard_step2_precheck.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="08"` 为 `done` 与 `verified_closure=true`。
