---
name: delivery-closure
description: >-
  Mandatory end-to-end engineering, self-audit, and verification workflow for
  RobotDeploymentAssistant. Activate on every code edit, bug fix, feature
  addition, or refactor across upper_computer or lower_computer before reporting
  completion to the user.
---

# Delivery Closure Workflow

Execute every step in order whenever modifying source code in this repository. Never create, keep, or run unit tests (`pytest`, `unittest`, `tests/`, `test_*.py`).

## Step 1: Requirement Closure Breakdown
1. List every numbered user requirement, UI label change, and implicit edge case as concrete acceptance items.
2. Verify whether the change crosses the upper/lower boundary; push workflow/posture/navctl orchestration into `lower_computer` and keep `upper_computer` thin.

## Step 2: Reuse & Architecture Check
1. Check existing shared modules (`upper_computer/src/network/`, `upper_computer/src/protocol/teleop_control.py`, `lower_computer/src/commands/posture_guard.py`, `lower_computer/src/ros_bridge/mapping_session_manager.py`) before introducing new helpers.
2. Never duplicate keymaps, HTTP endpoints, or UI/Web control mappings across files.
3. Keep every Python file under `upper_computer/src/` and `lower_computer/src/` at `<= 300` lines with valid `# @file:`, `# @brief:`, `# @exports:` headers in the first 10 lines.

## Step 3: Post-Edit Line-by-Line Self-Audit
After completing code edits, re-read the modified logic and check every applicable pitfall:
- **Concurrency & Processes**: Shared worker state (`accum_voxels`, `cloud_seq`) and piped `stdout` frames guarded by `threading.Lock`; POSIX subprocesses spawned with `start_new_session=True` and terminated via process group.
- **State Machine Cleanup**: Both cancel and save mapping paths stop velocity, exit ROS nav (`navctl stop`), and release `ControlArbiter` to `FREE` before secondary actions (e.g., `.pcd` download).
- **Qt Focus & Input Safety**: Non-text buttons use `NoFocus`; text inputs use `ClickFocus`; global event filters ignore `Ctrl/Alt/Meta` shortcuts, modal dialogs, inactive windows, and focused input widgets.
- **Safety Preemption**: Emergency stop increments command generation immediately to cancel queued 5Hz movement ticks; page hide / window blur releases held keys cleanly.
- **Viewport & Point Cloud Isolation**: Live mapping clouds never render or fetch when mapping is inactive (respect user's existing map toggle); live mapping accumulates points incrementally without tail truncation.
- **Security & Path Safety**: Remote `map_name` inputs are sanitized; `.pcd` download endpoints reject non-`.pcd` queries; Python code stays compatible with Python 3.8 on `lower_computer`.

## Step 4: Syntax Check & Automated Gate
1. **No Unit Tests Rule (Mandatory)**: NEVER create, keep, or run any unit tests (`pytest`, `unittest`, `tests/`, `test_*.py`).
2. Run hygiene & index verification:
   ```powershell
   python ai_execution_plan/verify_deep_closure.py
   ```
3. Run Python syntax validation on modified modules (`py_compile` / `compileall`) and review every changed branch line by line:
   ```powershell
   python -m py_compile <modified_files>
   ```
4. If live robot deployment is requested, deploy only via `deploy_lower_computer.ps1`, avoid `DANCE` or unrequested motion commands, and verify strictly via read-only `GET` endpoints (or wait for user-confirmed hardware runs).

## Step 5: Honest Closure Report
Report only file paths, symbols, behaviors, and verification outputs directly observed in this session; explicitly call out any unreachable target (e.g., SSH timeout) or pending user hardware verification.
