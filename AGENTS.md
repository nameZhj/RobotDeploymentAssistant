# RobotDeploymentAssistant 项目必守规则

> 每次会话自动生效。仅保留硬性红线与按需路由指针（单一事实来源，避免常驻上下文冗余）。

## 1. 硬性红线
- **实机安全**：严禁向非 `127.0.0.1` 实机发送 `/api/v1/control/dance`、`DANCE,` 或未授权运控；严禁改动 `/home/ubuntu/vsis_mimic_deploy` 与 `/opt/vsis_nav`；下位机部署仅用 `deploy_lower_computer.ps1`；实机核查默认仅限只读 `GET`。
- **架构与卫生**：瘦上位机 / 厚下位机；单一事实来源（Web/Qt 共用底层配置）；`upper_computer/src/` 与 `lower_computer/src/` 单文件 `<= 300` 行且前 10 行含 `# @file:` / `# @brief:` / `# @exports:`；`lower_computer/` 全量兼容 Python 3.8。
- **需求与表达**：修改前逐条拆解需求及边界条件；界面标题、按钮、提示及汇报均须直白简练，禁堆砌多余括号说明。
- **交付门禁**：每次代码改动交付前必须通过 `python ai_execution_plan/run_quality_gate.py`（跨端或最终交付加 `--full`），输出 `[QUALITY GATE PASS]` 后方可汇报完成。

## 2. 按需精准阅读路由（防过量消耗 Token）
- **查模块路径与符号**：仅用 `Select-String` / `grep` 检索 `ai_execution_plan/GLOBAL_SYMBOL_INDEX.md`（覆盖 `src/` 与 `upper_computer/backend/`），**严禁整文件通读**。
- **工程交付闭环与边界自查**：按需激活 `.agents/skills/delivery-closure/SKILL.md`。
- **测试规范、参数与熔断规则**：仅在写测试或排查门禁失败时按小节读取 `ai_execution_plan/TESTING_STRATEGY.md` 及 `ai_execution_plan/tests/` 下对应的单个测试文件。
- **禁批量通读**：常规开发严禁开工前通读 `ai_execution_plan/` 历史文档、`.docx` 或无关测试文件。
