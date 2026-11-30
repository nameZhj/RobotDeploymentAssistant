/**
 * 运维与调试中心 - 机器人编号 / IP / 端口管理模块
 */
const TabRobots = {
  editingId: null,
  _bound: false,

  _rc() {
    return window.RobotControl || (typeof RobotControl !== 'undefined' ? RobotControl : null);
  },

  init() {
    this.bindEvents();
    this.render();
    const rc = this._rc();
    if (rc && typeof rc.refreshFleetHealth === 'function') {
      rc.refreshFleetHealth(true);
    }
  },

  bindEvents() {
    if (this._bound) return;
    this._bound = true;

    const btnSave = document.getElementById('ops-btn-save-robot');
    const btnCancel = document.getElementById('ops-btn-cancel-edit');
    const btnScan = document.getElementById('ops-btn-scan-robots');
    const btnRefresh = document.getElementById('ops-btn-refresh-robots');
    const btnProbeAll = document.getElementById('ops-btn-probe-all');
    const idInput = document.getElementById('ops-robot-id');
    const ipInput = document.getElementById('ops-robot-ip');
    const portInput = document.getElementById('ops-robot-port');

    if (btnSave) btnSave.addEventListener('click', () => this.submitForm());
    if (btnCancel) btnCancel.addEventListener('click', () => this.cancelEdit());
    if (btnScan) btnScan.addEventListener('click', () => this.scanLan());
    if (btnRefresh) {
      btnRefresh.addEventListener('click', async () => {
        const rc = this._rc();
        if (rc) await rc.refreshFleetHealth(false);
        this.render();
      });
    }
    if (btnProbeAll) btnProbeAll.addEventListener('click', () => this.probeAll());

    const onEnter = (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        this.submitForm();
      } else if (e.key === 'Escape' && this.editingId) {
        this.cancelEdit();
      }
    };
    if (idInput) {
      idInput.addEventListener('input', () => this.validateId(false));
      idInput.addEventListener('keydown', onEnter);
    }
    if (ipInput) ipInput.addEventListener('keydown', onEnter);
    if (portInput) portInput.addEventListener('keydown', onEnter);
  },

  validateId(showError = true) {
    const idEl = document.getElementById('ops-robot-id');
    const errEl = document.getElementById('ops-robot-id-error');
    if (!idEl) return { valid: false, cleanId: '', error: '编号输入框未就绪' };

    const check = window.validateRobotId
      ? window.validateRobotId(idEl.value)
      : { valid: !!idEl.value.trim(), cleanId: idEl.value.trim().toUpperCase(), error: '编号不能为空' };

    const rc = this._rc();
    const activeIds = (rc && rc.activeRobots) ? rc.activeRobots : [];
    const dup = check.valid && activeIds.includes(check.cleanId) && check.cleanId !== this.editingId;
    const errorMsg = !check.valid ? check.error : (dup ? `机器人编号 [${check.cleanId}] 已存在` : '');

    if (errorMsg) {
      if (showError) {
        if (errEl) { errEl.textContent = `⚠️ ${errorMsg}`; errEl.style.display = 'block'; }
        idEl.classList.add('input-invalid');
      }
      return { valid: false, cleanId: check.cleanId, error: errorMsg };
    }
    if (errEl) { errEl.textContent = ''; errEl.style.display = 'none'; }
    idEl.classList.remove('input-invalid');
    return { valid: true, cleanId: check.cleanId, error: '' };
  },

  _renderChips() {
    const box = document.getElementById('ops-robot-chips');
    const idEl = document.getElementById('ops-robot-id');
    if (!box) return;
    box.innerHTML = '';
    const rc = this._rc();
    const activeIds = (rc && rc.activeRobots) ? rc.activeRobots : [];
    const suggestions = [];
    for (let i = 0; i < 26; i++) {
      const ch = String.fromCharCode(65 + i);
      if (!activeIds.includes(ch)) {
        suggestions.push(ch);
        if (suggestions.length >= 4) break;
      }
    }
    suggestions.push(`R${activeIds.length + 1}`);
    suggestions.forEach(s => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'chip-btn';
      chip.textContent = s;
      chip.addEventListener('click', () => {
        if (idEl) {
          idEl.value = s;
          this.validateId(false);
          idEl.focus();
        }
      });
      box.appendChild(chip);
    });
  },

  startEdit(robotId) {
    const rc = this._rc();
    if (!rc) return;
    const rec = rc.fleet.find(r => r.id === robotId);
    if (!rec) return;
    this.editingId = rec.id;

    const idEl = document.getElementById('ops-robot-id');
    const ipEl = document.getElementById('ops-robot-ip');
    const portEl = document.getElementById('ops-robot-port');
    const modeEl = document.getElementById('ops-robot-form-mode');
    const saveEl = document.getElementById('ops-btn-save-robot');
    const cancelEl = document.getElementById('ops-btn-cancel-edit');

    const defPort = this._rc()?.defaultPort || 8090;
    if (idEl) idEl.value = rec.id;
    if (ipEl) ipEl.value = rec.ip || '';
    if (portEl) portEl.value = String(rec.port || defPort);
    if (modeEl) modeEl.textContent = `修改模式 · ${rec.id}`;
    if (saveEl) saveEl.textContent = '✓ 保存修改';
    if (cancelEl) cancelEl.style.display = 'inline-flex';
    this.validateId(false);
    if (ipEl) ipEl.focus();
  },

  cancelEdit() {
    this.editingId = null;
    const idEl = document.getElementById('ops-robot-id');
    const ipEl = document.getElementById('ops-robot-ip');
    const portEl = document.getElementById('ops-robot-port');
    const modeEl = document.getElementById('ops-robot-form-mode');
    const saveEl = document.getElementById('ops-btn-save-robot');
    const cancelEl = document.getElementById('ops-btn-cancel-edit');

    const defPort = this._rc()?.defaultPort || 8090;
    if (idEl) idEl.value = '';
    if (ipEl) ipEl.value = '';
    if (portEl) portEl.value = String(defPort);
    if (modeEl) modeEl.textContent = '新增模式';
    if (saveEl) saveEl.textContent = '➕ 添加机器人';
    if (cancelEl) cancelEl.style.display = 'none';
    this.validateId(false);
  },

  async submitForm() {
    const rc = this._rc();
    if (!rc) {
      if (typeof showToast === 'function') showToast('群控管理模块尚未就绪，请刷新页面后重试', 'error');
      return;
    }
    const idEl = document.getElementById('ops-robot-id');
    const ipEl = document.getElementById('ops-robot-ip');
    const portEl = document.getElementById('ops-robot-port');
    const saveBtn = document.getElementById('ops-btn-save-robot');
    const resId = this.validateId(true);
    if (!resId.valid) {
      if (typeof showToast === 'function') showToast(resId.error, 'error');
      if (idEl) idEl.focus();
      return;
    }

    const ip = ipEl ? ipEl.value.trim() : '';
    const port = portEl ? parseInt(portEl.value, 10) : (rc.defaultPort || 8090);
    if (!ip) {
      if (typeof showToast === 'function') showToast('请输入机器人 IP 地址', 'warning');
      if (ipEl) ipEl.focus();
      return;
    }
    if (!port || port < 80 || port > 65535) {
      if (typeof showToast === 'function') showToast('端口范围需在 80 ~ 65535 之间', 'warning');
      if (portEl) portEl.focus();
      return;
    }

    const wasEdit = !!this.editingId;
    if (saveBtn) saveBtn.disabled = true;
    try {
      await rc.updateRobotEndpoint(this.editingId, resId.cleanId, ip, port);
      if (typeof showToast === 'function') {
        showToast(wasEdit ? `已更新机器人 ${resId.cleanId}` : `已添加机器人 ${resId.cleanId}`, 'success');
      }
      this.cancelEdit();
      this.render();
      if (idEl) idEl.focus();
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  },

  deleteRobot(robotId) {
    const rc = this._rc();
    if (!rc) return;
    if (this.editingId === robotId) this.cancelEdit();
    rc.removeRobot(robotId);
    if (typeof showToast === 'function') showToast(`已移除 Robot ${robotId}`, 'info');
    this.render();
  },

  async probeSingle(robotId) {
    const rc = this._rc();
    if (!rc) return;
    try {
      const res = await API.probeHttpMotion(robotId, rc.getTargetsMap());
      const item = (res && Array.isArray(res.results)) ? res.results[0] : res;
      if (typeof showToast === 'function') {
        showToast(`[${robotId}] ${item?.msg || (item?.ok ? '运控可达' : '运控未响应')}`, item?.ok ? 'success' : 'warning');
      }
      await rc.refreshFleetHealth(true);
    } catch (e) {
      if (typeof showToast === 'function') showToast(`探测失败: ${e.message || e}`, 'error');
    }
    this.render();
  },

  async probeAll() {
    const rc = this._rc();
    if (!rc || rc.fleet.length === 0) {
      if (typeof showToast === 'function') showToast('请先添加机器人后再探测', 'warning');
      return;
    }
    const targetStr = rc.activeRobots.join(',');
    try {
      await API.probeHttpMotion(targetStr, rc.getTargetsMap());
      await rc.refreshFleetHealth(false);
      if (typeof showToast === 'function') showToast(`已完成 ${rc.fleet.length} 台机器人运控探测`, 'success');
    } catch (e) {
      if (typeof showToast === 'function') showToast(`探测异常: ${e.message || e}`, 'error');
    }
    this.render();
  },

  async scanLan() {
    const rc = this._rc();
    if (!rc) return;
    await rc.scanLanRobots();
    this.render();
  },

  _buildStatusHtml(robot, h) {
    const esc = window.escapeHtml ? escapeHtml : (v) => String(v ?? '');
    if (!h) return '<span class="state-pill">⚪ 检测中</span>';
    const pills = [];
    pills.push(h.online
      ? `<span class="state-pill ok">🟢 已连接 · ${esc(h.latency_ms ?? 0)}ms</span>`
      : '<span class="fault-pill fatal">🔴 未连接</span>');
    if (h.online && h.motion_state) {
      const cls = ['GAIT', 'STAND'].includes(h.motion_state) ? 'ok' : (h.safety_locked ? 'fatal' : '');
      pills.push(`<span class="state-pill ${cls}">${esc(h.motion_state)}</span>`);
    }
    if (h.online && h.active_dance) {
      pills.push(`<span class="state-pill ok">💃 ${esc(h.active_dance)}</span>`);
    }
    if (h.online && h.motion_udp_enabled) {
      const reach = h.motion_udp && h.motion_udp.reachable === true;
      pills.push(`<span class="state-pill ${reach ? 'ok' : 'warn'}">${reach ? 'UDP✓' : 'UDP✕'}</span>`);
    }
    if (h.online && h.nav_input) {
      pills.push(`<span class="state-pill">${esc(h.nav_input)}</span>`);
    }
    (h.active_faults || []).forEach(f => {
      const fatal = f.level === 'ERROR' || f.level === 'FATAL';
      pills.push(`<span class="fault-pill ${fatal ? 'fatal' : 'warn'}">${esc(f.code || f.level || 'FAULT')}</span>`);
    });
    return `<div style="display: flex; flex-wrap: wrap; gap: 4px;">${pills.join('')}</div>`;
  },

  render() {
    this._renderChips();
    const tbody = document.getElementById('ops-robots-table-body');
    const countBadge = document.getElementById('ops-robots-count');
    const rc = this._rc();
    if (countBadge) countBadge.textContent = `${rc ? rc.fleet.length : 0} 台`;
    if (!tbody || !rc) return;
    const esc = window.escapeHtml ? escapeHtml : (v) => String(v ?? '');

    if (rc.fleet.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="5" class="ops-empty-hint" style="text-align: center; padding: 18px 12px;">
            暂未配置机器人，请在上方填写编号与 IP 后添加，或点击「🔍 扫描局域网」
          </td>
        </tr>`;
      return;
    }

    const defPort = rc.defaultPort || 8090;
    tbody.innerHTML = '';
    rc.fleet.forEach(r => {
      const h = rc.healthMap[r.id];
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><span class="ops-robot-id-badge">🤖 ${esc(r.id)}</span></td>
        <td class="ops-mono-cell">${esc(r.ip || '未配置')}</td>
        <td class="ops-mono-cell">${esc(r.port || defPort)}</td>
        <td>${this._buildStatusHtml(r, h)}</td>
        <td>
          <div class="ops-btn-group">
            <button type="button" class="btn btn-secondary btn-xs" data-act="edit">✏️ 修改</button>
            <button type="button" class="btn btn-secondary btn-xs" data-act="probe">📡 探测</button>
            <button type="button" class="btn btn-danger btn-xs" data-act="del">🗑️ 删除</button>
          </div>
        </td>`;
      tr.querySelector('[data-act="edit"]')?.addEventListener('click', () => this.startEdit(r.id));
      tr.querySelector('[data-act="probe"]')?.addEventListener('click', () => this.probeSingle(r.id));
      tr.querySelector('[data-act="del"]')?.addEventListener('click', () => this.deleteRobot(r.id));
      tbody.appendChild(tr);
    });
  }
};

window.TabRobots = TabRobots;
