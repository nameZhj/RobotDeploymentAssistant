# @file: src/ui/home/__init__.py
# @brief: Public exports for the pure-Python PySide6 Home, Deployment Wizard, and Ops Center UI.
# @exports: HOME_PALETTE, HOME_RADIUS, build_home_stylesheet, validate_robot_id, copy_text_to_clipboard, resolve_home_asset, BlockingProgressOverlay, ToastManager, HelpBubbleIcon, load_ops_console_expanded, save_ops_console_expanded, ConsoleCopyOverlay, ExpandableConsoleStrip, HomeNavbar, SettingsLicensePopover, HomeMainWindow, FleetStateModel, MOTION_STATE_LABELS, format_motion_state_cn, FleetRobotCard, FleetTargetBanner, FixStreamModal, HomeAddRobotModal, PassiveConfirmModal, PostureControlCard, MotionDpadCard, HomeTeleopBinder, format_dance_label, DanceLibraryCard, LOG_LEVEL_COLORS, CommandLogMonitor, WIZARD_STEPS, DeploymentWizardModal, WizardStep1Connect, WizardStep1ConnectPrecheck, WizardStep2Precheck

from __future__ import annotations

from src.ui.home.command_log_monitor import LOG_LEVEL_COLORS, CommandLogMonitor
from src.ui.home.dance_library_card import DanceLibraryCard, format_dance_label
from src.ui.home.fleet_robot_card import MOTION_STATE_LABELS, FleetRobotCard, format_motion_state_cn
from src.ui.home.fleet_state_model import FleetStateModel
from src.ui.home.fleet_target_banner import FleetTargetBanner
from src.ui.home.home_console_strip import (
    ConsoleCopyOverlay,
    ExpandableConsoleStrip,
    load_ops_console_expanded,
    save_ops_console_expanded,
)
from src.ui.home.home_license_popover import SettingsLicensePopover
from src.ui.home.home_main_window import HomeMainWindow
from src.ui.home.home_modals import FixStreamModal, HomeAddRobotModal, PassiveConfirmModal
from src.ui.home.home_navbar import HomeNavbar
from src.ui.home.home_overlays import BlockingProgressOverlay, HelpBubbleIcon, ToastManager
from src.ui.home.home_teleop_binder import HomeTeleopBinder
from src.ui.home.home_theme import (
    HOME_PALETTE,
    HOME_RADIUS,
    build_home_stylesheet,
    copy_text_to_clipboard,
    resolve_home_asset,
    validate_robot_id,
)
from src.ui.home.posture_motion_cards import MotionDpadCard, PostureControlCard
from src.ui.home.wizard_modal import WIZARD_STEPS, DeploymentWizardModal
from src.ui.home.wizard_step1_connect import WizardStep1Connect
from src.ui.home.wizard_step1_merged import WizardStep1ConnectPrecheck
from src.ui.home.wizard_step2_precheck import WizardStep2Precheck
from src.ui.home.wizard_step3_image import WizardStep3Image
from src.ui.home.wizard_step4_license import WizardStep4License
from src.ui.home.wizard_step5_ready import WizardStep5Ready
from src.ui.home.ops_center_modal import OPS_TAB_ALIASES, OPS_TABS, OpsCenterModal
from src.ui.home.ops_tab_env_license import OpsTabEnvLicense
from src.ui.home.ops_tab_image import OpsTabImage
from src.ui.home.ops_tab_license import OpsTabLicense
from src.ui.home.ops_tab_logs import LOG_SOURCES, OpsTabLogs
from src.ui.home.ops_tab_network import OpsTabNetwork
from src.ui.home.ops_tab_precheck import OpsTabPrecheck
from src.ui.home.ops_tab_robots import OpsTabRobots
from src.ui.home.ops_tab_tutorial import OpsTabTutorial
from src.ui.home.log_parser_diag import (
    build_diag_alert_model,
    build_export_filename,
    parse_log_entries,
    parse_log_timestamp,
    render_logs_html,
    strip_ansi_codes,
)
from src.ui.home.ops_dance_hot_update_card import OpsDanceHotUpdateCard
from src.ui.home.ops_docker_cards import OpsContainerIdCard, OpsDockerImageCard, OpsProcessStatusCard, parse_docker_load_stage
from src.ui.home.ops_docker_container_card import sort_available_images
from src.ui.home.ops_wifi_ap_list import OpsWifiApList, build_ap_tags, format_transport_badge

__all__ = [
    "HOME_PALETTE",
    "HOME_RADIUS",
    "build_home_stylesheet",
    "validate_robot_id",
    "copy_text_to_clipboard",
    "resolve_home_asset",
    "BlockingProgressOverlay",
    "ToastManager",
    "HelpBubbleIcon",
    "load_ops_console_expanded",
    "save_ops_console_expanded",
    "ConsoleCopyOverlay",
    "ExpandableConsoleStrip",
    "HomeNavbar",
    "SettingsLicensePopover",
    "HomeMainWindow",
    "FleetStateModel",
    "MOTION_STATE_LABELS",
    "format_motion_state_cn",
    "FleetRobotCard",
    "FleetTargetBanner",
    "FixStreamModal",
    "HomeAddRobotModal",
    "PassiveConfirmModal",
    "PostureControlCard",
    "MotionDpadCard",
    "HomeTeleopBinder",
    "format_dance_label",
    "DanceLibraryCard",
    "LOG_LEVEL_COLORS",
    "CommandLogMonitor",
    "WIZARD_STEPS",
    "DeploymentWizardModal",
    "WizardStep1Connect",
    "WizardStep1ConnectPrecheck",
    "WizardStep2Precheck",
    "WizardStep3Image",
    "WizardStep4License",
    "WizardStep5Ready",
    "OPS_TABS",
    "OPS_TAB_ALIASES",
    "OpsCenterModal",
    "OpsTabRobots",
    "OpsTabEnvLicense",
    "OpsTabLicense",
    "OpsTabPrecheck",
    "OpsTabNetwork",
    "OpsTabImage",
    "OpsTabLogs",
    "OpsTabTutorial",
    "LOG_SOURCES",
    "strip_ansi_codes",
    "parse_log_timestamp",
    "parse_log_entries",
    "render_logs_html",
    "build_diag_alert_model",
    "build_export_filename",
    "OpsDanceHotUpdateCard",
    "OpsProcessStatusCard",
    "OpsDockerImageCard",
    "OpsContainerIdCard",
    "sort_available_images",
    "parse_docker_load_stage",
    "OpsWifiApList",
    "build_ap_tags",
    "format_transport_badge",
]
