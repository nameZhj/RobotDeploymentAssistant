# RobotDeploymentAssistant 工程与交付铁律

> 本文件在每次会话自动生效。所有代码修改类任务必须严格遵循 `.agents/skills/delivery-closure/SKILL.md` 的标准交付闭环流程。

## 1. 需求闭环强制约束（防遗漏）
- 动手修改前，必须将用户的每一条需求逐条编号拆解为可验证的验收清单。
- 禁止只实现“主流程”而忽略边界条件（如：失败回滚、重连状态同步、按钮文案与职责、取消/异常退出清理）。
- 回复用户前必须逐条回查所有需求编号与交互分支，全部落地且有静态/语法检查、文件卫生门禁或只读实机接口核查证据后方可交付。

## 2. 架构边界与复用原则
- **瘦上位机 / 厚下位机**：上下位机通信优先采用单步高层语义接口；流程编排、姿态保护（`ensure_gait`）、导航模式切换与退出（如 `finish-mapping` 后显式 `navctl stop`）及仲裁释放（`RELEASE`）尽量由下位机闭环完成，上位机不堆砌碎片化判断。
- **单一事实来源（Single Source of Truth）**：Web 控制台与 Qt 桌面端共用同一套底层控制/网络/遥控配置，禁止维护两套不一致的按键映射、IP/端口解析或运动指令格式。
- **文件卫生红线**：`upper_computer/src/` 与 `lower_computer/src/` 下每个 `.py` 文件必须 `<= 300` 行，且前 10 行包含 `# @file:`、`# @brief:`、`# @exports:` 元数据头。

## 3. 实机安全红线（严禁触碰）
- **严禁测试舞蹈或未授权运控**：严禁向非 `127.0.0.1` 的实机发送 `/api/v1/control/dance`、`DANCE,` 或未经用户明确授权的运动控制指令。
- **严禁修改机器人内置环境**：严禁改动 `/home/ubuntu/vsis_mimic_deploy` 或 `/opt/vsis_nav` 目录下的文件；下位机部署仅允许使用 `deploy_lower_computer.ps1`。
- **实机验证原则**：实机连通测试默认仅限只读 `GET` 接口（`/api/v1/health`、`/api/v1/navigation/discovery`、`/api/v1/slam/*`、`/api/v1/system/logs`）；涉及运动/建图保存的动作一律交由用户确认后在实机测试。

## 4. 交付前代码自审清单（防低级缺陷）
- **下位机（`lower_computer/`，容器运行 Python 3.8）**：
  1. 兼容 Python 3.8 语法（启用 `from __future__ import annotations`，避免 3.10+ 运行时联合类型语法）。
  2. 多线程共享状态与 stdout 协议流必须加 `threading.Lock()`；POSIX 子进程须 `start_new_session=True` 并在停止时 `os.killpg` 清理整个进程组。
  3. 建图结束（无论「取消建图」还是「保存建图」）必须主动执行 `navctl stop` 退出导航模式并释放 `arbiter` 至 `FREE`。
  4. 所有外部传入路径或文件名（如 `map_name`、`?path=`）必须做正则清洗与后缀白名单校验。
  5. 确认机载真实路径（如 `/opt/vsis_nav/rootfs/zzm_ros/ws_loc/...`）与 ROS 话题发布者状态（优先匹配 Published 话题），不靠猜测硬编码。
- **上位机（`upper_computer/`）**：
  1. 非文本按钮统一 `Qt.FocusPolicy.NoFocus`；文件名/参数输入框统一 `ClickFocus`，启动控制前主动 `clearFocus()`。
  2. 全局键盘过滤器必须排除 `Ctrl/Alt/Meta` 组合键、模态弹窗、非活动窗口及所有 `QLineEdit/QTextEdit/QPlainTextEdit/QAbstractSpinBox` 聚焦场景。
  3. 高频 5Hz 遥控循环必须具备防堆积与 `STOP` 世代号（`_cmd_gen`）抢占取消能力，切页/失焦自动停发并归零。
  4. 非建图状态下**严禁**拉取或覆盖视口实时点云，由用户自主控制已有 `.pcd` 地图显示/隐藏；建图期间必须做全量增量点云累计与均匀降采样，避免旧区域被新帧覆盖或截断。

## 5. 禁止单元测试与必过检查门禁（每次代码改动后必须执行）
1. **永久禁止单元测试（硬性红线）**：**严禁**在本仓库编写、保留或运行任何单元测试（包括 `pytest`、`unittest`、`tests/` 目录、`test_*.py` 文件及任何 mock/离屏单测脚本），永远不要进行单元测试。
2. 每次代码改动后必须执行 `python ai_execution_plan/verify_deep_closure.py`（必须输出 `[CLOSURE OK]`）。
3. 对修改过的 `.py` 文件执行 `py_compile` 语法检查，并完成逐行代码自审与必要的实机只读 `GET` 核查。
