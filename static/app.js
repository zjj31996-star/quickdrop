(() => {
  'use strict';

  const BASE_PATH = window.location.pathname.endsWith('/')
    ? window.location.pathname
    : window.location.pathname.replace(/\/[^/]*$/, '/');

  const STORAGE_KEY_TOKEN = 'qd_device_token_v1';
  const STORAGE_KEY_DEVICE = 'qd_device_info_v1';

  const state = {
    token: localStorage.getItem(STORAGE_KEY_TOKEN) || '',
    device: safeJsonParse(localStorage.getItem(STORAGE_KEY_DEVICE)),
    limits: {
      max_file_bytes: 200 * 1024 * 1024,
      chunk_bytes: 4 * 1024 * 1024,
      max_storage_bytes: 2 * 1024 * 1024 * 1024,
      ttl_hours: 24,
    },
    items: new Map(),
    maxItemId: 0,
    activeFilter: 'all',     // all | text | media | file
    inputMode: 'text',       // text | media | file
    online: [],
    ws: null,
    wsPingTimer: null,
    wsReconnectTimer: null,
    wsBackoff: 1000,
    uploads: new Map(),
    pendingPasteFiles: [],
    qrTimer: null,
    qrPairUrl: '',
    lightboxItem: null,
    dragDepth: 0,
  };

  const $ = (id) => document.getElementById(id);

  // ---- Utilities ----
  function safeJsonParse(str) {
    try { return str ? JSON.parse(str) : null; } catch { return null; }
  }

  function apiUrl(path) {
    return `${BASE_PATH}${path.replace(/^\//, '')}`;
  }

  function wsUrl() {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}${BASE_PATH}ws`;
  }

  function fmtBytes(n) {
    if (!Number.isFinite(n) || n <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    let v = n;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v.toFixed(i === 0 ? 0 : v >= 100 ? 0 : 1)} ${units[i]}`;
  }

  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    const pad = (x) => String(x).padStart(2, '0');
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtTtl(expiresAt) {
    const rem = Math.max(0, Math.floor(expiresAt - Date.now() / 1000));
    if (rem <= 60) return '即将过期';
    const h = Math.floor(rem / 3600);
    const m = Math.floor((rem % 3600) / 60);
    return h > 0 ? `剩余 ${h}h ${m}m` : `剩余 ${m}m`;
  }

  function roleIcon(role) {
    if (role === 'pc') return '💻';
    if (role === 'android' || role === 'ios') return '📱';
    return '🖥️';
  }

  function detectDefaultDevice() {
    const ua = navigator.userAgent || '';
    if (/Android/i.test(ua)) return { name: 'Android 手机', role: 'android' };
    if (/iPhone|iPad/i.test(ua)) return { name: 'iPhone', role: 'ios' };
    if (/Windows/i.test(ua)) return { name: 'Windows 电脑', role: 'pc' };
    if (/Macintosh/i.test(ua)) return { name: 'Mac 电脑', role: 'pc' };
    return { name: '我的设备', role: 'other' };
  }

  function toast(msg, isErr = false) {
    const el = document.createElement('div');
    el.className = `toast${isErr ? ' toast-err' : ''}`;
    el.textContent = msg;
    $('toast-container').appendChild(el);
    setTimeout(() => el.remove(), isErr ? 3500 : 2200);
  }

  async function apiFetch(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
    if (opts.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const resp = await fetch(apiUrl(path), Object.assign({}, opts, { headers }));
    if (resp.status === 401) {
      if (await tryAutoJoin()) {
        const retryHeaders = Object.assign({}, headers, { 'Authorization': `Bearer ${state.token}` });
        const retryResp = await fetch(apiUrl(path), Object.assign({}, opts, { headers: retryHeaders }));
        const retryData = await retryResp.json().catch(() => ({}));
        if (retryResp.ok) return retryData;
      }
      clearAuthAndShowPair('设备凭证已失效，请重新配对');
      throw new Error('未授权');
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `请求失败 (${resp.status})`);
    }
    return data;
  }

  async function copyText(str) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(str);
        return true;
      }
    } catch {}
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  }

  // ---- Auth & Pairing ----
  function clearAuthAndShowPair(reason = '') {
    closeWs();
    state.token = '';
    state.device = null;
    state.items.clear();
    state.maxItemId = 0;
    localStorage.removeItem(STORAGE_KEY_TOKEN);
    localStorage.removeItem(STORAGE_KEY_DEVICE);
    $('app-shell').classList.add('hidden');
    $('pair-screen').classList.remove('hidden');
    if (reason) {
      const err = $('pair-error');
      err.textContent = reason;
      err.classList.remove('hidden');
    }
  }

  async function tryAutoJoin() {
    const def = detectDefaultDevice();
    try {
      const resp = await fetch(apiUrl('api/auto-join'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device_name: def.name, role: def.role }),
      });
      if (!resp.ok) return false;
      const data = await resp.json();
      if (!data.token) return false;
      state.token = data.token;
      state.device = data.device;
      state.limits = data.limits || state.limits;
      localStorage.setItem(STORAGE_KEY_TOKEN, state.token);
      localStorage.setItem(STORAGE_KEY_DEVICE, JSON.stringify(state.device));
      if (window.QuickDropNative && window.QuickDropNative.saveDeviceAuth) {
        try { window.QuickDropNative.saveDeviceAuth(state.token, JSON.stringify(state.device)); } catch {}
      }
      return true;
    } catch {
      return false;
    }
  }

  async function boot() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register(apiUrl('sw.js')).catch(() => {});
    }

    const def = detectDefaultDevice();
    $('pair-device-name').value = def.name;
    $('pair-device-role').value = def.role;

    const params = new URLSearchParams(window.location.search);
    const pairCode = params.get('pair');
    if (pairCode) {
      $('pair-credential').value = pairCode.trim();
      $('pair-credential').type = 'text';
      window.history.replaceState({}, '', BASE_PATH);
    }

    if (state.token && !pairCode) {
      try {
        const me = await apiFetch('api/me');
        state.device = me.device;
        state.limits = me.limits || state.limits;
        localStorage.setItem(STORAGE_KEY_DEVICE, JSON.stringify(state.device));
        enterApp(me.online, me.storage);
        return;
      } catch {
        // Handled below
      }
    }

    // Zero-password mode: auto-register this browser as a device and enter immediately
    if (await tryAutoJoin()) {
      enterApp([], null);
      return;
    }

    $('pair-screen').classList.remove('hidden');
    $('app-shell').classList.add('hidden');
    if (pairCode) {
      $('pair-submit').focus();
    }
  }

  $('pair-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = $('pair-error');
    errEl.classList.add('hidden');
    const credential = $('pair-credential').value.trim();
    const device_name = $('pair-device-name').value.trim() || '我的设备';
    const role = $('pair-device-role').value;
    const btn = $('pair-submit');
    btn.disabled = true;
    btn.textContent = '配对中…';
    try {
      const resp = await fetch(apiUrl('api/pair'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ credential, device_name, role }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.detail || `配对失败 (${resp.status})`);
      state.token = data.token;
      state.device = data.device;
      state.limits = data.limits || state.limits;
      localStorage.setItem(STORAGE_KEY_TOKEN, state.token);
      localStorage.setItem(STORAGE_KEY_DEVICE, JSON.stringify(state.device));
      $('pair-credential').value = '';
      enterApp([], null);
      toast(`配对成功：${state.device.name}`);
    } catch (err) {
      errEl.textContent = err.message || '配对失败';
      errEl.classList.remove('hidden');
    } finally {
      btn.disabled = false;
      btn.textContent = '配对并连接';
    }
  });

  function enterApp(online, storage) {
    if (state.token && state.device && window.QuickDropNative && window.QuickDropNative.saveDeviceAuth) {
      try { window.QuickDropNative.saveDeviceAuth(state.token, JSON.stringify(state.device)); } catch {}
    }
    $('pair-screen').classList.add('hidden');
    $('app-shell').classList.remove('hidden');
    updatePresence(online || []);
    if (storage) updateStorage(storage);
    syncItems(true);
    connectWs();
  }

  // ---- Presence & Storage ----
  function updatePresence(onlineList) {
    state.online = onlineList || [];
    const peers = state.online.filter((d) => !state.device || d.id !== state.device.id);
    const el = $('peer-status');
    const ttlH = (state.limits && state.limits.ttl_hours) || 72;
    if (peers.length > 0) {
      const names = peers.map((p) => `${roleIcon(p.role)} ${p.name}`).join('、');
      el.textContent = `🟢 对端在线（实时秒传）：${names}`;
    } else {
      el.textContent = `☁️ 单设备可随时发送：已存服务器 ${ttlH}h，其他端延后上线自动接收`;
    }
  }

  function updateStorage(st) {
    if (!st) return;
    const pct = Math.min(100, Math.round((st.used_bytes / (st.max_bytes || 1)) * 100));
    $('storage-text').textContent = `${fmtBytes(st.used_bytes)} / ${fmtBytes(st.max_bytes)}`;
    $('storage-fill').style.width = `${pct}%`;
    $('storage-fill').style.background = pct >= 85 ? 'var(--danger)' : 'var(--primary)';
  }

  function setConnBadge(kind, text) {
    const b = $('conn-badge');
    b.className = `pill pill-${kind}`;
    b.textContent = text;
  }

  // ---- WebSocket Realtime Channel ----
  function closeWs() {
    clearInterval(state.wsPingTimer);
    clearTimeout(state.wsReconnectTimer);
    if (state.ws) {
      try { state.ws.close(); } catch {}
      state.ws = null;
    }
  }

  function connectWs() {
    if (!state.token) return;
    closeWs();
    setConnBadge('warn', '连接中');
    const ws = new WebSocket(wsUrl());
    state.ws = ws;

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'auth', token: state.token }));
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === 'auth_ok') {
        state.wsBackoff = 1000;
        setConnBadge('ok', '实时已连');
        updatePresence(msg.online);
        startPing();
        syncItems(true);
      } else if (msg.type === 'presence') {
        updatePresence(msg.online);
      } else if (msg.type === 'item_created' && msg.item) {
        upsertItem(msg.item, true);
        if (msg.storage) updateStorage(msg.storage);
        maybeAck(msg.item);
      } else if (msg.type === 'item_updated' && msg.item) {
        upsertItem(msg.item, false);
      } else if (msg.type === 'item_deleted') {
        removeItemDom(msg.id);
        if (msg.storage) updateStorage(msg.storage);
      } else if (msg.type === 'items_cleared') {
        state.items.clear();
        state.maxItemId = 0;
        $('feed-list').innerHTML = '';
        toggleEmptyState();
        if (msg.storage) updateStorage(msg.storage);
      }
    };

    ws.onclose = async (ev) => {
      clearInterval(state.wsPingTimer);
      if (ev.code === 4001) {
        if (await tryAutoJoin()) {
          connectWs();
          return;
        }
        clearAuthAndShowPair('当前设备已被吊销，请重新配对');
        return;
      }
      setConnBadge('err', '重连中');
      scheduleReconnect();
    };

    ws.onerror = () => {
      setConnBadge('err', '连接异常');
    };
  }

  function startPing() {
    clearInterval(state.wsPingTimer);
    state.wsPingTimer = setInterval(() => {
      if (state.ws && state.ws.readyState === WebSocket.OPEN) {
        state.ws.send(JSON.stringify({ type: 'ping' }));
      }
    }, 25000);
  }

  function scheduleReconnect() {
    clearTimeout(state.wsReconnectTimer);
    if (!state.token) return;
    const wait = state.wsBackoff;
    state.wsBackoff = Math.min(state.wsBackoff * 2, 10000);
    state.wsReconnectTimer = setTimeout(connectWs, wait);
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.token) {
      if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
        state.wsBackoff = 1000;
        connectWs();
      } else {
        syncItems(true);
      }
    }
  });

  function maybeAck(item) {
    if (!state.device || item.sender_device_id === state.device.id) return;
    if (item.status === 'delivered') return;
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: 'ack', item_id: item.id }));
    } else {
      apiFetch(`api/items/${item.id}/ack`, { method: 'POST' }).catch(() => {});
    }
  }

  // ---- Items Sync & Rendering ----
  async function syncItems(fullDiff) {
    try {
      const afterId = fullDiff ? 0 : state.maxItemId;
      const data = await apiFetch(`api/items?after_id=${afterId}&limit=100`);
      const fetched = data.items || [];
      if (fullDiff) {
        const fetchedIds = new Set(fetched.map((it) => it.id));
        for (const existingId of Array.from(state.items.keys())) {
          if (!fetchedIds.has(existingId)) {
            removeItemDom(existingId);
          }
        }
      }
      for (const it of fetched) {
        upsertItem(it, false);
        maybeAck(it);
      }
      updatePresence(data.online);
      updateStorage(data.storage);
      toggleEmptyState();
      if (fullDiff && state.items.size > 0 && isNearBottom()) scrollToBottom();
    } catch (err) {
      console.warn('syncItems failed:', err);
    }
  }

  function itemCategory(item) {
    if (!item) return 'file';
    if (item.kind === 'text') return 'text';
    if (item.kind === 'image' || item.kind === 'video') return 'media';
    return 'file';
  }

  function fileIconFor(filename) {
    const ext = (filename || '').split('.').pop().toLowerCase();
    if (['pdf'].includes(ext)) return '📕';
    if (['doc', 'docx', 'txt', 'md', 'rtf'].includes(ext)) return '📝';
    if (['xls', 'xlsx', 'csv'].includes(ext)) return '📊';
    if (['ppt', 'pptx'].includes(ext)) return '📽️';
    if (['zip', 'rar', '7z', 'tar', 'gz'].includes(ext)) return '📦';
    if (['apk'].includes(ext)) return '🤖';
    if (['mp3', 'wav', 'flac', 'm4a', 'ogg'].includes(ext)) return '🎵';
    return '📄';
  }

  function updateCategoryCounts() {
    let cAll = 0, cText = 0, cMedia = 0, cFile = 0;
    for (const it of state.items.values()) {
      cAll++;
      const cat = itemCategory(it);
      if (cat === 'text') cText++;
      else if (cat === 'media') cMedia++;
      else cFile++;
    }
    $('count-all').textContent = String(cAll);
    $('count-text').textContent = String(cText);
    $('count-media').textContent = String(cMedia);
    $('count-file').textContent = String(cFile);
  }

  function applyFilter() {
    let visible = 0;
    for (const [id, it] of state.items.entries()) {
      const card = $('feed-list').querySelector(`[data-item-id="${id}"]`);
      if (!card) continue;
      const show = state.activeFilter === 'all' || itemCategory(it) === state.activeFilter;
      card.classList.toggle('hidden', !show);
      if (show) visible++;
    }
    const emptyEl = $('empty-state');
    emptyEl.classList.toggle('hidden', visible > 0);
    if (visible === 0) {
      const labels = {
        all: ['随时跨网互传', '支持按 文字 / 图片视频 / 文件 分类发送与查看；电脑端支持拖拽或 Ctrl+V 粘贴截图'],
        text: ['暂无文字记录', '在下方切到「📝 发文字」输入文本或链接发送'],
        media: ['暂无图片或视频', '在下方切到「🖼️ 发图片/视频」选择相册内容，或直接 Ctrl+V 粘贴截图'],
        file: ['暂无文件记录', '在下方切到「📁 发文件」选择文档/压缩包/APK，或直接拖进窗口'],
      };
      const [title, desc] = labels[state.activeFilter] || labels.all;
      $('empty-title').textContent = title;
      $('empty-desc').textContent = desc;
    }
  }

  function setFilter(filter) {
    state.activeFilter = filter;
    document.querySelectorAll('.filter-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.filter === filter);
    });
    applyFilter();
    scrollToBottom();
  }

  function setInputMode(mode) {
    state.inputMode = mode;
    document.querySelectorAll('.input-mode-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.inputMode === mode);
    });
    $('input-panel-text').classList.toggle('hidden', mode !== 'text');
    $('input-panel-media').classList.toggle('hidden', mode !== 'media');
    $('input-panel-file').classList.toggle('hidden', mode !== 'file');
    if (mode === 'text') {
      $('text-input').focus();
    }
  }

  function toggleEmptyState() {
    updateCategoryCounts();
    applyFilter();
  }

  function scrollToBottom() {
    const feed = $('feed');
    feed.scrollTop = feed.scrollHeight;
  }

  function isNearBottom() {
    const feed = $('feed');
    return feed.scrollHeight - feed.scrollTop - feed.clientHeight < 140;
  }

  function renderTextWithLinks(container, text) {
    const urlRegex = /(https?:\/\/[^\s<>"'`]+)/g;
    let last = 0;
    let m;
    while ((m = urlRegex.exec(text)) !== null) {
      if (m.index > last) {
        container.appendChild(document.createTextNode(text.slice(last, m.index)));
      }
      const a = document.createElement('a');
      a.href = m[1];
      a.textContent = m[1];
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      container.appendChild(a);
      last = m.index + m[0].length;
    }
    if (last < text.length) {
      container.appendChild(document.createTextNode(text.slice(last)));
    }
  }

  async function fetchTicket(itemId) {
    const data = await apiFetch(`api/items/${itemId}/ticket`, { method: 'POST' });
    return data.ticket;
  }

  async function triggerDownload(item) {
    try {
      const ticket = await fetchTicket(item.id);
      const url = apiUrl(`api/files/${item.id}/download?ticket=${encodeURIComponent(ticket)}`);
      const a = document.createElement('a');
      a.href = url;
      a.download = item.filename || 'download';
      document.body.appendChild(a);
      a.click();
      a.remove();
      maybeAck(item);
    } catch (err) {
      toast(err.message || '下载失败', true);
    }
  }

  function buildItemCard(item) {
    const isMine = state.device && item.sender_device_id === state.device.id;
    const card = document.createElement('article');
    card.className = `item-card${isMine ? ' mine' : ''}`;
    card.dataset.itemId = String(item.id);

    const head = document.createElement('div');
    head.className = 'item-head';
    const sender = document.createElement('span');
    sender.className = 'item-sender';
    sender.textContent = `${roleIcon(item.sender_role)} ${item.sender_name}${isMine ? ' (本机)' : ''}`;
    const kindTag = document.createElement('span');
    const cat = itemCategory(item);
    kindTag.className = `kind-tag kind-${cat}`;
    kindTag.textContent = item.kind === 'text' ? '文字' : item.kind === 'image' ? '图片' : item.kind === 'video' ? '视频' : '文件';
    sender.appendChild(kindTag);
    const meta = document.createElement('span');
    const statusSpan = document.createElement('span');
    statusSpan.className = `item-status-badge${item.status === 'delivered' ? ' item-status-delivered' : ''}`;
    statusSpan.textContent = item.status === 'delivered' ? ' · ✓ 对端已收到' : ' · ☁️ 已存云端（待接收）';
    meta.appendChild(document.createTextNode(fmtTime(item.created_at)));
    meta.appendChild(statusSpan);
    head.appendChild(sender);
    head.appendChild(meta);
    card.appendChild(head);

    if (item.kind === 'text') {
      const textDiv = document.createElement('div');
      textDiv.className = 'item-text';
      renderTextWithLinks(textDiv, item.content || '');
      card.appendChild(textDiv);
    } else if (item.kind === 'image') {
      const wrap = document.createElement('div');
      wrap.className = 'item-img-wrap';
      const img = document.createElement('img');
      img.alt = item.filename || 'image';
      img.loading = 'lazy';
      const loadImg = async (ticket) => {
        const tk = ticket || await fetchTicket(item.id);
        img.src = apiUrl(`api/files/${item.id}/preview?ticket=${encodeURIComponent(tk)}`);
      };
      loadImg(item.preview_ticket).catch(() => {});
      img.onerror = () => {
        if (!img.dataset.retried) {
          img.dataset.retried = '1';
          loadImg(null).catch(() => {});
        }
      };
      wrap.appendChild(img);
      wrap.addEventListener('click', () => openLightbox(item, img.src));
      card.appendChild(wrap);

      const fname = document.createElement('div');
      fname.className = 'file-size';
      fname.style.marginBottom = '8px';
      fname.textContent = `${item.filename} · ${fmtBytes(item.size)}`;
      card.appendChild(fname);
    } else if (item.kind === 'video') {
      const wrap = document.createElement('div');
      wrap.className = 'item-video-wrap';
      const vid = document.createElement('video');
      vid.controls = true;
      vid.playsInline = true;
      vid.preload = 'metadata';
      const loadVid = async (ticket) => {
        const tk = ticket || await fetchTicket(item.id);
        vid.src = apiUrl(`api/files/${item.id}/preview?ticket=${encodeURIComponent(tk)}`);
      };
      loadVid(item.preview_ticket).catch(() => {});
      vid.onerror = () => {
        if (!vid.dataset.retried) {
          vid.dataset.retried = '1';
          loadVid(null).catch(() => {});
        }
      };
      wrap.appendChild(vid);
      card.appendChild(wrap);

      const fname = document.createElement('div');
      fname.className = 'file-size';
      fname.style.marginBottom = '8px';
      fname.textContent = `🎬 ${item.filename} · ${fmtBytes(item.size)}`;
      card.appendChild(fname);
    } else {
      const fbox = document.createElement('div');
      fbox.className = 'item-file-box';
      const badge = document.createElement('div');
      badge.className = 'file-badge';
      badge.textContent = fileIconFor(item.filename);
      const finfo = document.createElement('div');
      finfo.className = 'file-info';
      const fn = document.createElement('div');
      fn.className = 'file-name';
      fn.textContent = item.filename || '文件';
      const fs = document.createElement('div');
      fs.className = 'file-size';
      fs.textContent = fmtBytes(item.size);
      finfo.appendChild(fn);
      finfo.appendChild(fs);
      fbox.appendChild(badge);
      fbox.appendChild(finfo);
      card.appendChild(fbox);
    }

    const foot = document.createElement('div');
    foot.className = 'item-foot';
    const ttl = document.createElement('span');
    ttl.className = 'item-ttl';
    ttl.textContent = fmtTtl(item.expires_at);

    const acts = document.createElement('div');
    acts.className = 'item-actions';

    if (item.kind === 'text') {
      const copyBtn = document.createElement('button');
      copyBtn.className = 'btn btn-primary btn-sm';
      copyBtn.type = 'button';
      copyBtn.textContent = '复制';
      copyBtn.addEventListener('click', async () => {
        const ok = await copyText(item.content || '');
        if (ok) {
          copyBtn.textContent = '已复制 ✓';
          setTimeout(() => { copyBtn.textContent = '复制'; }, 1500);
        } else {
          toast('复制失败，请手动选中复制', true);
        }
      });
      acts.appendChild(copyBtn);
    } else {
      const dlBtn = document.createElement('button');
      dlBtn.className = 'btn btn-primary btn-sm';
      dlBtn.type = 'button';
      dlBtn.textContent = '下载';
      dlBtn.addEventListener('click', () => triggerDownload(item));
      acts.appendChild(dlBtn);
    }

    const delBtn = document.createElement('button');
    delBtn.className = 'btn btn-ghost btn-sm';
    delBtn.type = 'button';
    delBtn.textContent = '删除';
    delBtn.addEventListener('click', async () => {
      try {
        await apiFetch(`api/items/${item.id}`, { method: 'DELETE' });
        removeItemDom(item.id);
      } catch (err) {
        toast(err.message || '删除失败', true);
      }
    });
    acts.appendChild(delBtn);

    foot.appendChild(ttl);
    foot.appendChild(acts);
    card.appendChild(foot);
    return card;
  }

  function upsertItem(item, shouldScroll) {
    const prev = state.items.get(item.id);
    if (prev && prev.preview_ticket && !item.preview_ticket) {
      item.preview_ticket = prev.preview_ticket;
    }
    const near = isNearBottom();
    state.items.set(item.id, item);
    if (item.id > state.maxItemId) state.maxItemId = item.id;

    const list = $('feed-list');
    const existing = list.querySelector(`[data-item-id="${item.id}"]`);
    if (existing && prev && prev.kind === item.kind && prev.content === item.content && prev.filename === item.filename) {
      // Update delivery status & TTL in-place without flickering loaded images/videos
      const stEl = existing.querySelector('.item-status-badge');
      if (stEl) {
        stEl.className = `item-status-badge${item.status === 'delivered' ? ' item-status-delivered' : ''}`;
        stEl.textContent = item.status === 'delivered' ? ' · ✓ 对端已收到' : ' · ☁️ 已存云端（待接收）';
      }
      const ttlEl = existing.querySelector('.item-ttl');
      if (ttlEl) ttlEl.textContent = fmtTtl(item.expires_at);
    } else {
      const card = buildItemCard(item);
      if (existing) {
        existing.replaceWith(card);
      } else {
        list.appendChild(card);
      }
    }
    toggleEmptyState();
    if (shouldScroll && near) scrollToBottom();
  }

  function removeItemDom(id) {
    state.items.delete(id);
    const el = $('feed-list').querySelector(`[data-item-id="${id}"]`);
    if (el) el.remove();
    toggleEmptyState();
  }

  // ---- Send Text ----
  const textInput = $('text-input');
  function autoResizeInput() {
    textInput.style.height = 'auto';
    textInput.style.height = `${Math.min(textInput.scrollHeight, 150)}px`;
  }
  textInput.addEventListener('input', autoResizeInput);

  async function sendText() {
    const content = textInput.value.trim();
    if (!content) return;
    const btn = $('btn-send');
    btn.disabled = true;
    try {
      const data = await apiFetch('api/items/text', { method: 'POST', json: { content } });
      textInput.value = '';
      autoResizeInput();
      if (state.activeFilter !== 'all' && state.activeFilter !== 'text') {
        setFilter('text');
      }
      if (data.item) upsertItem(data.item, true);
      scrollToBottom();
    } catch (err) {
      toast(err.message || '发送失败', true);
    } finally {
      btn.disabled = false;
    }
  }

  $('btn-send').addEventListener('click', sendText);
  textInput.addEventListener('keydown', (e) => {
    const isMobile = /Android|iPhone|iPad/i.test(navigator.userAgent);
    if (e.key === 'Enter' && !e.shiftKey && !isMobile && !e.isComposing) {
      e.preventDefault();
      sendText();
    }
  });

  // ---- Chunked Upload Engine ----
  function renderUploadQueue() {
    const q = $('upload-queue');
    q.innerHTML = '';
    if (state.uploads.size === 0) {
      q.classList.add('hidden');
      return;
    }
    q.classList.remove('hidden');
    for (const [uid, u] of state.uploads.entries()) {
      const row = document.createElement('div');
      row.className = 'upload-row';

      const head = document.createElement('div');
      head.className = 'upload-row-head';
      const name = document.createElement('span');
      name.className = 'upload-name';
      name.textContent = u.filename;
      const cancelBtn = document.createElement('button');
      cancelBtn.className = 'btn btn-ghost btn-sm';
      cancelBtn.type = 'button';
      cancelBtn.textContent = '取消';
      cancelBtn.addEventListener('click', () => cancelUpload(uid));
      head.appendChild(name);
      head.appendChild(cancelBtn);

      const meta = document.createElement('div');
      meta.className = 'upload-meta';
      const left = document.createElement('span');
      left.textContent = u.statusText;
      const right = document.createElement('span');
      right.textContent = `${u.percent}%`;
      meta.appendChild(left);
      meta.appendChild(right);

      const track = document.createElement('div');
      track.className = 'progress-track';
      const fill = document.createElement('div');
      fill.className = 'progress-fill';
      fill.style.width = `${u.percent}%`;
      track.appendChild(fill);

      row.appendChild(head);
      row.appendChild(meta);
      row.appendChild(track);
      q.appendChild(row);
    }
  }

  async function cancelUpload(localId) {
    const u = state.uploads.get(localId);
    if (!u) return;
    u.aborted = true;
    u.controller.abort();
    if (u.serverUploadId) {
      apiFetch(`api/uploads/${u.serverUploadId}`, { method: 'DELETE' }).catch(() => {});
    }
    state.uploads.delete(localId);
    renderUploadQueue();
    toast(`已取消上传：${u.filename}`);
  }

  function enqueueFiles(fileList) {
    const files = Array.from(fileList || []);
    for (const file of files) {
      if (file.size <= 0) {
        toast(`跳过空文件：${file.name}`, true);
        continue;
      }
      if (file.size > state.limits.max_file_bytes) {
        toast(`超过单文件上限 (${fmtBytes(state.limits.max_file_bytes)})：${file.name}`, true);
        continue;
      }
      uploadOneFile(file);
    }
  }

  async function uploadOneFile(file) {
    const localId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const controller = new AbortController();
    const entry = {
      filename: file.name || `paste-${Date.now()}.png`,
      size: file.size,
      percent: 0,
      statusText: `准备上传 (${fmtBytes(file.size)})…`,
      controller,
      aborted: false,
      serverUploadId: null,
    };
    state.uploads.set(localId, entry);
    renderUploadQueue();

    const startTime = Date.now();
    try {
      const init = await apiFetch('api/uploads/init', {
        method: 'POST',
        signal: controller.signal,
        json: {
          filename: entry.filename,
          size: file.size,
          mime_type: file.type || 'application/octet-stream',
          chunk_size: state.limits.chunk_bytes,
        },
      });
      entry.serverUploadId = init.upload_id;
      const chunkSize = init.chunk_size;
      const total = init.total_chunks;
      let uploadedBytes = 0;

      for (let i = 0; i < total; i++) {
        if (entry.aborted) return;
        const start = i * chunkSize;
        const end = Math.min(start + chunkSize, file.size);
        const blob = file.slice(start, end);

        let sent = false;
        for (let attempt = 1; attempt <= 3; attempt++) {
          if (entry.aborted) return;
          try {
            const resp = await fetch(apiUrl(`api/uploads/${init.upload_id}/chunk/${i}`), {
              method: 'PUT',
              headers: {
                'Authorization': `Bearer ${state.token}`,
                'Content-Type': 'application/octet-stream',
              },
              body: blob,
              signal: controller.signal,
            });
            if (!resp.ok) {
              const errData = await resp.json().catch(() => ({}));
              throw new Error(errData.detail || `分片 ${i + 1} 失败 (${resp.status})`);
            }
            sent = true;
            break;
          } catch (err) {
            if (entry.aborted || err.name === 'AbortError') return;
            if (attempt === 3) throw err;
            entry.statusText = `网络波动，分片 ${i + 1}/${total} 重试 (${attempt}/3)…`;
            renderUploadQueue();
            await new Promise((r) => setTimeout(r, attempt * 1200));
          }
        }
        if (!sent) throw new Error('分片上传失败');

        uploadedBytes += (end - start);
        const elapsedSec = Math.max(0.1, (Date.now() - startTime) / 1000);
        const speed = uploadedBytes / elapsedSec;
        entry.percent = Math.min(99, Math.round((uploadedBytes / file.size) * 100));
        entry.statusText = `${fmtBytes(uploadedBytes)} / ${fmtBytes(file.size)} · ${fmtBytes(speed)}/s (分片 ${i + 1}/${total})`;
        renderUploadQueue();
      }

      if (entry.aborted) return;
      entry.statusText = '服务端合并校验中…';
      renderUploadQueue();
      const done = await apiFetch(`api/uploads/${init.upload_id}/complete`, {
        method: 'POST',
        signal: controller.signal,
      });
      state.uploads.delete(localId);
      renderUploadQueue();
      if (done.item) {
        const cat = itemCategory(done.item);
        if (state.activeFilter !== 'all' && state.activeFilter !== cat) {
          setFilter(cat);
        }
        upsertItem(done.item, true);
      }
      if (done.storage) updateStorage(done.storage);
      scrollToBottom();
      toast(`已发送：${entry.filename}`);
    } catch (err) {
      if (entry.aborted || err.name === 'AbortError') return;
      if (entry.serverUploadId) {
        apiFetch(`api/uploads/${entry.serverUploadId}`, { method: 'DELETE' }).catch(() => {});
      }
      state.uploads.delete(localId);
      renderUploadQueue();
      toast(`上传失败：${err.message}`, true);
    }
  }

  // ---- Category Filter Tabs & Input Mode Switcher ----
  document.querySelectorAll('.filter-tab').forEach((btn) => {
    btn.addEventListener('click', () => setFilter(btn.dataset.filter));
  });
  document.querySelectorAll('.input-mode-tab').forEach((btn) => {
    btn.addEventListener('click', () => setInputMode(btn.dataset.inputMode));
  });

  // ---- File Pickers, Drag-Drop & Global Ctrl+V ----
  $('btn-pick-image').addEventListener('click', () => $('input-image').click());
  $('btn-pick-video').addEventListener('click', () => $('input-video').click());
  $('btn-pick-media').addEventListener('click', () => $('input-media').click());
  $('btn-pick-file').addEventListener('click', () => $('input-file').click());
  $('input-image').addEventListener('change', (e) => {
    enqueueFiles(e.target.files);
    e.target.value = '';
  });
  $('input-video').addEventListener('change', (e) => {
    enqueueFiles(e.target.files);
    e.target.value = '';
  });
  $('input-media').addEventListener('change', (e) => {
    enqueueFiles(e.target.files);
    e.target.value = '';
  });
  $('input-file').addEventListener('change', (e) => {
    enqueueFiles(e.target.files);
    e.target.value = '';
  });

  window.addEventListener('dragenter', (e) => {
    if (!state.token || !e.dataTransfer || !e.dataTransfer.types.includes('Files')) return;
    e.preventDefault();
    state.dragDepth++;
    $('drop-overlay').classList.remove('hidden');
  });
  window.addEventListener('dragover', (e) => {
    if (!state.token) return;
    e.preventDefault();
  });
  window.addEventListener('dragleave', (e) => {
    if (!state.token) return;
    state.dragDepth = Math.max(0, state.dragDepth - 1);
    if (state.dragDepth === 0) $('drop-overlay').classList.add('hidden');
  });
  window.addEventListener('drop', (e) => {
    if (!state.token) return;
    e.preventDefault();
    state.dragDepth = 0;
    $('drop-overlay').classList.add('hidden');
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      enqueueFiles(e.dataTransfer.files);
    }
  });

  window.addEventListener('paste', (e) => {
    if (!state.token) return;
    const cd = e.clipboardData;
    if (!cd) return;
    const files = [];
    for (const item of cd.items || []) {
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f) {
          const ext = (f.type && f.type.split('/')[1]) || 'png';
          const named = f.name && f.name !== 'image.png'
            ? f
            : new File([f], `截图_${fmtTime(Date.now() / 1000).replace(/:/g, '')}.${ext}`, { type: f.type || 'image/png' });
          files.push(named);
        }
      }
    }
    if (files.length > 0) {
      e.preventDefault();
      openPasteModal(files);
      return;
    }
    // If pasting text while not focused in input/textarea, focus composer and paste there
    const active = document.activeElement;
    if (active && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT')) return;
    const text = cd.getData('text/plain');
    if (text) {
      e.preventDefault();
      setInputMode('text');
      textInput.value = textInput.value ? `${textInput.value}\n${text}` : text;
      autoResizeInput();
      textInput.focus();
      toast('已粘贴到输入框，按 Enter 发送');
    }
  });

  function openPasteModal(files) {
    state.pendingPasteFiles = files;
    const body = $('paste-preview-body');
    body.innerHTML = '';
    for (const f of files) {
      if (f.type && f.type.startsWith('image/')) {
        const img = document.createElement('img');
        img.src = URL.createObjectURL(f);
        img.onload = () => URL.revokeObjectURL(img.src);
        body.appendChild(img);
      }
      const info = document.createElement('div');
      info.className = 'file-size';
      info.textContent = `${f.name} (${fmtBytes(f.size)})`;
      body.appendChild(info);
    }
    $('paste-modal').classList.remove('hidden');
  }

  function confirmPasteUpload() {
    const files = state.pendingPasteFiles;
    state.pendingPasteFiles = [];
    $('paste-modal').classList.add('hidden');
    if (files.length) enqueueFiles(files);
  }
  $('btn-paste-confirm').addEventListener('click', confirmPasteUpload);

  // ---- QR Modal ----
  async function loadQrCode() {
    const wrap = $('qr-img-wrap');
    wrap.textContent = '生成中…';
    clearInterval(state.qrTimer);
    try {
      const base_url = `${window.location.origin}${BASE_PATH}`;
      const data = await apiFetch('api/pair-codes', { method: 'POST', json: { base_url } });
      state.qrPairUrl = data.pair_url;
      const img = document.createElement('img');
      img.alt = 'QR Code';
      img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(data.qr_svg)}`;
      wrap.innerHTML = '';
      wrap.appendChild(img);

      if (state.token && state.device && window.QuickDropNative && window.QuickDropNative.saveDeviceAuth) {
        try { window.QuickDropNative.saveDeviceAuth(state.token, JSON.stringify(state.device)); } catch {}
      }
      if (data.no_auth) {
        $('qr-modal-title').textContent = '手机扫码直接打开';
        $('qr-code-box').classList.add('hidden');
        $('btn-refresh-qr').classList.add('hidden');
        $('qr-countdown').textContent = '手机扫码或打开链接即可直接互传，免输密码';
      } else {
        $('qr-modal-title').textContent = '手机扫码快速配对';
        $('qr-code-box').classList.remove('hidden');
        $('btn-refresh-qr').classList.remove('hidden');
        $('qr-code-text').textContent = `${data.code.slice(0, 3)} ${data.code.slice(3)}`;
        const updateTimer = () => {
          const left = Math.max(0, Math.floor(data.expires_at - Date.now() / 1000));
          if (left <= 0) {
            $('qr-countdown').textContent = '配对码已过期，请点击刷新';
            clearInterval(state.qrTimer);
          } else {
            const m = String(Math.floor(left / 60)).padStart(2, '0');
            const s = String(left % 60).padStart(2, '0');
            $('qr-countdown').textContent = `剩余有效时间 ${m}:${s}（单次使用后即失效）`;
          }
        };
        updateTimer();
        state.qrTimer = setInterval(updateTimer, 1000);
      }
    } catch (err) {
      wrap.textContent = err.message || '生成失败';
    }
  }

  $('btn-qr').addEventListener('click', () => {
    $('qr-modal').classList.remove('hidden');
    loadQrCode();
    fetch(apiUrl('api/app/latest')).then(r => r.json()).then(info => {
      const btn = $('btn-download-apk');
      if (info && info.available) {
        btn.textContent = `下载安卓版 v${info.version_name}`;
        btn.classList.remove('hidden');
      } else {
        btn.classList.add('hidden');
      }
    }).catch(() => {});
  });
  $('btn-refresh-qr').addEventListener('click', loadQrCode);
  $('btn-copy-pair-url').addEventListener('click', async () => {
    if (!state.qrPairUrl) return;
    const ok = await copyText(state.qrPairUrl);
    toast(ok ? '已复制链接' : '复制失败', !ok);
  });

  // ---- Devices Modal ----
  async function loadDevices() {
    const list = $('devices-list');
    list.textContent = '加载中…';
    try {
      const data = await apiFetch('api/devices');
      list.innerHTML = '';
      for (const d of data.devices || []) {
        const row = document.createElement('div');
        row.className = 'device-row';
        const left = document.createElement('div');
        const title = document.createElement('div');
        title.className = 'device-title';
        title.textContent = `${d.online ? '🟢' : '⚪'} ${roleIcon(d.role)} ${d.name}${d.is_current ? ' (本机)' : ''}`;
        const sub = document.createElement('div');
        sub.className = 'device-sub';
        sub.textContent = `最近活跃：${new Date(d.last_seen_at * 1000).toLocaleString()}`;
        left.appendChild(title);
        left.appendChild(sub);
        row.appendChild(left);

        if (!d.is_current) {
          const revBtn = document.createElement('button');
          revBtn.className = 'btn btn-ghost btn-sm btn-danger-text';
          revBtn.type = 'button';
          revBtn.textContent = '吊销';
          revBtn.addEventListener('click', async () => {
            await apiFetch(`api/devices/${d.id}`, { method: 'DELETE' });
            toast(`已吊销：${d.name}`);
            loadDevices();
          });
          row.appendChild(revBtn);
        }
        list.appendChild(row);
      }
    } catch (err) {
      list.textContent = err.message || '加载失败';
    }
  }

  $('btn-devices').addEventListener('click', () => {
    $('devices-modal').classList.remove('hidden');
    if (window.QuickDropNative && window.QuickDropNative.checkUpdateNow) {
      const uBtn = $('btn-app-update');
      const v = window.QuickDropNative.getAppVersion ? window.QuickDropNative.getAppVersion() : '';
      uBtn.textContent = v ? `检查更新 (v${v})` : '检查热更新';
      uBtn.classList.remove('hidden');
    }
    loadDevices();
  });

  $('btn-app-update').addEventListener('click', () => {
    if (window.QuickDropNative && window.QuickDropNative.checkUpdateNow) {
      window.QuickDropNative.checkUpdateNow();
    }
  });

  $('btn-revoke-others').addEventListener('click', async () => {
    if (!confirm('确定要吊销除本机以外的全部设备凭证吗？')) return;
    try {
      const res = await apiFetch('api/devices/revoke-others', { method: 'POST' });
      toast(`已吊销 ${res.revoked_count} 台其他设备`);
      loadDevices();
    } catch (err) {
      toast(err.message || '操作失败', true);
    }
  });

  $('btn-logout-self').addEventListener('click', async () => {
    if (!confirm('确定退出当前设备吗？下次需重新输入口令或扫码配对。')) return;
    if (state.device) {
      await apiFetch(`api/devices/${state.device.id}`, { method: 'DELETE' }).catch(() => {});
    }
    $('devices-modal').classList.add('hidden');
    clearAuthAndShowPair();
  });

  $('btn-clear').addEventListener('click', async () => {
    if (state.items.size === 0) {
      toast('当前没有可清空的记录');
      return;
    }
    if (!confirm('确定清空全部文字记录并删除服务器暂存文件吗？')) return;
    try {
      await apiFetch('api/items', { method: 'DELETE' });
      toast('已清空全部记录与暂存文件');
    } catch (err) {
      toast(err.message || '清空失败', true);
    }
  });

  // ---- Lightbox & Modal Closing ----
  function openLightbox(item, src) {
    state.lightboxItem = item;
    $('lightbox-caption').textContent = `${item.filename} (${fmtBytes(item.size)})`;
    $('lightbox-img').src = src;
    $('lightbox').classList.remove('hidden');
  }

  function closeLightbox() {
    $('lightbox').classList.add('hidden');
    $('lightbox-img').src = '';
    state.lightboxItem = null;
  }

  $('btn-lightbox-close').addEventListener('click', closeLightbox);
  $('btn-lightbox-download').addEventListener('click', () => {
    if (state.lightboxItem) triggerDownload(state.lightboxItem);
  });
  $('lightbox').addEventListener('click', (e) => {
    if (e.target === $('lightbox')) closeLightbox();
  });

  document.querySelectorAll('[data-close]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = btn.getAttribute('data-close');
      $(id).classList.add('hidden');
      if (id === 'qr-modal') clearInterval(state.qrTimer);
      if (id === 'paste-modal') state.pendingPasteFiles = [];
    });
  });

  document.querySelectorAll('.modal').forEach((m) => {
    m.addEventListener('click', (e) => {
      if (e.target === m) {
        m.classList.add('hidden');
        if (m.id === 'qr-modal') clearInterval(state.qrTimer);
        if (m.id === 'paste-modal') state.pendingPasteFiles = [];
      }
    });
  });

  window.addEventListener('keydown', (e) => {
    if (!$('paste-modal').classList.contains('hidden')) {
      if (e.key === 'Enter') { e.preventDefault(); confirmPasteUpload(); }
      if (e.key === 'Escape') { $('paste-modal').classList.add('hidden'); state.pendingPasteFiles = []; }
      return;
    }
    if (e.key === 'Escape') {
      if (!$('lightbox').classList.contains('hidden')) closeLightbox();
      $('qr-modal').classList.add('hidden');
      clearInterval(state.qrTimer);
      $('devices-modal').classList.add('hidden');
    }
  });

  // Periodically refresh TTL countdown labels
  setInterval(() => {
    for (const [id, item] of state.items.entries()) {
      const card = $('feed-list').querySelector(`[data-item-id="${id}"]`);
      if (!card) continue;
      const ttlEl = card.querySelector('.item-ttl');
      if (ttlEl) ttlEl.textContent = fmtTtl(item.expires_at);
    }
  }, 60000);

  boot();
})();
