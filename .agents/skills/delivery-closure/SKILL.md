---
name: delivery-closure
description: >-
  Mandatory end-to-end engineering, self-audit, and verification workflow for
  RobotDeploymentAssistant. Activate on every code edit, bug fix, feature
  addition, or refactor across upper_computer or lower_computer before reporting
  completion to the user.
---

# Delivery Closure Workflow

Follow the core red lines in `AGENTS.md` and testing rules in `ai_execution_plan/TESTING_STRATEGY.md` (read only when writing tests or debugging gate failures).

## Step 1: Requirement & Boundary Breakdown
1. Break every explicit and implicit user requirement (error rollback, reconnect sync, cancel cleanup, UI copy) into a numbered acceptance checklist.
2. Push multi-step orchestration, posture protection, and arbitration cleanup into `lower_computer`; keep `upper_computer` thin and reuse existing shared modules (`Select-String` on `ai_execution_plan/GLOBAL_SYMBOL_INDEX.md`).

## Step 2: Non-Automated Edge-Case Audit
Checks not already enforced by L1/L2/L3 automated gates:
- **Concurrency & POSIX Processes**: Guard shared worker state and piped `stdout` frames with `threading.Lock`; spawn POSIX subprocesses with `start_new_session=True` and terminate via `os.killpg`.
- **Qt Focus & Input Isolation**: Non-text buttons use `Qt.FocusPolicy.NoFocus`; text inputs use `ClickFocus` and `clearFocus()` before control start; global keyboard filters ignore `Ctrl/Alt/Meta`, modal dialogs, inactive windows, and focused inputs.
- **Viewport & Point Cloud Isolation**: Never fetch or overwrite live clouds when mapping is inactive (respect user's `.pcd` toggle); accumulate mapping clouds incrementally without tail truncation.
- **Onboard Path Accuracy**: Verify real onboard paths and ROS published topics instead of guessing.

## Step 3: Verification Gate & Honest Closure
1. For confirmed logic/contract/UI-layout bugs or new endpoints, add a minimal (`<= 25` lines) deterministic regression test under `ai_execution_plan/tests/` following `TESTING_STRATEGY.md` (skip new tests for pure copy/comment tweaks).
2. Run `python ai_execution_plan/run_quality_gate.py` during iteration (use `-k <expr> --only-l3` for rapid reruns; stop after **2 failed fix rounds** to re-diagnose root cause) and `python ai_execution_plan/run_quality_gate.py --full` before delivery.
3. Report only directly observed files, symbols, and gate outputs; explicitly state any unverified live-robot hardware step.
