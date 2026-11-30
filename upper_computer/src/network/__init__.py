# @file: src/network/__init__.py
# @brief: Unified network constants, local LAN inspection, fleet endpoint registry, and HTTP robot discovery exports.
# @exports: DEFAULT_ROBOT_HTTP_PORT, WIRED_DEFAULT_ROBOT_IP, WIRED_MGMT_PREFIX, WIRED_MGMT_SUBNET, WIRED_PC_GATEWAY, WIRED_PC_NETMASK, WIRED_PC_STATIC_IP, WIRED_ROBOT_CANDIDATES, WIRED_SCAN_PRIORITY_IPS, get_default_http_port, is_forbidden_onboard_ifname, is_usable_wifi_lan_ip, is_wired_mgmt_ip, list_local_interfaces, detect_wifi_lan_prefixes, detect_local_wifi_lan_ip, resolve_local_ip_for_peer, inspect_wired_ethernet_status, RobotEndpoint, RobotFleetRegistry, get_fleet_registry, sync_db_path_from_fleet_map, probe_wired_wifi_hint, scan_lan_http_robots, auto_rebind_stale_robots

from src.network.local_lan import (
    detect_local_wifi_lan_ip,
    detect_wifi_lan_prefixes,
    inspect_wired_ethernet_status,
    list_local_interfaces,
    resolve_local_ip_for_peer,
)
from src.network.network_constants import (
    DEFAULT_ROBOT_HTTP_PORT,
    FORBIDDEN_ONBOARD_IFACE_PREFIXES,
    VIRTUAL_IFACE_KEYWORDS,
    WIRED_DEFAULT_ROBOT_IP,
    WIRED_MGMT_PREFIX,
    WIRED_MGMT_SUBNET,
    WIRED_PC_GATEWAY,
    WIRED_PC_NETMASK,
    WIRED_PC_STATIC_IP,
    WIRED_ROBOT_CANDIDATES,
    WIRED_SCAN_PRIORITY_IPS,
    get_default_http_port,
    is_forbidden_onboard_ifname,
    is_usable_wifi_lan_ip,
    is_wired_mgmt_ip,
)
from src.network.robot_discovery import (
    auto_rebind_stale_robots,
    probe_wired_wifi_hint,
    scan_lan_http_robots,
)
from src.network.robot_fleet_registry import (
    RobotEndpoint,
    RobotFleetRegistry,
    get_fleet_registry,
    sync_db_path_from_fleet_map,
)

__all__ = [
    "DEFAULT_ROBOT_HTTP_PORT",
    "FORBIDDEN_ONBOARD_IFACE_PREFIXES",
    "VIRTUAL_IFACE_KEYWORDS",
    "WIRED_DEFAULT_ROBOT_IP",
    "WIRED_MGMT_PREFIX",
    "WIRED_MGMT_SUBNET",
    "WIRED_PC_GATEWAY",
    "WIRED_PC_NETMASK",
    "WIRED_PC_STATIC_IP",
    "WIRED_ROBOT_CANDIDATES",
    "WIRED_SCAN_PRIORITY_IPS",
    "get_default_http_port",
    "is_forbidden_onboard_ifname",
    "is_usable_wifi_lan_ip",
    "is_wired_mgmt_ip",
    "list_local_interfaces",
    "detect_wifi_lan_prefixes",
    "detect_local_wifi_lan_ip",
    "resolve_local_ip_for_peer",
    "inspect_wired_ethernet_status",
    "RobotEndpoint",
    "RobotFleetRegistry",
    "get_fleet_registry",
    "sync_db_path_from_fleet_map",
    "probe_wired_wifi_hint",
    "scan_lan_http_robots",
    "auto_rebind_stale_robots",
]
