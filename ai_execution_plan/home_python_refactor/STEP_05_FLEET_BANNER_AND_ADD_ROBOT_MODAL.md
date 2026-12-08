# Step 05: 顶部控制目标编队横幅、设备卡片与全局弹窗

> **前序依赖**：Step 01–04 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严禁删除 `web/` 与 `app.py`；严禁编写/运行单元测试。

---

## 1. 目标与边界

实现首页上半区 `.ctrl-target-banner`（`控制目标与编队` 横幅 + 水平机群卡片流）及三个全局弹窗（`FixStreamModal`、`HomeAddRobotModal`、`PassiveConfirmModal`），完整复刻多机多选竞态保护、身份冲突重绑、急停锁定复位与 `Ctrl+1..9` 快捷键切换。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/tab_robot_control.html` | L1–70（`.ctrl-target-banner`、`#ctrl-target-grid-container`） | 标题 `"控制目标与编队"`、选中摘要徽章 `#ctrl-selection-status`、`"全选"`/`"取消全选"`、`"添加机器人"`、`?` 提示内容（设备管理/目标编队/姿态控制/移动转向） |
| `upper_computer/web/components/modals.html` | L1–126 | `#fix-stream-modal`（720px）、`#modal-add-robot`（520px + 快捷推荐芯片）、`#modal-confirm-passive`（440px `"危险操作确认"`） |
| `upper_computer/web/js/robot_control.js` | `fleet` 同步、`_selectionEditSeq`、`_savingSelectionCount`、`toggleSelectAll`、`renderTargetCards`、健康轮询（4000ms）、`confirmRobotIdentity`、`clearHttpEstop`、`Ctrl+1..9` | **防竞态核心**：保存选区期间丢弃旧轮询回包；编队非空时至少保留 1 台选中；状态胶囊中文映射表 |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/fleet_robot_card.py`**（建议 `<= 240` 行）
   - `# @exports: MOTION_STATE_LABELS, FleetRobotCard`
   - 卡片最小宽 `130px`、最大宽 `220px`；选中态青色霓虹边框 `.active`，安全锁红光 `.safety-locked`。
   - 顶部：复选框（点击切换多选，等效 `Ctrl+Click`）+ `"机器人"` + 悬停显示右上角 `✕` 移除按钮。
   - 中部：大号 `Robot <ID>`；次行左侧 `已连接`/`未连接`/`检测中`，右侧快捷键 `Ctrl+<i+1>`。
   - 底部状态胶囊行（在线时展示）：
     - 中文状态胶囊：`PASSIVE->已卸力`、`STAND/STANDING->站立中`、`GAIT->步态就绪`、`NAV_ACTIVE->导航步态`、`DANCE/DANCING->舞蹈中`、`ESTOP->已急停`、`FAULT->异常锁定`、`MANUAL_OVERRIDE->手柄接管`（或实时 `active_dance` 名称）。
     - 若 `identity_conflict`：红色 `"身份冲突(IP漂移)"` + `"确认重绑"` 按钮（调用 `get_fleet_selection_store().confirm_rebind_identity(rid)`）。
     - 若 `estop_locked`：红色 `"急停锁定"` + `"复位"` 按钮（调用 `http_lower_bridge.clear_estop`）。
     - 若 `safety_locked` 或 `active_faults` 含 `ERROR`/`FATAL`：红色 `"异常告警"` 胶囊。
2. **`upper_computer/src/ui/home/fleet_target_banner.py`**（建议 `<= 260` 行）
   - `# @exports: FleetTargetBanner`
   - 顶栏含脉冲绿点 + 动态摘要文本（`已选: 无`、`已选: Robot A`、`已选: 全选 [A,B] (共 2 台)`、`已选: 多选 [A,C] (共 2 台)`）、`"全选"`/`"取消全选"`、`"添加机器人"`、`HelpBubbleIcon`。
   - 数据绑定 `get_fleet_registry()` 与 `get_fleet_selection_store()`（并兼容与 `MainStudioWindow` 的实时双向同步），内置 `_selection_edit_seq` 与 `_saving_selection_count` 防竞态屏障，防止 `4000ms` 健康轮询覆盖正在编辑的多选状态。
   - 空机群展示居中占位：`"暂无在线机器人"` / `"点击扫描、添加机器人，或在运维中心管理设备"`。
3. **`upper_computer/src/ui/home/home_modals.py`**（建议 `<= 250` 行）
   - `# @exports: FixStreamModal, HomeAddRobotModal, PassiveConfirmModal`
   - `FixStreamModal`：720px，标题、`"复制日志"`、`"关闭"`、步骤进度条（`status_text`, `percent%`）与 320px 流式日志框（订阅 `QtTaskStreamEmitter`）。
   - `HomeAddRobotModal`：520px，`#input-new-robot-id`（调用 `validate_robot_id`）、错误提示、4 枚可用字母+`R<N+1>`+`G1_02` 快捷芯片、IPv4 与重复 IP 校验、端口默认 `8090`（`80..65535`）、`"确认添加"` / `"取消"`。
   - `PassiveConfirmModal`：440px，标题 `"危险操作确认"`、正文 `"请确保机器人处于可以卸力的状态。是否卸力？"`、`"取消"`、红色 `"确认卸力"`。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 单击卡片切单选、`Ctrl/Meta+点击` 或点复选框切换多选，且队列非空时绝不允许选区变成 0 台（`toggleSelectAll` 取消全选时保留第 1 台）。
- [ ] `Ctrl+1..9` 快捷选中对应序号机器人（仅在首页焦点安全、无模态弹窗阻挡时生效）。
- [ ] 修改/增删/选择机群同步写入 `get_fleet_registry()` 并实时通知 `MainStudioWindow`（`notify_studio_fleet_updated()`）。
- [ ] 移除最后一台或离线卡片时，所有状态数字和胶囊无遗留脏渲染（子控件移除使用 `deleteLater()`）。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_robot_control.html:1-70`、`modals.html:1-126` 与 `robot_control.js` 编队渲染/健康刷新逻辑。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/fleet_robot_card.py upper_computer/src/ui/home/fleet_target_banner.py upper_computer/src/ui/home/home_modals.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="05"` 为 `done` 与 `verified_closure=true`。
