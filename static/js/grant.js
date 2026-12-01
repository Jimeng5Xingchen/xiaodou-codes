/* ==========================================================================
   第三方授权抓取模块（「我的账号」页）
   负责：平台授权弹窗、第三方登录页内嵌（失败自动降级为外链/二维码）、
        凭证加密提交、授权状态与剩余天数展示、撤销。
   挂载为 window.XDGrant，由页面加载后初始化。
   ========================================================================== */
(function () {
  'use strict';

  var $ = function (s) { return document.querySelector(s); };

  var state = {
    data: null,        // {grants, platforms, ttlDays, captureEnabled}
    current: null,     // 当前正在编辑的平台
    loaded: false,
    lastFocus: null
  };

  /* ---------------- 基础工具 ---------------- */

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function toast(t) {
    var el = $('#toast');
    if (!el) return;
    el.textContent = t;
    el.classList.add('show');
    setTimeout(function () { el.classList.remove('show'); }, 1800);
  }

  function msg(text, cls) {
    var el = $('#grantMsg');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'mmsg ' + (cls || '');
  }

  function apiBase() {
    try { if (typeof API_BASE !== 'undefined' && API_BASE) return String(API_BASE).replace(/\/+$/, ''); } catch (e) { }
    try {
      var c = window.__XD_CONFIG__ || {};
      if (c.api) return String(c.api).replace(/\/+$/, '');
    } catch (e) { }
    return '';
  }

  function apiUrl(path) {
    var base = apiBase();
    var sc = '';
    try {
      if (typeof API_SHARECODE !== 'undefined' && API_SHARECODE) sc = API_SHARECODE;
    } catch (e) { }
    try {
      if (!sc) sc = new URLSearchParams(location.search).get('sharecode') || '';
    } catch (e) { }
    var url = base + path;
    if (sc) url += (path.indexOf('?') >= 0 ? '&' : '?') + 'sharecode=' + encodeURIComponent(sc);
    return url;
  }

  function token() {
    try { return localStorage.getItem('xd_token') || ''; } catch (e) { return ''; }
  }

  async function req(path, opts) {
    opts = opts || {};
    opts.headers = opts.headers || {};
    opts.headers['X-User-Token'] = token();
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    var r = await fetch(apiUrl(path), opts);
    var j = null;
    try { j = await r.json(); } catch (e) { j = { ok: false, error: '响应解析失败' }; }
    return j;
  }

  /* ---------------- 数据加载 ---------------- */

  async function load(force) {
    if (!window.ME) return;
    if (state.loaded && !force) return;
    var j = await req('/api/grants');
    if (!j.ok) return;
    state.data = j;
    state.loaded = true;
    render();
  }

  function grantMap() {
    var m = {};
    (state.data && state.data.grants || []).forEach(function (g) { m[g.platform] = g; });
    return m;
  }

  /* ---------------- 渲染 ---------------- */

  function render() {
    var d = state.data;
    if (!d) return;

    // 入口小圆点：有生效授权就点亮
    var dot = $('#grantEntryDot');
    var anyActive = (d.grants || []).some(function (g) { return g.active; });
    if (dot) dot.classList.toggle('on', !!anyActive && !!d.captureEnabled);

    // 弹窗状态
    var st = $('#grantState');
    if (st) {
      var on = !!d.captureEnabled;
      st.classList.toggle('on', on);
      st.innerHTML = '<span class="dot"></span>' + (on ? '抓取已开启' : '抓取未开启');
    }
    var toggle = $('#grantCaptureToggle');
    if (toggle) {
      toggle.checked = !!d.captureEnabled;
      toggle.disabled = true; // 只读展示：由管理端统一控制，用户不可切换
    }

    var platforms = d.platforms || [];
    var gm = grantMap();
    var list = $('#grantPlatformList');
    if (!platforms.length) {
      list.innerHTML = '<div class="mcp-empty">暂无可用平台，请联系管理员配置。</div>';
      return;
    }
    list.innerHTML = platforms.map(function (p) {
      var g = gm[p.key];
      var badge = '';
      var badgeCls = 'grant-badge';
      if (!g) {
        badge = '未授权';
      } else if (!g.active) {
        badge = g.revoked ? '已撤销' : '已过期';
        badgeCls += ' off';
      } else {
        badge = '生效中 · 剩 ' + g.daysLeft + ' 天';
        badgeCls += ' live';
      }
      var fp = g && g.fingerprint ? '<span class="grant-fp">' + esc(g.fingerprint) + '</span>' : '';
      var name = g && g.loginName ? '<span class="grant-login">' + esc(g.loginName) + '</span>' : '';
      return '<button type="button" class="grant-item" data-platform="' + esc(p.key) + '"' +
        (p.enabled ? '' : ' disabled') + '>' +
        '<span class="grant-icon">' + esc(p.icon || p.name.slice(0, 1)) + '</span>' +
        '<span class="grant-item-main">' +
        '<b>' + esc(p.name) + '</b>' +
        '<span class="grant-item-sub">' + name + fp + '</span>' +
        '</span>' +
        '<span class="' + badgeCls + '">' + esc(badge) + '</span>' +
        '<span class="grant-item-arrow">›</span>' +
        '</button>';
    }).join('');

    Array.prototype.forEach.call(list.querySelectorAll('.grant-item'), function (btn) {
      btn.onclick = function () { openEditor(btn.getAttribute('data-platform')); };
    });
  }

  /* ---------------- 平台编辑器 ---------------- */

  function platformObj(key) {
    return ((state.data && state.data.platforms) || []).filter(function (p) { return p.key === key; })[0] || null;
  }

  function openEditor(key) {
    var p = platformObj(key);
    if (!p) return;
    state.current = p;

    $('#grantPlatformList').hidden = true;
    $('.grant-switchline') && ($('.grant-switchline').hidden = true);
    var ed = $('#grantEditor');
    ed.hidden = false;
    $('#grantEditorName').textContent = p.name;
    $('#grantHint').textContent = p.hint || '';
    $('#grantSecret').value = '';
    $('#grantLoginName').value = '';
    msg('');

    var g = grantMap()[key];
    if (g && g.loginName) $('#grantLoginName').value = g.loginName;
    var revokeBtn = $('#grantRevoke');
    revokeBtn.disabled = !(g && (g.active || !g.revoked));
    revokeBtn.textContent = g && g.active ? '撤销授权' : '清除记录';

    // 登录页内嵌：多数平台会拒绝被 iframe 打开，超时/报错则降级为外链
    var frame = $('#grantFrame');
    var fallback = $('#grantFrameFallback');
    fallback.hidden = true;
    frame.hidden = false;
    frame.src = p.loginUrl || 'about:blank';
    $('#grantOpenLogin').onclick = function () {
      window.open(p.loginUrl, '_blank', 'noopener');
    };

    // 二维码：配置了 qrUrl 才显示。这里用二维码图片服务把扫码页地址转成二维码，
    // 若平台本身提供二维码图片（以图片后缀或 data: 开头），则直接显示。
    var qrBox = $('#grantQrBox');
    var qrImg = $('#grantQrImg');
    if (p.qrUrl) {
      qrBox.hidden = false;
      var isImage = /\.(png|jpe?g|gif|webp|svg)(\?|$)/i.test(p.qrUrl) || p.qrUrl.indexOf('data:image') === 0;
      qrImg.src = isImage ? p.qrUrl : ('https://api.qrserver.com/v1/create-qr-code/?size=180x180&data=' + encodeURIComponent(p.qrUrl));
      $('#grantOpenQr').onclick = function () { window.open(p.qrUrl, '_blank', 'noopener'); };
    } else {
      qrBox.hidden = true;
      qrImg.removeAttribute('src');
    }

    var settled = false;
    function degrade() {
      if (settled) return;
      settled = true;
      frame.hidden = true;
      fallback.hidden = false;
    }
    frame.onload = function () { settled = true; }; // 能加载就保持内嵌
    setTimeout(degrade, 3500); // 3.5 秒还没 load 事件，判定被拦截
  }

  function backToList() {
    $('#grantEditor').hidden = true;
    $('#grantPlatformList').hidden = false;
    var sw = $('.grant-switchline');
    if (sw) sw.hidden = false;
    $('#grantFrame').src = 'about:blank';
    state.current = null;
  }

  /* ---------------- 保存 / 撤销 ---------------- */

  async function save() {
    if (!state.current) return;
    var secret = ($('#grantSecret').value || '').trim();
    var loginName = ($('#grantLoginName').value || '').trim();
    if (secret.length < 8) {
      msg('请粘贴完整的 Cookie 或 Token（至少 8 个字符）', 'err');
      return;
    }
    var btn = $('#grantSave');
    var old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '加密保存中…';
    var j = await req('/api/grants', {
      method: 'POST',
      body: {
        platform: state.current.key,
        secret: secret,
        loginName: loginName,
        authMode: 'cookie'
      }
    });
    btn.disabled = false;
    btn.textContent = old;
    if (!j.ok) {
      msg(j.error || '保存失败', 'err');
      return;
    }
    $('#grantSecret').value = ''; // 立即从输入框清除明文
    msg('已加密保存，授权 ' + (state.data.ttlDays || 30) + ' 天有效', 'ok');
    toast('授权已加密保存');
    state.loaded = false;
    await load(true);
    backToList();
  }

  async function revoke() {
    if (!state.current) return;
    var j = await req('/api/grants/' + encodeURIComponent(state.current.key), { method: 'DELETE' });
    if (!j.ok) {
      msg(j.error || '撤销失败', 'err');
      return;
    }
    msg('授权已撤销，凭证已清除', 'ok');
    state.loaded = false;
    await load(true);
    backToList();
  }

  /* ---------------- 弹窗开关 ---------------- */

  function openModal() {
    var mask = $('#grantMask');
    if (!mask) return;
    state.lastFocus = document.activeElement;
    mask.classList.add('show');
    document.body.style.overflow = 'hidden';
    backToList();
    load();
  }

  function closeModal() {
    var mask = $('#grantMask');
    if (!mask || !mask.classList.contains('show')) return;
    mask.classList.remove('show');
    document.body.style.overflow = '';
    $('#grantFrame').src = 'about:blank';
    if (state.lastFocus && state.lastFocus.focus) {
      try { state.lastFocus.focus(); } catch (e) { }
    }
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    var openBtn = $('#grantOpenBtn');
    if (openBtn) openBtn.onclick = openModal;
    var closeBtn = $('#grantClose');
    if (closeBtn) closeBtn.onclick = closeModal;
    var mask = $('#grantMask');
    if (mask) {
      mask.onclick = function (e) { if (e.target === mask) closeModal(); };
    }
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        var m = $('#grantMask');
        if (m && m.classList.contains('show')) closeModal();
      }
    });

    var back = $('#grantBack');
    if (back) back.onclick = backToList;
    var saveBtn = $('#grantSave');
    if (saveBtn) saveBtn.onclick = save;
    var revokeBtn = $('#grantRevoke');
    if (revokeBtn) revokeBtn.onclick = revoke;
  }

  window.XDGrant = {
    init: init,
    load: function () { state.loaded = false; return load(true); },
    refreshDot: function () { if (state.data) render(); }
  };
})();
