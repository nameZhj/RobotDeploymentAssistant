# @file: src/ui/mapping/pcd_map_library_dock.py
# @brief: Clean zero-overlap PCD Map Library dock supporting local upload, background robot push/pull, stage loading, rename, calibration, and delete.
# @exports: PcdMapLibraryDock

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFileDialog, QGridLayout, QLabel, QListWidget, QListWidgetItem, QWidget

from src.core.event_bus import StudioEvent
from src.core.paths import get_paths
from src.domain.map_entities import PcdMapEntity
from src.persistence.pcd_parser import PcdPointCloud
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.tokens import C_CARD, C_TEXT_2, FONT_MONO, LINE
from src.ui.design_system.u_buttons import UButton
from src.ui.design_system.u_dialog import show_confirm_dialog, show_item_select_dialog, show_text_input_dialog
from src.ui.design_system.u_inputs import USearchInput
from src.ui.design_system.u_panels import UPanel
from src.ui.mapping.pcd_map_delete_ops import delete_remote_and_local_map
from src.ui.mapping.pcd_remote_sync import download_remote_pcd, find_linked_local_map, import_pcd_entity, list_remote_pcds, load_pcd_with_grid, sync_robot_active_map
from src.ui.modals.coord_transform_modal import CoordTransformModal


class PcdMapLibraryDock(UPanel):
    """Left 300px PCD map asset manager with 3x2 controls, instant stage switch, and metadata viewer."""

    cloudLoaded = Signal(object, object)  # (PcdMapEntity, Optional[PcdPointCloud])

    def __init__(self, state: StudioStateService, parent: QWidget | None = None) -> None:
        super().__init__(
            title="场地地图", header_widgets=[], parent=parent,
            help_text="支持上传本地地图、从机器人获取地图、双击/加载切换上下位机地图，以及标定舞台坐标系。",
        )
        self.state = state
        self.active_robot_ip: str = ""
        self._load_gen: int = 0
        self.setFixedWidth(306)
        self.body_layout.setSpacing(8)

        self.search = USearchInput("搜索地图...", self.body_widget)
        self.search.textChanged.connect(lambda _t: self.refresh())
        self.body_layout.addWidget(self.search)

        self.list_w = QListWidget(self.body_widget)
        self.list_w.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.list_w.setToolTip("双击列表中的地图可同时切换上位机舞台和机器人当前使用的地图")
        self.list_w.currentRowChanged.connect(self._on_selection_changed)
        self.list_w.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.body_layout.addWidget(self.list_w, 1)

        grid = QGridLayout()
        grid.setSpacing(6)
        specs = (
            ("up_b", "上传本地地图", "primary", "upload", self.upload_pcd_dialog, 0, 0, 1),
            ("pull_b", "获取机载地图", "default", "download", self.sync_remote_pcd_dialog, 0, 1, 1),
            ("load_b", "加载到舞台", "default", "map", self.load_selected_to_stage, 1, 0, 1),
            ("cal_b", "舞台对齐", "default", "target", lambda: CoordTransformModal(self.state, self).exec(), 1, 1, 1),
            ("ren_b", "重命名", "default", "edit", self.rename_selected, 2, 0, 1),
            ("del_b", "删除地图", "danger", "trash", self.delete_selected, 2, 1, 1),
        )
        for attr, txt, var, icon, slot, r, c, span in specs:
            btn = UButton(txt, variant=var, size="sm", icon_name=icon, parent=self.body_widget)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus); btn.clicked.connect(slot)
            setattr(self, attr, btn)
            grid.addWidget(btn, r, c, 1, span)
        self.body_layout.addLayout(grid)

        self.meta_lbl = QLabel("未选择地图", self.body_widget)
        self.meta_lbl.setWordWrap(True)
        self.meta_lbl.setStyleSheet(
            f"background: {C_CARD}; border: 1px solid {LINE}; border-radius: 6px; "
            f"padding: 8px; color: {C_TEXT_2}; font-family: {FONT_MONO}; font-size: 11px;"
        )
        self.body_layout.addWidget(self.meta_lbl)

        state.bus.subscribe(StudioEvent.MAP_LIST_UPDATED, lambda _p: self.refresh())
        self._scan_existing_dir()
        self.refresh()

    def _scan_existing_dir(self) -> None:
        existing_paths = {Path(m.file_path).resolve() for m in self.state.map_repo.list_maps() if m.file_path}
        ignored_paths = {Path(p).resolve() for p in self.state.map_repo.list_deleted_map_paths() if p}
        for pcd_file in sorted(get_paths().maps_dir.glob("*.pcd")):
            rp = pcd_file.resolve()
            if rp not in existing_paths and rp not in ignored_paths:
                from src.persistence.pcd_parser import parse_pcd_header
                hdr = parse_pcd_header(pcd_file)
                ent = PcdMapEntity(
                    name=pcd_file.stem,
                    file_path=str(pcd_file),
                    file_size=pcd_file.stat().st_size,
                    point_count=hdr.points,
                )
                self.state.map_repo.upsert_map(ent)

    def refresh(self, select_id: Optional[int] = None) -> None:
        cur_item = self.list_w.currentItem()
        prev_id = int(cur_item.data(256)) if (cur_item is not None and cur_item.data(256) is not None) else None
        target_id = select_id if select_id is not None else (prev_id if prev_id is not None else self.state.scene.active_map_id)
        kw = self.search.text().strip().lower()
        self.list_w.clear()
        for m in self.state.map_repo.list_maps():
            if kw and kw not in m.name.lower() and kw not in m.file_path.lower():
                continue
            active_tag = " [已加载]" if self.state.scene.active_map_id == m.id else ""
            sz_mb = m.file_size / (1024 * 1024)
            it = QListWidgetItem(f"{m.name}{active_tag} · {m.point_count:,}点 ({sz_mb:.1f}MB)")
            it.setData(256, m.id)
            self.list_w.addItem(it)
            if target_id is not None and m.id == target_id:
                self.list_w.setCurrentItem(it)
            elif self.list_w.currentItem() is None and self.state.scene.active_map_id == m.id:
                self.list_w.setCurrentItem(it)

    def _selected_entity(self) -> Optional[PcdMapEntity]:
        cur = self.list_w.currentItem()
        if not cur:
            return None
        return self.state.map_repo.get_map(int(cur.data(256)))

    def _on_selection_changed(self, _row: int) -> None:
        m = self._selected_entity()
        if not m:
            self.meta_lbl.setText("未选择地图")
            return
        self.meta_lbl.setText(
            f"名称: {m.name}\n点数: {m.point_count:,} | 大小: {m.file_size / (1024*1024):.2f} MB\n"
            f"地图原点: ({m.origin_x:.2f}m, {m.origin_y:.2f}m)"
        )

    def upload_pcd_dialog(self) -> Optional[TaskHandle]:
        path, _ = QFileDialog.getOpenFileName(self, "上传本地地图", "", "地图文件 (*.pcd)")
        if not path:
            return None
        src = Path(path)
        return run_in_background(
            lambda: import_pcd_entity(self.state, src), on_done=self._on_remote_imported,
            on_error=lambda _err: self.state.notify("导入地图失败，请检查文件格式", "warn"),
            busy_widgets=[self.up_b], busy_text=f"正在导入地图「{src.stem}」...",
            notifier=self.state.notify, button_labels={self.up_b: "导入中..."},
        )

    def sync_remote_pcd_dialog(self) -> Optional[TaskHandle]:
        """Discover onboard .pcd maps over Wi-Fi HTTP and download compact preview."""
        robot_ip = self.active_robot_ip.strip() or next((tr.robot_ip.strip() for tr in self.state.tracks if tr.robot_ip), "")
        if not robot_ip:
            self.state.notify("请先添加并选择机器人", "warn"); return None
        return run_in_background(
            lambda: list_remote_pcds(self.state.http_rpc, robot_ip),
            on_done=lambda payload: self._on_remote_listed(robot_ip, payload),
            on_error=lambda _err: self.state.notify("获取机载地图列表失败，请检查网络连接", "warn"),
            busy_widgets=[self.pull_b], busy_text="正在获取机器人地图列表...",
            notifier=self.state.notify, button_labels={self.pull_b: "获取中..."},
        )

    def _on_remote_listed(self, robot_ip: str, payload: Tuple[Any, List[Dict[str, Any]]]) -> None:
        res, maps = payload
        if not maps:
            self.state.notify("未在机器人端发现可用地图，请检查连接或先建图", "warn"); return
        choices = [f"{m['name']} ({round(m['size_bytes'] / (1024 * 1024), 2)}MB){' [当前使用]' if m.get('is_active') else ''}" for m in maps]
        if len(choices) == 1:
            idx = 0
        else:
            picked, ok = show_item_select_dialog(self, "选择机载地图", "请选择要获取的机器人地图：", choices, current_index=0)
            if not ok or picked not in choices:
                return
            idx = choices.index(picked)
        remote_p, remote_name = str(maps[idx]["path"]), str(maps[idx].get("name") or "")
        act_sha = str((((res.data or {}).get("active_map") or {}).get("sha256") or "") if maps[idx].get("is_active") else "")
        run_in_background(
            lambda: self._download_and_import(robot_ip, remote_p, remote_name, act_sha), on_done=self._on_remote_imported,
            on_error=lambda _err: self.state.notify("获取机载地图失败，请检查网络连接", "warn"),
            busy_widgets=[self.pull_b], busy_text=f"正在获取地图「{maps[idx]['name']}」并同步本地...",
            notifier=self.state.notify, button_labels={self.pull_b: "获取中..."},
        )

    def _download_and_import(self, robot_ip: str, remote_p: str, remote_name: str = "", remote_sha: str = "") -> Tuple[PcdMapEntity, PcdPointCloud, bool]:
        linked = find_linked_local_map(self.state, remote_p, remote_name=remote_name, robot_ip=robot_ip)
        dest_path = Path(linked.file_path) if (linked is not None and linked.file_path) else None
        dl, dst = download_remote_pcd(self.state.http_rpc, robot_ip, remote_p, dest_path=dest_path)
        if not dl.ok:
            raise RuntimeError("获取机载地图失败")
        meta = dict(dl.data or {}); meta.setdefault("remote_path", remote_p); meta["robot_ip"] = robot_ip
        if remote_name:
            meta.setdefault("map_name", remote_name)
        if remote_sha:
            meta.setdefault("onboard_sha256", remote_sha)
        saved, cloud = import_pcd_entity(self.state, dst, remote_meta=meta, existing_entity=linked)
        return saved, cloud, (linked is not None)

    def _on_remote_imported(self, imported: Tuple[Any, ...]) -> None:
        saved, cloud = imported[0], imported[1]
        overwritten = bool(len(imported) >= 3 and imported[2])
        msg = f"已获取机载地图并覆盖本地「{saved.name}」（以下位机为准）" if overwritten else ""
        self._activate_map(saved, cloud, notify_msg=msg); self.refresh()

    def import_pcd_file(self, src: Path, activate: bool = True) -> PcdMapEntity:
        saved, cloud = import_pcd_entity(self.state, src)
        if activate:
            self._activate_map(saved, cloud)
        self.refresh(); return saved

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        if item is not None:
            self.list_w.setCurrentItem(item)
            self.load_selected_to_stage()

    def load_selected_to_stage(self) -> Optional[TaskHandle]:
        if getattr(self.state.slam_client.state, "active", False):
            self.state.notify("遥控建图进行中，请先保存或取消建图后再切换地图", "warn"); return None
        m = self._selected_entity()
        if not m:
            self.state.notify("请先在列表中选择一张地图", "warn"); return None
        if not m.file_path or not Path(m.file_path).exists():
            self.state.notify(f"地图文件不存在: {m.name}", "warn"); return None
        self._load_gen += 1
        gen = self._load_gen
        robot_ip = self.active_robot_ip.strip() or next((tr.robot_ip.strip() for tr in self.state.tracks if tr.robot_ip), "")
        has_grid = bool(m.grid_png_path and Path(m.grid_png_path).exists() and str(m.grid_png_path).endswith("_grid_v3.png"))
        if has_grid:
            msg = f"已加载地图「{m.name}」到 2D/3D 舞台" + ("，正在同步切换机器人..." if robot_ip else "")
            self._activate_map(m, None, notify_msg=msg, notify_tone="ok")
            return self._sync_robot_map_async(m, robot_ip, gen)
        return run_in_background(
            lambda: load_pcd_with_grid(self.state, m.id, m),
            on_done=lambda pair: self._on_local_grid_ready(pair[0], pair[1], robot_ip, gen),
            on_error=lambda err: self.state.notify(f"加载地图失败: {err.splitlines()[0]}", "warn"),
            busy_widgets=[self.load_b], busy_text=f"正在加载地图「{m.name}」...",
            notifier=self.state.notify, button_labels={self.load_b: "加载中..."},
        )

    def _on_local_grid_ready(self, cur: PcdMapEntity, cloud: PcdPointCloud, robot_ip: str, gen: int) -> None:
        if gen != self._load_gen:
            return
        msg = f"已加载地图「{cur.name}」到 2D/3D 舞台" + ("，正在同步切换机器人..." if robot_ip else "")
        self._activate_map(cur, cloud, notify_msg=msg, notify_tone="ok")
        self._sync_robot_map_async(cur, robot_ip, gen)

    def _sync_robot_map_async(self, cur: PcdMapEntity, robot_ip: str, gen: int) -> Optional[TaskHandle]:
        if not robot_ip: return None
        def _done(res: Tuple[str, str]) -> None:
            if gen != self._load_gen: return
            if res[1] == "ok":
                tids = [t.target_id for t in self.state.tracks if t.robot_ip.strip() == robot_ip]
                if tids: self.state.live_poses.clear_poses_for_targets(tids, mark_needs_reloc=True)
            self.state.notify(res[0], res[1])
        return run_in_background(
            lambda: sync_robot_active_map(self.state, cur, robot_ip=robot_ip, restart_localization=True), on_done=_done,
            on_error=lambda _e: self.state.notify(f"地图「{cur.name}」已加载，同步机器人失败", "warn") if gen == self._load_gen else None, blocking_delay_ms=-1,
        )

    def _activate_map(
        self, m: PcdMapEntity, cloud: Optional[PcdPointCloud], notify_msg: str = "", notify_tone: str = "ok",
    ) -> None:
        self.state.switch_active_map(m.id)
        for ev in (StudioEvent.MAP_LIST_UPDATED, StudioEvent.MAP_LOADED):
            self.state.bus.publish(ev, m.id)
        for ev in (StudioEvent.TRAJECTORY_LIB_UPDATED, StudioEvent.TIMELINE_UPDATED):
            self.state.bus.publish(ev, None)
        self.cloudLoaded.emit(m, cloud)
        self.state.notify(notify_msg or f"已加载地图 {m.name} 到 2D/3D 舞台", notify_tone)

    def rename_selected(self) -> None:
        m = self._selected_entity()
        if not m: return
        new_name, ok = show_text_input_dialog(self, "重命名地图", "请输入新的地图名称：", text=m.name, placeholder="输入地图显示名称", confirm_text="确定", cancel_text="取消")
        clean = new_name.strip()
        if ok and clean:
            if any(x.id != m.id and x.name.strip().lower() == clean.lower() for x in self.state.map_repo.list_maps()):
                self.state.notify(f"地图名称 {clean} 已存在，请使用不重复的名称", "warn"); return
            m.name = clean; self.state.map_repo.upsert_map(m); self.refresh()

    def delete_selected(self) -> Optional[TaskHandle]:
        if getattr(self.state.slam_client.state, "active", False):
            self.state.notify("遥控建图进行中，请先保存或取消建图后再删除地图", "warn"); return None
        m = self._selected_entity()
        if not m or m.id is None: return None
        if self.state.scene.active_map_id == m.id:
            self.state.notify(f"当前导航正在使用的地图「{m.name}」无法删除，请先切换至其他地图", "warn"); return None
        if not show_confirm_dialog(self, "确认删除", "删除地图后无法恢复，是否确认删除。", confirm_text="确认删除", cancel_text="取消", danger=True, tone="danger"):
            return None
        robot_ip = self.active_robot_ip.strip() or next((tr.robot_ip.strip() for tr in self.state.tracks if tr.robot_ip), "")
        return run_in_background(
            lambda: delete_remote_and_local_map(self.state, m, robot_ip=robot_ip),
            on_done=self._on_delete_done, on_error=lambda err: self.state.notify(f"删除地图失败: {err.splitlines()[0]}", "warn"),
            busy_widgets=[self.del_b], busy_text=f"正在删除地图「{m.name}」...", notifier=self.state.notify, button_labels={self.del_b: "删除中..."},
        )

    def _on_delete_done(self, result: Tuple[bool, str, str]) -> None:
        ok, msg, tone = result
        if ok:
            self.state.reload_all()
            for ev in (StudioEvent.MAP_LIST_UPDATED, StudioEvent.MAP_LOADED, StudioEvent.TRAJECTORY_LIB_UPDATED, StudioEvent.TIMELINE_UPDATED):
                self.state.bus.publish(ev, None)
            self.refresh()
        self.state.notify(msg, tone)
