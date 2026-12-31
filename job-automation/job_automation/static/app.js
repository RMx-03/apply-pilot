// Monochrome Carbon-Black Sidebar + Bento Dashboard Controller
// Follows modern-web-guidance: navbar (aria-current), tabs (aria-selected + keyboard), dialog (closedby fallback)

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

const VIEW_TITLES = {
  dashboard: 'Dashboard',
  applications: 'Applications',
  outreach: 'Direct Outreach',
  opportunities: 'Opportunities',
  clarifications: 'Clarifications',
  boards: 'Job Boards',
};

const state = {
  view: 'dashboard',
  pmTab: 'status',
  activeChartIdx: 0,
  apps: [],
  outreach: [],
  outreachMeta: { counts: {}, daily_sent_24h: 0, daily_cap: 20, batch_state: { running: false }, recent_runs: [] },
  outreachFilter: 'all',
  outreachSearch: '',
  jobs: [],
  clarifications: [],
  boards: [],
  stats: {},
  appFilter: 'all',
  appSearch: '',
  jobSearch: '',
};

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function safeUrl(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  try {
    const u = new URL(s);
    if (u.protocol === 'http:' || u.protocol === 'https:') return u.href;
  } catch (_e) {
    return '';
  }
  return '';
}

function fmtTime(iso) {
  if (!iso) return 'not checked';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(d);
}

let toastTimer = null;
function showBanner(msg) {
  const el = $('#status-banner');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 6500);
}

// Progressive light-dismiss fallback for <dialog closedby="any">
if (!('closedBy' in HTMLDialogElement.prototype)) {
  const outside = (e, dialog) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for (const dialog of $$('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener('pointerdown', (e) => { pressedOutside = outside(e, dialog); });
    dialog.addEventListener('pointerup', (e) => { if (pressedOutside && outside(e, dialog)) dialog.close(); });
  }
}

for (const dialog of $$('dialog')) {
  dialog.addEventListener('close', () => { dialog.returnValue = ''; });
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

// --- Sidebar Navigation ---
function switchView(viewName) {
  if (!VIEW_TITLES[viewName]) return;
  state.view = viewName;
  $('#view-title').textContent = VIEW_TITLES[viewName];

  for (const item of $$('[data-nav]')) {
    if (item.classList.contains('nav-item')) {
      if (item.dataset.nav === viewName) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    }
  }
  for (const sec of $$('.view-section')) {
    sec.hidden = sec.dataset.view !== viewName;
  }
  $('#app-frame').classList.remove('mobile-open');
}

for (const el of $$('[data-nav]')) {
  el.addEventListener('click', (e) => {
    e.preventDefault();
    switchView(el.dataset.nav);
  });
}

$('#btn-toggle-sidebar').addEventListener('click', () => {
  $('#app-frame').classList.toggle('sidebar-collapsed');
});

$('#btn-mobile-menu').addEventListener('click', () => {
  $('#app-frame').classList.toggle('mobile-open');
});

// Cmd+K / Ctrl+K global search shortcut
document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    $('#app-frame').classList.remove('sidebar-collapsed');
    $('#global-search').focus();
  }
});

$('#global-search').addEventListener('input', (e) => {
  const val = e.target.value;
  state.appSearch = val;
  state.jobSearch = val;
  $('#app-search').value = val;
  $('#job-search').value = val;
  if (val.trim() && state.view === 'dashboard') {
    switchView('applications');
  }
  renderTrackedApplications();
  renderJobs();
});

// --- Status & Email Pills ---
function statusPill(status) {
  const map = {
    submitted: ['ok', '✓ Submitted'],
    interviewing: ['bright', '◆ Interviewing'],
    offer: ['ok', '★ Offer'],
    prefilled: ['warn', '● Prefilled'],
    packet_ready: ['bright', '● Packet Ready'],
    shortlisted: ['bright', '● Shortlisted'],
    blocked: ['bad', '▲ Human Check'],
    skipped: ['', '— Skipped'],
    rejected: ['bad', '✕ Rejected'],
    scored: ['', '○ Scored'],
  };
  const [cls, label] = map[status] || ['', status || 'unknown'];
  return `<span class="pill ${cls}">${esc(label)}</span>`;
}

const ACTIONABLE_EMAIL_STAGES = new Set(['offer', 'interview_invite', 'action_required', 'email_found_review']);

function isActionableReply(app) {
  return ACTIONABLE_EMAIL_STAGES.has(app.email_stage || '');
}

function isRejected(app) {
  return (app.email_stage || '') === 'rejected' || (app.submission_status || '') === 'rejected';
}

function emailStageOrder(app) {
  const rank = {
    offer: 0,
    interview_invite: 1,
    action_required: 2,
    email_found_review: 3,
    acknowledged: 4,
    awaiting_ack: 5,
    rejected: 6,
  };
  return rank[app.email_stage] ?? (app.email_ack_received ? 4 : 5);
}

function emailPill(app) {
  const st = app.email_stage || '';
  if (st === 'offer') return `<span class="pill ok">★ Offer</span>`;
  if (st === 'interview_invite') return `<span class="pill bright">◆ Interview Invite</span>`;
  if (st === 'action_required') return `<span class="pill warn">▲ Action Needed</span>`;
  if (st === 'email_found_review') return `<span class="pill warn">● Company Reply</span>`;
  if (st === 'rejected') return `<span class="pill bad">✕ Rejected</span>`;
  if (app.email_ack_received) return `<span class="pill ok">✓ Ack</span>`;
  if (app.submission_status === 'submitted') return `<span class="pill warn">○ Awaiting Ack</span>`;
  return '';
}

function appPriority(a) {
  if (a.submission_status === 'submitted') return 0;
  if (a.email_stage === 'action_required') return 1;
  if (a.submission_status === 'blocked') return 2;
  if (a.submission_status === 'prefilled') return 3;
  return 4;
}

// --- Load All Live Data ---
async function loadAll() {
  const eligibleOnly = $('#filter-eligible').checked;
  const status = $('#filter-status').value;
  const qs = new URLSearchParams();
  if (eligibleOnly) qs.set('eligible_only', 'true');
  if (status) qs.set('status', status);

  const [health, jobsData, clarData, boardsData, appsData] = await Promise.all([
    api('/api/health'),
    api(`/api/jobs?${qs.toString()}`),
    api('/api/clarifications?status=pending'),
    api('/api/boards'),
    api('/api/applications'),
  ]);

  const gateOk = health.qualification_gate?.live_submission_allowed;
  $('#stat-gate').textContent = gateOk ? 'Gate Approved' : 'Gate Locked';
  $('#gate-dot').className = `dot-inline ${gateOk ? 'ok' : 'bad'}`;
  if (health.candidate) {
    const pName = $('#profile-name');
    const pAvatar = $('#profile-avatar');
    const pSub = $('#profile-sub');
    if (pName && health.candidate.full_name) pName.textContent = health.candidate.full_name;
    if (pAvatar && health.candidate.initials) pAvatar.textContent = health.candidate.initials;
    if (pSub) pSub.textContent = health.candidate.handle ? `${health.candidate.handle} · KB Active` : 'KB Active';
  }

  state.apps = (appsData.applications || [])
    .filter((a) => a.submission_status === 'submitted')
    .slice()
    .sort((a, b) => emailStageOrder(a) - emailStageOrder(b));
  state.jobs = jobsData.jobs || [];
  state.clarifications = clarData.questions || [];
  state.boards = boardsData.boards || [];
  state.stats = jobsData.stats || {};
  state.emailAutoSync = appsData.email_auto_sync || health.email_auto_sync || null;

  // Update auto-sync indicator pill
  const syncPill = $('#auto-sync-pill');
  if (syncPill && state.emailAutoSync) {
    const mins = state.emailAutoSync.interval_minutes || 30;
    const repliesCnt = state.apps.filter(isActionableReply).length;
    if (state.emailAutoSync.running) {
      syncPill.className = 'pill bright';
      syncPill.textContent = '↻ Syncing Gmail…';
    } else if (repliesCnt > 0) {
      syncPill.className = 'pill warn';
      syncPill.textContent = `▲ ${repliesCnt} ${repliesCnt === 1 ? 'Reply' : 'Replies'} · ${mins}m sync`;
    } else if (state.emailAutoSync.enabled) {
      syncPill.className = 'pill ok';
      const lastTxt = state.emailAutoSync.last_sync_at ? ` · ${fmtTime(state.emailAutoSync.last_sync_at)}` : '';
      syncPill.textContent = `● Auto-sync ${mins}m${lastTxt}`;
    } else {
      syncPill.className = 'pill';
      syncPill.textContent = '○ Manual sync';
    }
  }

  // Application filter tab counts (every tab shows its live count)
  const setTxt = (sel, val) => { const el = $(sel); if (el) el.textContent = String(val); };
  const allCnt = state.apps.length;
  const repliesCnt = state.apps.filter(isActionableReply).length;
  const rejectedCnt = state.apps.filter(isRejected).length;
  const ackedCnt = state.apps.filter((a) => a.email_ack_received && !isRejected(a)).length;
  const awaitingCnt = state.apps.filter((a) => !a.email_ack_received && !isRejected(a)).length;
  setTxt('#filter-count-all', allCnt);
  setTxt('#filter-count-replies', repliesCnt);
  setTxt('#filter-count-acknowledged', ackedCnt);
  setTxt('#filter-count-rejected', rejectedCnt);
  setTxt('#filter-count-awaiting', awaitingCnt);

  // Sidebar badges
  setTxt('#nav-count-apps', allCnt);
  setTxt('#nav-count-jobs', state.jobs.length);
  setTxt('#nav-count-clars', state.clarifications.length);
  setTxt('#nav-count-boards', state.boards.length);

  renderDashboardOverview();
  renderTrackedApplications();
  renderJobs();
  renderClarifications();
  renderBoards();
  await loadOutreach();
}

// --- Render Bento Dashboard (Matches Reference Aesthetic) ---
function renderDashboardOverview() {
  const st = state.stats;
  const bySt = st.by_status || {};
  const submitted = state.apps.filter((a) => a.submission_status === 'submitted');
  const acked = submitted.filter((a) => a.email_ack_received);
  const blocked = state.apps.filter((a) => a.submission_status === 'blocked');
  const prefilled = state.apps.filter((a) => a.submission_status === 'prefilled');
  const ackRate = submitted.length ? Math.round((acked.length / submitted.length) * 100) : 0;

  $('#stat-eligible').textContent = String(st.eligible_jobs || 0);
  const activeOrgCount = new Set(state.jobs.map((j) => (j.company || '').toLowerCase())).size;
  $('#kpi-shortlisted-note').textContent = `${activeOrgCount} orgs`;
  $('#stat-ack-rate').textContent = `${ackRate}%`;
  $('#stat-submitted-inline').textContent = `${acked.length}/${submitted.length}`;
  $('#stat-action').textContent = String(submitted.length);
  $('#stat-prefilled-inline').textContent = String(acked.length);

  renderAreaChart();
  renderPipelineManagement();
  renderReadinessBars();
}

function getTopOrgSeries() {
  // Build clean 1-per-org series from tracked apps joined with job scores
  const jobMap = new Map(state.jobs.map((j) => [j.job_id, j]));
  const items = state.apps
    .filter((a) => a.submission_status !== 'skipped')
    .map((a) => {
      const j = jobMap.get(a.job_id);
      const score = Number(j?.compatibility_score ?? (a.submission_status === 'submitted' ? 88 : 78));
      return {
        company: a.company,
        title: a.title,
        score,
        status: a.submission_status,
        acked: a.email_ack_received,
      };
    });

  if (items.length < 4) {
    // Supplement with top eligible unique orgs so the curve is always rich
    const seen = new Set(items.map((x) => x.company.toLowerCase()));
    for (const j of state.jobs) {
      const k = (j.company || '').toLowerCase();
      if (!seen.has(k)) {
        seen.add(k);
        items.push({
          company: j.company,
          title: j.title,
          score: Number(j.compatibility_score || 65),
          status: j.status,
          acked: false,
        });
      }
      if (items.length >= 10) break;
    }
  }
  return items.slice(0, 10);
}

function renderAreaChart() {
  const wrap = $('#area-chart-wrap');
  const series = getTopOrgSeries();
  if (!series.length) {
    wrap.innerHTML = '<p class="empty-state">No organization data yet.</p>';
    return;
  }

  const avg = Math.round(series.reduce((acc, x) => acc + x.score, 0) / series.length);
  $('#chart-hero-val').textContent = `${avg} / 100 avg fit`;
  $('#chart-trend-pill').textContent = `↑ ${series.length} active orgs`;

  if (state.activeChartIdx >= series.length) state.activeChartIdx = 0;

  const W = 760;
  const H = 200;
  const padL = 34;
  const padR = 14;
  const padT = 18;
  const padB = 18;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;

  const pts = series.map((item, i) => {
    const x = padL + (series.length === 1 ? innerW / 2 : (i / (series.length - 1)) * innerW);
    const y = padT + innerH - (Math.max(0, Math.min(100, item.score)) / 100) * innerH;
    return { ...item, x, y, i };
  });

  const lineD = pts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ');
  const areaD = `${lineD} L ${pts[pts.length - 1].x.toFixed(1)} ${(padT + innerH).toFixed(1)} L ${pts[0].x.toFixed(1)} ${(padT + innerH).toFixed(1)} Z`;

  const gridLines = [100, 75, 50, 25, 0].map((val) => {
    const y = padT + innerH - (val / 100) * innerH;
    return `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#222228" stroke-dasharray="3 4" stroke-width="1" />
      <text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="#63636e" font-size="10.5">${val}</text>
    `;
  }).join('');

  const active = pts[state.activeChartIdx];
  const hitTargets = pts.map((p) => `
    <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="16" fill="transparent" class="chart-hit" data-idx="${p.i}" style="cursor:pointer;" />
  `).join('');

  const leftPct = (active.x / W) * 100;
  const topPct = (active.y / H) * 100;
  const clampedLeft = Math.max(16, Math.min(84, leftPct));

  wrap.innerHTML = `
    <div class="chart-tooltip" style="left:${clampedLeft.toFixed(1)}%; top:${Math.max(24, topPct).toFixed(1)}%;">
      <div class="tt-sub">${esc(active.company)} · ${esc(active.status)}</div>
      <div class="tt-main"><span class="tt-dot"></span><span>Fit ${active.score.toFixed(0)}/100</span></div>
    </div>
    <svg class="area-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Organization match score curve">
      <defs>
        <linearGradient id="monoAreaGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#e4e4e7" stop-opacity="0.22" />
          <stop offset="100%" stop-color="#e4e4e7" stop-opacity="0.0" />
        </linearGradient>
      </defs>
      ${gridLines}
      <path d="${areaD}" fill="url(#monoAreaGrad)" />
      <path d="${lineD}" fill="none" stroke="#d4d4d8" stroke-width="1.6" stroke-linejoin="round" />
      <line x1="${active.x.toFixed(1)}" y1="${padT}" x2="${active.x.toFixed(1)}" y2="${padT + innerH}" stroke="#71717a" stroke-width="1" />
      <circle cx="${active.x.toFixed(1)}" cy="${active.y.toFixed(1)}" r="4" fill="#ffffff" stroke="#0e0e10" stroke-width="2" />
      ${hitTargets}
    </svg>
    <div class="x-labels">
      ${pts.map((p) => `
        <button type="button" class="x-pill ${p.i === state.activeChartIdx ? 'active' : ''}" data-idx="${p.i}" title="${esc(p.company)}">${esc(p.company.split(' ')[0])}</button>
      `).join('')}
    </div>
  `;

  wrap.querySelectorAll('[data-idx]').forEach((el) => {
    const pick = () => {
      const idx = Number(el.dataset.idx);
      if (idx !== state.activeChartIdx) {
        state.activeChartIdx = idx;
        renderAreaChart();
      }
    };
    el.addEventListener('mouseenter', pick);
    el.addEventListener('click', pick);
  });
}

// --- Pipeline Management Sub-tabs & Segmented Progress Bar ---
const pmTabs = $$('.mini-tab');
for (const t of pmTabs) {
  t.addEventListener('click', () => selectPmTab(t.dataset.pm));
  t.addEventListener('keydown', (e) => {
    const i = pmTabs.indexOf(t);
    let next = null;
    if (e.key === 'ArrowRight') next = (i + 1) % pmTabs.length;
    else if (e.key === 'ArrowLeft') next = (i - 1 + pmTabs.length) % pmTabs.length;
    if (next !== null) {
      e.preventDefault();
      selectPmTab(pmTabs[next].dataset.pm);
      pmTabs[next].focus();
    }
  });
}

function selectPmTab(mode) {
  state.pmTab = mode;
  for (const t of pmTabs) {
    const on = t.dataset.pm === mode;
    t.setAttribute('aria-selected', String(on));
    t.toggleAttribute('focusgroupstart', on);
    t.tabIndex = on ? 0 : -1;
  }
  renderPipelineManagement();
}

function renderPipelineManagement() {
  const bySt = state.stats.by_status || {};
  let buckets = [];

  if (state.pmTab === 'status') {
    const subCnt = state.apps.filter((a) => a.submission_status === 'submitted').length;
    const repCnt = state.apps.filter(isActionableReply).length;
    const rejCnt = state.apps.filter(isRejected).length;
    const shCnt = (bySt.shortlisted || 0) + (bySt.packet_ready || 0);
    buckets = [
      { label: 'Submitted', val: subCnt, unit: 'sent', color: '#ffffff', jump: 'applications', filter: 'all' },
      { label: 'Replies', val: repCnt, unit: 'action', color: '#a1a1aa', jump: 'applications', filter: 'replies' },
      { label: 'Rejected', val: rejCnt, unit: 'closed', color: '#ef4444', jump: 'applications', filter: 'rejected' },
      { label: 'Shortlisted', val: shCnt, unit: 'roles', color: '#3f3f46', jump: 'opportunities', filter: '' },
    ];
  } else if (state.pmTab === 'sources') {
    const counts = { greenhouse: 0, ashby: 0, lever: 0, other: 0 };
    for (const j of state.jobs) {
      const a = (j.ats_type || '').toLowerCase();
      if (a in counts) counts[a]++;
      else counts.other++;
    }
    buckets = [
      { label: 'Greenhouse', val: counts.greenhouse, unit: 'roles', color: '#ffffff', jump: 'opportunities', filter: '' },
      { label: 'Ashby', val: counts.ashby, unit: 'roles', color: '#a1a1aa', jump: 'opportunities', filter: '' },
      { label: 'Lever', val: counts.lever, unit: 'roles', color: '#71717a', jump: 'opportunities', filter: '' },
      { label: 'Remote APIs', val: counts.other, unit: 'roles', color: '#3f3f46', jump: 'opportunities', filter: '' },
    ];
  } else {
    const trackCounts = {};
    for (const j of state.jobs) {
      const k = j.recommended_role_profile || 'applied-ai-engineer';
      trackCounts[k] = (trackCounts[k] || 0) + 1;
    }
    const top4 = Object.entries(trackCounts).sort((a, b) => b[1] - a[1]).slice(0, 4);
    const colors = ['#ffffff', '#a1a1aa', '#71717a', '#3f3f46'];
    buckets = top4.map(([k, v], idx) => ({
      label: k.replace(/-/g, ' '),
      val: v,
      unit: 'roles',
      color: colors[idx],
      jump: 'opportunities',
      filter: '',
    }));
  }

  const total = Math.max(1, buckets.reduce((a, b) => a + b.val, 0));
  $('#pm-progress').innerHTML = buckets.map((b) => {
    const pct = Math.max(8, Math.round((b.val / total) * 100));
    return `<span class="seg-bar" style="flex:${pct}; background:${b.color};"></span>`;
  }).join('');

  $('#pm-grid').innerHTML = buckets.map((b) => `
    <button type="button" class="pm-subcard" data-jump="${b.jump}" data-app-filter="${b.filter}">
      <span class="pm-dash" style="background:${b.color};"></span>
      <span class="pm-label">${esc(b.label)}</span>
      <div class="pm-val-row">
        <strong class="pm-num">${b.val}</strong>
        <span class="pm-unit">${esc(b.unit)}</span>
      </div>
    </button>
  `).join('');

  wireJumps($('#pm-grid'));
}

function renderReadinessBars() {
  const series = getTopOrgSeries().slice(0, 8);
  const activeCount = state.apps.filter((a) => a.submission_status !== 'skipped').length;
  $('#bar-hero-val').textContent = String(state.apps.length);
  $('#bar-hero-sub').textContent = `${activeCount} active`;

  const wrap = $('#bar-chart-wrap');
  if (!series.length) {
    wrap.innerHTML = '<p class="empty-state">No tracked orgs yet.</p>';
    return;
  }

  wrap.innerHTML = series.map((item) => {
    const h1 = Math.max(16, Math.round((item.score / 100) * 112));
    const h2 = Math.max(14, Math.round(0.6 * 112));
    return `
      <div class="bar-col" title="${esc(item.company)}: Fit ${item.score.toFixed(0)}/100 (${esc(item.status)})">
        <div class="bar-pair">
          <span class="bar-stick primary" style="height:${h1}px;"></span>
          <span class="bar-stick muted" style="height:${h2}px;"></span>
        </div>
        <span class="bar-lbl">${esc(item.company.split(' ')[0])}</span>
      </div>
    `;
  }).join('');
}

// --- Applications View ---
function setAppFilter(filter) {
  state.appFilter = filter;
  for (const btn of $$('#app-filter-group .seg-btn')) {
    const on = btn.dataset.appFilter === filter;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }
  renderTrackedApplications();
}

function renderTrackedApplications() {
  const box = $('#applications-list');
  const q = state.appSearch.trim().toLowerCase();

  const filtered = state.apps.filter((a) => {
    if (state.appFilter === 'replies' && !isActionableReply(a)) return false;
    if (state.appFilter === 'acknowledged' && (!a.email_ack_received || isRejected(a))) return false;
    if (state.appFilter === 'rejected' && !isRejected(a)) return false;
    if (state.appFilter === 'awaiting' && (a.email_ack_received || isRejected(a))) return false;
    if (q && !`${a.company} ${a.title} ${a.email_ack_subject || ''} ${a.email_ack_snippet || ''} ${(a.follow_up_actions || []).join(' ')}`.toLowerCase().includes(q)) return false;
    return true;
  });

  if (!filtered.length) {
    box.innerHTML = state.appFilter === 'replies'
      ? '<p class="empty-state">No recruiter replies or action items yet. Gmail auto-syncs every 30 minutes.</p>'
      : state.appFilter === 'rejected'
        ? '<p class="empty-state">No rejections recorded.</p>'
        : '<p class="empty-state">No applications match this filter.</p>';
    return;
  }

  box.innerHTML = filtered.map((a) => {
    const actionable = isActionableReply(a);
    const rejected = isRejected(a);
    const primaryAction = (a.follow_up_actions || [])[0] || '';
    const snippet = (actionable || rejected) && a.email_ack_snippet ? a.email_ack_snippet : '';
    const emailUrl = a.email_thread_url || '';
    const filledJson = JSON.stringify(a.filled_details || {}, null, 2);
    return `
      <article class="app-card ${actionable ? 'needs-action' : ''} ${rejected ? 'rejected-card' : ''}">
        <div class="app-head">
          <div class="app-title-group">
            <span class="app-company">${esc(a.company)}</span>
            <span class="app-role">${esc(a.title)}</span>
            ${statusPill(a.submission_status)}
            ${emailPill(a)}
          </div>
          <div class="row-actions">
            ${emailUrl ? `<a class="${actionable ? 'btn-white' : 'btn-subtle'} btn-sm" href="${esc(emailUrl)}" target="_blank" rel="noopener noreferrer">Open Email ↗</a>` : ''}
            ${a.apply_url ? `<a class="btn-subtle btn-sm" href="${esc(a.apply_url)}" target="_blank" rel="noopener noreferrer">Open Form ↗</a>` : ''}
            <button type="button" class="btn-white btn-sm" data-open-job="${esc(a.job_id)}">Inspect</button>
          </div>
        </div>
        <div class="app-meta">
          ${a.resume_filename ? `<span>Resume: <code>${esc(a.resume_filename)}</code></span>` : ''}
          <span>Email sync: ${esc(fmtTime(a.last_email_checked_at))}</span>
        </div>
        ${a.email_ack_subject ? `<div class="app-email-line">${emailUrl ? `<a class="email-link" href="${esc(emailUrl)}" target="_blank" rel="noopener noreferrer">${rejected ? '✕' : '✓'} ${esc(a.email_ack_subject)} ↗</a>` : `${rejected ? '✕' : '✓'} ${esc(a.email_ack_subject)}`}</div>` : ''}
        ${snippet ? `<div class="app-snippet">${esc(snippet)}</div>` : ''}
        ${primaryAction ? `<div class="app-action-line"><span aria-hidden="true">→</span><span>${esc(primaryAction)}</span>${actionable && emailUrl ? ` <a class="email-link" href="${esc(emailUrl)}" target="_blank" rel="noopener noreferrer">Open in Gmail ↗</a>` : ''}</div>` : ''}
        <details class="app-details">
          <summary>Filled details &amp; JD snapshot</summary>
          <pre class="code-block">${esc(filledJson)}</pre>
          <pre class="code-block">${esc((a.jd_snapshot || '').slice(0, 2600))}</pre>
        </details>
      </article>
    `;
  }).join('');

  box.querySelectorAll('[data-open-job]').forEach((btn) => {
    btn.addEventListener('click', () => openJobDetail(btn.dataset.openJob));
  });
}

// --- Opportunities Table View ---
function renderJobs() {
  const tbody = $('#jobs-tbody');
  const q = state.jobSearch.trim().toLowerCase();
  const filtered = state.jobs.filter((j) => {
    if (!q) return true;
    return `${j.company} ${j.title} ${j.location} ${j.recommended_role_profile}`.toLowerCase().includes(q);
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No matching opportunities.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered.map((j) => {
    const comp = j.comp_recommendation?.target_label || '—';
    const fit = j.resume_fit;
    const scCls = j.policy_eligible && fit?.passes ? 'ok' : 'warn';
    return `
      <tr>
        <th scope="row">
          <div>${esc(j.company)}</div>
          <div class="cell-title">${esc(j.title)}</div>
          <div class="cell-sub">${esc(j.ats_type || j.source)}</div>
        </th>
        <td><span class="pill ${scCls}">${fit?.score != null ? `${esc(fit.score)}%` : '—'}</span></td>
        <td><code>${esc(j.recommended_role_profile || '—')}</code></td>
        <td>
          <div>${esc(j.location || '—')}</div>
          <div class="cell-sub">${esc(j.remote_type)}</div>
        </td>
        <td>${esc(comp)}</td>
        <td>${statusPill(j.status)}</td>
        <td>
          <div class="row-actions">
            <button type="button" class="btn-subtle btn-sm" data-open-job="${esc(j.job_id)}">Inspect</button>
            <button type="button" class="btn-white btn-sm" data-prep-job="${esc(j.job_id)}" ${j.policy_eligible && fit?.passes ? '' : 'disabled'}>Packet</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');

  tbody.querySelectorAll('[data-open-job]').forEach((btn) => {
    btn.addEventListener('click', () => openJobDetail(btn.dataset.openJob));
  });
  tbody.querySelectorAll('[data-prep-job]').forEach((btn) => {
    btn.addEventListener('click', () => preparePacket(btn.dataset.prepJob));
  });
}

function renderClarifications() {
  const box = $('#clarifications-list');
  if (!state.clarifications.length) {
    box.innerHTML = '<p class="empty-state">No pending clarification questions.</p>';
    return;
  }
  box.innerHTML = state.clarifications.map((q) => `
    <article class="app-card">
      <div class="app-company">#${q.question_id} · ${esc(q.question)}</div>
      <div class="app-meta">${esc(q.context)}</div>
      <textarea rows="2" class="field-input" id="ans-${q.question_id}" placeholder="Write truthful answer (verified for confidentiality and saved to KB)…"></textarea>
      <div class="row-actions">
        <button type="button" class="btn-white btn-sm" data-save-q="${q.question_id}">Save to KB</button>
      </div>
    </article>
  `).join('');

  box.querySelectorAll('[data-save-q]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const qid = btn.dataset.saveQ;
      const ans = $(`#ans-${qid}`).value.trim();
      if (!ans) return;
      try {
        await api(`/api/clarifications/${qid}/answer`, {
          method: 'POST',
          body: JSON.stringify({ answer: ans, persist_to_kb: true }),
        });
        showBanner(`Saved answer #${qid} to Knowledge Base.`);
        loadAll();
      } catch (err) {
        showBanner(`Error: ${err.message}`);
      }
    });
  });
}

function renderBoards() {
  const box = $('#boards-list');
  box.innerHTML = state.boards.map((b) => `
    <article class="bento-card">
      <div class="app-company">${esc(b.name)}</div>
      <div class="app-meta">${esc(b.note)}</div>
      <div class="row-actions" style="margin-top:auto;">
        <a class="btn-white btn-sm" href="${esc(b.search_url)}" target="_blank" rel="noopener noreferrer">Open Search ↗</a>
      </div>
    </article>
  `).join('');
}

async function preparePacket(jobId) {
  showBanner('Preparing a packet with your original résumé…');
  try {
    const res = await api(`/api/jobs/${jobId}/prepare`, {
      method: 'POST',
      body: JSON.stringify({ custom_questions: [] }),
    });
    showBanner(`Packet ready (${res.role_profile}).`);
    await loadAll();
    await openJobDetail(jobId);
  } catch (err) {
    showBanner(`Packet blocked: ${err.message}`);
  }
}

async function openJobDetail(jobId) {
  const data = await api(`/api/jobs/${jobId}`);
  const j = data.job;
  const pkt = data.packet || {};
  $('#detail-title').textContent = `${j.company} — ${j.title}`;
  $('#detail-subtitle').textContent = `${j.location} · Profile compatibility ${j.compatibility_score}/100 · ${j.status}`;
  const fit = j.resume_fit;
  const fitSummary = data.resume_fit_error || (fit?.score == null
    ? 'The job description has too few recognizable technical skills to score.'
    : `${fit.score}% · ${fit.threshold}% required to apply`);

  const matched = (j.match_report?.matched_verified_skills || []).map((s) => `<span class="pill ok">${esc(s)}</span>`).join(' ');
  const gaps = (j.match_report?.potential_gaps || []).map((g) => `<span class="pill warn">${esc(g)}</span>`).join(' ');
  const reasons = (j.policy_reasons || []).map((r) => `<li>${esc(r)}</li>`).join('');
  const pdfLinks = (pkt.pdfs || []).map(
    (name) => `<a class="btn-white btn-sm" href="/api/jobs/${esc(j.job_id)}/download/${encodeURIComponent(name)}" target="_blank">↓ ${esc(name)}</a>`
  ).join(' ');

  $('#detail-body').innerHTML = `
    <article class="app-card">
      <div class="app-company">Compensation &amp; Actions</div>
      <div>Target: <strong>${esc(j.comp_recommendation?.target_label || '—')}</strong></div>
      <div class="app-meta">${esc(j.comp_recommendation?.rationale || '')}</div>
      ${reasons ? `<ul>${reasons}</ul>` : ''}
      <div class="row-actions">
        ${j.apply_url ? `<a class="btn-subtle btn-sm" href="${esc(j.apply_url)}" target="_blank" rel="noopener noreferrer">Open Posting ↗</a>` : ''}
        <button type="button" class="btn-white btn-sm" id="detail-prep" ${j.policy_eligible && fit?.passes ? '' : 'disabled'}>${j.packet_dir ? 'Refresh Packet' : 'Prepare Packet'}</button>
        <button type="button" class="btn-subtle btn-sm" id="detail-prefill" ${j.packet_dir && fit?.passes ? '' : 'disabled'}>Pre-Fill ATS</button>
        <select id="detail-status-select" class="field-select" aria-label="Update status">
          ${['shortlisted','packet_ready','prefilled','submitted','interviewing','offer','rejected','blocked','skipped'].map((s) => `<option value="${s}" ${j.status === s ? 'selected' : ''}>${s}</option>`).join('')}
        </select>
        <button type="button" class="btn-subtle btn-sm" id="detail-save-status">Save</button>
      </div>
    </article>

    <article class="app-card">
      <div class="app-company">Original Résumé Fit</div>
      <div>${esc(fitSummary)}</div>
      ${fit?.matched_skills?.length ? `<div>On your résumé: ${esc(fit.matched_skills.join(', '))}</div>` : ''}
      ${fit?.missing_skills?.length ? `<div>Missing from your résumé: ${esc(fit.missing_skills.join(', '))}</div>` : ''}
    </article>

    <article class="app-card">
      <div class="app-company">Verified Skills Match</div>
      <div class="row-actions">${matched || '<span class="app-meta">None extracted</span>'}</div>
      <div class="app-company" style="margin-top:0.35rem;">Gaps / Stretch</div>
      <div class="row-actions">${gaps || '<span class="app-meta">None flagged</span>'}</div>
    </article>

    ${pdfLinks ? `<article class="app-card"><div class="app-company">Application PDFs</div><div class="row-actions">${pdfLinks}</div></article>` : ''}
    ${pkt.packet_md ? `<article class="app-card"><div class="app-company">Application Packet &amp; Q&amp;A</div><pre class="code-block">${esc(pkt.packet_md)}</pre></article>` : ''}
  `;

  $('#detail-prep').addEventListener('click', () => preparePacket(j.job_id));
  $('#detail-prefill').addEventListener('click', async () => {
    showBanner(`Launching ATS pre-fill for ${j.company}…`);
    try {
      const res = await api(`/api/jobs/${j.job_id}/prefill`, { method: 'POST' });
      showBanner(`Pre-fill: ${res.status}. ${res.reason || ''}`);
      loadAll();
    } catch (err) {
      showBanner(`Pre-fill error: ${err.message}`);
    }
  });
  $('#detail-save-status').addEventListener('click', async () => {
    const nextStatus = $('#detail-status-select').value;
    await api(`/api/jobs/${j.job_id}/status`, { method: 'PATCH', body: JSON.stringify({ status: nextStatus }) });
    showBanner(`Updated ${j.company} → ${nextStatus}`);
    loadAll();
  });

  const dlg = $('#job-detail-dialog');
  if (!dlg.open) dlg.showModal();
}

function wireJumps(root = document) {
  root.querySelectorAll('[data-jump]').forEach((el) => {
    el.addEventListener('click', () => {
      switchView(el.dataset.jump);
      if (el.dataset.appFilter) setAppFilter(el.dataset.appFilter);
    });
  });
}
wireJumps(document);

for (const btn of $$('#app-filter-group .seg-btn')) {
  btn.addEventListener('click', () => setAppFilter(btn.dataset.appFilter));
}

$('#app-search').addEventListener('input', (e) => { state.appSearch = e.target.value; renderTrackedApplications(); });
$('#job-search').addEventListener('input', (e) => { state.jobSearch = e.target.value; renderJobs(); });

async function runSyncEmails() {
  const topBtn = $('#btn-top-sync');
  const sideBtn = $('#btn-check-emails');
  if (topBtn) { topBtn.disabled = true; topBtn.textContent = 'Syncing…'; }
  if (sideBtn) sideBtn.disabled = true;
  showBanner('Checking Gmail for new acknowledgments, replies, and updates…');
  try {
    const res = await api('/api/applications/check-emails', { method: 'POST' });
    const checked = Number(res.checked || 0);
    const updated = Number(res.updated_count || 0);
    const newAcks = Number(res.new_acks || 0);
    const newReplies = Number(res.new_replies || 0);
    const newRej = Number(res.new_rejections || 0);
    const matched = Number(res.matched_total || 0);
    const errCnt = (res.errors || []).length;

    let msg;
    if (updated === 0) {
      msg = `Email sync complete: 0 new updates (checked ${checked} · ${matched} matched).`;
    } else {
      const parts = [];
      if (newReplies > 0) parts.push(`${newReplies} new ${newReplies === 1 ? 'reply' : 'replies'}`);
      if (newAcks > 0) parts.push(`${newAcks} new ${newAcks === 1 ? 'ack' : 'acks'}`);
      if (newRej > 0) parts.push(`${newRej} ${newRej === 1 ? 'rejection' : 'rejections'}`);
      const names = (res.updated_items || []).slice(0, 3).map((x) => x.company).filter(Boolean);
      const more = updated > names.length ? ` +${updated - names.length} more` : '';
      const breakdown = parts.length ? parts.join(', ') : `${updated} changed`;
      const who = names.length ? ` — ${names.join(', ')}${more}` : '';
      msg = `Email sync complete: ${updated} updated (${breakdown}${who}) · ${matched}/${checked} matched.`;
    }
    if (errCnt > 0) msg += ` (${errCnt} ${errCnt === 1 ? 'error' : 'errors'})`;
    showBanner(msg);
    await loadAll();
  } catch (err) {
    showBanner(`Email sync error: ${err.message}`);
  } finally {
    if (topBtn) { topBtn.disabled = false; topBtn.textContent = 'Sync Gmail'; }
    if (sideBtn) sideBtn.disabled = false;
  }
}

$('#btn-discover').addEventListener('click', async () => {
  showBanner('Scanning Remote APIs, ATS boards, and Gmail…');
  try {
    const res = await api('/api/discover', { method: 'POST', body: JSON.stringify({ channels: ['remote_apis', 'ats_boards', 'gmail'] }) });
    showBanner(`Discovery done: ${res.total_discovered} scanned, ${res.total_new} new roles scored.`);
    await loadAll();
  } catch (err) {
    showBanner(`Discovery error: ${err.message}`);
  }
});

// --- Direct Email Outreach View ---
let outreachPollTimer = null;
let outreachCountdownTimer = null;

function outreachSourceLabel(src) {
  const map = {
    hn: 'HN',
    yc_hiring: 'YC Careers',
    remoteintech: 'RemoteInTech',
    remote_dirs: 'Remote Dir',
    github: 'GitHub',
    wwr: 'WWR',
    jobicy: 'Jobicy',
    remoteok: 'RemoteOK',
    remotive: 'Remotive',
    workingnomads: 'WorkingNomads',
    python_org: 'Python.org',
    linkedin_web: 'LinkedIn',
    x_web: 'X',
    bluesky: 'Bluesky',
    reddit: 'Reddit',
  };
  return map[src] || src || 'Web';
}

function outreachStatusPill(item) {
  const st = item.status || 'queued';
  if (st === 'sent') return '<span class="pill ok">✓ Sent</span>';
  if (st === 'sending') return '<span class="pill bright">↻ Sending</span>';
  if (st === 'queued') return '<span class="pill">○ Queued</span>';
  if (st === 'failed') return '<span class="pill bad">✕ Failed</span>';
  return '<span class="pill">Skipped</span>';
}

function outreachReplyPill(item) {
  const rs = item.reply_stage || 'awaiting_reply';
  if (item.status !== 'sent' || rs === 'awaiting_reply') return '';
  if (rs === 'interview_invite') return '<span class="pill bright">◆ Interview Invite</span>';
  if (rs === 'action_required') return '<span class="pill warn">▲ Action Needed</span>';
  if (rs === 'rejected') return '<span class="pill bad">✕ Not Hiring / Rejected</span>';
  if (rs === 'bounced') return '<span class="pill bad">✕ Bounced</span>';
  if (rs === 'delivery_delayed') return '<span class="pill warn">⏳ Delivery Delayed</span>';
  return '<span class="pill ok">↩ Replied</span>';
}

function formatCountdown(iso) {
  if (!iso) return '';
  const diffSec = Math.max(0, Math.round((new Date(iso).getTime() - Date.now()) / 1000));
  const m = String(Math.floor(diffSec / 60)).padStart(2, '0');
  const s = String(diffSec % 60).padStart(2, '0');
  return `${m}:${s}`;
}

function updateOutreachBanner() {
  const bs = state.outreachMeta.batch_state || {};
  const banner = $('#outreach-live-banner');
  const txt = $('#outreach-live-text');
  const startBtn = $('#btn-outreach-start');
  const stopBtn = $('#btn-outreach-stop');
  if (!banner || !txt) return;

  if (bs.running) {
    banner.hidden = false;
    if (startBtn) startBtn.disabled = true;
    if (stopBtn) stopBtn.hidden = false;
    const cd = bs.next_send_at ? ` · Next email in ${formatCountdown(bs.next_send_at)}` : '';
    const cur = bs.current_recipient ? ` · Current: ${bs.current_recipient}` : '';
    txt.textContent = `Sending batch (${bs.sent_in_batch || 0} / ${bs.target_count || bs.batch_limit || 20} sent)${cur}${cd}`;
  } else {
    if (startBtn) startBtn.disabled = false;
    if (stopBtn) stopBtn.hidden = true;
    if (bs.last_error) {
      banner.hidden = false;
      txt.textContent = `Status: ${bs.status} — ${bs.last_error}`;
    } else if (bs.status && bs.status !== 'idle') {
      banner.hidden = false;
      txt.textContent = `Last batch ${bs.status}: ${bs.sent_in_batch || 0} sent, ${bs.failed_in_batch || 0} failed.`;
    } else {
      banner.hidden = true;
    }
  }
}

function syncOutreachPolling() {
  const running = Boolean(state.outreachMeta.batch_state?.running);
  if (running) {
    if (!outreachPollTimer) {
      outreachPollTimer = setInterval(() => { loadOutreach().catch(() => {}); }, 5000);
    }
    if (!outreachCountdownTimer) {
      outreachCountdownTimer = setInterval(updateOutreachBanner, 1000);
    }
  } else {
    if (outreachPollTimer) { clearInterval(outreachPollTimer); outreachPollTimer = null; }
    if (outreachCountdownTimer) { clearInterval(outreachCountdownTimer); outreachCountdownTimer = null; }
  }
}

function setOutreachFilter(filter) {
  state.outreachFilter = filter;
  for (const btn of $$('#outreach-filter-group .seg-btn')) {
    const on = btn.dataset.outreachFilter === filter;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }
  renderOutreach();
}

function openOutreachDetail(outreachId) {
  const item = state.outreach.find((x) => x.outreach_id === outreachId);
  if (!item) return;
  $('#detail-title').textContent = `${item.company} — ${item.role_title}`;
  $('#detail-subtitle').textContent = `To: ${item.recipient_email} · Source: ${outreachSourceLabel(item.source_platform)} · Fit ${Number(item.compatibility_score || 0).toFixed(0)}/100`;
  $('#detail-body').innerHTML = `
    <article class="app-card">
      <div class="app-company">Drafted / Sent Email</div>
      <div class="app-meta">
        <span>Subject: <strong>${esc(item.draft_subject)}</strong></span>
        <span>Attachment: <code>${esc(item.resume_filename || 'resume.pdf')}</code></span>
      </div>
      <pre class="code-block">${esc(item.draft_body)}</pre>
      <div class="row-actions">
        ${safeUrl(item.gmail_thread_url) ? `<a class="btn-white btn-sm" href="${esc(safeUrl(item.gmail_thread_url))}" target="_blank" rel="noopener noreferrer">Open in Gmail ↗</a>` : ''}
        ${safeUrl(item.post_url) ? `<a class="btn-subtle btn-sm" href="${esc(safeUrl(item.post_url))}" target="_blank" rel="noopener noreferrer">Open Original Post ↗</a>` : ''}
      </div>
    </article>
    <article class="app-card">
      <div class="app-company">Original Post Text</div>
      <pre class="code-block">${esc(item.post_text)}</pre>
    </article>
  `;
  const dlg = $('#job-detail-dialog');
  if (!dlg.open) dlg.showModal();
}

function renderOutreach() {
  const box = $('#outreach-list');
  if (!box) return;
  const counts = state.outreachMeta.counts || {};
  const setTxt = (sel, val) => { const el = $(sel); if (el) el.textContent = String(val); };

  setTxt('#nav-count-outreach', counts.queued || counts.sent || 0);
  const dailySent = state.outreachMeta.daily_sent_24h || 0;
  const dailyCap = state.outreachMeta.daily_cap;
  setTxt('#outreach-kpi-daily', dailyCap ? `${dailySent} / ${dailyCap}` : `${dailySent}`);
  setTxt('#outreach-kpi-sent', counts.sent || 0);
  setTxt('#outreach-kpi-replies', counts.replies || 0);
  setTxt('#outreach-kpi-queued', counts.queued || 0);
  setTxt('#outreach-count-all', counts.all || 0);
  setTxt('#outreach-count-sent', counts.sent || 0);
  setTxt('#outreach-count-replies', counts.replies || 0);
  setTxt('#outreach-count-rejected', counts.rejected || 0);
  setTxt('#outreach-count-queued', counts.queued || 0);
  setTxt('#outreach-count-failed', counts.failed || 0);
  updateOutreachBanner();

  const q = state.outreachSearch.trim().toLowerCase();
  const filtered = state.outreach.filter((it) => {
    const rs = it.reply_stage || 'awaiting_reply';
    const isBounce = rs === 'bounced' || rs === 'delivery_delayed';
    const isRej = rs === 'rejected';
    if (state.outreachFilter === 'sent' && it.status !== 'sent') return false;
    if (state.outreachFilter === 'replies' && (it.status !== 'sent' || !rs || rs === 'awaiting_reply' || isBounce || isRej)) return false;
    if (state.outreachFilter === 'rejected' && (it.status !== 'sent' || !isRej)) return false;
    if (state.outreachFilter === 'queued' && !['queued', 'sending'].includes(it.status)) return false;
    if (state.outreachFilter === 'failed' && !['failed', 'skipped'].includes(it.status) && rs !== 'bounced') return false;
    if (q && !`${it.company} ${it.role_title} ${it.recipient_email} ${it.source_platform} ${it.draft_subject}`.toLowerCase().includes(q)) return false;
    return true;
  });

  if (!filtered.length) {
    box.innerHTML = '<p class="empty-state">No outreach items in this tab yet. Click <strong>Discover Leads</strong> to preview matches or <strong>Run Outreach Batch (20)</strong> to discover and auto-send with natural spacing.</p>';
    return;
  }

  box.innerHTML = filtered.map((it) => {
    const preview = (it.draft_body || '').replace(/\s+/g, ' ').slice(0, 175);
    const rs = it.reply_stage || 'awaiting_reply';
    const isBounce = rs === 'bounced' || rs === 'delivery_delayed';
    const isRej = rs === 'rejected';
    const hasReply = it.status === 'sent' && rs && rs !== 'awaiting_reply' && !isBounce && !isRej;
    const hasDeliveryIssue = it.status === 'sent' && isBounce;
    return `
      <article class="app-card ${hasReply ? 'needs-action' : ''} ${rs === 'bounced' || rs === 'rejected' ? 'rejected-card' : ''}">
        <div class="app-head">
          <div class="app-title-group">
            <span class="app-company">${esc(it.company)}</span>
            <span class="app-role">${esc(it.role_title)}</span>
            <span class="pill">${esc(outreachSourceLabel(it.source_platform))}</span>
            ${outreachStatusPill(it)}
            ${outreachReplyPill(it)}
          </div>
          <div class="row-actions">
            ${safeUrl(it.gmail_thread_url) ? `<a class="${hasReply ? 'btn-white' : 'btn-subtle'} btn-sm" href="${esc(safeUrl(it.gmail_thread_url))}" target="_blank" rel="noopener noreferrer">Open Email ↗</a>` : ''}
            ${safeUrl(it.post_url) ? `<a class="btn-subtle btn-sm" href="${esc(safeUrl(it.post_url))}" target="_blank" rel="noopener noreferrer">Open Post ↗</a>` : ''}
            ${it.status === 'queued' ? `<button type="button" class="btn-subtle btn-sm" data-outreach-skip="${esc(it.outreach_id)}">Skip</button>` : ''}
            ${['failed', 'skipped'].includes(it.status) ? `<button type="button" class="btn-subtle btn-sm" data-outreach-retry="${esc(it.outreach_id)}">Retry</button>` : ''}
            <button type="button" class="btn-white btn-sm" data-outreach-inspect="${esc(it.outreach_id)}">Inspect</button>
          </div>
        </div>
        <div class="app-meta">
          <span>To: <code>${esc(it.recipient_email)}</code></span>
          <span>Subject: ${esc(it.draft_subject)}</span>
          ${it.sent_at ? `<span>Sent: ${esc(fmtTime(it.sent_at))}</span>` : `<span>Fit: ${Number(it.compatibility_score || 0).toFixed(0)}/100</span>`}
        </div>
        ${preview ? `<div class="app-snippet">${esc(preview)}…</div>` : ''}
        ${it.skip_reason ? `<div class="app-action-line"><span aria-hidden="true">!</span><span>${esc(it.skip_reason)}</span></div>` : ''}
        ${hasDeliveryIssue && it.reply_snippet ? `<div class="app-action-line"><span aria-hidden="true">✕</span><span>${esc(it.reply_snippet)}</span></div>` : ''}
        ${hasReply && it.reply_snippet ? `<div class="app-action-line"><span aria-hidden="true">↩</span><span>${esc(it.reply_subject ? `${it.reply_subject}: ` : '')}${esc(it.reply_snippet)}</span></div>` : ''}
      </article>
    `;
  }).join('');

  box.querySelectorAll('[data-outreach-inspect]').forEach((btn) => {
    btn.addEventListener('click', () => openOutreachDetail(btn.dataset.outreachInspect));
  });
  box.querySelectorAll('[data-outreach-skip]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/outreach/${btn.dataset.outreachSkip}/skip`, { method: 'POST' });
        await loadOutreach();
      } catch (err) {
        showBanner(`Skip failed: ${err.message}`);
      }
    });
  });
  box.querySelectorAll('[data-outreach-retry]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/outreach/${btn.dataset.outreachRetry}/retry`, { method: 'POST' });
        await loadOutreach();
      } catch (err) {
        showBanner(`Retry failed: ${err.message}`);
      }
    });
  });
}

async function loadOutreach() {
  try {
    const data = await api('/api/outreach');
    state.outreach = data.items || [];
    state.outreachMeta = data;
    renderOutreach();
    syncOutreachPolling();
  } catch (_err) {
    // Non-fatal if outreach endpoint unavailable during startup
  }
}

for (const btn of $$('#outreach-filter-group .seg-btn')) {
  btn.addEventListener('click', () => setOutreachFilter(btn.dataset.outreachFilter));
}
if ($('#outreach-search')) {
  $('#outreach-search').addEventListener('input', (e) => { state.outreachSearch = e.target.value; renderOutreach(); });
}
if ($('#btn-outreach-discover')) {
  $('#btn-outreach-discover').addEventListener('click', async () => {
    const btn = $('#btn-outreach-discover');
    btn.disabled = true;
    showBanner('Scanning HN, YC remote careers, GitHub hiring issues, and remote job boards for up to 200 email leads…');
    try {
      const res = await api('/api/outreach/discover', { method: 'POST', body: JSON.stringify({ max_leads: 200 }) });
      showBanner(`Outreach discovery: ${res.discovered_count} scanned, ${res.eligible_count} eligible, ${res.queued_added} newly queued.`);
      await loadOutreach();
    } catch (err) {
      showBanner(`Outreach discovery error: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });
}
if ($('#btn-outreach-start')) {
  $('#btn-outreach-start').addEventListener('click', async () => {
    showBanner('Starting spaced Direct Outreach batch (up to 20 emails, 3–7 min spacing)…');
    try {
      const res = await api('/api/outreach/start', { method: 'POST', body: JSON.stringify({ batch_limit: 20 }) });
      if (!res.started) {
        showBanner(res.reason || 'Outreach batch did not start.');
      } else {
        showBanner('Direct Outreach batch started. Emails will send automatically with natural spacing.');
      }
      await loadOutreach();
    } catch (err) {
      showBanner(`Outreach start error: ${err.message}`);
    }
  });
}
if ($('#btn-outreach-stop')) {
  $('#btn-outreach-stop').addEventListener('click', async () => {
    showBanner('Stopping active Direct Outreach batch…');
    try {
      await api('/api/outreach/stop', { method: 'POST' });
      showBanner('Direct Outreach batch stopped cleanly.');
      await loadOutreach();
    } catch (err) {
      showBanner(`Outreach stop error: ${err.message}`);
    }
  });
}

$('#btn-check-emails').addEventListener('click', runSyncEmails);
$('#btn-top-sync').addEventListener('click', runSyncEmails);
$('#btn-add-job').addEventListener('click', () => $('#add-job-dialog').showModal());
$('#btn-cancel-add').addEventListener('click', () => $('#add-job-dialog').close());
$('#btn-refresh').addEventListener('click', loadAll);
$('#filter-eligible').addEventListener('change', loadAll);
$('#filter-status').addEventListener('change', loadAll);

$('#manual-job-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target).entries());
  showBanner('Importing and scoring job…');
  try {
    const res = await api('/api/jobs/manual', { method: 'POST', body: JSON.stringify(body) });
    $('#add-job-dialog').close();
    e.target.reset();
    showBanner(`Imported ${res.job.company} — ${res.job.title} (${res.job.compatibility_score}/100).`);
    await loadAll();
  } catch (err) {
    showBanner(`Import failed: ${err.message}`);
  }
});

loadAll().catch((err) => showBanner(`Startup error: ${err.message}`));

// Quietly refresh dashboard state every 5 minutes to pick up background 30-min Gmail auto-syncs
setInterval(() => {
  loadAll().catch(() => {});
}, 5 * 60 * 1000);
