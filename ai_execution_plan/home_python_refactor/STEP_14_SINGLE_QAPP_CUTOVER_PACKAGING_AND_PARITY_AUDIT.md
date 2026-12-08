# Step 14: 单 QApplication 切流、全量等价终审与旧 Web/Flask 下线

> **前序依赖**：Step 01–13 全部完成且 `STATE_TRACKER.json` 前 13 项均为 `done` + `verified_closure=true`。  
> **严格禁止**：未通过全量逐项等价对比前严禁删除 `web/` 与 `app.py`；严禁编写/运行单元测试；未得用户确认前不主动打包、不主动合入 `main`。

---

## 1. 目标与边界

执行总切流与收口：
1. 在删除任何旧代码前，对照 `00_PARITY_AUDIT_MATRIX.md` 的 **16 条隐性不变量**、30 个 `web/` 文件与 84 条接口做全量终审并逐项签字打勾。
2. 改造 `upper_computer/main.py` 与 `upper_computer/src/services/studio_launcher.py`，彻底合并为**主线程单 `QApplication` 架构**（消灭 Flask `127.0.0.1:8088`、`pywebview`、`QtStudioThread` 后台 GUI 线程、端口 8088 查杀进程及 Win32 `MessageBox` 降级框）。
3. 确认用户确认切流后，安全退休 `upper_computer/app.py` 与 `upper_computer/web/`，并同步清理 `requirements.txt`、`build.bat`、`build.ps1`、`ChoreoNexus.spec` 与文档。

---

## 2. 必读旧基线文件与行号对照

| 旧基线文件 | 关注区间 / 符号 | 对照要点 |
|---|---|---|
| `upper_computer/main.py` | 全文（246 行） | 保留 Win32 `AppUserModelID`、`--windowed` 空流兜底、`RotatingFileHandler` 日志初始化、`--studio` 直达 `MainStudioWindow` 参数；移除 `flask`/`werkzeug`/`pywebview`/`ensure_port_available` |
| `upper_computer/src/services/studio_launcher.py` | 全文（197 行） | 在主线程已存在 `QApplication` 时直接复用（不再起 `QtStudioThread`）；同步互连 `HomeMainWindow` 与 `MainStudioWindow` 生命周期，关闭编导窗口不退出首页主程序，再点 `"舞台编导"` 可 `rearm_event_flow()` 并激活置顶 |
| `upper_computer/requirements.txt`, `build.bat`, `build.ps1`, `ChoreoNexus.spec` | `flask`, `flask-cors`, `pywebview`, `webview.platforms.qt`, `web;web` | 移除 Web 容器依赖与 `--add-data web;web`；确保 `PySide6.QtSvgWidgets`、`assets;assets` 被正常打包 |
| `upper_computer/app.py`, `upper_computer/web/` | 全部残留文件 | 终审无任何悬空引用后再行删除，检查项目内零残留导入 `from app import` / `import webview` / `import flask` |

---

## 3. 目标改动与切流步骤

1. **全量等价对比终审（先审计、后删旧）**
   - 核查 Step 01–13 全部模块，在 `STATE_TRACKER.json` 与本文件底部核对表逐项打勾。
   - 全仓搜索验证已无除 `app.py` 自身外对 `flask`、`pywebview`、`127.0.0.1:8088` 或 `web/` 路径的业务依赖（注意核实 `src/viewport3d/dance_motion_player.py` 是否完整支持 `preview/*.npz` 原有全部格式，若有纯 `joint_trajectory` 格式在此补齐兼容）。
2. **改造 `upper_computer/main.py`（控制 `<= 160` 行并补规范头）**
   - 主线程直接创建唯一 `QApplication(sys.argv)` -> 调用 `apply_studio_theme(app_qt)` -> 依据 `--studio` 参数启动 `MainStudioWindow` 或 `HomeMainWindow` -> 主线程执行 `app_qt.exec()`。
   - 退出前统一优雅关闭 `HomeMainWindow` 轮询定时器与 `MainStudioWindow` 回调/SSE。
3. **整理 `upper_computer/src/services/studio_launcher.py` & `upper_computer/src/core/paths.py`**
   - 确保 `HomeMainWindow` 关闭时退出整个应用（或无可见顶层窗时安全退出），而仅关闭 `MainStudioWindow` 时只回收/暂停编导资源，不杀死 `HomeMainWindow`。
   - 检查 `upper_computer/run_test.bat` 若违背禁止单元测试规范，记录清理或按规范处理。
4. **移除旧 Web 壳与打包配置更新**
   - 确认删除 `upper_computer/app.py` 与 `upper_computer/web/` 目录。
   - 更新 `upper_computer/requirements.txt`（移除 `flask`, `flask-cors`, `pywebview`）、`build.bat` / `build.ps1` / `ChoreoNexus.spec`（移除 `--exclude-module webview.platforms.qt` 与 `--add-data web;web`；保留 `configs`, `preview`, `assets`, `backend/models`）。

---

## 4. 终极交付验收清单

- [ ] **零 HTML/CSS/JS/Flask 残留**：`upper_computer/` 下再无运行期界面混合代码，100% 纯 Python（PySide6）。
- [ ] **全量编译与门禁全绿**：
  ```powershell
  python -m compileall -q upper_computer/src upper_computer/backend upper_computer/main.py
  python ai_execution_plan/verify_deep_closure.py
  ```
- [ ] **编码与规范合规**：`upper_computer/src/` 下 100% `.py` 文件 `<= 300` 行且含 `# @file:` / `# @brief:` / `# @exports:`；`build.bat` 无 BOM UTF-8+CRLF、`build.ps1` 带 BOM UTF-8+CRLF。
- [ ] **离屏冒烟验证（非单元测试）**：按实际用户启动入口验证 `QT_QPA_PLATFORM=offscreen` 下可干净导入 `HomeMainWindow` 与 `MainStudioWindow`（不编写、不保留任何 `test_*.py` / `tests/`）。
- [ ] **分支交付**：全部 14 步在 `refactor/pure-python-home-ui` 验证完毕并交由用户实机桌面交互确认后，再由用户决定是否合并回 `main`。

---

## 5. 更新追踪

- 将 `STATE_TRACKER.json` 的 `step_id="14"` 标为 `done` 与 `verified_closure=true`，输出全流程审计总结报告。
