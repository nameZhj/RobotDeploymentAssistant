# 通信协议与实机真实性规范

> 何时阅读：涉及上下位机 HTTP 通信、下位机 UDP `:8899` 运控桥、LoRa 配网、LRMP、ROS 桥接、下位机部署或实机 SSH 排查时必读。
> 前置文档：[01 仓库结构](01_REPO_MAP_AND_ENTRYPOINTS.md)。
> 要点速览：0) **最高红线**：机器人内部 `/home/ubuntu/vsis_mimic_deploy` 与 `/opt/vsis_nav` 等非本仓库文件**绝对只读**，除部署 `lower_computer/` 外一切机内变动/指令必走接口或协议命令，严禁 SSH 直改；1) 零假数据铁律，ROS/运控不可达须诚实返回 `ros_available: false` 与 HTTP `503`；2) 仅 Wi-Fi 配网走 LoRa，跨端业务全走 HTTP `:8090`，下位机本机转 UDP `:8899` 驱动 G1；3) 统一单次发送不自动重发动作，急停发 `STOP`。

---

## 0. 机器人内部环境只读保护铁律（绝对红线，任何时候强制遵守）

- **实机受保护环境清单**（依据 [G1机器人容器工程文件说明.docx](../G1机器人容器工程文件说明.docx)，2026-11-25 现场核对）：
  - `/home/ubuntu/vsis_mimic_deploy`（`bussiness` 分支 `b67c320`）：含入口 `run_bg.sh`、`g1_ctrl_vsis`、`lora_recv_group`、`vsis_install`、`license.json`、`FSM/`、`group/`、`isaaclab/`、`utils/`、`lora_repair/`、`secure/`、`navigation/nav_gait_bridge` 等全部源码、脚本、配置、资源与二进制产物。
  - `/opt/vsis_nav`：含 `navctl`、`manage.py`、`critical.sha256`、`state.json`、`last_pose.json`、`rootfs/workspace/cad/`（`nav_web_server.py` `:8095`、`bake_map.py`、`cad_zzm` 感知扩展）、`rootfs/zzm_ros/`（`ws_loc` FAST-LIO/Open3D/MID360、`mid360_to_velodyne_ws`、`autovsis` TEB Polar、`g1_controller`、`ws_livox`）及 ROS 1 Noetic 根环境。
- **绝对禁改铁律**：**MUST NOT** 在任何时候修改、覆盖、打补丁、删除或写入机器人内部任何**非本仓库（`RobotDeploymentAssistant`）**的代码、脚本、配置文件、策略/感知权重、地图资产或运行树文件，**MUST NOT** 破坏 `/opt/vsis_nav/critical.sha256` 指纹完整性。
- **唯一允许写入机器人的边界**：仅允许向独立部署目录部署或更新本仓库 `lower_computer/` 自身下位机代码，**MUST NOT** 混写或覆盖进入 `/home/ubuntu/vsis_mimic_deploy` 或 `/opt/vsis_nav`。
- **唯一允许的操作方式（接口与协议驱动）**：除部署本仓库 `lower_computer/` 代码及只读诊断外，**任何对机器人内部的变动与指令 MUST 通过既定接口或协议命令完成**（本仓库 HTTP `:8090`、下位机本机 UDP `:8899`、ROS 话题/服务、`/opt/vsis_nav/navctl` 命令、导航 Web `:8095` 接口、官方 `vsis_install` 等），**MUST NOT** 通过 SSH 直接修改机器人内部文件来规避接口、调试或临时打补丁。
- **现场 SSH 运维边界**：现场有线直连维护账号为 `unitree@192.168.123.164`（口令由现场会话/运行期安全提供，**MUST NOT** 将明文密码写入源码或 Git 跟踪文档）；SSH 仅限只读核查、部署本仓库 `lower_computer/` 代码及 §2 已登记豁免通道，绝不用于修改机内非本仓库文件。

---

## 1. 真实性铁律（零假数据 / 零 Demo 回调）

- 下位机所有状态、遥测、建图与运控接口 **MUST** 反映宿主机真实 ROS 1.17.4（`roscore`, `/opt/vsis_nav/navctl`, `rostopic`, `rosservice`, `rospy`）与真实运控连通性。
- ROS 不可达时 **MUST** 返回 `ros_available: false` 与 HTTP `503 Service Unavailable`；运控 UDP 桥未启用或 `PING` 超时时，`GET /api/v1/control/probe` **MUST** 返回 HTTP `503`（`reachable: false`），**MUST NOT** 伪造坐标或假回调。

---

## 2. 通道分工与 HTTP/UDP 契约

- **Wi-Fi 配网无感双通道（下位机 HTTP 优先 + LoRa 串口兜底，零 SSH）**：扫描 AP / 连 SSID / 配无线 IPv4 由下位机提供原生接口（有线宽带 HTTP `:8090` `/api/v1/wifi/*` 优先，LoRa 模拟串口 `WIFI_PING`/`WIFI_PROBE`/`WIFI_SCAN`/`WIFI_CONNECT_B64`/`WIFI_IPV4` 兜底；`g1_wifi_service` ↔ `RobotHttpClient` / `LoraWifiTunnel` ↔ `LoraWifiAgent`）。严禁经由配网接口修改任何有线网口（`eth0`/`enp*`）或与 `192.168.123.0/24` 冲突的静态网段。
- **跨端全走 HTTP（Port `8090`）**：`RobotHttpClient` ↔ 下位机 `src/api/routes.py`；上位机 **MUST NOT** 绕过下位机直发 UDP `:8899`。
- **SSH 通道豁免边界（例外清单，显式登记制）**：Wi-Fi 配网豁免已回收至下位机 HTTP/LoRa 原生接口，**MUST NOT** 再新增或回退 SSH 配网路径；SSH 仅限下列已登记**部署运维通道**（其余业务面一律以 HTTP `:8090` 为唯一主通道，下列通道满足退出条件后 **MUST** 回收至 HTTP 主通道）：
  - **镜像部署 SSH-only**：`upper_computer/app.py` `/api/images/upload`（经 `ssh_manager` 传包与 `docker load`，无 HTTP 端点）；退出条件＝HTTP 镜像上传/仓库通道实机验证通过后下线 SSH 上传。
  - **HTTP 失败回退 SSH**：`app.py` 中 `/api/license/status`、`/api/machine_id`（优先调用下位机 `GET /api/v1/system/machine_id`，失败回退 `deployment_core.read_machine_id`）、`/api/robot/process*`、`/api/logs`、`/api/dance/update`（调 `dance_updater.deploy_zip_package`）及容器启停（仅无 HTTP 目标或 HTTP 失败时回退 SSH）；退出条件＝对应 HTTP 端点在无 SSH 凭据部署形态下实机验证稳定后移除回退分支。
  - **登记义务**：新增任何 SSH 依赖 **MUST** 先在本清单登记通道、理由与退出条件；未登记即新增视为违反通道分工。
  - **SSH 操作边界约束**：上述全部已登记豁免通道 **MUST** 严格遵守 §0 只读保护铁律，仅可调用既有官方工具/命令或部署本仓库 `lower_computer/`，**MUST NOT** 经 SSH 直接修改 `/home/ubuntu/vsis_mimic_deploy` 或 `/opt/vsis_nav` 等非本仓库文件。
- **下位机本机 UDP 运控桥（Port `8899`）**：`G1UdpMotionBridge` 将 `STAND`/`GAIT`/`PASSIVE`/`STOP`/速度指令/`DANCE,<alias>` 打包为 `TARGET|COMMAND\n`（ASCII、`<= 192` 字节、禁 `|` 与 `GETDANCELIST`）发送至同机 G1 运控接收器，**单次发送绝不自动重发**。
- **连通探测端点**：新增 `GET /api/v1/control/probe`（返回 `200`/`503`、`PING/PONG` RTT 与可达状态）；新增或修改任意端点时 **MUST** 同步客户端、下位机路由与测试。

---

## 3. LRMP 帧规范、控制权与回包协议

- **安全与故障闭环**：`ControlArbiter` 与 `AuthorityStateMachine` 强制 `FREE`/`MANUAL`/`CHOREO` 互斥，越权返回 `409 Conflict`；`SafetyCoordinator` 对 `FAULT,ERROR`/`FAULT,FATAL` 及 `ESTOP`/`FAULT`/`MANUAL_OVERRIDE` 模式执行立即熔断（取消 ROS 规划、清零 `cmd_vel`、中止任务链、锁定仲裁器），待 `FAULT,CLEAR` 且状态脱离异常态后自动解锁；`FAULT,WARN` 仅告警不熔断；`NAV_STATUS,FAILED,LOC_LOST` 快速中止当前导航、不锁手动控制权并触发下位机自动重定位优先三阶段流程（`POST /api/v1/navigation/relocalize`：ROS 服务 → 先验 `/initialpose` → `navctl restart localization` 兜底，未收敛切换上位机 2D 手动设初始位姿）。
- **急停规则**：触发 `EMERGENCY` 时下位机 **MUST** 取消 ROS 规划、清零 `cmd_vel` 并向 UDP 发送 `STOP`（**MUST NOT** 发送 `PASSIVE`）。
- **G1 UDP 完整回包与事件流**：`g1_udp_protocol.py` 与 `G1UdpMotionBridge` 解析 `TARGET|PONG`、`ACK,<CMD>[,<DETAIL>]`、`ERR,<CMD>,<REASON>`、`DANCE_START,<ALIAS>`、`DANCE_DONE,<ALIAS>,<RESULT>[,<REASON>]`、`STATE,<MODE>,<ACTIVE_DANCE>[,<NAV_INPUT>]`（兼容 3/2 参数）、`NAV_STATUS,<STATUS>[,<REASON>]`、`FAULT,<LEVEL>,<CODE>[,<DETAIL>]`（兼容 `FAULT,CLEAR,CLEAR,<CODE>`）；`PROBE` 后同步 `QUERY_STATE`/`QUERY_NAV`；`RX` 线程通过独立队列分发异步事件至 `SafetyCoordinator`，绝不阻塞 `ACK`/`PONG` 接收。
- **Webhook 与 SSE 实时推送**：`TaskChainExecutor` 与 `SafetyCoordinator` 将任务与故障/状态/重定位事件推送至 `WebhookDispatcher`，`RosLiveSlamTap.set_robot_state()` 同步唤醒 `/api/v1/slam/stream` 刷新 UI。

---

## 4. ROS 速率、PCD 资产、Virtual 边界与零 Demo 播种

- 上位机实时刷新频率 **MUST** 跟随 ROS 实际发布频率；保留用户上传 `.pcd` 作为地图资产，优先消费真实机载 ROS 数据。
- `Virtual*` 仿真组件仅用于离线单测（如 `HttpTrajectoryClient` 虚拟回退），**MUST NOT** 冒充真机；`ensure_seeded(db)` **MUST** 默认创建 `0` 轨道、`0` 假动作的空白舞台。

## 自检清单

- [ ] 未修改机器人内部任何非本仓库文件（`/home/ubuntu/vsis_mimic_deploy` 与 `/opt/vsis_nav` 绝对只读），除部署 `lower_computer/` 外所有机内操作均经接口或协议命令完成
- [ ] ROS/UDP 不可达时均返回真实 `503` 诊断，无假数据或自动重发动作帧
- [ ] Wi-Fi 配网走 LoRa，跨端业务走 HTTP `:8090`，运控动作经下位机本机 UDP `:8899` 下发
- [ ] `EMERGENCY` 固定发送 `STOP`，任务链兼容有/无 `DANCE_DONE` 回包场景
