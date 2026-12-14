(() => {
  const token = document.querySelector('meta[name="session-token"]').content;
  const $ = (id) => document.getElementById(id);

  const els = {
    stateBadge: $('stateBadge'),
    modeFtpCard: $('modeFtpCard'),
    modeFbiCard: $('modeFbiCard'),
    ftpPanel: $('ftpPanel'),
    fbiPanel: $('fbiPanel'),
    // FTP connection
    ftpHost: $('ftpHost'),
    ftpPort: $('ftpPort'),
    ftpUsername: $('ftpUsername'),
    ftpPassword: $('ftpPassword'),
    ftpConnectBtn: $('ftpConnectBtn'),
    ftpDisconnectBtn: $('ftpDisconnectBtn'),
    ftpStatusText: $('ftpStatusText'),
    // Local pane
    localDrivesBtn: $('localDrivesBtn'),
    localUpBtn: $('localUpBtn'),
    localRefreshBtn: $('localRefreshBtn'),
    localPath: $('localPath'),
    localCheckAll: $('localCheckAll'),
    localTbody: $('localTbody'),
    localSummary: $('localSummary'),
    // Remote pane
    remoteUpBtn: $('remoteUpBtn'),
    remoteRefreshBtn: $('remoteRefreshBtn'),
    remoteMkdirBtn: $('remoteMkdirBtn'),
    remoteDeleteBtn: $('remoteDeleteBtn'),
    remoteBreadcrumb: $('remoteBreadcrumb'),
    remoteCheckAll: $('remoteCheckAll'),
    remoteTbody: $('remoteTbody'),
    remoteSummary: $('remoteSummary'),
    // Transfer buttons
    uploadBtn: $('uploadBtn'),
    downloadBtn: $('downloadBtn'),
    stopBtn: $('stopBtn'),
    // FBI pane
    dropZone: $('dropZone'),
    filePath: $('filePath'),
    pickFileBtn: $('pickFileBtn'),
    pasteFileBtn: $('pasteFileBtn'),
    clearFileBtn: $('clearFileBtn'),
    selectedFileInfo: $('selectedFileInfo'),
    fbiDsIp: $('fbiDsIp'),
    fbiDsPort: $('fbiDsPort'),
    fbiHostIp: $('fbiHostIp'),
    fbiHttpPort: $('fbiHttpPort'),
    fbiKeepServing: $('fbiKeepServing'),
    startFbiBtn: $('startFbiBtn'),
    // Progress & logs
    progressMessage: $('progressMessage'),
    currentFileLine: $('currentFileLine'),
    taskProgressBar: $('taskProgressBar'),
    progressPercent: $('progressPercent'),
    progressBytes: $('progressBytes'),
    progressSpeed: $('progressSpeed'),
    logBox: $('logBox'),
    clearLogsBtn: $('clearLogsBtn'),
  };

  const STATE_LABELS = {
    idle: ['空闲', 'badge-idle'],
    running: ['运行中', 'badge-running'],
    stopping: ['正在停止', 'badge-stopping'],
    success: ['已完成', 'badge-success'],
    error: ['出错', 'badge-error'],
    cancelled: ['已停止', 'badge-cancelled'],
  };

  const localState = { path: '', parent: null, is_drives: false, entries: [], selected: new Map() };
  const remoteState = { connected: false, path: '/', parent: '/', entries: [], selected: new Map() };

  let lastLogCount = 0;
  let lastState = 'idle';
  let lastTaskMode = null;

  // ---------- Helpers ----------

  function formatBytes(bytes) {
    if (bytes == null || bytes < 0) return '';
    if (bytes === 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / Math.pow(1024, idx)).toFixed(idx === 0 ? 0 : 2)} ${units[idx]}`;
  }

  function formatTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  async function api(path, options = {}) {
    const headers = { 'X-Session-Token': token, ...(options.headers || {}) };
    const resp = await fetch(path, { ...options, headers });
    const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `请求失败（${resp.status}）`);
    }
    return data;
  }

  function postJson(path, payload) {
    return api(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    });
  }

  function joinLocal(dir, name) {
    if (!dir || dir === '::drives::') return name;
    return dir.endsWith('\\') || dir.endsWith('/') ? dir + name : dir + '\\' + name;
  }

  function joinRemote(dir, name) {
    return (!dir || dir === '/') ? '/' + name : dir.replace(/\/+$/, '') + '/' + name;
  }

  function currentMode() {
    return document.querySelector('input[name="mode"]:checked').value;
  }

  // ---------- Mode & persistence ----------

  const PERSIST_IDS = [
    'ftpHost', 'ftpPort', 'ftpUsername',
    'fbiDsIp', 'fbiDsPort', 'fbiHostIp', 'fbiHttpPort', 'filePath', 'localPath',
  ];

  let saveTimer = null;

  function saveForm() {
    const data = { mode: currentMode(), keepServing: els.fbiKeepServing.checked };
    PERSIST_IDS.forEach((id) => { data[id] = els[id].value; });
    localStorage.setItem('3dsdrop_form', JSON.stringify(data));

    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      postJson('/api/settings', {
        mode: currentMode(),
        file_path: els.filePath.value.trim(),
        local_path: localState.path && !localState.is_drives ? localState.path : undefined,
        ftp_host: els.ftpHost.value.trim(),
        ftp_port: els.ftpPort.value,
        ftp_username: els.ftpUsername.value.trim(),
        fbi_ds_ip: els.fbiDsIp.value.trim(),
        fbi_ds_port: els.fbiDsPort.value,
        fbi_host_ip: els.fbiHostIp.value.trim(),
        fbi_http_port: els.fbiHttpPort.value,
        fbi_keep_serving: els.fbiKeepServing.checked,
      }).catch(() => {});
    }, 300);
  }

  function loadForm() {
    try {
      const data = JSON.parse(localStorage.getItem('3dsdrop_form') || '{}');
      PERSIST_IDS.forEach((id) => {
        if (typeof data[id] === 'string') els[id].value = data[id];
      });
      els.fbiKeepServing.checked = Boolean(data.keepServing);
      if (data.mode === 'fbi' || data.mode === 'ftp') setMode(data.mode, false);
    } catch (_) { /* ignore corrupt storage */ }
  }

  function applyServerSettings(s) {
    if (!s || typeof s !== 'object') return;
    if (s.mode === 'fbi' || s.mode === 'ftp') setMode(s.mode, false);
    if (typeof s.file_path === 'string') els.filePath.value = s.file_path;
    if (typeof s.local_path === 'string') els.localPath.value = s.local_path;
    if (typeof s.ftp_host === 'string') els.ftpHost.value = s.ftp_host;
    if (s.ftp_port != null) els.ftpPort.value = s.ftp_port;
    if (typeof s.ftp_username === 'string') els.ftpUsername.value = s.ftp_username;
    if (typeof s.fbi_ds_ip === 'string') els.fbiDsIp.value = s.fbi_ds_ip;
    if (s.fbi_ds_port != null) els.fbiDsPort.value = s.fbi_ds_port;
    if (typeof s.fbi_host_ip === 'string') els.fbiHostIp.value = s.fbi_host_ip;
    if (s.fbi_http_port != null) els.fbiHttpPort.value = s.fbi_http_port;
    if (typeof s.fbi_keep_serving === 'boolean') els.fbiKeepServing.checked = s.fbi_keep_serving;
  }

  function setMode(mode, persist = true) {
    document.querySelector(`input[name="mode"][value="${mode}"]`).checked = true;
    els.modeFtpCard.classList.toggle('active', mode === 'ftp');
    els.modeFbiCard.classList.toggle('active', mode === 'fbi');
    els.ftpPanel.classList.toggle('hidden', mode !== 'ftp');
    els.fbiPanel.classList.toggle('hidden', mode !== 'fbi');
    if (persist) saveForm();
  }

  // ---------- Local file browser ----------

  function updateTransferButtons() {
    const busy = lastState === 'running' || lastState === 'stopping';
    els.uploadBtn.disabled = busy || !remoteState.connected || localState.selected.size === 0;
    els.downloadBtn.disabled = busy || !remoteState.connected || remoteState.selected.size === 0
      || !localState.path || localState.is_drives;
    els.startFbiBtn.disabled = busy;
    els.localSummary.textContent = `已选 ${localState.selected.size} 个文件 · ${formatBytes(
      [...localState.selected.values()].reduce((sum, e) => sum + (e.size || 0), 0)
    )}`;
    const remoteFiles = [...remoteState.selected.values()];
    els.remoteSummary.textContent = remoteState.connected
      ? `共 ${remoteState.entries.length} 项 · 已选 ${remoteFiles.length} 个文件 · ${formatBytes(remoteFiles.reduce((s, e) => s + (e.size || 0), 0))}`
      : '未连接';
    els.remoteDeleteBtn.disabled = busy || !remoteState.connected || remoteState.selected.size === 0;
  }

  function makeRow({ name, icon, isDir, size, mtime, perm, selected, onToggle, onOpen }) {
    const tr = document.createElement('tr');
    if (isDir) tr.classList.add('dir-row');
    if (selected) tr.classList.add('selected');

    const tdCheck = document.createElement('td');
    tdCheck.className = 'col-check';
    if (!isDir && onToggle) {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = Boolean(selected);
      cb.addEventListener('click', (e) => { e.stopPropagation(); onToggle(); });
      tdCheck.appendChild(cb);
    }
    tr.appendChild(tdCheck);

    const tdName = document.createElement('td');
    tdName.title = name;
    const iconSpan = document.createElement('span');
    iconSpan.className = 'entry-icon';
    iconSpan.textContent = icon;
    tdName.appendChild(iconSpan);
    tdName.appendChild(document.createTextNode(name));
    tr.appendChild(tdName);

    const tdSize = document.createElement('td');
    tdSize.className = 'col-size';
    tdSize.textContent = isDir ? '' : formatBytes(size);
    tr.appendChild(tdSize);

    const tdTime = document.createElement('td');
    tdTime.className = 'col-time';
    tdTime.textContent = formatTime(mtime);
    tr.appendChild(tdTime);

    if (perm !== undefined) {
      const tdPerm = document.createElement('td');
      tdPerm.className = 'col-perm';
      tdPerm.textContent = perm || '';
      tr.appendChild(tdPerm);
    }

    if (onOpen) {
      tr.addEventListener('dblclick', onOpen);
      if (isDir) tr.addEventListener('click', onOpen);
    } else if (onToggle) {
      tr.addEventListener('click', onToggle);
    }
    return tr;
  }

  function renderLocal() {
    els.localTbody.innerHTML = '';
    els.localPath.value = localState.is_drives ? '::drives::（选择盘符）' : localState.path;
    els.localUpBtn.disabled = !localState.parent;

    if (localState.parent) {
      els.localTbody.appendChild(makeRow({
        name: '..', icon: '📁', isDir: true,
        onOpen: () => loadLocal(localState.parent),
      }));
    }
    if (localState.entries.length === 0) {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td colspan="4" class="empty-cell">空目录</td>';
      els.localTbody.appendChild(tr);
    }
    for (const entry of localState.entries) {
      const full = entry.is_drive ? entry.name : joinLocal(localState.path, entry.name);
      if (entry.is_dir) {
        els.localTbody.appendChild(makeRow({
          name: entry.is_drive ? `💽 ${entry.name}` : entry.name,
          icon: entry.is_drive ? '' : '📁',
          isDir: true, mtime: entry.mtime,
          onOpen: () => loadLocal(full),
        }));
      } else {
        els.localTbody.appendChild(makeRow({
          name: entry.name, icon: '📄', isDir: false,
          size: entry.size, mtime: entry.mtime,
          selected: localState.selected.has(full),
          onToggle: () => {
            if (localState.selected.has(full)) localState.selected.delete(full);
            else localState.selected.set(full, entry);
            renderLocal();
          },
        }));
      }
    }
    const files = localState.entries.filter((e) => !e.is_dir);
    els.localCheckAll.checked = files.length > 0 && files.every((e) => localState.selected.has(joinLocal(localState.path, e.name)));
    updateTransferButtons();
  }

  async function loadLocal(path) {
    try {
      const data = await api('/api/local/list?path=' + encodeURIComponent(path || ''));
      localState.path = data.path;
      localState.parent = data.parent;
      localState.is_drives = data.is_drives;
      localState.entries = data.entries;
      localState.selected.clear();
      renderLocal();
      if (!data.is_drives) saveForm();
      else els.localPath.value = '::drives::（选择盘符）';
    } catch (err) {
      alert(err.message);
    }
  }

  // ---------- Remote FTP browser ----------

  function setConnected(connected, host) {
    remoteState.connected = connected;
    els.ftpConnectBtn.disabled = connected;
    els.ftpDisconnectBtn.disabled = !connected;
    els.remoteUpBtn.disabled = !connected;
    els.remoteRefreshBtn.disabled = !connected;
    els.remoteMkdirBtn.disabled = !connected;
    els.ftpStatusText.textContent = connected
      ? `已连接 ${host || ''}（空闲断开后会自动重连）`
      : '未连接（请先在 3DS 上启动 ftpd）';
    els.ftpStatusText.style.color = connected ? 'var(--success)' : '';
    if (!connected) {
      remoteState.entries = [];
      remoteState.selected.clear();
      remoteState.path = '/';
      remoteState.parent = '/';
      renderRemote();
    }
    updateTransferButtons();
  }

  function renderBreadcrumb() {
    els.remoteBreadcrumb.innerHTML = '';
    const root = document.createElement('span');
    root.className = 'crumb';
    root.textContent = 'SD 卡';
    root.addEventListener('click', () => loadRemote('/'));
    els.remoteBreadcrumb.appendChild(root);

    const parts = (remoteState.path || '/').split('/').filter(Boolean);
    let acc = '';
    for (const part of parts) {
      acc += '/' + part;
      const sep = document.createElement('span');
      sep.className = 'crumb-sep';
      sep.textContent = '/';
      els.remoteBreadcrumb.appendChild(sep);
      const seg = document.createElement('span');
      seg.className = 'crumb';
      seg.textContent = part;
      const target = acc;
      seg.addEventListener('click', () => loadRemote(target));
      els.remoteBreadcrumb.appendChild(seg);
    }
  }

  function renderRemote() {
    els.remoteTbody.innerHTML = '';
    if (!remoteState.connected) {
      els.remoteBreadcrumb.innerHTML = '<span class="muted">连接 3DS 后显示 SD 卡目录</span>';
      els.remoteTbody.innerHTML = '<tr><td colspan="5" class="empty-cell">未连接</td></tr>';
      els.remoteCheckAll.checked = false;
      updateTransferButtons();
      return;
    }
    renderBreadcrumb();
    const atRoot = !remoteState.path || remoteState.path === '/';
    els.remoteUpBtn.disabled = atRoot;
    if (!atRoot) {
      els.remoteTbody.appendChild(makeRow({
        name: '..', icon: '📁', isDir: true, perm: '',
        onOpen: () => loadRemote(remoteState.parent || '/'),
      }));
    }
    if (remoteState.entries.length === 0) {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td colspan="5" class="empty-cell">空目录</td>';
      els.remoteTbody.appendChild(tr);
    }
    for (const entry of remoteState.entries) {
      const full = joinRemote(remoteState.path, entry.name);
      if (entry.is_dir) {
        els.remoteTbody.appendChild(makeRow({
          name: entry.name, icon: '📁', isDir: true, mtime: entry.mtime, perm: entry.perm,
          onOpen: () => loadRemote(full),
        }));
      } else {
        els.remoteTbody.appendChild(makeRow({
          name: entry.name, icon: '📄', isDir: false,
          size: entry.size, mtime: entry.mtime, perm: entry.perm,
          selected: remoteState.selected.has(full),
          onToggle: () => {
            if (remoteState.selected.has(full)) remoteState.selected.delete(full);
            else remoteState.selected.set(full, { ...entry, fullPath: full });
            renderRemote();
          },
        }));
      }
    }
    const files = remoteState.entries.filter((e) => !e.is_dir);
    els.remoteCheckAll.checked = files.length > 0 && files.every((e) => remoteState.selected.has(joinRemote(remoteState.path, e.name)));
    updateTransferButtons();
  }

  async function loadRemote(path) {
    if (!remoteState.connected) return;
    try {
      const data = await postJson('/api/ftp/list', { path: path || null });
      remoteState.path = data.path || '/';
      remoteState.parent = data.parent || '/';
      remoteState.entries = data.entries || [];
      remoteState.selected.clear();
      renderRemote();
    } catch (err) {
      alert(err.message);
    }
  }

  // ---------- Transfer actions ----------

  function ftpCredentials() {
    return {
      ftp_host: els.ftpHost.value.trim(),
      ftp_port: els.ftpPort.value || 21,
      ftp_username: els.ftpUsername.value.trim() || 'anonymous',
      ftp_password: els.ftpPassword.value,
    };
  }

  async function startBatch(tasks, overwrite) {
    try {
      await postJson('/api/start', {
        mode: 'ftp_batch',
        ...ftpCredentials(),
        tasks,
        overwrite,
      });
      lastLogCount = 0;
      await pollStatus();
    } catch (err) {
      alert(err.message);
    }
  }

  async function uploadSelected() {
    if (localState.selected.size === 0 || !remoteState.connected) return;
    const remoteNames = new Set(remoteState.entries.map((e) => e.name));
    const conflicts = [...localState.selected.keys()]
      .map((p) => p.split(/[\\/]/).pop())
      .filter((name) => remoteNames.has(name));
    if (conflicts.length > 0) {
      const preview = conflicts.slice(0, 5).join('、') + (conflicts.length > 5 ? ` 等 ${conflicts.length} 个` : '');
      if (!confirm(`3DS 当前目录已存在同名文件：${preview}\n确定覆盖吗？`)) return;
    }
    const tasks = [...localState.selected.keys()].map((p) => ({
      direction: 'upload',
      local_path: p,
      remote_dir: remoteState.path,
    }));
    await startBatch(tasks, true);
  }

  async function downloadSelected() {
    if (remoteState.selected.size === 0 || !remoteState.connected) return;
    if (!localState.path || localState.is_drives) return alert('请先在左侧进入要保存到的本机文件夹');
    const localNames = new Set(localState.entries.map((e) => e.name));
    const conflicts = [...remoteState.selected.values()]
      .map((e) => e.name)
      .filter((name) => localNames.has(name));
    let overwrite = false;
    if (conflicts.length > 0) {
      const preview = conflicts.slice(0, 5).join('、') + (conflicts.length > 5 ? ` 等 ${conflicts.length} 个` : '');
      if (!confirm(`本机当前目录已存在同名文件：${preview}\n确定覆盖吗？`)) return;
      overwrite = true;
    }
    const tasks = [...remoteState.selected.values()].map((e) => ({
      direction: 'download',
      remote_path: e.fullPath,
      local_dir: localState.path,
      size: e.size || 0,
    }));
    await startBatch(tasks, overwrite);
  }

  // ---------- FBI mode ----------

  function setSelectedFile(path, size) {
    els.filePath.value = path || '';
    if (path) {
      const name = path.split(/[\\/]/).pop();
      els.selectedFileInfo.textContent = size != null
        ? `已选择：${name}（${formatBytes(size)}）· ${path}`
        : `已选择本机路径：${path}`;
      els.selectedFileInfo.style.color = '';
    } else {
      els.selectedFileInfo.textContent = '尚未选择文件';
      els.selectedFileInfo.style.color = '';
    }
    saveForm();
  }

  async function resolveLocalPath(rawPath, silent) {
    const path = (rawPath || '').trim().replace(/^"|"$/g, '');
    if (!path) return;
    try {
      const data = await postJson('/api/file-info', { path });
      setSelectedFile(data.file_path, data.size);
    } catch (err) {
      els.filePath.value = path;
      els.selectedFileInfo.textContent = err.message;
      els.selectedFileInfo.style.color = '#ff8585';
      if (!silent) alert(err.message);
    }
  }

  function uriToLocalPath(uri) {
    try {
      if (!uri || !uri.startsWith('file://')) return '';
      const url = new URL(uri);
      let pathname = decodeURIComponent(url.pathname);
      if (/^\/[A-Za-z]:/.test(pathname)) pathname = pathname.slice(1);
      return pathname.replace(/\//g, '\\');
    } catch (_) {
      return '';
    }
  }

  function handleDrop(e) {
    const dt = e.dataTransfer;
    if (!dt) return;
    const uriText = dt.getData('text/uri-list') || dt.getData('text/plain') || '';
    const uri = uriText.split(/\r?\n/).find((line) => line.startsWith('file://'));
    const file = dt.files && dt.files[0];
    const directPath = (file && file.path) || (uri ? uriToLocalPath(uri) : '');
    if (directPath) {
      resolveLocalPath(directPath);
    } else {
      const name = file ? file.name : '';
      els.selectedFileInfo.textContent =
        `浏览器未提供${name ? `“${name}”的` : ''}完整路径（Chrome/Edge 安全限制）。请点「本机浏览」或「粘贴路径」，或把文件拖到 start.bat / 3dsDrop.exe 上打开。`;
      els.selectedFileInfo.style.color = 'var(--warning)';
    }
  }

  // ---------- Polling & logs ----------

  function renderLogs(logs) {
    if (logs.length < lastLogCount) {
      els.logBox.innerHTML = '';
      lastLogCount = 0;
    }
    if (logs.length === 0 && lastLogCount === 0) {
      els.logBox.innerHTML = '<div class="log-line muted">暂无日志</div>';
      return;
    }
    if (lastLogCount === 0) els.logBox.innerHTML = '';
    const nearBottom = els.logBox.scrollHeight - els.logBox.scrollTop - els.logBox.clientHeight < 40;
    for (let i = lastLogCount; i < logs.length; i++) {
      const line = document.createElement('div');
      line.className = 'log-line';
      const time = document.createElement('span');
      time.className = 'log-time';
      time.textContent = `[${logs[i].time}]`;
      line.appendChild(time);
      line.appendChild(document.createTextNode(logs[i].text));
      els.logBox.appendChild(line);
    }
    lastLogCount = logs.length;
    if (nearBottom) els.logBox.scrollTop = els.logBox.scrollHeight;
  }

  async function pollStatus() {
    try {
      const s = await api('/api/status');
      if (s.mode) lastTaskMode = s.mode;
      const [label, cls] = STATE_LABELS[s.state] || STATE_LABELS.idle;
      els.stateBadge.textContent = label;
      els.stateBadge.className = `badge ${cls}`;
      const wasBusy = lastState === 'running' || lastState === 'stopping';
      const isBusy = s.state === 'running' || s.state === 'stopping';
      lastState = s.state;

      els.stopBtn.disabled = !isBusy || s.state === 'stopping';
      els.progressMessage.textContent = s.message || '';
      els.currentFileLine.textContent = s.current_file
        ? `(${s.file_index}/${s.file_count}) ${s.current_file}`
        : '';
      els.taskProgressBar.style.width = `${s.percent || 0}%`;
      els.progressPercent.textContent = `${(s.percent || 0).toFixed(1)}%`;
      els.progressBytes.textContent = `${formatBytes(s.transferred_bytes)} / ${formatBytes(s.total_bytes)}`;
      els.progressSpeed.textContent = isBusy ? `${formatBytes(s.speed_bps)}/s` : '';
      renderLogs(s.logs || []);
      updateTransferButtons();

      // Refresh directory listings after a batch transfer settles.
      if (wasBusy && !isBusy && lastTaskMode === 'ftp_batch' && remoteState.connected) {
        loadRemote(remoteState.path);
        if (localState.path && !localState.is_drives) loadLocal(localState.path);
      }
    } catch (_) {
      els.stateBadge.textContent = '连接断开';
      els.stateBadge.className = 'badge badge-error';
    }
  }

  // ---------- Events ----------

  function bindEvents() {
    document.querySelectorAll('input[name="mode"]').forEach((radio) => {
      radio.addEventListener('change', () => setMode(radio.value));
    });
    PERSIST_IDS.forEach((id) => els[id].addEventListener('change', saveForm));
    els.fbiKeepServing.addEventListener('change', saveForm);

    els.ftpConnectBtn.addEventListener('click', async () => {
      if (!els.ftpHost.value.trim()) return alert('请填写 3DS IP');
      els.ftpConnectBtn.disabled = true;
      els.ftpStatusText.textContent = '正在连接…';
      try {
        const data = await postJson('/api/ftp/connect', {
          host: els.ftpHost.value.trim(),
          port: els.ftpPort.value || 21,
          username: els.ftpUsername.value.trim() || 'anonymous',
          password: els.ftpPassword.value,
        });
        setConnected(true, els.ftpHost.value.trim());
        await loadRemote(data.pwd || '/');
      } catch (err) {
        els.ftpStatusText.textContent = err.message;
        els.ftpStatusText.style.color = '#ff8585';
        els.ftpConnectBtn.disabled = false;
      }
    });

    els.ftpDisconnectBtn.addEventListener('click', async () => {
      await postJson('/api/ftp/disconnect');
      setConnected(false);
    });

    els.localDrivesBtn.addEventListener('click', () => loadLocal('::drives::'));
    els.localUpBtn.addEventListener('click', () => { if (localState.parent) loadLocal(localState.parent); });
    els.localRefreshBtn.addEventListener('click', () => loadLocal(localState.is_drives ? '::drives::' : localState.path));
    els.localPath.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') loadLocal(els.localPath.value.trim());
    });
    els.localCheckAll.addEventListener('change', () => {
      const checked = els.localCheckAll.checked;
      for (const e of localState.entries) {
        if (e.is_dir) continue;
        const full = joinLocal(localState.path, e.name);
        if (checked) localState.selected.set(full, e);
        else localState.selected.delete(full);
      }
      renderLocal();
    });

    els.remoteUpBtn.addEventListener('click', () => { if (!atRootPath()) loadRemote(remoteState.parent || '/'); });
    els.remoteRefreshBtn.addEventListener('click', () => loadRemote(remoteState.path));
    els.remoteMkdirBtn.addEventListener('click', async () => {
      const name = prompt('新建文件夹名称：');
      if (!name || !name.trim()) return;
      try {
        await postJson('/api/ftp/mkdir', { name: name.trim() });
        await loadRemote(remoteState.path);
      } catch (err) {
        alert(err.message);
      }
    });
    els.remoteDeleteBtn.addEventListener('click', async () => {
      const items = [...remoteState.selected.values()];
      if (items.length === 0) return;
      if (!confirm(`确定删除选中的 ${items.length} 项吗？\n（文件夹需为空；此操作不可撤销）`)) return;
      try {
        for (const item of items) {
          await postJson('/api/ftp/delete', { path: item.fullPath, is_dir: false });
        }
        await loadRemote(remoteState.path);
      } catch (err) {
        alert(err.message);
        await loadRemote(remoteState.path);
      }
    });
    els.remoteCheckAll.addEventListener('change', () => {
      const checked = els.remoteCheckAll.checked;
      for (const e of remoteState.entries) {
        if (e.is_dir) continue;
        const full = joinRemote(remoteState.path, e.name);
        if (checked) remoteState.selected.set(full, { ...e, fullPath: full });
        else remoteState.selected.delete(full);
      }
      renderRemote();
    });

    els.uploadBtn.addEventListener('click', uploadSelected);
    els.downloadBtn.addEventListener('click', downloadSelected);
    els.stopBtn.addEventListener('click', () => postJson('/api/stop').catch((e) => alert(e.message)));

    // FBI events
    els.dropZone.addEventListener('click', () => els.pickFileBtn.click());
    ['dragenter', 'dragover'].forEach((ev) => els.dropZone.addEventListener(ev, (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'link';
      els.dropZone.classList.add('dragover');
    }));
    ['dragleave', 'drop'].forEach((ev) => els.dropZone.addEventListener(ev, (e) => {
      e.preventDefault();
      els.dropZone.classList.remove('dragover');
    }));
    els.dropZone.addEventListener('drop', handleDrop);
    els.filePath.addEventListener('change', () => { if (els.filePath.value.trim()) resolveLocalPath(els.filePath.value, true); });
    els.clearFileBtn.addEventListener('click', () => setSelectedFile('', null));
    els.pickFileBtn.addEventListener('click', async () => {
      els.pickFileBtn.disabled = true;
      els.pickFileBtn.textContent = '等待选择…';
      try {
        const data = await postJson('/api/pick-file');
        if (data.file_path) await resolveLocalPath(data.file_path);
      } catch (err) {
        alert(err.message);
      } finally {
        els.pickFileBtn.disabled = false;
        els.pickFileBtn.textContent = '本机浏览…';
      }
    });
    els.pasteFileBtn.addEventListener('click', async () => {
      try {
        const data = await postJson('/api/clipboard-file');
        if (data.file_path) await resolveLocalPath(data.file_path);
      } catch (err) {
        alert(err.message);
      }
    });
    els.startFbiBtn.addEventListener('click', async () => {
      const filePath = els.filePath.value.trim();
      if (!filePath) return alert('请先选择要传输的文件');
      if (!els.fbiDsIp.value.trim()) return alert('请填写 3DS IP');
      if (!els.fbiHostIp.value.trim()) return alert('请填写本机局域网 IP');
      saveForm();
      try {
        await postJson('/api/start', {
          mode: 'fbi',
          file_path: filePath,
          fbi_ds_ip: els.fbiDsIp.value.trim(),
          fbi_ds_port: els.fbiDsPort.value,
          fbi_host_ip: els.fbiHostIp.value.trim(),
          fbi_http_port: els.fbiHttpPort.value,
          fbi_keep_serving: els.fbiKeepServing.checked,
        });
        lastLogCount = 0;
        await pollStatus();
      } catch (err) {
        alert(err.message);
      }
    });

    els.clearLogsBtn.addEventListener('click', async () => {
      await postJson('/api/logs/clear');
      lastLogCount = 0;
      els.logBox.innerHTML = '';
      pollStatus();
    });
  }

  function atRootPath() {
    return !remoteState.path || remoteState.path === '/';
  }

  async function init() {
    loadForm();
    bindEvents();
    try {
      const info = await api('/api/info');
      applyServerSettings(info.settings);
      if (!els.fbiHostIp.value.trim()) els.fbiHostIp.value = info.lan_ip;
      if (info.initial_file) {
        setMode('fbi');
        await resolveLocalPath(info.initial_file, true);
      } else if (els.filePath.value.trim()) {
        await resolveLocalPath(els.filePath.value, true);
      }
    } catch (_) { /* ignore */ }
    const savedLocal = els.localPath.value.trim();
    await loadLocal(savedLocal && savedLocal !== '::drives::（选择盘符）' ? savedLocal : '');
    await pollStatus();
    setInterval(pollStatus, 700);
  }

  init();
})();
