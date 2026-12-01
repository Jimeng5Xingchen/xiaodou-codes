/* ==========================================================================
   社区治理展示模块：公告 / 友链 / 通知 / 贡献分
   挂载为 window.XDCommunity，由页面加载后初始化。
   ========================================================================== */
(function () {
  'use strict';

  var $ = function (s) { return document.querySelector(s); };
  var state = { announcements: [], links: [], notices: [], unread: 0, contribution: null, leaderboard: [] };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function apiBase() {
    try { if (typeof API_BASE !== 'undefined' && API_BASE) return String(API_BASE).replace(/\/+$/, ''); } catch (e) { }
    try { var c = window.__XD_CONFIG__ || {}; if (c.api) return String(c.api).replace(/\/+$/, ''); } catch (e) { }
    return '';
  }

  function apiUrl(path) {
    var base = apiBase(), sc = '';
    try { if (typeof API_SHARECODE !== 'undefined' && API_SHARECODE) sc = API_SHARECODE; } catch (e) { }
    try { if (!sc) sc = new URLSearchParams(location.search).get('sharecode') || ''; } catch (e) { }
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
    if (token()) opts.headers['X-User-Token'] = token();
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    var r = await fetch(apiUrl(path), opts);
    try { return await r.json(); } catch (e) { return { ok: false }; }
  }

  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts * 1000);
    return String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0') +
      ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }

  /* ---------------- 公告 ---------------- */

  async function loadAnnouncements() {
    var j = await req('/api/announcements');
    if (!j.ok) return;
    state.announcements = j.announcements || [];
    renderAnnouncements();
  }

  function renderAnnouncements() {
    var bar = $('#annBar');
    if (!bar) return;
    if (!state.announcements.length) { bar.hidden = true; return; }
    bar.hidden = false;
    bar.innerHTML = state.announcements.map(function (a) {
      var link = a.link ? ' <a class="ann-link" href="' + esc(a.link) + '" target="_blank" rel="noopener">查看详情 →</a>' : '';
      return '<div class="ann-item ann-' + esc(a.level) + '">' +
        '<b>' + esc(a.title || '公告') + '</b><span>' + esc(a.content) + '</span>' + link + '</div>';
    }).join('');
  }

  /* ---------------- 友链 ---------------- */

  async function loadLinks() {
    var j = await req('/api/links');
    if (!j.ok) return;
    state.links = j.groups || [];
    renderLinks();
  }

  function renderLinks() {
    var box = $('#linkGroups');
    if (!box) return;
    if (!state.links.length) { box.innerHTML = '<div class="ctip">暂无友链。</div>'; return; }
    box.innerHTML = state.links.map(function (g) {
      var items = g.links.map(function (l) {
        var icon = l.icon ? '<span class="lk-icon">' + esc(l.icon) + '</span>' : '';
        return '<a class="lk-card" href="' + esc(l.url) + '" target="_blank" rel="noopener">' +
          icon + '<span class="lk-main"><b>' + esc(l.name) + '</b>' +
          (l.description ? '<small>' + esc(l.description) + '</small>' : '') + '</span>' +
          '<span class="lk-go">↗</span></a>';
      }).join('');
      return '<div class="lk-group"><h3>' + esc(g.name) + '</h3><div class="lk-grid">' + items + '</div></div>';
    }).join('');
  }

  /* ---------------- 通知 ---------------- */

  async function loadNotices() {
    if (!token()) return;
    var j = await req('/api/notices');
    if (!j.ok) return;
    state.notices = j.notices || [];
    state.unread = j.unread || 0;
    renderNotices();
  }

  function renderNotices() {
    var badge = $('#noticeBadge');
    if (badge) {
      badge.hidden = state.unread <= 0;
      badge.textContent = state.unread > 99 ? '99+' : String(state.unread);
    }
  }

  function openInfo(title, html, noticeId) {
    $('#infoTitle').textContent = title;
    $('#infoBody').innerHTML = html;
    $('#infoMask').classList.add('show');
    if (noticeId) {
      req('/api/notices/read', { method: 'POST', body: { noticeId: noticeId } }).then(function (j) {
        if (j.ok) { state.unread = j.unread; renderNotices(); }
      });
    }
  }

  function openNotices() {
    if (!token()) { toast('请先登录'); return; }
    loadNotices().then(function () {
      var html = '';
      if (!state.notices.length) {
        html = '<div class="detail-empty">暂无系统通知</div>';
      } else {
        html = state.notices.map(function (n) {
          return '<div class="notice-card' + (n.read ? '' : ' unread') + '">' +
            '<div class="notice-h"><b>' + esc(n.title || '通知') + '</b>' +
            '<span>' + fmtTime(n.createdAt) + (n.read ? '' : ' · 未读') + '</span></div>' +
            '<div class="notice-c">' + esc(n.content) + '</div></div>';
        }).join('');
        html += '<button type="button" class="mini" id="readAllNotices" style="margin-top:10px">全部标记已读</button>';
      }
      openInfo('系统通知', html);
      var btn = $('#readAllNotices');
      if (btn) btn.onclick = async function () {
        var j = await req('/api/notices/read', { method: 'POST', body: {} });
        if (j.ok) { state.unread = j.unread; renderNotices(); openNotices(); }
      };
    });
  }

  /* ---------------- 贡献分 ---------------- */

  async function loadContribution() {
    if (!token()) return;
    var j = await req('/api/contribution');
    if (!j.ok) return;
    state.contribution = j;
    renderContribution();
  }

  function renderContribution() {
    var c = state.contribution;
    if (!c || !$('#contribTotal')) return;
    $('#contribTotal').textContent = c.total || 0;
    $('#contribRank').textContent = c.rank ? ('排名 ' + c.rank) : '排名 —';
  }

  function openContribution() {
    if (!token()) { toast('请先登录'); return; }
    loadContribution().then(function () {
      var c = state.contribution;
      if (!c) return;
      var rulesHtml = Object.keys(c.rules || {}).map(function (k) {
        var r = c.rules[k];
        return '<div class="rule-line"><span>' + esc(r.name) + '</span><b class="' + (r.points >= 0 ? 'plus' : 'minus') + '">' +
          (r.points >= 0 ? '+' : '') + r.points + '</b></div>';
      }).join('');
      var logHtml = (c.logs || []).length
        ? c.logs.map(function (l) {
            return '<div class="log-line"><span>' + esc(l.note || l.action) + '</span>' +
              '<b class="' + (l.points >= 0 ? 'plus' : 'minus') + '">' +
              (l.points >= 0 ? '+' : '') + l.points + '</b><small>' + fmtTime(l.createdAt) + '</small></div>';
          }).join('')
        : '<div class="detail-empty">暂无获得记录</div>';
      var html = '<div class="contrib-modal">' +
        '<div class="contrib-summary">当前 <b>' + c.total + '</b> 分 · 排名 <b>' + c.rank + '</b></div>' +
        '<h4>分值规则</h4><div class="rule-list">' + rulesHtml + '</div>' +
        '<h4>获得明细</h4><div class="log-list">' + logHtml + '</div></div>';
      openInfo('贡献分明细', html);
    });
  }

  /* ---------------- 贡献排行榜 ---------------- */

  async function loadLeaderboard() {
    var j = await req('/api/leaderboard?limit=20');
    if (!j.ok) return;
    state.leaderboard = j.items || [];
    renderLeaderboard();
  }

  function renderLeaderboard() {
    var box = $('#leaderBoard');
    if (!box) return;
    var items = state.leaderboard;
    if (!items.length) { box.innerHTML = '<div class="ctip">榜单还在酝酿中，成为第一个贡献者吧！</div>'; return; }
    var medals = ['🥇', '🥈', '🥉'];
    box.innerHTML = '<div class="lb-list">' + items.map(function (it, i) {
      var medal = i < 3 ? '<span class="lb-medal">' + medals[i] + '</span>' : '<span class="lb-rank">' + it.rank + '</span>';
      var name = it.name || '用户';
      var invited = it.invited ? '<span class="lb-invited">邀请 ' + it.invited + '</span>' : '';
      return '<div class="lb-row' + (i < 3 ? ' top' : '') + '">' +
        medal + '<span class="lb-name" title="' + esc(it.emailMasked || '') + '">' + esc(name) + '</span>' +
        invited + '<b class="lb-score">' + it.contribution + '<small>分</small></b></div>';
    }).join('') + '</div>';
  }

  /* ---------------- 初始化 ---------------- */

  function init() {
    loadAnnouncements();
    loadLinks();
    loadLeaderboard();
    var bell = $('#noticeBell');
    if (bell) bell.onclick = openNotices;
    var cb = $('#contribDetailBtn');
    if (cb) cb.onclick = openContribution;
    var close = $('#infoClose');
    if (close) close.onclick = function () { $('#infoMask').classList.remove('show'); };
    var mask = $('#infoMask');
    if (mask) mask.onclick = function (e) { if (e.target === mask) mask.classList.remove('show'); };
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        var m = $('#infoMask');
        if (m && m.classList.contains('show')) m.classList.remove('show');
      }
    });
    // 登录态变化后加载个人数据
    window.addEventListener('xd-auth-change', function () {
      loadNotices(); loadContribution();
    });
  }

  window.XDCommunity = {
    init: init,
    reload: function () { loadAnnouncements(); loadLinks(); loadLeaderboard(); loadNotices(); loadContribution(); },
    refreshLeaderboard: loadLeaderboard,
    refreshNotices: loadNotices,
    refreshContribution: loadContribution
  };
})();
