# 视觉令牌、全量资产映射与 16 条隐性行为不变量 (`00_PARITY_AUDIT_MATRIX`)

> 本文档为全部 14 步重构的“单一等价对照依据”。任何新写 Python 代码必须与下列色彩、文件、路由和行为契约 100% 吻合。

---

## A. 精确 CSS `:root` 色彩、字体、圆角与阴影令牌（源自 `web/css/style.css:1-104`）

| CSS 变量 / 类 | 精确值 | PySide6 / QSS 用途 |
|---|---|---|
| `--bg-primary` | `#0a0e17`（叠加左青 `rgba(0,210,255,0.04)` / 右紫 `rgba(139,92,246,0.04)` 径向光晕） | 主窗体画布底色 |
| `--bg-secondary` | `#111827` | 卡片、模态框、运维中心底面 |
| `--bg-card` | `rgba(17, 24, 39, 0.75)`（QSS 实色 `#111827` + 透明层 `#bf111827`） | 面板卡片容器 |
| `--bg-card-hover` | `rgba(31, 41, 55, 0.85)` | 悬停卡片/按钮底面 |
| `--border-color` | `rgba(59, 130, 246, 0.2)` | 标准 1px 描边 |
| `--border-active` | `#3b82f6` | 聚焦输入/选中态高亮边 |
| `--text-primary` | `#f9fafb` | 主标题与正文文字 |
| `--text-secondary` | `#9ca3af` | 次级描述与副标题 |
| `--text-muted` | `#6b7280` | 提示文字与占位符 |
| `--accent-blue` | `#00d2ff`（`.btn-primary`: `135deg #0070f3 -> #00d2ff`） | 主按钮与导航主色 |
| `--accent-cyan` | `#00f0ff` | 选中边框、品牌渐变终点 |
| `--accent-green` | `#10b981`（`.btn-success`: `135deg #059669 -> #10b981`） | 已连接、成功状态、步骤完成 |
| `--accent-yellow` | `#f59e0b` | 告警、重连/待关注引导 |
| `--accent-red` | `#ef4444`（`.btn-danger`: `135deg #dc2626 -> #ef4444`） | 急停、卸力确认、错误故障 |
| `--accent-purple` | `#8b5cf6` | 动作库舞蹈按钮、品牌副渐变 |
| `--font-mono` | `'JetBrains Mono', 'Consolas', 'Courier New', monospace` | 终端日志、Machine ID、指令输入框 |
| `--radius-sm/md/lg` | `6px` / `10px` / `16px` | 小控件 / 卡片 / 大弹窗圆角 |
| `--shadow-glow` / `-red` | `0 0 20px rgba(0,210,255,0.25)` / `rgba(239,68,68,0.35)` | 青色外发光 / 危险按钮阴影 |

---

## B. 全量 30 个 `upper_computer/web/` 文件 -> 纯 Python 迁移映射

| 原文件路径 (`upper_computer/web/...`) | 行数 | 迁移去向 / 处理方式 | 归属步骤 |
|---|---:|---|---|
| `index.html`, `components/head.html`, `components/scripts.html` | 51 | 由 `HomeMainWindow`（单 `QApplication`）替代，无需浏览器容器 | Step 04 / 14 |
| `favicon.ico`, `assets/app_icon.png` | - | 复用 `upper_computer/app_icon.ico`；拷贝 `app_icon.png` 至 `upper_computer/assets/app_icon.png` | Step 04 |
| `assets/remote_guide.svg` | 87 | 拷贝至 `upper_computer/assets/remote_guide.svg`，由 `QSvgWidget` 渲染 | Step 13 |
| `css/style.css` | 4,093 | 提炼为 `src/ui/home/home_theme.py` 令牌与 QSS | Step 01 |
| `components/navbar.html` + `js/app.js`(部分) | 61 + 801 | `home_navbar.py` + `home_license_popover.py` + `home_main_window.py` | Step 04 |
| `components/tab_robot_control.html` + `js/robot_control.js` | 182 + 1,470 | `fleet_target_banner.py`, `fleet_robot_card.py`, `posture_motion_cards.py`, `home_teleop_binder.py`, `dance_library_card.py`, `command_log_monitor.py` | Step 05–07 |
| `components/modals.html` | 126 | `home_overlays.py` (toast/blocking) + `home_modals.py` (`FixStreamModal`, `HomeAddRobotModal`, `PassiveConfirmModal`) | Step 01 / 05 |
| `js/api.js` | 774 | 拆入 `home_overlays.py` (`showToast`/500ms 遮罩/`validateRobotId`) 与 Step 02 `src/services/home_*_ops.py` | Step 01–02 |
| `components/wizard_modal.html` + `js/wizard.js` | 441 + 1,977 | `wizard_modal.py` + `wizard_step1..5_*.py`（精确保留 5 步） | Step 08–09 |
| `components/ops_modal.html` + `ops_tabs/tab_robots.html` + `js/tab_robots.js` | 51 + 78 + 330 | `ops_center_modal.py` + `ops_tab_robots.py` | Step 10 |
| `ops_tabs/tab_license.html`, `tab_precheck.html`, `tab_network.html`, `tab_image.html` + `js/tab_panels.js` | 65+28+199+292+2283 | `ops_tab_license.py`, `ops_tab_precheck.py`, `ops_tab_network.py`, `ops_wifi_ap_list.py`, `ops_tab_image.py`, `ops_dance_hot_update_card.py`, `ops_docker_cards.py` | Step 10–12 |
| `ops_tabs/tab_dance_update.html` | 4 | 已合并入 `tab_image.html` 的占位注释文件（Step 14 随 `web/` 一并清理） | Step 12 / 14 |
| `ops_tabs/tab_logs.html` + `js/log_viewer.js`, `ops_tabs/tab_tutorial.html` | 63 + 461 + 67 | `ops_tab_logs.py` + `log_parser_diag.py` + `ops_tab_tutorial.py` | Step 13 |
| `js/dance_player3d.js`, `js/three.min.js`, `js/OrbitControls.js` | 949 + 6 + 1,045 | 未挂载于首页（3D 预览由「舞台编导」桌面工作台 `StageViewport3D` 承担）；Step 14 随 `web/` 移除 | Step 14 |

---

## C. 全量 84 条 `app.py` Flask 路由 -> 同进程 Python 服务域映射

| `app.py` 分区 | 路由数 | 原关键端点清单 | 目标 Python 服务模块 |
|---|---:|---|---|
| Static | 4 | `/`, `/models/*`, `/preview/*`, `/<path>` | Step 14 退休（桌面端直读 `get_paths()` 与 `assets/`） |
| 1. 连接与自检 | 5 | `/api/local_health`, `/api/status`, `/api/connect`, `/api/disconnect`, `/api/startup_check` | `src/services/home_conn_ops.py` |
| 2. 网卡与 Wi-Fi | 13 | `/api/network/*` (7条), `/api/wifi/*` (6条) | `src/services/home_wifi_ops.py` |
| 3. 环境预检与修复 | 4 | `/api/precheck`, `/api/fix/ch341`, `/api/fix/lora`, `/api/fix/docker` | `src/services/home_deploy_ops.py` |
| 4. 镜像/容器/进程 + 文件选择 | 16 | `/api/images/*` (5), `/api/containers/list`, `/api/container/*` (5), `/api/robot/*` (6), `/api/system/select_file\|folder` (2->4路由) | `src/services/home_deploy_ops.py` + `QFileDialog` |
| 5. License 管理 | 4 | `/api/license/status`, `/api/machine_id`, `/api/license/parse_and_verify`, `/api/license/deploy` | `src/services/home_deploy_ops.py` |
| 6. 舞蹈 ZIP/目录热更新 | 1 | `/api/dance/update`（含多文件递归目录自动打包 `temp_uploads/*.zip` 与 `finally` 清理） | `src/services/home_deploy_ops.py` |
| 7. 3D 舞蹈管理 | 8 | `/api/dance/{list_3d,get_3d,upload_npz,import_zip,import_file,browse_zip,browse_file,delete_3d}` | 已迁由 `StageViewport3D` / `DanceMotionPlayer`；`preview_manager` 继续在需要时服务化保留 |
| 8. 日志与诊断 | 1 | `/api/logs` | `src/services/home_deploy_ops.py` -> `http_lower_bridge` / `log_diagnostics` |
| 9.1 Win CH341 驱动 | 2 | `/api/system/check_windows_ch341`, `/api/system/install_windows_ch341` | `src/services/home_conn_ops.py` |
| 9.2 串口/机群/HTTP 群控/动作 | 23 | `/api/serial/*` (7), `/api/fleet`, `/api/fleet/confirm_identity`, `/api/receipts`, `/api/http/*` (13) | 直调 `http_lower_bridge`, `get_fleet_registry()`, `get_fleet_selection_store()`, `get_receipt_bus()`, `serial_manager`, `teleop_bridge` |
| 10. SSE 与 11. 打开编导 | 2 | `/api/stream/<task_id>`, `/api/system/open-studio` | `src/services/home_task_stream.py` (`QtTaskStreamBus`) + `launch_studio_window` |

---

## D. 16 条关键隐性行为不变量（回归红线）

1. **Toast 静默过滤（`api.js:688`）**：`type` 为 `success`/`info` 且文案不含 `"复制"` 时静默抑制不弹窗；仅 `error`/`warning` 与复制提示弹窗，且错误/警告提示带 `"复制"` 按钮。
2. **500ms 阻塞等待遮罩（`api.js:24-95`）**：静默端点（健康轮询/状态/动作列表/上传进度/遥控）绝不弹窗；非静默任务耗时超过 `500ms` 才弹出模糊遮罩并每 `100ms` 更新 `已等待 X.Xs`。
3. **单一 `?` 悬浮说明（`standards/04`、`05`）**：卡片右上角 `?` 仅使用单层自定义气泡弹窗，严禁同时设置原生 `setToolTip` 导致双弹窗。
4. **编队选区防竞态与快捷键（`robot_control.js`）**：`_selectionEditSeq` 与 `_savingSelectionCount` 保护正在编辑的多选集合不被 `4000ms` 健康轮询覆写；队列非空时至少保留 1 台选中；左键单选、`Ctrl+点击`/复选框多选、`Ctrl+1..9` 快捷键。
5. **机器人卡片故障交互与中文状态胶囊**：Online 时展示真实中文状态（`已卸力`/`站立中`/`步态就绪`/`导航步态`/`舞蹈中`/`已急停`/`异常锁定`/`手柄接管`）；`identity_conflict` 出现 `"确认重绑"` 按钮；`estop_locked` 出现 `"复位"` 按钮；支持右上角悬停 `✕` 移除卡片。
6. **姿态控制与安全确认（`tab_robot_control.html` + `robot_control.js`）**：`1`（`STAND`, `exit_nav=True`）、`2`（`GAIT`, `exit_nav=True`）；`!`（`PASSIVE`）**无快捷键**（显式删除 `'0'` 映射），点击先清空移动键再弹 `#modal-confirm-passive`（`"危险操作确认"`）；`空格` 与两处 `STOP` 按钮均触发 `global_estop(frames=3)` 下发给**全部**机器人。
7. **双轨 5Hz 遥控循环（`robot_control.js`）**：平移 `WASD` 与旋转 `QE` 两条独立队列按 `200ms`（`5Hz`）独立调度；单轨超过 `1200ms` 才允许打断在途请求；附加 `teleop_session` 与递增 `teleop_seq`；松手、失焦或打开弹窗时立即递增 `_teleopGen` 并发送软停止 `send_stop(emergency=False)`。
8. **动作库共有交集与日志终端**：选中目标变更后 `200ms` 防抖同步，`_danceRequestId` 丢弃过期响应；多机显示共有动作交集及 `[差异]` 提示，空交集展示单机数量；点击舞步若触发 `TWO_PHASE_EXEC_AT` 写入 `[SYNC DANCE]` 日志；日志终端限制 200 行且按 `tx`/`rx`/`system`/`error` 4 色区分。
9. **向导共 5 步（`Wizard.totalSteps = 5`，`wizard.js`）**：启动检查 `startup_check` 全通过时显示绿色“无需重复执行一键部署”横幅；Step 1 自动探测连网成功后 400ms 自动跳至 Step 3（跳过 Step 2）；Step 2 在网线已连时隐藏 `serial_ch341` 且 `all_passed` 后 900ms 自动跳 Step 3。
10. **向导 Step 3 自愈与进度流**：进入先检测容器与进程状态并按需自动调用 `ensure_autostart_and_start`；校验远端 tar 包避免重复上传；SFTP 上传 `500ms` 轮询进度支持随时取消；`docker load` 5 阶段流式状态 + `800ms` 平滑涨进度至 92%；写入 Robot ID 时若容器已存在则自动重启 `vsis_g1`。
11. **向导 Step 4 vs 运维 `tab_license` 差异**：向导 Step 4 在选择/拖入有效 `license.json` 并校验通过后**立即自动部署**、流式推送 `[PROGRESS XX%]` 启动服务并在 1000ms 后跳 Step 5；而运维中心的 `tab_license` 仅展示解析详情，等待用户手动点击 `"部署 License"` 才执行部署并启动服务。
12. **运维 `tab_network` 安全护栏**：禁止操作 `eth0` 等板载系统网卡（`is_forbidden_onboard_ifname`）；禁止将 Wi-Fi 静态 IP 设为有线管理网段 `192.168.123.x`；未连网且本机网卡未就绪时 `"设为 192.168.123.200"` 按钮呈橙色提示 `.needs-attention`；Windows CH341 提权安装后 4000ms 自动复检。
13. **运维 `tab_image` 激活轮询与文件夹热更新**：`4000ms` 进程状态轮询仅在当前页签激活时执行；动作热更新支持 `.zip` 单文件、多文件、递归文件夹拖放或 `QFileDialog` 目录选择（自动打包至 `temp_uploads/` 并在 `finally` 删除），重启运控后刷新首页动作库。
14. **运维 `tab_logs` 故障诊断与导出**：`3000ms` 自动刷新仅在激活且勾选时生效；容器列表回退查询有 15s 节流；清除 ANSI 转义符、解析 4 种时间戳、识别故障并映射 `fix_ch341` / `goto_license` / `restart_processes` / `goto_precheck` / `fix_robot_id` / `fix_port_conflict` 等 6 类一键修复；支持导出 `.txt` 与全屏切换。
15. **运维控制台抽屉与一键复制**：`tab_network` / `tab_image` 底部日志条支持 `126px` 收起与 `62%` 展开切换并持久化偏好；所有终端带右上角悬浮复制按钮（成功显示 `"已复制"` `1500ms`）。
16. **统一单 `QApplication` 生命周期**：`HomeMainWindow` 与 `MainStudioWindow` 共用唯一主线程 `QApplication`；关闭「舞台编导」窗口仅停止编导定时器与 SSE，不退出 `HomeMainWindow`；再次点击 `"舞台编导"` 可重新唤醒（`rearm_event_flow`）并置顶窗口。
