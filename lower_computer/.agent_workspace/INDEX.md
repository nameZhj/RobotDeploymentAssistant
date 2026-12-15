# lower_computer Module Index (Auto-Generated for Hydrogen High)

Format: `path | brief | exported_symbols`

src/__init__.py | Lower computer package root for ROS 1.17.4 navigation bridge, LRMP command executor, task chain engine, and HTTP server. | __version__
src/api/__init__.py | Exports for lower computer standard HTTP REST router and threaded server. | LowerComputerContext, dispatch_http_request, dispatch_wifi_route, LowerComputerHttpServer
src/api/cas_map_routes.py | CAS map inventory, probe, chunked upload, Peer seeding, atomic switch, and relocalization HTTP endpoints. | dispatch_cas_map_route
src/api/health_builder.py | Builds /api/v1/health payload with immutable robot_uuid, operational_state, and watchdog telemetry. | resolve_robot_uuid, resolve_operational_state, build_health_payload
src/api/http_server.py | Standard HTTP/1.1 multi-threaded REST server hosting lower computer routes. | LowerComputerHttpServer
src/api/nav_routes.py | Navigation control, posture-guarded navctl/goal dispatch, initialpose, cancel, diagnostics, and TEB params routes. | dispatch_nav_route
src/api/routes.py | Standard HTTP REST route dispatcher for lower computer ROS navigation, task chain, motion, safety, and system ops. | LowerComputerContext, dispatch_http_request
src/api/slam_routes.py | Dynamic ROS discovery, live SLAM telemetry, binary Float32 cloud, relocalization, and PCD map routes. | dispatch_slam_route, ensure_live_tap_async
src/api/sync_routes.py | HTTP routes for LAN 4-timestamp clock sync and two-phase scheduled multi-robot action execution. | dispatch_sync_route
src/api/system_routes.py | Sub-router handling /api/v1/system/*, /api/v1/license/*, /api/v1/dance/*, and /api/v1/lora_wifi/* routes. | dispatch_system_route
src/api/task_chain_routes.py | Extracted HTTP REST routes for task chain upload, prep, launch, start, pause, resume, barrier, stop, and fast status polling. | dispatch_task_chain_route
src/api/wifi_routes.py | Sub-router exposing dual-channel onboard Wi-Fi status, scan, connect, and IPv4 endpoints over HTTP :8090. | dispatch_wifi_route
src/commands/__init__.py | Exports for lower computer LRMP V1.0-R3 control arbiter, motion executor, UDP protocol/bridge, system ops, host bridge, and LoRa Wi-Fi agent. | ControlAuthority, ArbiterDecision, ControlArbiter, CommandExecutionResult, MotionCommandExecutor, G1UdpMotionBridge, UdpSendResult, build_motion_udp_packet, G1RobotStateTracker, HostBridgeClient, SystemOpsService, LoraWifiAgent, LoraSerialWifiDaemon, discover_lora_serial_port
src/commands/autostart_helper.py | Inspects and writes container-internal autostart hooks without touching third-party robot deploy scripts. | CUSTOM_STARTUP_PATH, START_IN_CONTAINER_PATH, inspect_container_autostart, write_container_autostart
src/commands/control_arbiter.py | Enforces LRMP V1.0-R3 FREE/MANUAL/CHOREO authority mutual exclusion and timeout safety. | ControlAuthority, ArbiterDecision, ControlArbiter
src/commands/g1_udp_motion_bridge.py | Thread-safe onboard UDP bridge to G1 receiver with non-blocking event dispatch, state/nav sync, and fault-aware waits. | UdpSendResult, G1UdpMotionBridge, build_motion_udp_packet
src/commands/g1_udp_protocol.py | Wire packet builder, 8-type G1 UDP reply parser, and thread-safe G1 robot state/fault/nav tracker. | FaultRecord, ParsedUdpReply, G1RobotStateTracker, TRANSIENT_COMM_FAULTS, build_motion_udp_packet, parse_udp_reply_line
src/commands/host_bridge_client.py | Loopback HTTP client allowing containerized lower_computer to delegate host nmcli/docker operations. | HostBridgeClient
src/commands/lora_serial_daemon.py | Onboard LoRa serial listener receiving TARGET|WIFI_* provisioning frames and replying with WIFI_ACK JSON. | discover_lora_serial_port, LoraSerialWifiDaemon
src/commands/lora_wifi_agent.py | Dual-mode onboard Wi-Fi manager (HTTP :8090 & LoRa serial) with strict wired-interface read-only locks. | LoraWifiAgent
src/commands/motion_action_helpers.py | Pure velocity normalization and reserved dance/action dispatch helpers for MotionCommandExecutor. | parse_velocity_args, settle_exit_nav_active, prepare_dance_posture, fire_prepared_dance_slot, dispatch_reserved_slot
src/commands/motion_command_executor.py | Dispatches G1 LRMP/ROS/UDP commands, enforces transition convergence, and executes sequential chain actions. | CommandExecutionResult, MotionCommandExecutor
src/commands/posture_guard.py | Live-synced posture convergence, STANDING->PASSIVE->STAND recovery, GAIT guard, and dance completion wait. | wait_posture_settled, recover_stand_from_standing, recover_posture_from_wrong_mode, ensure_gait_for_nav, wait_dance_settled
src/commands/scheduled_action.py | Two-phase PREPARE/COMMIT scheduled dance coordinator with non-blocking exec_at_ms trigger and deadline guard. | ScheduledActionCoordinator
src/commands/system_ops_service.py | Onboard system service for machine ID, license deployment, dance package hot-update, processes, and logs. | SystemOpsService
src/commands/teleop_order_guard.py | Monotonic session sequence guard preventing stale delayed teleop HTTP requests from overriding STOP. | extract_teleop_meta, TeleopOrderGuard
src/commands/teleop_watchdog.py | Independent onboard cmd_vel dead-man watchdog stopping robot motion cleanly if teleop stream drops. | TeleopDeadmanWatchdog
src/commands/wifi_nmcli_ops.py | Resilient nmcli shell command builders and Wi-Fi device discovery for onboard Wi-Fi control. | build_connect_script, build_configure_ipv4_script, discover_wifi_ifname, check_and_rollback_conflict
src/commands/wifi_nmcli_parser.py | Pure nmcli/ip parsers, saved-profile extractors, and wired-protection validators for onboard Wi-Fi management. | WIRED_DEFAULT_SUBNET, is_forbidden_iface_name, parse_device_state, parse_wired_interfaces, parse_saved_wifi_profiles, parse_scan_networks, validate_wifi_static_ipv4
src/config/__init__.py | Exports for lower computer ROS environment constants and onboard configuration readers. | ROS_COMPONENTS, ROS_LAUNCH_COMMANDS, NAVCTL_BIN, NAVCTL_ACTIONS, ROS_TOPICS, ROS_SERVICES, RosEnvConfig, RobotConfigReader
src/config/agent_logger.py | Rotating structured diagnostic logger for lower-computer HTTP/UDP/ROS/navctl lifecycle. | get_agent_logger, configure_agent_logger, set_agent_log_listener, log_agent_event
src/config/git_http_pusher.py | Pure-Python stdlib Git Smart HTTP (upload-pack/receive-pack) file pusher for lower-computer Gogs/Gitea uploads. | push_file_via_git_http
src/config/github_log_client.py | Stdlib Gitea/GitHub REST Contents uploader for lower-computer fallback log reporting. | GithubLogConfig, load_github_log_config, save_github_log_config, GithubLogUploader
src/config/log_digest_reporter.py | Deduplicated key-event digest buffer and 8h/incident standalone GitHub fallback uploader for lower computer. | LowerLogDigestReporter
src/config/robot_config_reader.py | Reads authentic onboard robot_id, lora_recv_group.yaml dance_map, license, and hardware machine ID. | RobotConfigReader
src/config/ros_env_config.py | Authoritative ROS 1.17.4, navctl, topic/service, and G1 deploy path definitions from 下位机ros信息. | ROS_COMPONENTS, ROS_LAUNCH_COMMANDS, NAVCTL_BIN, NAVCTL_ACTIONS, ROS_TOPICS, ROS_SERVICES, RosEnvConfig
src/config/shell_utils.py | Process-group-safe shell runner preventing orphaned ROS/CLI child processes on timeout. | run_shell_command
src/ros_bridge/__init__.py | Exports for real ROS 1.17.4 navctl runner, runtime discovery, in-process rospy helpers, live SLAM tap, relocalizer, topic bridge, and diagnostics. | NavctlRunner, NavctlResult, RosRuntimeDiscovery, RosDiscoveredEndpoints, inproc_available, publish_twist_inproc, call_service_inproc, RosLiveSlamTap, RosRelocalizer, RosTopicServiceBridge, RosTelemetrySnapshot, RosNavDiagnostics
src/ros_bridge/cas_bundle_codec.py | Deterministic canonical tar/Zstd-3/Gzip-3 archive codec and safe map_id validator (Python 3.8). | sanitize_map_id, supported_compressions, compress_tar, decompress_tar, norm_hash, sha256_file, build_canonical_tar
src/ros_bridge/cas_map_engine.py | Content-addressable Zstd-3/Gzip-3 deterministic map bundler, silent probe, and atomic chunk staging. | sanitize_map_id, CasMapEngine
src/ros_bridge/map_registry.py | Onboard multi-map active-map metadata, map.pcd self-healing, activation/switching, and physical deletion. | sanitize_map_stem, ensure_unique_map_stem, file_sha256, link_or_copy_pcd, resolve_loc_data_dir, unlink_shared_primary_pcds, snapshot_primary_pcds, is_primary_pcd_fresh, wait_fresh_pcd_stable, get_active_map_meta, record_active_map_meta, ensure_loc_map_present, activate_onboard_map, delete_onboard_map, enrich_maps_payload, hydrate_active_map_ctx
src/ros_bridge/mapping_session_manager.py | High-level teleop SLAM mapping lifecycle manager handling posture prep, navctl start/finish/stop, and PCD discovery. | MappingSessionManager
src/ros_bridge/navctl_runner.py | Serialized /opt/vsis_nav/navctl executor with mode tracking, busy guard, and clean stop helper. | NavctlResult, NavctlRunner
src/ros_bridge/pcd_file_ops.py | Low-level PCD file hashing, atomic hardlink/copy, localization data dir resolution, and flush checks. | sanitize_map_stem, generate_map_ts_uuid, ensure_unique_map_stem, file_sha256, link_or_copy_pcd, resolve_loc_data_dir, detach_hardlink_in_place, unlink_shared_primary_pcds, snapshot_primary_pcds, is_primary_pcd_fresh, wait_fresh_pcd_stable
src/ros_bridge/pcd_preview_sampler.py | Pure Python 3.8 strided PCD preview sampler producing compact ~2MB XYZ binary PCDs without downloading >2GB files. | BinaryHttpPayload, read_pcd_point_count, sample_pcd_preview
src/ros_bridge/relocalize_helper.py | Auto-first ROS relocalization engine (ROS service -> prior /initialpose -> navctl restart) with manual initialpose support. | RosRelocalizer
src/ros_bridge/ros_inproc_helper.py | Millisecond-fast in-process rospy publisher, nav_web :8095 bridge, and service proxy replacing slow CLI subprocesses. | inproc_available, reset_inproc_publishers, post_nav_web_api, publish_twist_inproc, publish_pose_stamped_inproc, publish_pose_with_cov_inproc, call_service_inproc
src/ros_bridge/ros_live_slam_tap.py | ROS-rate-driven live odometry/path/scan/PointCloud2 tap with SSE backpressure and compact Float32 binary cache. | RosLiveSlamTap
src/ros_bridge/ros_nav_diagnostics.py | Deep ROS 1.17.4 graph, topic rate, TF map->base_link, global path, and TEB parameter inspector. | RosNavDiagnostics, compose_pose_with_static_tf
src/ros_bridge/ros_runtime_discovery.py | Dynamically discovers ROS 1.17.4 topics, message types, navctl/docker shell command, and real PCD map paths. | RosDiscoveredEndpoints, RosRuntimeDiscovery
src/ros_bridge/ros_slam_tap_worker.py | Onboard rospy subscriber worker script supporting mapping-mode voxel accumulation and delayed-topic auto-subscription. | ROSPY_WORKER_CODE
src/ros_bridge/ros_topic_service_bridge.py | Authentic ROS 1.17.4 topic/TF/service bridge without synthetic or demo telemetry. | RosTelemetrySnapshot, RosTopicServiceBridge
src/task_chain/__init__.py | Exports for lower computer sequential task chain executor, safety coordinator, and real HTTP webhook callback dispatcher. | CallbackReceipt, WebhookDispatcher, SafetyCoordinator, TaskChainState, TaskChainExecutor
src/task_chain/chain_barrier_gate.py | Pre-barrier hardware/nav readiness helper and monotonic clock-scheduled barrier release wait for multi-robot sync. | prepare_node_hardware, wait_barrier_and_release
src/task_chain/chain_nav_recovery.py | In-place rotation deadzone detection, closed-loop UDP yaw alignment, and stall recovery for chain navigation. | is_rotation_deadzone_stall, align_heading_to_goal_udp, handle_nav_stall_recovery, try_recover_nav_fault
src/task_chain/chain_nav_runner.py | TaskChainState model and pause-aware sequential navigation waypoint runner extracted from TaskChainExecutor. | TaskChainState, wait_while_paused, navigate_to_pose, execute_nav_node
src/task_chain/chain_nav_yaw_align.py | Shared pose extraction and closed-loop UDP yaw alignment helpers for mid-route deadzones and terminal heading. | wrap_angle, extract_pose_tuple, align_heading_to_yaw_udp, try_align_terminal_yaw
src/task_chain/safety_coordinator.py | Coordinates UDP fault/ESTOP circuit breakers, LOC_LOST auto-relocalization, SSE pushes, and Webhook alerts. | SafetyCoordinator
src/task_chain/task_chain_executor.py | Arrival-driven sequential task chain executor with one-click launch, auto-localization, pause/resume, and return-to-origin. | TaskChainState, TaskChainExecutor
src/task_chain/task_chain_state.py | Thread-safe lower-computer task chain runtime state with monotonic state_seq and node completion tracking. | TaskChainState
src/task_chain/webhook_dispatcher.py | Sends authentic HTTP POST JSON callbacks to upper computer without synthetic or fake success. | CallbackReceipt, WebhookDispatcher
