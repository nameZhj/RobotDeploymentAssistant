# 上位机首页及运维中心纯 Python 重构总纲 (`00_MASTER_REFACTOR_INDEX`)

> **分支隔离**：全部重构工作仅在 `refactor/pure-python-home-ui` 分支推进，严禁触碰 `main` 分支（基准提交 `1b28ecbfe36d7021592fedd74d8fd00ae14c7dac`）。  
> **重构范围**：将 `upper_computer/` 中除“舞台编导（`MainStudioWindow`）”外的所有 HTML / CSS / JavaScript / Flask (`app.py`, `web/`, `main.py`) 混合界面与运维调度逻辑，1:1 等价重构为纯 Python（PySide6 原生桌面 UI + QSS + 同进程服务门面），并整理 `upper_computer/backend/` 服务线程安全与规范合规。

---

## 1. 五条不可违背的重构铁律

1. **分支隔离铁律**：所有新建/修改仅提交至 `refactor/pure-python-home-ui`；在完成全量 14 步及逐行等价审计前，严禁合入或强推 `main`。
2. **1:1 视觉与功能完全等价（零改版、零删改）**：
   - 保留首页现有 Cyber-Dark 深海蓝/青/紫霓虹视觉体系（`#0a0e17` / `#111827` / `#00d2ff` / `#00f0ff` / `#8b5cf6` / `#10b981` / `#f59e0b` / `#ef4444`），严禁擅自改成别的布局或配色。
   - 所有中文按钮文案、卡片标题、徽章文本、确认弹窗、错误提示、快捷键、防抖与轮询频率必须与原 Web 版完全一致。
3. **代码卫生与架构规范 (`AGENTS.md` & `standards/03`–`04`)**：
   - `upper_computer/src/` 下每个新增或修改的 `.py` 文件严格 `<= 300` 行（建议目标 `<= 260` 行拆分）。
   - 文件前 10 行必须包含规范三行契约头：`# @file:`、`# @brief:`、`# @exports:`；顶部启用 `from __future__ import annotations`，公开 API 带完整类型标注。
   - 严禁裸 `except: pass`；严禁在 UI 主线程阻塞执行 HTTP / SSH / SFTP / 串口 / 大文件 I/O（统一走 `run_in_background` + Qt Signal / `StudioEventBus`）；非文本按钮统一 `Qt.FocusPolicy.NoFocus`，输入框使用 `ClickFocus`。
4. **永久禁止单元测试 (`AGENTS.md` §5 & `standards/07`)**：
   - 严禁在本仓库编写、保留或运行任何 `pytest`、`unittest`、`tests/`、`test_*.py` 或 mock 离屏单元测试脚本。
5. **在 Step 14 前完整保留 `web/` 与 `app.py` 作为只读对照基线**：
   - Step 01–13 期间**严禁删除或破坏** `upper_computer/web/*` 与 `upper_computer/app.py`，每一步必须与原实现逐行比对；仅在 Step 14 全部等价核验通过后再切换入口并下线旧 Web 壳。

---

## 2. 每步强制五遍审计协议 (5-Pass Parity Audit Protocol)

每执行一个步骤 `STEP_XX`，必须严格走完以下 5 遍流程：

- **Pass 1（读旧基线）**：按本步文档列出的源码路径与行号区间，完整通读原 `.html` / `.css` / `.js` / `app.py` / `backend/*.py` 的 DOM、样式、事件、定时器、接口请求与边界处理。
- **Pass 2（模块化实现）**：在 `upper_computer/src/` 下按 `<= 260` 行粒度编写纯 Python 模块，复用 `src/network/`、`src/protocol/`、`src/services/`、`src/viewport3d/`、`src/ui/common/`、`src/ui/design_system/` 既有基础设施。
- **Pass 3（逐项等价核对）**：对照 `00_PARITY_AUDIT_MATRIX.md` 及本步逐行清单，逐一核查控件位置、尺寸比例、色值梯度、中文文案、禁用/显隐条件、定时器生命周期、异步回调线程安全与错误分支。
- **Pass 4（静态门禁）**：执行 `python -m py_compile <修改/新增文件>`（退出码 `0`）与 `python ai_execution_plan/verify_deep_closure.py`（必须输出 `[CLOSURE OK]`）。
- **Pass 5（状态落盘）**：更新 `STATE_TRACKER.json` 中对应步骤的 `status`、`verified_closure` 与 `notes` 审计记录，再在当前分支做清晰的小步提交。

---

## 3. 14 步重构执行总表

| 步骤 | 计划文档 | 核心重构目标 | 对应旧基线 | 目标模块域 |
| :---: | :--- | :--- | :--- | :--- |
| **01** | [STEP_01](STEP_01_THEME_AND_OVERLAY_PRIMITIVES.md) | 深色主题 QSS、500ms 阻塞遮罩、Toast 过滤、右上角 `?` 气泡与可展开控制台 | `style.css`, `api.js`, `modals.html`, `app.js` | `src/ui/home/home_theme.py`, `home_overlays.py`, `home_console_strip.py` |
| **02** | [STEP_02](STEP_02_BACKEND_SERVICE_FACADE_AND_STREAMING.md) | 进程内事件流总线、84 条路由对应的 Python 异步服务门面与原生文件选择 | `app.py`, `api.js` | `src/services/home_task_stream.py`, `home_conn_ops.py`, `home_deploy_ops.py`, `home_wifi_ops.py` |
| **03** | [STEP_03](STEP_03_BACKEND_MODULAR_HYGIENE_REFACTOR.md) | 修复 `backend/` 线程锁、重复方法及导入副作用，抽离 `<300` 行卫生适配器 | `backend/*.py` | `backend/{g1_wifi_service,network_manager,lora_wifi_tunnel,serial_manager,ssh_client}.py` |
| **04** | [STEP_04](STEP_04_HOME_SHELL_AND_NAVBAR.md) | 首页主窗 `HomeMainWindow`（1320×860）、顶部导航栏、授权浮窗与 4s 状态轮询 | `index.html`, `navbar.html`, `app.js` | `src/ui/home/home_main_window.py`, `home_navbar.py`, `home_license_popover.py` |
| **05** | [STEP_05](STEP_05_FLEET_BANNER_AND_ADD_ROBOT_MODAL.md) | 顶部编队控制横幅、机器人状态卡（冲突重绑/急停复位/防竞态）、3 个全局弹窗 | `tab_robot_control.html`, `modals.html`, `robot_control.js` | `src/ui/home/fleet_target_banner.py`, `fleet_robot_card.py`, `home_modals.py` |
| **06** | [STEP_06](STEP_06_POSTURE_DPAD_5HZ_TELEOP.md) | 左栏姿态 2×2 卡片、十字方向盘、自定义指令行、双轨 5Hz 键盘遥控与全队急停 | `tab_robot_control.html`, `robot_control.js` | `src/ui/home/posture_motion_cards.py`, `home_teleop_binder.py` |
| **07** | [STEP_07](STEP_07_DANCE_LIBRARY_AND_TERMINAL_MONITOR.md) | 右栏共有动作库（200ms 防抖/差异告警/双阶段同步日志）与 200 行 4 色监视终端 | `tab_robot_control.html`, `robot_control.js` | `src/ui/home/dance_library_card.py`, `command_log_monitor.py` |
| **08** | [STEP_08](STEP_08_WIZARD_SHELL_AND_STEPS_1_2.md) | 5 步部署向导框架、已部署横幅、Step 1（连接与扫描/跳步）与 Step 2（预检/自愈） | `wizard_modal.html`, `wizard.js` | `src/ui/home/wizard_modal.py`, `wizard_step1_connect.py`, `wizard_step2_precheck.py` |
| **09** | [STEP_09](STEP_09_WIZARD_STEPS_3_4_5.md) | 向导 Step 3（SFTP 上传/5 阶段 docker load/ID 自启）、Step 4（License 自动部署）与 Step 5 | `wizard_modal.html`, `wizard.js` | `src/ui/home/wizard_step3_image.py`, `wizard_step4_license.py`, `wizard_step5_ready.py` |
| **10** | [STEP_10](STEP_10_OPS_MODAL_SHELL_AND_ROBOTS_PRECHECK_LICENSE.md) | 运维中心 7 页签框架（1480×960）、设备管理（Tab 1）、License（Tab 3）与预检（Tab 5） | `ops_modal.html`, `tab_robots.*`, `tab_license.html`, `tab_precheck.html`, `tab_panels.js` | `src/ui/home/ops_center_modal.py`, `ops_tab_robots.py`, `ops_tab_license.py`, `ops_tab_precheck.py` |
| **11** | [STEP_11](STEP_11_OPS_TAB_NETWORK_PROVISIONING.md) | 运维中心「网络管理」（3 通道自动嗅探、橙色网卡引导、5G 优先 AP 列表、IPv4 护栏、绑定群控） | `tab_network.html`, `tab_panels.js` | `src/ui/home/ops_tab_network.py`, `ops_wifi_ap_list.py` |
| **12** | [STEP_12](STEP_12_OPS_TAB_IMAGE_AND_DANCE_HOT_UPDATE.md) | 运维中心「舞蹈与镜像管理」（文件夹/ZIP 拖放热更新、4s 进程轮询、镜像导入与容器启停） | `tab_image.html`, `tab_panels.js`, `app.js` | `src/ui/home/ops_tab_image.py`, `ops_dance_hot_update_card.py`, `ops_docker_cards.py` |
| **13** | [STEP_13](STEP_13_OPS_TAB_LOGS_AND_TUTORIAL.md) | 运维中心「实时日志与诊断」（6 种一键修复/ANSI 渲染/导出/全屏）与「使用教程与图解」 | `tab_logs.html`, `log_viewer.js`, `tab_tutorial.html`, `remote_guide.svg` | `src/ui/home/ops_tab_logs.py`, `log_parser_diag.py`, `ops_tab_tutorial.py` |
| **14** | [STEP_14](STEP_14_SINGLE_QAPP_CUTOVER_PACKAGING_AND_PARITY_AUDIT.md) | 全量等价终审、统一单 `QApplication` 切流、下线 `app.py`/`web/` 与打包配置收口 | `main.py`, `studio_launcher.py`, `app.py`, `web/`, `build.*`, `requirements.txt` | `main.py`, `src/services/studio_launcher.py`, `build.bat`, `build.ps1`, `ChoreoNexus.spec` |

---

## 4. 相关配套文档

- [00_PARITY_AUDIT_MATRIX.md](00_PARITY_AUDIT_MATRIX.md)：色彩令牌、全部 30 个 Web 文件映射、全部 84 条 Flask 路由映射、以及 16 条关键隐性行为不变量清单。
- [STATE_TRACKER.json](STATE_TRACKER.json)：14 个步骤的状态与闭合门禁追踪机。
