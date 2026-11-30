# 验证与禁止单元测试规范

> 何时阅读：变更代码后执行验证或确认交付准出条件前必读。
> 前置文档：[01 仓库结构](01_REPO_MAP_AND_ENTRYPOINTS.md)、[03 Python 编码规范](03_PYTHON_CODING_RULES.md)。
> 要点速览：1) **永久禁止**编写、保留或运行任何单元测试（`pytest` / `unittest` / `tests/` / `test_*.py`）；2) 改后仅通过 `verify_deep_closure.py`、`py_compile` 语法检查与逐行自审验收；3) 实机联动默认只用只读 `GET` 接口或由用户确认后实测。

---

## 1. 永久禁止单元测试铁律（不可违背）

- **MUST NOT** 在本仓库（`upper_computer/`、`lower_computer/`、`ai_execution_plan/` 或任何子目录）编写、提交、保留任何单元测试代码，禁止创建 `tests/` 目录或 `test_*.py` / `*_test.py` 文件。
- **MUST NOT** 运行 `pytest`、`unittest` 或任何基于 mock / 离屏替身的单元测试脚本（**永远不要进行单元测试**）。
- 如发现历史残留 `tests/` 或 `test_*.py`，**MUST** 立即清理移除。

---

## 2. 改后允许且必需的检查手段

| 检查项 | 执行命令 / 方法 | 说明 |
|---|---|---|
| **300 行与契约头 + 索引同步** | `python ai_execution_plan/verify_deep_closure.py` | 修改任意 `src/` / `utils/` 后必须输出 `[CLOSURE OK]` |
| **Python 语法校验** | `python -m py_compile <修改文件>` 或 `python -m compileall -q upper_computer/src lower_computer/src` | 确认无语法错误及兼容下位机 Python 3.8 |
| **逐行代码自审** | 对照 `AGENTS.md` §4 与 `03`–`06` 规范自查 | 排查锁、进程组清理、焦点策略、坐标换算与边界分支 |
| **实机只读诊断（按需）** | 只读 `GET /api/v1/health`、`/api/v1/navigation/discovery`、`/api/v1/slam/*`、`/api/v1/system/logs` | 严禁未经授权发送运动/舞蹈指令或修改机器人内置目录 |

---

## 3. 汇报纪律

- 未执行真实实机动作验证的硬件链路，**MUST** 在回复中如实说明并提示用户实机测试步骤；仅陈述本轮实际观察到的代码、静态检查输出与只读接口结果。

## 自检清单

- [ ] 仓库中不存在任何 `tests/` 目录或 `test_*.py` 文件，本轮未运行 `pytest` / `unittest`
- [ ] 已运行 `verify_deep_closure.py` 并输出 `[CLOSURE OK]`
- [ ] 修改过的 `.py` 文件均通过 `py_compile` 语法验证与逐行自审
