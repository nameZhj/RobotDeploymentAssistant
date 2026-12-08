# Step 06: 左栏基础姿态卡片、十字方向盘与双轨 5Hz 遥控绑定

> **前序依赖**：Step 05 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严禁另起一套不一致的键盘映射或运动指令格式（必须复用 `teleop_control.py` / `teleop_bridge.py` 单一事实来源）；严禁编写/运行单元测试。

---

## 1. 目标与边界

实现首页下半区左栏（45% 宽，最小 360px）：**「基础姿态」2×2 卡片** 与 **「移动与转向控制」卡片**（3×3 十字方向盘 + 左/右转按钮 + `ALL|`/`A,B|` 自定义指令发送栏），并通过复用 `TeleopKeyController` 与 `UnifiedTeleopKeyFilter` 实现 100% 等价的双轨 5Hz（200ms）按住遥控、松手自动软停、窗口失焦抢占停发与全队急停。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 / 既有共享模块 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/tab_robot_control.html` | L72–148（`.workspace-left`） | 姿态 4 按钮精确文案与按键：`1 解锁站立 / 退出导航并站立`、`2 激活步态 / 退出导航进入遥控`、`! 趴下卸力 / 阻尼保护（需点击确认）`、`空格 全队急停 / 向全部机器人下发急停`；3×3 D-Pad (`W/A/Space/D/S`) + `Q/E` 旋转；自定义指令前缀与发送 |
| `upper_computer/web/js/robot_control.js` | L37–66, L1044–1288（双轨 5Hz 遥控、`_teleopGen`、`_trackInFlight` `1200ms` 超时放行、`sendStopCommand`、`triggerGlobalEstop`） | 显式禁用 `'0'` 快捷键；`PASSIVE` 仅能鼠标点击弹窗确认；`STOP`/`Space` 发 `global_estop(frames=3)` 给全部机器人；松手发送 `emergency=False` 软停 |
| `upper_computer/src/protocol/teleop_control.py` | `TELEOP_TICK_INTERVAL_MS`, `TeleopKeyController`, `normalize_qt_key` | 复用既有 Qt 遥控核心，不复制按键映射 |
| `upper_computer/src/ui/common/unified_teleop_controller.py` / `teleop_key_filter.py` | 5Hz 双轨控制器、`_cmd_gen` 抢占、焦点过滤 | 若需复用或轻微参数化（如自定义 `on_estop` 调用 `global_estop(frames=3)` 与单步回调日志），优先共享而非重写 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/posture_motion_cards.py`**（建议 `<= 260` 行）
   - `# @exports: PostureControlCard, MotionDpadCard`
   - `PostureControlCard`：标题 `"基础姿态"` + 2×2 网格 4 张动作按钮（均设 `Qt.FocusPolicy.NoFocus`），精确保留角标 `1`、`2`、红色 `!`、红色 `空格` 与副标题。
   - `MotionDpadCard`：标题 `"移动与转向控制"` + 3×3 D-Pad（`▲ W` / `◀ A` / 红色 `■ Space` / `▶ D` / `▼ S`，`72×64` 视觉比例）+ 2 列转向按钮（`↺ 左转 (Q)` / `↻ 右转 (E)`）+ 底部自定义指令行（`#ctrl-active-target-prefix` 动态展示 `ALL|` 或 `A,B|` + `QLineEdit` 占位 `"自定义指令"` [`ClickFocus`] + `"发送"` 按钮）。
   - 提供 `set_key_active(key_name: str, active: bool)` 与 `set_target_prefix(text: str)` 方法，键盘按住与鼠标按住时同步点亮对应按钮霓虹高亮态。
2. **`upper_computer/src/ui/home/home_teleop_binder.py`**（建议 `<= 250` 行）
   - `# @exports: HomeTeleopBinder`
   - 绑定 `PostureControlCard` / `MotionDpadCard` 的鼠标 `pressed`/`released`/焦点离开事件与窗口级 `UnifiedTeleopKeyFilter`。
   - **安全聚焦隔离**：当任意 `QLineEdit`/`QTextEdit`/`QComboBox`/模态弹窗聚焦，或按住 `Ctrl`/`Alt`/`Meta` 组合键时，自动跳过键盘遥控（`Ctrl+1..9` 交由编队卡片处理）；点击启动遥控前主动对自定义指令框执行 `clearFocus()`。
   - **运动 & 抢占闭环**：
     - `1` / 点击 `STAND`：`send_command("STAND", exit_nav=True)`
     - `2` / 点击 `GAIT`：`send_command("GAIT", exit_nav=True)`
     - 点击 `PASSIVE`：立即 `clear_all_movement(send_stop=False)` 后弹出 `PassiveConfirmModal`，确认才发 `PASSIVE`；**键盘无 `PASSIVE` 快捷键**。
     - `Space` / 点击中心 `■ Space` / 点击 `"全队急停"`：立即递增 `_cmd_gen` 停发遥控循环，并向**全队全部机器人**执行 `http_lower_bridge.send_global_estop_all(frames=3)`。
     - 平移 `WASD` + 旋转 `QE`：`200ms`（5Hz）双轨并发，每轨独立 `1200ms` 在途超期保护，附带 `teleop_session` + `teleop_seq`；全部松开或窗口失焦/弹窗打开时发送软停 `stop(emergency=False)`。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 按钮文案、键盘角标、鼠标按住/移出控件取消（不卡键）与原生 `robot_control.js` 完全一致。
- [ ] `Space` / 急停按钮无论当前选中哪几台，均无条件向**全队**发送 3 帧急停。
- [ ] 按住 `W` 的同时点按或按住 `Q`（双轨斜走+旋转）各自独立以 5Hz 下发，互不阻塞。
- [ ] 聚焦在自定义指令框打字（输入 `wasdqe12` 或空格）时不会触发误遥控，按回车直接发送并在之后自动回交或清理移动态。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_robot_control.html:72-148`、`robot_control.js:1044-1288` 与 `posture_motion_cards.py` / `home_teleop_binder.py`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/posture_motion_cards.py upper_computer/src/ui/home/home_teleop_binder.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="06"` 为 `done` 与 `verified_closure=true`。
