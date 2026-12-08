# Step 03: 后端服务线程安全加固与模块化卫生整理

> **前序依赖**：Step 02 已完成。  
> **严格禁止**：严禁破坏 `MainStudioWindow` 与现有 `app.py` 基线；严禁改动机器人内部目录 `/home/ubuntu/vsis_mimic_deploy`、`/opt/vsis_nav`；严禁编写/运行单元测试。

---

## 1. 目标与边界

消除 `upper_computer/backend/` 在多线程 Qt `run_in_background` 并发调用下已探明的线程安全隐患、重复方法定义与导入期副作用，同时保持公开单例签名不变，使首页桌面端与「舞台编导」窗口共享稳固的后端底座。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 已知缺陷 / 关注点 | 对照要点 |
|---|---|---|
| `upper_computer/backend/serial_manager.py` | L552（带锁 `get_status`）与 L686（**无锁覆盖定义**的 `get_status`） | 删除或合并 L686 重复定义，保留带 `_lock`/`_history_lock` 的唯一权威版本 |
| `upper_computer/backend/g1_wifi_service.py` | `_cached_wired_host`、`_cached_wifi_host`、`_last_transport_info` 多线程读写无锁 | 为传输缓存增加 `threading.RLock()`，确保并发探测与状态读写线程安全 |
| `upper_computer/backend/network_manager.py` | `scanning`, `scan_progress`, `scan_results`, `auto_detecting`, `_manual_disconnect_pause_until` 无锁 | 增加 `threading.RLock()` 并提供线程安全的只读快照访问器 |
| `upper_computer/backend/lora_wifi_tunnel.py` | `serial_port`, `baudrate`, `target_id`, `target_ip`, `tx_history` 无锁 | 增加 `threading.Lock()` 保护配置与发送历史记录 |
| `upper_computer/backend/ssh_client.py` | L15 导入期执行 `logging.basicConfig(...)` 干扰主程序日志配置 | 移除模块顶层 `logging.basicConfig`，统一复用 `src.core.logger` / 标准 logger |
| `upper_computer/backend/npz_service.py` / `preview_manager.py` | 导入尾行直接实例化并落盘 `preview/.initialized` | 保持行为兼容性同时补充异常日志记录（禁止吞异常） |

---

## 3. 目标模块改动规划

1. **`upper_computer/backend/serial_manager.py`**
   - 排查并修复重复 `def get_status(self)`（保留 L552 带锁版本，消除 L686 覆盖冲突）。
   - 检查 `_reader_loop` 与 `send_command` 的异常处理，确保无裸 `except: pass`。
2. **`upper_computer/backend/g1_wifi_service.py`**
   - 新增 `self._state_lock = threading.RLock()`，保护 `_cached_wired_host`、`_cached_wifi_host`、`_last_transport_info`；确保线程池探测不出现脏读/写撕裂。
3. **`upper_computer/backend/network_manager.py`**
   - 新增 `self._state_lock = threading.RLock()`，保护 `scanning`、`scan_progress`、`scan_results`、`auto_detecting`、`_manual_disconnect_pause_until`。
4. **`upper_computer/backend/lora_wifi_tunnel.py`**
   - 新增 `self._lock = threading.Lock()` 保护 `tx_history` 与端口/目标切换。
5. **`upper_computer/backend/ssh_client.py`**
   - 移除模块导入顶层 `logging.basicConfig(...)` 副作用（由 `main.py` 统一初始化日志）。
6. **`upper_computer/backend/` 头部注释规范化**：
   - 检查本次涉及修改的 `backend/*.py`，补齐无破坏性的 `# @file:` / `# @brief:` / `# @exports:` 规范头部与类型提示（注：大型历史文件不超界强行改写无关业务逻辑，重点保证接口零破坏、线程零竞争）。

---

## 4. 1:1 兼容与安全校验清单

- [ ] `serial_manager`, `g1_wifi_service`, `network_manager`, `lora_wifi_tunnel`, `ssh_client` 所有公开方法名、参数与返回 dict 结构 **100% 向后兼容**（`MainStudioWindow`、`app.py` 照常可导入调用）。
- [ ] `SerialManager.get_status` 仅存唯一定义且在 `_lock` + `_history_lock` 保护下返回拷贝。
- [ ] 并发调用 `g1_wifi_service.detect_transport()` 与 `network_manager.scan_network()` 无竞争条件或裸 `except: pass`。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：重点对比修改前后的 `git diff -- upper_computer/backend/`，确认无业务语义变化。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/backend/serial_manager.py upper_computer/backend/g1_wifi_service.py upper_computer/backend/network_manager.py upper_computer/backend/lora_wifi_tunnel.py upper_computer/backend/ssh_client.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部编译退出码为 `0` 且 `verify_deep_closure.py` 输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="03"` 为 `done` 与 `verified_closure=true`。
