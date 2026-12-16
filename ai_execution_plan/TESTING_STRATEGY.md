# RobotDeploymentAssistant 测试规范与门禁速查

> 仅在编写/修改测试或排查门禁失败时按小节读取；硬性安全与架构规则见 `AGENTS.md`。

## 1. 三层自动化门禁（`run_quality_gate.py`）
- **L1 静态卫生与防投毒**（`verify_deep_closure.py`）：
  - `upper_computer/src/` 与 `lower_computer/src/` 强制 `<= 300` 行及 `@file/@brief/@exports` 头，所有 `@exports` 符号经 AST 存在性校验；`upper_computer/backend/` 同步纳入索引。全部校验通过后才统一写回各 `.agent_workspace/INDEX.md` 与 `GLOBAL_SYMBOL_INDEX.md`。
  - `lower_computer/` 全量执行 Python 3.8 AST 校验 + 运行时 PEP 585/604 检测（覆盖无 `future` 注解及带 `future` 时的 `Assign`/`AnnAssign` 类型别名、`isinstance`/`issubclass`、`cast`、`TypeVar`、`NewType`）。
  - 全仓运行 `ruff check --select F821,F822,F823,F601,F602,E9`，改动文件加严执行 `F,E9`；找不到 `ruff`（含 `python -m ruff`）时直接快速失败。
  - AST 校验 `ai_execution_plan/tests/*.py` 单文件 `<= 200` 行且不含禁用假 Mock，并扫描禁用词。
- **L2 隔离导入与精确反向调用方审计**：
  - 仅扫描白名单目录（`src/`、`utils/`、`backend/` 及顶层 `*.py`），在隔离的 `upper_computer` / `lower_computer` 子进程中 `import` 核心入口、本次改动模块及精确匹配（含相对导入）的未改调用方。
- **L3 高 ROI 自动化测试**（`ai_execution_plan/tests/`，按前缀自动发现）：
  - `test_contract_*.py`：本机 `127.0.0.1:0` 真实上下位机 HTTP/JSON 契约测试（拆分为 `http_core` / `wifi` 等子域）。
  - `test_core_*.py`：核心协议、解析器与安全不变量测试（LoRa/COBS/CRC、`mapping/cancel` 与 `mapping/save` 退导航清锁、`.pcd` 防穿越、遥控 STOP 乱序屏障、Py3.8 与 AST 反 Mock 门禁回归）。
  - `test_ui_*.py`：`QT_QPA_PLATFORM=offscreen` 离屏窗口实例化与防挤压高度断言。

## 2. 测试红线与省 Token 约束
1. **禁假 Mock 自证**：L1 AST 拦截 `unittest.mock`、`Mock`、`MagicMock`、`patch`、`mocker.*`、`assert_called*`；仅允许在最外层 OS/硬件边界注入轻量 Fake。
2. **禁削弱/删除既有断言**：修 Bug 时严禁通过放宽或删掉已有测试断言来凑绿；若确属需求变更导致预期变化，须先向用户说明确认后再改断言。
3. **文件与输出限长**：单测试文件 `<= 200` 行（超限按前缀拆分新文件）；`pytest` 强制 `-q --tb=line --maxfail=3 --no-header`，L1/L2/L3 失败输出统一**头尾保留 40 行（前 12 + 后 28 行）**；缺少 `pytest` 或 `ruff` 一律快速失败。
4. **2 轮修复熔断**：同一失败用例连续修改最多 2 轮仍失败时，停止盲改并重新定位根因或向用户说明。
5. **绝不触网与污染日志**：禁止访问非 `127.0.0.1` 地址；下位机测试上下文必须写入临时 `github_log_config.json`（`enabled: false`）并停止日志上报线程。

## 3. 常用命令
```powershell
# 增量自动门禁（改单个测试仅跑该文件；改 backend/network 同步触发 contract+core）
python ai_execution_plan/run_quality_gate.py

# 2 轮排障快速单测复跑（跳过 L1/L2，亚秒级反馈）
python ai_execution_plan/run_quality_gate.py --scope core -k py38 --only-l3

# 按域定向跑测（按前缀自动发现全部拆分文件）
python ai_execution_plan/run_quality_gate.py --scope contract
python ai_execution_plan/run_quality_gate.py --scope core
python ai_execution_plan/run_quality_gate.py --scope ui

# 交付前全量门禁（L1 + L2 + 全部 L3）
python ai_execution_plan/run_quality_gate.py --full
```
