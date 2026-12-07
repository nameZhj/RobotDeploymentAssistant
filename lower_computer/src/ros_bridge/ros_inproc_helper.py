# @file: src/ros_bridge/ros_inproc_helper.py
# @brief: Millisecond-fast in-process rospy publisher, nav_web :8095 bridge, and service proxy replacing slow CLI subprocesses.
# @exports: inproc_available, reset_inproc_publishers, post_nav_web_api, publish_twist_inproc, publish_pose_stamped_inproc, publish_pose_with_cov_inproc, call_service_inproc

from __future__ import annotations

import json
import math
import threading
import time
from typing import Any, Dict, Optional, Tuple
from urllib import request as urlrequest

try:
    import rospy
    import rosservice
    from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped, Twist
except ImportError:  # pragma: no cover - unavailable on non-ROS hosts
    rospy = None  # type: ignore[assignment]
    rosservice = None  # type: ignore[assignment]
    PoseStamped = None  # type: ignore[assignment]
    PoseWithCovarianceStamped = None  # type: ignore[assignment]
    Twist = None  # type: ignore[assignment]

_LOCK = threading.Lock()
_PUBLISHERS: Dict[Tuple[str, str], Any] = {}


def inproc_available() -> bool:
    """Return True when native ROS 1 rospy/rosservice libraries are importable."""
    return rospy is not None and rosservice is not None and Twist is not None


def _ensure_rospy_node() -> Optional[str]:
    if not inproc_available():
        return "rospy 未安装"
    with _LOCK:
        if rospy.core.is_initialized():
            return None
        try:
            rospy.init_node("vsis_lower_bridge", anonymous=True, disable_signals=True)
            return None
        except Exception as ex:
            return f"rospy.init_node 失败: {ex}"


def reset_inproc_publishers() -> None:
    """Clear and unregister cached rospy publishers when navigation stack stops or restarts."""
    with _LOCK:
        pubs = list(_PUBLISHERS.values())
        _PUBLISHERS.clear()
    for pub in pubs:
        try:
            pub.unregister()
        except Exception:
            pass


def post_nav_web_api(
    path: str, payload: Optional[Dict[str, Any]] = None, timeout_s: float = 1.5, base_url: str = "http://127.0.0.1:8095",
) -> Tuple[bool, Dict[str, Any], str]:
    """POST JSON to official onboard nav_web_server (:8095), bypassing proxies for loopback safety."""
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    body = json.dumps(payload or {}).encode("utf-8")
    req = urlrequest.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
        with opener.open(req, timeout=max(0.3, float(timeout_s))) as resp:
            raw = resp.read().decode("utf-8", errors="ignore").strip()
            parsed = json.loads(raw) if raw else {}
            body_ok = (not isinstance(parsed, dict)) or (parsed.get("ok") is not False and parsed.get("success") is not False)
            msg = "" if body_ok else str(parsed.get("message") or parsed.get("error") or "nav_web rejected")
            return (200 <= int(resp.status) < 300 and body_ok), (parsed if isinstance(parsed, dict) else {}), msg
    except Exception as ex:
        return False, {}, str(ex)


def _get_publisher(topic: str, msg_cls: Any, type_tag: str, wait_connect_s: float = 1.5) -> Any:
    key = (topic, type_tag)
    created = False
    with _LOCK:
        pub = _PUBLISHERS.get(key)
        if pub is None:
            pub = rospy.Publisher(topic, msg_cls, queue_size=1)
            _PUBLISHERS[key] = pub
            created = True
    if wait_connect_s > 0.0 and pub.get_num_connections() == 0:
        deadline = time.monotonic() + float(wait_connect_s)
        while pub.get_num_connections() == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
    if created and wait_connect_s > 0.0 and pub.get_num_connections() > 0:
        # Allow all subscribers (e.g. both /web_nav_server and /fake_global_planner_multigoals) to complete TCPROS handshake.
        time.sleep(0.35)
    return pub


def publish_twist_inproc(topic: str, vx: float, vy: float, vyaw: float) -> Tuple[bool, str]:
    """Publish a geometry_msgs/Twist message directly in-process (<2ms on cached publisher)."""
    err = _ensure_rospy_node()
    if err:
        return False, err
    try:
        pub = _get_publisher(topic, Twist, "Twist", wait_connect_s=0.05)
        msg = Twist()
        msg.linear.x, msg.linear.y, msg.angular.z = float(vx), float(vy), float(vyaw)
        pub.publish(msg)
        return True, ""
    except Exception as ex:
        return False, f"rospy publish cmd_vel 失败: {ex}"


def publish_pose_stamped_inproc(topic: str, x: float, y: float, yaw: float, frame_id: str = "map") -> Tuple[bool, str]:
    """Publish geometry_msgs/PoseStamped in-process after ensuring subscriber handshake."""
    if PoseStamped is None:
        return False, "PoseStamped 不可用"
    err = _ensure_rospy_node()
    if err:
        return False, err
    try:
        pub = _get_publisher(topic, PoseStamped, "PoseStamped", wait_connect_s=1.5)
        if pub.get_num_connections() == 0:
            return False, "NO_SUBSCRIBER"
        msg = PoseStamped()
        msg.header.stamp = rospy.Time.now()
        msg.header.frame_id = frame_id
        msg.pose.position.x, msg.pose.position.y, msg.pose.position.z = float(x), float(y), 0.0
        msg.pose.orientation.z = math.sin(float(yaw) * 0.5)
        msg.pose.orientation.w = math.cos(float(yaw) * 0.5)
        pub.publish(msg)
        time.sleep(0.05)
        return True, ""
    except Exception as ex:
        return False, f"rospy publish goal 失败: {ex}"


def publish_pose_with_cov_inproc(
    topic: str, x: float, y: float, yaw: float, frame_id: str = "map", xy_var: float = 0.25, yaw_var: float = 0.25,
) -> Tuple[bool, str]:
    """Publish geometry_msgs/PoseWithCovarianceStamped in-process after ensuring subscriber handshake."""
    if PoseWithCovarianceStamped is None:
        return False, "PoseWithCovarianceStamped 不可用"
    err = _ensure_rospy_node()
    if err:
        return False, err
    try:
        pub = _get_publisher(topic, PoseWithCovarianceStamped, "PoseWithCovarianceStamped", wait_connect_s=1.5)
        if pub.get_num_connections() == 0:
            return False, "NO_SUBSCRIBER"
        msg = PoseWithCovarianceStamped()
        msg.header.stamp = rospy.Time.now()
        msg.header.frame_id = frame_id
        msg.pose.pose.position.x, msg.pose.pose.position.y, msg.pose.pose.position.z = float(x), float(y), 0.0
        msg.pose.pose.orientation.z = math.sin(float(yaw) * 0.5)
        msg.pose.pose.orientation.w = math.cos(float(yaw) * 0.5)
        cov = [0.0] * 36
        cov[0] = cov[7] = float(xy_var)
        cov[14], cov[21], cov[28], cov[35] = 0.05, 0.01, 0.01, float(yaw_var)
        msg.pose.covariance = cov
        pub.publish(msg)
        time.sleep(0.05)
        return True, ""
    except Exception as ex:
        return False, f"rospy publish initialpose 失败: {ex}"


def call_service_inproc(service_name: str, timeout_s: float = 0.4) -> Tuple[bool, str, str]:
    """Call an empty/trigger ROS service in-process with strict bounded timeout."""
    err = _ensure_rospy_node()
    if err:
        return False, "", err
    try:
        if not rosservice.get_service_type(service_name):
            return False, "", f"Service [{service_name}] is not available"
    except Exception as ex:
        return False, "", f"rosservice lookup 失败: {ex}"

    budget = max(0.05, float(timeout_s))
    result: Dict[str, Any] = {"ok": False, "stdout": "", "reason": f"rosservice call 超时 ({budget:.2f}s)"}
    done_ev = threading.Event()

    def _invoke() -> None:
        try:
            rospy.wait_for_service(service_name, timeout=min(0.25, budget))
            srv_cls = rosservice.get_service_class_by_name(service_name)
            resp = rospy.ServiceProxy(service_name, srv_cls)()
            if hasattr(resp, "success") and not bool(resp.success):
                msg = str(getattr(resp, "message", "") or "service returned success=False")
                result.update(ok=False, stdout=str(getattr(resp, "message", "")), reason=msg)
            else:
                result.update(ok=True, stdout=str(getattr(resp, "message", "") or "ok"), reason="")
        except Exception as ex:
            result.update(ok=False, stdout="", reason=str(ex))
        finally:
            done_ev.set()

    threading.Thread(target=_invoke, daemon=True, name="RosSrvCall").start()
    done_ev.wait(timeout=budget)
    return bool(result["ok"]), str(result["stdout"]), str(result["reason"])
