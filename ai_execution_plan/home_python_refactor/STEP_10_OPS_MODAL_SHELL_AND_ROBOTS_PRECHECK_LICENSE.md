# Step 10: 运维与调试中心 7 页签框架及设备管理、License、环境预检页签

> **前序依赖**：Step 01–05 已完成。  
> **严格禁止**：严禁改动 `main` 分支；注意运维中心共 **7 个页签**（`tab_dance_update` 已并入 `tab_image`）；严禁编写/运行单元测试。

---

## 1. 目标与边界

构建「VSISLAB 机器人运维与调试中心」`OpsCenterModal`（`95vw×90vh` 自适应最大 `1480×960`、左侧 `230px` 7 页签导航栏、右侧 `QStackedWidget` 内容区），并完整实现其中结构最紧凑的 3 个页签：**Tab 1「机器人管理」**、**Tab 3「License 管理」**、**Tab 5「环境预检」**。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/ops_modal.html` | L1–51 | 左栏 7 个导航按钮准确顺序与名称：机器人管理、网络管理、License 管理、舞蹈与镜像管理、环境预检、实时日志与诊断、使用教程与图解 |
| `upper_computer/web/components/ops_tabs/tab_robots.html` + `js/tab_robots.js` | 全文（78 + 330 行） | 4 列增改表单、模式徽章（`新增模式`/`修改模式 · <ID>`）、6 枚推荐 ID 芯片、扫描/刷新/探测全部、5 列表格（编号/IP/端口/状态胶囊/修改+探测+删除） |
| `upper_computer/web/components/ops_tabs/tab_license.html` + `js/tab_panels.js` | `TabLicense` | 机器码读/复制（启动与切页自动读）+ 拖放/选择仅预览（**等待手动点 `"部署 License"`**）+ 授权状态结果显示与清空 |
| `upper_computer/web/components/ops_tabs/tab_precheck.html` + `js/tab_panels.js` | `TabPrecheck` | `"刷新预检"`、条件显隐 `"安装下位机 LoRa 驱动 (SSH)"`、2 列预检卡片与 `FixStreamModal` 接入 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/ops_center_modal.py`**（建议 `<= 220` 行）
   - `# @exports: OpsCenterModal`
   - 标题 `"VSISLAB 机器人运维与调试中心"`，窗口比例按主窗或屏幕自适应不超过 `1480×960`（offscreen 安全），左侧 `230px` 边栏列出精确 7 个页签；支持外部 `open_tab(tab_key)`（兼容旧别名 `"tab-3d-player" -> "tab-network"`、`"tab-dance-update" -> "tab-image"`）。
   - 页签切换时回调各子页 `on_activated()` / `on_deactivated()`（确保未激活页签停止高开销轮询），关闭弹窗停止所有子页签后台定时器。
2. **`upper_computer/src/ui/home/ops_tab_robots.py`**（建议 `<= 260` 行）
   - `# @exports: OpsTabRobots`
   - 上卡：4 列表单（`机器人编号`、`IP 地址`、`端口` 默认 `8090` 限制 `80..65535`、`"添加机器人"`/`"保存修改"` + `"取消修改"`）、模式徽章 `#ops-robot-form-mode`、错误提示与快捷 ID 推荐芯片。
   - 下卡：头栏 `"扫描局域网"`（`scan_lan_http_robots`）、`"刷新状态"`、`"探测全部"`；表格 5 列展示在线延迟 ms、运动/舞蹈中文状态、UDP 可达性与 `nav_input`、错误胶囊，每行操作 `"修改"` / `"探测"` / `"删除"`；与首页 `FleetTargetBanner` / `get_fleet_registry()` 实时联动。
3. **`upper_computer/src/ui/home/ops_tab_license.py`**（建议 `<= 230` 行）
   - `# @exports: OpsTabLicense`
   - 复刻 `TabLicense` 全部交互：进入自动查 `machine_id` 并支持 `"复制"` / `"重新读取"`；拖放或 `QFileDialog` 选 `license.json` 后调用解析校验展示客户/机型/到期日/舞蹈数并启用 `"部署 License"`（**禁止像向导 Step 4 那样自动部署**）；点击 `"部署 License"` 后写机载并启动服务进程。
4. **`upper_computer/src/ui/home/ops_tab_precheck.py`**（建议 `<= 220` 行）
   - `# @exports: OpsTabPrecheck`
   - 复刻 `TabPrecheck`：`"刷新预检"`、条件显隐 `"安装下位机 LoRa 驱动 (SSH)"`（依据 `items.serial_ch341.can_fix`）、2 列预检项卡片（状态徽章、版本、2 行省略说明、`"复制"`、条件 `"修复"` 唤起 `FixStreamModal` 流）。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 7 个侧栏页签名称、顺序及旧 tab 别名跳转重定向完全一致。
- [ ] `OpsTabRobots` 增删改查实时驱动首页卡片刷新，并同步至 `MainStudioWindow`。
- [ ] `OpsTabLicense` 选择文件后先预览、等待用户显式点击 `"部署 License"` 才部署下发。
- [ ] `OpsTabPrecheck` 支持网线与串口模式下的条件修复按钮，且修复流日志可一键复制。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `ops_modal.html`、`tab_robots.*`、`tab_license.html`、`tab_precheck.html` 与 `tab_panels.js`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/ops_center_modal.py upper_computer/src/ui/home/ops_tab_robots.py upper_computer/src/ui/home/ops_tab_license.py upper_computer/src/ui/home/ops_tab_precheck.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="10"` 为 `done` 与 `verified_closure=true`。
