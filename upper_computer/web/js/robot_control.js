/**
 * VSISLAB 机器人群控控制台 (纯 Wi-Fi 局域网 HTTP 通信模式)
 * 规范：
 * 1. 本页面及全部非无线配网业务均通过 Wi-Fi 局域网 HTTP (http://<IP>:<Port>/api/v1/...) 与下位机通信，不再使用串口；
 * 2. 支持单选、Ctrl+左键多选组合、全选，按各机器人绑定的局域网 IP 并发下发 HTTP 控制指令；
 * 3. 支持一键扫描当前 Wi-Fi 局域网中在线的下位机 HTTP 服务并自动加入编队；
 * 4. 动作列表通过 GET /api/v1/actions/list 实时从下位机拉取，多机编队自动求共有动作交集。
 */

const RobotControl = {
  // 受控机器人列表: [{ id: 'A', ip: '192.168.50.101', port: 8090 }]
  fleet: [],
  defaultPort: 8090,
  // 兼容旧代码读取 ID 数组
  get activeRobots() {
    return this.fleet.map(r => r.id);
  },

  // 当前选中的目标集合
  selectedTargets: new Set(),
  // 实时 HTTP 健康状态映射 { A: { online: true, latency_ms: 12.3, authority: 'FREE' } }
  healthMap: {},
  _notifiedNavFail: {},
  _notifiedOffline: {},

  // 双轨 5Hz 运控按键状态
  activeTranslationKeys: new Set(),
  activeRotationKeys: new Set(),
  movementTimer: null,
  healthPollTimer: null,
  _danceSyncDebounceTimer: null,
  _danceRequestId: 0,
  _selectionEditSeq: 0,
  _savingSelectionCount: 0,
  currentDanceGroups: [],

  ONE_SHOT_KEYS: { '1': 'STAND', '2': 'GAIT', 'Space': 'STOP' },
  TRANSLATION_KEYS: {
    'w': 'FORWARD,2', 'W': 'FORWARD,2', 's': 'BACKWARD,2', 'S': 'BACKWARD,2',
    'a': 'MOVE_LEFT,2', 'A': 'MOVE_LEFT,2', 'd': 'MOVE_RIGHT,2', 'D': 'MOVE_RIGHT,2'
  },
  ROTATION_KEYS: { 'q': 'TURN_LEFT,1', 'Q': 'TURN_LEFT,1', 'e': 'TURN_RIGHT,1', 'E': 'TURN_RIGHT,1' },
  teleopTickIntervalMs: 200,
  _teleopSession: 'web_' + Math.random().toString(16).slice(2, 10),
  _teleopSeq: 0,
  _teleopGen: 0,
  _trackInFlight: { translation: 0, rotation: 0 },

  _nextTeleopMeta() {
    this._teleopSeq += 1;
    return { teleop_session: this._teleopSession, teleop_seq: this._teleopSeq };
  },

  async syncTeleopConfig() {
    try {
      const cfg = await API.getTeleopConfig();
      if (!cfg || !cfg.success) return;
      if (cfg.one_shot_keys) {
        this.ONE_SHOT_KEYS = { ...cfg.one_shot_keys };
        delete this.ONE_SHOT_KEYS['0'];
      }
      if (cfg.translation_keys) this.TRANSLATION_KEYS = cfg.translation_keys;
      if (cfg.rotation_keys) this.ROTATION_KEYS = cfg.rotation_keys;
      if (cfg.tick_interval_ms) this.teleopTickIntervalMs = cfg.tick_interval_ms;
    } catch (_) {}
  },

  async init() {
    this.loadStoredFleet();
    this.syncTeleopConfig();
    this.bindEvents();
    this.bindKeyboardListeners();
    this.renderTargetCards();

    await this.syncFleetFromBackend();
    this.renderTargetCards();

    this.logTerminal('system', '[SYSTEM] 机器人群控控制台已就绪（Wi-Fi 局域网 HTTP 通信模式）。');
    await this.refreshFleetHealth(false);
    this.fetchAndRenderDanceList(false);
    this.startHttpHealthMonitor();
  },

  _normalizeRobotItem(item) {
    const defPort = this.defaultPort || 8090;
    if (typeof item === 'string') {
      const id = item.trim().toUpperCase();
      return id && id !== 'ALL' ? { id, ip: '', port: defPort } : null;
    }
    if (item && typeof item === 'object' && item.id) {
      const id = String(item.id).trim().toUpperCase();
      if (!id || id === 'ALL') return null;
      return { id, ip: String(item.ip || '').trim(), port: parseInt(item.port, 10) || defPort };
    }
    return null;
  },

  loadStoredFleet() {
    try {
      const raw = localStorage.getItem('g1_http_robot_fleet') || localStorage.getItem('g1_custom_robot_fleet');
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          this.fleet = parsed.map(x => this._normalizeRobotItem(x)).filter(Boolean);
        }
      }
      const storedSel = localStorage.getItem('g1_custom_selected_targets');
      if (storedSel) {
        const sel = JSON.parse(storedSel);
        if (Array.isArray(sel) && sel.length > 0) {
          this.selectedTargets = new Set(sel.filter(s => s === 'ALL' || this.activeRobots.includes(s)));
          return;
        }
      }
      this.selectedTargets = this.fleet.length === 1 ? new Set([this.fleet[0].id]) : (this.fleet.length > 1 ? new Set(['ALL']) : new Set());
    } catch (_) {
      this.fleet = [];
      this.selectedTargets = new Set();
    }
  },

  async syncFleetFromBackend() {
    try {
      if (typeof API === 'undefined' || typeof API.getFleet !== 'function') return;
      const res = await API.getFleet();
      if (res && res.success) {
        if (res.default_port) {
          this.defaultPort = parseInt(res.default_port, 10) || 8090;
        }
        if (Array.isArray(res.robots)) {
          if (res.robots.length > 0) {
            this.fleet = res.robots.map(x => this._normalizeRobotItem(x)).filter(Boolean);
            if (Array.isArray(res.selected) && res.selected.length > 0) {
              this.selectedTargets = new Set(res.selected);
            } else {
              this.selectedTargets = this.fleet.length === 1 ? new Set([this.fleet[0].id]) : new Set(['ALL']);
            }
            this._persistLocalOnly();
          } else if (this.fleet.length > 0) {
            API.saveFleet(this.fleet, Array.from(this.selectedTargets)).catch(() => {});
          }
        }
      }
    } catch (e) {
      console.warn('从后端同步 Wi-Fi HTTP 机队失败:', e);
    }
  },

  _persistLocalOnly() {
    try {
      localStorage.setItem('g1_http_robot_fleet', JSON.stringify(this.fleet));
      localStorage.setItem('g1_custom_selected_targets', JSON.stringify(Array.from(this.selectedTargets)));
    } catch (_) { }
  },

  _isValidIPv4(ip) {
    const parts = String(ip || '').trim().split('.');
    if (parts.length !== 4) return false;
    return parts.every(p => /^\d{1,3}$/.test(p) && Number(p) >= 0 && Number(p) <= 255);
  },

  saveStoredFleet() {
    this._selectionEditSeq = (this._selectionEditSeq || 0) + 1;
    this._persistLocalOnly();
    if (typeof API !== 'undefined' && typeof API.saveFleet === 'function') {
      this._savingSelectionCount = (this._savingSelectionCount || 0) + 1;
      return API.saveFleet(this.fleet, Array.from(this.selectedTargets)).then(res => {
        if (res && res.success === false) {
          const msg = res.msg || '后端拒绝';
          this.logTerminal('error', `[HTTP FLEET] 机队配置保存失败: ${msg}`);
          if (typeof showToast === 'function') showToast(msg, 'error');
        }
        return res;
      }).catch(err => {
        const msg = err?.message || String(err);
        console.warn('持久化保存 HTTP 机队配置失败:', err);
        this.logTerminal('error', `[HTTP FLEET] 机队配置保存失败: ${msg}`);
        return { success: false, msg };
      }).finally(() => {
        this._savingSelectionCount = Math.max(0, (this._savingSelectionCount || 1) - 1);
      });
    }
    return Promise.resolve({ success: true });
  },

  getTargetsMap() {
    const map = {};
    const defPort = this.defaultPort || 8090;
    this.fleet.forEach(r => { map[r.id] = { ip: r.ip, port: r.port || defPort }; });
    return map;
  },

  _applyBackendFleetSync(fleetList, reboundMap, selectedList = null) {
    let changed = false;
    let selChanged = false;
    const defPort = this.defaultPort || 8090;
    if (Array.isArray(fleetList)) {
      const byId = new Map();
      fleetList.map(x => this._normalizeRobotItem(x)).filter(Boolean).forEach(r => byId.set(r.id, r));
      const nextFleet = [];
      this.fleet.forEach(localRobot => {
        const remote = byId.get(localRobot.id);
        if (remote) {
          const remoteIp = remote.ip || '';
          const remotePort = remote.port || defPort;
          if (remoteIp && (remoteIp !== (localRobot.ip || '') || remotePort !== (localRobot.port || defPort))) {
            localRobot.ip = remoteIp;
            localRobot.port = remotePort;
            changed = true;
          }
          nextFleet.push(localRobot);
        } else {
          delete this.healthMap[localRobot.id];
          delete this._notifiedNavFail[localRobot.id];
          delete this._notifiedOffline[localRobot.id];
          this.selectedTargets.delete(localRobot.id);
          changed = true;
          selChanged = true;
        }
      });
      if (nextFleet.length !== this.fleet.length) {
        this.fleet = nextFleet;
      }
      byId.forEach((remote, rid) => {
        if (!this.fleet.some(r => r.id === rid)) {
          this.fleet.push({ id: rid, ip: remote.ip || '', port: remote.port || defPort });
          changed = true;
        }
      });
      if (this.fleet.length === 0 && this.selectedTargets.size > 0) {
        this.selectedTargets.clear();
        changed = true;
        selChanged = true;
      }
    }
    if (reboundMap && typeof reboundMap === 'object') {
      Object.entries(reboundMap).forEach(([rid, meta]) => {
        if (!meta || !meta.ip) return;
        const target = this.fleet.find(r => r.id === rid);
        if (target) {
          const metaPort = meta.port || defPort;
          if (target.ip !== meta.ip || (target.port || defPort) !== metaPort) {
            target.ip = meta.ip;
            target.port = metaPort;
            changed = true;
          }
          this.logTerminal('rx', `[HTTP SYNC] 已自动同步 Robot ${rid} 当前 Wi-Fi IP: ${meta.ip}:${metaPort}`);
        }
      });
    }
    if (Array.isArray(selectedList) && selectedList.length > 0 && this.fleet.length > 0) {
      const validSet = new Set(this.activeRobots);
      const remoteTokens = selectedList.map(x => String(x || '').trim().toUpperCase()).filter(x => x === 'ALL' || validSet.has(x));
      const nextEff = remoteTokens.includes('ALL') ? [...this.activeRobots] : remoteTokens;
      const curEff = this.getEffectiveSelectedRobots();
      if (nextEff.length > 0 && (nextEff.length !== curEff.length || nextEff.some((v, i) => v !== curEff[i]))) {
        this.selectedTargets = (this.fleet.length > 1 && nextEff.length === this.fleet.length)
          ? new Set(['ALL'])
          : new Set(nextEff);
        changed = true;
        selChanged = true;
      }
    }
    if (changed) {
      if (this.fleet.length > 0 && this.getEffectiveSelectedRobots().length === 0) {
        this.selectedTargets = this.fleet.length === 1 ? new Set([this.fleet[0].id]) : new Set(['ALL']);
      }
      this._persistLocalOnly();
      this.renderTargetCards();
      this.updateNavbarHttpStatus();
      if (window.TabRobots && typeof TabRobots.render === 'function') TabRobots.render();
      if (selChanged) {
        const eff = this.getEffectiveSelectedRobots();
        if (eff.length > 0) this.fetchAndRenderDanceList(true, eff.join(','));
        else if (typeof this.renderUnselectedTargetState === 'function') this.renderUnselectedTargetState();
      }
    }
    return changed;
  },

  upsertRobotEndpoint(id, ip, port = null) {
    const cleanId = String(id || 'A').trim().toUpperCase();
    const cleanIp = String(ip || '').trim();
    const usePort = parseInt(port, 10) || this.defaultPort || 8090;
    const existing = this.fleet.find(r => r.id === cleanId);
    if (existing) {
      existing.ip = cleanIp;
      existing.port = usePort;
    } else {
      this.fleet.push({ id: cleanId, ip: cleanIp, port: usePort });
      if (this.fleet.length === 1) this.selectedTargets = new Set([cleanId]);
    }
    this.saveStoredFleet();
    this.renderTargetCards();
    this.updateNavbarHttpStatus();
    this.refreshFleetHealth(false);
  },

  async updateRobotEndpoint(oldId, newId, ip, port = null) {
    const cleanNew = String(newId || '').trim().toUpperCase();
    const cleanOld = oldId ? String(oldId).trim().toUpperCase() : null;
    const cleanIp = String(ip || '').trim();
    const usePort = parseInt(port, 10) || this.defaultPort || 8090;
    if (!cleanNew) return;
    if (cleanIp) {
      const dup = this.fleet.find(r => r.id !== cleanOld && r.id !== cleanNew && (r.ip || '').trim() === cleanIp);
      if (dup) {
        if (typeof showToast === 'function') showToast(`IP ${cleanIp} 已被机器人 [${dup.id}] 占用，禁止重复录入`, 'error');
        return;
      }
    }

    if (cleanOld) {
      const target = this.fleet.find(r => r.id === cleanOld);
      if (target) {
        target.id = cleanNew;
        target.ip = cleanIp;
        target.port = usePort;
        if (cleanOld !== cleanNew) {
          if (this.selectedTargets.has(cleanOld)) {
            this.selectedTargets.delete(cleanOld);
            this.selectedTargets.add(cleanNew);
          }
          if (this.healthMap[cleanOld]) {
            this.healthMap[cleanNew] = this.healthMap[cleanOld];
            delete this.healthMap[cleanOld];
          }
        }
        this.saveStoredFleet();
        this.renderTargetCards();
        this.updateNavbarHttpStatus();
        await this.refreshFleetHealth(false);
        return;
      }
    }

    this.upsertRobotEndpoint(cleanNew, cleanIp, usePort);
    API.bindHttpRobot(cleanNew, cleanIp, usePort).catch(() => {});
  },

  bindEvents() {
    const btnSelectAll = document.getElementById('btn-select-all-action');
    if (btnSelectAll) btnSelectAll.addEventListener('click', () => this.toggleSelectAll());

    const btnAddRobot = document.getElementById('btn-add-robot-action');
    if (btnAddRobot) btnAddRobot.addEventListener('click', () => this.openAddRobotModal());

    this.bindModalEvents();

    const clearLogBtn = document.getElementById('ctrl-clear-log-btn');
    if (clearLogBtn) {
      clearLogBtn.addEventListener('click', () => {
        const terminalEl = document.getElementById('ctrl-terminal-output');
        if (terminalEl) terminalEl.innerHTML = '';
        this.logTerminal('system', '[SYSTEM] 日志已清空。');
      });
    }

    const sendCustomBtn = document.getElementById('ctrl-send-custom-btn');
    const customInput = document.getElementById('ctrl-custom-cmd-input');
    if (sendCustomBtn && customInput) {
      const doSend = () => {
        const cmd = customInput.value.trim();
        if (cmd) {
          this.sendCommand(cmd);
          customInput.value = '';
        }
      };
      sendCustomBtn.addEventListener('click', doSend);
      customInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') doSend(); });
    }

    const refreshDanceBtn = document.getElementById('ctrl-refresh-dance-btn');
    if (refreshDanceBtn) {
      refreshDanceBtn.addEventListener('click', () => {
        const effective = this.getEffectiveSelectedRobots();
        if (effective.length === 0) {
          if (typeof showToast === 'function') showToast('请先在上方勾选受控机器人后再刷新动作列表', 'warning');
          this.renderUnselectedTargetState();
          return;
        }
        const targetStr = effective.join(',');
        this.logTerminal('system', `[HTTP DANCE] 正在通过 Wi-Fi HTTP 从 [${targetStr}] 拉取动作列表...`);
        this.fetchAndRenderDanceList(true, targetStr);
      });
    }

    this.bindCommandButtons();
  },

  async scanLanRobots() {
    const btn = document.getElementById('btn-scan-http-robots');
    if (btn) btn.disabled = true;
    const defPort = this.defaultPort || 8090;
    this.logTerminal('system', `[HTTP SCAN] 正在并发扫描 Wi-Fi 局域网中在线的下位机 HTTP 服务 (端口 ${defPort})...`);
    try {
      const res = await API.scanLanHttpRobots('', defPort);
      const devices = (res && Array.isArray(res.devices)) ? res.devices : [];
      if (devices.length === 0) {
        this.logTerminal('error', `[HTTP SCAN] 未在网段 ${res?.subnet || '局域网'} 发现运行下位机 HTTP(${defPort}) 的机器人，请确认已连入同一 Wi-Fi 或手动添加 IP。`);
        if (typeof showToast === 'function') showToast('未发现附近在线机器人，请手动添加设备', 'warning');
      } else {
        let added = 0;
        devices.forEach(dev => {
          const rid = (dev.robot_id && dev.robot_id !== 'UNCONFIGURED') ? dev.robot_id : this.getNextSuggestedId();
          const exists = this.fleet.find(r => r.ip === dev.ip);
          if (!exists) {
            this.fleet.push({ id: rid, ip: dev.ip, port: dev.port || defPort });
            added++;
          } else {
            exists.port = dev.port || defPort;
          }
          this.healthMap[exists ? exists.id : rid] = { online: true, ip: dev.ip, port: dev.port || defPort, authority: dev.authority };
        });
        if (this.fleet.length === 1) this.selectedTargets = new Set([this.fleet[0].id]);
        else if (this.selectedTargets.size === 0 && this.fleet.length > 0) this.selectedTargets = new Set(['ALL']);
        this.saveStoredFleet();
        this.renderTargetCards();
        this.updateNavbarHttpStatus();
        this.logTerminal('rx', `[HTTP SCAN] 发现 ${devices.length} 台在线下位机（新增 ${added} 台）: ${devices.map(d => `${d.robot_id}@${d.ip}:${d.port}`).join(', ')}`);
        this.fetchAndRenderDanceList(true);
      }
    } catch (e) {
      this.logTerminal('error', `[HTTP SCAN] 局域网扫描异常: ${e.message || e}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  // --- 添加机器人模态弹窗 (ID + Wi-Fi 局域网 IP + 端口) ---
  bindModalEvents() {
    const modal = document.getElementById('modal-add-robot');
    const btnClose = document.getElementById('btn-close-add-robot-modal');
    const btnCancel = document.getElementById('btn-cancel-add-robot');
    const btnSubmit = document.getElementById('btn-submit-add-robot');
    const inputField = document.getElementById('input-new-robot-id');
    const ipField = document.getElementById('input-new-robot-ip');

    if (btnClose) btnClose.addEventListener('click', () => this.closeAddRobotModal());
    if (btnCancel) btnCancel.addEventListener('click', () => this.closeAddRobotModal());
    if (modal) modal.addEventListener('click', (e) => { if (e.target === modal) this.closeAddRobotModal(); });
    if (btnSubmit) btnSubmit.addEventListener('click', () => this.submitAddRobot());

    const onEnter = (e) => {
      if (e.key === 'Enter') { e.preventDefault(); this.submitAddRobot(); }
      else if (e.key === 'Escape') this.closeAddRobotModal();
    };
    if (inputField) {
      inputField.addEventListener('input', () => {
        const errEl = document.getElementById('add-robot-id-error');
        if (errEl && errEl.style.display !== 'none') this.validateInputId(true);
      });
      inputField.addEventListener('keydown', onEnter);
    }
    if (ipField) ipField.addEventListener('keydown', onEnter);

    const pModal = document.getElementById('modal-confirm-passive');
    const pClose = document.getElementById('btn-close-passive-modal');
    const pCancel = document.getElementById('btn-cancel-passive');
    const pConfirm = document.getElementById('btn-confirm-passive');
    if (pClose) pClose.addEventListener('click', () => this.closePassiveConfirmModal());
    if (pCancel) pCancel.addEventListener('click', () => this.closePassiveConfirmModal());
    if (pModal) pModal.addEventListener('click', (e) => { if (e.target === pModal) this.closePassiveConfirmModal(); });
    if (pConfirm) {
      pConfirm.addEventListener('click', () => {
        this.closePassiveConfirmModal();
        this.sendCommand('PASSIVE');
      });
    }
  },

  openPassiveConfirmModal() {
    const m = document.getElementById('modal-confirm-passive');
    if (m) m.style.display = 'flex';
  },

  closePassiveConfirmModal() {
    const m = document.getElementById('modal-confirm-passive');
    if (m) m.style.display = 'none';
  },

  validateInputId(showIfInvalid = false) {
    const inputField = document.getElementById('input-new-robot-id');
    const errEl = document.getElementById('add-robot-id-error');
    if (!inputField) return { valid: false, error: '输入框未就绪' };
    const valResult = window.validateRobotId ? window.validateRobotId(inputField.value) : { valid: true, cleanId: inputField.value.trim().toUpperCase(), error: '' };
    if (!valResult.valid) {
      if (showIfInvalid) {
        if (errEl) { errEl.innerHTML = valResult.error; errEl.style.display = 'block'; }
        inputField.classList.add('input-invalid');
      }
      return valResult;
    }
    if (this.activeRobots.includes(valResult.cleanId)) {
      const dupError = `机器人 ID [${valResult.cleanId}] 已存在于受控列表中！`;
      if (showIfInvalid) {
        if (errEl) { errEl.innerHTML = dupError; errEl.style.display = 'block'; }
        inputField.classList.add('input-invalid');
      }
      return { valid: false, cleanId: valResult.cleanId, error: dupError };
    }
    if (errEl) { errEl.innerHTML = ''; errEl.style.display = 'none'; }
    inputField.classList.remove('input-invalid');
    return { valid: true, cleanId: valResult.cleanId, error: '' };
  },

  openAddRobotModal() {
    const modal = document.getElementById('modal-add-robot');
    const inputField = document.getElementById('input-new-robot-id');
    const ipField = document.getElementById('input-new-robot-ip');
    const chipsContainer = document.getElementById('add-robot-chips-container');
    if (!modal) return;

    this.validateInputId(false);
    if (inputField) inputField.value = this.getNextSuggestedId();
    if (ipField) ipField.value = '';

    if (chipsContainer) {
      chipsContainer.innerHTML = '';
      const suggestions = [];
      for (let i = 0; i < 26; i++) {
        const ch = String.fromCharCode(65 + i);
        if (!this.activeRobots.includes(ch)) {
          suggestions.push(ch);
          if (suggestions.length >= 4) break;
        }
      }
      suggestions.push(`R${this.fleet.length + 1}`, 'G1_02');
      suggestions.forEach(s => {
        const chip = document.createElement('button');
        chip.className = 'chip-btn';
        chip.textContent = `+${s}`;
        chip.type = 'button';
        chip.addEventListener('click', () => {
          if (inputField) { inputField.value = s; this.validateInputId(false); inputField.focus(); }
        });
        chipsContainer.appendChild(chip);
      });
    }

    modal.style.display = 'flex';
    setTimeout(() => { if (inputField) { inputField.focus(); inputField.select(); } }, 50);
  },

  closeAddRobotModal() {
    const modal = document.getElementById('modal-add-robot');
    this.validateInputId(false);
    if (modal) modal.style.display = 'none';
  },

  async submitAddRobot() {
    const inputField = document.getElementById('input-new-robot-id');
    const ipField = document.getElementById('input-new-robot-ip');
    const portField = document.getElementById('input-new-robot-port');
    if (!inputField) return;

    const valResult = this.validateInputId(true);
    if (!valResult.valid) {
      if (typeof showToast === 'function') showToast(valResult.error, 'error');
      inputField.focus();
      return;
    }
    const cleanId = valResult.cleanId;
    const ip = ipField ? ipField.value.trim() : '';
    const defPort = this.defaultPort || 8090;
    const port = portField ? (parseInt(portField.value, 10) || defPort) : defPort;
    if (!ip) {
      if (typeof showToast === 'function') showToast('请输入机器人 Wi-Fi 局域网 IP 地址', 'warning');
      if (ipField) ipField.focus();
      return;
    }
    if (!this._isValidIPv4(ip)) {
      if (typeof showToast === 'function') showToast('请输入有效的 IPv4 地址，例如 192.168.50.102', 'error');
      if (ipField) ipField.focus();
      return;
    }
    const dupIpOwner = this.fleet.find(r => (r.ip || '').trim() === ip);
    if (dupIpOwner) {
      if (typeof showToast === 'function') showToast(`IP ${ip} 已被机器人 [${dupIpOwner.id}] 占用，禁止重复录入`, 'error');
      if (ipField) ipField.focus();
      return;
    }

    const isFirst = this.fleet.length === 0;
    this.fleet.push({ id: cleanId, ip, port });
    delete this._notifiedOffline[cleanId];
    if (isFirst) {
      this.selectedTargets = new Set([cleanId]);
    } else if (this.selectedTargets.has('ALL')) {
      this.selectedTargets = new Set(this.activeRobots.filter(r => r !== cleanId));
    }
    const savePromise = this.saveStoredFleet();

    this.closeAddRobotModal();
    inputField.value = '';
    this.renderTargetCards();
    this.updateNavbarHttpStatus();
    this.logTerminal('system', `[HTTP FLEET] 已添加机器人 [${cleanId}] -> http://${ip}:${port}`);
    await savePromise;
    await this.refreshFleetHealth(false);
    if (isFirst) {
      this.logSelectionChange();
    }
  },

  getNextSuggestedId() {
    for (let i = 0; i < 26; i++) {
      const c = String.fromCharCode(65 + i);
      if (!this.activeRobots.includes(c)) return c;
    }
    return `R${this.fleet.length + 1}`;
  },

  removeRobot(robotId) {
    this.fleet = this.fleet.filter(r => r.id !== robotId);
    delete this.healthMap[robotId];
    delete this._notifiedNavFail[robotId];
    delete this._notifiedOffline[robotId];

    this.selectedTargets.delete(robotId);
    if (this.fleet.length === 0) this.selectedTargets.clear();
    else if (this.selectedTargets.size === 0) this.selectedTargets = new Set([this.fleet[0].id]);
    this.saveStoredFleet();

    this.renderTargetCards();
    this.updateNavbarHttpStatus();
    this.logTerminal('system', `[HTTP FLEET] 已移除机器人: [${robotId}] (当前共 ${this.fleet.length} 台)`);
    this.logSelectionChange();
  },

  getEffectiveSelectedRobots() {
    if (this.fleet.length === 0) return [];
    const ids = this.activeRobots;
    if (this.selectedTargets.has('ALL') || ids.every(r => this.selectedTargets.has(r))) return [...ids];
    return ids.filter(r => this.selectedTargets.has(r));
  },

  handleCardClick(robotId, isCtrlKey) {
    if (this.fleet.length === 0) return;
    const ids = this.activeRobots;
    if (isCtrlKey) {
      if (this.selectedTargets.has('ALL')) {
        this.selectedTargets = new Set(ids);
        this.selectedTargets.delete(robotId);
        if (this.selectedTargets.size === 0) this.selectedTargets = new Set([robotId]);
      } else if (this.selectedTargets.has(robotId)) {
        if (this.selectedTargets.size <= 1) {
          this.logTerminal('system', '[TARGET] 至少保留 1 台受控机器人');
          return;
        }
        this.selectedTargets.delete(robotId);
      } else {
        this.selectedTargets.add(robotId);
        if (ids.length > 1 && ids.every(r => this.selectedTargets.has(r))) this.selectedTargets = new Set(['ALL']);
      }
    } else {
      this.selectedTargets = new Set([robotId]);
    }
    this.saveStoredFleet();
    this.renderTargetCards();
    this.logSelectionChange();
  },

  toggleSelectAll() {
    if (this.fleet.length === 0) {
      this.logTerminal('system', '[TARGET] 当前尚未添加机器人，请先点击「添加机器人」');
      return;
    }
    const effective = this.getEffectiveSelectedRobots();
    if (effective.length === this.fleet.length) {
      if (this.fleet.length <= 1) return;
      this.selectedTargets = new Set([this.fleet[0].id]);
      this.logTerminal('system', '[TARGET] 至少保留 1 台受控机器人，已切换为仅选首台');
    } else {
      this.selectedTargets = this.fleet.length === 1 ? new Set([this.fleet[0].id]) : new Set(['ALL']);
    }
    this.saveStoredFleet();
    this.renderTargetCards();
    this.logSelectionChange();
  },

  selectAll() {
    if (this.fleet.length === 0) return;
    this.selectedTargets = this.fleet.length === 1 ? new Set([this.fleet[0].id]) : new Set(['ALL']);
    this.saveStoredFleet();
    this.renderTargetCards();
    this.logSelectionChange();
  },

  logSelectionChange() {
    this.logTerminal('system', `[TARGET] 控制目标已切换: ${this.getSelectionSummaryText()}`);
    if (this._danceSyncDebounceTimer) clearTimeout(this._danceSyncDebounceTimer);
    this._danceSyncDebounceTimer = setTimeout(() => {
      const effective = this.getEffectiveSelectedRobots();
      if (effective.length === 0) { this.renderUnselectedTargetState(); return; }
      this.fetchAndRenderDanceList(true, effective.join(','));
    }, 200);
  },

  getSelectionSummaryText() {
    if (this.fleet.length === 0) return '暂无机器人 (请先添加)';
    const eff = this.getEffectiveSelectedRobots();
    if (eff.length === 0) return '未选择机器 (请点击卡片勾选)';
    if (eff.length === 1) return `Robot ${eff[0]}`;
    if (eff.length === this.fleet.length) return `全选 [${eff.join(',')}] (共 ${eff.length} 台)`;
    return `多选 [${eff.join(',')}] (共 ${eff.length} 台)`;
  },

  getCommandPrefixText() {
    const eff = this.getEffectiveSelectedRobots();
    return eff.length === 0 ? 'ALL|' : `${eff.join(',')}|`;
  },

  renderTargetCards() {
    const container = document.getElementById('ctrl-target-grid-container');
    if (!container) return;
    container.innerHTML = '';

    if (this.fleet.length === 0) {
      const emptyDiv = document.createElement('div');
      emptyDiv.className = 'empty-fleet-hint';
      emptyDiv.innerHTML = `
        <div class="empty-fleet-title">暂无在线机器人</div>
        <div class="empty-fleet-desc">点击扫描、添加机器人，或在运维中心管理设备</div>
      `;
      container.appendChild(emptyDiv);
      const btnSelectAll = document.getElementById('btn-select-all-action');
      if (btnSelectAll) { btnSelectAll.disabled = true; btnSelectAll.textContent = '全选'; }
      const summaryEl = document.getElementById('ctrl-selected-summary');
      if (summaryEl) summaryEl.textContent = '已选: 无';
      const prefixEl = document.getElementById('ctrl-active-target-prefix');
      if (prefixEl) prefixEl.textContent = 'ALL|';
      if (window.TabRobots && typeof TabRobots.render === 'function') TabRobots.render();
      return;
    }

    const effective = this.getEffectiveSelectedRobots();
    const isAllMode = effective.length === this.fleet.length;

    this.fleet.forEach((robot, index) => {
      const robotId = robot.id;
      const isSelected = effective.includes(robotId);
      const h = this.healthMap[robotId];
      const onlineTag = h ? (h.online ? '已连接' : '未连接') : '检测中';

      const card = document.createElement('div');
      card.className = `target-card ${isSelected ? 'active' : ''} ${h?.safety_locked ? 'safety-locked' : ''}`.trim();
      card.setAttribute('data-target', robotId);

      const topBar = document.createElement('div');
      topBar.className = 'target-card-top';
      const badge = document.createElement('div');
      badge.className = 'target-badge';

      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.className = 'target-card-checkbox';
      checkbox.checked = isSelected;
      checkbox.addEventListener('click', (e) => { e.stopPropagation(); this.handleCardClick(robotId, true); });

      const labelSpan = document.createElement('span');
      labelSpan.textContent = '机器人';
      badge.appendChild(checkbox);
      badge.appendChild(labelSpan);
      topBar.appendChild(badge);

      const removeBtn = document.createElement('button');
      removeBtn.className = 'btn-card-remove';
      removeBtn.innerHTML = '✕';
      removeBtn.title = `移除 Robot ${robotId}`;
      removeBtn.addEventListener('click', (e) => { e.stopPropagation(); this.removeRobot(robotId); });
      topBar.appendChild(removeBtn);

      const idDiv = document.createElement('div');
      idDiv.className = 'target-id';
      idDiv.style.fontSize = '1.15rem';
      idDiv.textContent = `Robot ${robotId}`;

      const desc = document.createElement('div');
      desc.className = 'target-desc';
      desc.innerHTML = `<span>${onlineTag}</span><span>Ctrl+${index + 1}</span>`;

      card.appendChild(topBar);
      card.appendChild(idDiv);
      card.appendChild(desc);

      if (h && h.online) {
        const stateRow = document.createElement('div');
        stateRow.className = 'robot-state-row';
        const modeTxt = this._formatMotionStateCn(h.motion_state, h.active_dance);
        if (modeTxt) {
          const p = document.createElement('span');
          if (h.safety_locked) {
            p.className = 'fault-pill fatal';
          } else {
            const modeCls = ['GAIT', 'NAV_ACTIVE', 'STAND', 'STANDING'].includes(h.motion_state) ? 'ok' : '';
            p.className = `state-pill ${modeCls}`.trim();
          }
          p.textContent = modeTxt;
          stateRow.appendChild(p);
        }
        const hasBlockingFault = (h.active_faults || []).some(f => f && (f.level === 'ERROR' || f.level === 'FATAL'));
        if (h.identity_conflict) {
          const cf = document.createElement('span');
          cf.className = 'fault-pill fatal';
          cf.textContent = '身份冲突(IP漂移)';
          stateRow.appendChild(cf);
          const rbBtn = document.createElement('button');
          rbBtn.type = 'button';
          rbBtn.className = 'btn btn-secondary btn-sm';
          rbBtn.style.cssText = 'padding:1px 6px;font-size:0.7rem;height:auto;';
          rbBtn.textContent = '确认重绑';
          rbBtn.addEventListener('click', async (ev) => {
            ev.stopPropagation();
            const r = await API.confirmRobotIdentity(robotId);
            if (typeof showToast === 'function') showToast(r?.msg || '身份已确认', r?.ok ? 'success' : 'error');
            await this.refreshFleetHealth(true);
          });
          stateRow.appendChild(rbBtn);
        }
        if (h.estop_locked) {
          const ep = document.createElement('span');
          ep.className = 'fault-pill fatal';
          ep.textContent = '急停锁定';
          stateRow.appendChild(ep);
          const clrBtn = document.createElement('button');
          clrBtn.type = 'button';
          clrBtn.className = 'btn btn-secondary btn-sm';
          clrBtn.style.cssText = 'padding:1px 6px;font-size:0.7rem;height:auto;';
          clrBtn.textContent = '复位';
          clrBtn.addEventListener('click', async (ev) => {
            ev.stopPropagation();
            const r = await API.clearHttpEstop(robotId, this.getTargetsMap());
            if (typeof showToast === 'function') showToast(r?.msg || '已复位急停', r?.ok ? 'info' : 'error');
            await this.refreshFleetHealth(true);
          });
          stateRow.appendChild(clrBtn);
        }
        if (h.safety_locked || hasBlockingFault) {
          const fp = document.createElement('span');
          fp.className = 'fault-pill fatal';
          fp.textContent = '异常告警';
          stateRow.appendChild(fp);
        }
        if (stateRow.children.length > 0) card.appendChild(stateRow);
      }

      card.addEventListener('click', (e) => this.handleCardClick(robotId, e.ctrlKey || e.metaKey));
      container.appendChild(card);
    });

    const btnSelectAll = document.getElementById('btn-select-all-action');
    if (btnSelectAll) {
      btnSelectAll.disabled = false;
      btnSelectAll.className = isAllMode ? 'btn btn-primary btn-sm' : 'btn btn-secondary btn-sm';
      btnSelectAll.textContent = isAllMode ? '取消全选' : '全选';
    }
    const summaryEl = document.getElementById('ctrl-selected-summary');
    if (summaryEl) summaryEl.textContent = `已选: ${this.getSelectionSummaryText()}`;
    const prefixEl = document.getElementById('ctrl-active-target-prefix');
    if (prefixEl) prefixEl.textContent = this.getCommandPrefixText();
    if (window.TabRobots && typeof TabRobots.render === 'function') TabRobots.render();
  },

  async triggerGlobalEstop() {
    this.clearAllMovement(false);
    this.logTerminal('error', '[GLOBAL E-STOP] 无视勾选态，正在向全部在线机器人下发全局急停...');
    try {
      const res = await API.triggerGlobalEstop();
      this.logTerminal(res?.ok ? 'tx' : 'error', `[GLOBAL E-STOP] ${res?.msg || '全局急停已触发'}`);
      if (typeof showToast === 'function') showToast(res?.ok ? '全队急停已下发至全部机器人（可按 1 解锁站立或点击卡片「复位」解除锁定）' : (res?.msg || '全局急停下发异常'), res?.ok ? 'warning' : 'error');
      await this.refreshFleetHealth(true);
    } catch (e) {
      this.logTerminal('error', `[GLOBAL E-STOP] 异常: ${e.message || e}`);
    }
  },

  async probeSelectedMotion() {
    const effective = this.getEffectiveSelectedRobots();
    if (effective.length === 0) {
      if (typeof showToast === 'function') showToast('请先在上方选择机器人后再探测运控', 'warning');
      return;
    }
    const targetStr = effective.join(',');
    this.logTerminal('system', `[UDP PROBE] 正在探测 [${targetStr}] G1 运控 UDP 连通并同步状态...`);
    try {
      const res = await API.probeHttpMotion(targetStr, this.getTargetsMap());
      if (res && Array.isArray(res.results)) {
        res.results.forEach(r => this.logTerminal(r.ok ? 'rx' : 'error', `[UDP PROBE ${r.target}] ${r.msg || (r.ok ? '可达' : '超时')}`));
      } else {
        this.logTerminal(res?.ok ? 'rx' : 'error', `[UDP PROBE] ${res?.msg || '探测失败'}`);
      }
      await this.refreshFleetHealth(true);
    } catch (e) {
      this.logTerminal('error', `[UDP PROBE] 探测异常: ${e.message || e}`);
    }
  },

  _diffHealthChanges(prevMap, nextMap) {
    Object.entries(nextMap || {}).forEach(([tid, cur]) => {
      if (!cur || !cur.online) return;
      const prev = prevMap?.[tid];
      const prevMode = prev?.motion_state || '';
      if (cur.motion_state && prevMode && cur.motion_state !== prevMode) {
        const isLock = ['ESTOP', 'FAULT', 'MANUAL_OVERRIDE'].includes(cur.motion_state);
        this.logTerminal(isLock ? 'error' : 'rx', `[STATE ${tid}] ${prevMode} -> ${cur.motion_state}${cur.nav_input ? ` (${cur.nav_input})` : ''}`);
      }
      const prevCodes = new Map((prev?.active_faults || []).map(f => [f.code, f.level]));
      const nextCodes = new Map((cur.active_faults || []).map(f => [f.code, f.level]));
      nextCodes.forEach((lvl, code) => {
        if (!prevCodes.has(code)) {
          const fatal = lvl === 'FATAL' || lvl === 'ERROR';
          this.logTerminal(fatal ? 'error' : 'system', `[FAULT ${tid}] ${lvl}:${code}`);
          if (fatal && typeof showToast === 'function') showToast(`机器人 ${tid} 发生异常，请查看日志监视器`, 'error');
        }
      });
      prevCodes.forEach((_lvl, code) => {
        if (!nextCodes.has(code)) this.logTerminal('rx', `[FAULT CLEAR ${tid}] ${code} 已清除`);
      });
      if (cur.nav_status === 'FAILED') {
        const reason = String(cur.nav_reason || 'FAILED').trim().toUpperCase();
        const isBenign = ['CMD_VEL_TIMEOUT', 'TIMEOUT', 'USER_CANCEL'].includes(reason) || (reason === 'FAULT' && !cur.safety_locked);
        if (isBenign) {
          delete this._notifiedNavFail[tid];
        } else if (this._notifiedNavFail[tid] !== reason) {
          this._notifiedNavFail[tid] = reason;
          this.logTerminal('error', `[NAV FAIL ${tid}] ${reason}`);
          if (reason === 'LOC_LOST' && typeof showToast === 'function') showToast(`机器人 ${tid} 定位丢失，请前往表演监测重定位`, 'error');
        }
      } else if ((cur.nav_status && cur.nav_status !== 'FAILED') || ['READY', 'ACTIVE'].includes(cur.nav_input)) {
        delete this._notifiedNavFail[tid];
      }
    });
  },

  scheduleHealthRefresh(delayMs = 350) {
    if (this._quickRefreshTimer) clearTimeout(this._quickRefreshTimer);
    this._quickRefreshTimer = setTimeout(() => {
      this._quickRefreshTimer = null;
      if (this.fleet.length > 0) this.refreshFleetHealth(true);
    }, delayMs);
  },

  // --- Wi-Fi 局域网 HTTP 健康轮询 ---
  startHttpHealthMonitor() {
    if (this.healthPollTimer) clearInterval(this.healthPollTimer);
    this.healthPollTimer = setInterval(() => {
      if (this.fleet.length > 0) {
        this.refreshFleetHealth(true);
      } else {
        this.syncFleetFromBackend().then(() => {
          if (this.fleet.length > 0) {
            this.renderTargetCards();
            this.refreshFleetHealth(true);
          }
        });
      }
    }, 4000);
  },

  async refreshFleetHealth(silent = true) {
    if (this.fleet.length === 0) {
      this.updateNavbarHttpStatus();
      return;
    }
    const reqSeq = this._selectionEditSeq || 0;
    try {
      const res = await API.checkHttpHealth(this.fleet);
      if (res && res.robots) {
        const allowBackendSync = !this._savingSelectionCount && reqSeq === (this._selectionEditSeq || 0);
        const reboundUpdated = allowBackendSync
          ? this._applyBackendFleetSync(res.fleet, res.rebound, res.selected)
          : false;
        const prevMap = this.healthMap || {};
        this.healthMap = res.robots;
        this._diffHealthChanges(prevMap, res.robots);
        Object.entries(res.robots).forEach(([tid, info]) => {
          if (!info) return;
          const ep = `${info.ip || '?'}:${info.port || this.defaultPort}`;
          if (!info.online) {
            if (!silent || !this._notifiedOffline[tid]) {
              this._notifiedOffline[tid] = true;
              this.logTerminal('error', `[HTTP OFFLINE] 机器人 [${tid}] (${ep}) 网络不通或 HTTP 未响应: ${info.msg || '连接超时'}（已保留在列表中）`);
            }
          } else if (this._notifiedOffline[tid]) {
            delete this._notifiedOffline[tid];
            this.logTerminal('rx', `[HTTP ONLINE] 机器人 [${tid}] (${ep}) 网络已恢复在线`);
          }
        });
        this.renderTargetCards();
        this.updateNavbarHttpStatus();
        if (reboundUpdated && (!Array.isArray(this.currentDanceGroups) || this.currentDanceGroups.length === 0)) {
          this.fetchAndRenderDanceList(false);
        }
        if (!silent) {
          this.logTerminal('system', `[HTTP HEALTH] 局域网在线检测完成: ${res.online_count}/${res.total_count} 台在线`);
        }
      }
    } catch (_) {
      this.updateNavbarHttpStatus();
    }
  },

  updateNavbarHttpStatus() {
    const statusBadge = document.getElementById('ctrl-serial-status-badge');
    const statusText = document.getElementById('ctrl-serial-status-text');
    if (!statusBadge || !statusText) return;
    if (this.fleet.length === 0) {
      statusBadge.className = 'status-badge disconnected';
      statusText.textContent = '未连接';
      return;
    }
    const onlineCnt = Object.values(this.healthMap).filter(h => h && h.online).length;
    if (onlineCnt > 0) {
      statusBadge.className = 'status-badge connected';
      statusText.textContent = onlineCnt === this.fleet.length ? '已连接' : `已连接 (${onlineCnt}/${this.fleet.length})`;
    } else {
      statusBadge.className = 'status-badge disconnected';
      statusText.textContent = '未连接';
    }
  },

  _formatMotionStateCn(motionState, activeDance) {
    if (activeDance) return `${activeDance}`;
    const map = {
      PASSIVE: '已卸力', STAND: '站立中', STANDING: '站立中',
      GAIT: '步态就绪', NAV_ACTIVE: '导航步态', DANCE: '舞蹈中', DANCING: '舞蹈中',
      ESTOP: '已急停', FAULT: '异常锁定', MANUAL_OVERRIDE: '手柄接管'
    };
    const key = String(motionState || '').trim().toUpperCase();
    return map[key] || (key || '');
  },

  _formatDanceLabel(item) {
    const raw = String((item && item.name) || '').trim();
    if (/[\u4e00-\u9fff]/.test(raw)) {
      const cleaned = raw.replace(/\s*[（(][A-Za-z0-9_,\-\s]+[)）]\s*$/g, '').trim();
      return cleaned || raw;
    }
    return raw || String((item && (item.short_code || item.alias)) || '').trim();
  },

  // --- 纯 Wi-Fi 局域网 HTTP 指令下发 ---
  async sendCommand(commandStr, silent = false, exitNav = false) {
    if (!commandStr) return;
    const command = commandStr.trim().toUpperCase();
    const effective = this.getEffectiveSelectedRobots();
    if (effective.length === 0) {
      this.logTerminal('error', `[HTTP WARN] 未选中任何受控目标！请先添加或勾选机器人（拟下发: ${command}）`);
      return;
    }
    const target = effective.join(',');
    const head = command.split(',')[0];
    const shouldExitNav = !!exitNav || head === 'STAND' || head === 'GAIT';
    const isMove = ['FORWARD', 'BACK', 'BACKWARD', 'MOVE_LEFT', 'MOVE_RIGHT', 'TURN_LEFT', 'TURN_RIGHT', 'MOVE'].includes(head);
    const track = (head === 'TURN_LEFT' || head === 'TURN_RIGHT') ? 'rotation' : 'translation';
    const myGen = this._teleopGen;
    const teleopMeta = isMove ? this._nextTeleopMeta() : null;
    if (isMove) this._trackInFlight[track] = Date.now();
    try {
      const res = await API.sendHttpCommand(target, command, '', null, this.getTargetsMap(), silent, shouldExitNav, teleopMeta);
      if (isMove && this._teleopGen !== myGen) return;
      if (res && res.success) {
        const list = Array.isArray(res.results) ? res.results : [];
        const hasReserved = list.some(r => r?.data?.execution_mode === 'RESERVED_SLOT');
        const exitedNav = list.some(r => r?.data?.nav_exited);
        const tag = (hasReserved ? ' [RESERVED_SLOT·待DDS挂载]' : '') + (exitedNav ? ' [已退出导航进入遥控模式]' : '');
        if (res.sync_mode === 'TWO_PHASE_EXEC_AT') {
          this.logTerminal('rx', `[SYNC DANCE] ${target} 两阶段齐步调度 (${res.lead_time_ms || 400}ms 后同步起跳)`);
        } else if (res.all_ok === false && list.length > 0) {
          list.filter(r => r.ok).forEach(r => this.logTerminal('tx', `[HTTP TX] ${r.target}|${command} -> ${r.msg}`));
          list.filter(r => !r.ok).forEach(r => this.logTerminal('error', `[HTTP REJECT] ${r.target}|${command} -> ${r.msg}`));
        } else if (!silent) {
          this.logTerminal('tx', `[HTTP TX] ${target}|${command}${tag} -> ${res.msg || 'OK'}`);
        }
        if (['STAND', 'GAIT', 'PASSIVE', 'STOP', 'EMERGENCY', 'RELEASE', 'DANCE'].includes(head)) {
          this.scheduleHealthRefresh(350);
        }
      } else {
        this.logTerminal('error', `[HTTP FAIL] ${target}|${command} -> ${res?.msg || '下位机 HTTP 不可达'}`);
      }
    } catch (e) {
      if (!(isMove && this._teleopGen !== myGen)) {
        this.logTerminal('error', `[HTTP ERROR] ${target}|${command}: ${e.message || e}`);
      }
    } finally {
      if (isMove && this._teleopGen === myGen) this._trackInFlight[track] = 0;
    }
  },

  // --- 双轨 5Hz 运控循环与按键绑定 ---
  tickMovementLoop() {
    const now = Date.now();
    const staleMs = 1200;
    if (this.activeTranslationKeys.size > 0 && (!this._trackInFlight.translation || (now - this._trackInFlight.translation) > staleMs)) {
      const k = Array.from(this.activeTranslationKeys).pop();
      if (this.TRANSLATION_KEYS[k]) this.sendCommand(this.TRANSLATION_KEYS[k], true);
    }
    if (this.activeRotationKeys.size > 0 && (!this._trackInFlight.rotation || (now - this._trackInFlight.rotation) > staleMs)) {
      const k = Array.from(this.activeRotationKeys).pop();
      if (this.ROTATION_KEYS[k]) this.sendCommand(this.ROTATION_KEYS[k], true);
    }
  },

  startMovementTimerIfNeeded() {
    this.tickMovementLoop();
    if (!this.movementTimer) this.movementTimer = setInterval(() => this.tickMovementLoop(), this.teleopTickIntervalMs || 200);
  },

  stopMovementTimerIfEmpty() {
    if (this.activeTranslationKeys.size === 0 && this.activeRotationKeys.size === 0) {
      if (this.movementTimer) { clearInterval(this.movementTimer); this.movementTimer = null; }
      document.querySelectorAll('.btn-cmd').forEach(btn => {
        const key = btn.getAttribute('data-key');
        if (key && (this.TRANSLATION_KEYS[key] || this.ROTATION_KEYS[key])) btn.classList.remove('key-active');
      });
      this.logTerminal('system', '[MOVEMENT] 松开移动/转向按键，通过 HTTP 下发停止指令 (STOP)');
      this.sendStopCommand(false, true);
    }
  },

  clearAllMovement(sendStop = true) {
    this.activeTranslationKeys.clear();
    this.activeRotationKeys.clear();
    if (this.movementTimer) { clearInterval(this.movementTimer); this.movementTimer = null; }
    document.querySelectorAll('.tab-robot-control .btn-cmd').forEach(btn => {
      const key = btn.getAttribute('data-key');
      if (key && (this.TRANSLATION_KEYS[key] || this.ROTATION_KEYS[key])) btn.classList.remove('key-active');
    });
    if (sendStop) this.sendStopCommand(false, true);
  },

  // W-10: 软停发送 /api/http/stop (emergency=false)；空格/按钮急停先发送 STOP 再紧接着发送 STAND
  async sendStopCommand(emergency = false, silent = false) {
    this._teleopGen += 1;
    this._trackInFlight.translation = 0;
    this._trackInFlight.rotation = 0;
    const effective = this.getEffectiveSelectedRobots();
    if (effective.length === 0) {
      this.logTerminal('error', `[HTTP WARN] 未选中任何受控目标！请先添加或勾选机器人（拟下发: ${emergency ? '急停 STOP→STAND' : '停止'}）`);
      return;
    }
    const tmap = this.getTargetsMap();
    const teleopMeta = this._nextTeleopMeta();
    await Promise.all(effective.map(async (tid) => {
      const ep = tmap && tmap[tid] ? tmap[tid] : {};
      try {
        const stopRes = await API.stopHttpRobot(tid, emergency, ep.ip || '', ep.port || null, silent, teleopMeta);
        const stopOk = !!(stopRes && stopRes.success);
        const stopMsg = (stopRes && stopRes.msg) ? stopRes.msg : (stopOk ? 'OK' : '下位机 HTTP 不可达');
        if (!emergency) {
          this.logTerminal(stopOk ? 'tx' : 'error', `[HTTP STOP] ${tid} -> ${stopMsg}`);
          return;
        }
        this.logTerminal(stopOk ? 'tx' : 'error', `[HTTP ESTOP 1/2 STOP] ${tid} -> ${stopMsg}`);
        const reachable = !!(stopRes && (stopRes.success || stopRes.status_code));
        if (!reachable) {
          this.logTerminal('error', `[HTTP ESTOP 2/2 STAND] ${tid} -> 已跳过（下位机 HTTP 不可达）`);
          return;
        }
        const standRes = await API.sendHttpCommand(tid, 'STAND', ep.ip || '', ep.port || null);
        const standOk = !!(standRes && standRes.success);
        const standMsg = (standRes && standRes.msg) ? standRes.msg : (standOk ? 'OK' : '下位机 HTTP 不可达');
        this.logTerminal(standOk ? 'tx' : 'error', `[HTTP ESTOP 2/2 STAND] ${tid} -> ${standMsg}`);
      } catch (e) {
        this.logTerminal('error', `[HTTP ${emergency ? 'ESTOP' : 'STOP'}] ${tid} -> ${e.message || String(e)}`);
      }
    }));
    this.scheduleHealthRefresh(350);
  },

  bindCommandButtons() {
    document.querySelectorAll('.tab-robot-control .btn-cmd').forEach(btn => {
      const key = btn.getAttribute('data-key');
      const cmd = btn.getAttribute('data-cmd');
      if (key && (this.TRANSLATION_KEYS[key] || this.ROTATION_KEYS[key])) {
        const onPress = (e) => {
          e.preventDefault();
          btn.classList.add('key-active');
          if (this.TRANSLATION_KEYS[key]) this.activeTranslationKeys.add(key);
          else this.activeRotationKeys.add(key);
          this.startMovementTimerIfNeeded();
        };
        const onRel = (e) => {
          e.preventDefault();
          btn.classList.remove('key-active');
          const wasActive = this.TRANSLATION_KEYS[key]
            ? this.activeTranslationKeys.delete(key)
            : this.activeRotationKeys.delete(key);
          if (!wasActive) return;
          this.stopMovementTimerIfEmpty();
        };
        btn.addEventListener('mousedown', onPress);
        btn.addEventListener('mouseup', onRel);
        btn.addEventListener('mouseleave', onRel);
        btn.addEventListener('touchstart', onPress);
        btn.addEventListener('touchend', onRel);
      } else {
        btn.addEventListener('click', () => {
          if (cmd) {
            if (cmd === 'STOP') {
              this.triggerGlobalEstop();
            } else if (cmd === 'PASSIVE') {
              this.clearAllMovement(false);
              this.openPassiveConfirmModal();
            } else {
              this.sendCommand(cmd);
            }
            btn.classList.add('key-active');
            setTimeout(() => btn.classList.remove('key-active'), 200);
          }
        });
      }
    });
  },

  _resolveKeyToken(e) {
    if (e.code === 'Space' || e.key === ' ' || e.key === 'Spacebar') return 'Space';
    const raw = e.key && e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (raw && (this.TRANSLATION_KEYS[raw] || this.ROTATION_KEYS[raw] || this.ONE_SHOT_KEYS[raw])) return raw;
    const codeMap = {
      KeyW: 'w', KeyS: 's', KeyA: 'a', KeyD: 'd', KeyQ: 'q', KeyE: 'e', Digit1: '1', Digit2: '2'
    };
    return codeMap[e.code] || raw || '';
  },

  _isAnyModalOpen() {
    return ['modal-confirm-passive', 'modal-add-robot', 'ops-modal', 'wizard-modal', 'fix-stream-modal'].some((id) => {
      const el = document.getElementById(id);
      return !!(el && window.getComputedStyle(el).display !== 'none');
    });
  },

  bindKeyboardListeners() {
    document.addEventListener('keydown', (e) => {
      if (App.activeTab !== 'tab-robot-control') return;
      const pModal = document.getElementById('modal-confirm-passive');
      if (pModal && window.getComputedStyle(pModal).display !== 'none') {
        if (e.key === 'Escape') { e.preventDefault(); this.closePassiveConfirmModal(); }
        return;
      }
      if (this._isAnyModalOpen()) return;
      const activeEl = document.activeElement;
      if (activeEl && (['INPUT', 'TEXTAREA', 'SELECT'].includes(activeEl.tagName) || activeEl.isContentEditable)) return;
      if (e.ctrlKey && !e.shiftKey && !e.altKey) {
        if (['a', '0', 'g', '`'].includes(e.key.toLowerCase())) { e.preventDefault(); this.selectAll(); return; }
        const num = parseInt(e.key, 10);
        if (!isNaN(num) && num >= 1 && num <= this.fleet.length) {
          e.preventDefault();
          this.handleCardClick(this.fleet[num - 1].id, false);
          return;
        }
      }
      if (e.ctrlKey || e.altKey || e.metaKey) return;
      const k = this._resolveKeyToken(e);
      if (this.TRANSLATION_KEYS[k]) { e.preventDefault(); if (e.repeat) return; this.activeTranslationKeys.add(k); this.highlightBtn(k); this.startMovementTimerIfNeeded(); return; }
      if (this.ROTATION_KEYS[k]) { e.preventDefault(); if (e.repeat) return; this.activeRotationKeys.add(k); this.highlightBtn(k); this.startMovementTimerIfNeeded(); return; }
      if (this.ONE_SHOT_KEYS[k]) {
        e.preventDefault();
        if (e.repeat) return;
        if (this.ONE_SHOT_KEYS[k] === 'STOP') {
          this.triggerGlobalEstop();
        } else {
          this.sendCommand(this.ONE_SHOT_KEYS[k]);
        }
        this.highlightBtn(k);
      }
    });
    document.addEventListener('keyup', (e) => {
      if (App.activeTab !== 'tab-robot-control') return;
      const activeEl = document.activeElement;
      if (activeEl && (['INPUT', 'TEXTAREA', 'SELECT'].includes(activeEl.tagName) || activeEl.isContentEditable)) return;
      const k = this._resolveKeyToken(e);
      if (this.TRANSLATION_KEYS[k] || this.ROTATION_KEYS[k]) {
        e.preventDefault();
        this.activeTranslationKeys.delete(k);
        this.activeRotationKeys.delete(k);
        this.unhighlightBtn(k);
        this.stopMovementTimerIfEmpty();
      } else if (this.ONE_SHOT_KEYS[k]) {
        e.preventDefault();
        this.unhighlightBtn(k);
      }
    });
    window.addEventListener('blur', () => {
      if (this.activeTranslationKeys.size > 0 || this.activeRotationKeys.size > 0 || this.movementTimer) this.clearAllMovement();
    });
  },

  highlightBtn(key) {
    document.querySelectorAll('.tab-robot-control .btn-cmd').forEach(b => {
      if (b.getAttribute('data-key') && b.getAttribute('data-key').toLowerCase() === key.toLowerCase()) b.classList.add('key-active');
    });
  },

  unhighlightBtn(key) {
    document.querySelectorAll('.tab-robot-control .btn-cmd').forEach(b => {
      if (b.getAttribute('data-key') && b.getAttribute('data-key').toLowerCase() === key.toLowerCase()) b.classList.remove('key-active');
    });
  },

  logTerminal(type, text) {
    const terminal = document.getElementById('ctrl-terminal-output');
    if (!terminal) return;
    const timeStr = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    const line = document.createElement('div');
    line.className = `log-line ${type}`;
    const timeSpan = document.createElement('span');
    timeSpan.className = 'timestamp';
    timeSpan.textContent = `[${timeStr}]`;
    line.appendChild(timeSpan);
    line.appendChild(document.createTextNode(text));
    terminal.appendChild(line);
    terminal.scrollTop = terminal.scrollHeight;
    while (terminal.children.length > 200) terminal.removeChild(terminal.firstChild);
  },

  // --- 纯 Wi-Fi 局域网 HTTP 动作列表拉取与渲染 ---
  async fetchAndRenderDanceList(isForceRefresh = false, targetStr = null) {
    const countTag = document.getElementById('ctrl-dance-count-tag');
    if (!targetStr) {
      const effective = this.getEffectiveSelectedRobots();
      if (effective.length === 0) {
        this.currentDanceGroups = [];
        this.renderUnselectedTargetState();
        return;
      }
      targetStr = effective.join(',');
    }

    const reqId = ++this._danceRequestId;
    const editSeq = this._selectionEditSeq || 0;
    this.renderLoadingState(targetStr);
    if (countTag) countTag.textContent = `正在同步 [${targetStr}] 动作...`;

    try {
      const res = await API.getHttpDanceList(targetStr, this.getTargetsMap());
      if (reqId !== this._danceRequestId) return;
      const allowBackendSync = !this._savingSelectionCount && editSeq === (this._selectionEditSeq || 0);
      if (res && allowBackendSync && this._applyBackendFleetSync(res.fleet, res.rebound)) {
        this.renderTargetCards();
      }
      if (res && res.success && Array.isArray(res.groups) && res.groups.length > 0) {
        this.currentDanceGroups = res.groups;
        const total = res.total_count || res.groups.reduce((acc, g) => acc + (g.items ? g.items.length : 0), 0);
        this.renderDanceGroups(res.groups, targetStr, total, res.per_robot_counts);
        const cachedNote = Array.isArray(res.offline_cached_robots) && res.offline_cached_robots.length ? ` [含离线缓存: ${res.offline_cached_robots.join(',')}]` : '';
        const warnNote = res.compatibility_warnings_count ? ` [${res.compatibility_warnings_count}项版本/时长差异]` : '';
        this.logTerminal('rx', `[HTTP DANCE] 成功从 [${targetStr}] 同步 ${total} 项${targetStr.includes(',') ? '公有' : ''}动作${cachedNote}${warnNote}`);
        return;
      }
      if (res && (res.success || (Array.isArray(res.offline_uncached_robots) && res.offline_uncached_robots.length > 0)) && targetStr.includes(',')) {
        this.currentDanceGroups = [];
        this.renderNoCommonDancesState(targetStr, res.per_robot_counts);
        if (res.msg) this.logTerminal('error', `[动作库] ${res.msg}`);
        return;
      }
      this.logTerminal('error', `[动作同步] [${targetStr}] ${res?.msg || '网络连接失败'}`);
      this.renderNoDataState(targetStr, '', true);
    } catch (e) {
      if (reqId !== this._danceRequestId) return;
      this.logTerminal('error', `[HTTP DANCE] 动作列表拉取异常: ${e.message || e}`);
      this.renderNoDataState(targetStr, '', true);
    }
  },

  renderLoadingState(targetStr) {
    const container = document.getElementById('ctrl-dance-scroll-container');
    if (!container) return;
    container.innerHTML = `
      <div class="dance-status-card">
        <div class="dance-loading-spinner"></div>
        <div class="dance-status-title">正在同步 [${targetStr}] 动作列表...</div>
      </div>`;
  },

  renderUnselectedTargetState() {
    const container = document.getElementById('ctrl-dance-scroll-container');
    const countTag = document.getElementById('ctrl-dance-count-tag');
    if (countTag) countTag.textContent = '请选择目标';
    if (!container) return;
    container.innerHTML = `
      <div class="dance-status-card">
        <div class="dance-status-title">未选择控制目标</div>
        <div class="dance-status-desc">请在上方添加或勾选机器人后自动同步动作。</div>
      </div>`;
  },

  renderNoCommonDancesState(targetStr, perRobotCounts = null) {
    const container = document.getElementById('ctrl-dance-scroll-container');
    const countTag = document.getElementById('ctrl-dance-count-tag');
    if (countTag) countTag.textContent = `[${targetStr}] 无共有动作`;
    if (!container) return;
    let perInfo = '';
    if (perRobotCounts) {
      const parts = Object.entries(perRobotCounts).map(([k, v]) => `<b>Robot ${escapeHtml(k)}</b>: ${escapeHtml(v)} 首`);
      if (parts.length > 0) perInfo = `<div style="margin-top: 8px; font-size: 0.82rem; color: var(--accent-cyan);">${parts.join('  |  ')}</div>`;
    }
    container.innerHTML = `
      <div class="dance-status-card">
        <div class="dance-status-title">[${escapeHtml(targetStr)}] 无共有动作</div>
        <div class="dance-status-desc">所选设备动作交集为空。${perInfo}</div>
      </div>`;
  },

  renderNoDataState(targetStr, reason = '', alreadyLogged = false) {
    if (reason && !alreadyLogged) {
      this.logTerminal('error', `[动作同步] [${targetStr}] ${reason}`);
    }
    const container = document.getElementById('ctrl-dance-scroll-container');
    const countTag = document.getElementById('ctrl-dance-count-tag');
    if (countTag) countTag.textContent = '网络连接失败';
    if (!container) return;
    container.innerHTML = `
      <div class="dance-status-card">
        <div class="dance-status-title">网络连接失败</div>
      </div>`;
  },

  renderDanceGroups(groups, targetStr, totalCount = 0, perRobotCounts = null) {
    const container = document.getElementById('ctrl-dance-scroll-container');
    if (!container) return;
    container.innerHTML = '';
    let count = 0;

    groups.forEach(group => {
      const catDiv = document.createElement('div');
      catDiv.className = 'dance-category';
      const titleDiv = document.createElement('div');
      titleDiv.className = 'category-title';
      titleDiv.textContent = group.title || `${group.group_id} 动作组`;
      catDiv.appendChild(titleDiv);

      const gridDiv = document.createElement('div');
      gridDiv.className = 'dance-grid';
      (group.items || []).forEach(item => {
        count++;
        const btn = document.createElement('button');
        btn.className = 'btn-cmd btn-dance';
        btn.setAttribute('data-cmd', item.cmd || `DANCE,${item.alias}`);
        const label = this._formatDanceLabel(item);
        btn.title = item.compatibility_warning ? `${label} (${item.compatibility_detail || '跨机版本差异'})` : label;
        const titleSpan = document.createElement('span');
        titleSpan.className = 'dance-title';
        titleSpan.textContent = item.compatibility_warning ? `${label} [差异]` : label;
        btn.appendChild(titleSpan);
        btn.addEventListener('click', () => {
          const cmd = btn.getAttribute('data-cmd');
          if (cmd) {
            this.sendCommand(cmd);
            btn.classList.add('key-active');
            setTimeout(() => btn.classList.remove('key-active'), 200);
          }
        });
        gridDiv.appendChild(btn);
      });
      catDiv.appendChild(gridDiv);
      container.appendChild(catDiv);
    });

    const countTag = document.getElementById('ctrl-dance-count-tag');
    if (countTag) {
      countTag.textContent = targetStr.includes(',')
        ? `共有动作 (${count} 项)`
        : `[${targetStr}] 动作 (${count} 项)`;
    }
  }
};

window.RobotControl = RobotControl;
