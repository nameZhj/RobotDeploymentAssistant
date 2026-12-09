# @file: src/ui/modals/pre_dance_check_modal.py
# @brief: Pure Wi-Fi HTTP Pre-performance Audit Checklist with background online ROS health probe and Cluster Task-Chain Uploader.
# @exports: PreDanceCheckModal

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtWidgets import QHBoxLayout, QLabel, QTableWidgetItem, QWidget

from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.network_constants import get_default_http_port
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.robot_http_client import RobotHttpResponse
from src.protocol.timeline_lrmp_compiler import TimelineLrmpCompiler
from src.services.show_readiness_gate import evaluate_show_readiness
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.u_buttons import UBadge, UButton
from src.ui.design_system.u_dialog import UDialog
from src.ui.design_system.u_panels import UTable


class PreDanceCheckModal(UDialog):
    """Validates swarm safety, probes live HTTP/ROS health, and uploads sequential task chains via Wi-Fi HTTP."""

    def __init__(self, state: StudioStateService, parent: QWidget | None = None, mode: str = "check") -> None:
        is_deploy = mode == "deploy"
        title = "下发全队任务链" if is_deploy else "演出前预检"
        super().__init__(
            title,
            width=720,
            height=470,
            confirm_text="关闭",
            cancel_text="",
            parent=parent,
            help_text="检查机器人连接、安全间距与任务链完整性；支持一键检测在线状态并下发。",
        )
        self.state = state
        self._last_health_map: Optional[Dict[str, Any]] = None
        checks = self._run_checks()
        passed_all = all(ok for _, ok, _ in checks)

        top = QHBoxLayout()
        top.addWidget(QLabel("检查结果:", self))
        self.badge = UBadge("通过 · 可下发" if passed_all else "存在异常/缺轨道", tone="ok" if passed_all else "danger", parent=self)
        top.addWidget(self.badge)
        top.addStretch(1)

        self.probe_btn = UButton("检测在线状态", variant="default", size="sm", icon_name="refresh", parent=self)
        self.probe_btn.clicked.connect(self.run_online_health_check)
        top.addWidget(self.probe_btn)

        self.push_btn = UButton("下发全队任务链", variant="primary", size="sm", icon_name="upload", parent=self)
        self.push_btn.clicked.connect(self._push_cluster)
        top.addWidget(self.push_btn)
        self.body_layout.addLayout(top)

        self.table = UTable(["检查项 / 目标设备", "状态", "详情 / 回执"], stretch_col=2, parent=self)
        self._fill_checks(checks)
        self.body_layout.addWidget(self.table, 1)

    def _fill_checks(self, checks) -> None:
        self.table.setRowCount(len(checks))
        for r, (name, ok, detail) in enumerate(checks):
            self.table.setItem(r, 0, QTableWidgetItem(name))
            self.table.setItem(r, 1, QTableWidgetItem("通过" if ok else "异常"))
            self.table.setItem(r, 2, QTableWidgetItem(detail))

    def _target_tracks(self):
        store = get_fleet_selection_store()
        if not store.get_robots():
            return list(self.state.tracks)
        sel = set(store.get_selected_ids())
        return [tr for tr in self.state.tracks if tr.target_id.strip().upper() in sel]

    def _run_checks(self, health_map: Optional[Dict[str, Any]] = None):
        tracks = self._target_tracks()
        if not tracks:
            msg = "请先在顶部「受控机群」勾选至少一台机器人后再检查或下发。" if (get_fleet_selection_store().get_robots() and self.state.tracks) else "当前尚未添加任何真实机器人轨道，请先添加轨道后再检查或下发。"
            return [("机器人轨道检查", False, msg)]
        missing_ip = [tr.target_id for tr in tracks if not (tr.robot_ip or "").strip()]
        tkeys = {tr.target_id.strip().upper() for tr in tracks} | {tr.name.strip().upper() for tr in tracks if tr.name}
        sel_colls = [c for c in self.state.collisions if str(c.track_a).strip().upper() in tkeys and str(c.track_b).strip().upper() in tkeys]
        coll_dicts = [{"start": c.start_time, "end": c.end_time, "robots": f"{c.track_a}<->{c.track_b}"} for c in sel_colls]
        report = TimelineLrmpCompiler.validate_before_launch(tracks, self.state.blocks, collision_intervals=coll_dicts)
        tids = {tr.id for tr in tracks if tr.id is not None}
        active_nodes = [b for b in self.state.blocks if not b.is_ignored and b.track_id in tids]
        action_cnt = sum(1 for b in active_nodes if b.block_type == "action")
        sel_ids = [tr.target_id for tr in tracks]
        gate = evaluate_show_readiness(self.state, selected_ids=sel_ids, health_map=health_map)
        rows = [
            ("设备连接配置", not missing_ip, "所选轨道均已配置连接地址" if not missing_ip else f"缺少设备地址: {', '.join(missing_ip)}"),
            ("集群空间安全距离", len(sel_colls) == 0, f"检测到 {len(sel_colls)} 处碰撞风险区间" if sel_colls else "全时段安全无碰撞"),
            ("任务链节点合法性", report.passed, "; ".join(report.issues) if report.issues else f"共 {len(active_nodes)} 个任务链节点校验通过"),
            ("现场就绪安全门禁", gate["ok"], "全部就绪（无冲突/急停/待重定位拦截）" if gate["ok"] else "; ".join(gate["blockers"])),
        ]
        if action_cnt > 0: rows.append(("动作槽位提示", True, f"含 {action_cnt} 个舞蹈动作节点"))
        if report.warnings: rows.append(("编排提示", True, "; ".join(report.warnings)))
        return rows

    def run_online_health_check(self) -> Optional[TaskHandle]:
        """Probe /api/v1/health (and UDP /probe if unverified) on selected tracks in the background."""
        tracks = self._target_tracks()
        if not tracks:
            self.state.notify("暂无真实机器人轨道可检测", "warn")
            return None

        def _probe_bg() -> Dict[str, RobotHttpResponse]:
            results = self.state.fleet_health()
            pending = [
                tr for tr in tracks
                if (r := results.get(tr.target_id.upper())) and r.ok
                and r.data.get("motion_udp_enabled")
                and not (isinstance(r.data.get("motion_udp"), dict) and r.data["motion_udp"].get("reachable") is True)
            ]
            if pending:
                reg = get_fleet_registry()

                def _probe_one(tr):
                    tid = tr.target_id.upper()
                    ip, port = reg.resolve_endpoint(tid, tr.robot_ip, allow_active_fallback=False)
                    if not ip:
                        return tid, None
                    pr = self.state.http_rpc.probe_motion(ip, target_id=tid, port=port)
                    return tid, (self.state.http_rpc.health(ip, port=port) if pr.ok else None)

                with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
                    for tid, fresh in pool.map(_probe_one, pending):
                        if fresh is not None:
                            results[tid] = fresh
            return results

        return run_in_background(
            _probe_bg,
            on_done=self._on_health_done,
            busy_widgets=[self.probe_btn],
            busy_text="正在检测机器人在线状态...",
            notifier=self.state.notify,
            button_labels={self.probe_btn: "检测中..."},
        )

    def _on_health_done(self, results: Dict[str, RobotHttpResponse]) -> int:
        tracks = self._target_tracks()
        hmap = {tid: resp.data for tid, resp in results.items() if resp and resp.ok and isinstance(resp.data, dict)}
        self._last_health_map = hmap
        rows: List[Tuple[str, bool, str]] = list(self._run_checks(health_map=hmap))
        ok_cnt = 0
        for tr in tracks:
            resp = results.get(tr.target_id.upper()) if tr.robot_ip else None
            if resp and resp.ok:
                if isinstance(resp.data, dict):
                    self.state.live_poses.update_from_health(tr.target_id.upper(), tr.robot_ip, resp.data, publish=False)
                ok_cnt += 1
                ros_ok = bool(resp.data.get("ros_master_reachable", False))
                udp_en = bool(resp.data.get("motion_udp_enabled", False))
                udp_info = resp.data.get("motion_udp") if isinstance(resp.data.get("motion_udp"), dict) else {}
                udp_reach = udp_info.get("reachable")
                motion_txt = "正常" if (not udp_en or udp_reach is True) else "未响应"
                locked = bool(resp.data.get("safety_locked", False) or resp.data.get("estop_locked", False))
                needs_reloc = bool(resp.data.get("needs_relocalization", False))
                faults = [f for f in (resp.data.get("active_faults") or []) if isinstance(f, dict)]
                fault_txt = "有告警" if faults else "无"
                row_ok = ros_ok and (not locked) and (not needs_reloc) and (not udp_en or udp_reach is True)
                rows.append((
                    f"在线检测 {tr.name} [{tr.target_id}]",
                    row_ok,
                    f"在线 | 定位:{'待重定位' if needs_reloc else ('就绪' if ros_ok else '待启动')} | 运控:{motion_txt} | 告警:{fault_txt}",
                ))
            else:
                rows.append((f"在线检测 {tr.name} [{tr.target_id}]", False, "未连接或离线"))
        self._fill_checks(rows)
        all_ok = all(ok for _, ok, _ in rows)
        if all_ok:
            self.badge.setText("通过 · 全队在线")
            self.badge.set_tone("ok")
        elif ok_cnt == len(tracks):
            self.badge.setText("在线异常 · 禁下发")
            self.badge.set_tone("danger")
        else:
            self.badge.setText(f"在线 {ok_cnt}/{len(tracks)}")
            self.badge.set_tone("warn")
        self.state.notify(f"设备在线预检完成: {ok_cnt}/{len(tracks)} 台在线", "ok" if ok_cnt == len(tracks) else "warn")
        return ok_cnt

    def _push_cluster(self) -> Optional[TaskHandle]:
        tracks = self._target_tracks()
        if not tracks:
            self.state.notify("暂无真实机器人轨道，无法下发任务链", "warn")
            return None
        gate = evaluate_show_readiness(self.state, selected_ids=[tr.target_id for tr in tracks], health_map=self._last_health_map)
        if not gate["ok"]:
            self.state.notify(gate["blockers"][0], "danger")
            return None
        return run_in_background(
            lambda: self.state.compile_and_upload_chains_http(prep=False),
            on_done=self._on_push_done,
            busy_widgets=[self.push_btn],
            busy_text=f"正在向 {len(tracks)} 台机器人下发任务链...",
            notifier=self.state.notify,
            button_labels={self.push_btn: "下发中..."},
        )

    def _on_push_done(self, results: List[Dict[str, Any]]) -> None:
        self.table.setRowCount(len(results))
        for r, rec in enumerate(results):
            self.table.setItem(r, 0, QTableWidgetItem(f"机器人 {rec['target_id']}"))
            self.table.setItem(r, 1, QTableWidgetItem("成功" if rec["upload_ok"] else "失败"))
            self.table.setItem(r, 2, QTableWidgetItem("任务链已接收" if rec["upload_ok"] else "发送失败，请检查网络连接"))
        ok_cnt = sum(1 for r in results if r["upload_ok"])
        self.state.notify(f"任务链下发完成：{ok_cnt}/{len(results)} 台成功", "ok" if ok_cnt == len(results) else "warn")
