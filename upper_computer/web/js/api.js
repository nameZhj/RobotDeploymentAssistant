/**
 * VSISLAB 部署助手 前端 API 通信模块
 */
const API = {
  baseUrl: '',
  _silentEndpoints: [
    '/api/status',
    '/api/http/health',
    '/api/fleet',
    '/api/startup_check',
    '/api/license/status',
    '/api/http/dance_list',
    '/api/http/targets',
    '/api/logs',
    '/api/images/upload_progress',
    '/api/network/auto_status',
    '/api/serial/status',
    '/api/serial/messages',
    '/api/robot/process_status',
    '/api/http/teleop_config'
  ],
  _blockingState: { seq: 0, tokens: new Map(), tickTimer: null },

  _ensureProgressOverlay() {
    let el = document.getElementById('global-blocking-progress');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'global-blocking-progress';
    el.className = 'global-blocking-overlay hidden';
    el.innerHTML =
      '<div class="global-blocking-card">' +
      '  <div class="global-blocking-title">正在处理</div>' +
      '  <div class="global-blocking-msg" id="global-blocking-msg">正在与设备通信...</div>' +
      '  <div class="global-blocking-bar"><div class="global-blocking-bar-inner"></div></div>' +
      '  <div class="global-blocking-elapsed" id="global-blocking-elapsed">已等待 0.5s</div>' +
      '</div>';
    document.body.appendChild(el);
    return el;
  },

  _refreshBlockingOverlay() {
    const st = this._blockingState;
    let activeEntry = null;
    st.tokens.forEach((v) => {
      if (v.shown && (!activeEntry || v.startMs < activeEntry.startMs)) activeEntry = v;
    });
    const el = document.getElementById('global-blocking-progress');
    if (!activeEntry) {
      if (el) el.classList.add('hidden');
      if (st.tickTimer) { clearInterval(st.tickTimer); st.tickTimer = null; }
      return;
    }
    const overlay = this._ensureProgressOverlay();
    const msgEl = document.getElementById('global-blocking-msg');
    const elpEl = document.getElementById('global-blocking-elapsed');
    if (msgEl) msgEl.textContent = activeEntry.label;
    if (elpEl) {
      const sec = Math.max(0.5, (Date.now() - activeEntry.startMs) / 1000);
      elpEl.textContent = `已等待 ${sec.toFixed(1)}s`;
    }
    overlay.classList.remove('hidden');
    if (!st.tickTimer) {
      st.tickTimer = setInterval(() => this._refreshBlockingOverlay(), 100);
    }
  },

  _beginBlocking(endpoint, label = '') {
    const clean = String(endpoint || '');
    if (this._silentEndpoints.some((p) => clean.startsWith(p))) return null;
    const id = ++this._blockingState.seq;
    const rec = {
      label: label || '正在与设备通信...',
      startMs: Date.now(),
      shown: false,
      timer: null
    };
    rec.timer = setTimeout(() => {
      if (this._blockingState.tokens.has(id)) {
        rec.shown = true;
        this._refreshBlockingOverlay();
      }
    }, 500);
    this._blockingState.tokens.set(id, rec);
    return id;
  },

  _endBlocking(tokenId) {
    if (tokenId === null || tokenId === undefined) return;
    const rec = this._blockingState.tokens.get(tokenId);
    if (!rec) return;
    if (rec.timer) clearTimeout(rec.timer);
    this._blockingState.tokens.delete(tokenId);
    this._refreshBlockingOverlay();
  },

  async request(endpoint, options = {}) {
    const url = `${this.baseUrl}${endpoint}`;
    const { silent, blockingLabel, ...fetchOpts } = options || {};
    const token = silent ? null : this._beginBlocking(endpoint, blockingLabel);
    try {
      const headers = { ...(fetchOpts.headers || {}) };
      if (fetchOpts.body && !headers['Content-Type'] && typeof fetchOpts.body === 'string') {
        headers['Content-Type'] = 'application/json';
      }

      const resp = await fetch(url, {
        headers,
        ...fetchOpts
      });
      if (!resp.ok) {
        let errMsg = `HTTP ${resp.status}: ${resp.statusText}`;
        try {
          const errData = await resp.json();
          if (errData && (errData.msg || errData.message)) {
            errMsg = errData.msg || errData.message;
          }
        } catch (_) { }
        throw new Error(errMsg);
      }
      return await resp.json();
    } catch (err) {
      console.error(`API Error on ${endpoint}:`, err);
      throw err;
    } finally {
      this._endBlocking(token);
    }
  },

  // 1. 连接状态与启动自检
  getStatus() {
    return this.request('/api/status');
  },

  startupCheck() {
    return this.request('/api/startup_check');
  },

  connect(credentials) {
    return this.request('/api/connect', {
      method: 'POST',
      body: JSON.stringify(credentials)
    });
  },

  disconnect() {
    return this.request('/api/disconnect', { method: 'POST' });
  },

  // 2. 网络扫描与网卡配置
  getInterfaces() {
    return this.request('/api/network/interfaces');
  },

  // W-8: 后端 /api/network/auto_connect 只消费 force_nic（app.py auto_detect_and_connect_api），
  // nic_name/target_ip 会被静默忽略，故前端不再发送这两个参数，改由调用方给出反馈。
  autoConnect(forceNic = true) {
    return this.request('/api/network/auto_connect', {
      method: 'POST',
      body: JSON.stringify({ force_nic: forceNic })
    });
  },

  getAutoNetworkStatus() {
    return this.request('/api/network/auto_status');
  },

  configureNic(nicName, ip = '192.168.123.200') {
    return this.request('/api/network/configure_nic', {
      method: 'POST',
      body: JSON.stringify({ nic_name: nicName, ip })
    });
  },

  restoreDhcp(nicName) {
    return this.request('/api/network/restore_dhcp', {
      method: 'POST',
      body: JSON.stringify({ nic_name: nicName })
    });
  },

  scanNetwork(subnet = '192.168.123.') {
    return this.request('/api/network/scan', {
      method: 'POST',
      body: JSON.stringify({ subnet })
    });
  },

  wifiTransportStatus(ifname = 'wlan0') {
    return this.request(`/api/wifi/transport_status?ifname=${encodeURIComponent(ifname)}`);
  },

  wifiProbe(ifname = 'wlan0') {
    return this.request('/api/wifi/probe', {
      method: 'POST',
      body: JSON.stringify({ ifname })
    });
  },

  wifiScan(ifname = 'wlan0', rescan = 'yes') {
    return this.request('/api/wifi/scan', {
      method: 'POST',
      cache: 'no-store',
      blockingLabel: '正在扫描机器人周围 Wi-Fi 热点...',
      body: JSON.stringify({ ifname, rescan })
    });
  },

  wifiConnect(ssid, password = '', ifname = 'wlan0', ipv4 = null) {
    const payload = { ssid, password, ifname };
    if (ipv4 && typeof ipv4 === 'object') payload.ipv4 = ipv4;
    return this.request('/api/wifi/connect', {
      method: 'POST',
      body: JSON.stringify(payload)
    });
  },

  wifiSetIpv4(payload) {
    return this.request('/api/wifi/ipv4', {
      method: 'POST',
      body: JSON.stringify(payload)
    });
  },

  // 3. 环境预检与修复
  getPrecheck() {
    return this.request('/api/precheck');
  },

  fixCh341() {
    return this.request('/api/fix/ch341', { method: 'POST' });
  },

  fixDocker() {
    return this.request('/api/fix/docker', { method: 'POST' });
  },

  // 4. 镜像管理与容器启动
  listImages() {
    return this.request('/api/images/list');
  },

  listContainers() {
    return this.request('/api/containers/list');
  },

  async uploadImage(data) {
    if (data instanceof FormData) {
      const tk = this._beginBlocking('/api/images/upload', '正在上传镜像至下位机，请稍候...');
      try {
        const res = await fetch('/api/images/upload', { method: 'POST', body: data });
        return await res.json();
      } finally { this._endBlocking(tk); }
    }
    return this.request('/api/images/upload', { method: 'POST', body: JSON.stringify(data) });
  },

  selectFile() {
    return this.request('/api/system/select_file', { method: 'POST' });
  },

  selectFolder() {
    return this.request('/api/system/select_folder', { method: 'POST' });
  },


  cancelUpload() {
    return this.request('/api/images/cancel_upload', { method: 'POST' });
  },

  getUploadProgress() {
    return this.request('/api/images/upload_progress');
  },

  loadImage(remoteTarPath) {
    return this.request('/api/images/load', {
      method: 'POST',
      body: JSON.stringify({ remote_tar_path: remoteTarPath })
    });
  },

  getContainerStatus() {
    return this.request('/api/container/status');
  },

  startContainer(imageName) {
    return this.request('/api/container/start', {
      method: 'POST',
      body: JSON.stringify({ image_name: imageName })
    });
  },

  stopContainer(containerName) {
    return this.request('/api/container/stop', {
      method: 'POST',
      body: JSON.stringify({ container_name: containerName })
    });
  },

  restartContainer(containerName = 'vsis_g1') {
    return this.request('/api/container/restart', {
      method: 'POST',
      body: JSON.stringify({ container_name: containerName })
    });
  },

  configAutostart(robotId = 'A') {
    return this.request('/api/container/autostart', {
      method: 'POST',
      body: JSON.stringify({ robot_id: robotId })
    });
  },

  ensureAutostartAndStart(robotIp = '') {
    return this.request('/api/container/ensure_autostart_and_start', {
      method: 'POST',
      silent: true,
      body: JSON.stringify(robotIp ? { robot_ip: robotIp } : {})
    });
  },

  checkRobotEnv() {
    return this.request('/api/robot/check_env', {
      method: 'POST'
    });
  },


  // 5. 机器码与 License
  getLicenseStatus() {
    return this.request('/api/license/status');
  },

  getMachineId() {
    return this.request('/api/machine_id');
  },

  verifyLicense(content, currentMachineId = '') {
    return this.request('/api/license/parse_and_verify', {
      method: 'POST',
      body: JSON.stringify({ content, current_machine_id: currentMachineId })
    });
  },

  deployLicense(content) {
    return this.request('/api/license/deploy', {
      method: 'POST',
      body: JSON.stringify({ content })
    });
  },

  // 6. 舞蹈更新与热重启
  async updateDance(formData) {
    const tk = this._beginBlocking('/api/dance/update', '正在上传舞蹈更新包，请稍候...');
    try {
      const res = await fetch('/api/dance/update', { method: 'POST', body: formData });
      return await res.json();
    } finally { this._endBlocking(tk); }
  },

  restartDanceProcesses() {
    return this.request('/api/robot/start_processes', { method: 'POST' });
  },

  getRobotProcessStatus() {
    return this.request('/api/robot/process_status');
  },

  startRobotProcesses() {
    return this.request('/api/robot/start_processes', { method: 'POST' });
  },

  stopRobotProcesses() {
    return this.request('/api/robot/stop_processes', { method: 'POST' });
  },

  // 7. 3D 舞蹈回放
  list3dDances() {
    return this.request('/api/dance/list_3d');
  },

  get3dDance(danceId) {
    return this.request(`/api/dance/get_3d/${danceId}`);
  },

  async uploadNpz(formData) {
    const tk = this._beginBlocking('/api/dance/upload_npz', '正在导入 NPZ 舞蹈，请稍候...');
    try {
      const res = await fetch('/api/dance/upload_npz', { method: 'POST', body: formData });
      return await res.json();
    } finally { this._endBlocking(tk); }
  },

  async importDanceZip(data) {
    if (data instanceof FormData) {
      const tk = this._beginBlocking('/api/dance/import_zip', '正在上传并解析动作包，请稍候...');
      try {
        const res = await fetch('/api/dance/import_zip', { method: 'POST', body: data });
        return await res.json();
      } finally { this._endBlocking(tk); }
    }
    return this.request('/api/dance/import_zip', {
      method: 'POST',
      body: JSON.stringify(data)
    });
  },

  importDanceFile(data) {
    return this.importDanceZip(data);
  },

  browseDanceZip() {
    return this.request('/api/dance/browse_zip', {
      method: 'POST'
    });
  },

  browseDanceFile() {
    return this.browseDanceZip();
  },

  delete3dDance(danceId) {
    return this.request(`/api/dance/delete_3d/${danceId}`, {
      method: 'POST'
    });
  },

  // 8. 日志与诊断
  getLogs(type = 'container', lines = 200, container = '') {
    const params = new URLSearchParams({ type, lines });
    if (container) params.append('container', container);
    return this.request(`/api/logs?${params.toString()}`);
  },


  // 9.1 Windows 本机 CH341 驱动
  checkWindowsCh341() {
    return this.request('/api/system/check_windows_ch341');
  },

  installWindowsCh341() {
    return this.request('/api/system/install_windows_ch341', {
      method: 'POST'
    });
  },

  // 11. LoRa 广播串口与群控 API
  getSerialPorts() {
    return this.request('/api/serial/ports');
  },

  autoConnectSerial(baudrate = 9600) {
    return this.request('/api/serial/auto_connect', {
      method: 'POST',
      body: JSON.stringify({ baudrate })
    });
  },

  connectSerial(portName, baudrate = 9600) {
    return this.request('/api/serial/connect', {
      method: 'POST',
      body: JSON.stringify({ port: portName, baudrate })
    });
  },

  sendSerialCmd(target, command) {
    return this.request('/api/serial/send', {
      method: 'POST',
      body: JSON.stringify({ target, command })
    });
  },

  disconnectSerial(safetyStop = true) {
    return this.request('/api/serial/disconnect', {
      method: 'POST',
      body: JSON.stringify({ safety_stop: safetyStop })
    });
  },

  getSerialStatus() {
    return this.request('/api/serial/status');
  },

  getSerialMessages(since = 0) {
    return this.request(`/api/serial/messages?since=${since}`);
  },

  // W-8: 后端 /api/serial/dance_list 不消费 target/refresh（app.py get_serial_dance_list），停止发送。
  getSerialDanceList() {
    return this.request('/api/serial/dance_list');
  },

  // W-8: 后端 /api/serial/refresh_dance_list 不消费 timeout/target（app.py refresh_serial_dance_list），停止发送。
  refreshSerialDanceList() {
    return this.request('/api/serial/refresh_dance_list', {
      method: 'POST',
      body: JSON.stringify({})
    });
  },

  // W-8: 后端 /api/serial/parse_dances 只消费 content（app.py parse_dances_api），停止发送 target。
  parseSerialDances(yamlContent) {
    return this.request('/api/serial/parse_dances', {
      method: 'POST',
      body: JSON.stringify({ content: yamlContent })
    });
  },

  // 10. Wi-Fi 局域网 HTTP 群控与机队管理 API（所有非 Wi-Fi 配网业务均走此通道）
  bindHttpRobot(targetId, robotIp, port = 8090) {
    return this.request('/api/http/bind_robot', {
      method: 'POST',
      body: JSON.stringify({ target_id: targetId, robot_ip: robotIp, port })
    });
  },

  sendHttpCommand(target, command, robotIp = '', port = null, targetsMap = null, silent = false, exitNav = false, teleopMeta = null) {
    return this.request('/api/http/command', {
      method: 'POST',
      silent: !!silent,
      body: JSON.stringify({ target, command, robot_ip: robotIp, port, targets_map: targetsMap, exit_nav: !!exitNav, ...(teleopMeta || {}) })
    });
  },

  // W-10: 急停/停止改走结构化端点 /api/http/stop（emergency 标志位），不再用自由文本 'STOP' 指令。
  stopHttpRobot(target, emergency = false, robotIp = '', port = null, silent = false, teleopMeta = null) {
    return this.request('/api/http/stop', {
      method: 'POST',
      silent: !!silent,
      body: JSON.stringify({ target, emergency, robot_ip: robotIp, port, ...(teleopMeta || {}) })
    });
  },

  triggerGlobalEstop() {
    return this.request('/api/http/global_estop', {
      method: 'POST',
      body: JSON.stringify({ frames: 3 })
    });
  },

  clearHttpEstop(target = '', targetsMap = null) {
    return this.request('/api/http/clear_estop', {
      method: 'POST',
      body: JSON.stringify({ target, targets_map: targetsMap })
    });
  },

  confirmRobotIdentity(robotId) {
    return this.request('/api/fleet/confirm_identity', {
      method: 'POST',
      body: JSON.stringify({ robot_id: robotId })
    });
  },

  getHttpDanceList(target = '', targetsMap = null) {
    return this.request('/api/http/dance_list', {
      method: 'POST',
      body: JSON.stringify({ target, targets_map: targetsMap })
    });
  },

  getTeleopConfig() {
    return this.request('/api/http/teleop_config');
  },

  checkHttpHealth(robots = null) {
    return this.request('/api/http/health', {
      method: 'POST',
      body: JSON.stringify(robots ? { robots } : {})
    });
  },

  scanLanHttpRobots(subnet = '', port = 8090) {
    return this.request('/api/http/scan_lan', {
      method: 'POST',
      body: JSON.stringify({ subnet, port })
    });
  },

  probeHttpMotion(target = '', targetsMap = null, robotIp = '', port = null) {
    return this.request('/api/http/probe', {
      method: 'POST',
      body: JSON.stringify({ target, targets_map: targetsMap, robot_ip: robotIp, port })
    });
  },

  getHttpControlState(target = '', sync = false, robotIp = '', port = null) {
    const qs = new URLSearchParams({ target });
    if (sync) qs.set('sync', '1');
    if (robotIp) qs.set('robot_ip', robotIp);
    if (port) qs.set('port', String(port));
    return this.request(`/api/http/state?${qs.toString()}`);
  },

  configureLoraWifi(payload) {
    return this.request('/api/wifi/lora_config', {
      method: 'POST',
      body: JSON.stringify(payload)
    });
  },

  getFleet() {
    return this.request('/api/fleet');
  },

  saveFleet(robots = [], selected = []) {
    return this.request('/api/fleet', {
      method: 'POST',
      body: JSON.stringify({ robots, selected })
    });
  },

  // 11. SSE 任务日志流监听
  listenStream(taskId, onMessage, onComplete, onError) {
    const es = new EventSource(`/api/stream/${taskId}`);
    es.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.ping) return;
        if (data.text) {
          if (data.text.includes('__TASK_DONE__')) {
            const isOk = data.text.includes('__TASK_DONE__:True') || data.text.includes('__TASK_DONE__:true');
            es.close();
            if (onComplete) onComplete(isOk);
            return;
          }
          if (onMessage) onMessage(data.text, data.is_err);
        }
      } catch (err) {
        console.error('SSE JSON parse error:', err);
      }
    };
    es.onerror = (err) => {
      console.error('SSE Error:', err);
      es.close();
      if (onError) onError(err);
    };
    return es;
  }
};

// 全局 HTML 转义工具（W-6: 所有将服务端/外部数据插入 innerHTML 的位置必须先经此转义）
function escapeHtml(value) {
  if (value === undefined || value === null) return '';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
window.escapeHtml = escapeHtml;

// 全局通用安全剪贴板复制工具
function copyToClipboard(text, notifyText = '已复制到剪贴板！') {
  if (!text && text !== 0) return;
  const str = String(text);

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(str).then(() => {
      showToast(`${notifyText}`, 'success', 2000, false);
    }).catch(() => fallbackCopy(str, notifyText));
  } else {
    fallbackCopy(str, notifyText);
  }

  function fallbackCopy(val, notice) {
    const ta = document.createElement('textarea');
    ta.value = val;
    ta.style.position = 'fixed';
    ta.style.top = '-9999px';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try {
      document.execCommand('copy');
      showToast(`${notice}`, 'success', 2000, false);
    } catch (e) {
      showToast('复制失败，请手动选择复制', 'error');
    }
    document.body.removeChild(ta);
  }
}

// UI 弹窗通知 (支持一键复制错误与日志信息)
function showToast(msg, type = 'info', duration = 3500, showCopyBtn = true) {
  // 仅显示失败/警告类的提示，屏蔽成功与常规信息提示（保留复制成功的特定提示避免复制无反馈，如果不需要也可全屏蔽）
  if ((type === 'success' || type === 'info') && !msg.includes('复制')) {
    return;
  }

  const container = document.getElementById('toast-container');
  if (!container) return;

  const toast = document.createElement('div');
  toast.className = `toast ${type}`;

  // W-6: 改为 DOM 构建 + textContent，消息内容（常含服务端返回文本）不再经 innerHTML 插入，
  // 同时消除原 onclick 属性内 JSON.stringify 的属性注入面。
  const body = document.createElement('div');
  body.className = 'toast-msg-body';
  const msgSpan = document.createElement('span');
  msgSpan.textContent = msg;
  body.appendChild(msgSpan);
  toast.appendChild(body);

  if (showCopyBtn && (type === 'error' || type === 'warning' || (typeof msg === 'string' && msg.length > 25))) {
    const copyBtn = document.createElement('button');
    copyBtn.className = 'toast-copy-btn';
    copyBtn.title = '复制此消息';
    copyBtn.textContent = '复制';
    copyBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      copyToClipboard(String(msg), '消息内容已复制');
    });
    toast.appendChild(copyBtn);
  }
  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = '0';
    toast.style.transform = 'translateX(100%)';
    toast.style.transition = 'all 0.3s';
    setTimeout(() => toast.remove(), 300);
  }, duration);
}

/**
 * 全局公共校验：验证 Robot ID 格式、安全性与有效性
 * 规范要求：
 * 1. 不能为空，去除首尾空白后转大写
 * 2. 长度 1~20 位
 * 3. 仅允许字母 (A-Z)、数字 (0-9)、下划线 (_) 和短横线 (-)
 * 4. 严禁包含逗号 ','（群控多机分隔符）或竖线 '|'（通信协议指令分隔符）
 * 5. 严禁为保留广播关键字 'ALL'
 * 6. 严禁包含空格、引号、分号、反引号等任何危险注入字符
 * @param {string} rawId
 * @returns {{ valid: boolean, cleanId: string, error: string }}
 */
function validateRobotId(rawId) {
  if (rawId === undefined || rawId === null) {
    return { valid: false, cleanId: '', error: 'Robot ID 不能为空！请输入唯一寻址标识' };
  }
  const cleanId = String(rawId).trim().toUpperCase();
  if (!cleanId) {
    return { valid: false, cleanId: '', error: 'Robot ID 不能为空！请输入唯一寻址标识' };
  }
  if (cleanId === 'ALL') {
    return { valid: false, cleanId: '', error: 'ALL 不能作为单机 ID' };
  }
  if (cleanId.includes(',')) {
    return { valid: false, cleanId: '', error: 'Robot ID 不能包含逗号 \',\'' };
  }
  if (cleanId.includes('|')) {
    return { valid: false, cleanId: '', error: 'Robot ID 不能包含竖线 \'|\'' };
  }
  // 严格字符集白名单校验：只允许字母、数字、下划线、短横线，长度 1~20 位
  const validRegex = /^[A-Z0-9_-]{1,20}$/;
  if (!validRegex.test(cleanId)) {
    return {
      valid: false,
      cleanId: '',
      error: 'Robot ID 格式不合法！仅支持 1~20 位英文字母、数字、下划线(_)或短横线(-)，严禁包含空格或特殊字符。'
    };
  }
  return { valid: true, cleanId: cleanId, error: '' };
}

window.API = API;
window.validateRobotId = validateRobotId;
if (typeof API !== 'undefined') {
  API.validateRobotId = validateRobotId;
}

