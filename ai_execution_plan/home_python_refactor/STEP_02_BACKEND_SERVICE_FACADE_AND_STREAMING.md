# Step 02: 进程内后端服务门面与异步流式任务总线

> **前序依赖**：Step 01 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严禁删除或修改 `upper_computer/web/*` 与 `app.py`；严禁编写/运行单元测试。

---

## 1. 目标与边界

建立替代 `app.py`（84 条 Flask HTTP 路由 + SSE `stream_queues` + PowerShell/Tkinter 弹窗）的**同进程纯 Python 异步服务门面**。所有原本从 JS `fetch("/api/...")` 发起的请求改为通过 `run_in_background` 调用纯 Python 门面函数，彻底消灭 `127.0.0.1:8088` 回环 HTTP 开销。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 路由组 | 对照要点 |
|---|---|---|
| `upper_computer/app.py` | L68–120（`stream_queues`）、L155–253（连接与自检）、L254–420（网卡与 Wi-Fi + `_sync_wifi_ip_to_fleet`）、L421–907（预检/Docker/进程 + `select_file`/`select_folder`）、L908–1239（License/舞蹈更新/日志/CH341）、L1240–1635（机群/HTTP 群控/SSE/打开编导） | 逐条核对参数校验、错误码与返回字典键名，确保前端消费字段 100% 兼容 |
| `upper_computer/web/js/api.js` | 全文（L1–774） | 核对每个 API 方法的入参、静默标志、SSE 结束标记 `"__TASK_DONE__"` |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/services/`）

1. **`upper_computer/src/services/home_task_stream.py`**（建议 `<= 160` 行）
   - `# @exports: QtTaskStreamEmitter, run_streaming_task`
   - 基于 `QObject` + `Signal(str, str, bool)`（`task_id, text, is_err`）与 `Signal(str, bool, str)`（`task_id, ok, summary`）替代 Flask `/api/stream/<task_id>` + `stream_queues`。
   - `run_streaming_task` 在后台线程运行目标函数 `fn(log_cb)`，捕获异常并确保结束时发送 `"__TASK_DONE__"` 完结信号；线程安全投递回主线程 UI，绝不在工作线程触碰 `QWidget`。
2. **`upper_computer/src/services/home_conn_ops.py`**（建议 `<= 220` 行）
   - `# @exports: get_status_snapshot_op, connect_robot_op, disconnect_robot_op, run_startup_check_op, check_win_ch341_op, install_win_ch341_op, pick_local_file_qt, pick_local_folder_qt`
   - 替代 `/api/status`、`/api/connect`、`/api/disconnect`、`/api/startup_check`、`/api/system/check_windows_ch341`、`/api/system/install_windows_ch341`。
   - 用 Qt 原生 `QFileDialog.getOpenFileName` / `getExistingDirectory` 替代 `app.py:601` PowerShell STA 进程与 `app.py:1172` Tkinter 对话框（始终在 UI 线程调用并仅传入筛选后缀）。
3. **`upper_computer/src/services/home_wifi_ops.py`**（建议 `<= 240` 行）
   - `# @exports: list_interfaces_op, configure_nic_static_op, restore_nic_dhcp_op, auto_connect_op, scan_network_op, get_wifi_transport_status_op, probe_robot_wifi_op, scan_robot_wifi_op, connect_robot_wifi_op, configure_wifi_ipv4_op, configure_lora_tunnel_op`
   - 等价复刻 `app.py:254–420` 全部逻辑，包括 `_sync_wifi_ip_to_fleet` 写入 `get_fleet_registry()` 并触发 `notify_studio_fleet_updated()`。
4. **`upper_computer/src/services/home_deploy_ops.py`**（建议 `<= 260` 行）
   - `# @exports: run_precheck_op, fix_lora_stream_op, fix_docker_stream_op, list_images_and_containers_op, upload_image_sftp_op, load_docker_image_stream_op, container_control_op, config_autostart_op, ensure_autostart_and_start_op, robot_process_op, license_ops, deploy_dance_package_stream_op, fetch_logs_op`
   - 精确保留目录拖放热更新的临时打包逻辑：接收 `zip_path` 或 `folder_path` / 多文件路径列表，压缩至 `get_paths().temp_uploads_dir/*.zip`，通过 `http_lower_bridge.deploy_dance_zip`（或 SSH 回退）上传并重启运控进程，并在 `finally` 中安全删除临时 `.zip`。
   - 同步更新 `upper_computer/src/services/__init__.py` 与 `@exports`。

---

## 4. 1:1 接口与边界校验清单

- [ ] 对应 `app.py` 中首页及运维/向导用到的全部核心业务接口均已封装为纯 Python 门面函数，无遗漏字段。
- [ ] `home_deploy_ops.py`、`home_wifi_ops.py`、`home_conn_ops.py` 所有网络/SSH/串口操作均设计为同步纯函数供 `run_in_background` 或 `run_streaming_task` 调用，绝不阻塞 Qt 主线程。
- [ ] 舞蹈目录热更新保留 `finally` 清理临时 zip 包逻辑，且目标目录校验遵循路径安全白名单。
- [ ] 错误异常均捕获并附带真实原因（含 SSH 未连接/HTTP 超时/权限失败），严禁 `except: pass`。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对照 `app.py` 84 路由列表逐条核销归属，确认 `QFileDialog` 已覆盖原 `select_file` / `select_folder`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/services/home_task_stream.py upper_computer/src/services/home_conn_ops.py upper_computer/src/services/home_wifi_ops.py upper_computer/src/services/home_deploy_ops.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认新增模块均 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="02"` 为 `done` 与 `verified_closure=true`。
