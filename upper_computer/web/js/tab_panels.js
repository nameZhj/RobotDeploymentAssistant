/**
 * Tab Panel 独立功能处理器
 * 每个 Tab 独立调用 API 并操作自己专属的 DOM 元素，
 * 与向导弹窗 (Wizard) 共用 API 但不共用 DOM 元素 ID。
 */

// ===========================================
// Tab 网络扫描与网卡配置
// ===========================================
const TabNetwork = {
  _eventsBound: false,
  _detecting: false,
  _scanning: false,
  _lastScanTime: '',
  _lastScanError: '',
  _wifiNetworks: [],
  _savedProfiles: {},
  _wifiState: {},
  _localEthStatus: null,
  _activeTransport: 'none',
  _selectedSsid: '',

  async init() {
    this._bindEvents();
    this.onWifiIpv4ModeChange();
    await this.loadNics();
    await this.loadWindowsCh341();
    await this.detectTransportAndLoad();
  },

  _bindEvents() {
    if (this._eventsBound) return;
    this._eventsBound = true;
    const passEl = document.getElementById('tp-wifi-password');
    if (passEl) {
      passEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          this.connectRobotWifi();
        }
      });
    }
  },

  _transportLabel(transport) {
    if (transport === 'wired_http') return '有线宽带 HTTP';
    if (transport === 'wifi_http') return '无线局域网 HTTP';
    if (transport === 'lora_serial') return 'LoRa 串口';
    return '未连接';
  },

  _applyTransportBadge(transport, meta = {}) {
    const badge = document.getElementById('tp-transport-badge');
    const desc = document.getElementById('tp-transport-desc');
    const t = transport || 'none';
    if (badge) {
      if (t === 'wired_http') {
        const lat = typeof meta.latency_ms === 'number' && meta.latency_ms >= 0 ? ` · ${meta.latency_ms}ms` : '';
        const host = meta.host || meta.wired_host || meta.http_host || '192.168.123.164';
        badge.textContent = `有线连接 (${host}${lat})`;
        badge.className = 'card-badge transport-wired';
      } else if (t === 'wifi_http') {
        const lat = typeof meta.latency_ms === 'number' && meta.latency_ms >= 0 ? ` · ${meta.latency_ms}ms` : '';
        const host = meta.host || meta.wifi_host || meta.http_host || '';
        badge.textContent = `Wi-Fi${host ? ` (${host}${lat})` : ''}`;
        badge.className = 'card-badge transport-wifi';
      } else if (t === 'lora_serial') {
        const port = meta.port || meta.lora_port || 'LoRa';
        badge.textContent = `LoRa 串口 (${port})`;
        badge.className = 'card-badge transport-lora';
      } else {
        badge.textContent = '未连接';
        badge.className = 'card-badge transport-none';
      }
    }
    if (desc && meta.message) {
      desc.textContent = meta.message;
    }
  },

  _isForbiddenIfname(ifname) {
    const low = String(ifname || '').trim().toLowerCase();
    return low === 'lo' || low.startsWith('eth') || low.startsWith('en') || low.startsWith('docker') || low.startsWith('br-') || low.startsWith('veth') || low.startsWith('tun') || low.startsWith('tap');
  },

  async detectTransportAndLoad() {
    if (this._detecting) return null;
    this._detecting = true;
    const badge = document.getElementById('tp-transport-badge');
    const desc = document.getElementById('tp-transport-desc');
    const ethBtn = document.getElementById('tp-btn-set-pc-eth-static');
    if (badge) {
      badge.textContent = '检测中...';
      badge.className = 'card-badge';
    }
    try {
      const res = await API.wifiTransportStatus(this._wifiIfname());
      this._activeTransport = res.active_transport || 'none';
      this._savedProfiles = res.saved_profiles || {};
      this._wifiState = res.wifi_state || {};
      this._localEthStatus = res.local_eth_status || null;

      const activeMeta = this._activeTransport === 'wired_http'
        ? (res.wired || {})
        : (this._activeTransport === 'wifi_http' ? (res.wifi_http || {}) : (res.lora || {}));
      this._applyTransportBadge(this._activeTransport, { ...activeMeta, message: res.message || '' });

      const nicReady = !!(this._localEthStatus && this._localEthStatus.nic_ready);
      if (ethBtn) {
        ethBtn.classList.toggle('needs-attention', res.active_transport === 'none' && !nicReady);
      }

      this._updateWifiIpLabel(this._wifiState);
      this._renderWiredReadonly(res.wired_interfaces || []);
      await this._syncRobotControlFleet(res);
      this.appendWifiLog(`通道检测: ${res.message || res.active_transport}`, res.ok ? 'success' : 'info');

      if (res.ok) {
        await this.scanRobotWifi(false);
      } else {
        this._wifiNetworks = [];
        this._lastScanError = '';
        this.renderWifiCards();
      }
      return res;
    } catch (err) {
      if (badge) {
        badge.textContent = '探测失败';
        badge.className = 'card-badge transport-none';
      }
      if (desc) desc.textContent = `通道探测异常: ${err.message}`;
      this.appendWifiLog(`通道探测异常: ${err.message}`, 'error');
      return null;
    } finally {
      this._detecting = false;
    }
  },

  togglePcTools() {
    const drawer = document.getElementById('tp-pc-tools-drawer');
    const btn = document.getElementById('tp-btn-toggle-pc-tools');
    if (!drawer) return;
    const isHidden = drawer.style.display === 'none' || getComputedStyle(drawer).display === 'none';
    drawer.style.display = isHidden ? 'block' : 'none';
    if (btn) btn.setAttribute('aria-expanded', isHidden ? 'true' : 'false');
  },

  async setPcEthStatic() {
    let nicName = document.getElementById('tp-nic-select')?.value || '';
    if (!nicName && this._localEthStatus) {
      nicName = this._localEthStatus.suggested_nic || this._localEthStatus.ready_nic || '';
    }
    if (!nicName) {
      await this.loadNics();
      nicName = document.getElementById('tp-nic-select')?.value || '';
    }
    if (!nicName) {
      showToast('未检测到可用的本机有线网卡，请先插入网线或展开「本机网卡/串口」选择', 'warning');
      return;
    }
    const ethBtn = document.getElementById('tp-btn-set-pc-eth-static');
    if (ethBtn) ethBtn.disabled = true;
    this.appendWifiLog(`正在将本机物理有线口 [${nicName}] 设为 192.168.123.200/24 ...`);
    try {
      const res = await API.configureNic(nicName, '192.168.123.200');
      if (res.success) {
        this.appendWifiLog(`${res.msg || '本机有线口配置成功，正在重新探测下位机...'}`, 'success');
        await this.loadNics();
        setTimeout(() => { this.detectTransportAndLoad(); }, 600);
      } else {
        this.appendWifiLog(`本机网卡配置失败: ${res.msg}`, 'error');
        showToast(`配置失败: ${res.msg}`, 'error');
      }
    } catch (err) {
      this.appendWifiLog(`本机网卡配置异常: ${err.message}`, 'error');
      showToast(`网卡配置异常: ${err.message}`, 'error');
    } finally {
      if (ethBtn) ethBtn.disabled = false;
    }
  },

  setStatic() {
    return this.setPcEthStatic();
  },

  _renderWiredReadonly(wiredList) {
    const el = document.getElementById('tp-wired-readonly-list');
    if (!el) return;
    if (!Array.isArray(wiredList) || wiredList.length === 0) {
      el.innerHTML = '<span style="color: var(--text-muted);">eth0 固定只读，仅配置无线网卡</span>';
      return;
    }
    el.innerHTML = '';
    wiredList.forEach((w) => {
      const pill = document.createElement('span');
      pill.className = 'wired-readonly-pill';
      const devName = w.device || w.ifname || 'eth0';
      const ipText = w.ip_cidr || (w.ip_address ? `${w.ip_address}${w.prefix ? '/' + w.prefix : ''}` : (w.ip || w.state || '无 IP'));
      pill.textContent = `${devName}: ${ipText} (只读)`;
      el.appendChild(pill);
    });
  },

  async autoConnect() {
    const select = document.getElementById('tp-nic-select');
    const nicName = select ? select.value : '';
    showToast('正在执行断网自愈与自动连接...', 'info', 3000);
    if (nicName) {
      showToast('提示：自动连接由后端自动探测网卡与目标 IP，下拉选择的网卡不参与本次连接', 'warning', 3500);
    }
    try {
      const res = await API.autoConnect(true);
      if (res.connected) {
        showToast(res.msg, 'success', 3500);
        App.updateStatus();
        this.loadNics();
      } else {
        if (res.msg && (res.msg.includes('管理员') || res.msg.includes('权限'))) {
          showToast(res.msg, 'error', 6000);
        } else {
          showToast(res.msg || '未探测到在线机器人', 'warning', 3500);
        }
      }
    } catch (err) {
      showToast(`自愈连接异常: ${err.message}`, 'error');
    }
  },

  async loadWindowsCh341() {
    const statusEl = document.getElementById('tp-win-ch341-status');
    if (!statusEl) return;
    try {
      const res = await API.checkWindowsCh341();
      if (res.success && res.data) {
        const data = res.data;
        if (data.ports && data.ports.length > 0) {
          const portNames = data.ports.map(p => `${p.port} (${p.device.replace('\\Device\\', '')})`).join(', ');
          statusEl.innerHTML = `<span style="color: var(--accent-green); font-weight: bold;">已识别串口：${escapeHtml(portNames)}</span>`;
        } else {
          statusEl.innerHTML = `<span style="color: var(--text-muted);">未检测到串口设备，可点击右侧安装驱动</span>`;
        }
      }
    } catch (e) {
      console.error('检测 Windows 串口失败:', e);
    }
  },

  async installWindowsCh341() {
    try {
      const res = await API.installWindowsCh341();
      if (res.success) {
        alert(res.msg || 'Windows CH341 驱动安装程序已启动，请在弹窗中点击【安装】完成驱动安装。');
        setTimeout(() => this.loadWindowsCh341(), 4000);
      } else {
        alert(`启动驱动安装程序失败: ${res.msg}`);
      }
    } catch (err) {
      alert(`安装驱动异常: ${err.message}`);
    }
  },

  async loadNics() {
    const select = document.getElementById('tp-nic-select');
    if (!select) return;
    try {
      const res = await API.getInterfaces();
      select.innerHTML = '';
      if (!res.interfaces || res.interfaces.length === 0) {
        select.innerHTML = '<option value="">未找到可用网卡</option>';
        return;
      }
      const candidates = res.interfaces.filter(n => !n.is_loopback);
      const preferredName = this._localEthStatus?.ready_nic || this._localEthStatus?.suggested_nic || '';
      for (const nic of candidates) {
        const opt = document.createElement('option');
        opt.value = nic.name;
        opt.textContent = `${nic.name}  (${nic.ip || '未分配IP'} / ${nic.is_up ? '已连接' : '未连接'})`;
        if ((preferredName && nic.name === preferredName) || (!preferredName && nic.is_robot_subnet)) {
          opt.selected = true;
        }
        select.appendChild(opt);
      }
    } catch (err) {
      console.error('获取网卡列表失败:', err);
    }
  },

  async scan() {
    const btn = document.getElementById('tp-btn-scan');
    const listEl = document.getElementById('tp-scan-results');
    if (btn) btn.disabled = true;
    this.setScanCount(null);
    if (listEl) listEl.innerHTML = '<div class="ops-empty-hint" style="padding: 10px 2px; color: var(--accent-cyan);">正在扫描 Wi-Fi 局域网下位机 HTTP 服务 (8090)...</div>';

    try {
      const res = await API.scanLanHttpRobots('', 8090);
      if (btn) btn.disabled = false;
      const devices = res.devices || [];
      this.setScanCount(devices.length);
      if (devices.length === 0) {
        if (listEl) listEl.innerHTML = `
          <div class="ops-empty-hint" style="padding: 10px 2px; color: var(--accent-yellow);">
            未在网段 ${escapeHtml(res.subnet || 'Wi-Fi 局域网')} 发现运行下位机 HTTP(8090) 的机器人，请确认处于同一 Wi-Fi 且下位机已启动。
          </div>
        `;
        return;
      }
      if (listEl) {
        listEl.innerHTML = '';
        for (const dev of devices) {
          const row = document.createElement('div');
          row.className = 'card scan-device-row';
          const left = document.createElement('div');
          left.style.cssText = 'min-width: 0; flex: 1;';
          const line1 = document.createElement('div');
          line1.style.cssText = 'font-weight: 700; color: #ffffff; font-family: monospace; font-size: 0.84rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;';
          line1.textContent = `[${dev.robot_id}] http://${dev.ip}:${dev.port}`;
          const line2 = document.createElement('div');
          line2.style.cssText = 'font-size: 0.72rem; color: #9ca3af; margin-top: 2px;';
          line2.textContent = `控制权: ${dev.authority} · ROS: ${dev.ros_master_reachable ? '在线' : '离线'}`;
          left.appendChild(line1);
          left.appendChild(line2);
          const bindBtn = document.createElement('button');
          bindBtn.className = 'btn btn-primary btn-xs';
          bindBtn.textContent = '绑定 HTTP';
          bindBtn.addEventListener('click', () => TabNetwork.bindDiscoveredHttp(dev.robot_id, dev.ip, dev.port));
          row.appendChild(left);
          row.appendChild(bindBtn);
          listEl.appendChild(row);
        }
      }
    } catch (err) {
      if (btn) btn.disabled = false;
      if (listEl) listEl.innerHTML = `<div style="padding: 12px; color: var(--accent-red);">扫描失败: ${escapeHtml(err.message)}</div>`;
    }
  },

  async bindDiscoveredHttp(robotId, ip, port = 8090) {
    try {
      const res = await API.bindHttpRobot(robotId, ip, port);
      if (res && res.success) {
        if (typeof RobotControl !== 'undefined') RobotControl.upsertRobotEndpoint(robotId, ip, port);
        this.appendWifiLog(`已绑定 [${robotId}] -> http://${ip}:${port} 至 Wi-Fi HTTP 群控`, 'success');
        if (typeof App !== 'undefined' && App.updateStatus) App.updateStatus();
      }
    } catch (err) {
      showToast(`绑定 HTTP 失败: ${err.message}`, 'error');
    }
  },

  connectDevice(ip, port) {
    const hostInput = document.getElementById('input-host');
    const portInput = document.getElementById('input-port');
    if (hostInput) hostInput.value = ip;
    if (portInput) portInput.value = port;
    App.connect();
  },

  async setDhcp() {
    const select = document.getElementById('tp-nic-select');
    const nicName = select ? select.value : '';
    if (!nicName) return;
    this.appendWifiLog(`正在将本机网卡 [${nicName}] 恢复为 DHCP ...`);
    try {
      const res = await API.restoreDhcp(nicName);
      this.appendWifiLog(res.success ? `${res.msg}` : `恢复失败: ${res.msg}`, res.success ? 'success' : 'error');
      if (res.success) await this.loadNics();
    } catch (err) {
      showToast(`恢复异常: ${err.message}`, 'error');
    }
  },

  clearConsole() {
    const el = document.getElementById('tp-network-console');
    if (el) {
      el.innerHTML = '<div class="log-info">控制台已清空。就绪。</div>';
    }
  },

  setScanCount(n) {
    const el = document.getElementById('tp-scan-count');
    if (!el) return;
    el.textContent = (n === null || n === undefined) ? '扫描中…' : `${n} 台`;
  },

  appendWifiLog(msg, level = 'info') {
    const el = document.getElementById('tp-network-console');
    if (!el) return;
    const row = document.createElement('div');
    row.className = level === 'error' ? 'log-error' : (level === 'success' ? 'log-success' : 'log-info');
    row.style.whiteSpace = 'pre-wrap';
    row.textContent = msg;
    el.appendChild(row);
    el.scrollTop = el.scrollHeight;
  },

  _wifiIfname() {
    const el = document.getElementById('tp-wifi-ifname');
    return (el && el.value.trim()) ? el.value.trim() : 'wlan0';
  },

  onWifiIpv4ModeChange() {
    const mode = document.getElementById('tp-wifi-ipv4-mode')?.value || 'manual';
    const isAuto = mode === 'auto';
    ['tp-wifi-static-ip', 'tp-wifi-netmask', 'tp-wifi-gateway', 'tp-wifi-dns'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.disabled = isAuto;
    });
  },

  _updateWifiIpLabel(state) {
    const el = document.getElementById('tp-wifi-current-ip');
    if (!el) return;
    const ip = (state && state.ip_address) ? state.ip_address : '';
    if (ip) {
      const conn = state.ssid || state.connection || '';
      el.textContent = conn ? `${ip} (${conn})` : ip;
      el.dataset.ip = ip;
    } else {
      el.textContent = '未知';
      delete el.dataset.ip;
    }
  },

  filterWifiList() {
    this.renderWifiCards();
  },

  renderWifiCards() {
    const listEl = document.getElementById('tp-wifi-ap-list');
    const countEl = document.getElementById('tp-wifi-ap-count');
    if (!listEl) return;

    const query = (document.getElementById('tp-wifi-search')?.value || '').trim().toLowerCase();
    const all = Array.isArray(this._wifiNetworks) ? this._wifiNetworks : [];
    const filtered = query ? all.filter(n => String(n.ssid || '').toLowerCase().includes(query)) : all;

    if (countEl) {
      const timeSuffix = this._lastScanTime ? ` · ${this._lastScanTime}` : '';
      countEl.textContent = query && all.length > 0
        ? `${filtered.length}/${all.length} 个${timeSuffix}`
        : `${filtered.length} 个${timeSuffix}`;
    }
    listEl.innerHTML = '';

    if (filtered.length === 0) {
      const hint = document.createElement('div');
      hint.className = 'ops-empty-hint';
      hint.style.cssText = 'padding: 16px 8px; text-align: center;';
      if (all.length === 0) {
        if (this._lastScanError) {
          hint.textContent = `扫描失败：${this._lastScanError}`;
        } else if (this._activeTransport === 'none') {
          hint.textContent = '未检测到可用通道，连接后点击「刷新」获取热点。';
        } else {
          hint.textContent = '未扫描到可用 Wi-Fi，请点击「刷新」重试。';
        }
      } else {
        hint.textContent = `当前筛选条件下无匹配热点（共 ${all.length} 个已扫描热点）。`;
      }
      listEl.appendChild(hint);
      return;
    }

    filtered.forEach((net) => {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'wifi-ap-item';
      if (net.ssid && net.ssid === this._selectedSsid) item.classList.add('selected');
      if (net.in_use) item.classList.add('in-use');

      const left = document.createElement('div');
      left.className = 'wifi-ap-main';

      const titleRow = document.createElement('div');
      titleRow.className = 'wifi-ap-title';
      titleRow.textContent = net.ssid;

      const badges = document.createElement('div');
      badges.className = 'wifi-ap-badges';
      if (!net.security || net.security === 'OPEN' || net.security === '--') {
        const b = document.createElement('span');
        b.className = 'wifi-tag';
        b.textContent = '开放';
        badges.appendChild(b);
      }
      if (net.in_use) {
        const b = document.createElement('span');
        b.className = 'wifi-tag wifi-tag-connected';
        b.textContent = '已连接';
        badges.appendChild(b);
      }
      if (net.dual_band) {
        const b = document.createElement('span');
        b.className = 'wifi-tag wifi-tag-saved';
        b.textContent = net.is_5ghz ? '双频·5G优先' : '双频·2.4G降级';
        badges.appendChild(b);
      } else if (net.is_5ghz) {
        const b = document.createElement('span');
        b.className = 'wifi-tag wifi-tag-saved';
        b.textContent = '5GHz';
        badges.appendChild(b);
      } else if (net.band === '2.4GHz') {
        const b = document.createElement('span');
        b.className = 'wifi-tag';
        b.textContent = '2.4G降级';
        badges.appendChild(b);
      }
      if (net.saved || net.saved_ipv4 || this._savedProfiles[net.ssid]) {
        const b = document.createElement('span');
        b.className = 'wifi-tag wifi-tag-saved';
        b.textContent = '已保存IP';
        badges.appendChild(b);
      }

      const meta = document.createElement('div');
      meta.className = 'wifi-ap-meta';
      const sig = typeof net.signal === 'number' ? `${net.signal}%` : '--';
      const band = net.band || net.frequency || net.freq || '';
      const sec = net.security || 'OPEN';
      meta.textContent = [sig, band, sec].filter(Boolean).join(' · ');

      left.appendChild(titleRow);
      left.appendChild(badges);

      item.appendChild(left);
      item.appendChild(meta);
      item.addEventListener('click', () => this.selectWifiNetwork(net));
      listEl.appendChild(item);
    });
  },

  selectWifiNetwork(net) {
    if (!net || !net.ssid) return;
    this._selectedSsid = net.ssid;

    const ssidEl = document.getElementById('tp-wifi-ssid');
    if (ssidEl) ssidEl.value = net.ssid;

    const profile = net.saved_ipv4 || net.saved_profile || this._savedProfiles[net.ssid] || null;
    const profIp = profile ? (profile.ip_address || profile.address || '') : '';
    const modeEl = document.getElementById('tp-wifi-ipv4-mode');
    const ipEl = document.getElementById('tp-wifi-static-ip');
    const maskEl = document.getElementById('tp-wifi-netmask');
    const gwEl = document.getElementById('tp-wifi-gateway');
    const dnsEl = document.getElementById('tp-wifi-dns');
    const hintEl = document.getElementById('tp-wifi-profile-hint');

    if (profile && profile.method === 'manual' && profIp) {
      if (modeEl) modeEl.value = 'manual';
      if (ipEl) ipEl.value = profIp;
      if (maskEl) maskEl.value = profile.netmask || '255.255.255.0';
      if (gwEl) gwEl.value = profile.gateway || '';
      if (dnsEl) dnsEl.value = Array.isArray(profile.dns) ? profile.dns.join(', ') : (profile.dns || '');
      if (hintEl) hintEl.textContent = `已自动填入 [${net.ssid}] 的静态 IP`;
    } else if (net.in_use && this._wifiState && this._wifiState.ip_address) {
      const liveManual = this._wifiState.ipv4_method === 'manual';
      if (modeEl) modeEl.value = liveManual ? 'manual' : 'auto';
      if (ipEl) ipEl.value = liveManual ? this._wifiState.ip_address : '';
      if (maskEl) maskEl.value = '255.255.255.0';
      if (gwEl) gwEl.value = '';
      if (dnsEl) dnsEl.value = '';
      if (hintEl) hintEl.textContent = `已连接 (${this._wifiState.ip_address})`;
    } else {
      if (modeEl) modeEl.value = 'auto';
      if (ipEl) ipEl.value = '';
      if (maskEl) maskEl.value = '255.255.255.0';
      if (gwEl) gwEl.value = '';
      if (dnsEl) dnsEl.value = '';
      if (hintEl) hintEl.textContent = `已选中 [${net.ssid}] · DHCP 自动`;
    }
    this.onWifiIpv4ModeChange();
    this.renderWifiCards();

    const pwdEl = document.getElementById('tp-wifi-password');
    if (pwdEl) {
      pwdEl.focus();
      if (typeof pwdEl.select === 'function') pwdEl.select();
    }
  },

  toggleWifiPasswordVisibility() {
    const pwdEl = document.getElementById('tp-wifi-password');
    const btn = document.getElementById('tp-btn-toggle-wifi-pwd');
    if (!pwdEl) return;
    const show = pwdEl.type === 'password';
    pwdEl.type = show ? 'text' : 'password';
    if (btn) btn.textContent = show ? '隐藏' : '显示';
  },

  onSelectWifiAp(ssid) {
    const found = (this._wifiNetworks || []).find(n => n.ssid === ssid);
    if (found) {
      this.selectWifiNetwork(found);
      return;
    }
    const el = document.getElementById('tp-wifi-ssid');
    if (el && ssid) el.value = ssid;
  },

  async _syncRobotControlFleet(res) {
    if (res && Array.isArray(res.synced_fleet) && window.RobotControl) {
      if (typeof RobotControl.syncFleetFromBackend === 'function') {
        await RobotControl.syncFleetFromBackend();
      }
      if (typeof RobotControl.renderTargetCards === 'function') RobotControl.renderTargetCards();
      if (typeof RobotControl.refreshFleetHealth === 'function') RobotControl.refreshFleetHealth(false);
    }
  },

  async probeRobotWifi() {
    const ifname = this._wifiIfname();
    if (this._isForbiddenIfname(ifname)) {
      showToast(`安全保护：禁止操作有线/系统网卡 ${ifname}`, 'error');
      return;
    }
    this.appendWifiLog(`[${this._transportLabel(this._activeTransport)}] 正在探测机器人无线网卡 (${ifname}) ...`);
    try {
      const res = await API.wifiProbe(ifname);
      if (res.transport) this._activeTransport = res.transport;
      if (res.state) {
        this._wifiState = res.state;
        this._updateWifiIpLabel(res.state);
      }
      if (res.saved_profiles) this._savedProfiles = res.saved_profiles;
      if (res.wired_interfaces) this._renderWiredReadonly(res.wired_interfaces);
      await this._syncRobotControlFleet(res);
      this.appendWifiLog(res.message || '探测完成', res.success ? 'success' : 'error');
    } catch (err) {
      this.appendWifiLog(`网卡探测异常: ${err.message}`, 'error');
    }
  },

  async scanRobotWifi(showFeedback = true) {
    if (this._scanning) return;
    const ifname = this._wifiIfname();
    if (this._isForbiddenIfname(ifname)) {
      showToast(`安全保护：禁止操作有线/系统网卡 ${ifname}`, 'error');
      return;
    }
    this._scanning = true;
    this._lastScanError = '';
    const btn = document.getElementById('tp-btn-wifi-scan');
    const listEl = document.getElementById('tp-wifi-ap-list');
    const prevBtnText = btn ? btn.textContent : '刷新';
    if (btn) {
      btn.disabled = true;
      btn.textContent = '扫描中...';
    }
    if (listEl) {
      listEl.innerHTML = '<div class="ops-empty-hint" style="padding: 18px 8px; text-align: center;">正在扫描附近 Wi-Fi 热点...</div>';
    }
    this.appendWifiLog(`[${this._transportLabel(this._activeTransport)}] 正在通过 ${ifname} 扫描周围 Wi-Fi ...`);
    try {
      const res = await API.wifiScan(ifname, 'yes');
      if (res.transport) {
        this._activeTransport = res.transport;
        this._applyTransportBadge(res.transport, res);
      }
      if (res.success) {
        this._wifiNetworks = Array.isArray(res.networks) ? res.networks : [];
        const now = new Date();
        const pad = (v) => String(v).padStart(2, '0');
        this._lastScanTime = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
        this._lastScanError = '';
        this.renderWifiCards();
        this.appendWifiLog(res.message || `共发现 ${this._wifiNetworks.length} 个 Wi-Fi`, 'success');
        if (showFeedback) {
          showToast(`Wi-Fi 列表已刷新，共发现 ${this._wifiNetworks.length} 个热点`, 'success');
        }
      } else {
        const errMsg = res.message || res.msg || 'Wi-Fi 扫描失败';
        this._lastScanError = errMsg;
        if (!Array.isArray(this._wifiNetworks) || this._wifiNetworks.length === 0) {
          this._wifiNetworks = [];
        }
        this.renderWifiCards();
        this.appendWifiLog(errMsg, 'error');
        showToast(errMsg, 'error');
      }
    } catch (err) {
      const errMsg = `Wi-Fi 扫网异常: ${err.message}`;
      this._lastScanError = errMsg;
      this.renderWifiCards();
      this.appendWifiLog(errMsg, 'error');
      showToast(errMsg, 'error');
    } finally {
      this._scanning = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = prevBtnText || '刷新';
      }
    }
  },

  _readOptionalIpv4Payload() {
    const mode = document.getElementById('tp-wifi-ipv4-mode')?.value || 'auto';
    if (mode !== 'manual') return { valid: true, ipv4: { method: 'auto' } };
    const address = (document.getElementById('tp-wifi-static-ip')?.value || '').trim();
    const netmask = (document.getElementById('tp-wifi-netmask')?.value || '').trim() || '255.255.255.0';
    const gateway = (document.getElementById('tp-wifi-gateway')?.value || '').trim();
    const dns = (document.getElementById('tp-wifi-dns')?.value || '').trim();
    if (!address) {
      return { valid: false, error: '当前为静态 Wi-Fi IP 模式，请填写目标 IP（或切换为 DHCP 自动）' };
    }
    if (address.startsWith('192.168.123.')) {
      return { valid: false, error: '禁止将 Wi-Fi 设为 192.168.123.x：该网段为机器人有线宽带只读管理段' };
    }
    return { valid: true, ipv4: { method: 'manual', address, netmask, gateway, dns } };
  },

  async connectRobotWifi() {
    const ssid = (document.getElementById('tp-wifi-ssid')?.value || '').trim();
    const password = document.getElementById('tp-wifi-password')?.value || '';
    const ifname = this._wifiIfname();
    if (this._isForbiddenIfname(ifname)) {
      showToast(`安全保护：禁止操作有线/系统网卡 ${ifname}`, 'error');
      return;
    }
    if (!ssid) {
      showToast('请先从左侧列表选择或手动输入 Wi-Fi 名称', 'warning');
      return;
    }
    const ipCheck = this._readOptionalIpv4Payload();
    if (!ipCheck.valid) {
      showToast(ipCheck.error, 'warning');
      return;
    }

    const btn = document.getElementById('tp-btn-wifi-connect');
    if (btn) btn.disabled = true;
    this.appendWifiLog(`[${this._transportLabel(this._activeTransport)}] 正在连接 Wi-Fi: ${ssid} (${ifname}) ...`);
    try {
      const res = await API.wifiConnect(ssid, password, ifname, ipCheck.ipv4);
      if (res.transport) {
        this._activeTransport = res.transport;
        this._applyTransportBadge(res.transport, res);
      }
      if (res.switching_over_wifi) {
        const ipEl = document.getElementById('tp-wifi-current-ip');
        if (ipEl) {
          ipEl.textContent = '切换中（请连至目标 Wi-Fi 后重新检测）';
          delete ipEl.dataset.ip;
        }
        this.appendWifiLog(`${res.message || '已通过当前 Wi-Fi 下发切换指令'}`, 'success');
        showToast('切换指令已送达机器人，请切换电脑 Wi-Fi 后点击「重新检测」', 'success', 4500);
        return;
      }
      if (res.state) {
        this._wifiState = res.state;
        this._updateWifiIpLabel(res.state);
      }
      await this._syncRobotControlFleet(res);
      this.appendWifiLog(res.message || (res.success ? '连接成功' : '连接失败'), res.success ? 'success' : 'error');
      if (res.success) {
        await this.scanRobotWifi();
      } else {
        showToast(res.message || '连接 Wi-Fi 失败', 'error');
      }
    } catch (err) {
      this.appendWifiLog(`连接 Wi-Fi 异常: ${err.message}`, 'error');
      showToast(`连接 Wi-Fi 异常: ${err.message}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  async setRobotWifiIpv4() {
    const ifname = this._wifiIfname();
    if (this._isForbiddenIfname(ifname)) {
      showToast(`安全保护：严禁修改有线/系统网卡 ${ifname}`, 'error');
      return;
    }
    const method = document.getElementById('tp-wifi-ipv4-mode')?.value || 'manual';
    const address = (document.getElementById('tp-wifi-static-ip')?.value || '').trim();
    const netmask = (document.getElementById('tp-wifi-netmask')?.value || '').trim();
    const gateway = (document.getElementById('tp-wifi-gateway')?.value || '').trim();
    const dns = (document.getElementById('tp-wifi-dns')?.value || '').trim();
    if (method === 'manual' && address.startsWith('192.168.123.')) {
      showToast('禁止与有线管理段 192.168.123.0/24 重叠', 'error');
      return;
    }
    const btn = document.getElementById('tp-btn-wifi-ipv4');
    if (btn) btn.disabled = true;
    this.appendWifiLog(`[${this._transportLabel(this._activeTransport)}] 正在设置 ${ifname} 无线 IPv4 (${method}) ...`);
    try {
      const res = await API.wifiSetIpv4({ ifname, method, address, netmask, gateway, dns });
      if (res.transport) {
        this._activeTransport = res.transport;
        this._applyTransportBadge(res.transport, res);
      }
      if (res.switching_over_wifi) {
        this.appendWifiLog(`${res.message || '已通过当前 Wi-Fi 应用无线 IP 修改'}`, 'success');
        showToast('无线 IP 修改指令已送达机器人，请重新检测新地址', 'success', 4000);
        return;
      }
      if (res.state) {
        this._wifiState = res.state;
        this._updateWifiIpLabel(res.state);
      }
      await this._syncRobotControlFleet(res);
      this.appendWifiLog(res.message || '配置完成', res.success ? 'success' : 'error');
      if (!res.success) showToast(res.message || 'IPv4 配置失败', 'error');
    } catch (err) {
      this.appendWifiLog(`IPv4 配置异常: ${err.message}`, 'error');
      showToast(`IPv4 配置异常: ${err.message}`, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  async switchSshToWifiIp() {
    const el = document.getElementById('tp-wifi-current-ip');
    const ip = (el && el.dataset && el.dataset.ip) ? el.dataset.ip : (document.getElementById('tp-wifi-static-ip')?.value || '').trim();
    if (!ip) {
      showToast('尚未获取到机器人无线 IP，请先连接 Wi-Fi 或填写静态 IP', 'warning');
      return;
    }
    const idRaw = document.getElementById('tp-wifi-bind-id')?.value || 'A';
    const idCheck = window.validateRobotId
      ? window.validateRobotId(idRaw)
      : { valid: !!idRaw.trim(), cleanId: idRaw.trim().toUpperCase(), error: '编号不能为空' };
    if (!idCheck.valid) {
      showToast(`绑定编号无效: ${idCheck.error}`, 'error');
      return;
    }
    const robotId = idCheck.cleanId;
    try {
      const res = await API.bindHttpRobot(robotId, ip, 8090);
      if (res && res.success) {
        if (typeof RobotControl !== 'undefined') RobotControl.upsertRobotEndpoint(robotId, ip, 8090);
        this.appendWifiLog(`已将无线 IP ${ip}:8090 绑定至 Robot ${robotId} (Wi-Fi HTTP 群控通道)`, 'success');
        if (typeof App !== 'undefined' && App.updateStatus) App.updateStatus();
      } else {
        showToast(`绑定 HTTP 失败: ${res?.msg || '未知原因'}`, 'error');
      }
    } catch (err) {
      showToast(`绑定无线 HTTP 异常: ${err.message}`, 'error');
    }
  }
};


// ===========================================
// Tab 环境预检与修复
// ===========================================
const TabPrecheck = {
  async run() {
    const container = document.getElementById('tp-precheck-items');
    if (!container) return;
    container.innerHTML = '<div style="padding: 20px; color: var(--accent-cyan);">正在执行环境预检，请稍候...</div>';

    try {
      const res = await API.getPrecheck();
      if (!res.success || !res.data) {
        container.innerHTML = `<div style="padding: 20px; color: var(--accent-red);">预检失败: ${escapeHtml(res.msg || '未知错误')}</div>`;
        return;
      }
      const items = res.data.items || {};
      const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
      const copyTexts = [];
      let html = '';
      for (const key in items) {
        const item = items[key];
        const idx = copyTexts.length;
        let statusText = '[正常]';
        let statusColor = '#34d399';
        if (item.status === 'error') { statusText = '[异常]'; statusColor = '#f87171'; }
        else if (item.status === 'warning') { statusText = '[警告]'; statusColor = '#fbbf24'; }
        else if (item.status === 'info') { statusText = '[可选]'; statusColor = '#94a3b8'; }

        copyTexts.push(`【${item.name}】状态: ${item.status}\n指标/版本: ${item.version}\n说明: ${item.msg}`);
        html += `
          <div class="precheck-item-card" data-key="${esc(key)}">
            <div class="pc-head">
              <span class="pc-icon" style="color: ${statusColor}; font-size: 0.72rem; font-weight: 700;">${statusText}</span>
              <span class="pc-name" title="${esc(item.name)}">${esc(item.name)}</span>
              <div class="pc-actions">
                <button type="button" class="btn-copy-mini btn-copy-precheck" data-idx="${idx}" style="font-size: 0.68rem; padding: 1px 5px;" title="复制指标信息">复制</button>
                ${item.can_fix ? `<button type="button" class="btn btn-primary btn-xs btn-fix-precheck" data-key="${esc(key)}" style="font-size: 0.7rem; font-weight: 700; padding: 2px 6px; white-space: nowrap;">修复</button>` : ''}
              </div>
            </div>
            <span class="pc-version" title="${esc(item.version || '')}">${esc(item.version || '已就绪')}</span>
            <div class="pc-msg" title="${esc(item.msg || '')}">${esc(item.msg)}</div>
          </div>
        `;
      }
      container.innerHTML = html || '<div class="ops-empty-hint" style="padding: 20px;">没有预检数据</div>';

      // 复制 / 修复按钮通过 data 属性绑定：避免把含引号或 > 的文案拼进 onclick 属性导致标签被截断
      container.querySelectorAll('.btn-copy-precheck').forEach(btn => {
        btn.addEventListener('click', () => copyToClipboard(copyTexts[Number(btn.dataset.idx)], '指标信息已复制'));
      });
      container.querySelectorAll('.btn-fix-precheck').forEach(btn => {
        btn.addEventListener('click', () => this.fixItem(btn.dataset.key));
      });

      // 仅当存在可修复的下位机 CH341 异常时展示 SSH 修复按钮
      const btnHeaderFix = document.getElementById('btn-tp-fix-ch341');
      if (btnHeaderFix) {
        const needCh341Fix = !!(items.serial_ch341 && items.serial_ch341.can_fix);
        btnHeaderFix.style.display = needCh341Fix ? 'inline-block' : 'none';
        if (needCh341Fix) btnHeaderFix.textContent = '安装下位机 LoRa 驱动 (SSH)';
      }

      if (!res.data.all_passed) {
        showToast('检测到部分环境指标异常，请检查对应预检项', 'warning', 4000);
      }
    } catch (err) {
      container.innerHTML = `<div style="padding: 20px; color: var(--accent-red);">预检异常: ${err.message}</div>`;
    }
  },

  async fixItem(key) {
    if (key === 'serial_ch341') {
      this.fixCh341();
    } else if (key === 'docker') {
      this.fixDocker();
    }
  },

  async fixCh341() {
    const allFixBtns = document.querySelectorAll('#btn-wizard-fix-ch341, #btn-tp-fix-ch341, .btn-fix-ch341-item');
    allFixBtns.forEach(btn => {
      btn.disabled = true;
      if (!btn.dataset.origText) btn.dataset.origText = btn.innerHTML;
      btn.textContent = '正在修复 LoRa 通信环境...';
      btn.classList.add('loading');
    });

    showToast('正在启动 LoRa 串口与群控通信环境全面自愈修复...', 'info');
    const modal = document.getElementById('fix-stream-modal');
    const consoleEl = document.getElementById('fix-stream-console');
    const progressBar = document.getElementById('fix-step-progress-bar');
    const progressPct = document.getElementById('fix-step-percent');
    const progressTxt = document.getElementById('fix-step-status-text');
    const modalTitle = document.getElementById('fix-modal-title');
    const modalIcon = document.getElementById('fix-modal-icon');

    if (modalTitle) modalTitle.textContent = '正在执行 LoRa 串口驱动与群控通信环境深度自愈修复';
    if (modalIcon) modalIcon.textContent = '';
    if (progressBar) progressBar.style.width = '10%';
    if (progressPct) progressPct.textContent = '10%';
    if (progressTxt) progressTxt.textContent = '正在连接机器人并初始化修复环境...';

    if (modal) modal.style.display = 'flex';
    if (consoleEl) consoleEl.innerHTML = '<div class="log-info">[INFO] 准备开始 LoRa 通信自愈修复，下发指令并监听输出...</div>';

    const updateProgress = (line) => {
      if (!progressBar || !progressPct || !progressTxt) return;
      const l = line.toLowerCase();
      if (l.includes('step 1') || l.includes('检查 ch341 内核驱动')) {
        progressBar.style.width = '20%';
        progressPct.textContent = '20%';
        progressTxt.textContent = '[1/6] 检查与加载 CH341 Linux 内核驱动模块...';
      } else if (l.includes('step 2') || l.includes('配置 udev') || l.includes('权限')) {
        progressBar.style.width = '35%';
        progressPct.textContent = '35%';
        progressTxt.textContent = '[2/6] 配置 udev 规则并放行 0666 设备读写权限...';
      } else if (l.includes('step 3') || l.includes('lora_recv_group.yaml')) {
        progressBar.style.width = '50%';
        progressPct.textContent = '50%';
        progressTxt.textContent = '[3/6] 优化 lora_recv_group.yaml 串口稳定参数...';
      } else if (l.includes('step 4') || l.includes('热补丁') || l.includes('make.sh')) {
        progressBar.style.width = '70%';
        progressPct.textContent = '70%';
        progressTxt.textContent = '[4/6] 注入多端口自适应热补丁并编译 lora_recv_group...';
      } else if (l.includes('step 5') || l.includes('run_bg.sh')) {
        progressBar.style.width = '85%';
        progressPct.textContent = '85%';
        progressTxt.textContent = '[5/6] 写入自适应多节点扫描 run_bg.sh 启动与守护脚本...';
      } else if (l.includes('step 6') || l.includes('拉起 lora')) {
        progressBar.style.width = '95%';
        progressPct.textContent = '95%';
        progressTxt.textContent = '[6/6] 校验并守护拉起机载 LoRa 接收程序...';
      }
    };

    try {
      const res = await API.fixCh341();
      if (res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          if (consoleEl) {
            const div = document.createElement('div');
            div.className = isErr ? 'log-error' : 'log-info';
            div.textContent = line;
            consoleEl.appendChild(div);
            consoleEl.scrollTop = consoleEl.scrollHeight;
          }
          updateProgress(line);
        }, (ok) => {
          allFixBtns.forEach(btn => {
            btn.disabled = false;
            btn.innerHTML = btn.dataset.origText || '一键修复 LoRa 通信';
            btn.classList.remove('loading');
          });

          if (ok) {
            if (progressBar) progressBar.style.width = '100%';
            if (progressPct) progressPct.textContent = '100%';
            if (progressTxt) progressTxt.textContent = 'LoRa 串口与群控通信环境自愈修复成功！';
            showToast('LoRa 通信环境修复完成！', 'success', 3000);
            setTimeout(() => {
              const m = document.getElementById('fix-stream-modal');
              if (m) m.style.display = 'none';
              TabPrecheck.run();
            }, 1200);
          } else {
            if (progressTxt) progressTxt.textContent = '修复遇到问题，请检查日志输出';
            showToast('修复遇到问题，请检查日志', 'error', 4000);
            TabPrecheck.run();
          }
        }, () => {
          // W-5: SSE 断流兜底——复位按钮避免永久 disabled
          allFixBtns.forEach(btn => {
            btn.disabled = false;
            btn.innerHTML = btn.dataset.origText || '一键修复 LoRa 通信';
            btn.classList.remove('loading');
          });
          if (progressTxt) progressTxt.textContent = '日志流连接中断，请重试';
          showToast('修复日志流中断，请重试', 'error', 4000);
          TabPrecheck.run();
        });
      } else {
        allFixBtns.forEach(btn => {
          btn.disabled = false;
          btn.innerHTML = btn.dataset.origText || '一键修复 LoRa 通信';
          btn.classList.remove('loading');
        });
        showToast('启动修复任务失败: ' + (res.msg || '未知错误'), 'error');
      }
    } catch (err) {
      allFixBtns.forEach(btn => {
        btn.disabled = false;
        btn.innerHTML = btn.dataset.origText || '一键修复 LoRa 通信';
        btn.classList.remove('loading');
      });
      showToast('调用修复接口异常: ' + err.message, 'error');
    }
  },

  async fixDocker() {
    showToast('正在修复 Docker 环境...', 'info');
    const modal = document.getElementById('fix-stream-modal');
    const consoleEl = document.getElementById('fix-stream-console');
    if (modal) modal.style.display = 'flex';
    if (consoleEl) consoleEl.innerHTML = '<div class="log-info">正在修复 Docker...</div>';
    try {
      const res = await API.fixDocker();
      if (res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          if (consoleEl) {
            const div = document.createElement('div');
            div.className = isErr ? 'log-error' : 'log-info';
            div.textContent = line;
            consoleEl.appendChild(div);
            consoleEl.scrollTop = consoleEl.scrollHeight;
          }
        }, (ok) => {
          showToast(ok ? 'Docker 修复完成' : 'Docker 修复遇到问题', ok ? 'success' : 'error');
          TabPrecheck.run();
        }, () => {
          // W-5: SSE 断流兜底
          showToast('Docker 修复日志流中断，请重试', 'error');
          TabPrecheck.run();
        });
      }
    } catch (err) {
      showToast(`修复异常: ${err.message}`, 'error');
    }
  }
};


// ===========================================
// Tab 镜像与容器管理
// ===========================================
const TabImage = {
  uploadInterval: null,
  processPollInterval: null,

  async init() {
    await this.loadImages();
    await this.checkStatus();
    await this.checkProcessStatus();
    this.bindEvents();
    this.startProcessPolling();
  },

  async checkStatus() {
    try {
      const res = await API.getContainerStatus();
      if (res.success && res.data) {
        const d = res.data;
        const btnStart = document.getElementById('tp-btn-start-container');
        const btnAutostart = document.getElementById('tp-btn-write-autostart');
        if (btnStart) {
          btnStart.disabled = false;
          btnStart.classList.add('btn-primary');
          btnStart.classList.remove('btn-secondary');
          if (d.running || d.is_container_running) {
            btnStart.textContent = '重启 / 更新容器';
          } else {
            btnStart.textContent = '启动容器';
          }
        }

        const inputRobotId = document.getElementById('tp-robot-id-select');
        if (inputRobotId && d.robot_id) {
          inputRobotId.value = d.robot_id;
        }

        this.isIdConfigured = !!d.autostart_configured;
        this.updateWriteIdButtonText();
      }
    } catch (e) {
      console.warn('Check container/autostart status failed:', e);
    }
  },

  setRobotId(id) {
    const inputEl = document.getElementById('tp-robot-id-select');
    if (inputEl) {
      inputEl.value = id;
    }
    this.validateInputId(false);
    this.updateWriteIdButtonText();
  },

  validateInputId(showIfInvalid = false) {
    const inputEl = document.getElementById('tp-robot-id-select');
    const errEl = document.getElementById('tp-robot-id-error');
    const rawValue = inputEl ? inputEl.value : '';
    const valResult = window.validateRobotId ? window.validateRobotId(rawValue) : { valid: true, cleanId: rawValue.trim().toUpperCase(), error: '' };

    if (!valResult.valid) {
      if (showIfInvalid) {
        if (errEl) {
          errEl.innerHTML = `${valResult.error}`;
          errEl.style.display = 'block';
        }
        if (inputEl) {
          inputEl.classList.add('input-invalid');
        }
      }
      return valResult;
    }

    if (errEl) {
      errEl.innerHTML = '';
      errEl.style.display = 'none';
    }
    if (inputEl) {
      inputEl.classList.remove('input-invalid');
    }
    return valResult;
  },

  updateWriteIdButtonText() {
    const inputEl = document.getElementById('tp-robot-id-select');
    const val = inputEl ? inputEl.value.trim().toUpperCase() : '';
    const btn = document.getElementById('tp-btn-write-autostart');
    const errEl = document.getElementById('tp-robot-id-error');

    if (errEl && errEl.style.display !== 'none') {
      this.validateInputId(true);
    }

    if (!btn) return;
    const idLabel = val ? ` [${val}]` : '';
    btn.disabled = false;
    btn.classList.remove('btn-secondary');
    btn.classList.add('btn-success');
    if (this.isIdConfigured) {
      btn.textContent = `更新 ID${idLabel}`;
    } else {
      btn.textContent = `写入 ID${idLabel}`;
    }
  },

  bindEvents() {
    // 监听本地文件输入框变动回显
    const localInput = document.getElementById('tp-local-tar-path');
    if (localInput) {
      localInput.addEventListener('input', (e) => {
        const val = e.target.value.trim();
        const label = document.getElementById('tp-image-file-label');
        if (label) {
          label.textContent = val ? `已指定文件: ${val}` : '未选择文件';
        }
      });
    }
  },

  async browseTarFile() {
    try {
      showToast('正在打开文件选择器...', 'info');
      const res = await API.selectFile();
      if (res.success && res.file_path) {
        const localInput = document.getElementById('tp-local-tar-path');
        const remoteInput = document.getElementById('tp-remote-path-input');
        const label = document.getElementById('tp-image-file-label');
        if (localInput) localInput.value = res.file_path;
        if (label) label.textContent = `已选: ${res.filename} (${res.size_gb} GB)`;
        if (remoteInput) {
          const curVal = remoteInput.value.trim();
          const dir = curVal && curVal.includes('/') ? curVal.substring(0, curVal.lastIndexOf('/')) : '/home/ubuntu';
          remoteInput.value = `${dir}/${res.filename}`;
        }
        showToast(`已选择镜像文件: ${res.filename} (${res.size_gb} GB)`, 'success');
      } else if (res.msg && !res.msg.includes('取消')) {
        showToast(res.msg, 'error');
      }
    } catch (err) {
      showToast(`打开文件选择器异常: ${err.message}`, 'error');
    }
  },

  async cancelUpload() {
    try {
      showToast('正在取消上传...', 'warning');
      await API.cancelUpload();
      if (this.uploadInterval) {
        clearInterval(this.uploadInterval);
        this.uploadInterval = null;
      }
      this._resetUploadButtons();
      this.appendLog('上传已被用户取消。', true);
      showToast('已取消上传任务', 'info');
    } catch (err) {
      showToast(`取消上传失败: ${err.message}`, 'error');
    }
  },

  _resetUploadButtons() {
    const btnStart = document.getElementById('tp-btn-start-upload');
    const btnCancel = document.getElementById('tp-btn-cancel-upload');
    if (btnStart) {
      btnStart.disabled = false;
      btnStart.style.display = 'block';
    }
    if (btnCancel) {
      btnCancel.style.display = 'none';
    }
  },

  renderRunningContainers(containers, targetElId = 'tp-running-containers-list') {
    const listEl = document.getElementById(targetElId);
    if (!listEl) return;
    if (!containers || containers.length === 0) {
      listEl.innerHTML = '<div style="font-size: 0.8rem; color: var(--text-muted); padding: 4px 0;">暂无运行中容器</div>';
      return;
    }
    const isWizard = targetElId.includes('wizard');
    let html = '<div style="display: flex; flex-direction: column; gap: 6px;">';
    for (const c of containers) {
      // W-3: SSH 通道容器项带 is_running 字段，HTTP 通道仅有 status (如 "Up 2 hours")，双通道兼容判定
      const isUp = c.is_running !== undefined ? !!c.is_running : String(c.status || '').toLowerCase().startsWith('up');
      const statusBadge = isUp 
        ? `<span class="container-status-badge running">运行中</span>`
        : `<span class="container-status-badge stopped">${escapeHtml(c.status || '已停止')}</span>`;
      const stopBtn = isUp 
        ? `<button type="button" class="btn btn-danger btn-xs btn-stop-container" data-container="${escapeHtml(c.name)}" style="padding: 4px 10px; font-size: 0.75rem; border-radius: 4px; display: inline-flex; align-items: center; gap: 4px; font-weight: 600; cursor: pointer; flex-shrink: 0;" title="停止并关闭该容器">关闭容器</button>`
        : '';
      const portInfo = c.ports ? `<div style="font-size: 0.72rem; color: var(--text-muted); font-family: monospace; word-break: break-all; margin-top: 2px;">端口: ${escapeHtml(c.ports)}</div>` : '';
      html += `
        <div style="display: flex; align-items: center; justify-content: space-between; padding: 7px 10px; background: rgba(0, 0, 0, 0.25); border-radius: 6px; border: 1px solid rgba(255, 255, 255, 0.05); gap: 12px;">
          <div style="min-width: 0; flex: 1;">
            <div style="font-weight: 700; font-size: 0.85rem; color: #ffffff; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
              <span>${escapeHtml(c.name)}</span>
              <span style="font-size: 0.75rem; color: var(--accent-cyan); font-family: monospace; font-weight: normal; word-break: break-all;">[${escapeHtml(c.image)}]</span>
            </div>
            ${portInfo}
          </div>
          <div style="flex-shrink: 0; display: flex; align-items: center; gap: 8px; white-space: nowrap;">
            ${statusBadge}
            ${stopBtn}
          </div>
        </div>
      `;
    }
    html += '</div>';
    listEl.innerHTML = html;
    listEl.querySelectorAll('.btn-stop-container').forEach(btn => {
      btn.addEventListener('click', () => {
        const name = btn.dataset.container;
        if (isWizard && window.Wizard) Wizard.stopContainer(name);
        else TabImage.stopContainer(name);
      });
    });
  },

  async loadImages() {
    const select = document.getElementById('tp-docker-image-select');
    try {
      const res = await API.listImages();
      
      if (res && res.running_containers) {
        this.renderRunningContainers(res.running_containers, 'tp-running-containers-list');
      }

      if (!select) return;

      select.innerHTML = '';
      // W-2: SSH 通道镜像项为 {repository,tag,id,size}，HTTP 通道为 {name,id,size}(name 即 "repo:tag")，统一归一后消费
      const imgFullName = (img) => {
        if (img.repository !== undefined && img.tag !== undefined) return `${img.repository}:${img.tag}`;
        return String(img.name || img.repository || img.id || '');
      };
      const runningImageNames = new Set((res.running_containers || [])
        .map(c => String(c.image || '').trim())
        .filter(Boolean));
      const availableImgs = (res.available_images || res.images || [])
        .filter(img => !runningImageNames.has(String(imgFullName(img)).trim()));
      if (availableImgs.length === 0) {
        select.innerHTML = '<option value="">(所有可用镜像均已在容器中运行)</option>';
        return;
      }

      // 优先将 vsis_dancer 镜像排在首位
      availableImgs.sort((a, b) => {
        const aName = imgFullName(a).toLowerCase();
        const bName = imgFullName(b).toLowerCase();
        const aMatch = aName.includes('vsis_dancer') || (aName.includes('vsis') && aName.includes('dancer'));
        const bMatch = bName.includes('vsis_dancer') || (bName.includes('vsis') && bName.includes('dancer'));
        if (aMatch && !bMatch) return -1;
        if (!aMatch && bMatch) return 1;
        return 0;
      });

      for (const img of availableImgs) {
        const opt = document.createElement('option');
        const tag = imgFullName(img);
        opt.value = tag;
        opt.textContent = img.size ? `${tag} (${img.size})` : tag;
        select.appendChild(opt);
      }
    } catch (err) {
      console.error('获取镜像列表失败:', err);
    }
  },

  async uploadImage() {
    const localInput = document.getElementById('tp-local-tar-path');
    const remoteInput = document.getElementById('tp-remote-path-input');
    const localPath = localInput ? localInput.value.trim() : '';
    const remotePath = remoteInput ? remoteInput.value.trim() : '';

    if (!localPath) {
      showToast('请点击「浏览」选取镜像文件，或输入本机文件绝对路径', 'warning');
      return;
    }

    const reqData = { local_path: localPath, remote_path: remotePath };

    showToast('正在检查远端镜像并准备传输...', 'info');
    const progressBox = document.getElementById('tp-upload-progress-box');
    const btnStart = document.getElementById('tp-btn-start-upload');
    const btnCancel = document.getElementById('tp-btn-cancel-upload');

    if (progressBox) progressBox.style.display = 'block';
    this.appendLog('正在校验远端镜像状态...', false);
    if (btnStart) btnStart.disabled = true;
    if (btnCancel) btnCancel.style.display = 'block';

    try {
      const res = await API.uploadImage(reqData);
      if (!res.success) {
        showToast(`上传失败: ${res.msg}`, 'error');
        this.appendLog(`上传失败: ${res.msg}`, true);
        this._resetUploadButtons();
        return;
      }
      if (remoteInput && res.remote_path) remoteInput.value = res.remote_path;

      if (res.skipped) {
        this._resetUploadButtons();
        this._updateProgress({ percent: 100, transferred_bytes: 1, total_bytes: 1, speed_mbps: 0, eta_seconds: 0 });
        showToast('远端已存在同名同大小镜像包，正在自动执行 Docker 镜像安装...', 'success');
        this.appendLog(`检测到远端已存在完全一致的镜像文件 (${res.remote_path})，无需重复上传，立即自动安装镜像！`, false);
        setTimeout(() => this.dockerLoad(), 500);
        return;
      }

      if (this.uploadInterval) clearInterval(this.uploadInterval);
      // W-9: 进度轮询必须容错——连续异常达到阈值时 clearInterval 退避停止，避免每 500ms 未处理 rejection 且永不停止
      let pollFailCount = 0;
      this.uploadInterval = setInterval(async () => {
        let prog;
        try {
          prog = await API.getUploadProgress();
          pollFailCount = 0;
        } catch (pollErr) {
          pollFailCount += 1;
          console.warn(`上传进度查询失败 (${pollFailCount}/5):`, pollErr);
          if (pollFailCount >= 5) {
            clearInterval(this.uploadInterval);
            this.uploadInterval = null;
            this._resetUploadButtons();
            showToast(`上传进度查询连续失败 ${pollFailCount} 次，已停止轮询: ${pollErr.message}`, 'error');
            this.appendLog(`进度轮询连续失败 ${pollFailCount} 次，已停止: ${pollErr.message}`, true);
          }
          return;
        }
        this._updateProgress(prog);
        if (prog.status === 'completed') {
          clearInterval(this.uploadInterval);
          this.uploadInterval = null;
          this._resetUploadButtons();
          showToast('镜像上传成功！正在自动执行 Docker 镜像安装...', 'success');
          this.appendLog(`文件上传成功 (${res.remote_path})，立即自动执行 docker load 安装镜像...`, false);
          setTimeout(() => this.dockerLoad(), 600);
        } else if (prog.status === 'error' || prog.status === 'canceled') {
          clearInterval(this.uploadInterval);
          this.uploadInterval = null;
          this._resetUploadButtons();
          showToast(`上传异常: ${prog.error_msg}`, 'error');
          this.appendLog(`传输已终止: ${prog.error_msg}`, true);
        }
      }, 500);
    } catch (err) {
      this._resetUploadButtons();
      showToast(`上传请求异常: ${err.message}`, 'error');
      this.appendLog(`请求异常: ${err.message}`, true);
    }
  },

  _updateProgress(p) {
    const bar = document.getElementById('tp-upload-bar');
    const pctText = document.getElementById('tp-upload-pct');
    const infoText = document.getElementById('tp-upload-info');
    if (bar) bar.style.width = `${p.percent || 0}%`;
    if (pctText) pctText.textContent = `${p.percent || 0}%`;
    if (infoText) {
      const mbTrans = ((p.transferred_bytes || 0) / (1024*1024)).toFixed(1);
      const mbTotal = ((p.total_bytes || 0) / (1024*1024)).toFixed(1);
      infoText.textContent = `${mbTrans} MB / ${mbTotal} MB | 速率: ${p.speed_mbps || 0} MB/s | 剩余: ${p.eta_seconds || '--'}s`;
    }
  },

  async dockerLoad() {
    const pathInput = document.getElementById('tp-remote-path-input');
    const remotePath = pathInput ? pathInput.value.trim() : '/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz';
    if (!remotePath) {
      showToast('请填写远端镜像文件路径', 'warning');
      return;
    }

    const btnLoad = document.getElementById('tp-btn-docker-load');
    if (btnLoad && btnLoad.disabled) return;
    if (btnLoad) {
      btnLoad.disabled = true;
      btnLoad.classList.add('loading');
      btnLoad.textContent = '安装中 (1~3分钟)...';
    }

    const pBox = document.getElementById('tp-docker-load-progress-box');
    const pBar = document.getElementById('tp-docker-load-progress-bar');
    const pPct = document.getElementById('tp-docker-load-pct');
    const pText = document.getElementById('tp-docker-load-stage-text');
    const pSub = document.getElementById('tp-docker-load-subtext');
    if (pBox) pBox.style.display = 'block';

    let currentPct = 15;
    const setProgress = (pct, stage, sub) => {
      currentPct = Math.max(currentPct, pct);
      if (pBar) {
        pBar.style.width = `${currentPct}%`;
        pBar.style.background = currentPct >= 100 ? '#10b981' : 'linear-gradient(90deg, #0ea5e9, #10b981)';
      }
      if (pPct) pPct.textContent = `${Math.round(currentPct)}%`;
      if (pText && stage) pText.textContent = stage;
      if (pSub && sub) pSub.textContent = sub;
    };
    setProgress(15, '检查镜像包压缩状态与磁盘空间...', '准备文件解压与 Docker 归档导入...');

    let ticker = setInterval(() => {
      if (currentPct < 92) {
        currentPct += 0.6;
        setProgress(currentPct);
      }
    }, 800);

    this.appendLog(`正在执行 docker load -i ${remotePath} ...`, false);

    try {
      const res = await API.loadImage(remotePath);
      if (res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          this.appendLog(line, isErr);

          const text = String(line || '');
          if (text.includes('[STEP 1/')) {
            setProgress(15, '步骤 1/5: 检查镜像包格式与磁盘...', '检测 GZIP / TAR 压缩状态与 NVMe 剩余空间');
          } else if (text.includes('[STEP 2/') || text.includes('解压') || text.includes('pigz') || text.includes('gzip')) {
            setProgress(35, '步骤 2/5: 正在解压镜像 TAR 归档...', '利用多核 pigz/gzip 解压缩 (预计 30~60 秒)');
          } else if (text.includes('解压完成')) {
            setProgress(50, 'TAR 归档解压完成，准备导入 Docker...', '已落盘，正在调用 docker load');
          } else if (text.includes('[STEP 3/') || text.includes('docker load')) {
            setProgress(65, '步骤 3/5: 正在向 Docker 引擎加载镜像层...', '写入 Layer 分层数据与元数据');
          } else if (text.includes('[STEP 4/') || text.includes('准备固化启动容器') || text.includes('以固化参数启动容器') || text.includes('正在自动固化启动容器')) {
            setProgress(80, '步骤 4/5: 镜像导入成功，正在启动容器 vsis_g1...', '配置宿主网络、共享内存与硬件直通');
          } else if (text.includes('[STEP 5/') || text.includes('自动编译') || text.includes('正在进入 vsis_g1 容器编译') || text.includes('正在自动执行机载程序编译')) {
            setProgress(90, '步骤 5/5: 容器已启动，正在自动编译运控与通信程序...', '执行 make.sh / cmake 编译');
          } else if (text.includes('[SUCCESS]') || text.includes('完成')) {
            setProgress(100, '镜像导入、编译与启动全部完成！', 'vsis_g1 容器已启动并就绪');
          }
        }, async (ok) => {
          if (ticker) clearInterval(ticker);
          if (btnLoad) {
            btnLoad.disabled = false;
            btnLoad.classList.remove('loading');
            btnLoad.textContent = '执行 docker load';
          }
          if (ok) {
            setProgress(100, '镜像导入、自动编译与容器启动成功！', 'vsis_g1 容器已处于运行就绪状态。');
            this.appendLog('镜像导入成功，已自动完成程序编译并启动 vsis_g1 容器！', false);
            showToast('镜像导入、编译与启动容器成功！', 'success', 3500);
            await this.loadImages();
            await this.checkAndFixEnvironment();
          } else {
            setProgress(currentPct, '镜像安装遇到异常', '请查看日志输出');
            if (pBar) pBar.style.background = '#f87171';
            showToast('镜像导入异常，请查看执行日志', 'error');
          }
        }, () => {
          // W-5: SSE 断流兜底——停 ticker、复位按钮避免永久 disabled
          if (ticker) clearInterval(ticker);
          if (btnLoad) {
            btnLoad.disabled = false;
            btnLoad.classList.remove('loading');
            btnLoad.textContent = '执行 docker load';
          }
          setProgress(currentPct, '日志流连接中断', '任务可能仍在后台执行，可稍后刷新查看');
          showToast('docker load 日志流中断，请稍后刷新状态', 'error');
        });
      } else {
        if (ticker) clearInterval(ticker);
        if (btnLoad) {
          btnLoad.disabled = false;
          btnLoad.classList.remove('loading');
          btnLoad.textContent = '执行 docker load';
        }
        showToast(`启动失败: ${res?.msg || '未知错误'}`, 'error');
      }
    } catch (err) {
      if (ticker) clearInterval(ticker);
      if (btnLoad) {
        btnLoad.disabled = false;
        btnLoad.classList.remove('loading');
        btnLoad.textContent = '执行 docker load';
      }
      showToast(`执行异常: ${err.message}`, 'error');
      this.appendLog(`执行异常: ${err.message}`, true);
    }
  },

  async startContainer() {
    const select = document.getElementById('tp-docker-image-select');
    const imageName = select && select.value ? select.value : 'rl_cu118:2.0';

    const btnStart = document.getElementById('tp-btn-start-container');
    if (btnStart) {
      btnStart.disabled = true;
      btnStart.classList.add('loading');
      btnStart.textContent = '正在启动容器...';
    }

    try {
      // 步骤 1 (优先): 优先配置开机自启并写入 Robot ID
      this.appendLog('【步骤 1/2】正在配置开机自启并写入 Robot ID...', false);
      const inputEl = document.getElementById('tp-robot-id-select');
      const valResult = this.validateInputId(true);
      if (!valResult.valid) {
        this.appendLog(`校验失败: ${valResult.error}`, true);
        showToast(valResult.error, 'error');
        if (inputEl) inputEl.focus();
        if (btnStart) { btnStart.disabled = false; btnStart.classList.remove('loading'); btnStart.textContent = '启动容器'; }
        return;
      }
      const robotId = valResult.cleanId;
      if (inputEl) inputEl.value = robotId;

      const autostartRes = await API.configAutostart(robotId);
      if (!autostartRes.success) {
        this.appendLog(`写入 Robot ID 失败: ${autostartRes.msg}`, true);
        showToast(`写入失败: ${autostartRes.msg}`, 'error');
        if (btnStart) { btnStart.disabled = false; btnStart.classList.remove('loading'); btnStart.textContent = '启动容器'; }
        return;
      }
      this.isIdConfigured = true;
      this.appendLog(`Robot ID [${robotId}] 与自启动配置写入成功！`, false);

      // 步骤 2 (然后): 启动容器 vsis_g1
      this.appendLog(`【步骤 2/2】正在启动容器 vsis_g1 (镜像: ${imageName})...`, false);
      const res = await API.startContainer(imageName);
      if (res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          this.appendLog(line, isErr);
        }, async (ok) => {
          if (ok) {
            this.appendLog('容器 vsis_g1 已启动完成并就绪。', false);
            showToast('容器 vsis_g1 已启动就绪！', 'success');
            await this.loadImages();
          } else {
            showToast('容器启动失败，请查看执行日志', 'error');
          }
          if (btnStart) {
            btnStart.disabled = false;
            btnStart.classList.remove('loading');
            btnStart.textContent = '启动容器';
          }
        }, () => {
          // W-5: SSE 断流兜底——复位按钮避免永久 disabled
          if (btnStart) {
            btnStart.disabled = false;
            btnStart.classList.remove('loading');
            btnStart.textContent = '启动容器';
          }
          showToast('容器启动日志流中断，请稍后刷新状态', 'error');
          this.appendLog('容器启动日志流中断', true);
        });
      } else {
        if (btnStart) {
          btnStart.disabled = false;
          btnStart.classList.remove('loading');
          btnStart.textContent = '启动容器';
        }
        showToast(`启动失败: ${res?.msg || '未知错误'}`, 'error');
      }
    } catch (err) {
      if (btnStart) {
        btnStart.disabled = false;
        btnStart.classList.remove('loading');
        btnStart.textContent = '启动容器';
      }
      showToast(`启动异常: ${err.message}`, 'error');
      this.appendLog(`启动异常: ${err.message}`, true);
    }
  },

  async writeAutostart() {
    const inputEl = document.getElementById('tp-robot-id-select');
    const valResult = this.validateInputId(true);
    if (!valResult.valid) {
      showToast(valResult.error, 'error');
      if (inputEl) inputEl.focus();
      return;
    }
    const robotId = valResult.cleanId;

    if (inputEl) inputEl.value = robotId;
    this.updateWriteIdButtonText();

    const btn = document.getElementById('tp-btn-write-autostart');
    if (btn) {
      btn.disabled = true;
      btn.textContent = `正在写入 ID [${robotId}] ...`;
    }

    this.appendLog(`正在配置开机自启并写入 Robot ID [${robotId}] ...`, false);
    showToast(`正在配置开机自启并写入 Robot ID [${robotId}] ...`, 'info');

    try {
      // 1. 写入 ID 与自启钩子
      const res = await API.configAutostart(robotId);
      if (!res.success) {
        this.appendLog(`写入失败: ${res.msg}`, true);
        showToast(`写入失败: ${res.msg}`, 'error');
        if (btn) btn.disabled = false;
        this.updateWriteIdButtonText();
        return;
      }

      this.isIdConfigured = true;
      this.appendLog(`Robot ID [${robotId}] 与自启动配置写入成功！`, false);

      // 2. 检查宿主机当前容器状态，若 vsis_g1 已存在/运行，自动重启容器
      const cStatus = await API.getContainerStatus();
      // W-3: SSH 通道为 running/container_exists，HTTP 通道为 is_container_running + containers 列表，双通道兼容判定
      const dStatus = cStatus.data || {};
      const httpContainers = Array.isArray(dStatus.containers) ? dStatus.containers : [];
      const hasContainer = cStatus.success && cStatus.data && (
        dStatus.running || dStatus.container_exists || dStatus.is_container_running ||
        httpContainers.some(c => c && c.name === 'vsis_g1')
      );

      if (hasContainer) {
        this.appendLog(`[INFO] 检测到 vsis_g1 容器已就绪，正在自动重启容器以应用新 ID [${robotId}] ...`, false);
        showToast(`已写入 ID [${robotId}]，正在自动重启 vsis_g1 容器...`, 'info');
        if (btn) btn.textContent = '正在重启容器...';

        const restartRes = await API.restartContainer('vsis_g1');
        if (restartRes.success) {
          this.appendLog(`[SUCCESS] 容器 vsis_g1 已重启，新 ID [${robotId}] 已应用生效！`, false);
          showToast(`Robot ID [${robotId}] 已写入，容器已重启就绪！`, 'success');
        } else {
          this.appendLog(`重启容器失败: ${restartRes.msg}`, true);
          showToast(`重启容器失败: ${restartRes.msg}`, 'error');
        }
      } else {
        this.appendLog(`[INFO] 容器尚未创建。Robot ID [${robotId}] 已就绪，请点击「启动容器」。`, false);
        showToast(`Robot ID [${robotId}] 写入成功！请启动容器`, 'success');
      }

      if (btn) btn.disabled = false;
      this.updateWriteIdButtonText();
    } catch (err) {
      showToast(`写入失败: ${err.message}`, 'error');
      this.appendLog(`写入异常: ${err.message}`, true);
      if (btn) btn.disabled = false;
      this.updateWriteIdButtonText();
    }
  },

  async stopContainer(containerName) {
    if (!containerName) return;
    if (!confirm(`确定要关闭/停止正在运行的容器 [${containerName}] 吗？\n停止后该容器内的运控程序将退出，且该镜像将重新在待启动镜像列表中可选。`)) {
      return;
    }
    this.appendLog(`正在关闭容器 [${containerName}] ...`, false);
    showToast(`正在关闭容器 [${containerName}] ...`, 'info');
    try {
      const res = await API.stopContainer(containerName);
      if (res.success) {
        this.appendLog(`${res.msg}`, false);
        showToast(`${res.msg}`, 'success');
        await this.loadImages();
      } else {
        this.appendLog(`关闭失败: ${res.msg}`, true);
        showToast(`关闭失败: ${res.msg}`, 'error');
      }
    } catch (err) {
      showToast(`关闭容器异常: ${err.message}`, 'error');
      this.appendLog(`关闭异常: ${err.message}`, true);
    }
  },

  startProcessPolling() {
    if (this.processPollInterval) clearInterval(this.processPollInterval);
    this.processPollInterval = setInterval(() => {
      const panel = document.getElementById('tab-image');
      if (panel && panel.classList.contains('active')) {
        this.checkProcessStatus();
      }
    }, 4000);
  },

  async checkProcessStatus() {
    const badgeEl = document.getElementById('tp-robot-process-badge');
    const dotEl = document.getElementById('tp-process-dot');
    const textEl = document.getElementById('tp-process-status-text');
    const ctrlSub = document.getElementById('tp-ctrl-sub-badge');
    const loraSub = document.getElementById('tp-lora-sub-badge');

    try {
      const res = await API.getRobotProcessStatus();
      if (!res || !res.connected) {
        if (dotEl) { dotEl.style.background = '#94a3b8'; dotEl.className = 'pulse-dot'; }
        if (textEl) textEl.textContent = '未连接';
        if (badgeEl) { badgeEl.style.borderColor = 'rgba(255,255,255,0.1)'; badgeEl.style.background = 'rgba(255,255,255,0.05)'; }
        if (ctrlSub) { ctrlSub.className = 'container-status-badge stopped'; ctrlSub.textContent = '未连接'; }
        if (loraSub) { loraSub.className = 'container-status-badge stopped'; loraSub.textContent = '未连接'; }
        return;
      }

      if (ctrlSub) {
        ctrlSub.className = res.g1_ctrl_running ? 'container-status-badge running' : 'container-status-badge stopped';
        ctrlSub.textContent = res.g1_ctrl_running ? '运行中' : '未运行';
      }
      const httpRunning = res.http_agent_running !== undefined ? !!res.http_agent_running : (!!res.http_used || !!res.lora_recv_running);
      if (loraSub) {
        loraSub.className = httpRunning ? 'container-status-badge running' : 'container-status-badge stopped';
        loraSub.textContent = httpRunning ? '运行中' : '未运行';
      }

      if (dotEl && textEl && badgeEl) {
        if (res.all_running || (res.g1_ctrl_running && httpRunning)) {
          dotEl.style.background = '#34d399';
          dotEl.className = 'pulse-dot active';
          textEl.textContent = '运行中';
          badgeEl.style.borderColor = 'rgba(52, 211, 153, 0.4)';
          badgeEl.style.background = 'rgba(16, 185, 129, 0.12)';
        } else if (res.g1_ctrl_running && !httpRunning) {
          dotEl.style.background = '#fbbf24';
          dotEl.className = 'pulse-dot active';
          textEl.textContent = '仅运控';
          badgeEl.style.borderColor = 'rgba(251, 191, 36, 0.4)';
          badgeEl.style.background = 'rgba(245, 158, 11, 0.12)';
        } else if (!res.g1_ctrl_running && httpRunning) {
          dotEl.style.background = '#fbbf24';
          dotEl.className = 'pulse-dot active';
          textEl.textContent = '仅通信';
          badgeEl.style.borderColor = 'rgba(251, 191, 36, 0.4)';
          badgeEl.style.background = 'rgba(245, 158, 11, 0.12)';
        } else {
          dotEl.style.background = '#f87171';
          dotEl.className = 'pulse-dot';
          textEl.textContent = '未运行';
          badgeEl.style.borderColor = 'rgba(239, 68, 68, 0.3)';
          badgeEl.style.background = 'rgba(239, 68, 68, 0.08)';
        }
      }
    } catch (_) {}
  },

  async startRobotProcesses() {
    const btnStart = document.getElementById('tp-btn-start-process');
    this.appendLog('正在启动机器人机载运控服务...', false);
    if (btnStart) {
      btnStart.disabled = true;
      btnStart.textContent = '正在启动服务...';
    }

    try {
      const res = await API.startRobotProcesses();
      if (res && res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          this.appendLog(line, isErr);
        }, async (ok) => {
          if (btnStart) {
            btnStart.disabled = false;
            btnStart.textContent = '启动服务';
          }
          if (ok) {
            this.appendLog('机载服务启动完成，正在后台运行。', false);
          } else {
            this.appendLog('机载服务启动遇到异常，请检查上方日志输出。', true);
          }
          await this.checkProcessStatus();
        }, () => {
          // W-5: SSE 断流兜底——复位按钮避免永久 disabled
          if (btnStart) {
            btnStart.disabled = false;
            btnStart.textContent = '启动服务';
          }
          this.appendLog('启动日志流中断，请检查连接后重试', true);
          this.checkProcessStatus();
        });
      } else if (res && res.success) {
        if (btnStart) {
          btnStart.disabled = false;
          btnStart.textContent = '启动服务';
        }
        this.appendLog(res.msg || '机载运控服务启动指令已通过 HTTP 下发。', false);
        await this.checkProcessStatus();
      } else {
        if (btnStart) {
          btnStart.disabled = false;
          btnStart.textContent = '启动服务';
        }
        this.appendLog(`启动失败: ${res?.msg || '未知错误'}`, true);
      }
    } catch (err) {
      if (btnStart) {
        btnStart.disabled = false;
        btnStart.textContent = '启动服务';
      }
      this.appendLog(`请求异常: ${err.message || err}`, true);
    }
  },

  async stopRobotProcesses() {
    if (!confirm('确定要停止机器人机载运控服务吗？')) return;
    this.appendLog('正在停止机载运控进程...', false);

    try {
      const res = await API.stopRobotProcesses();
      if (res && res.success) {
        this.appendLog('机器人机载运控进程已停止。', false);
        setTimeout(() => this.checkProcessStatus(), 1000);
      } else {
        this.appendLog(`停止失败: ${res?.msg || '未知错误'}`, true);
      }
    } catch (err) {
      this.appendLog(`请求异常: ${err.message || err}`, true);
    }
  },

  appendLog(msg, isErr = false, prefix = '') {
    const consoleEl = document.getElementById('tp-unified-console');
    if (!consoleEl) return;

    if (consoleEl.children.length === 1 && consoleEl.firstElementChild.classList.contains('log-info') && consoleEl.firstElementChild.textContent.includes('就绪。')) {
      consoleEl.innerHTML = '';
    }

    const div = document.createElement('div');
    const now = new Date();
    const timeStr = now.toTimeString().split(' ')[0];
    const prefixStr = prefix ? `${prefix} ` : '';
    const textMsg = String(msg || '');

    if (isErr || textMsg.includes('ERROR') || textMsg.includes('failed') || textMsg.includes('失败') || textMsg.includes('Permission denied')) {
      div.className = 'log-error';
      div.textContent = `[${timeStr}] ${prefixStr}${textMsg}`;
    } else if (textMsg.includes('WARN') || textMsg.includes('警告') || textMsg.includes('warning')) {
      div.className = 'log-warn';
      div.textContent = `[${timeStr}] ${prefixStr}${textMsg}`;
    } else if (textMsg.includes('SUCCESS') || textMsg.includes('成功') || textMsg.includes('就绪')) {
      div.className = 'log-success';
      div.textContent = `[${timeStr}] ${prefixStr}${textMsg}`;
    } else {
      div.className = 'log-line';
      div.textContent = `[${timeStr}] ${prefixStr}${textMsg}`;
    }

    consoleEl.appendChild(div);
    consoleEl.scrollTop = consoleEl.scrollHeight;
  },

  clearConsole() {
    const consoleEl = document.getElementById('tp-unified-console');
    if (consoleEl) {
      consoleEl.innerHTML = '<div class="log-info">控制台日志已清空。就绪。</div>';
    }
  },

  async checkAndFixEnvironment() {
    this.appendLog('正在检测机器人运行环境...', false);
    showToast('正在检测机器人运行环境...', 'info');

    try {
      const res = await API.checkRobotEnv();
      if (res && res.success && res.task_id) {
        API.listenStream(res.task_id, (line, isErr) => {
          this.appendLog(line, isErr);
        }, async (ok) => {
          if (ok) {
            showToast('机器人环境检测已完成', 'success');
            await this.checkStatus();
            await this.checkProcessStatus();
          } else {
            showToast('环境修复检测发现警告，请查看日志', 'warning');
          }
        }, () => {
          // W-5: SSE 断流兜底
          showToast('环境修复日志流中断，请重试', 'error');
          this.appendLog('环境修复日志流中断', true);
        });
      } else {
        this.appendLog(`环境修复请求失败: ${res?.msg || '未知错误'}`, true);
      }
    } catch (e) {
      this.appendLog(`环境修复异常: ${e.message || e}`, true);
    }
  }
};



// ===========================================
// Tab 机器码与 License
// ===========================================
const TabLicense = {
  machineId: null,
  licenseContent: null,
  _dropzoneBound: false,

  init() {
    this.bindDropzone();
    this.fetchMachineId();
  },

  bindDropzone() {
    if (this._dropzoneBound) return;
    this._dropzoneBound = true;
    const dropzone = document.getElementById('tp-license-dropzone');
    const fileInput = document.getElementById('tp-license-file-input');
    const deployBtn = document.getElementById('tp-deploy-btn');

    if (dropzone && fileInput) {
      dropzone.addEventListener('click', (e) => {
        if (e.target !== fileInput) {
          fileInput.click();
        }
      });

      ['dragenter', 'dragover'].forEach(eventName => {
        dropzone.addEventListener(eventName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.add('dragover');
          if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
        });
      });

      ['dragleave', 'dragend'].forEach(eventName => {
        dropzone.addEventListener(eventName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.remove('dragover');
        });
      });

      dropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzone.classList.remove('dragover');
        const files = e.dataTransfer ? e.dataTransfer.files : null;
        if (files && files.length > 0) {
          this.handleFile(files[0]);
        }
      });

      fileInput.addEventListener('change', (e) => {
        if (e.target.files && e.target.files.length > 0) {
          this.handleFile(e.target.files[0]);
        }
      });
    }

    if (deployBtn) {
      deployBtn.addEventListener('click', () => this.deploy());
    }
  },

  async fetchMachineId() {
    const midEl = document.getElementById('tp-machine-id-val');
    if (midEl) midEl.textContent = '正在读取硬件机器码...';
    try {
      const res = await API.getMachineId();
      if (res.success && res.machine_id) {
        this.machineId = res.machine_id;
        if (midEl) midEl.textContent = res.machine_id;
        // 静默更新，不弹 toast
      } else {
        if (midEl) midEl.textContent = '未能读取到机器码（请先确保容器已启动）';
        showToast(`读取失败: ${res.msg}`, 'warning');
      }
    } catch (err) {
      if (midEl) midEl.textContent = '读取机器码异常';
      showToast(`机器码接口异常: ${err.message}`, 'error');
    }
  },

  copyMachineId() {
    if (!this.machineId) {
      showToast('暂无机器码可复制', 'warning');
      return;
    }
    copyToClipboard(this.machineId, '64位机器码已复制到剪贴板！');
  },

  handleFileInput(input) {
    if (input && input.files && input.files.length > 0) {
      this.handleFile(input.files[0]);
    }
  },

  handleDrop(e) {
    e.preventDefault();
    e.stopPropagation();
    const dropzone = document.getElementById('tp-license-dropzone');
    if (dropzone) dropzone.classList.remove('dragover');
    const dt = e.dataTransfer;
    if (dt && dt.files && dt.files.length > 0) {
      this.handleFile(dt.files[0]);
    }
  },

  async handleFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async (e) => {
      this.licenseContent = e.target.result;
      const deployBtn = document.getElementById('tp-deploy-btn');
      const nameEl = document.getElementById('tp-license-filename');
      if (nameEl) nameEl.textContent = `已选择: ${file.name}`;
      if (deployBtn) deployBtn.disabled = false;

      // 自动解析 License 并展示信息
      try {
        const res = await API.verifyLicense(this.licenseContent, this.machineId);
        if (res.success && res.parsed) {
          const p = res.parsed;
          let dancesHtml = (p.dances || []).map(d => `<span class="card-badge" style="margin: 2px;">${escapeHtml(d)}</span>`).join(' ');
          this._showResult(`
            <div style="background: rgba(56, 189, 248, 0.1); border: 1px solid rgba(56, 189, 248, 0.3); padding: 12px; border-radius: 6px; color: #38bdf8; font-weight: 600; margin-bottom: 12px;">
              License 文件已加载，点击下方「部署 License」开始写入并校验。
            </div>
            <div class="card" style="padding: 14px;">
              <div style="font-size: 0.85rem; margin-bottom: 6px; user-select: text;"><b>授权客户:</b> ${escapeHtml(p.customer || '商业客户')} | <b>适用机型:</b> ${escapeHtml(p.model || 'G1')}</div>
              <div style="font-size: 0.85rem; margin-bottom: 6px; user-select: text;"><b>有效期至:</b> <span style="color: var(--accent-cyan); font-weight: 600;">${escapeHtml(p.expire_date || '永久授权')}</span></div>
              ${p.dance_count > 0 ? `<div style="font-size: 0.85rem; margin-bottom: 8px; user-select: text;"><b>包含舞蹈清单 (${p.dance_count} 支):</b></div>
              <div style="display: flex; flex-wrap: wrap; gap: 4px; max-height: 120px; overflow-y: auto; user-select: text;">${dancesHtml}</div>` : ''}
            </div>
          `);
        } else {
          this._showResult(`<div style="color: var(--accent-cyan); padding: 12px; background: rgba(56,189,248,0.08); border-radius: 8px; border: 1px solid rgba(56,189,248,0.3);">
            <b>${escapeHtml(file.name)}</b> 已就绪，点击「部署 License」写入并校验。
          </div>`);
        }
      } catch (_) {
        this._showResult(`<div style="color: var(--accent-cyan); padding: 12px; background: rgba(56,189,248,0.08); border-radius: 8px; border: 1px solid rgba(56,189,248,0.3);">
          <b>${escapeHtml(file.name)}</b> 已就绪，点击「部署 License」写入并校验。
        </div>`);
      }

      showToast('License 文件已读取，点击「部署 License」开始校验', 'info');
    };
    reader.readAsText(file);
  },

  _showResult(html) {
    const resEl = document.getElementById('tp-license-result');
    if (resEl) resEl.innerHTML = html;
  },

  clearResult() {
    this._showResult('<div class="ops-empty-hint">导入 <code>license.json</code> 后显示授权与校验结果。</div>');
  },

  async deploy() {
    if (!this.licenseContent) {
      showToast('请先选择或拖入 license.json 文件', 'warning');
      return;
    }
    const btn = document.getElementById('tp-deploy-btn');
    if (btn) { btn.disabled = true; btn.textContent = '正在部署 License...'; }

    showToast('正在写入 License 并校验授权...', 'info');
    try {
      const res = await API.deployLicense(this.licenseContent);
      if (res.success) {
        showToast('License 部署成功，正在检查并启动机载服务...', 'success', 3000);
        let html = `
          <div style="background: rgba(16,185,129,0.1); border: 1px solid rgba(16,185,129,0.3); border-radius: 8px; padding: 16px; margin-bottom: 12px;">
            <div style="color: #34d399; font-weight: 700; margin-bottom: 8px;">授权与生效校验成功</div>
            <div style="font-size: 0.85rem; color: #a7f3d0;">${escapeHtml(res.msg)}</div>
            ${res.log_snippet ? `<div style="margin-top: 8px; font-family: monospace; font-size: 0.75rem; color: #a7f3d0; background: rgba(0,0,0,0.3); padding: 8px; border-radius: 4px; white-space: pre-wrap; max-height: 120px; overflow-y: auto;">${escapeHtml(res.log_snippet)}</div>` : ''}
          </div>
          <div id="tp-license-process-box" style="background: rgba(14, 165, 233, 0.08); border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 8px; padding: 14px;">
            <div style="font-weight: 700; color: var(--accent-cyan); margin-bottom: 6px;" id="tp-lic-proc-title">正在启动机载服务...</div>
            <div style="font-size: 0.78rem; color: var(--text-secondary);" id="tp-lic-proc-desc">正在启动运控服务，请稍候...</div>
            <div style="display: flex; gap: 8px; margin-top: 8px;">
              <span id="tp-lic-ctrl-badge" class="container-status-badge stopped" style="font-size: 0.72rem; padding: 2px 8px;">运控: 启动中</span>
              <span id="tp-lic-lora-badge" class="container-status-badge stopped" style="font-size: 0.72rem; padding: 2px 8px;">HTTP: 检测中</span>
            </div>
          </div>
        `;
        this._showResult(html);

        const applyProcBadges = (pRes, ok) => {
          const ctrlB = document.getElementById('tp-lic-ctrl-badge');
          const loraB = document.getElementById('tp-lic-lora-badge');
          const procTitle = document.getElementById('tp-lic-proc-title');
          const procDesc = document.getElementById('tp-lic-proc-desc');
          const httpOn = pRes?.http_agent_running !== undefined ? !!pRes.http_agent_running : (!!pRes?.http_used || !!pRes?.lora_recv_running);

          if (ctrlB) {
            ctrlB.className = pRes?.g1_ctrl_running ? 'container-status-badge running' : 'container-status-badge stopped';
            ctrlB.textContent = pRes?.g1_ctrl_running ? '运控: 运行中' : '运控: 未运行';
          }
          if (loraB) {
            loraB.className = httpOn ? 'container-status-badge running' : 'container-status-badge stopped';
            loraB.textContent = httpOn ? 'HTTP: 运行中' : 'HTTP: 未运行';
          }

          if (ok && (pRes?.all_running || pRes?.g1_ctrl_running)) {
            if (procTitle) procTitle.textContent = '机载程序已启动就绪';
            if (procDesc) procDesc.textContent = '运控与通信服务运行正常。';
            showToast('机载程序启动成功！', 'success');
          } else {
            if (procTitle) procTitle.textContent = '启动指令已完成';
            if (procDesc) procDesc.textContent = '服务已在后台处理，可刷新查看最新状态。';
            showToast('机载程序已拉起', 'info');
          }
          this.syncAllStates();
        };

        try {
          const startRes = await API.startRobotProcesses();
          if (startRes && startRes.success && startRes.task_id) {
            API.listenStream(startRes.task_id, (line) => {
              const procDesc = document.getElementById('tp-lic-proc-desc');
              const procTitle = document.getElementById('tp-lic-proc-title');
              if (line.includes('[PROGRESS')) {
                const match = line.match(/\[PROGRESS\s+(\d+)%\]\s*(.*)/i);
                if (match && procTitle) {
                  procTitle.textContent = `启动进度 [${match[1]}%]: ${match[2] || ''}`;
                }
              } else if (line.includes('[运控日志]')) {
                const clean = line.replace('[运控日志]', '').trim();
                if (clean && procDesc) procDesc.textContent = `[运控] ${clean}`;
              } else if (line.includes('[LoRa日志]')) {
                const clean = line.replace('[LoRa日志]', '').trim();
                if (clean && procDesc) procDesc.textContent = `[LoRa] ${clean}`;
              }
            }, async (ok) => {
              const pRes = await API.getRobotProcessStatus();
              applyProcBadges(pRes, ok);
            }, () => {
              const procTitle = document.getElementById('tp-lic-proc-title');
              const procDesc = document.getElementById('tp-lic-proc-desc');
              if (procTitle) procTitle.textContent = '启动日志流中断';
              if (procDesc) procDesc.textContent = '任务可能仍在后台执行，可稍后刷新状态查看。';
              showToast('机载程序启动日志流中断，可稍后刷新查看', 'warning');
              this.syncAllStates();
            });
          } else if (startRes && startRes.success) {
            const pRes = await API.getRobotProcessStatus();
            applyProcBadges(pRes, true);
          } else {
            const pRes = await API.getRobotProcessStatus();
            applyProcBadges(pRes, false);
          }
        } catch (e) {
          console.warn('拉起机载程序异常:', e);
        }

      } else {
        showToast(`机器端校验失败: ${res.msg}`, 'error');
        let html = `<div style="background: rgba(239,68,68,0.1); border: 1px solid rgba(239,68,68,0.3); border-radius: 8px; padding: 16px;">
          <div style="color: #f87171; font-weight: 700; margin-bottom: 8px;">校验失败: ${escapeHtml(res.msg)}</div>`;
        if (res.log_snippet) {
          html += `<div style="margin-top: 8px; font-family: monospace; font-size: 0.75rem; color: #fca5a5; background: rgba(0,0,0,0.3); padding: 8px; border-radius: 4px; white-space: pre-wrap; max-height: 120px; overflow-y: auto;">${escapeHtml(res.log_snippet)}</div>`;
        }
        html += '</div>';
        this._showResult(html);
        this.syncAllStates();
      }
    } catch (err) {
      showToast(`部署 License 异常: ${err.message}`, 'error');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '重新部署 License'; }
    }
  },

  syncAllStates() {
    if (window.App) {
      if (typeof App.runStartupCheck === 'function') App.runStartupCheck();
      if (typeof App.refreshLicenseStatus === 'function') App.refreshLicenseStatus();
    }
    if (window.TabImage && typeof TabImage.checkProcessStatus === 'function') {
      TabImage.checkProcessStatus();
    }
    if (window.TabImage && typeof TabImage.loadImages === 'function') {
      TabImage.loadImages();
    }
    if (window.Wizard && typeof Wizard.checkProcessStatus === 'function') {
      Wizard.checkProcessStatus();
    }
    if (window.TabDanceUpdate && typeof TabDanceUpdate.loadDances === 'function') {
      TabDanceUpdate.loadDances();
    }
  }
};

// 暴露到全局 window
// W-1: TabManual/TabTutorials/TabDanceUpdate 三个面板已下线且全仓无定义，
// 直接 window.TabManual = TabManual 会在脚本加载时抛 ReferenceError，
// 中断后续 window.TabLicense 挂载与 DOMContentLoaded 初始化注册——必须加存在性守卫。
window.TabNetwork = TabNetwork;
window.TabPrecheck = TabPrecheck;
window.TabImage = TabImage;
if (typeof TabManual !== 'undefined') window.TabManual = TabManual;
if (typeof TabTutorials !== 'undefined') window.TabTutorials = TabTutorials;
if (typeof TabDanceUpdate !== 'undefined') window.TabDanceUpdate = TabDanceUpdate;
window.TabLicense = TabLicense;

// ===========================================
// DOM就绪时全局初始化
// ===========================================
document.addEventListener('DOMContentLoaded', () => {
  TabLicense.init();

  // 绑定 tab 切换时的懒初始化
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const tabId = btn.dataset.tab;
      if (tabId === 'tab-network') {
        TabNetwork.init();
      } else if (tabId === 'tab-precheck') {
        TabPrecheck.run();
      } else if (tabId === 'tab-image') {
        TabImage.init();
      } else if (tabId === 'tab-license') {
        TabLicense.init();
      }
    });
  });
});
