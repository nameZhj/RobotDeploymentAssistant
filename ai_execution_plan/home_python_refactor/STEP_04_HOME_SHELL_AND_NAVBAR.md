# Step 04: 首页主框架 HomeMainWindow、导航栏与授权浮窗

> **前序依赖**：Step 01–03 已完成。  
> **严格禁止**：严禁改动 `main` 分支；严禁删除 `web/` 与 `app.py`；严禁编写/运行单元测试。

---

## 1. 目标与边界

构建纯 Python 首页顶层主窗体 `HomeMainWindow(QMainWindow)`、顶部玻璃拟态导航栏 `HomeNavbar` 与「设置 ▾」下拉授权浮窗 `SettingsLicensePopover`，复刻原 `1320×860`（最小 `1050×720`）窗口几何、品牌视觉、状态徽章与跨窗口唤起「舞台编导」能力。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 元素 | 对照要点 |
|---|---|---|
| `upper_computer/web/index.html` | L1–26 | 整体纵向 flex 骨架：`header.navbar` + `main.content-container` + 模态遮罩层 |
| `upper_computer/web/components/navbar.html` | L1–61 | 36×36 发光 Logo、`VSISLAB 机器人助手` 渐变标题、状态徽章 `#ctrl-serial-status-badge`、右侧按钮组：`一键部署向导`、`舞台编导`、`网络管理`、`设置 ▾` |
| `upper_computer/web/css/style.css` | L105–300, L3684–3803 | 胶囊导航区圆角、蓝紫/青绿高亮渐变阴影、330px 设置下拉悬浮卡片样式 |
| `upper_computer/web/js/app.js` | `startStatusMonitor`（4000ms）、`refreshLicenseStatus`、`openOpsModal`、`/api/system/open-studio` 调用（L178–195） | 连接状态首次就绪触发 License 刷新；点击设置刷新 License；外部点击自动收起设置菜单 |
| `upper_computer/main.py` | L214–225 | 标题 `"VSISLAB 机器人助手 - G1 商业化部署系统"`，默认 `1320×860`，最小 `(1050, 720)`，图标 `app_icon.ico` / `app_icon.png` |

---

## 3. 目标纯 Python 模块规划（`upper_computer/src/ui/home/`）

1. **资产迁移**：复制 `upper_computer/web/assets/app_icon.png` 至 `upper_computer/assets/app_icon.png`（不删除原文件），并在 `src/core/paths.py` 或 `home_theme.py` 解析。
2. **`upper_computer/src/ui/home/home_navbar.py`**（建议 `<= 220` 行）
   - `# @exports: HomeNavbar`
   - 左侧：36×36 `app_icon.png` 带青色光晕边框 + `"VSISLAB 机器人助手"`（青白渐变视觉）。
   - 右侧状态区：在线状态胶囊（`dot` 8×8 红/绿/黄指示灯 + 文本 `"未连接"` / `"已连接"` / `"已连接 (online/total)"`）。
   - 右侧动作胶囊组：
     1. `"一键部署向导"`（青紫渐变，发射 `openWizardRequested`）
     2. `"舞台编导"`（高亮蓝紫光晕加粗，Tooltip `"打开舞台编导桌面工作台（含 3D 预览、建图导航、队形与任务链编排）"`，发射 `openStudioRequested`）
     3. `"网络管理"`（青绿渐变，发射 `openOpsTabRequested("tab-network")`）
     4. `"设置 ▾"`（切换 `SettingsLicensePopover` 显隐，打开时刷新 License 状态）
3. **`upper_computer/src/ui/home/home_license_popover.py`**（建议 `<= 190` 行）
   - `# @exports: SettingsLicensePopover`
   - `Qt.WindowType.Popup` 330px 宽度浮窗（自动在外部点击收起），复刻 `#settings-license-status` 四态渲染：
     - `"暂未检测到授权信息"` / `"暂未连接机器人"`
     - 绿色 `"授权已生效"`（展示 `model`、`customer`、`expire_date`、`dance_count`）
     - 红色 `"授权校验未通过"` / 黄色 `"未检测到 License 文件"`
   - 顶部 `"导入 License"` 按钮发射 `importLicenseRequested`（打开运维中心 `tab-license`）。
   - 底部 `"核心功能与运维"` 分组卡片与整行入口按钮 `"运维与调试中心"` | `"进入"`（发射 `openOpsTabRequested("tab-robots")`）。
4. **`upper_computer/src/ui/home/home_main_window.py`**（建议 `<= 250` 行）
   - `# @exports: HomeMainWindow`
   - 初始化窗体标题 `"VSISLAB 机器人助手 - G1 商业化部署系统"`、尺寸 `1320×860`、最小 `1050×720`、图标 `app_icon.ico`。
   - 组装 `HomeNavbar` + 中心首页占位/工作区容器 + `BlockingProgressOverlay` + `ToastManager`。
   - 挂载 `4000ms` 后台状态监控 `QTimer`（调用 `get_status_snapshot_op`；窗口关闭 `closeEvent` 清理所有定时器与后台任务；支持在同进程通过 `launch_studio_window()` 唤起 `MainStudioWindow`）。

---

## 4. 1:1 界面 / 交互 / 边界校验清单

- [ ] 窗口初始尺寸、最小尺寸、标题、图标、按钮文案顺序（`一键部署向导` / `舞台编导` / `网络管理` / `设置 ▾`）与 `navbar.html` 100% 一致。
- [ ] `SettingsLicensePopover` 在 `offscreen` 模式及多屏场景下定位不越界、点击外部自动关闭。
- [ ] `HomeMainWindow.closeEvent` 安全停止全部 `QTimer` 与流监听器，无悬空后台刷新。
- [ ] 顶部状态胶囊严格反映多机在线计数逻辑（`未连接` / `已连接` / `已连接 (onlineCnt/total)`）。

---

## 5. 本步自检与门禁要求

1. **逐行对照**：逐项对照 `navbar.html:1-61`、`app.js:178-195, 388-415` 与 `home_navbar.py` / `home_license_popover.py` / `home_main_window.py`。
2. **语法与卫生门禁**：
   ```powershell
   python -m py_compile upper_computer/src/ui/home/home_navbar.py upper_computer/src/ui/home/home_license_popover.py upper_computer/src/ui/home/home_main_window.py
   python ai_execution_plan/verify_deep_closure.py
   ```
   确认全部 `<= 300` 行且输出 `[CLOSURE OK]`，禁止单元测试。
3. **更新追踪**：更新 `STATE_TRACKER.json` 中 `step_id="04"` 为 `done` 与 `verified_closure=true`。
