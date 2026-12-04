import os
import sys
import json
import time
import queue
import logging
import subprocess
import threading
import zipfile
from flask import Flask, request, jsonify, render_template, send_from_directory, Response
from flask_cors import CORS

from backend.ssh_client import ssh_manager
from backend.network_manager import network_manager
from backend.deployment_core import deployment_core
from backend.license_service import license_service
from backend.dance_updater import dance_updater
from backend.preview_manager import preview_manager
from backend.log_diagnostics import log_diagnostics
from backend.serial_manager import serial_manager
from backend.g1_wifi_service import g1_wifi_service
from backend.http_lower_bridge import http_lower_bridge
from src.network.network_constants import (
    WIRED_DEFAULT_ROBOT_IP,
    WIRED_MGMT_PREFIX,
    WIRED_PC_GATEWAY,
    WIRED_PC_STATIC_IP,
    get_default_http_port,
    is_wired_mgmt_ip,
)


# 禁用 Werkzeug 频繁的 HTTP Access 请求日志输出，避免控制台刷屏
werkzeug_log = logging.getLogger("werkzeug")
werkzeug_log.setLevel(logging.ERROR)
werkzeug_log.disabled = True

logger = logging.getLogger("app")

def get_base_dir():
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def _get_temp_uploads_dir() -> str:
    if getattr(sys, 'frozen', False):
        from src.core.paths import get_paths
        return str(get_paths().runtime_dir / "temp_uploads")
    return os.path.join(os.path.dirname(__file__), "temp_uploads")

BASE_DIR = get_base_dir()
WEB_DIR = os.path.join(BASE_DIR, "web")

app = Flask(__name__, static_folder=WEB_DIR, static_url_path="", template_folder=WEB_DIR)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
CORS(app)


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

# 动态任务事件输出队列
stream_queues = {}
_stream_lock = threading.Lock()
_stream_created_at = {}
STREAM_QUEUE_MAX_MESSAGES = 500  # 单个任务队列的消息条数上限，超出丢弃最旧
STREAM_MSG_TTL_S = 1800.0        # 队列内消息过期时间（秒），防止断连后消息永久滞留


def _sweep_expired_queues_unlocked(now: float) -> None:
    stale = [tid for tid, ts in _stream_created_at.items() if (now - ts) > STREAM_MSG_TTL_S]
    for tid in stale:
        _stream_created_at.pop(tid, None)
        stream_queues.pop(tid, None)


def _create_stream_queue(task_id: str) -> queue.Queue:
    now = time.time()
    q = queue.Queue()
    with _stream_lock:
        _sweep_expired_queues_unlocked(now)
        stream_queues[task_id] = q
        _stream_created_at[task_id] = now
    return q


def push_stream_msg(task_id: str, text: str, is_err: bool = False):
    now = time.time()
    with _stream_lock:
        _sweep_expired_queues_unlocked(now)
        q = stream_queues.get(task_id)
        if q is not None:
            _stream_created_at[task_id] = now
    if q is None:
        return
    # 过期清理：在 q.mutex 保护下移除队首已过期消息（未过期消息不动，避免与 SSE 消费者乱序）
    while True:
        with q.mutex:
            if not q.queue:
                break
            try:
                head_age = now - float(q.queue[0].get("time") or 0.0)
            except (TypeError, ValueError, AttributeError):
                logger.warning(f"任务 {task_id} 流队列存在非法时间戳消息，按过期清理处理")
                head_age = STREAM_MSG_TTL_S + 1.0
            if head_age <= STREAM_MSG_TTL_S:
                break
            q.queue.popleft()
    # 长度上限：超出上限丢弃最旧消息，防止孤儿队列内存无限增长
    while q.qsize() >= STREAM_QUEUE_MAX_MESSAGES:
        try:
            q.get_nowait()
        except queue.Empty:
            break
    q.put({"text": text, "is_err": is_err, "time": now})


# ==========================================
# 静态资源与前端页面路由
# ==========================================
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/models/<path:filename>")
@app.route("/preview/<path:filename>")
def serve_preview_asset(filename):
    models_dir = preview_manager.get_builtin_models_dir()
    clean_subpath = filename.replace("preview/", "").replace("models/", "").lstrip("/")
    in_models = os.path.join(models_dir, clean_subpath)
    if os.path.exists(in_models):
        return send_from_directory(models_dir, clean_subpath)

    target = os.path.join(preview_manager.preview_dir, filename)
    if os.path.exists(target):
        return send_from_directory(preview_manager.preview_dir, filename)

    return send_from_directory(models_dir, clean_subpath)


@app.route("/<path:path>")
def static_proxy(path):
    return send_from_directory(WEB_DIR, path)


# ==========================================
# 1. 状态与连接管理 API
# ==========================================
@app.route("/api/status", methods=["GET"])
def get_status():
    http_ip, http_port, http_info = http_lower_bridge.find_online_http_endpoint()
    ssh_conn = ssh_manager.is_connected()
    if http_info.get("online"):
        return jsonify({
            "connected": True,
            "ssh_connected": ssh_conn,
            "transport": "WIFI_HTTP",
            "host": http_ip,
            "port": http_info.get("port", http_port),
            "username": "http",
            "latency_ms": http_info.get("latency_ms", -1.0),
            "auto_detecting": False,
            "auto_status_msg": f"Wi-Fi HTTP 在线 ({http_ip})",
            "auto_connect_enabled": False,
        })
    latency = ssh_manager.test_latency() if ssh_conn else -1.0
    return jsonify({
        "connected": False,
        "ssh_connected": ssh_conn,
        "transport": "WIFI_HTTP",
        "host": http_ip or (ssh_manager.host if ssh_conn else ""),
        "port": http_lower_bridge.default_port if http_ip else (ssh_manager.port if ssh_conn else get_default_http_port()),
        "username": ssh_manager.username if ssh_conn else "http",
        "latency_ms": latency,
        "auto_detecting": network_manager.auto_detecting,
        "auto_status_msg": network_manager.last_auto_status_msg,
        "auto_connect_enabled": network_manager.auto_connect_enabled,
    })


@app.route("/api/connect", methods=["POST"])
def connect_robot():
    data = request.json or {}
    host = data.get("host", WIRED_DEFAULT_ROBOT_IP)
    port = int(data.get("port", 22))
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        # W-7: 不再回退硬编码默认凭据 unitree/123，缺失时显式拒绝
        return jsonify({
            "success": False,
            "connected": False,
            "msg": "缺少 SSH 用户名或密码，请填写机器人连接凭据后重试"
        }), 400

    ssh_manager.set_credentials(host, port, username, password)
    ok, msg = ssh_manager.connect(timeout=3.5)
    return jsonify({"success": ok, "msg": msg, "connected": ok})


@app.route("/api/disconnect", methods=["POST"])
def disconnect_robot():
    network_manager.pause_auto_reconnect(15.0)
    ssh_manager.disconnect()
    return jsonify({"success": True, "msg": "已断开连接（已暂停自动重连 15 秒）"})


@app.route("/api/startup_check", methods=["GET", "POST"])
def startup_check():
    """
    启动自检：优先通过 Wi-Fi 局域网 HTTP 检查在线机器人授权、容器与进程状态；
    未绑定无线 HTTP 目标时兼容旧 SSH 探测。
    """
    data = request.get_json(silent=True) if request.method == "POST" else {}
    robot_ip = (data or {}).get("robot_ip", "") or request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip or http_lower_bridge.registry.get_robots():
        http_res = http_lower_bridge.startup_check(robot_ip=robot_ip)
        if http_res.get("connected"):
            return jsonify(http_res)

    if not ssh_manager.is_connected():
        network_manager.auto_detect_and_connect(force_configure_nic=False, timeout=2.0)

    status_res = license_service.check_remote_license_status()
    latency = ssh_manager.test_latency() if ssh_manager.is_connected() else -1.0
    status_res["latency_ms"] = latency
    status_res["host"] = ssh_manager.host
    status_res["port"] = ssh_manager.port
    status_res["username"] = ssh_manager.username
    status_res["auto_detecting"] = network_manager.auto_detecting
    status_res["auto_status_msg"] = network_manager.last_auto_status_msg
    return jsonify(status_res)


# ==========================================
# 2. 网络扫描与 Windows 网卡直连配置 API
# ==========================================
@app.route("/api/network/interfaces", methods=["GET"])
def get_interfaces():
    nics = network_manager.get_local_interfaces()
    return jsonify({"success": True, "interfaces": nics})


@app.route("/api/network/configure_nic", methods=["POST"])
def configure_nic():
    data = request.json or {}
    nic_name = data.get("nic_name", "")
    ip = data.get("ip", WIRED_PC_STATIC_IP)
    netmask = data.get("netmask", "255.255.255.0")
    gateway = data.get("gateway", WIRED_PC_GATEWAY)
    if not nic_name:
        return jsonify({"success": False, "msg": "未指定网卡名称"})

    res = network_manager.configure_nic_static(nic_name, ip, netmask, gateway)
    return jsonify(res)


@app.route("/api/network/restore_dhcp", methods=["POST"])
def restore_dhcp():
    data = request.json or {}
    nic_name = data.get("nic_name", "")
    if not nic_name:
        return jsonify({"success": False, "msg": "未指定网卡名称"})

    res = network_manager.configure_nic_dhcp(nic_name)
    return jsonify(res)


@app.route("/api/network/auto_connect", methods=["POST"])
def auto_detect_and_connect_api():
    """
    一键断网自愈与自动连接机器人网络：
    1. 自愈本地网卡（若未配置 192.168.123.x 则自动将直连网卡设为 192.168.123.200）
    2. 并发探测并自动连接机器人
    """
    data = request.json or {}
    force_nic = data.get("force_nic", True)
    res = network_manager.auto_detect_and_connect(force_configure_nic=force_nic, timeout=2.5)
    return jsonify(res)


@app.route("/api/network/auto_status", methods=["GET"])
def get_auto_network_status():
    return jsonify({
        "auto_connect_enabled": network_manager.auto_connect_enabled,
        "auto_detecting": network_manager.auto_detecting,
        "last_msg": network_manager.last_auto_status_msg,
        "connected": ssh_manager.is_connected(),
        "host": ssh_manager.host
    })


@app.route("/api/network/toggle_auto", methods=["POST"])
def toggle_auto_network():
    data = request.json or {}
    enabled = data.get("enabled", True)
    network_manager.auto_connect_enabled = bool(enabled)
    return jsonify({"success": True, "auto_connect_enabled": network_manager.auto_connect_enabled})


@app.route("/api/network/scan", methods=["POST"])
def scan_network():
    data = request.json or {}
    subnet = data.get("subnet", WIRED_MGMT_PREFIX)
    devices = network_manager.scan_network(target_subnet=subnet)
    return jsonify({"success": True, "devices": devices, "count": len(devices)})


def _sync_wifi_ip_to_fleet(res: dict) -> dict:
    """将探测/连接/修改后的最新机载无线 IP 自动同步至群控端点与持久化机队。"""
    if not isinstance(res, dict) or not res.get("ok"):
        return res
    state = res.get("state") or res.get("wifi_state") or {}
    wifi_ip = str(state.get("ip_address", "")).strip()
    if wifi_ip and not is_wired_mgmt_ip(wifi_ip):
        http_lower_bridge.sync_robot_wifi_ip(wifi_ip=wifi_ip)
        res["synced_fleet"] = http_lower_bridge.get_fleet().get("robots", [])
    return res


@app.route("/api/wifi/transport_status", methods=["GET"])
def get_wifi_transport_status():
    ifname = request.args.get("ifname", "wlan0")
    res = _sync_wifi_ip_to_fleet(g1_wifi_service.detect_transport(ifname=ifname))
    return jsonify({"success": bool(res.get("ok")), "msg": res.get("message", ""), **res})


def _wifi_json_response(res: dict):
    res = _sync_wifi_ip_to_fleet(res)
    status = 403 if res.get("error_code") == "WIRED_INTERFACE_PROTECTED" else 200
    return jsonify({"success": bool(res.get("ok")), "msg": res.get("message", ""), **res}), status


@app.route("/api/wifi/lora_config", methods=["POST"])
def configure_lora_wifi_tunnel():
    from backend.lora_wifi_tunnel import lora_wifi_tunnel
    data = request.json or {}
    res = lora_wifi_tunnel.configure(
        serial_port=data.get("serial_port"),
        baudrate=data.get("baudrate"),
        target_id=data.get("target_id"),
        target_ip=data.get("target_ip"),
    )
    return jsonify({"success": res["ok"], **res})


@app.route("/api/wifi/probe", methods=["POST"])
def probe_robot_wifi():
    data = request.json or {}
    res = g1_wifi_service.probe_network(ifname=data.get("ifname", "wlan0"))
    return _wifi_json_response(res)


@app.route("/api/wifi/scan", methods=["POST"])
def scan_robot_wifi():
    data = request.json or {}
    res = g1_wifi_service.scan_wifi(
        ifname=data.get("ifname", "wlan0"),
        rescan=data.get("rescan", "yes"),
    )
    return _wifi_json_response(res)


@app.route("/api/wifi/connect", methods=["POST"])
def connect_robot_wifi():
    data = request.json or {}
    res = g1_wifi_service.connect_wifi(
        ssid=data.get("ssid", ""),
        password=data.get("password", ""),
        ifname=data.get("ifname", "wlan0"),
        ipv4=data.get("ipv4"),
    )
    return _wifi_json_response(res)


@app.route("/api/wifi/ipv4", methods=["POST"])
def configure_robot_wifi_ipv4():
    data = request.json or {}
    res = g1_wifi_service.configure_ipv4(
        ifname=data.get("ifname", "wlan0"),
        method=data.get("method", "manual"),
        address=data.get("address", ""),
        netmask=data.get("netmask", ""),
        gateway=data.get("gateway", ""),
        dns=data.get("dns", ""),
    )
    return _wifi_json_response(res)


def _should_return_http_result(http_res: dict) -> bool:
    """Return True when HTTP bridge succeeded, received a real HTTP response, or no SSH session is open."""
    if not isinstance(http_res, dict):
        return False
    if http_res.get("ok"):
        return True
    if http_res.get("http_used"):
        return int(http_res.get("status_code", 0) or 0) > 0 or not ssh_manager.is_connected()
    return False


# ==========================================
# 3. 环境预检与一键修复 API
# ==========================================
@app.route("/api/precheck", methods=["GET"])
def run_precheck():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.precheck(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    res = deployment_core.run_environment_precheck()
    return jsonify({"success": True, "data": res})


@app.route("/api/fix/ch341", methods=["POST"])
@app.route("/api/fix/lora", methods=["POST"])
def fix_lora():
    task_id = f"fix_lora_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err):
            push_stream_msg(task_id, line, is_err)

        ok = deployment_core.fix_lora_environment(_cb)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/api/fix/docker", methods=["POST"])
def fix_docker():
    task_id = f"fix_docker_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err):
            push_stream_msg(task_id, line, is_err)

        ok = deployment_core.fix_docker(_cb)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


# ==========================================
# 4. 镜像管理、固化容器启动与自启动 API
# ==========================================
@app.route("/api/images/list", methods=["GET"])
def list_images():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            if http_res.get("ok"):
                d = http_res.get("data") or {}
                imgs = d.get("images", [])
                return jsonify({
                    "success": True, "http_used": True,
                    "images": imgs, "available_images": imgs, "all_images": imgs,
                    "running_containers": d.get("running_containers", []),
                })
            return jsonify({
                "success": False, "http_used": True,
                "images": [], "available_images": [], "all_images": [],
                "running_containers": [], "msg": http_res.get("msg", ""),
            })
    res = deployment_core.list_docker_images()
    return jsonify({
        "success": True,
        "images": res.get("available_images", []),
        "available_images": res.get("available_images", []),
        "all_images": res.get("all_images", []),
        "running_containers": res.get("running_containers", [])
    })


@app.route("/api/containers/list", methods=["GET"])
def list_containers():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify({
                "success": bool(http_res.get("ok")),
                "http_used": True,
                "containers": (http_res.get("data") or {}).get("containers", []),
                "msg": http_res.get("msg", ""),
            })
    containers = deployment_core.list_containers()
    return jsonify({"success": True, "containers": containers})


@app.route("/api/images/upload", methods=["POST"])
def upload_image():
    """接收上传镜像文件或指定本地绝对路径"""
    user_remote_path = ""
    if request.is_json:
        data = request.json or {}
        local_path = data.get("local_path", "").strip()
        user_remote_path = data.get("remote_path", "").strip()
    else:
        data = request.form
        local_path = data.get("local_path", "").strip()
        user_remote_path = data.get("remote_path", "").strip()

    local_path = local_path.strip('"').strip("'")
    user_remote_path = user_remote_path.strip('"').strip("'")

    # 若通过 HTTP 表单文件上传
    if not local_path and "file" in request.files:
        f = request.files["file"]
        if f and f.filename:
            upload_temp_dir = _get_temp_uploads_dir()
            os.makedirs(upload_temp_dir, exist_ok=True)
            local_path = os.path.join(upload_temp_dir, f.filename)
            f.save(local_path)

    if not local_path or not os.path.exists(local_path):
        return jsonify({"success": False, "msg": f"本地镜像文件不存在: {local_path or '未选择文件'}，请检查路径"})

    if not ssh_manager.is_connected():
        conn_ok, msg = ssh_manager.connect()
        if not conn_ok:
            return jsonify({"success": False, "msg": f"未建立有线 SSH 维护连接 (192.168.123.164): {msg}，Docker 镜像上传需通过有线 SSH 执行"})

    filename = os.path.basename(local_path)
    file_size = os.path.getsize(local_path)

    # 优先采用用户指定或文档要求的精确路径，未指定时默认存放于 /home/ubuntu/{filename}
    remote_path = user_remote_path if user_remote_path else f"/home/ubuntu/{filename}"

    # 确保远端父目录存在并具备完全读写权限
    remote_dir = os.path.dirname(remote_path).replace("\\", "/")
    if remote_dir and remote_dir != "/":
        ssh_manager.execute_command(f"mkdir -p '{remote_dir}' && chmod a+rwx '{remote_dir}' 2>/dev/null", sudo=True)

    # 上传前精确检查远端目标路径下是否存在完全相同的镜像包 (大小与文件名一致)
    code_stat, out_stat, _ = ssh_manager.execute_command(f"stat -c %s '{remote_path}' 2>/dev/null", sudo=True)
    if code_stat == 0 and out_stat.strip().isdigit() and int(out_stat.strip()) == file_size:
        logger.info(f"远端已存在完全同名同大小镜像包 ({round(file_size/(1024*1024), 2)} MB): {remote_path}，跳过重复上传，直接就绪")
        ssh_manager.upload_progress.update({
            "is_uploading": False,
            "filename": filename,
            "transferred_bytes": file_size,
            "total_bytes": file_size,
            "percent": 100.0,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "status": "completed",
            "error_msg": "",
        })
        return jsonify({
            "success": True,
            "msg": f"远端已存在完全同名同大小的镜像包 ({round(file_size/(1024*1024), 2)} MB)，已自动跳过上传直接就绪！",
            "remote_path": remote_path,
            "local_path": local_path,
            "skipped": True
        })

    # 重置取消标记并预设上传中状态
    ssh_manager.cancel_upload_flag = False
    ssh_manager.upload_progress.update({
        "is_uploading": True,
        "filename": filename,
        "transferred_bytes": 0,
        "total_bytes": file_size,
        "percent": 0.0,
        "speed_mbps": 0.0,
        "eta_seconds": 0,
        "status": "uploading",
        "error_msg": "",
    })

    def _worker():
        ssh_manager.upload_file(local_path, remote_path)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "msg": "镜像上传任务已启动", "remote_path": remote_path, "local_path": local_path})


def _pick_native_path(mode: str = "file") -> str:
    """Run native file/folder picker in an isolated STA subprocess to avoid Flask thread crashes."""
    if os.name != "nt":
        return ""
    if mode == "folder":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = '选择舞蹈动作文件夹';"
            "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
        )
    else:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$f = New-Object System.Windows.Forms.OpenFileDialog;"
            "$f.Title = '选择机器人 Docker 镜像文件 (.tar / .tar.gz)';"
            "$f.Filter = 'Docker Image (*.tar.gz;*.tar;*.gz;*.tgz)|*.tar.gz;*.tar;*.gz;*.tgz|All (*.*)|*.*';"
            "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.FileName }"
        )
    proc = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True, timeout=60, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


@app.route("/api/system/select_file", methods=["POST", "GET"])
def select_local_file():
    """在独立 STA 子进程中打开 Windows 文件选择器获取镜像文件的真实绝对路径"""
    try:
        selected_file = _pick_native_path("file")
        if selected_file and os.path.exists(selected_file):
            norm_path = os.path.normpath(selected_file)
            size_bytes = os.path.getsize(norm_path)
            return jsonify({
                "success": True,
                "file_path": norm_path,
                "filename": os.path.basename(norm_path),
                "size_bytes": size_bytes,
                "size_gb": round(size_bytes / (1024 * 1024 * 1024), 2)
            })
        return jsonify({"success": False, "msg": "已取消选择文件"})
    except Exception as e:
        return jsonify({"success": False, "msg": f"打开文件选择器失败: {str(e)}"})


@app.route("/api/system/select_folder", methods=["POST", "GET"])
def select_local_folder():
    """在独立 STA 子进程中打开 Windows 文件夹选择器获取动作文件夹的绝对路径"""
    try:
        selected_dir = _pick_native_path("folder")
        if selected_dir and os.path.isdir(selected_dir):
            norm_path = os.path.normpath(selected_dir)
            files_count = 0
            total_size = 0
            for root_dir, _, files in os.walk(norm_path):
                for f in files:
                    fp = os.path.join(root_dir, f)
                    total_size += os.path.getsize(fp)
                    files_count += 1
            return jsonify({
                "success": True,
                "folder_path": norm_path,
                "folder_name": os.path.basename(norm_path),
                "files_count": files_count,
                "size_bytes": total_size,
                "size_mb": round(total_size / (1024 * 1024), 2)
            })
        return jsonify({"success": False, "msg": "已取消选择文件夹"})
    except Exception as e:
        return jsonify({"success": False, "msg": f"打开文件夹选择器失败: {str(e)}"})



@app.route("/api/images/cancel_upload", methods=["POST"])
def cancel_upload():
    """取消正在进行的镜像上传"""
    res = ssh_manager.cancel_upload()
    return jsonify(res)


@app.route("/api/images/upload_progress", methods=["GET"])
def get_upload_progress():
    return jsonify(ssh_manager.upload_progress)


@app.route("/api/images/load", methods=["POST"])
def load_image():
    data = request.json or {}
    remote_tar_path = data.get("remote_tar_path", "/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz")
    task_id = f"docker_load_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err):
            push_stream_msg(task_id, line, is_err)

        ok, msg = deployment_core.load_docker_image(remote_tar_path, _cb)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/api/container/status", methods=["GET"])
def get_container_status():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify({"success": bool(http_res.get("ok")), "http_used": True, "data": http_res.get("data", {}), "msg": http_res.get("msg", "")})
    res = deployment_core.check_container_and_autostart_status()
    return jsonify({"success": True, "data": res})


@app.route("/api/container/start", methods=["POST"])
def start_container():
    data = request.json or {}
    image_name = data.get("image_name", "rl_cu118:2.0")
    robot_ip = data.get("robot_ip", "")
    task_id = f"docker_start_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err):
            push_stream_msg(task_id, line, is_err)

        if robot_ip or http_lower_bridge.active_robot_ip:
            docker_st = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
            is_running = bool(docker_st.get("ok") and (docker_st.get("data") or {}).get("is_container_running"))
            action = "restart" if is_running else "start"
            _cb(f"正在通过 HTTP {'重启' if action == 'restart' else '启动'}容器 vsis_g1 ...\n", False)
            http_res = http_lower_bridge.control_container(action, container_name="vsis_g1", robot_ip=robot_ip)
            _cb(f"{http_res.get('msg') or ('容器操作成功' if http_res.get('ok') else '容器操作失败')}\n", not http_res.get("ok"))
            if _should_return_http_result(http_res):
                push_stream_msg(task_id, f"__TASK_DONE__:{bool(http_res.get('ok'))}\n", False)
                return

        ok, msg = deployment_core.start_container(image_name, _cb)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/api/container/stop", methods=["POST"])
def stop_container_route():
    data = request.json or {}
    container_name = data.get("container_name", "vsis_g1")
    robot_ip = data.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_container("stop", container_name=container_name, robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    ok, msg = deployment_core.stop_container(container_name)
    return jsonify({"success": ok, "msg": msg})


@app.route("/api/container/restart", methods=["POST"])
def restart_container_route():
    data = request.json or {}
    container_name = data.get("container_name", "vsis_g1")
    robot_ip = data.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_container("restart", container_name=container_name, robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    ok, msg = deployment_core.restart_container(container_name)
    return jsonify({"success": ok, "msg": msg})


@app.route("/api/container/autostart", methods=["POST"])
def config_autostart():
    data = request.json or {}
    robot_id = data.get("robot_id", "A")
    robot_ip = data.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.set_robot_id(robot_id, robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    res = deployment_core.configure_autostart_and_robot_id(robot_id)
    return jsonify(res)


@app.route("/api/container/ensure_autostart_and_start", methods=["POST"])
def ensure_container_autostart_and_start():
    """优先检验开机自启状态和程序启动状态；若自启缺失或程序未运行，则补全自启并主动拉起服务。"""
    data = request.get_json(silent=True) or {}
    robot_ip = data.get("robot_ip", "")
    if ssh_manager.is_connected() and not robot_ip:
        res = deployment_core.ensure_autostart_and_services()
        return jsonify(res)
    if robot_ip or http_lower_bridge.active_robot_ip or http_lower_bridge.registry.get_robots():
        ip, _, health = http_lower_bridge.find_online_http_endpoint(preferred_ip=robot_ip)
        if ip and health.get("online"):
            actions = []
            docker_res = http_lower_bridge.get_docker_status(robot_ip=ip)
            d_data = docker_res.get("data") or {}
            if not d_data.get("lower_autostart_configured") or not d_data.get("autostart_configured"):
                rid = str(d_data.get("robot_id") or health.get("robot_id") or "A").strip().upper()
                set_res = http_lower_bridge.set_robot_id(rid, robot_ip=ip)
                if set_res.get("ok"):
                    actions.append("已补全容器开机自启钩子")
            proc_res = http_lower_bridge.get_processes(robot_ip=ip)
            if not proc_res.get("g1_ctrl_running"):
                start_res = http_lower_bridge.control_processes("start", robot_ip=ip)
                if start_res.get("ok"):
                    actions.append("已主动拉起机载运控 (run_bg.sh)")
            final_docker = http_lower_bridge.get_docker_status(robot_ip=ip).get("data") or {}
            final_proc = http_lower_bridge.get_processes(robot_ip=ip)
            return jsonify({
                "success": True,
                "http_used": True,
                "actions": actions,
                "status": {
                    **final_docker,
                    "running": True,
                    "lower_http_running": True,
                    "g1_ctrl_running": bool(final_proc.get("g1_ctrl_running")),
                },
                "msg": "；".join(actions) if actions else "自启配置与机载程序均已运行",
            })
    res = deployment_core.ensure_autostart_and_services()
    return jsonify(res)


@app.route("/api/robot/check_env", methods=["POST"])
def check_robot_env():
    data = request.get_json(silent=True) or {}
    robot_ip = data.get("robot_ip", "")
    task_id = f"check_env_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err):
            push_stream_msg(task_id, line, is_err)

        if (robot_ip or http_lower_bridge.active_robot_ip) and not ssh_manager.is_connected():
            _cb("正在通过 Wi-Fi HTTP 检查机器人环境...\n", False)
            http_res = http_lower_bridge.precheck(robot_ip=robot_ip)
            items = (http_res.get("data") or {}).get("items") or {}
            for item in items.values():
                st = item.get("status", "info")
                _cb(f"[{st.upper()}] {item.get('name', '')}: {item.get('version', '')} ({item.get('msg', '')})\n", st == "error")
            if not http_res.get("ok"):
                _cb(f"[ERROR] {http_res.get('msg') or 'HTTP 环境检测失败'}\n", True)
            all_ok = bool(http_res.get("ok") and (http_res.get("data") or {}).get("all_passed", True))
            push_stream_msg(task_id, f"__TASK_DONE__:{all_ok}\n", False)
            return

        res = deployment_core.check_and_fix_robot_environment(_cb)
        ok = res.get("success", False) and res.get("has_valid_id", False)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/api/robot/process_status", methods=["GET"])
def get_robot_process_status():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_processes(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    res = deployment_core.get_robot_process_status()
    return jsonify(res)


@app.route("/api/robot/start_processes", methods=["POST"])
@app.route("/api/robot/start_process", methods=["POST"])
def start_robot_processes_route():
    data = request.get_json(silent=True) or {}
    robot_ip = data.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_processes("start", robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    task_id = f"robot_proc_start_{int(time.time())}"
    q = _create_stream_queue(task_id)

    def _worker():
        def _cb(line, is_err=False):
            push_stream_msg(task_id, line, is_err)

        ok, msg = deployment_core.start_robot_processes(_cb)
        push_stream_msg(task_id, f"__TASK_DONE__:{ok}\n", False)

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route("/api/robot/stop_processes", methods=["POST"])
@app.route("/api/robot/stop_process", methods=["POST"])
def stop_robot_processes_route():
    data = request.get_json(silent=True) or {}
    robot_ip = data.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_processes("stop", robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    ok, msg = deployment_core.stop_robot_processes()
    return jsonify({"success": ok, "msg": msg})




# ==========================================
# 5. 机器码与 License 管理 API
# ==========================================
@app.route("/api/license/status", methods=["GET"])
def get_license_status():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_license_status(robot_ip=robot_ip)
        if http_res.get("connected"):
            return jsonify(http_res)
    if not ssh_manager.is_connected():
        return jsonify({
            "connected": False,
            "has_license": False,
            "license_valid": False,
            "msg": "未连接至机器人",
            "license_data": {}
        })
    res = license_service.check_remote_license_status()
    return jsonify(res)


@app.route("/api/machine_id", methods=["GET"])
def get_machine_id():
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_machine_id(robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    res = deployment_core.read_machine_id()
    return jsonify(res)


@app.route("/api/license/parse_and_verify", methods=["POST"])
def verify_license():
    data = request.json or {}
    content_str = data.get("content", "")
    curr_mid = data.get("current_machine_id", "")

    if "file" in request.files:
        f = request.files["file"]
        content_str = f.read().decode("utf-8", errors="ignore")

    parsed = license_service.parse_license_content(content_str)
    if not parsed.get("success"):
        logging.error(f"[API License 校验失败] {parsed.get('msg')}")
        return jsonify(parsed)

    verified = license_service.verify_license(parsed["data"], curr_mid)
    if not verified.get("is_match"):
        logging.error(f"[API License 比对未通过] {verified.get('msg')} (实机: {curr_mid} vs 授权: {verified.get('license_machine_id')})")
    else:
        logging.info(f"[API License 比对通过] 授权有效，客户: {verified.get('customer')}, 舞蹈: {verified.get('dance_count')} 支")

    return jsonify({
        "success": True,
        "parsed": parsed["data"],
        "verification": verified
    })


@app.route("/api/license/deploy", methods=["POST"])
def deploy_license():
    data = request.json or {}
    content_str = data.get("content", "")
    robot_ip = data.get("robot_ip", "")
    if "file" in request.files:
        f = request.files["file"]
        content_str = f.read().decode("utf-8", errors="ignore")

    if not content_str.strip():
        return jsonify({"success": False, "msg": "License 内容为空"})

    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.deploy_license(content_str, robot_ip=robot_ip)
        if _should_return_http_result(http_res):
            return jsonify(http_res)
    res = license_service.deploy_license_to_robot(content_str)
    return jsonify(res)


# ==========================================
# 6. 舞蹈更新与热重启 API
# ==========================================
@app.route("/api/dance/update", methods=["POST"])
def update_dance():
    task_id = f"dance_update_{int(time.time())}"
    q = _create_stream_queue(task_id)

    dest_path = request.form.get("dest_path", "/secure/config_vsis").strip() if request.form else "/secure/config_vsis"
    local_path = ""

    # 1. 检查是否有上传的 .zip 文件或文件夹多文件
    temp_zip_path = None
    upload_file = request.files.get("zip_file") or request.files.get("file") or request.files.get("vsis_file")
    folder_files = request.files.getlist("files")

    temp_dir = _get_temp_uploads_dir()
    os.makedirs(temp_dir, exist_ok=True)

    if upload_file and upload_file.filename:
        if upload_file.filename.lower().endswith(".zip"):
            temp_zip_path = os.path.join(temp_dir, upload_file.filename)
            upload_file.save(temp_zip_path)
        else:
            # 单个非 zip 文件（如单个 .vsis），打包成 zip
            temp_zip_path = os.path.join(temp_dir, f"{os.path.splitext(upload_file.filename)[0]}.zip")
            with zipfile.ZipFile(temp_zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(upload_file.filename, upload_file.read())
    elif folder_files and len(folder_files) > 0:
        # 拖拽或选择的整个动作文件夹（包含多个文件）
        paths_list = request.form.getlist("paths")
        temp_zip_path = os.path.join(temp_dir, f"dance_folder_{int(time.time())}.zip")
        with zipfile.ZipFile(temp_zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for idx, f in enumerate(folder_files):
                if f and f.filename:
                    rel_path = paths_list[idx] if (idx < len(paths_list) and paths_list[idx]) else f.filename
                    rel_path = rel_path.replace("\\", "/").lstrip("/")
                    # 去除多余的顶层包装文件夹名（若有），直接放置模型与配置文件
                    parts = rel_path.split("/")
                    if len(parts) > 1 and parts[0] in ("config_vsis", "mimic_exp2", "mimic", "dances", "secure"):
                        rel_path = "/".join(parts[1:])
                    zf.writestr(rel_path, f.read())
    elif request.is_json:
        data = request.json or {}
        local_path = data.get("local_path", "").strip()
    elif request.form:
        local_path = request.form.get("local_path", "").strip()

    if not temp_zip_path and local_path and os.path.exists(local_path):
        if os.path.isdir(local_path):
            temp_zip_path = os.path.join(temp_dir, f"dance_folder_{int(time.time())}.zip")
            with zipfile.ZipFile(temp_zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                for root_dir, _, files in os.walk(local_path):
                    for f in files:
                        abs_f = os.path.join(root_dir, f)
                        rel_path = os.path.relpath(abs_f, local_path).replace("\\", "/")
                        parts = rel_path.split("/")
                        if len(parts) > 1 and parts[0] in ("config_vsis", "mimic_exp2", "mimic", "dances", "secure"):
                            rel_path = "/".join(parts[1:])
                        zf.write(abs_f, rel_path)
        else:
            temp_zip_path = local_path

    if not temp_zip_path or not os.path.exists(temp_zip_path):
        return jsonify({"success": False, "msg": "未检测到上传的动作压缩包或动作文件夹，请选择文件后重试"})



    def _worker():
        def _cb(line, is_err=False):
            push_stream_msg(task_id, line, is_err)

        try:
            if http_lower_bridge.active_robot_ip:
                _cb(f"[HTTP STEP 1/2] 通过 Wi-Fi HTTP 上传并解压动作包 [{os.path.basename(temp_zip_path)}] ...\n", False)
                http_dp = http_lower_bridge.deploy_dance_zip(temp_zip_path)
                if http_dp.get("ok"):
                    _cb(f"[HTTP STEP 2/2] {http_dp.get('msg', '动作包已部署')}，正在通过 HTTP 重启机载进程...\n", False)
                    http_lower_bridge.control_processes("restart")
                    _cb("[SUCCESS] 舞蹈动作包已通过 Wi-Fi HTTP 部署完成！\n", False)
                    push_stream_msg(task_id, "__TASK_DONE__:True\n", False)
                    return
                _cb(f"[WARN] Wi-Fi HTTP 部署失败 ({http_dp.get('msg')})，尝试回退检查...\n", True)
            if not ssh_manager.is_connected():
                _cb("[ERROR] 未绑定无线 Wi-Fi HTTP 目标 IP 且未连接 SSH！\n", True)
                push_stream_msg(task_id, "__TASK_DONE__:False\n", False)
                return

            _cb(f"[STEP 1/2] 开始导入舞蹈动作包 [{os.path.basename(temp_zip_path)}] ...\n", False)

            # 1. 解压并覆盖至目标目录 /secure/config_vsis
            ok_zip, msg_zip = dance_updater.deploy_zip_package(temp_zip_path, _cb, dest_path=dest_path)
            if not ok_zip:
                _cb(f"[ERROR] 动作包部署失败: {msg_zip}\n", True)
                push_stream_msg(task_id, "__TASK_DONE__:False\n", False)
                return

            # 2. 自动热重启机载进程
            _cb("[STEP 2/2] 正在自动热重启机载运控与跳舞进程使新配置生效...\n", False)
            ok_restart = dance_updater.restart_control_processes(_cb)
            if ok_restart:
                _cb("[SUCCESS] 舞蹈动作压缩包导入、解压覆盖与跳舞程序自动热重启已完成！\n", False)
                _cb("[READY] 新舞蹈动作已就绪，可随时在群控页面下发测试。\n", False)
                push_stream_msg(task_id, "__TASK_DONE__:True\n", False)
            else:
                _cb("[WARN] 机载进程重启遇到异常，请在【舞蹈与镜像管理】页面检查运行状态。\n", True)
                push_stream_msg(task_id, "__TASK_DONE__:False\n", False)

        except Exception as e:
            _cb(f"[ERROR] 执行异常: {str(e)}\n", True)
            push_stream_msg(task_id, "__TASK_DONE__:False\n", False)
        finally:
            # 清理临时上传的本地文件
            if temp_zip_path and "temp_uploads" in temp_zip_path and os.path.exists(temp_zip_path):
                try:
                    os.remove(temp_zip_path)
                except Exception:
                    pass

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "filename": os.path.basename(temp_zip_path)})



# 6. 机器人机载运控与通信程序控制 API (已在前文统一声明)



# ==========================================
# 7. 3D 舞蹈回放、模型解析与 preview 管理 API
# ==========================================
@app.route("/api/dance/list_3d", methods=["GET"])
def list_3d_dances():
    dances = preview_manager.list_all_dances()
    return jsonify({"success": True, "dances": dances})


@app.route("/api/dance/get_3d/<dance_id>", methods=["GET"])
def get_3d_dance(dance_id):
    data = preview_manager.get_dance_data(dance_id)
    return jsonify(data)


@app.route("/api/dance/upload_npz", methods=["POST"])
def upload_npz():
    if "file" not in request.files:
        return jsonify({"success": False, "msg": "未检测到上传文件"})
    f = request.files["file"]
    save_path = os.path.join(preview_manager.preview_dir, f.filename)
    f.save(save_path)
    dance_id = os.path.splitext(f.filename)[0]
    data = preview_manager.get_dance_data(dance_id)
    return jsonify(data)


@app.route("/api/dance/import_zip", methods=["POST"])
@app.route("/api/dance/import_file", methods=["POST"])
def import_dance_zip():
    """
    统一导入 3D 舞蹈动捕文件与机器人模型包 (支持 .zip 与 .npz)
    保存/解压至程序运行根目录 preview 文件夹，深度解析模型或动作轨迹并就绪 50fps 仿真播放
    """
    # 场景 1: 上传的文件对象
    if "file" in request.files:
        f = request.files["file"]
        if not f.filename:
            return jsonify({"success": False, "msg": "上传的文件名为空"})
        res = preview_manager.import_zip(f, filename=f.filename)
        return jsonify(res)

    # 场景 2: 本地绝对路径 (如 "E:\\myfile\\...\\g1_29dof_rubber_hand.zip" 或 ".npz")
    data = request.json if request.is_json else request.form.to_dict()
    data = data or {}
    path = data.get("path", "").strip().strip('"').strip("'")
    if not path:
        return jsonify({"success": False, "msg": "未提供文件或本地绝对路径"})

    res = preview_manager.import_zip(path)
    return jsonify(res)


@app.route("/api/dance/browse_zip", methods=["POST"])
@app.route("/api/dance/browse_file", methods=["POST"])
def browse_dance_zip():
    """打开本地文件选择器选取 .zip 或 .npz 舞蹈模型/动捕文件"""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        file_path = filedialog.askopenfilename(
            title="选择 3D 机器人模型包 (.zip) 或动作文件 (.npz)",
            filetypes=[
                ("动作或模型文件 (*.zip;*.npz)", "*.zip;*.npz;*.ZIP;*.NPZ"),
                ("ZIP 压缩包 (*.zip)", "*.zip;*.ZIP"),
                ("NPZ 动捕文件 (*.npz)", "*.npz;*.NPZ"),
                ("所有文件", "*.*")
            ]
        )
        root.destroy()
        if file_path:
            norm_path = os.path.normpath(file_path)
            return jsonify({"success": True, "file_path": norm_path, "filename": os.path.basename(norm_path)})
        return jsonify({"success": False, "msg": "用户取消了选择"})
    except Exception as e:
        return jsonify({"success": False, "msg": f"打开文件选择器异常: {str(e)}"})


@app.route("/api/dance/delete_3d/<dance_id>", methods=["DELETE", "POST"])
def delete_3d_dance(dance_id):
    res = preview_manager.delete_dance(dance_id)
    return jsonify(res)


# ==========================================
# 8. 实时日志与智能诊断 API
# ==========================================
@app.route("/api/logs", methods=["GET"])
def get_logs():
    log_type = request.args.get("type", "container")
    container_name = request.args.get("container", "").strip() or "vsis_g1"
    lines = int(request.args.get("lines", 200))
    robot_ip = request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.fetch_logs(
            log_type=log_type, lines=lines, container=container_name, robot_ip=robot_ip
        )
        if _should_return_http_result(http_res):
            if not http_res.get("ok") and not http_res.get("raw_text"):
                http_res["raw_text"] = http_res.get("msg") or "拉取日志失败"
            return jsonify(http_res)
    res = log_diagnostics.fetch_logs(log_type, container_name, lines)
    return jsonify(res)


# ==========================================
# 9.1 Windows 本机 CH341 串口驱动 API
# ==========================================
@app.route("/api/system/check_windows_ch341", methods=["GET"])
def check_windows_ch341():
    res = deployment_core.check_windows_ch341()
    return jsonify({"success": True, "data": res})


@app.route("/api/system/install_windows_ch341", methods=["POST"])
def install_windows_ch341():
    res = deployment_core.install_windows_ch341()
    return jsonify(res)


# ==========================================
# 9.2 LoRa 广播串口通信与自动检测 API
# ==========================================
@app.route("/api/serial/ports", methods=["GET"])
def get_serial_ports():
    ports = serial_manager.list_ports()
    return jsonify({"success": True, "ports": ports, "count": len(ports)})


@app.route("/api/serial/auto_connect", methods=["POST"])
def auto_connect_serial():
    data = request.json or {}
    baudrate = int(data.get("baudrate", 9600))
    res = serial_manager.auto_connect_best_port(baudrate=baudrate)
    return jsonify(res)


@app.route("/api/serial/connect", methods=["POST"])
def connect_serial():
    data = request.json or {}
    port_name = data.get("port", "")
    baudrate = int(data.get("baudrate", 9600))
    if not port_name:
        return jsonify({"success": False, "msg": "未指定串口名称"})
    res = serial_manager.connect_port(port_name, baudrate=baudrate)
    return jsonify(res)


@app.route("/api/fleet", methods=["GET", "POST"])
def manage_http_fleet():
    if request.method == "GET":
        from src.network.fleet_selection_store import get_fleet_selection_store
        store = get_fleet_selection_store()
        return jsonify({
            **http_lower_bridge.get_fleet(),
            "identity_conflicts": store.get_all_identity_conflicts(),
            "mapping_robot_id": store.get_mapping_robot_id(),
        })
    data = request.json or {}
    res = http_lower_bridge.save_fleet(data.get("robots", []), data.get("selected", []))
    return jsonify(res), (200 if res.get("success") else 400)


@app.route("/api/fleet/confirm_identity", methods=["POST"])
def confirm_fleet_identity():
    from src.network.fleet_selection_store import get_fleet_selection_store
    data = request.json or {}
    rid = str(data.get("robot_id") or data.get("target") or "").strip().upper()
    if not rid:
        return jsonify({"ok": False, "success": False, "msg": "缺少 robot_id"}), 400
    res = get_fleet_selection_store().confirm_rebind_identity(rid)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.route("/api/receipts", methods=["GET"])
def get_command_receipts():
    from src.protocol.receipt_bus import get_receipt_bus
    try:
        limit = max(1, min(2000, int(request.args.get("limit", 200))))
    except (ValueError, TypeError):
        limit = 200
    rid = str(request.args.get("robot_id", "")).strip().upper()
    lvl = str(request.args.get("level", "")).strip().upper()
    return jsonify({"success": True, "receipts": get_receipt_bus().recent(limit=limit, robot_id=rid, level=lvl)})


@app.route("/api/http/health", methods=["GET", "POST"])
def check_http_fleet_health():
    data = request.get_json(silent=True) if request.method == "POST" else {}
    data = data or {}
    if data.get("robot_ip"):
        res = http_lower_bridge.check_health(data["robot_ip"], data.get("port"))
        return jsonify({"success": res["ok"], **res})
    robots = data.get("robots") if isinstance(data.get("robots"), list) else None
    return jsonify(http_lower_bridge.check_fleet_health(robots))


@app.route("/api/http/probe", methods=["GET", "POST"])
def probe_http_motion():
    data = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    raw_port = data.get("port") or request.args.get("port", "")
    port = int(raw_port) if str(raw_port).isdigit() else None
    targets_map = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    return jsonify(http_lower_bridge.probe_motion(
        target=str(data.get("target") or request.args.get("target", "")),
        robot_ip=str(data.get("robot_ip") or request.args.get("robot_ip", "")),
        port=port,
        targets_map=targets_map,
    ))


@app.route("/api/http/scan_lan", methods=["POST"])
def scan_http_lan_robots():
    data = request.get_json(silent=True) or {}
    res = http_lower_bridge.scan_lan_http_robots(
        subnet=str(data.get("subnet", "")),
        port=data.get("port"),
    )
    return jsonify(res)


def _extract_teleop_meta(data: dict) -> dict:
    sess = str(data.get("teleop_session") or "").strip()
    try:
        seq = int(data.get("teleop_seq") or 0)
    except (ValueError, TypeError):
        seq = 0
    return {"teleop_session": sess, "teleop_seq": seq} if (sess and seq > 0) else {}


@app.route("/api/http/command", methods=["POST"])
def send_http_cmd():
    """纯 Wi-Fi 局域网 HTTP 运控指令下发（严禁回退串口）"""
    data = request.json or {}
    target = str(data.get("target", "")).strip()
    command = str(data.get("command", "")).strip()
    robot_ip = str(data.get("robot_ip", "")).strip()
    port = data.get("port")
    targets_map = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    exit_nav = bool(data.get("exit_nav", False))
    teleop_meta = _extract_teleop_meta(data)
    if not command:
        return jsonify({"success": False, "ok": False, "msg": "指令不能为空"})
    return jsonify(http_lower_bridge.send_command_multi(target, command, robot_ip=robot_ip, port=port, targets_map=targets_map, exit_nav=exit_nav, teleop_meta=teleop_meta))


@app.route("/api/http/state", methods=["GET"])
def get_http_control_state():
    return jsonify(http_lower_bridge.get_control_state(
        target=request.args.get("target", ""),
        robot_ip=request.args.get("robot_ip", ""),
        port=int(request.args["port"]) if request.args.get("port", "").isdigit() else None,
        sync=request.args.get("sync", "").lower() in ("1", "true", "yes"),
    ))


@app.route("/api/http/posture", methods=["POST"])
def send_http_posture():
    data = request.json or {}
    return jsonify(http_lower_bridge.send_posture(
        target=str(data.get("target", "")),
        posture=str(data.get("posture", "")),
        robot_ip=str(data.get("robot_ip", "")),
        port=data.get("port"),
        wait_ready=bool(data.get("wait_ready", False)),
    ))


@app.route("/api/http/velocity", methods=["POST"])
def send_http_velocity():
    data = request.json or {}
    payload = {k: data[k] for k in ("direction", "duration", "vx", "vy", "vyaw") if k in data}
    return jsonify(http_lower_bridge.send_velocity(
        target=str(data.get("target", "")),
        payload=payload,
        robot_ip=str(data.get("robot_ip", "")),
        port=data.get("port"),
    ))


@app.route("/api/http/dance", methods=["POST"])
def send_http_dance():
    data = request.json or {}
    return jsonify(http_lower_bridge.send_dance(
        target=str(data.get("target", "")),
        alias=str(data.get("alias", "") or data.get("dance", "")),
        robot_ip=str(data.get("robot_ip", "")),
        port=data.get("port"),
    ))


@app.route("/api/http/sync_action", methods=["POST"])
def send_http_sync_action():
    data = request.get_json(silent=True) or {}
    alias = str(data.get("alias") or data.get("action_id") or data.get("dance") or "").strip()
    if not alias:
        return jsonify({"ok": False, "success": False, "msg": "动作标识 alias 不能为空"}), 400
    tmap = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    return jsonify(http_lower_bridge.send_command_multi(
        target_str=str(data.get("target", "")),
        raw_command=f"DANCE,{alias}",
        robot_ip=str(data.get("robot_ip", "")),
        port=data.get("port"),
        targets_map=tmap,
    ))


@app.route("/api/http/clock_sync", methods=["GET"])
def get_http_clock_sync():
    force = request.args.get("force", "").lower() in ("1", "true", "yes")
    target = str(request.args.get("target", ""))
    return jsonify(http_lower_bridge.get_clock_sync_status(target_str=target, force=force))


@app.route("/api/http/stop", methods=["POST"])
def send_http_stop():
    data = request.json or {}
    tmap = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    return jsonify(http_lower_bridge.send_stop(
        target=str(data.get("target", "")),
        emergency=bool(data.get("emergency", False)),
        robot_ip=str(data.get("robot_ip", "")),
        port=data.get("port"),
        targets_map=tmap,
        teleop_meta=_extract_teleop_meta(data),
    ))


@app.route("/api/http/global_estop", methods=["POST"])
def send_http_global_estop():
    data = request.get_json(silent=True) or {}
    try:
        frames = max(1, min(10, int(data.get("frames", 3) or 3)))
    except (ValueError, TypeError):
        frames = 3
    return jsonify(http_lower_bridge.send_global_estop_all(frames=frames))


@app.route("/api/http/clear_estop", methods=["POST"])
def clear_http_estop():
    data = request.get_json(silent=True) or {}
    tmap = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    return jsonify(http_lower_bridge.clear_estop(target_str=str(data.get("target", "")), targets_map=tmap))


@app.route("/api/serial/send", methods=["POST"])
def send_serial_cmd():
    """已禁用串口群控回退：所有运动/控制指令必须走 Wi-Fi 局域网 HTTP。"""
    data = request.json or {}
    target = data.get("target", "ALL")
    command = data.get("command", "")
    robot_ip = data.get("robot_ip", "")
    if not command:
        return jsonify({"success": False, "msg": "指令不能为空"})
    if robot_ip or http_lower_bridge.robot_ip_map or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.send_command_multi(target, command, robot_ip=robot_ip)
        return jsonify(http_res), (200 if http_res.get("ok") else 503)
    return jsonify({
        "success": False,
        "ok": False,
        "msg": "串口已仅保留用于 LoRa Wi-Fi 配网；请先添加或扫描绑定机器人 Wi-Fi HTTP 地址",
    }), 400


@app.route("/api/http/bind_robot", methods=["POST"])
def bind_http_robot():
    data = request.json or {}
    res = http_lower_bridge.set_robot_endpoint(
        target_id=data.get("target_id", "A"),
        robot_ip=data.get("robot_ip", ""),
        port=data.get("port"),
    )
    return jsonify({"success": res["ok"], **res})


@app.route("/api/serial/disconnect", methods=["POST"])
def disconnect_serial():
    data = request.json or {}
    safety = bool(data.get("safety_stop", True))
    res = serial_manager.disconnect(safety_stop=safety)
    return jsonify(res)


@app.route("/api/serial/status", methods=["GET"])
def get_serial_status():
    status = serial_manager.get_status()
    return jsonify({"success": True, "data": status})


@app.route("/api/serial/messages", methods=["GET"])
def get_serial_messages():
    """获取最近由串口产生并接收到的实时 TX/RX 消息字符串"""
    since = float(request.args.get("since", 0.0))
    msgs = serial_manager.get_recent_messages(since_ts=since)
    return jsonify({"success": True, "messages": msgs, "count": len(msgs)})


@app.route("/api/http/dance_list", methods=["GET", "POST"])
def get_http_dance_list():
    """纯 Wi-Fi 局域网 HTTP 动作列表拉取（严禁回退串口）"""
    data = request.get_json(silent=True) if request.method == "POST" else {}
    data = data or {}
    target = str(data.get("target", "") or request.args.get("target", ""))
    robot_ip = str(data.get("robot_ip", "") or request.args.get("robot_ip", ""))
    targets_map = data.get("targets_map") if isinstance(data.get("targets_map"), dict) else None
    res = http_lower_bridge.fetch_dance_list_multi(target_str=target, robot_ip=robot_ip, targets_map=targets_map)
    return jsonify(res)


@app.route("/api/http/teleop_config", methods=["GET"])
def get_http_teleop_config():
    """返回主页与遥控建图共用的 G1 双轨 5Hz 键盘映射配置"""
    from src.protocol.teleop_control import get_teleop_config_dict

    return jsonify({"success": True, **get_teleop_config_dict()})


@app.route("/api/serial/dance_list", methods=["GET", "POST"])
def get_serial_dance_list():
    """兼容旧路径：优先 Wi-Fi HTTP，保留单元测试兼容"""
    data = request.get_json(silent=True) if request.method == "POST" else {}
    robot_ip = (data or {}).get("robot_ip", "") or request.args.get("robot_ip", "")
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.fetch_dance_list(robot_ip=robot_ip)
        if http_res.get("ok") and http_res.get("groups"):
            return jsonify(http_res)
    res = serial_manager.get_dance_list()
    return jsonify(res)


@app.route("/api/serial/refresh_dance_list", methods=["POST"])
def refresh_serial_dance_list():
    """纯 Wi-Fi HTTP 刷新动作列表（严禁回退串口发送 GETDANCELIST）。"""
    data = request.get_json(silent=True) or {}
    robot_ip = data.get("robot_ip", "")
    http_res = http_lower_bridge.fetch_dance_list(robot_ip=robot_ip)
    if http_res.get("ok") and http_res.get("groups"):
        serial_manager.latest_dance_list_parsed = http_res["groups"]
        serial_manager.latest_dance_list_raw = http_res.get("raw", "")
        return jsonify(http_res)
    return jsonify({
        "success": False,
        "ok": False,
        "groups": [],
        "total_count": 0,
        "msg": http_res.get("msg") or "未配置或无法连接机器人 Wi-Fi HTTP 服务（串口不承载动作同步）",
    }), 503


@app.route("/api/serial/parse_dances", methods=["POST"])
def parse_dances_api():
    """解析传入的 YAML 舞蹈配置字符串并返回标准结构化数据"""
    data = request.get_json(silent=True) or {}
    raw_text = data.get("content", "").strip()
    if not raw_text:
        return jsonify({"success": False, "msg": "内容为空", "groups": []})
    
    from backend.serial_manager import parse_dance_map_yaml
    groups = parse_dance_map_yaml(raw_text)
    total_count = sum(len(g.get("items", [])) for g in groups)
    
    # 缓存解析结果
    serial_manager.latest_dance_list_raw = raw_text
    serial_manager.latest_dance_list_parsed = groups
    
    return jsonify({
        "success": True,
        "groups": groups,
        "total_count": total_count,
        "raw": raw_text
    })



# ==========================================
# 10. SSE 流式任务执行输出
# ==========================================
@app.route("/api/stream/<task_id>")
def stream_events(task_id):
    with _stream_lock:
        q = stream_queues.get(task_id)
    if q is None:
        return Response("Task not found", status=404)

    def event_stream():
        try:
            while True:
                try:
                    msg = q.get(timeout=30.0)
                    text = msg["text"]
                    is_err = msg["is_err"]
                    yield f"data: {json.dumps({'text': text, 'is_err': is_err})}\n\n"
                    if "__TASK_DONE__" in text:
                        break
                except queue.Empty:
                    yield f"data: {json.dumps({'text': '', 'ping': True})}\n\n"
        finally:
            # R-7: 正常结束或客户端断开（GeneratorExit）都必须清理队列，消除断连后的孤儿队列内存滞留
            with _stream_lock:
                stream_queues.pop(task_id, None)
                _stream_created_at.pop(task_id, None)

    return Response(event_stream(), mimetype="text/event-stream")


# ==========================================
# 11. 舞台编导 Studio 控制台唤起接口
# ==========================================
@app.route("/api/system/open-studio", methods=["POST"])
def open_studio_route():
    try:
        from src.services.studio_launcher import launch_studio_window
        payload = request.get_json(silent=True) or {}
        initial_page = str(payload.get("page", "choreography"))
        success, msg = launch_studio_window(initial_page=initial_page)
        return jsonify({"success": success, "msg": msg})
    except Exception as e:
        logger.error(f"唤起舞台编导失败: {e}", exc_info=True)
        return jsonify({"success": False, "msg": f"启动失败: {e}"}), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8088, debug=False)

