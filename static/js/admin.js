/* ==========================================================================
   管理页逻辑：系统邮箱授权 / 注册策略 / 用户组 / 用户治理
   作为独立模块挂载到 window.XDAdmin，页面在切换到「管理」页时按需初始化。
   ========================================================================== */
(function () {
  'use strict';

  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };

  var state = {
    groups: [],
    mailAccounts: [],
    settings: {},
    grantConfig: null,
    grantStats: null,
    announcements: [],
    notices: [],
    links: [],
    rules: {},
    crawlConfig: null,
    layoutMode: 'nav',
    activeModule: '',
    collapsed: {},
    editingMailId: 0,
    editingAnnId: 0,
    editingLinkId: 0,
    loaded: false
  };

  function token() {
    try { return localStorage.getItem('xd_token') || ''; } catch (e) { return ''; }
  }

  function isAdmin() {
    return !!(window.ME && window.ME.role === 'admin');
  }

  function toast(t) {
    var el = $('#toast');
    if (!el) return;
    el.textContent = t;
    el.classList.add('show');
    setTimeout(function () { el.classList.remove('show'); }, 1800);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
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
    if (!j.ok && j.error) toast(j.error);
    return j;
  }

  function msg(id, text, cls) {
    var el = $(id);
    if (!el) return;
    el.textContent = text || '';
    el.className = 'mmsg ' + (cls || '');
  }

  // ------------------------------------------------------------------
  // 加载
  // ------------------------------------------------------------------

  async function load() {
    if (!isAdmin()) {
      $('#adminPanel').hidden = true;
      $('#adminGuest').hidden = false;
      return;
    }
    $('#adminPanel').hidden = false;
    $('#adminGuest').hidden = true;

    var j = await req('/api/admin/overview');
    if (!j.ok) return;
    state.settings = j.settings || {};
    state.groups = j.groups || [];
    state.mailAccounts = j.mailAccounts || [];
    state.grantConfig = j.grantConfig || null;
    state.grantStats = j.grantStats || null;
    state.announcements = j.announcements || [];
    state.notices = j.notices || [];
    state.links = j.links || [];
    state.rules = j.contributionRules || {};
    state.inviteQuota = j.inviteQuota || 3;
    state.crawlConfig = j.crawlConfig || null;

    renderSettings();
    renderCrawlConfig();
    var iqInput = $('#inviteQuotaInput');
    if (iqInput) iqInput.value = state.inviteQuota;
    renderAnnouncements();
    renderNotices();
    renderRules();
    renderLinks();
    renderGrantConfig();
    renderGrantList();
    renderGroups();
    renderMail();
    renderGroupFilter();
    await loadUsers();
    state.loaded = true;
  }

  // ------------------------------------------------------------------
  // 布局：二级导航 / 折叠面板 / 全部展开
  // ------------------------------------------------------------------

  var LS_LAYOUT = 'xd_admin_layout';
  var LS_MODULE = 'xd_admin_module';
  var LS_COLLAPSED = 'xd_admin_collapsed';
  var _modules = [];

  function lsGet(key, def) {
    try { var v = localStorage.getItem(key); return v === null ? def : v; } catch (e) { return def; }
  }
  function lsSet(key, val) {
    try { localStorage.setItem(key, val); } catch (e) {}
  }

  function buildModules() {
    var box = $('#admModules');
    if (!box) return [];
    var cards = Array.prototype.slice.call(box.querySelectorAll(':scope > .admin-card'));
    _modules = cards.map(function (el, i) {
      var h3 = el.querySelector(':scope > h3');
      var clone = h3 ? h3.cloneNode(true) : null;
      if (clone) {
        Array.prototype.slice.call(clone.querySelectorAll('.adm-badge')).forEach(function (b) {
          b.parentNode.removeChild(b);
        });
      }
      var title = clone ? String(clone.textContent || '').trim() : ('模块 ' + (i + 1));
      var id = 'adm-mod-' + i;
      el.setAttribute('data-module', id);
      return { id: id, title: title, el: el };
    });
    return _modules;
  }

  function buildNav() {
    var nav = $('#admNav');
    if (!nav) return;
    nav.innerHTML = _modules.map(function (m, i) {
      return '<button type="button" data-module="' + m.id + '">' +
        '<span class="adm-nav-ico">' + (i + 1) + '</span>' +
        '<span>' + esc(m.title) + '</span></button>';
    }).join('');
    Array.prototype.slice.call(nav.querySelectorAll('button')).forEach(function (btn) {
      btn.onclick = function () { activateModule(btn.getAttribute('data-module')); };
    });
  }

  function activateModule(id) {
    state.activeModule = id;
    lsSet(LS_MODULE, id);
    applyLayout();
    var panel = $('#adminPanel');
    if (panel && panel.scrollIntoView) {
      try { panel.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {}
    }
  }

  function applyLayout() {
    var panel = $('#adminPanel');
    if (!panel) return;
    panel.setAttribute('data-mode', state.layoutMode);
    // 同步模式按钮高亮
    Array.prototype.slice.call($$('#admLayoutModes button')).forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-mode') === state.layoutMode);
    });
    // 二级导航：模块高亮 + 当前模块显示
    if (state.layoutMode === 'nav') {
      if (!_modules.some(function (m) { return m.id === state.activeModule; })) {
        state.activeModule = _modules.length ? _modules[0].id : '';
      }
      Array.prototype.slice.call($$('#admNav button')).forEach(function (b) {
        b.classList.toggle('active', b.getAttribute('data-module') === state.activeModule);
      });
      _modules.forEach(function (m) {
        m.el.classList.toggle('adm-active', m.id === state.activeModule);
      });
    } else {
      Array.prototype.slice.call($$('#admNav button')).forEach(function (b) {
        b.classList.remove('active');
      });
      _modules.forEach(function (m) { m.el.classList.remove('adm-active'); });
    }
    // 折叠面板：按保存状态收起
    if (state.layoutMode === 'accordion') {
      _modules.forEach(function (m) {
        m.el.classList.toggle('adm-collapsed', !!state.collapsed[m.id]);
      });
    } else {
      _modules.forEach(function (m) { m.el.classList.remove('adm-collapsed'); });
    }
  }

  function setLayoutMode(mode) {
    if (['nav', 'accordion', 'plain'].indexOf(mode) < 0) mode = 'nav';
    state.layoutMode = mode;
    lsSet(LS_LAYOUT, mode);
    applyLayout();
  }

  function initLayout() {
    buildModules();
    buildNav();
    var saved = lsGet(LS_LAYOUT, 'nav');
    state.layoutMode = ['nav', 'accordion', 'plain'].indexOf(saved) >= 0 ? saved : 'nav';
    state.activeModule = lsGet(LS_MODULE, '');
    var savedCollapsed = lsGet(LS_COLLAPSED, '');
    if (savedCollapsed) {
      try { state.collapsed = JSON.parse(savedCollapsed) || {}; } catch (e) { state.collapsed = {}; }
    } else {
      // 首次使用折叠面板：默认全部收起，需要时才展开
      state.collapsed = {};
      _modules.forEach(function (m) { state.collapsed[m.id] = true; });
    }
    Array.prototype.slice.call($$('#admLayoutModes button')).forEach(function (b) {
      b.onclick = function () { setLayoutMode(b.getAttribute('data-mode')); };
    });
    // 折叠面板：点击标题切换展开
    _modules.forEach(function (m) {
      var h3 = m.el.querySelector(':scope > h3');
      if (!h3) return;
      h3.onclick = function () {
        if (state.layoutMode !== 'accordion') return;
        state.collapsed[m.id] = !state.collapsed[m.id];
        lsSet(LS_COLLAPSED, JSON.stringify(state.collapsed));
        m.el.classList.toggle('adm-collapsed', !!state.collapsed[m.id]);
      };
    });
    applyLayout();
  }

  // ------------------------------------------------------------------
  // 注册策略
  // ------------------------------------------------------------------

  function renderSettings() {
    var s = state.settings || {};
    $('#setAllowSpecial').checked = !!s.allowSpecialEmail;
    $('#setRegEnabled').checked = !!s.registrationEnabled;
    var wo = $('#setWhitelistOnly');
    if (wo) wo.checked = !!s.whitelistOnly;
    $('#setWhitelist').value = (s.emailWhitelist || []).join('\n');
  }

  async function saveSettings() {
    var btn = $('#setSaveBtn');
    btn.disabled = true;
    var j = await req('/api/admin/settings', {
      method: 'POST',
      body: {
        allowSpecialEmail: $('#setAllowSpecial').checked,
        registrationEnabled: $('#setRegEnabled').checked,
        whitelistOnly: $('#setWhitelistOnly').checked,
        emailWhitelist: $('#setWhitelist').value
      }
    });
    btn.disabled = false;
    if (j.ok) {
      state.settings = j.settings || state.settings;
      renderSettings();
      msg('#setMsg', '设置已保存', 'ok');
      toast('注册策略已保存');
    } else {
      msg('#setMsg', j.error || '保存失败', 'err');
    }
  }

  async function saveInviteQuota() {
    var input = $('#inviteQuotaInput');
    if (!input) return;
    var j = await req('/api/admin/invite-quota', {
      method: 'POST', body: { quota: parseInt(input.value, 10) || 0 }
    });
    if (j.ok) {
      state.inviteQuota = j.quota;
      msg('#inviteQuotaMsg', '已保存', 'ok');
      toast('邀请名额已保存');
    } else {
      msg('#inviteQuotaMsg', j.error || '保存失败', 'err');
    }
  }

  // ------------------------------------------------------------------
  // 抓取关键词与识别
  // ------------------------------------------------------------------

  function renderCrawlConfig() {
    var b = (state.crawlConfig && state.crawlConfig.bilibili) || {};
    var kw = $('#crawlKeywords');
    if (kw) kw.value = (b.keywords || []).join('\n');
    var aw = $('#crawlAdWords');
    if (aw) aw.value = (b.adKeywords || []).join('\n');
    var set = function (id, val, def) {
      var el = $(id);
      if (el) el.checked = (val === undefined || val === null) ? !!def : !!val;
    };
    set('#crawlEnabled', b.enabled, true);
    set('#crawlFilterAds', b.filterAds, true);
    set('#crawlScanTitle', b.scanTitle, true);
    set('#crawlScanDesc', b.scanDesc, true);
    set('#crawlScanComments', b.scanComments, true);
    var mv = $('#crawlMaxVideos');
    if (mv) mv.value = b.maxVideos || 60;
    var cw = $('#crawlWorkers');
    if (cw) cw.value = b.commentWorkers || 10;

    var r = (state.crawlConfig && state.crawlConfig.reddit) || {};
    var rk = $('#crawlRedditKeywords');
    if (rk) rk.value = (r.keywords || []).join('\n');
    set('#crawlRedditEnabled', r.enabled, true);
    set('#crawlRedditPosts', r.scanPosts, true);
    set('#crawlRedditComments', r.scanComments, true);
    var rm = $('#crawlRedditMax');
    if (rm) rm.value = r.maxPosts || 25;

    var q = (state.crawlConfig && state.crawlConfig.quora) || {};
    var qk = $('#crawlQuoraKeywords');
    if (qk) qk.value = (q.keywords || []).join('\n');
    set('#crawlQuoraEnabled', q.enabled, true);
    var qm = $('#crawlQuoraMax');
    if (qm) qm.value = q.maxPosts || 25;
  }

  function lines(id) {
    var el = $(id);
    if (!el) return [];
    return String(el.value || '').split(/\r?\n/).map(function (s) {
      return s.trim();
    }).filter(Boolean);
  }

  async function saveCrawlConfig() {
    var btn = $('#crawlSaveBtn');
    if (btn) btn.disabled = true;
    var payload = {
      bilibili: {
        keywords: lines('#crawlKeywords'),
        adKeywords: lines('#crawlAdWords'),
        enabled: $('#crawlEnabled') ? $('#crawlEnabled').checked : true,
        filterAds: $('#crawlFilterAds') ? $('#crawlFilterAds').checked : true,
        scanTitle: $('#crawlScanTitle') ? $('#crawlScanTitle').checked : true,
        scanDesc: $('#crawlScanDesc') ? $('#crawlScanDesc').checked : true,
        scanComments: $('#crawlScanComments') ? $('#crawlScanComments').checked : true,
        maxVideos: parseInt(($('#crawlMaxVideos') || {}).value, 10) || 60,
        commentWorkers: parseInt(($('#crawlWorkers') || {}).value, 10) || 10
      },
      reddit: {
        keywords: lines('#crawlRedditKeywords'),
        adKeywords: lines('#crawlAdWords'),
        enabled: $('#crawlRedditEnabled') ? $('#crawlRedditEnabled').checked : true,
        scanPosts: $('#crawlRedditPosts') ? $('#crawlRedditPosts').checked : true,
        scanComments: $('#crawlRedditComments') ? $('#crawlRedditComments').checked : true,
        filterAds: $('#crawlFilterAds') ? $('#crawlFilterAds').checked : true,
        maxPosts: parseInt(($('#crawlRedditMax') || {}).value, 10) || 25
      },
      quora: {
        keywords: lines('#crawlQuoraKeywords'),
        adKeywords: lines('#crawlAdWords'),
        enabled: $('#crawlQuoraEnabled') ? $('#crawlQuoraEnabled').checked : true,
        filterAds: $('#crawlFilterAds') ? $('#crawlFilterAds').checked : true,
        maxPosts: parseInt(($('#crawlQuoraMax') || {}).value, 10) || 25
      }
    };
    var j = await req('/api/admin/crawl-config', { method: 'POST', body: payload });
    if (btn) btn.disabled = false;
    if (j.ok) {
      state.crawlConfig = j.config || state.crawlConfig;
      renderCrawlConfig();
      msg('#crawlMsg', '已保存，正在重新采集', 'ok');
      toast('抓取配置已保存');
    } else {
      msg('#crawlMsg', j.error || '保存失败', 'err');
    }
  }

  // ------------------------------------------------------------------
  // 站内公告
  // ------------------------------------------------------------------

  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts * 1000);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
      String(d.getDate()).padStart(2, '0') + ' ' + String(d.getHours()).padStart(2, '0') + ':' +
      String(d.getMinutes()).padStart(2, '0');
  }

  function renderAnnouncements() {
    var box = $('#annList');
    $('#annCount').textContent = state.announcements.length;
    if (!state.announcements.length) {
      box.innerHTML = '<div class="adm-empty">暂无公告。</div>';
      return;
    }
    box.innerHTML = state.announcements.map(function (a) {
      var status = !a.enabled ? '已停用' : (a.pinned ? '置顶' : '正常');
      return '<div class="gov-item">' +
        '<div class="gov-main"><b>' + esc(a.title || '（无标题）') + '</b>' +
        '<span>' + esc(a.content.slice(0, 80)) + (a.content.length > 80 ? '…' : '') + '</span>' +
        '<span class="gov-time">' + fmtTime(a.createdAt) + ' · ' + status + '</span></div>' +
        '<div class="gov-ops">' +
        '<button type="button" class="gov-edit" data-id="' + a.id + '">编辑</button>' +
        '<button type="button" class="gov-del" data-id="' + a.id + '">删除</button>' +
        '</div></div>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('.gov-edit'), function (b) {
      b.onclick = function () { editAnnouncement(parseInt(b.getAttribute('data-id'), 10)); };
    });
    Array.prototype.forEach.call(box.querySelectorAll('.gov-del'), function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/announcements/' + b.getAttribute('data-id'), { method: 'DELETE' });
        if (j.ok) { state.announcements = j.announcements; renderAnnouncements(); toast('公告已删除'); }
      };
    });
  }

  function editAnnouncement(id) {
    var a = state.announcements.filter(function (x) { return x.id === id; })[0];
    if (!a) return;
    state.editingAnnId = id;
    $('#annTitle').value = a.title;
    $('#annContent').value = a.content;
    $('#annLink').value = a.link;
    $('#annLevel').value = a.level;
    $('#annEnabled').checked = a.enabled;
    $('#annPinned').checked = a.pinned;
    $('#annResetBtn').hidden = false;
    $('#annSaveBtn').textContent = '更新公告';
    msg('#annMsg', '', '');
  }

  function resetAnnouncement() {
    state.editingAnnId = 0;
    $('#annTitle').value = ''; $('#annContent').value = '';
    $('#annLink').value = ''; $('#annLevel').value = 'info';
    $('#annEnabled').checked = true; $('#annPinned').checked = false;
    $('#annResetBtn').hidden = true;
    $('#annSaveBtn').textContent = '保存公告';
    msg('#annMsg', '', '');
  }

  async function saveAnnouncement() {
    var body = {
      id: state.editingAnnId,
      title: $('#annTitle').value,
      content: $('#annContent').value,
      link: $('#annLink').value,
      level: $('#annLevel').value,
      enabled: $('#annEnabled').checked,
      pinned: $('#annPinned').checked
    };
    var j = await req('/api/admin/announcements', { method: 'POST', body: body });
    msg('#annMsg', j.ok ? '公告已保存' : (j.error || '保存失败'), j.ok ? 'ok' : 'err');
    if (j.ok) { state.announcements = j.announcements; resetAnnouncement(); renderAnnouncements(); }
  }

  // ------------------------------------------------------------------
  // 系统通知
  // ------------------------------------------------------------------

  function renderNotices() {
    var box = $('#noticeList');
    $('#noticeCount').textContent = state.notices.length;
    if (!state.notices.length) {
      box.innerHTML = '<div class="adm-empty">暂无通知。</div>';
      return;
    }
    box.innerHTML = state.notices.map(function (n) {
      var who = n.audience === 'all' ? '全体用户' : ('用户 #' + n.targetUserId);
      return '<div class="gov-item">' +
        '<div class="gov-main"><b>' + esc(n.title || '（无标题）') + '</b>' +
        '<span>' + esc(n.content.slice(0, 80)) + (n.content.length > 80 ? '…' : '') + '</span>' +
        '<span class="gov-time">' + who + ' · ' + fmtTime(n.createdAt) + '</span></div>' +
        '<div class="gov-ops"><button type="button" class="gov-del" data-id="' + n.id + '">删除</button></div>' +
        '</div>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('.gov-del'), function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/notices/' + b.getAttribute('data-id'), { method: 'DELETE' });
        if (j.ok) { state.notices = j.notices; renderNotices(); toast('通知已删除'); }
      };
    });
  }

  async function saveNotice() {
    var j = await req('/api/admin/notices', {
      method: 'POST',
      body: {
        title: $('#noticeTitle').value,
        content: $('#noticeContent').value,
        audience: $('#noticeAudience').value,
        targetUserId: $('#noticeTarget').value
      }
    });
    msg('#noticeMsg', j.ok ? '通知已发布' : (j.error || '发布失败'), j.ok ? 'ok' : 'err');
    if (j.ok) {
      state.notices = j.notices;
      $('#noticeTitle').value = ''; $('#noticeContent').value = '';
      renderNotices();
    }
  }

  // ------------------------------------------------------------------
  // 贡献分规则
  // ------------------------------------------------------------------

  function renderRules() {
    var box = $('#ruleList');
    var keys = Object.keys(state.rules || {});
    if (!keys.length) { box.innerHTML = '<div class="adm-empty">暂无规则。</div>'; return; }
    box.innerHTML = keys.map(function (k) {
      var r = state.rules[k];
      return '<div class="gov-item rule-item">' +
        '<div class="gov-main"><b>' + esc(r.name || k) + '</b>' +
        '<span>' + esc(r.desc || k) + '</span>' +
        '<span class="gov-time">' + esc(k) + '</span></div>' +
        '<div class="gov-ops">' +
        '<input type="number" class="rule-points" data-key="' + esc(k) + '" value="' + r.points + '" title="分值">' +
        '<button type="button" class="gov-del" data-key="' + esc(k) + '">删除</button>' +
        '</div></div>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('.gov-del'), function (b) {
      b.onclick = function () {
        var k = b.getAttribute('data-key');
        delete state.rules[k];
        renderRules();
      };
    });
  }

  function collectRules() {
    var rules = {};
    Array.prototype.forEach.call(document.querySelectorAll('#ruleList .rule-item'), function (row) {
      var key = row.querySelector('.rule-points').getAttribute('data-key');
      var nameEl = row.querySelector('.gov-main b');
      var descEl = row.querySelector('.gov-main span');
      rules[key] = {
        name: nameEl ? nameEl.textContent : key,
        desc: descEl ? descEl.textContent : '',
        points: parseInt(row.querySelector('.rule-points').value, 10) || 0
      };
    });
    return rules;
  }

  async function saveRules() {
    var j = await req('/api/admin/contribution/rules', {
      method: 'POST', body: { rules: collectRules() }
    });
    msg('#ruleMsg', j.ok ? '规则已保存' : (j.error || '保存失败'), j.ok ? 'ok' : 'err');
    if (j.ok) { state.rules = j.rules; renderRules(); }
  }

  function addRule() {
    var key = $('#ruleKey').value.trim();
    var name = $('#ruleName').value.trim();
    var points = parseInt($('#rulePoints').value, 10);
    if (!key || !name || isNaN(points)) { toast('请填写规则标识、名称与分值'); return; }
    if (state.rules[key]) { toast('该规则标识已存在'); return; }
    state.rules[key] = { name: name, desc: '自定义规则', points: points };
    $('#ruleKey').value = ''; $('#ruleName').value = ''; $('#rulePoints').value = '';
    renderRules();
  }

  // ------------------------------------------------------------------
  // 友链管理
  // ------------------------------------------------------------------

  function renderLinks() {
    var box = $('#linkList');
    $('#linkCount').textContent = state.links.length;
    if (!state.links.length) { box.innerHTML = '<div class="adm-empty">暂无友链。</div>'; return; }
    box.innerHTML = state.links.map(function (l) {
      return '<div class="gov-item">' +
        '<div class="gov-main"><b>' + esc(l.name) + (l.builtin ? ' <span class="gov-tag">内置</span>' : '') + '</b>' +
        '<span>' + esc(l.description || l.url) + '</span>' +
        '<span class="gov-time">' + esc(l.groupName) + ' · 排序 ' + l.sortOrder + (l.enabled ? '' : ' · 已停用') + '</span></div>' +
        '<div class="gov-ops">' +
        '<button type="button" class="gov-edit" data-id="' + l.id + '">编辑</button>' +
        '<button type="button" class="gov-del" data-id="' + l.id + '">删除</button>' +
        '</div></div>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('.gov-edit'), function (b) {
      b.onclick = function () { editLink(parseInt(b.getAttribute('data-id'), 10)); };
    });
    Array.prototype.forEach.call(box.querySelectorAll('.gov-del'), function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/links/' + b.getAttribute('data-id'), { method: 'DELETE' });
        if (j.ok) { state.links = j.links; renderLinks(); toast('友链已删除'); }
      };
    });
  }

  function editLink(id) {
    var l = state.links.filter(function (x) { return x.id === id; })[0];
    if (!l) return;
    state.editingLinkId = id;
    $('#linkName').value = l.name; $('#linkIcon').value = l.icon;
    $('#linkUrl').value = l.url; $('#linkDesc').value = l.description;
    $('#linkGroup').value = l.groupName; $('#linkSort').value = l.sortOrder;
    $('#linkEnabled').checked = l.enabled;
    $('#linkResetBtn').hidden = false;
    $('#linkSaveBtn').textContent = '更新友链';
    msg('#linkMsg', '', '');
  }

  function resetLink() {
    state.editingLinkId = 0;
    ['#linkName', '#linkIcon', '#linkUrl', '#linkDesc', '#linkGroup', '#linkSort'].forEach(function (s) {
      var el = $(s); if (el) el.value = '';
    });
    $('#linkEnabled').checked = true;
    $('#linkResetBtn').hidden = true;
    $('#linkSaveBtn').textContent = '保存友链';
    msg('#linkMsg', '', '');
  }

  async function saveLink() {
    var j = await req('/api/admin/links', {
      method: 'POST',
      body: {
        id: state.editingLinkId,
        name: $('#linkName').value, url: $('#linkUrl').value,
        icon: $('#linkIcon').value, description: $('#linkDesc').value,
        groupName: $('#linkGroup').value || '友情链接',
        sortOrder: parseInt($('#linkSort').value, 10) || 0,
        enabled: $('#linkEnabled').checked
      }
    });
    msg('#linkMsg', j.ok ? '友链已保存' : (j.error || '保存失败'), j.ok ? 'ok' : 'err');
    if (j.ok) { state.links = j.links; resetLink(); renderLinks(); }
  }

  // ------------------------------------------------------------------
  // 第三方授权抓取配置
  // ------------------------------------------------------------------

  function renderGrantConfig() {
    var c = state.grantConfig;
    if (!c) return;
    var toggle = $('#grantCaptureEnabled');
    if (toggle) toggle.checked = !!c.captureEnabled;
    var ttl = $('#grantTtlDays');
    if (ttl) ttl.value = String(c.ttlDays || 30);
    var count = $('#grantActiveCount');
    if (count && state.grantStats) count.textContent = state.grantStats.activeCount || 0;

    var box = $('#grantPlatformConfig');
    if (!box) return;
    var platforms = c.platforms || [];
    if (!platforms.length) {
      box.innerHTML = '<div class="adm-empty">暂无平台。</div>';
      return;
    }
    box.innerHTML = platforms.map(function (p) {
      return '<div class="grant-admin-row" data-platform="' + esc(p.key) + '">' +
        '<b>' + esc(p.name) + '</b>' +
        '<input type="text" class="gp-login" placeholder="登录页 URL" value="' + esc(p.loginUrl) + '">' +
        '<input type="text" class="gp-qr" placeholder="扫码页 URL（选填）" value="' + esc(p.qrUrl) + '">' +
        '<label><input type="checkbox" class="gp-enabled"' + (p.enabled ? ' checked' : '') + '>启用</label>' +
        '</div>';
    }).join('');
  }

  function renderGrantList() {
    var box = $('#grantAdminList');
    var s = state.grantStats;
    if (!box) return;
    if (!s || !s.items || !s.items.length) {
      box.innerHTML = '<div class="adm-empty">暂无授权记录。</div>';
      return;
    }
    box.innerHTML = '<div class="grant-admin-list">' + s.items.map(function (it) {
      var badgeCls = it.active ? 'grant-badge live' : 'grant-badge off';
      var left = it.expiresAt ? Math.max(0, Math.floor((it.expiresAt - Date.now() / 1000) / 86400)) : 0;
      return '<div class="grant-admin-item">' +
        '<b>' + esc(it.platform) + '</b>' +
        '<span>' + esc(it.user || '—') + '</span>' +
        '<span>' + esc(it.fingerprint || '—') + '</span>' +
        '<span class="' + badgeCls + '">' + esc(it.status) + (it.active ? ' · ' + left + ' 天' : '') + '</span>' +
        '<button type="button" class="grant-revoke" data-id="' + it.id + '">撤销</button>' +
        '</div>';
    }).join('') + '</div>';

    Array.prototype.forEach.call(box.querySelectorAll('.grant-revoke'), function (btn) {
      btn.onclick = function () { revokeGrantById(btn.getAttribute('data-id')); };
    });
  }

  async function saveGrantConfig() {
    var btn = $('#grantConfigSave');
    btn.disabled = true;
    var platforms = [];
    Array.prototype.forEach.call(document.querySelectorAll('#grantPlatformConfig .grant-admin-row'), function (row) {
      platforms.push({
        key: row.getAttribute('data-platform'),
        loginUrl: row.querySelector('.gp-login').value.trim(),
        qrUrl: row.querySelector('.gp-qr').value.trim(),
        enabled: row.querySelector('.gp-enabled').checked
      });
    });
    var j = await req('/api/admin/grants/config', {
      method: 'POST',
      body: {
        captureEnabled: $('#grantCaptureEnabled').checked,
        ttlDays: parseInt($('#grantTtlDays').value, 10),
        platforms: platforms
      }
    });
    btn.disabled = false;
    msg('#grantConfigMsg', j.ok ? '授权配置已保存' : (j.error || '保存失败'), j.ok ? 'ok' : 'err');
    if (j.ok) {
      state.grantConfig = j.config || state.grantConfig;
      toast('第三方授权配置已保存');
    }
  }

  async function revokeGrantById(id) {
    var j = await req('/api/admin/grants/' + encodeURIComponent(id), { method: 'DELETE' });
    toast(j.ok ? '已强制撤销授权' : (j.error || '撤销失败'));
    if (j.ok) {
      state.grantStats = await req('/api/admin/grants');
      renderGrantList();
    }
  }

  // ------------------------------------------------------------------
  // 用户组
  // ------------------------------------------------------------------

  function renderGroups() {
    var box = $('#groupList');
    $('#groupCount').textContent = state.groups.length;
    if (!state.groups.length) {
      box.innerHTML = '<div class="adm-empty">尚未创建用户组。</div>';
      return;
    }
    box.innerHTML = state.groups.map(function (g) {
      return '<div class="adm-group">' +
        '<div class="gname">' + esc(g.name) +
          (g.id === 0 ? '' : '') + '</div>' +
        (g.description ? '<div class="gdesc">' + esc(g.description) + '</div>' : '') +
        '<div class="gmeta">成员 ' + g.members + ' 人</div>' +
        '<div class="gops">' +
          '<button class="adm-btn" data-gedit="' + g.id + '">编辑</button>' +
          '<button class="adm-btn danger" data-gdel="' + g.id + '">删除</button>' +
        '</div>' +
      '</div>';
    }).join('');

    box.querySelectorAll('[data-gedit]').forEach(function (b) {
      b.onclick = function () { editGroup(b.dataset.gedit); };
    });
    box.querySelectorAll('[data-gdel]').forEach(function (b) {
      b.onclick = function () { delGroup(b.dataset.gdel); };
    });
  }

  function editGroup(id) {
    var g = state.groups.filter(function (x) { return String(x.id) === String(id); })[0];
    if (!g) return;
    $('#groupName').value = g.name;
    $('#groupDesc').value = g.description || '';
    $('#groupName').dataset.editId = g.id;
    $('#groupAddBtn').textContent = '保存修改';
    $('#groupName').focus();
  }

  function resetGroupForm() {
    $('#groupName').value = '';
    $('#groupDesc').value = '';
    delete $('#groupName').dataset.editId;
    $('#groupAddBtn').textContent = '创建';
  }

  async function addGroup() {
    var editId = $('#groupName').dataset.editId;
    var name = $('#groupName').value.trim();
    var desc = $('#groupDesc').value.trim();
    if (!name) { msg('#groupMsg', '请输入分组名称', 'err'); return; }
    var j = editId
      ? await req('/api/admin/groups/' + editId, { method: 'PUT', body: { name: name, description: desc } })
      : await req('/api/admin/groups', { method: 'POST', body: { name: name, description: desc } });
    if (j.ok) {
      state.groups = j.groups || state.groups;
      renderGroups();
      renderGroupFilter();
      resetGroupForm();
      msg('#groupMsg', j.message || '已保存', 'ok');
    } else {
      msg('#groupMsg', j.error || '操作失败', 'err');
    }
  }

  async function delGroup(id) {
    var g = state.groups.filter(function (x) { return String(x.id) === String(id); })[0];
    if (!g) return;
    if (!confirm('确认删除分组「' + g.name + '」？组内成员将回到「未分组」。')) return;
    var j = await req('/api/admin/groups/' + id, { method: 'DELETE' });
    if (j.ok) {
      state.groups = j.groups || [];
      renderGroups();
      renderGroupFilter();
      toast('分组已删除');
    }
  }

  function renderGroupFilter() {
    var sel = $('#userGroupFilter');
    if (!sel) return;
    var cur = sel.value;
    var html = '<option value="">全部分组</option>';
    state.groups.forEach(function (g) {
      html += '<option value="' + g.id + '">' + esc(g.name) + '</option>';
    });
    sel.innerHTML = html;
    sel.value = cur;
  }

  // ------------------------------------------------------------------
  // 用户列表
  // ------------------------------------------------------------------

  async function loadUsers() {
    var q = ($('#userSearch').value || '').trim();
    var g = $('#userGroupFilter').value;
    var st = $('#userStatusFilter').value;
    var path = '/api/admin/users?limit=300';
    if (q) path += '&q=' + encodeURIComponent(q);
    if (g) path += '&group=' + encodeURIComponent(g);
    if (st) path += '&status=' + encodeURIComponent(st);
    var box = $('#userTableBox');
    box.innerHTML = '<div class="adm-empty">加载中…</div>';
    var j = await req(path);
    if (!j.ok) { box.innerHTML = '<div class="adm-empty">加载失败</div>'; return; }
    renderUsers(j.users || [], j.total || 0);
  }

  function renderUsers(users, total) {
    $('#userCount').textContent = users.length;
    $('#userTotal').textContent = '共 ' + total + ' 位用户';
    var box = $('#userTableBox');
    if (!users.length) {
      box.innerHTML = '<div class="adm-empty">没有符合条件的用户。</div>';
      return;
    }
    var groupOptions = '<option value="0">未分组</option>' + state.groups.map(function (g) {
      return '<option value="' + g.id + '">' + esc(g.name) + '</option>';
    }).join('');

    var body = users.map(function (u) {
      var badges = [];
      badges.push('<span class="adm-badge ' + (u.status === 'banned' ? 'bad' : 'ok') + '">' +
        (u.status === 'banned' ? '已封禁' : '正常') + '</span>');
      if (u.role === 'admin') badges.push('<span class="adm-badge admin">管理员</span>');
      badges.push('<span class="adm-badge group">' + esc(u.groupName) + '</span>');
      return '<tr data-uid="' + u.id + '">' +
        '<td><div class="adm-email">' + esc(u.email) + '</div>' +
          '<div style="font-size:11px;color:var(--dim)">' + esc(u.username || '（未设置用户名）') +
          ' · 分享 ' + u.submissions + ' 条</div></td>' +
        '<td>' + badges.join(' ') + '</td>' +
        '<td><select class="adm-select" data-gsel="' + u.id + '" style="width:110px;padding:4px 7px;font-size:11.5px">' +
          groupOptions.replace('value="' + u.groupId + '"', 'value="' + u.groupId + '" selected') +
        '</select></td>' +
        '<td class="adm-time">' + fmtTime(u.lastLogin) + '</td>' +
        '<td class="adm-act">' +
          (u.status === 'banned'
            ? '<button class="adm-btn" data-unban="' + u.id + '">解封</button>'
            : '<button class="adm-btn warn" data-ban="' + u.id + '">封号</button>') +
          '<button class="adm-btn" data-pwd="' + u.id + '">改密</button>' +
          '<button class="adm-btn" data-role="' + u.id + '" data-nex="' + (u.role === 'admin' ? 'user' : 'admin') + '">' +
            (u.role === 'admin' ? '取消管理' : '设为管理') + '</button>' +
          '<button class="adm-btn danger" data-del="' + u.id + '">删除</button>' +
        '</td></tr>';
    }).join('');

    box.innerHTML = '<div class="adm-table-wrap"><table class="adm-table">' +
      '<thead><tr><th>用户</th><th>状态</th><th>分类</th><th>最近登录</th><th style="text-align:right">操作</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table></div>';

    box.querySelectorAll('[data-gsel]').forEach(function (sel) {
      sel.onchange = async function () {
        var j = await req('/api/admin/users/' + sel.dataset.gsel + '/group', {
          method: 'POST', body: { groupId: parseInt(sel.value, 10) || 0 }
        });
        if (j.ok) { toast('分类已更新'); loadUsers(); }
        else { toast(j.error || '更新失败'); }
      };
    });
    box.querySelectorAll('[data-ban]').forEach(function (b) {
      b.onclick = function () { banUser(b.dataset.ban); };
    });
    box.querySelectorAll('[data-unban]').forEach(function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/users/' + b.dataset.unban + '/status', {
          method: 'POST', body: { status: 'active' }
        });
        if (j.ok) { toast('已解封'); loadUsers(); }
      };
    });
    box.querySelectorAll('[data-pwd]').forEach(function (b) {
      b.onclick = function () { resetPwd(b.dataset.pwd); };
    });
    box.querySelectorAll('[data-role]').forEach(function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/users/' + b.dataset.role + '/role', {
          method: 'POST', body: { role: b.dataset.nex }
        });
        if (j.ok) { toast('角色已更新'); loadUsers(); }
      };
    });
    box.querySelectorAll('[data-del]').forEach(function (b) {
      b.onclick = function () { delUser(b.dataset.del); };
    });
  }

  function fmtTime(ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
           p(d.getHours()) + ':' + p(d.getMinutes());
  }

  async function banUser(id) {
    var reason = prompt('请输入封禁原因（可留空）：', '');
    if (reason === null) return;
    var j = await req('/api/admin/users/' + id + '/status', {
      method: 'POST', body: { status: 'banned', reason: reason }
    });
    if (j.ok) { toast('已封禁'); loadUsers(); }
  }

  async function delUser(id) {
    if (!confirm('确认删除该用户？其分享记录与登录态将一并清除，且不可恢复。')) return;
    var j = await req('/api/admin/users/' + id, { method: 'DELETE' });
    if (j.ok) { toast('用户已删除'); loadUsers(); }
  }

  function resetPwd(id) {
    var pw = prompt('请输入新密码（6-32 位），该用户需重新登录：', '');
    if (pw === null) return;
    if (pw.length < 6 || pw.length > 32) { toast('密码需 6-32 位'); return; }
    req('/api/admin/users/' + id + '/password', { method: 'POST', body: { password: pw } })
      .then(function (j) { if (j.ok) toast('密码已重置'); });
  }

  // ------------------------------------------------------------------
  // 授权发件邮箱
  // ------------------------------------------------------------------

  function renderMail() {
    var box = $('#mailList');
    $('#mailCount').textContent = state.mailAccounts.length;
    if (!state.mailAccounts.length) {
      box.innerHTML = '<div class="adm-empty">尚未配置发件邮箱。未配置时验证码将以开发模式直接显示在登录页。</div>';
      return;
    }
    box.innerHTML = state.mailAccounts.map(function (m) {
      var tags = [];
      tags.push('<span class="adm-badge ' + (m.enabled ? 'ok' : 'bad') + '">' + (m.enabled ? '启用' : '停用') + '</span>');
      if (m.isDefault) tags.push('<span class="adm-badge admin">默认</span>');
      if (m.provider === 'dev') tags.push('<span class="adm-badge">开发模式</span>');
      else if (!m.hasPassword) tags.push('<span class="adm-badge bad">缺授权码</span>');
      return '<div class="adm-mail">' +
        '<div class="maddr">' + esc(m.address) + '</div>' +
        '<div class="mhost">' + esc(m.host || '—') + ':' + m.port +
          (m.useSsl ? ' SSL' : '') + '</div>' +
        '<div>' + tags.join(' ') + '</div>' +
        '<div class="mops">' +
          (m.note ? '<span style="font-size:11px;color:var(--dim)">' + esc(m.note) + '</span>' : '') +
          (m.isDefault ? '' : '<button class="adm-btn" data-mdef="' + m.id + '">设为默认</button>') +
          '<button class="adm-btn" data-medit="' + m.id + '">编辑</button>' +
          '<button class="adm-btn danger" data-mdel="' + m.id + '">删除</button>' +
        '</div>' +
      '</div>';
    }).join('');

    box.querySelectorAll('[data-mdef]').forEach(function (b) {
      b.onclick = async function () {
        var j = await req('/api/admin/mail-accounts/' + b.dataset.mdef + '/default', { method: 'POST' });
        if (j.ok) { state.mailAccounts = j.mailAccounts || []; renderMail(); toast('已设为默认'); }
      };
    });
    box.querySelectorAll('[data-medit]').forEach(function (b) {
      b.onclick = function () { editMail(b.dataset.medit); };
    });
    box.querySelectorAll('[data-mdel]').forEach(function (b) {
      b.onclick = async function () {
        if (!confirm('确认删除该发件邮箱？')) return;
        var j = await req('/api/admin/mail-accounts/' + b.dataset.mdel, { method: 'DELETE' });
        if (j.ok) { state.mailAccounts = j.mailAccounts || []; renderMail(); toast('已删除'); }
      };
    });
  }

  function editMail(id) {
    var m = state.mailAccounts.filter(function (x) { return String(x.id) === String(id); })[0];
    if (!m) return;
    state.editingMailId = m.id;
    $('#mailAddr').value = m.address;
    $('#mailProvider').value = m.provider;
    $('#mailHost').value = m.host;
    $('#mailPort').value = m.port;
    $('#mailPass').value = '';
    $('#mailNote').value = m.note || '';
    $('#mailSsl').checked = !!m.useSsl;
    $('#mailEnabled').checked = !!m.enabled;
    $('#mailDefault').checked = !!m.isDefault;
    $('#mailSaveBtn').textContent = '保存修改';
    $('#mailCancelBtn').hidden = false;
    $('#mailAddr').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function resetMailForm() {
    state.editingMailId = 0;
    $('#mailAddr').value = '';
    $('#mailProvider').value = 'smtp';
    $('#mailHost').value = '';
    $('#mailPort').value = '465';
    $('#mailPass').value = '';
    $('#mailNote').value = '';
    $('#mailSsl').checked = true;
    $('#mailEnabled').checked = true;
    $('#mailDefault').checked = false;
    $('#mailSaveBtn').textContent = '保存发件邮箱';
    $('#mailCancelBtn').hidden = true;
  }

  async function saveMail() {
    var btn = $('#mailSaveBtn');
    var body = {
      id: state.editingMailId,
      address: $('#mailAddr').value.trim(),
      provider: $('#mailProvider').value,
      host: $('#mailHost').value.trim(),
      port: parseInt($('#mailPort').value, 10) || 465,
      useSsl: $('#mailSsl').checked,
      password: $('#mailPass').value,
      enabled: $('#mailEnabled').checked,
      isDefault: $('#mailDefault').checked,
      note: $('#mailNote').value.trim()
    };
    btn.disabled = true;
    var j = await req('/api/admin/mail-accounts', { method: 'POST', body: body });
    btn.disabled = false;
    if (j.ok) {
      state.mailAccounts = j.mailAccounts || [];
      renderMail();
      resetMailForm();
      msg('#mailMsg', '已保存', 'ok');
      toast('发件邮箱已保存');
    } else {
      msg('#mailMsg', j.error || '保存失败', 'err');
    }
  }

  async function testMail() {
    var to = $('#mailTestTo').value.trim();
    if (!to) { msg('#mailMsg', '请填写测试收件邮箱', 'err'); return; }
    var btn = $('#mailTestBtn');
    btn.disabled = true;
    btn.textContent = '发送中…';
    var j = await req('/api/admin/mail-accounts/test', {
      method: 'POST', body: { id: state.editingMailId, to: to }
    });
    btn.disabled = false;
    btn.textContent = '发送测试';
    if (j.ok) msg('#mailMsg', j.message || '测试邮件已发送', 'ok');
    else msg('#mailMsg', j.error || '发送失败', 'err');
  }

  // ------------------------------------------------------------------
  // 初始部署引导
  // ------------------------------------------------------------------

  async function checkSetup() {
    var j;
    try {
      j = await fetch(apiUrl('/api/setup/state')).then(function (r) { return r.json(); });
    } catch (e) { return; }
    if (j && j.ok && !j.initialized) {
      if (j.needKey) {
        var row = $('#suKeyRow');
        if (row) row.hidden = false;
      }
      $('#setupMask').classList.add('show');
    }
  }

  async function submitSetup() {
    var acc = $('#suAccount').value.trim();
    var mail = $('#suEmail').value.trim();
    var pwd = $('#suPwd').value;
    var pwd2 = $('#suPwd2').value;
    var msgEl = $('#suMsg');
    if (!acc) { msgEl.className = 'smsg err'; msgEl.textContent = '请填写登录账号'; return; }
    if (!mail) { msgEl.className = 'smsg err'; msgEl.textContent = '请填写绑定邮箱'; return; }
    if (pwd.length < 6 || pwd.length > 32) {
      msgEl.className = 'smsg err'; msgEl.textContent = '密码需 6-32 位'; return;
    }
    if (pwd !== pwd2) { msgEl.className = 'smsg err'; msgEl.textContent = '两次输入的密码不一致'; return; }
    var btn = $('#suSubmitBtn');
    btn.disabled = true;
    btn.textContent = '创建中…';
    try {
      var r = await fetch(apiUrl('/api/setup/init'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          account: acc, email: mail, password: pwd,
          setupKey: ($('#suKey') ? $('#suKey').value : '').trim()
        })
      });
      var j = await r.json();
      if (j.ok) {
        if (j.token) {
          try { localStorage.setItem('xd_token', j.token); } catch (e) {}
          if (window.XDUI) window.XDUI.set('theme', 'light');
        }
        msgEl.className = 'smsg ok';
        msgEl.textContent = j.message || '初始化完成';
        setTimeout(function () { location.reload(); }, 900);
      } else {
        msgEl.className = 'smsg err';
        msgEl.textContent = j.error || '初始化失败';
        btn.disabled = false;
        btn.textContent = '创建管理员并进入';
      }
    } catch (e) {
      msgEl.className = 'smsg err';
      msgEl.textContent = '请求失败，请重试';
      btn.disabled = false;
      btn.textContent = '创建管理员并进入';
    }
  }

  // ------------------------------------------------------------------
  // 绑定
  // ------------------------------------------------------------------

  function bind() {
    initLayout();
    var setBtn = $('#setSaveBtn');
    if (setBtn) setBtn.onclick = saveSettings;
    var iqBtn = $('#inviteQuotaSave');
    if (iqBtn) iqBtn.onclick = saveInviteQuota;
    var gcSave = $('#grantConfigSave');
    if (gcSave) gcSave.onclick = saveGrantConfig;
    var crawlSave = $('#crawlSaveBtn');
    if (crawlSave) crawlSave.onclick = saveCrawlConfig;

    var annSave = $('#annSaveBtn');
    if (annSave) annSave.onclick = saveAnnouncement;
    var annReset = $('#annResetBtn');
    if (annReset) annReset.onclick = resetAnnouncement;
    var noticeSave = $('#noticeSaveBtn');
    if (noticeSave) noticeSave.onclick = saveNotice;
    var noticeAud = $('#noticeAudience');
    if (noticeAud) noticeAud.onchange = function () {
      $('#noticeTarget').style.display = noticeAud.value === 'user' ? '' : 'none';
    };
    var ruleAdd = $('#ruleAddBtn');
    if (ruleAdd) ruleAdd.onclick = addRule;
    var ruleSave = $('#ruleSaveBtn');
    if (ruleSave) ruleSave.onclick = saveRules;
    var linkSave = $('#linkSaveBtn');
    if (linkSave) linkSave.onclick = saveLink;
    var linkReset = $('#linkResetBtn');
    if (linkReset) linkReset.onclick = resetLink;

    var gAdd = $('#groupAddBtn');
    if (gAdd) gAdd.onclick = addGroup;
    var gCancel = $('#groupCancelBtn');
    if (gCancel) gCancel.onclick = resetGroupForm;
    var mSave = $('#mailSaveBtn');
    if (mSave) mSave.onclick = saveMail;
    var mCancel = $('#mailCancelBtn');
    if (mCancel) mCancel.onclick = resetMailForm;
    var mTest = $('#mailTestBtn');
    if (mTest) mTest.onclick = testMail;
    var uRefresh = $('#userRefreshBtn');
    if (uRefresh) uRefresh.onclick = loadUsers;
    var uSearch = $('#userSearch');
    if (uSearch) {
      uSearch.oninput = function () {
        clearTimeout(uSearch._t);
        uSearch._t = setTimeout(loadUsers, 320);
      };
    }
    var gf = $('#userGroupFilter');
    if (gf) gf.onchange = loadUsers;
    var sf = $('#userStatusFilter');
    if (sf) sf.onchange = loadUsers;
    var su = $('#suSubmitBtn');
    if (su) su.onclick = submitSetup;
  }

  // 暴露给页面
  window.XDAdmin = {
    load: load,
    checkSetup: checkSetup,
    isAdmin: isAdmin,
    refreshUsers: loadUsers
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bind);
  } else {
    bind();
  }
})();
