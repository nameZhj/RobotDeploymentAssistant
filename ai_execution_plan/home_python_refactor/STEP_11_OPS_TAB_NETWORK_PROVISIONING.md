# Step 11: 运维中心「网络管理」页签与 5G 优先 Wi-Fi 列表

> **前序依赖**：Step 01–03、10 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严格保留 `eth0` 板载禁改与 `192.168.123.x` Wi-Fi 子网冲突防护；严禁编写/运行单元测试。

---

## 1. 目标与边界

完整迁移运维中心复杂度最高的「网络管理（`#tab-network`）」页签：无缝 3 通道（`wired_http` > `lora_serial` > `wifi_http`）自动识别横幅、可折叠 PC 网卡与 Windows CH341 驱动抽屉、5GHz 优先的附近 Wi-Fi 扫描搜索列表、连接卡片、DHCP/Static IPv4 配置卡片、“绑定到群控”、只读有线网口胶囊条，以及底部可展开控制台条。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/web/components/ops_tabs/tab_network.html` | 全文（199 行） | 顶部 `.net-transport-banner`、可折叠 `#tp-pc-tools-drawer`、左栏 `附近 Wi-Fi`（`wlan0` / 刷新 / 搜索 / 列表）、右栏 3 张叠放卡（`连接 Wi-Fi` / `无线 IP 配置（可选）` + `绑定到群控` / `有线网口（只读）`）、底部 `.ops-console-strip` |
| `upper_computer/web/js/tab_panels.js` | `TabNetwork` 全部实现 | 1) 断线且 PC 网卡未就绪时 `"设为 192.168.123.200"` 橙色提示态 `.needs-attention`；2) Windows CH341 安装提权弹窗提示后 `4000ms` 自动复检；3) 屏蔽 `eth0` 与 `is_forbidden_onboard_ifname`；4) 禁止 Wi-Fi 静态 IP 填 `192.168.123.x`；5) AP 标签（`开放`、`已连接`、`双频·5G优先`、`双频·2.4G降级`、`5GHz`、`2.4G降级`、`已保存IP`） |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **`upper_computer/src/ui/home/ops_wifi_ap_list.py`**（建议 `<= 220` 行）
   - `# @exports: OpsWifiApList`
   - 负责 `#tp-wifi-ap-list` 附近 Wi-Fi 列表卡片、AP 数量徽章 `#tp-wifi-ap-count`、前端实时关键字过滤搜索 `#tp-wifi-search`、以及频率/安全/已连接/已保存配置标签渲染（`开放`、`已连接`、`双频·5G优先`、`双频·2.4G降级`、`5GHz`、`2.4G降级`、`已保存IP`）。
   - 点击任意 AP 项发射 `apSelected(dict)`，回填 SSID、已保存静态 IPv4 配置，并在安全/频率异常时给出对应引导文本。
2. **`upper_computer/src/ui/home/ops_tab_network.py`**（建议 `<= 260` 行）
   - `# @exports: OpsTabNetwork`
   - 顶栏：通道徽章（`有线连接 (host · ms)` / `Wi-Fi (host · ms)` / `LoRa 串口 (port)` / `未连接`）、引导描述、`设为 192.168.123.200`（带 `.needs-attention` 橙色动态切换）、`"重新检测"`、`"网卡/串口"` 折叠抽屉开关。
   - 抽屉：左区本机网卡下拉 + `"刷新"` + `"恢复 DHCP"`；右区 Windows CH341 驱动状态 + `"刷新"` + `"安装驱动"`（执行 `install_win_ch341_op`，弹窗说明后 `4000ms` `QTimer.singleShot` 自动复检）。
   - 右栏 3 卡：
     1. `连接 Wi-Fi`：`刷新状态`、右上角 `HelpBubbleIcon` 优先级说明、`SSID`、`密码`（支持 `显示`/`隐藏` 切换与回车触发连接）、`"连接"`。
     2. `无线 IP 配置（可选）`：DHCP(`auto`) / 静态(`manual`) 切换、IP/子网掩码（默认 `255.255.255.0`）/网关/DNS 输入框、`应用 IP`（校验拒绝 `eth0` 与 `192.168.123.x`）；底栏展示 `当前无线 IP` + 目标编号（默认 `A`）+ `"绑定到群控"`（写入 `http_lower_bridge` 与 `get_fleet_registry()` 并刷新首页编队）。
     3. `有线网口（只读）`：渲染只读胶囊如 `eth0: 192.168.123.164/24 (只读)`。
   - 底部接入 `ExpandableConsoleStrip`（`126px` / `62%` 展开）。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 三通道优先识别与状态横幅、橙色引导按钮切换逻辑与 `TabNetwork` 100% 一致。
- [ ] `is_forbidden_onboard_ifname` 与 `is_wired_mgmt_ip` 复用 `src.network.network_constants` 单一事实来源，绝不硬编码二次拷贝。
- [ ] 绑定无线 IP 到群控后，首页顶部横幅与设备管理表立即刷新生效。
- [ ] 密码框切换明文/密文与回车提交正常工作；CH341 安装 4s 自动复检定时器在销毁时安全取消。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：对比 `tab_network.html:1-199` 与 `tab_panels.js` `TabNetwork` 每一项检查。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/ops_wifi_ap_list.py upper_computer/src/ui/home/ops_tab_network.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="11"` 为 `done` 与 `verified_closure=true`。
