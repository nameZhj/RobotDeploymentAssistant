# @file: src/ros_bridge/ros_slam_tap_worker.py
# @brief: Onboard rospy subscriber worker script supporting mapping-mode voxel accumulation and delayed-topic auto-subscription.
# @exports: ROSPY_WORKER_CODE

from __future__ import annotations

ROSPY_WORKER_CODE = r"""
import base64, json, math, struct, sys, threading, time
import rospy, rostopic
from nav_msgs.msg import Odometry, Path
from geometry_msgs.msg import PoseWithCovarianceStamped, Twist
from sensor_msgs.msg import LaserScan, PointCloud2
from std_msgs.msg import Float32
try:
    import tf as _tf_mod
except Exception:
    _tf_mod = None

cfg = json.loads(sys.argv[1])
mapping_mode = bool(cfg.get("mapping_mode", False))
max_accum_voxels = 120000
voxel_size = [0.08]
state = {
    "pose": None, "pose_source": "", "odom_child_frame": "", "tf_odom_to_base_yaw_deg": None,
    "localization_confidence": None, "localization_delay_ms": None,
    "local_nav_status": None, "global_path": [], "path_seq": 0, "scan_xy": [], "cmd_vel": None, "cmd_vel_nz": False, "cloud_seq": 0, "point_count": 0,
}
ev = threading.Event()
io_lock = threading.Lock()
cloud_lock = threading.Lock()
last_cloud_ts, last_pose_ts, last_cmd_ts = [0.0], [0.0], [0.0]
accum_voxels = {}
subs = {}
sub_topics = {}

ODOM_PREFS = ["/Odometry_loc", "/Odometry", "/aft_mapped_to_init", "/odom"]
AMCL_PREFS = ["/amcl_pose", "/localization_pose"]
CLOUD_PREFS = ["/cloud_registered_1", "/cloud_registered", "/Laser_map_1", "/Laser_map"]
SCAN_PREFS = ["/cad_scan", "/scan"]
PATH_PREFS = ["/global_planner/path", "/path_1", "/path"]
STATUS_PREFS = ["/local_nav_status", "/nav_status"]
CMD_PREFS = ["/teb_polar_node/cmd_vel", "/cmd_vel"]
pub_err_cnt = [0]
init_run_id = [""]


def _emit_state():
    with io_lock:
        sys.stdout.write("S:" + json.dumps(state, separators=(",", ":")) + "\n")
        sys.stdout.flush()

def _quat_yaw(qx, qy, qz, qw):
    return math.atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))

def _compose_tf(p1, q1, p2, q2):
    x1, y1, z1, w1 = q1; x2, y2, z2, w2 = q2; vx, vy, vz = p2
    tx, ty, tz = 2.0 * (y1 * vz - z1 * vy), 2.0 * (z1 * vx - x1 * vz), 2.0 * (x1 * vy - y1 * vx)
    cx, cy, cz = y1 * tz - z1 * ty, z1 * tx - x1 * tz, x1 * ty - y1 * tx
    nq = (w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2, w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2, w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2)
    return (p1[0] + vx + w1 * tx + cx, p1[1] + vy + w1 * ty + cy, p1[2] + vz + w1 * tz + cz), nq

def _set_pose(px, py, pz, qx, qy, qz, qw, src=""):
    yaw = _quat_yaw(qx, qy, qz, qw)
    state["pose"] = {"x": round(px, 4), "y": round(py, 4), "z": round(pz, 4), "yaw": round(yaw, 4), "q": [round(qx, 5), round(qy, 5), round(qz, 5), round(qw, 5)]}
    if src: state["pose_source"] = src
    last_pose_ts[0] = time.monotonic(); ev.set()


def _update_pose_from_msg(msg):
    p, q = msg.pose.pose.position, msg.pose.pose.orientation
    odom_yaw = _quat_yaw(q.x, q.y, q.z, q.w)
    child_f = (getattr(msg, "child_frame_id", "") or "").lstrip("/")
    state["odom_child_frame"] = child_f
    if tf_listener is not None:
        try:
            trans, rot = tf_listener.lookupTransform("map", "base_link", rospy.Time(0))
            _set_pose(trans[0], trans[1], trans[2], rot[0], rot[1], rot[2], rot[3], "tf:map->base_link")
            diff = ((state["pose"]["yaw"] - odom_yaw + math.pi) % (2.0 * math.pi)) - math.pi
            state["tf_odom_to_base_yaw_deg"] = round(math.degrees(diff), 2)
            return
        except Exception:
            pass
        if child_f and child_f != "base_link":
            try:
                t2, r2 = tf_listener.lookupTransform(child_f, "base_link", rospy.Time(0))
                np_, nq_ = _compose_tf((p.x, p.y, p.z), (q.x, q.y, q.z, q.w), t2, r2)
                _set_pose(np_[0], np_[1], np_[2], nq_[0], nq_[1], nq_[2], nq_[3], "odom+tf")
                diff = ((state["pose"]["yaw"] - odom_yaw + math.pi) % (2.0 * math.pi)) - math.pi
                state["tf_odom_to_base_yaw_deg"] = round(math.degrees(diff), 2)
                return
            except Exception:
                pass
    _set_pose(p.x, p.y, p.z, q.x, q.y, q.z, q.w, "odom_raw")


def on_odom(msg): _update_pose_from_msg(msg)
def on_pose_cov(msg): _update_pose_from_msg(msg)
def on_conf(msg): state["localization_confidence"] = round(float(msg.data), 4); ev.set()
def on_delay(msg): state["localization_delay_ms"] = round(float(msg.data), 2); ev.set()
def on_status(msg):
    val = getattr(msg, "data", None)
    if val is None and hasattr(msg, "status_list") and msg.status_list:
        val = getattr(msg.status_list[-1], "text", "") or getattr(msg.status_list[-1], "status", "")
    state["local_nav_status"] = str(val if val is not None else msg); ev.set()
def on_path(msg):
    step = max(1, len(msg.poses) // 120)
    state["path_seq"] = int(state.get("path_seq") or 0) + 1
    state["global_path"] = [[round(ps.pose.position.x, 3), round(ps.pose.position.y, 3)] for ps in msg.poses[::step]]; ev.set()
def on_cmd(msg):
    v = [round(float(msg.linear.x), 3), round(float(msg.linear.y), 3), round(float(msg.angular.z), 3)]
    state["cmd_vel"], state["cmd_vel_nz"], last_cmd_ts[0] = v, (abs(v[0]) > 0.01 or abs(v[1]) > 0.01 or abs(v[2]) > 0.01), time.monotonic(); ev.set()
def on_scan(msg):
    pts, a = [], msg.angle_min
    step = max(1, len(msg.ranges) // 180)
    pose = state["pose"] or {"x": 0.0, "y": 0.0, "yaw": 0.0}
    px, py, pyaw = pose["x"], pose["y"], pose["yaw"]
    scan_f = (getattr(getattr(msg, "header", None), "frame_id", "") or "").lstrip("/")
    if tf_listener is not None and scan_f:
        try:
            tr, rt = tf_listener.lookupTransform("map", scan_f, rospy.Time(0))
            px, py, pyaw = float(tr[0]), float(tr[1]), _quat_yaw(rt[0], rt[1], rt[2], rt[3])
        except Exception:
            pass
    for idx in range(0, len(msg.ranges), step):
        r = msg.ranges[idx]
        if msg.range_min < r < msg.range_max and math.isfinite(r):
            ang = pyaw + a + idx * msg.angle_increment
            pts.append([round(px + r * math.cos(ang), 3), round(py + r * math.sin(ang), 3)])
    state["scan_xy"] = pts
    ev.set()


def on_cloud(msg):
    if not mapping_mode:
        return
    fid = (getattr(getattr(msg, "header", None), "frame_id", "") or "").lstrip("/").lower()
    if fid in ("body", "base_link", "livox_frame", "velodyne", "lidar", "laser"):
        return
    with cloud_lock:
        now = time.monotonic()
        if now - last_cloud_ts[0] < 0.35:
            return
        last_cloud_ts[0] = now
        offs = {f.name: f.offset for f in msg.fields if f.name in ("x", "y", "z")}
        if len(offs) < 3:
            return
        w, h = max(1, int(msg.width)), max(1, int(msg.height))
        pstep, rstep = max(1, int(msg.point_step)), max(int(msg.row_step), w * max(1, int(msg.point_step)))
        total = w * h
        stride = max(1, total // 20000)
        fmt = ">f" if msg.is_bigendian else "<f"
        data = msg.data
        ox, oy, oz = offs["x"], offs["y"], offs["z"]
        max_off = max(ox, oy, oz)
        added = 0
        for i in range(0, total, stride):
            row, col = i // w, i % w
            base = row * rstep + col * pstep
            if base + max_off + 4 > len(data):
                break
            x = struct.unpack_from(fmt, data, base + ox)[0]
            y = struct.unpack_from(fmt, data, base + oy)[0]
            z = struct.unpack_from(fmt, data, base + oz)[0]
            if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                continue
            if abs(x) > 80.0 or abs(y) > 80.0 or abs(z) > 15.0:
                continue
            if len(accum_voxels) >= max_accum_voxels:
                voxel_size[0] *= 1.35
                vs_c = voxel_size[0]
                rebinned = {}
                for pt in accum_voxels.values():
                    rebinned.setdefault((int(round(pt[0] / vs_c)), int(round(pt[1] / vs_c)), int(round(pt[2] / vs_c))), pt)
                accum_voxels.clear()
                accum_voxels.update(rebinned)
            vs = voxel_size[0]
            k = (int(round(x / vs)), int(round(y / vs)), int(round(z / vs)))
            if k not in accum_voxels:
                accum_voxels[k] = (x, y, z)
                added += 1
        if added == 0 or not accum_voxels:
            return
        raw = b"".join(struct.pack("<fff", *pt) for pt in accum_voxels.values())
        state["cloud_seq"] += 1
        state["point_count"] = len(accum_voxels)
        line = "C:" + str(state["cloud_seq"]) + ":" + str(len(accum_voxels)) + ":" + base64.b64encode(raw).decode("ascii") + "\n"
    with io_lock:
        sys.stdout.write(line)
        sys.stdout.flush()
    ev.set()


def _pick_pub(pub_map, msg_type, prefs, allow_fallback=True):
    for p in prefs:
        if p in pub_map and (not pub_map[p] or pub_map[p] == msg_type):
            return p
    for p in prefs:
        for tname in sorted(pub_map.keys()):
            if tname.startswith(p) and (not pub_map[tname] or pub_map[tname] == msg_type):
                return tname
    if allow_fallback:
        for tname, ttype in pub_map.items():
            if ttype == msg_type:
                return tname
    return ""


def _set_sub(key, topic, msg_cls, cb, qsize=1):
    if not topic or sub_topics.get(key) == topic:
        return
    if key == "cloud" and mapping_mode and sub_topics.get("cloud"):
        with cloud_lock:
            accum_voxels.clear()
            voxel_size[0] = 0.08
            state["cloud_seq"], state["point_count"] = 0, 0
    old = subs.pop(key, None)
    if old is not None:
        try: old.unregister()
        except Exception: pass
    subs[key] = rospy.Subscriber(topic, msg_cls, cb, queue_size=qsize)
    sub_topics[key] = topic


def _refresh_subscriptions(initial=False):
    try:
        pub_map = {name: ttype for name, ttype in rospy.get_published_topics()}
        pub_err_cnt[0] = 0
    except Exception:
        pub_map, pub_err_cnt[0] = {}, pub_err_cnt[0] + 1
        if pub_err_cnt[0] >= 3:
            rospy.signal_shutdown("rosmaster_unreachable"); return
    try:
        cur_rid = str(rospy.get_param("/run_id", "") or "")
        if init_run_id[0] and cur_rid and cur_rid != init_run_id[0]:
            rospy.signal_shutdown("rosmaster_restarted"); return
        if not init_run_id[0] and cur_rid:
            init_run_id[0] = cur_rid
    except Exception:
        pass
    odom_t = _pick_pub(pub_map, "nav_msgs/Odometry", ODOM_PREFS) or (cfg.get("odom") if initial else "")
    cfg_cl = str(cfg.get("cloud") or "")
    cloud_t = _pick_pub(pub_map, "sensor_msgs/PointCloud2", CLOUD_PREFS, False) or (cfg_cl if (initial and any(cfg_cl.startswith(p) for p in CLOUD_PREFS)) else "")
    scan_t = _pick_pub(pub_map, "sensor_msgs/LaserScan", SCAN_PREFS) or (cfg.get("scan") if initial else "")
    path_t = _pick_pub(pub_map, "nav_msgs/Path", PATH_PREFS) or (cfg.get("path") if initial else "")
    _set_sub("odom", odom_t, Odometry, on_odom, 2)
    if not odom_t or odom_t not in pub_map:
        amcl_t = _pick_pub(pub_map, "geometry_msgs/PoseWithCovarianceStamped", AMCL_PREFS)
        if amcl_t: _set_sub("amcl_pose", amcl_t, PoseWithCovarianceStamped, on_pose_cov, 2)
    if mapping_mode: _set_sub("cloud", cloud_t, PointCloud2, on_cloud, 1)
    _set_sub("scan", scan_t, LaserScan, on_scan, 1)
    _set_sub("path", path_t, Path, on_path, 1)
    cmd_t = _pick_pub(pub_map, "geometry_msgs/Twist", CMD_PREFS) or (cfg.get("cmd_vel") if initial else "")
    _set_sub("cmd_vel", cmd_t, Twist, on_cmd, 1)
    if initial:
        if cfg.get("conf"): _set_sub("conf", cfg["conf"], Float32, on_conf, 2)
        if cfg.get("delay"): _set_sub("delay", cfg["delay"], Float32, on_delay, 2)
    status_t = next((p for p in STATUS_PREFS if p in pub_map), "") or (cfg.get("status") if initial else "")
    if status_t and sub_topics.get("status") != status_t:
        cls, _, _ = rostopic.get_topic_class(status_t, blocking=False)
        if cls is not None: _set_sub("status", status_t, cls, on_status, 2)


rospy.init_node("vsis_http_slam_tap", anonymous=True, disable_signals=True)
try: init_run_id[0] = str(rospy.get_param("/run_id", "") or "")
except Exception: pass
tf_listener = _tf_mod.TransformListener() if _tf_mod is not None else None
_refresh_subscriptions(initial=True)
last_discover_ts = time.monotonic()
last_emit_ts = 0.0


def _poll_tf_fallback():
    if tf_listener is None or (last_pose_ts[0] > 0.0 and (time.monotonic() - last_pose_ts[0]) < 0.5):
        return
    for pf, cf in (("map", "base_link"), ("camera_init", "body"), ("odom", "base_link")):
        try:
            trans, rot = tf_listener.lookupTransform(pf, cf, rospy.Time(0))
            _set_pose(trans[0], trans[1], trans[2], rot[0], rot[1], rot[2], rot[3], f"tf:{pf}->{cf}")
            return
        except Exception:
            continue


while not rospy.is_shutdown():
    now_m = time.monotonic()
    if state["cmd_vel_nz"] and last_cmd_ts[0] > 0.0 and (now_m - last_cmd_ts[0]) > 1.2: state["cmd_vel"], state["cmd_vel_nz"] = [0.0, 0.0, 0.0], False; ev.set()
    disc_period = 0.4 if state["pose"] is None else 2.0
    if now_m - last_discover_ts >= disc_period:
        last_discover_ts = now_m
        _refresh_subscriptions(initial=False)
    _poll_tf_fallback()
    if ev.wait(timeout=0.15):
        ev.clear()
        dt_e = time.monotonic() - last_emit_ts
        if dt_e < 0.05:
            time.sleep(0.05 - dt_e)
        last_emit_ts = time.monotonic()
        _emit_state()
"""
