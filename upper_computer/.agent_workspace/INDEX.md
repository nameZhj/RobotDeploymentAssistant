# upper_computer Module Index (AST-Verified)

Format: `path | brief | exported_symbols`

src/__init__.py | Root package marker for Stage Stage Choreography & Swarm Control source modules. | -
src/algorithms/__init__.py | Swarm formation, 2-opt assignment, potential-field solver, and timeline collision detection exports. | -
src/algorithms/formation_generators.py | Parametric 2D multi-robot formation generators (line, circle, grid, wedge, staggered, polygon). | Point2D, transform_points, generate_line_formation, generate_circle_formation, generate_grid_formation, generate_wedge_formation, generate_staggered_formation, generate_polygon_formation, generate_formation
src/algorithms/potential_field_solver.py | stage potential-field collision-free swarm trajectory planner with 3-pass safety projection and RDP simplification. | PotentialFieldParams, SwarmSimulationResult, rdp_simplify, compute_segment_times, solve_swarm_potential_field
src/algorithms/scatter_stage.py | Two-ring radial intermediate scatter formation breaking high-crossing deadlocks in swarm transitions. | CROSSING_THRESHOLD, generate_scatter_positions
src/algorithms/spatial_hash_grid.py | O(1) spatial hash grid accelerating neighbor queries in potential-field and collision workers. | SpatialHashGrid
src/algorithms/target_assignment.py | Greedy nearest-neighbor + 2-opt swap solver minimizing total distance and path crossings. | count_path_crossings, assign_targets_2opt
src/algorithms/text_formation.py | Character/text glyph bitmap sampler converting any Chinese or ASCII text into evenly spaced 2D targets. | generate_text_formation
src/algorithms/timeline_collision_worker.py | Multi-robot timeline collision detector sampling every 0.05s and outputting red warning intervals. | CollisionInterval, detect_timeline_collisions
src/core/__init__.py | Core infrastructure exports for paths, settings, logging, event bus, and undo stack. | -
src/core/crash_guard.py | Process-wide native faulthandler & Python/threading uncaught-exception capture for field diagnostics. | install_crash_guard
src/core/diag_logger.py | Rotating structured diagnostic logger for upper-computer mapping, navigation, and HTTP control. | get_diag_log_path, set_diag_log_listener, log_diag_event
src/core/event_bus.py | Thread-safe decoupled pub/sub event bus coordinating domain services and desktop v3 UI panels with cross-thread marshalling. | StudioEvent, StudioEventBus, get_event_bus
src/core/logger.py | Isolated logging configurator directing Studio logs strictly under .agent_workspace/runtime/logs/. | get_studio_logger, configure_studio_logging
src/core/paths.py | Centralized workspace, asset, runtime, and database path resolver preventing root directory pollution. | WorkspacePaths, get_paths
src/core/settings.py | Strongly-typed configuration loader and persistent settings manager backed by configs/app_settings.yaml. | StageDefaults, VirtualInterfaceSettings, StudioSettings, get_settings, save_settings
src/core/undo_stack.py | Bounded multi-level Undo/Redo command stack for trajectory editing, timeline manipulation, and formation updates. | UndoCommand, CallableUndoCommand, StudioUndoStack
src/domain/__init__.py | Domain entity exports covering scenes, tasks, tracks, trajectories, actions, timeline blocks, and PCD maps. | -
src/domain/action_entities.py | Domain entity for dance and humanoid action assets (LRMP 33 official dances and custom CSV/NPZ). | ActionEntity
src/domain/map_entities.py | Domain entity for local/SLAM PCD maps, 2D occupancy grid textures, and rigid calibration transforms. | PcdMapEntity
src/domain/scene_entities.py | Domain entities representing stage stage physical bounds, scenes, and choreography tasks. | StageConfig, SceneEntity, TaskEntity
src/domain/show_dag.py | Multi-robot DAG dependency & sync-wave helpers (UID assignment, Kahn cycle validation, topological alignment). | get_block_uid, get_block_depends_on, get_block_sync_group, ensure_block_uids, validate_show_dag, compute_dag_layout
src/domain/timeline_entities.py | Domain entities for unified timeline lane blocks (trajectory or action) and numbered quick fragments. | TimelineBlockEntity, TimelineFragmentEntity
src/domain/track_entities.py | Domain entities for robot timeline tracks and multi-robot initialization point presets. | TRACK_COLOR_PALETTE, TrackEntity, InitPointItem, InitPointConfig
src/domain/trajectory_entities.py | Domain entities for 2D control points, trajectory groups, and stage-compatible trajectories. | ControlPoint2D, TrajectoryGroupEntity, TrajectoryEntity
src/math/__init__.py | Mathematical kernels for 2D/3D splines, arc-length lookup, S-curve timing, and 50 FPS sampling. | -
src/math/catmull_rom_spline.py | 2D/3D Catmull-Rom spline evaluator and 2000-sample arc-length lookup table with O(log N) inversion. | ArcLengthTable, catmull_rom_point_2d, catmull_rom_derivative_2d, catmull_rom_point_3d, build_arc_length_table_2d, u_from_s, sample_spline_equal_distance_2d
src/math/map_stage_transform.py | Single-source-of-truth bidirectional transform between ROS map frame and user-rotated/translated 2D/3D stage frame. | MapStageTransform, wrap_angle_rad, normalize_angle_deg, build_rotation_calib_matrix, compose_rotation_around_pivot, compose_translation_delta, compute_cloud_xy_center, resolve_pcd_floor_leveling, resolve_active_map_transform
src/math/point_cloud_leveling.py | Automatic RANSAC floor-plane leveling and matching rigid 3D pose transform for tilted LiDAR SLAM clouds. | PlaneLevelingTransform, estimate_floor_leveling, level_point_cloud
src/math/rigid_transform_svd.py | 2D and 3D Kabsch SVD rigid registration solvers (R, t, yaw, RMSE) for coordinate & map calibration. | RigidCalibration2D, solve_kabsch_2d, solve_kabsch_3d, apply_rigid_2d
src/math/s_curve_profile.py | 7-segment jerk-limited S-curve velocity profile and physical minimum duration calculator matching standard stage specs. | SmoothProfile, compute_min_execution_time, build_time_frames, build_smooth_profile
src/math/trajectory_sampler.py | 50 FPS trajectory generator and continuous pose evaluator supporting uniform S-curve, linear, holdDirection, and endTurn. | sample_trajectory_50fps, evaluate_trajectory_pose, TrajectoryMetrics
src/math/vec_math.py | Pure 2D angle normalization/interpolation, segment intersection, and polyline length utilities. | clamp, normalize_angle, interpolate_angle, segments_intersect, compute_polyline_length
src/network/__init__.py | Unified network constants, local LAN inspection, fleet endpoint registry, and HTTP robot discovery exports. | -
src/network/clock_sync_service.py | Application-layer 4-timestamp LAN clock offset estimator using min-RTT filtering for multi-robot sync. | ClockSyncSample, ClockSyncService, get_clock_sync_service
src/network/fleet_identity_guard.py | IPv4 duplicate-IP validator and immutable robot_uuid anti-drift verifier for multi-robot fleets. | validate_unique_fleet_ips, verify_robot_identity
src/network/fleet_selection_store.py | Single-source-of-truth GlobalFleetSelectionStore separating global selectedRobotIds from mappingRobotId and tracking identity conflicts. | GlobalFleetSelectionStore, get_fleet_selection_store
src/network/local_lan.py | Unified PC-side network interface discovery, LAN prefix detection, wired status inspection, and peer route resolver. | list_local_interfaces, detect_wifi_lan_prefixes, detect_local_wifi_lan_ip, resolve_local_ip_for_peer, inspect_wired_ethernet_status
src/network/network_constants.py | Single authoritative source for G1 wired management subnet, LAN filtering, interface guards, and HTTP ports. | WIRED_MGMT_SUBNET, WIRED_MGMT_PREFIX, WIRED_DEFAULT_ROBOT_IP, WIRED_ROBOT_CANDIDATES, WIRED_SCAN_PRIORITY_IPS, WIRED_PC_STATIC_IP, WIRED_PC_NETMASK, WIRED_PC_GATEWAY, DEFAULT_ROBOT_HTTP_PORT, VIRTUAL_IFACE_KEYWORDS, FORBIDDEN_ONBOARD_IFACE_PREFIXES, is_wired_mgmt_ip, is_usable_wifi_lan_ip, is_forbidden_onboard_ifname, get_default_http_port
src/network/robot_discovery.py | Unified LAN HTTP :8090 robot discovery, wired-port Wi-Fi hint probing, and stale IP auto-rebind engine. | probe_wired_wifi_hint, scan_lan_http_robots, auto_rebind_stale_robots
src/network/robot_fleet_registry.py | Unified thread-safe robot fleet/endpoint store bridging http_robot_fleet.json and Stage Studio SQLite. | RobotEndpoint, RobotFleetRegistry, get_fleet_registry, sync_db_path_from_fleet_map
src/persistence/__init__.py | Persistence layer exports for SQLite database engine, repositories, CSV points, and stage JSON codec. | -
src/persistence/action_repo.py | SQLite repository managing real serial-synced actions and user-imported local motion assets. | ActionRepository
src/persistence/csv_point_codec.py | Encoder and decoder for stage trajectoryPointData CSV strings ("t,x,y,yaw\n..."). | CsvPointCodec
src/persistence/db_engine.py | Thread-safe SQLite database connection manager, schema bootstrapper, and transaction context. | StudioDatabase, get_database
src/persistence/map_fragment_repo.py | SQLite CRUD repository for PcdMapEntity local point-cloud maps and 1..99 timeline fragments. | MapFragmentRepository
src/persistence/map_queue_store.py | Per-(task, map, robot_target_id) persistent playback queue save/restore helpers. | save_map_robot_queues, restore_map_robot_queues, delete_queues_for_map
src/persistence/pcd_grid_generator.py | Projects 3D PCD clouds into dense height-filtered 2D occupancy grid QImages and PNGs for StageCanvas2D overlay. | GridMapResult, rasterize_cloud_to_qimage, generate_occupancy_grid_png, is_world_point_blocked
src/persistence/pcd_parser.py | Memory-safe streaming PCD parser supporting ASCII, binary, and binary_compressed LZF point clouds. | PcdHeader, PcdPointCloud, parse_pcd_header, load_pcd, write_ascii_pcd
src/persistence/scene_task_repo.py | SQLite CRUD repository for SceneEntity, TaskEntity, TrackEntity, TimelineBlockEntity, and InitPointConfig. | SceneTaskRepository
src/persistence/schema_ddl.py | SQLite 10-table canonical DDL schema for scenes, tasks, tracks, trajectories, actions, blocks, init points, maps, and fragments. | SCHEMA_VERSION, ALL_TABLES_DDL
src/persistence/seed_builtin_data.py | Bootstraps a clean 0-robot, 0-fake-action studio stage; real actions arrive exclusively via serial sync. | ensure_seeded, seed_demo_swarm_preset
src/persistence/studio_json_codec.py | Compact v2 stage JSON codec with backward-compatible v1 import and fragment unpacking helpers. | StudioJsonCodec, unpack_fragment_items, _merge_action_row
src/persistence/studio_slice_merger.py | Merges compact v2 or legacy v1 stage JSON slices into the currently active Choreography task. | merge_slice_into_current_task
src/persistence/trajectory_repo.py | SQLite CRUD repository for TrajectoryGroupEntity and TrajectoryEntity with track numbering rules. | TrajectoryRepository
src/protocol/__init__.py | LRMP V1.0-R3 protocol, arbitration, timeline compiler, and Wi-Fi HTTP/callback exports. | -
src/protocol/authority_state_machine.py | Enforces LRMP V1.0-R3 FREE/MANUAL/CHOREO mutual exclusion and EMERGENCY preemption per robot. | AuthorityTransitionResult, AuthorityStateMachine
src/protocol/http_callback_listener.py | Upper computer HTTP webhook listener receiving authentic lower computer task-chain and telemetry callbacks. | HttpCallbackListener
src/protocol/http_keepalive_pool.py | Thread-safe HTTP/1.1 Keep-Alive connection pool with TCP_NODELAY eliminating 5Hz TCP handshake latency. | HttpKeepAlivePool, get_http_keepalive_pool, pooled_http_request
src/protocol/http_trajectory_client.py | Dual-mode HTTP client for uploading trajectory/choreography JSON packages to robots with virtual fallback. | HttpTrajectoryClient
src/protocol/lrmp_codec.py | Strict LRMP V1.0-R3 ASCII frame encoder/decoder ("TARGET|COMMAND[,PARAM...]\n") and target expander. | LrmpFrame, LrmpValidationError, LrmpCodec
src/protocol/lrmp_constants.py | Authoritative LRMP V1.0-R3 command set, control authorities, and official 33 dance registry. | ControlAuthority, LRMP_COMMANDS, BROADCAST_ALLOWED, DANCE_ALIAS_TO_NAME, is_valid_lrmp_command
src/protocol/receipt_bus.py | Process-wide thread-safe structured CommandReceipt ring buffer (2000 items) and pub/sub bus. | CommandReceipt, CommandReceiptBus, get_receipt_bus
src/protocol/robot_http_client.py | Standard Wi-Fi HTTP client covering all lower-computer endpoints (actions, task chain, motion, ROS relocalize, system). | RobotHttpResponse, RobotHttpClient
src/protocol/robot_http_system_mixin.py | System, container, license, dance ZIP, and PCD transfer HTTP methods mixed into RobotHttpClient. | RobotHttpResponse, RobotHttpSystemMixin
src/protocol/slam_mapping_client.py | Thin upper-computer teleop SLAM client delegating lifecycle to lower computer and sharing homepage teleop commands. | MappingSessionState, SlamMappingClient
src/protocol/sync_action_scheduler.py | Two-phase PREPARE-barrier and future-timestamp (exec_at_ms) multi-robot dance synchronizer. | SyncActionScheduler, get_sync_action_scheduler
src/protocol/teleop_bridge.py | Shared Homepage-baseline teleop target resolver and HTTP dispatcher bridging Qt Studio to http_lower_bridge. | get_shared_http_bridge, resolve_teleop_targets, dispatch_teleop_command, dispatch_teleop_stop, dispatch_global_estop_all, dispatch_clear_estop_all
src/protocol/teleop_control.py | Shared G1 dual-track 5Hz teleop keymap, velocity-to-command mapper, and stateful keyboard controller reused by homepage & SLAM mapping. | TELEOP_TICK_INTERVAL_MS, TELEOP_ONE_SHOT_KEYS, TELEOP_TRANSLATION_KEYS, TELEOP_ROTATION_KEYS, get_teleop_config_dict, map_velocity_to_g1_command, parse_teleop_command, normalize_qt_key, TeleopSessionSequencer, TeleopKeyController
src/protocol/timeline_lrmp_compiler.py | Compiles multi-track timeline blocks into LRMP V1.0-R3 PREP/PLAY/DANCE/BARRIER/STOP schedules and validates safety. | ScheduledLrmpCommand, CompiledShowPlan, PreDanceCheckReport, TimelineLrmpCompiler
src/protocol/virtual_robot_server.py | Local virtual robot HTTP receiver simulating robot-side choreography upload verification and storage. | HttpUploadReceipt, VirtualRobotServer
src/protocol/virtual_slam_generator.py | Virtual SLAM scan synthesizer generating realistic ASCII PCD files driven by teleop pose integration. | VirtualSlamGenerator
src/services/__init__.py | Public exports for StudioStateService and PlaybackCoordinator. | -
src/services/ai_log_formatter.py | Compact AI-readable Markdown formatters and error fingerprint normalizer for GitHub log uploads. | normalize_error_fingerprint, slugify_code, format_incident_markdown, format_periodic_markdown
src/services/ai_log_reporter.py | Fleet-aware deduplicated log collector, disconnect-silence gate, lower-computer relay, and 8h/incident GitHub uploader. | AiLogReporter, get_ai_log_reporter
src/services/base_image_pipeline.py | Shared base Docker image upload, load, container startup, and lower_computer auto-injection pipeline. | ensure_high_speed_ssh_target, start_sftp_image_upload, run_base_image_pipeline_stream_op
src/services/cas_hmd_dispatcher.py | Pure star Host-Hub CAS map distribution with weak-network adaptive chunk/concurrency & codec negotiation. | CasHmdDispatcher, get_cas_hmd_dispatcher
src/services/common_action_pool.py | Multi-robot common action intersection engine with version/duration compatibility warnings and offline snapshot cache. | CommonActionPoolEngine, get_common_action_pool
src/services/deployment_ready_check.py | Single-target end-to-end deployment readiness evaluator and live HTTP/SSH verifier for Wizard Step 4. | evaluate_deployment_readiness, verify_deployment_ready_op
src/services/fleet_ip_sync.py | Bidirectional fleet-to-studio track & IP sync facade backed by canonical RobotFleetRegistry. | load_http_fleet_ip_map, sync_studio_tracks_from_fleet, sync_db_path_from_fleet_map, sync_fleet_from_studio_track, upsert_missing_fleet_tracks, sync_fleet_track_deletion, delete_studio_tracks_for_robot
src/services/git_http_pusher.py | Pure-Python stdlib Git Smart HTTP (upload-pack/receive-pack) file pusher for Gogs/Gitea servers. | push_file_via_git_http
src/services/github_log_client.py | Stdlib Gitea/GitHub REST Contents uploader for upper-computer automated log reporting. | GithubLogConfig, load_github_log_config, save_github_log_config, GithubLogUploader
src/services/home_conn_ops.py | In-process Python service ops for robot connection, fleet sync, CH341 driver checks, and Qt file pickers. | should_return_http_result, get_status_snapshot_op, get_single_robot_status_op, connect_robot_op, connect_wizard_ssh_op, probe_wizard_ch340_op, disconnect_robot_op, run_startup_check_op, get_fleet_snapshot_op, save_fleet_op, confirm_fleet_identity_op, get_receipts_op, check_win_ch341_op, install_win_ch341_op, pick_local_file_qt, pick_local_folder_qt
src/services/home_deploy_ops.py | Single-target service ops for precheck, repair, SFTP/Docker image management, and process control. | run_precheck_op, run_fix_lora_stream_op, run_fix_docker_stream_op, list_images_op, list_containers_op, cancel_upload_op, get_upload_progress_op, get_container_status_op, run_start_container_stream_op, stop_container_op, restart_container_op, config_autostart_op, ensure_autostart_and_start_op, run_check_robot_env_stream_op, get_robot_process_status_op, start_robot_processes_op, stop_robot_processes_op
src/services/home_license_dance_ops.py | In-process Python service ops for License verification/deployment, dance folder/zip packaging & hot update, and logs. | get_license_status_op, get_machine_id_op, parse_and_verify_license_op, deploy_license_op, package_dance_source, run_dance_update_stream_op, fetch_logs_op
src/services/home_task_stream.py | Thread-safe Qt signal emitter and daemon worker runner replacing Flask SSE task queues. | QtTaskStreamEmitter, run_streaming_task
src/services/home_wifi_ops.py | In-process Python service ops for PC NIC config, LAN scanning, LoRa Wi-Fi tunnel, and onboard Wi-Fi provisioning. | list_interfaces_op, configure_nic_static_op, restore_nic_dhcp_op, auto_connect_op, get_auto_network_status_op, toggle_auto_network_op, scan_network_op, scan_multi_subnet_op, get_wifi_transport_status_op, configure_lora_tunnel_op, probe_robot_wifi_op, scan_robot_wifi_op, connect_robot_wifi_op, configure_wifi_ipv4_op
src/services/host_cas_map_store.py | Upper-computer local content-addressable map repository (Zstd-3/Gzip-3, Range resume hydration, offline I/O). | sanitize_map_id, HostCasMapStore, get_host_cas_map_store
src/services/live_pose_store.py | Single-source-of-truth live robot telemetry store normalizing SSE/HTTP poses and syncing 2D/3D stage views. | LiveRobotRecord, LiveRobotPoseStore
src/services/multi_robot_map_switch.py | Self-healing AB->AC multi-robot map switch coordinator with backfill, atomic switch, and formation relocalization. | build_formation_preset_poses, MultiRobotMapSwitchCoordinator, get_map_switch_coordinator
src/services/multi_robot_show_coordinator.py | Push+poll 6-12+ robot show coordinator driving clock-synced waves, cross-robot handoff barriers, and peer fault aborts. | MultiRobotShowCoordinator
src/services/ops_target_session.py | Unified single-robot target & transport resolver (Wired > Serial > Wireless) with strict ID anti-spoofing. | OPS_MODE_AUTO, OPS_MODE_FLEET, OPS_MODE_CUSTOM, is_http_ready_context, format_target_badge, resolve_ops_target_op
src/services/playback_coordinator.py | 50Hz multi-viewport playback clock driving 2D stage, 3D GL avatars, task chain progress, and stop-to-origin. | PlaybackCoordinator
src/services/robot_ip_discovery_service.py | Single-source-of-truth IP connectivity probe, onboard robot_id discovery, dynamic IP replacement, and feedback formatter. | discover_robot_by_ip_op, apply_discovered_robot_to_list, upsert_discovered_robot_to_registry, format_robot_upsert_feedback
src/services/show_dag_compiler.py | Compiles multi-robot timeline blocks, sync waves, and cross-robot dependencies into barrier-gated lower-computer chains. | BarrierGateSpec, CompiledRobotChain, CompiledMultiRobotShow, compile_multi_robot_show
src/services/show_readiness_gate.py | Pre-show readiness verification and G8 spatial anti-collision gate for selected performing robots. | evaluate_show_readiness
src/services/studio_http_ops.py | Wi-Fi HTTP operations for action sync, fleet health, task-chain upload/prep/start, barrier, stop-to-origin, and commands (all blocking; run via BackgroundTaskRunner). | sync_actions_from_http_op, fleet_health_op, dispatch_command_http_op, dispatch_targets_http_op, compile_and_upload_chains_http_op, start_task_chains_http_op, barrier_task_chains_http_op, stop_all_robots_to_origin_http_op
src/services/studio_launcher.py | Single-QApplication main-thread StudioWindowManager lifecycle, fleet-to-studio sync, and window launcher. | StudioWindowManager, launch_studio_window, notify_studio_fleet_updated, close_studio_window
src/services/studio_show_ops.py | High-level Wi-Fi HTTP show-control ops delegating multi-robot sync waves & DAG dependencies to MultiRobotShowCoordinator. | stop_show_coordinator, launch_show_chains_http_op, pause_show_chains_http_op, resume_show_chains_http_op
src/services/studio_state_ops.py | Transactional CRUD, Undo/Redo, collision validation, serial sync, and settings helpers for StudioStateService. | commit_block_change_op, delete_track_with_undo_op, load_fragment_at_op, apply_settings_update_op, upsert_track_validated_op, validate_init_points_op, clamp_robot_drag_xy_op, sync_actions_from_serial_op
src/services/studio_state_service.py | Central decoupled application state facade coordinating SQLite repos, event bus, undo stack, and Wi-Fi HTTP. | StudioStateService
src/services/task_chain_normalizer.py | Pure task-chain sequence ordering, formatting ("A - B - C"), and lower-computer payload compiler. | ordered_track_chain, sequence_track_chain, format_track_chain_summary, active_chain_node_label, compile_track_chain_payload
src/services/task_chain_pruner.py | Dynamic task-chain invalid action pruning with sequential compaction, receipt logging, and one-click undo snapshot restore. | normalize_block_action_id, prune_invalid_chain_actions, restore_prune_snapshot
src/services/timeline_reorder_ops.py | Atomic batch Undo/Redo transaction helper for non-overlapping timeline chain reordering, insertion, and deletion. | commit_track_layout_change_op
src/services/wizard_auto_connect.py | Smart single-button Wizard SSH auto-connect prioritizing wired Ethernet > CH32 LoRa serial > Wi-Fi. | connect_wizard_auto_op
src/ui/__init__.py | UI package root for desktop v3 Stage Choreography & Swarm Control desktop shell. | -
src/ui/choreography/__init__.py | Exports for Stage Choreography page, viewport, playback scrubber, timeline editor, and right libraries. | -
src/ui/choreography/action_lib_panel.py | Right-Bottom Action Library listing grouped LRMP dances & custom NPZ motion bindings. | ActionLibPanel, format_action_display_name
src/ui/choreography/action_lib_widgets.py | Draggable action row and collapsible homepage-style action group card for ActionLibPanel. | format_action_display_name, has_bound_npz, DraggableActionRow, ActionGroupCard
src/ui/choreography/batch_choreo_drawer.py | Push drawer for batch-appending actions into all active robot task chains. | BatchChoreoDrawer
src/ui/choreography/choreography_page.py | Complete stage Page 1 Choreography layout pairing Left Stage+Timeline and Right 330px Libraries. | ChoreographyPage
src/ui/choreography/editor_opbar.py | Clean single-column task-chain editing toolbar with 4 large ergonomic action buttons (<=160px height). | EditorOpbar
src/ui/choreography/playback_progress_bar.py | Floating playback bar with scrubbed seek track, stop-to-origin button, collision markers, and active chain label. | PlaybackProgressBar
src/ui/choreography/preview_map_panel.py | PreviewMap container pairing stacked 3D/2D viewports, optional live localization overlay, draw bar, and scrubber. | PreviewMapPanel
src/ui/choreography/stage_canvas_2d.py | Interactive 2D metric stage canvas with inline trajectory drawing, robot drag, and PCD map overlay. | StageCanvas2D
src/ui/choreography/stage_draw_overlay.py | Inline stage drawing toolbar (选择/移动, 轨迹绘制, 清空轨迹, 保存轨迹) and coord HUD. | StageDrawToolbar, StageHintFooter
src/ui/choreography/stage_live_nav_painter.py | Renders real-time ROS robot pose, global path, /cad_scan contour, goal marker, and pose-drag arrow on 2D map. | LiveNavOverlayState, paint_live_nav_overlay
src/ui/choreography/stage_painters.py | Modular QPainter render helpers for 2D stage grid, occupancy PNGs, splines, draft drawing, and robots. | G1_ROBOT_WIDTH_M, G1_ROBOT_RADIUS_M, robot_marker_radius_px, world_to_screen, screen_to_world, paint_grid_and_stage, paint_occupancy_map, paint_trajectories, paint_robots_and_collisions, paint_draft_trajectory, paint_empty_stage_hint
src/ui/choreography/stage_traj_painter.py | Enhanced 2D trajectory painter (direction chevrons, S/E markers, Robot·Step pills, highlight glow) and screen hit-testing. | build_trajectory_visual_meta, paint_trajectories_enhanced, hit_test_trajectory
src/ui/choreography/task_editor_widget.py | stage TaskEditor container combining 38px TimelineHeader, 40px EditorOpbar, and scrollable TimelineLaneView. | TaskEditorWidget
src/ui/choreography/timeline_block_painter.py | High-contrast QPainter renderers for task-chain flow bar, robot lanes, chained blocks, and drag-reorder cues. | RULER_H, LANE_H, paint_ruler, paint_track_sidebar, paint_lane_blocks, paint_empty_timeline_hint
src/ui/choreography/timeline_collision_clamp.py | Collision clamps, visual rect layout, hysteresis-free insert index, and non-overlapping chain packing helpers. | CHAIN_BLOCK_GAP_PX, compute_chain_block_width, same_type_siblings, clamp_move_start, clamp_resize_duration, resolve_non_overlapping_slot, compute_track_visual_rects, compute_all_tracks_visual_rects, resolve_cross_track_dep_anchor, compute_insert_index, pack_track_chain, reorder_track_blocks, repack_all_with_dag
src/ui/choreography/timeline_context_menus.py | Streamlined track header and task-chain node right-click context menus (sync group, wait deps, delete). | show_track_context_menu, show_block_context_menu
src/ui/choreography/timeline_dag_ops.py | Undoable timeline DAG operations (sync-wave grouping, cross-robot dependency picker dialog, cycle-safe layout). | apply_dag_layout_safe, list_existing_sync_groups, next_sync_group_name, prune_orphan_sync_groups, set_blocks_sync_group, set_block_sync_peers, clear_blocks_sync_group, set_block_dependencies, open_sync_group_picker_dialog, open_dependency_picker_dialog, resolve_slot_dep_hint
src/ui/choreography/timeline_header.py | 38px stage task-chain top control bar with track/task dialogs, precheck, and HTTP deploy. | TimelineHeader
src/ui/choreography/timeline_lane_view.py | Interactive multi-robot timeline canvas supporting drag-reorder/swap, zero-overlap packing, resize, and Undo/Redo. | TimelineLaneView
src/ui/choreography/track_lib_panel.py | Right-Column Trajectory Library with collapsible category groups, drag-to-timeline, and JSON import. | TrackLibPanel, BLOCK_MIME_TYPE
src/ui/choreography/track_lib_row.py | Trajectory Library row widget with visibility checkbox, drag-drop, edit, and delete controls. | TrajectoryRowWidget
src/ui/common/__init__.py | Shared UI infrastructure: background task runner and 500ms-delayed blocking progress dialog keeping blocking I/O safe. | -
src/ui/common/async_task.py | Qt-friendly background runner executing blocking network/SSH/PCD work on QThreadPool with GUI-thread result delivery. | BackgroundTaskRunner, TaskHandle, get_task_runner, run_in_background, wait_for_all_tasks, reset_task_runner
src/ui/common/busy_progress_dialog.py | Application-modal blocking progress dialog shown automatically when background robot/PCD operations exceed 500ms. | BusyProgressDialog
src/ui/common/teleop_key_filter.py | Application-wide Qt key & focus event filter shared by global teleop, SLAM mapping, and waypoint helpers. | UnifiedTeleopKeyFilter, clear_stray_input_focus
src/ui/common/unified_teleop_controller.py | Unified Qt 5Hz teleop controller & key filter matching homepage parallel non-blocking G1 HTTP command semantics. | UnifiedQtTeleopController, UnifiedTeleopKeyFilter, clear_stray_input_focus
src/ui/design_system/__init__.py | Public exports for desktop v3 design system tokens, icons, QSS, and U* widget primitives. | -
src/ui/design_system/brand_assets.py | Centralized LingCrew brand asset resolver, app icon loader, and aspect-locked SVG renderer. | BRAND_NAME, resolve_brand_asset, load_brand_app_icon, render_brand_svg_pixmap, make_brand_label
src/ui/design_system/svg_icons.py | Bespoke DPI-aware vector SVG icon factory incorporating custom 24x24 choreography/group/map/pulse paths. | SVG_PATHS, render_svg_icon, get_icon_pixmap
src/ui/design_system/tokens.py | Authoritative desktop design tokens for deep ink-green workspace, ash-paper sheet, apricot accents, and typography. | C_CANVAS, C_BASE, C_PANEL, C_CARD, C_CONTROL, C_CONTROL_HOVER, C_TOOL_ACTIVE, C_FLOAT, C_FLOAT_2, C_FLOAT_3, C_FLOAT_EDGE, C_ACCENT, C_ACCENT_DIM, C_ACCENT_BORDER, C_ACCENT_BRIGHT, C_ON_ACCENT, C_DEV_CMD, C_DEV_EDGE, C_SHEET, C_SHEET_FIELD, C_SHEET_HOVER, C_SHEET_SELECT, C_SHEET_TEXT, C_SHEET_TEXT_2, C_SHEET_DIVIDER, C_SHEET_BOUNDARY, C_SHEET_EMPHASIS, C_OK, C_OK_DIM, C_WARN, C_WARN_DIM, C_DANGER, C_DANGER_DIM, ROBOT_COLORS, C_TEXT_1, C_TEXT_2, C_TEXT_3, LINE, LINE_STRONG, FONT_UI, FONT_MONO, R_CARD, R_BTN, R_CTRL, H_BTN, H_BTN_SM, H_BTN_XS, H_HEADER, H_STATUS, H_TL_HEADER, H_TL_RULER, H_TL_TRACK, W_RIGHT_LIB, W_OPBAR, W_TRACK_HEAD
src/ui/design_system/u_buttons.py | Unified UButton, UIconButton, USegmented, UBadge, and UHelpIcon controls guaranteeing zero text truncation. | UButton, UIconButton, USegmented, UBadge, UHelpIcon
src/ui/design_system/u_dialog.py | Floating-surface UDialog, push UDrawer, translucent UFloatBar, and themed Chinese modal helpers. | UDialog, UDrawer, UFloatBar, UMessageDialog, show_confirm_dialog, show_alert_dialog, show_choice_dialog, show_text_input_dialog, show_item_select_dialog
src/ui/design_system/u_inputs.py | Numeric, timecode, dropdown, and search input controls conforming to desktop v3 dark styling. | UInputNumber, UTimeInput, USearchInput, USelect
src/ui/design_system/u_message_dialog.py | Dark-themed frameless Chinese modal message, confirmation, text-input, and item-select dialogs. | UMessageDialog, show_confirm_dialog, show_alert_dialog, show_choice_dialog, show_text_input_dialog, show_item_select_dialog
src/ui/design_system/u_panels.py | Structural containers UPanel (dark or ash-paper), UCollapsibleGroup, UTable, and UEmpty. | UPanel, UCollapsibleGroup, UTable, UEmpty
src/ui/design_system/ugc_v3_qss.py | Complete desktop QSS for deep ink-green workspace, ash-paper sheets, apricot accents, and quiet hairline borders. | build_ugc_v3_stylesheet
src/ui/design_system/window_chrome.py | Native Windows 10/11 DWM dark ink-green title bar theme matching the LingCrew palette with subtle depth. | TITLEBAR_BG, TITLEBAR_TEXT, TITLEBAR_BORDER, hex_to_colorref, apply_native_titlebar_theme, install_native_titlebar_filter
src/ui/formation/__init__.py | Public exports for Swarm Formation Design and Potential-Field Planning page. | -
src/ui/formation/formation_control_dock.py | Right 310px stage controls.html-inspired formation parameter & potential-field solver control dock. | FormationControlDock
src/ui/formation/formation_group_dock.py | Left 250px robot swarm source/target table & quick scatter dock inside FormationPlanningPage. | FormationGroupDock
src/ui/formation/formation_planner_canvas.py | Interactive 2D swarm formation visualizer displaying sources, draggable target slots, and collision-free paths. | FormationPlannerCanvas
src/ui/formation/formation_planning_page.py | Complete stage Page 2 Swarm Formation Design & Multi-Robot Action Planning workspace. | FormationPlanningPage
src/ui/home/__init__.py | Public exports for the pure-Python PySide6 Home, Deployment Wizard, and Ops Center UI. | -
src/ui/home/command_log_monitor.py | 200-line four-color command & receipt terminal monitor with hover copy overlay and clear action. | LOG_LEVEL_COLORS, CommandLogMonitor
src/ui/home/dance_library_card.py | Dance library panel with 200ms selection debounce, multi-robot common intersection, compatibility badges, and stale-response drop. | format_dance_label, DanceLibraryCard
src/ui/home/fleet_robot_card.py | Individual robot card widget displaying selection state, hover remove button, status pills, identity rebind, and E-Stop reset. | MOTION_STATE_LABELS, format_motion_state_cn, FleetRobotCard
src/ui/home/fleet_state_model.py | Pure-Python fleet list, multi-select >=1 invariant, backend rebound sync, and summary formatting model. | FleetStateModel
src/ui/home/fleet_target_banner.py | Top fleet target banner with multi-select anti-race barrier, 4s health polling, Ctrl+1..9/A shortcuts, and Studio sync. | FleetTargetBanner
src/ui/home/github_log_dialog.py | Compact Ops Center dialog for Gitea/Git automated log upload configuration, branch check, and status. | GitHubLogConfigDialog
src/ui/home/home_console_strip.py | Hover-copy overlay wrapper and collapsible Ops console strip with persisted expansion state. | load_ops_console_expanded, save_ops_console_expanded, ConsoleCopyOverlay, ExpandableConsoleStrip
src/ui/home/home_license_popover.py | Settings dropdown popup rendering 4-state License authorization card and Ops Center entry. | SettingsLicensePopover
src/ui/home/home_main_window.py | Pure-Python top-level HomeMainWindow shell hosting HomeNavbar, workspace container, overlays, and 4s status monitor. | HomeMainWindow
src/ui/home/home_modals.py | Pure-Python Qt modals mirroring modals.html: FixStreamModal, HomeAddRobotModal, and PassiveConfirmModal. | FixStreamModal, HomeAddRobotModal, PassiveConfirmModal
src/ui/home/home_navbar.py | Top navigation bar displaying the LingCrew Stage lockup, fleet status pill, and action buttons. | HomeNavbar
src/ui/home/home_overlays.py | Delayed 500ms blocking progress overlay, filtered toast stack, and single-layer '?' help bubble. | BlockingProgressOverlay, ToastManager, HelpBubbleIcon
src/ui/home/home_teleop_binder.py | Home keyboard/mouse 5Hz dual-track teleop binder reusing UnifiedQtTeleopController, UnifiedTeleopKeyFilter, and global E-Stop. | HomeTeleopBinder
src/ui/home/home_theme.py | Unified deep ink-green + apricot Home/Wizard/Ops palette tokens, scoped QSS, robot ID validator, and clipboard helper. | HOME_PALETTE, HOME_RADIUS, build_home_stylesheet, validate_robot_id, copy_text_to_clipboard, resolve_home_asset
src/ui/home/log_parser_diag.py | ANSI stripping, 4-format timestamp parsing, level classification, HTML formatting, and diagnostic alert models. | strip_ansi_codes, parse_log_timestamp, parse_log_entries, render_logs_html, build_diag_alert_model, build_export_filename
src/ui/home/ops_center_modal.py | 6-tab OpsCenterModal shell mirroring #ops-modal with 230px sidebar, tab aliases, and lifecycle dispatch. | OPS_TABS, OPS_TAB_ALIASES, OpsCenterModal
src/ui/home/ops_dance_hot_update_card.py | Ops Center Tab 4 Card 1 supporting directory/ZIP drop or browse and streaming hot dance update. | OpsDanceHotUpdateCard
src/ui/home/ops_docker_cards.py | Process status card, SFTP/docker load card with 5-fail circuit breaker, and load stage parser. | parse_docker_load_stage, OpsProcessStatusCard, OpsDockerImageCard, OpsContainerIdCard
src/ui/home/ops_docker_container_card.py | Ops Center Tab 4 Card 4 managing Robot ID autostart, running containers, and vsis_dancer-first image start. | sort_available_images, OpsContainerIdCard
src/ui/home/ops_ssh_prompt.py | Compact temporary per-target SSH confirmation dialog for Ops Center base Docker image re-flash. | prompt_temp_ssh_credentials
src/ui/home/ops_tab_env_license.py | Merged Ops Center tab placing compact License Management on top and full-stretch Environment Precheck below. | OpsTabEnvLicense
src/ui/home/ops_tab_image.py | Ops Center Tab 4 (Dance & Docker Image Management) assembling 2x2 cards, 4s active-only poll, and console. | OpsTabImage
src/ui/home/ops_tab_license.py | Ops Center Tab 3 (License Management) with Machine ID fetch/copy, manual-deploy preview, and process status. | OpsTabLicense
src/ui/home/ops_tab_logs.py | Ops Center Tab 6 (Real-time Logs & Smart Diagnostics) with 5 sources, 3s active poll, export, and fullscreen. | LOG_SOURCES, OpsTabLogs
src/ui/home/ops_tab_network.py | Ops Center Tab 2 (Network Management) with 3-transport banner, PC NIC/CH341 drawer, 5G AP list, and Wi-Fi IPv4 config. | OpsTabNetwork
src/ui/home/ops_tab_precheck.py | Ops Center Tab 5 (Environment Precheck) with 2-col card grid, conditional SSH CH341 fix, and FixStreamModal. | OpsTabPrecheck
src/ui/home/ops_tab_robots.py | Ops Center Tab 1 (Robot Management) with IP-only auto-ID discovery/replacement form, LAN scan, probe, and 5-col table. | OpsTabRobots
src/ui/home/ops_tab_tutorial.py | Ops Center Tab 7 rendering remote_guide.svg via QSvgWidget and Wi-Fi HTTP :8090 control command table. | OpsTabTutorial
src/ui/home/ops_target_bar.py | Isolated single-robot target selector & probe bar (Wired > Serial > Wireless) decoupled from Home/Studio. | OpsTargetBar
src/ui/home/ops_wifi_ap_list.py | 5G-priority nearby Wi-Fi AP card list, keyword filter, tag renderer, and shared network tab helpers. | build_ap_tags, format_transport_badge, OpsWifiApList
src/ui/home/posture_motion_cards.py | Left-column PostureControlCard (2x2 posture grid) and MotionDpadCard (3x3 D-Pad, Q/E turn, custom command bar). | PostureControlCard, MotionDpadCard
src/ui/home/wizard_modal.py | 4-step DeploymentWizardModal dialog hosting clickable progress bar, already-ready banner, and Step 1..4 stack. | WIZARD_STEPS, DeploymentWizardModal
src/ui/home/wizard_ssh_wifi_card.py | Two-column Step 1 SSH soft Wi-Fi pane with scrollable AP card list and LoRa->Wi-Fi SSH auto-upgrade. | WizardSshWifiCard
src/ui/home/wizard_step1_connect.py | Deployment Wizard Step 1 page with single smart Connect action, NIC setup, and LAN scan auto-fill. | WizardStep1Connect
src/ui/home/wizard_step1_merged.py | Deployment Wizard Step 1 combining SSH connection, local NIC setup, and two-column Wi-Fi provisioning. | WizardStep1ConnectPrecheck
src/ui/home/wizard_step2_precheck.py | Deployment Wizard environment precheck grid with auto-advance to Step 2 and FixStreamModal repair hook. | WizardStep2Precheck
src/ui/home/wizard_step3_image.py | Deployment Wizard Step 3 container self-heal, SFTP upload, 5-stage docker load, and Robot ID autostart. | WizardStep3Image
src/ui/home/wizard_step3_widgets.py | Shared constants and compact UI widget factories for Deployment Wizard Step 2 image & autostart card. | DEFAULT_REMOTE_TAR, ROBOT_ID_CHIPS, LOAD_STAGES, mk_wiz_btn, mk_wiz_lbl, mk_wiz_card, mk_progress_box
src/ui/home/wizard_step4_license.py | Deployment Wizard Step 4 Machine ID fetch, .json License auto-verify & auto-deploy, and 1000ms auto-advance. | WizardStep4License
src/ui/home/wizard_step5_ready.py | Deployment Wizard Step 4 real 5-item readiness verification pane gating Console entry. | WizardStep5Ready
src/ui/mapping/__init__.py | Public exports for PCD Map Library, Teleop SLAM Dock, live SSE worker, and NavigationMapPage. | -
src/ui/mapping/map_fleet_ops_panel.py | Multi-select CAS-HMD map distribution, AB->AC self-healing map switch, and formation relocalization panel. | MapFleetOpsPanel
src/ui/mapping/map_rotation_bar.py | Merged single-row stage map calibration toolbar (toggle + click-leave angle input/stepper + reset/save) & SE(2) preview helper. | MapRotationBar, MapRotationPreviewHelper
src/ui/mapping/nav_live_poller.py | Persistent HTTP/1.1 SSE client with non-blocking cloud fetch, generation-guarded non-blocking stop, and UI frame coalescing. | NavLiveStreamWorker
src/ui/mapping/nav_relocalize_helper.py | Helper utilities for relocalization seed lookup, incremental cloud accumulation, Z colorization, and telemetry formatting. | extract_track_fallback_pose, format_motion_state_cn, format_authority_cn, sanitize_user_notice, format_robot_state_tags, evaluate_nav_alert, format_nav_telemetry_line, colorize_point_cloud_z, MappingCloudAccumulator
src/ui/mapping/navigation_map_page.py | 3-column Teleop SLAM Mapping & Map Calibration workspace with unified toolbar & viewport gesture calibration. | NavigationMapPage
src/ui/mapping/pcd_map_delete_ops.py | Synchronized local/onboard physical PCD map deletion helpers respecting active navigation protection. | delete_remote_map_for_entity, finalize_local_map_delete, delete_remote_and_local_map
src/ui/mapping/pcd_map_library_dock.py | Clean zero-overlap PCD Map Library dock supporting local upload, background robot push/pull, stage loading, rename, calibration, and delete. | PcdMapLibraryDock
src/ui/mapping/pcd_remote_sync.py | Wi-Fi HTTP PCD helpers: discovery, download/push, unique map naming, rotation save, stage sync, and dense 2D grid build. | list_remote_pcds, download_remote_pcd, push_pcd_to_robot, import_pcd_entity, find_linked_local_map, load_pcd_with_grid, sync_robot_active_map, save_map_rotation_calibration, generate_map_ts_uuid, suggest_unique_map_name, resolve_unique_map_name, sync_and_activate_stage_map
src/ui/mapping/receipt_console_widget.py | Bottom-right live CommandReceipt console with 2,000-entry ring buffer, filters, pause, collapse, and export. | ReceiptConsoleWidget
src/ui/mapping/teleop_dock_helper.py | Thin SLAM teleop bridge delegating to UnifiedQtTeleopController, off-GUI cloud frame builder, and PCD persistence. | TeleopQtBridge, MappingKeyEventFilter, AsyncCloudFrameBuilder, persist_slam_pcd_map, record_saved_map_cas_async, bind_fleet_targets_refresh, validate_mapping_start_prereqs, build_mapping_target_entries, sync_mapping_target_combo, pick_sole_online_tid
src/ui/mapping/teleop_mapping_dock.py | Right 296px Teleop SLAM panel sharing homepage 5Hz G1 keyboard/pad teleop, ClickFocus-safe inputs, and cancel/save actions. | TeleopMappingDock
src/ui/modals/__init__.py | Public exports for all active choreography, track, stage, safety, calibration, and map modals. | -
src/ui/modals/add_track_dialog.py | Modal dialog for adding or editing a real robot timeline track with LRMP uniqueness validation. | AddTrackDialog
src/ui/modals/coord_transform_modal.py | 2D SVD Kabsch coordinate calibration dialog aligning stage frame with scanned PCD map frame. | CoordTransformModal
src/ui/modals/custom_map_modal.py | Quick modal to import a local .pcd file with configurable occupancy grid slicing parameters. | CustomMapModal
src/ui/modals/device_overview_modal.py | Interactive fleet device manager modal with real robot add, edit, delete, and LRMP authority reset. | DeviceOverviewModal
src/ui/modals/fragment_save_dialog.py | Full CRUD manager for saving, browsing, inserting onto timeline, and deleting choreography fragments. | FragmentSaveDialog
src/ui/modals/init_point_modal.py | Multi-robot initial pose editor & full preset CRUD loader/saver/deleter (InitPointConfig). | InitPointModal
src/ui/modals/pre_dance_check_modal.py | Pure Wi-Fi HTTP Pre-performance Audit Checklist with background online ROS health probe and Cluster Task-Chain Uploader. | PreDanceCheckModal
src/ui/modals/stage_size_modal.py | Modal dialog editing physical stage width, height, and safety perimeter margin. | StageSizeModal
src/ui/modals/switch_task_modal.py | Task selector modal supporting task creation, switching, and deletion. | SwitchTaskModal
src/ui/modals/task_json_viewer_modal.py | Live JSON inspector and clipboard/file exporter for stage task & trajectory structures. | TaskJsonViewerModal
src/ui/modals/teleop_waypoint_helper.py | Modal teleop-waypoint helper delegating WASD/QE 5Hz teleop & Space E-stop to UnifiedQtTeleopController. | TeleopWaypointPanel
src/ui/modals/trajectory_draw_canvas.py | Interactive 2D waypoint canvas inside TrajectoryEditorModal with per-waypoint heading arrows & handles. | TrajectoryDrawCanvas
src/ui/modals/trajectory_editor_modal.py | Clean ROS-aligned waypoint editor dialog with per-waypoint heading control, 2D map drawing, and HTTP upload. | TrajectoryEditorModal
src/ui/monitoring/__init__.py | Public exports for Live Show Monitor page, background show-control mixin, and live nav ops mixin. | -
src/ui/monitoring/live_nav_ops_mixin.py | Streamlined field navigation ops (auto/manual relocalization, click-to-go toggle, and SSE telemetry sync) for PerformanceMonitorPage. | LiveNavOpsMixin
src/ui/monitoring/performance_monitor_page.py | Streamlined single-bar Live Show Monitor & Field Operations workspace synced strictly to real robot poses. | PerformanceMonitorPage
src/ui/monitoring/show_control_mixin.py | Streamlined 3-button show control (Start/Stop, Pause/Resume, Emergency, Health) mixed into PerformanceMonitorPage. | ShowControlMixin
src/ui/shell/__init__.py | Exports shell navigation titlebar, statusbar, shortcut manager, and main shell window. | -
src/ui/shell/add_robot_dialog.py | Modal dialog accepting only robot IP/port, checking HTTP connectivity & onboard ID with automatic IP replacement. | suggest_next_robot_id, AddRobotDialog
src/ui/shell/app_shell_window.py | Master main window shell with 32px UTitlebar, 4-page QStackedWidget, 28px UStatusBar, and GUI-thread event bus bridge. | StudioAppShell
src/ui/shell/fleet_live_pose_coordinator.py | App-wide multi-robot SSE live pose coordinator streaming real robot positions to all studio maps & modals. | FleetLivePoseCoordinator
src/ui/shell/global_status_monitor.py | Unified silent fleet health/telemetry aggregator feeding real network & robot status into bottom-right UStatusBar. | GlobalStatusMonitor, summarize_fleet_status
src/ui/shell/global_teleop_manager.py | App-wide global teleop coordinator toggled from the top titlebar, active across every workspace page. | GlobalTeleopManager
src/ui/shell/shortcut_manager.py | Global stage shell keyboard shortcut registrar (Space, Ctrl+S, Ctrl+Z/Y, 1..6 page switch). | ShortcutManager
src/ui/shell/studio_fleet_bar.py | Compact 38px outer-shell robot bar synced with Web Console offering simple click-to-toggle selection. | StudioFleetBar
src/ui/shell/studio_fleet_card.py | Compact 36px outer-bar robot card showing ID, IP underneath, & checkbox with click-to-toggle selection. | StudioFleetCard
src/ui/shell/u_statusbar.py | desktop v3 28px bottom status bar displaying version, scene, init points, task status, local LAN IP, and alerts. | UStatusBar
src/ui/shell/u_titlebar.py | 32px top navigation header housing the LingCrew Stage lockup, 4 workspace tabs, and global actions. | PAGE_DEFS, UTitlebar
src/ui/theme/__init__.py | Theme package exporting apply_studio_theme and apply_fusion_dark_theme. | -
src/ui/theme/fusion_dark_theme.py | Compatibility theme entry forwarding to the studio dark theme engine. | apply_fusion_dark_theme
src/ui/theme/studio_dark_theme.py | Applies complete desktop design-system QSS and dark Fusion palette to QApplication. | apply_studio_theme
src/ui/windows/__init__.py | Window facades package exposing MainStudioWindow for main.py launcher. | -
src/ui/windows/main_studio_window.py | Studio entrypoint window composing the desktop shell and assembling all 4 authentic workspace pages. | MainStudioWindow
src/viewport3d/__init__.py | Public exports for G1 29-DOF kinematics, STL/VBO cache, studio shader, live motion & 3D viewport. | -
src/viewport3d/dance_motion_player.py | Loads 21-joint/29-DOF NPZ dances, 36-col G1_dance.csv mocap, and grounded g1.py walking gaits. | DanceMotionClip, DanceMotionPlayer, procedural_gait_angles
src/viewport3d/g1_config_parser.py | URDF math primitives, joint/visual dataclasses, and AST-based g1.py init_state parser (no isaaclab dependency). | UrdfJoint, UrdfVisualLink, rpy_matrix, quat_xyzw_to_mat3, rodrigues_4x4, origin_to_mat, parse_g1_py_cfg
src/viewport3d/g1_kinematics_chain.py | Vectorized 29-DOF URDF Forward Kinematics, joint limits, foot contact geometry, and g1.py init_state grounding. | UrdfJoint, UrdfVisualLink, G1KinematicsChain, get_g1_kinematics
src/viewport3d/g1_studio_shader.py | GLSL 120 3-point + hemisphere studio metallic shader matching official G1 silver-grey & charcoal look. | G1StudioShader
src/viewport3d/live_motion_controller.py | Tracks live ROS robot poses with sliding-window jitter suppression and active NPZ dance sync for StageViewport3D. | LiveMotionController
src/viewport3d/orbit_camera.py | 3D spherical orbit, pan, and preset viewpoint camera controller for the StageViewport3D OpenGL scene. | OrbitCamera
src/viewport3d/robot_render_style.py | Official G1 URDF+rubber_hand materials, ground positioning halo ring, and single-QPainter HiDPI ID badges. | draw_stage_grid, robot_link_material, robot_link_style, draw_ground_positioning_ring, collect_robot_label, draw_robot_id_labels, project_to_screen
src/viewport3d/stage_scene_layers.py | Static environment layers for StageViewport3D: calibrated PCD loading, spline trajectories, live/choreo robot collection, and nav overlay. | load_calibrated_map_cloud, draw_trajectories, draw_trajectory_3d_labels, draw_live_nav_3d, collect_viewport_robots
src/viewport3d/stage_viewport_3d.py | Real-time 3D OpenGL stage viewport rendering G1 robots with VBOs, GLSL shader, ground halo rings & IDs. | StageViewport3D
src/viewport3d/stl_vbo_cache.py | Vectorized binary/ASCII STL loader with crease-angle smooth normals, GPU VBO pool, and fallback G1 colors. | StlMeshData, StlVboCache, StlGpuVboPool, PointCloudVbo, g1_link_material_rgb
backend/__init__.py | VSISLAB 机器人助手 后端模块 | -
backend/dance_updater.py | - | DanceUpdater
backend/deployment_core.py | - | validate_robot_id, build_docker_import_cmd, build_docker_run_cmd, resolve_lower_deploy_bundle, DeploymentCore
backend/drivers/__init__.py | VSISLAB 机器人助手 - 驱动与下位机注入包 (backend.drivers) | -
backend/drivers/ch32_lora_bridge.py | CH32 Ethernet-over-LoRa serial SSH(:22) and HTTP(:8090) bridge | filter_valid_lora_ports, probe_ch340_ports, LoraSocket, compact_paramiko_transport, open_lora_ssh_client, close_lora_ssh_session, abort_inflight_lora_ssh, is_ch32_ssh_active, request_lora_http_json
backend/drivers/ch341_manager.py | VSISLAB 机器人助手 - CH341 驱动管理与下位机注入服务 | CH341Manager
backend/drivers/commands.py | VSISLAB 机器人助手 - 下位机与硬件驱动注入命令及配置常量规范库 | -
backend/drivers/lora_link.py | Reliable CH32 LoRa LRMP byte-stream link driver (9600bps E22/CH340) | FrameType, Frame, SerialTransport, LoraLink, LinkError, OpenError, LinkStats, resolve_serial_port
backend/drivers/templates.py | Templates and source patches for robot drivers and daemon configurations. | -
backend/g1_wifi_parser.py | 适配 docs/g1_wifi_setup(1).py 的 G1 Wi-Fi nmcli 解析、IPv4 网段冲突校验与远端命令构建器 | IPv4Config, WifiRecord, PROBE_SCRIPT, parse_static_ipv4, validate_acquired_wifi_ipv4, split_nmcli_terse, parse_wifi_record, wifi_network_rows, parse_scan_output, parse_device_state, build_scan_cmd, build_connect_cmd, build_ipv4_cmd
backend/g1_wifi_service.py | 无感三通道 G1 无线 Wi-Fi 配置服务（有线宽带 HTTP 192.168.123.x:8090 > LoRa 模拟串口 > 无线局域网 HTTP） | G1WifiService, g1_wifi_service
backend/http_lower_bridge.py | Upper-computer Flask backend adapter routing all non-Wi-Fi-provisioning operations to lower computers over Wi-Fi LAN HTTP. | HttpLowerBridge, http_lower_bridge
backend/license_service.py | - | LicenseService
backend/log_diagnostics.py | - | LogDiagnostics
backend/lora_wifi_tunnel.py | Dedicated LoRa wireless provisioning tunnel implementing docs/g1_wifi_setup(1).py ProxyCommand & LoRa serial Wi-Fi frames. | LORA_SSH_ALGORITHMS, LoraWifiTunnel, lora_wifi_tunnel
backend/models/g1_29dof_rubber_hand/__init__.py | - | -
backend/models/g1_29dof_rubber_hand/g1.py | - | UnitreeArticulationCfg, compute_action_scale, get_robot_cfg
backend/models/g1_29dof_rubber_hand/g1_common.py | - | UnitreeArticulationCfg
backend/models/g1_29dof_rubber_hand/g1_mode_15.py | - | -
backend/models/g1_29dof_rubber_hand/unitree_actuators.py | - | UnitreeActuator, UnitreeActuatorCfg, UnitreeActuatorCfg_M107_15, UnitreeActuatorCfg_M107_24, UnitreeActuatorCfg_Go2HV, UnitreeActuatorCfg_N7520_14p3, UnitreeActuatorCfg_N7520_22p5, UnitreeActuatorCfg_N5010_16, UnitreeActuatorCfg_N5020_16, UnitreeActuatorCfg_W4010_25
backend/network_manager.py | 局域网主机发现、自动回连守护与网段扫描管理 | NetworkManager, network_manager
backend/npz_service.py | - | NPZService
backend/preview_manager.py | - | PreviewManager
backend/serial_dance_parser.py | - | parse_dance_map_yaml, parse_robot_blocks, parse_multi_robot_dance_map, intersect_dance_groups
backend/serial_manager.py | USB LoRa/串口通信管理、舞蹈动作列表异步解析与指令收发队列 | parse_dance_map_yaml, merge_dance_groups, SerialManager, serial_manager
backend/ssh_client.py | SSH 与 SFTP 机器人通信、命令流式执行与大文件进度上传管理 | SSHManager, ssh_manager
backend/ssh_wifi_ops.py | Wizard-only soft Wi-Fi provisioning over active SSH (wired or CH32 LoRa) | ssh_probe_wifi, ssh_scan_wifi, ssh_connect_wifi, ssh_set_wifi_ipv4
