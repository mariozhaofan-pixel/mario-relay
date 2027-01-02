/* Mario Studio is a deliberately small client. The server owns state and policy. */
(() => {
  'use strict';

  const API = 'api/';
  const POLL_MS = 250;
  const icons = {
    radio: '<svg viewBox="0 0 24 24"><path d="M4.8 9.5a7 7 0 0 0 0 5"/><path d="M8.5 6.1a11.5 11.5 0 0 0 0 11.8"/><circle cx="12" cy="12" r="2"/><path d="M15.5 6.1a11.5 11.5 0 0 1 0 11.8M19.2 9.5a7 7 0 0 1 0 5"/></svg>',
    spark: '<svg viewBox="0 0 24 24"><path d="m12 3 1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7L12 3Z"/><path d="m19 16 .7 2.3L22 19l-2.3.7L19 22l-.7-2.3L16 19l2.3-.7L19 16Z"/></svg>',
    library: '<svg viewBox="0 0 24 24"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21V5.5Z"/><path d="M4 5v16M8 7h8M8 11h8"/></svg>',
    chart: '<svg viewBox="0 0 24 24"><path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 3-4 3 2 5-7"/><path d="M18 6h-3"/></svg>',
    pause: '<svg viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>',
    play: '<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7V5Z"/></svg>',
    handoff: '<svg viewBox="0 0 24 24"><path d="M4 8h11"/><path d="m12 4 4 4-4 4"/><path d="M20 16H9"/><path d="m12 12-4 4 4 4"/></svg>',
    search: '<svg viewBox="0 0 24 24"><circle cx="10.8" cy="10.8" r="6.5"/><path d="m16 16 5 5"/></svg>',
    arrow: '<svg viewBox="0 0 24 24"><path d="M4 12h15M13 6l6 6-6 6"/></svg>',
    inbox: '<svg viewBox="0 0 24 24"><path d="M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v11a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 17.5v-11Z"/><path d="M4 14h4l1.5 2h5L16 14h4"/></svg>',
    plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
    bookmark: '<svg viewBox="0 0 24 24"><path d="M6 4.5A1.5 1.5 0 0 1 7.5 3h9A1.5 1.5 0 0 1 18 4.5V21l-6-3.5L6 21V4.5Z"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M7 7l1 14h8l1-14M10 11v6M14 11v6"/></svg>'
  };

  const $ = (selector, parent = document) => parent.querySelector(selector);
  const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];
  const esc = value => String(value ?? '').replace(/[&<>'"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' })[c]);
  const clampText = (value, max = 2000) => String(value ?? '').slice(0, max);

  // Keep the send evidence explicit.  "clipboard" remains readable for old
  // receipts, while new/unknown values must never be presented as clipboard
  // input by default.
  const editorSourceLabels = Object.freeze({
    directed: '定向逐字输入 · 原生全文核对',
    native: '微信原生字段 · 全文核对',
    visual: '定向逐字输入 · 双帧全文核对',
    clipboard: '剪贴板输入（历史记录）'
  });
  function editorSourceLabel(value) {
    const key = String(value ?? '').trim().toLowerCase();
    return editorSourceLabels[key] || '输入方式未标明';
  }

  function readRagCatalog() {
    const node = $('#ragCatalog');
    if (!node) return { available: false, cards: [], status: 'missing' };
    let value;
    try { value = JSON.parse(node.textContent || '{}'); } catch (_) { return { available: false, cards: [], status: 'invalid' }; }
    return parseRagCatalog(value);
  }

  function parseRagCatalog(value) {
    if (!value || typeof value !== 'object' || value.available !== true) {
      return { available: false, cards: [], status: 'unavailable' };
    }
    if (!Array.isArray(value.cards)) return { available: true, cards: [], status: 'empty' };
    const cards = value.cards.reduce((result, card) => {
      if (!card || typeof card !== 'object') return result;
      const title = String(card.title ?? '').trim();
      const category = String(card.category ?? '').trim();
      const scope = String(card.scope ?? '').trim();
      const keywords = Number(card.keywords);
      if (!title && !category) return result;
      result.push({
        title: title.slice(0, 160),
        category: category.slice(0, 80),
        scope: scope.slice(0, 160),
        keywords: Number.isFinite(keywords) && keywords >= 0 ? Math.trunc(keywords) : 0
      });
      return result;
    }, []);
    return { available: true, cards, status: cards.length ? 'ready' : 'empty' };
  }

  function parseRepositories(value) {
    if (!value || typeof value !== 'object' || !Array.isArray(value.repos)) return { available: false, owner: '', checkedAt: '', repos: [], status: 'unavailable' };
    const text = (item, max) => String(item ?? '').trim().slice(0, max);
    const link = item => /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+(?:\/[^\s]*)?$/.test(String(item || '')) ? String(item).slice(0, 320) : '';
    const date = item => { const value = String(item || '').trim(); return value && Number.isFinite(Date.parse(value)) ? value.slice(0, 40) : ''; };
    const commit = item => { if (!item || typeof item !== 'object') return null; const title = text(item.title, 240), at = date(item.at), url = link(item.url); return title || at || url ? { title, at, url, summary: text(item.summary, 520) } : null; };
    const repos = value.repos.reduce((result, item) => {
      if (!item || typeof item !== 'object') return result;
      const name = text(item.name, 120), url = link(item.url);
      if (!name || !url) return result;
      const aliases = Array.isArray(item.aliases) ? item.aliases.map(alias => text(alias, 80)).filter(Boolean) : [];
      result.push({ name, title: text(item.title, 160) || name, description: text(item.description, 360), aliases, url, pushedAt: date(item.pushed_at), verifiedAt: date(item.verified_at), release: commit(item.release), commit: commit(item.commit) });
      return result;
    }, []);
    return { available: true, owner: text(value.owner, 120), checkedAt: date(value.checked_at), repos, status: repos.length ? 'ready' : 'empty' };
  }

  const state = { data: null, filter: 'all', search: '', librarySearch: '', libraryScope: '*', selected: new Set(), serverSelected: new Set(), groupReplies: new Map(), groupCooldown: false, groupCooldownBusy: false, autoOpenPackets: false, packetBusy: false, codexFallback: false, codexFallbackBusy: false, kinds: {}, library: [], ragCatalog: readRagCatalog(), ragVisible: [], repositories: parseRepositories(null), repositoriesLoading: false, context: [], contextScope: '', contextSearch: '', contextRequestId: 0, contextSearchTimer: null, contextLoadedAt: 0, contextHasMore: false, contextLoadingMore: false, mediaUploads: new Map(), mediaSends: new Map(), mediaDrag: false, windowInteraction: false, imageCheckBusy: false, pollTimer: null, toastTimer: null, librarySearchTimer: null, selectionDirty: false, personaDirty: false, adaptiveDirty: false, windowListSignature: '', usageData: null, usageDate: '', usageApiVersion: null, usageScope: '', usageDrafts: new Map(), usageFeedback: new Map() };

  function installIcons(root = document) {
    $$('[data-icon]', root).forEach(node => {
      const name = node.dataset.icon;
      if (icons[name]) node.innerHTML = icons[name];
    });
  }

  function showToast(message, error = false) {
    const node = $('#toast');
    node.textContent = message;
    node.classList.toggle('is-error', error);
    node.classList.add('is-visible');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.remove('is-visible'), 3200);
  }

  async function request(path, options = {}) {
    const config = { headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options };
    try {
      const response = await fetch(API + path, config);
      let payload = null;
      try { payload = await response.json(); } catch (_) { payload = {}; }
      if (!response.ok || payload.error) throw new Error(payload.error || `请求失败（${response.status}）`);
      return payload;
    } catch (error) {
      if (error instanceof TypeError) throw new Error('无法连接本机控制服务');
      throw error;
    }
  }

  async function post(path, body) {
    return request(path, { method: 'POST', body: JSON.stringify(body) });
  }

  function timeLabel(at) {
    const date = new Date(Number(at || 0) * 1000);
    if (!Number.isFinite(date.getTime())) return '—';
    return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  }

  function kindLabel(kind) { return kind === 'group' ? '群聊' : kind === 'dm' ? '私聊' : '未识别'; }

  function kindClass(kind) { return kind === 'group' ? 'group' : kind === 'dm' ? 'dm' : 'unknown'; }

  function captureReady(window) {
    return Boolean(window && window.captureReady === true && window.available !== false && state.data?.paused !== true);
  }

  function selectedWindows() {
    return (state.data?.windows || []).filter(window => state.selected.has(window.id));
  }

  function metric(value) {
    if (value === null || value === undefined || value === '') return '—';
    const number = Number(value);
    return Number.isFinite(number) ? String(number) : '—';
  }

  function groupCadenceLabel(window) {
    if (!window || window.kind !== 'group') return '';
    const cooldown = Number(window.groupCooldown);
    const collected = Number(window.groupCollected);
    const hasCooldown = Number.isFinite(cooldown) && cooldown > 0;
    const hasCollected = Number.isFinite(collected) && collected > 0;
    if (!hasCooldown && !hasCollected) return '';
    const remaining = hasCooldown ? Math.max(0, Math.ceil(cooldown)) : 0;
    const parts = ['持续监看'];
    if (remaining) parts.push(remaining + (hasCollected ? ' 秒后合并判断' : ' 秒后恢复普通回复'));
    if (hasCollected) parts.push(metric(collected) + ' 条待合并');
    return parts.join(' · ');
  }

  const mediaFields = ['received', 'images', 'stickers', 'animated', 'stickerInputs', 'stickerDecisions', 'stickerSkips', 'stickerRecovered', 'stickerLearned', 'stickerHits', 'originals', 'vision', 'generated', 'edits', 'previews', 'actions', 'echoes', 'confirmed', 'unknown', 'visibleReferences', 'localImages', 'originalInputs', 'previewInputs', 'viewerOriginals', 'viewerAttempts', 'waitingPhotos', 'photoFollowups', 'rendering', 'pendingImages', 'waitingImages', 'imageTools', 'imageRequests', 'imageFailed', 'imageRechecks', 'lateImages'];
  const referenceKinds = { image: '图片', sticker: '贴图', animated: '动图' };

  function mediaInfo(window) {
    const source = window && window.media && typeof window.media === 'object' ? window.media : null;
    if (!source) return null;
    const result = Object.fromEntries(mediaFields.map(field => [field, metric(source[field] ?? 0)]));
    result.folderBound = source.folderBound === true;
    result.autoFolder = source.autoFolder === true;
    result.rwTemp = source.rwTemp === true;
    result.rwTempMatches = metric(source.rwTempMatches ?? 0);
    const reference = source.reference && typeof source.reference === 'object' && source.reference.id !== undefined && source.reference.id !== null
      ? { id: String(source.reference.id).slice(0, 240), kind: String(source.reference.kind || 'image').slice(0, 24), original: Boolean(source.reference.original) }
      : null;
    result.reference = reference;
    return result;
  }

  function pendingReference(window) {
    const media = mediaInfo(window);
    if (!media || !media.reference || media.reference.original) return null;
    return media.reference;
  }

  function canUploadReference(window) {
    return Boolean(window && state.data?.engine === 'studio' && !state.data.paused
      && state.selected.has(window.id) && state.serverSelected.has(window.id)
      && captureReady(window) && !window.readOnly
      && (!window.groupConsent || state.groupReplies.get(window.id)));
  }

  function mediaUploadKey(scope, eventId) { return `${scope}:${eventId}`; }

  function mediaStatus(scope, eventId) {
    return state.mediaUploads.get(mediaUploadKey(scope, eventId)) || null;
  }

  function validReferenceFile(file) {
    if (!file || typeof file.size !== 'number' || file.size <= 0 || file.size > 12 * 1024 * 1024) return false;
    const type = String(file.type || '').toLowerCase();
    const allowed = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif', 'image/bmp', 'image/x-ms-bmp']);
    if (allowed.has(type)) return true;
    if (type) return false;
    const name = String(file.name || '').toLowerCase();
    return /\.(png|jpe?g|webp|gif|bmp)$/.test(name);
  }

  function canSendLocalImage(window) {
    return Boolean(state.data?.paused !== true && canUploadReference(window) && window.media && window.media.canSend === true);
  }

  function validLocalImageFile(file) {
    if (!file || typeof file.size !== 'number' || file.size <= 0 || file.size > 12 * 1024 * 1024) return false;
    const type = String(file.type || '').toLowerCase();
    const allowed = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/webp']);
    if (allowed.has(type)) return true;
    if (type) return false;
    return /\.(png|jpe?g|webp)$/.test(String(file.name || '').toLowerCase());
  }

  function localImageStatus(scope) { return state.mediaSends.get(scope) || null; }

  function clearMediaSend(scope) {
    const pending = state.mediaSends.get(scope);
    if (pending) pending.file = null;
    state.mediaSends.delete(scope);
  }

  function clearMediaSends() {
    for (const scope of state.mediaSends.keys()) clearMediaSend(scope);
  }

  function reconcileMediaSends(next) {
    const windows = Array.isArray(next?.windows) ? next.windows : [];
    for (const scope of state.mediaSends.keys()) {
      const window = windows.find(item => item.id === scope);
      if (next?.paused === true || !canSendLocalImage(window)) clearMediaSend(scope);
    }
  }

  function scopeLabel(scope) {
    if (!scope || scope === '*') return '全局';
    const window = (state.data?.windows || []).find(item => item.id === scope || item.title === scope);
    return window?.title || '其他窗口';
  }

  function contextWindow() {
    const windows = state.data?.windows || [];
    const selected = windows.filter(window => state.selected.has(window.id) && window.selected !== false);
    if (state.libraryScope !== '*') return selected.find(window => window.id === state.libraryScope) || null;
    return selected[0] || null;
  }

  function contextMeta(window) {
    const value = window?.context && typeof window.context === 'object' ? window.context : {};
    return {
      count: Math.max(0, Number(value.count) || 0),
      openTasks: Math.max(0, Number(value.openTasks) || 0),
      updatedAt: Number(value.updatedAt) || 0,
    };
  }

  function contextSummary(window) {
    const meta = contextMeta(window);
    return meta.count ? `<span class="context-pip">原文 ${metric(meta.count)} 条</span>` : '';
  }

  function harnessTools() {
    const tools = Array.isArray(state.data?.harness?.tools) ? state.data.harness.tools : [];
    return tools.map(tool => String(tool || '').trim()).filter(Boolean);
  }

  function providerLabel(value) {
    const labels = { tool: '调用工具', reply: '已生成回复', skip: '选择不接话', wait: '等待参考图',
      provider_refusal: '接口明确拒绝', local_error: '本机处理失败', output_limit: '输出达到上限',
      incomplete: '结果不完整', empty_reply: '未返回文字', provider_error: '接口出错', tool_call_limit: '本轮工具次数用尽',
      billing_required: '接口余额不足', permission_denied: '接口权限不足', quota_rate: '接口限流',
      codex_unavailable: 'Codex CLI 不可用', codex_timeout: 'Codex CLI 超时', codex_limit: 'Codex 用量达到上限',
      codex_auth: 'Codex CLI 登录不可用', codex_output: 'Codex 输出未完成',
      stale: '任务已结束', timeout: '接口超时', network: '连接失败', tls: 'TLS 连接异常',
      recovering: '等待模型重连', window_limit: '已达本窗限额' };
    return labels[value] || String(value || '').slice(0, 32);
  }

  function toolLabel(tool) {
    const labels = { reply_to_group: '代回群聊', read_file: '读文件', search_file: '搜文件', search_knowledge: '搜知识', recall_context: '召回上下文', use_skill: '调用 Skill', verify_public: '核验公开事实', mario_portrait: '本人肖像', openlux_generate_image: 'OpenLux 生图', openlux_edit_image: 'OpenLux 改图' };
    return labels[String(tool || '').trim()] || String(tool || '').trim();
  }

  function ragWindow(card) {
    if (!card.scope) return { label: '未绑定', selected: false, known: false };
    const window = (state.data?.windows || []).find(item => item.id === card.scope);
    if (!window) return { label: '未绑定', selected: false, known: false };
    return { label: window.title || '未绑定', selected: window.selected === true, known: true };
  }

  function ragCardAvailable(card) {
    const target = ragWindow(card);
    return state.ragCatalog.available && Boolean(card.scope) && target.known && target.selected;
  }

  function ragStats() {
    const catalog = state.ragCatalog;
    const total = catalog.available ? catalog.cards.length : 0;
    const available = catalog.available ? catalog.cards.filter(ragCardAvailable).length : 0;
    return { total, available, manual: Number(state.data?.knowledge || 0), memories: Number(state.data?.memories || 0) };
  }

  function repositoryDateLabel(value) {
    const at = Date.parse(String(value || ''));
    if (!Number.isFinite(at)) return '未核验日期';
    return new Date(at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  function visibleRepositories() {
    const repositories = state.repositories.available ? state.repositories.repos : [];
    const term = state.librarySearch.toLowerCase();
    if (!term) return repositories;
    return repositories.filter(repo => [repo.name, repo.title, repo.description, ...(repo.aliases || []), repo.release?.title, repo.release?.summary, repo.commit?.title].filter(Boolean).join(' ').toLowerCase().includes(term));
  }

  function renderRepositories() {
    const panel = $('#publicReposPanel');
    if (!panel) return;
    const available = state.repositories.available;
    panel.classList.toggle('is-hidden', !available);
    if (!available) return;
    const visible = visibleRepositories();
    if (state.librarySearch) panel.open = visible.length > 0;
    const owner = state.repositories.owner || '公开仓库';
    const checked = state.repositories.checkedAt ? `核验于 ${repositoryDateLabel(state.repositories.checkedAt)}` : '已建立本机索引';
    const meta = $('#publicReposMeta');
    if (meta) meta.textContent = `${owner} · ${checked} · ${visible.length}/${state.repositories.repos.length} 个仓库`;
    const list = $('#publicReposList');
    if (!list) return;
    if (!visible.length) { list.innerHTML = '<div class="public-repos-empty">没有匹配的公开仓库</div>'; return; }
    list.innerHTML = visible.map(repo => {
      const release = repo.release;
      const commit = repo.commit;
      const version = release?.title?.match(/(?:^|[\s-])(?:v(\d+(?:\.\d+)*)|(\d+(?:\.\d+)+))(?=[\s-]|$)/i)?.slice(1).find(Boolean);
      const subtitle = release ? `发布${version ? ' v' + version : ''} · ${repositoryDateLabel(release.at)}` : '暂无发布记录';
      const summary = release ? `<strong>${esc(release.title)}</strong><p>${esc(release.summary)}</p>` : '';
      const commitText = commit ? `<p>提交 · ${esc(commit.title)}</p>` : '';
      const stamp = commit ? `提交于 ${repositoryDateLabel(commit.at)}` : (repo.pushedAt ? `推送于 ${repositoryDateLabel(repo.pushedAt)}` : '');
      return `<details class="public-repo-entry"><summary class="public-repo-row">
        <span class="library-type public-repo-icon" data-icon="library"></span>
        <span class="public-repo-main"><strong>${esc(repo.title)}</strong>
          <span class="public-repo-name">${esc(repo.name)}</span>
          <span class="public-repo-description">${esc(repo.description)}</span>
        </span>
        <span class="public-repo-meta"><span title="${subtitle}">${subtitle}</span><span>${stamp}</span></span>
        </summary><div class="public-repo-detail">${summary}${commitText}
          <p class="public-repo-url">${esc(repo.url)}</p>
          ${repo.verifiedAt ? `<span>核验于 ${repositoryDateLabel(repo.verifiedAt)}</span>` : ''}
        </div></details>`;
    }).join('');
    installIcons(list);
  }

  function visibleRagCards() {
    if (!state.ragCatalog.available) return [];
    const term = state.librarySearch.toLowerCase();
    return state.ragCatalog.cards.filter(card => {
      if (state.libraryScope !== '*' && card.scope !== state.libraryScope) return false;
      if (!term) return true;
      return `${card.title} ${card.category}`.toLowerCase().includes(term);
    });
  }

  function renderRagSummary() {
    const node = $('#ragSummary');
    if (!node) return;
    const stats = ragStats();
    node.classList.add('rag-summary');
    node.classList.toggle('is-error', !state.ragCatalog.available);
    node.classList.toggle('is-empty', state.ragCatalog.available && state.ragCatalog.cards.length === 0);
    if (!state.ragCatalog.available) {
      const message = state.ragCatalog.status === 'missing' ? '授权索引目录缺失' : state.ragCatalog.status === 'invalid' ? '授权索引目录格式无效' : '授权索引当前不可用';
      node.innerHTML = `<span class="rag-summary-state">${message}</span><span>当前仅展示手动笔记与动态记忆</span><span>手动笔记 <b>${stats.manual}</b> · 动态记忆 <b>${stats.memories}</b></span>`;
      return;
    }
    if (!state.ragCatalog.cards.length) {
      node.innerHTML = `<span class="rag-summary-state">授权索引为空</span><span>当前仅展示手动笔记与动态记忆</span><span>手动笔记 <b>${stats.manual}</b> · 动态记忆 <b>${stats.memories}</b></span>`;
      return;
    }
    node.innerHTML = `<span>授权索引 <b>${stats.total}</b></span><span>当前已选窗口可用 <b>${stats.available}</b></span><span>手动笔记 <b>${stats.manual}</b></span><span>动态记忆 <b>${stats.memories}</b></span><span class="rag-summary-note">未绑定或未选中的卡片不计入可用</span>`;
  }

  const roleSkillExamples = {
    '导演': ['先按导演意图拆镜头', '局部修改不破坏已确认部分'],
    '编剧': ['按人物与冲突推进场景', '保留对白节奏再补动作']
  };

  function renderRoleSkills() {
    const node = $('#roleSkills');
    if (!node) return;
    const skills = Array.isArray(state.data?.skills)
      ? state.data.skills.filter(skill => skill && roleSkillExamples[skill.role])
      : [];
    node.classList.toggle('is-hidden', skills.length === 0);
    if (!skills.length) { node.innerHTML = ''; return; }
    node.innerHTML = `<div class="role-skills-head"><div><span class="panel-kicker">ON-DEMAND SKILLS</span><strong>角色 Skill</strong></div><span>仅本轮按需读取</span></div><div class="role-skill-grid">${skills.map(skill => {
      const role = String(skill.role).slice(0, 12);
      const version = String(skill.version || '—').slice(0, 24);
      const files = Number(skill.files);
      const fileLabel = Number.isFinite(files) && files >= 0 ? `${Math.trunc(files)} 个文件` : '文件数未提供';
      const examples = roleSkillExamples[role] || [];
      return `<article class="role-skill-card"><div class="role-skill-title"><strong>${esc(role)}</strong><span>${esc(version)}</span></div><div class="role-skill-meta"><span>${fileLabel}</span><span>按需读取</span></div><div class="role-skill-examples"><span>${esc(examples[0] || '')}</span><span>${esc(examples[1] || '')}</span></div></article>`;
    }).join('')}</div>`;
  }

  function statusLevel(status) {
    const text = String(status || '');
    if (/已达上限|剩余预算不足|请先设置 OpenLux 每张预算|模型未返回文字|Grok 请求超时/.test(text)) return 'hold';
    if (/图片生成未完成|等待输入框空闲|正在复核原草稿|窗口未接收文字|等待窗口空闲|编辑焦点未确认|等待前台空闲|等待空闲|回显未确认|未确认|保留.*草稿|人工操作|目标被遮挡|窗口已移动|对话已变化|输入未核实|双帧预览失败|发送前核验|已停止本次发送|回复已过期|等待窗口恢复|采集已中断|等待捕获恢复|等待标题或文字核验|模型暂不可用|本次未生成回复/.test(text)) return 'hold';
    if (/本机回显已确认|已确认/.test(text)) return 'confirmed';
    return '';
  }

  function statusClass(status) {
    const level = statusLevel(status);
    return level === 'hold' ? 'is-hold' : level === 'confirmed' ? 'is-confirmed' : '';
  }

  function healthLabel(status) {
    const text = String(status || '');
    if (/编辑焦点未确认/.test(text)) return '编辑焦点未确认';
    if (/等待前台空闲/.test(text)) return '等待前台空闲';
    if (/等待空闲/.test(text)) return '等待空闲';
    if (/回显未确认|回显不确定/.test(text)) return '最近一次回显未确认';
    return text || '等待状态';
  }

  function recentEvent(event, now = Date.now() / 1000) {
    const at = Number(event?.at);
    return Number.isFinite(at) && at <= now + 1 && now - at <= 300;
  }

  function receiptLabel(receipt) {
    if (!receipt || !['CONFIRMED', 'UNKNOWN'].includes(String(receipt.phase))) return null;
    const confirmed = String(receipt.phase) === 'CONFIRMED';
    const late = receipt.late === true ? ' · 已补充复核' : '';
    return {
      text: `${confirmed ? '历史回显已确认' : '历史回显未确认'}${receipt.markdown ? ' · MD 文件' : receipt.image ? ' · 图片' : ''} · ${timeLabel(receipt.at)}${late}`,
      className: confirmed ? 'is-ok' : 'is-warn',
    };
  }

  const imageActionLabels = { draw: '生图', edit: '改图', reuse: '复用肖像', local: '本地图片' };
  const imageErrorLabels = {
    MODEL_UNAVAILABLE: 'IMG_MODEL_UNAVAILABLE', MODEL_TIMEOUT: 'IMG_MODEL_TIMEOUT', MODEL_ERROR: 'IMG_MODEL_ERROR',
    GENERATION_FAILED: 'IMG_GENERATION_FAILED', INVALID_REQUEST: 'IMG_INVALID_REQUEST', INVALID_REFERENCE: 'IMG_INVALID_REFERENCE',
    INVALID_OUTPUT: 'IMG_INVALID_OUTPUT', UPLOAD_FAILED: 'IMG_UPLOAD_FAILED', SEND_FAILED: 'IMG_SEND_FAILED',
    ECHO_UNCONFIRMED: 'IMG_ECHO_UNCONFIRMED', TIMEOUT: 'IMG_TIMEOUT', CANCELLED: 'IMG_CANCELLED', UNKNOWN: 'IMG_UNKNOWN',
    AUTH: 'IMG_AUTH', PERMISSION: 'IMG_PERMISSION', BALANCE: 'IMG_BALANCE', RATE_LIMIT: 'IMG_RATE_LIMIT',
    POLICY: 'IMG_POLICY', NETWORK: 'IMG_NETWORK', SERVICE: 'IMG_SERVICE', NOT_CONFIGURED: 'IMG_NOT_CONFIGURED'
  };

  function safeImageError(value) {
    const raw = String(value ?? '').trim().toUpperCase().replace(/[^A-Z0-9_]+/g, '_').replace(/^(?:IMAGE|IMG)_/, '');
    return raw ? (imageErrorLabels[raw] || 'IMG_UNKNOWN') : '';
  }

  const imageFailureStages = { grok: 'Grok 看图', openlux: 'OpenLux 图片模型', send: '图片发送' };
  const imageFailureCodes = new Set(['POLICY', 'INVALID_REQUEST', 'INVALID_REFERENCE', 'MODEL_TIMEOUT', 'MODEL_UNAVAILABLE', 'PROVIDER_REFUSAL', 'GENERATION_FAILED', 'INVALID_OUTPUT', 'UPLOAD_FAILED', 'SEND_FAILED', 'ECHO_UNCONFIRMED', 'TIMEOUT', 'CANCELLED', 'AUTH', 'PERMISSION', 'BALANCE', 'RATE_LIMIT', 'NETWORK', 'SERVICE', 'NOT_CONFIGURED', 'UNKNOWN']);
  const imageFailureFeedback = { pending: '排队中', confirmed: '微信已回显', unknown: '回显未确认', held: '未发出', none: '无发送回执' };
  const imageFailureActions = { edit: '原图编辑', draw: '从零生图' };

  function imageFailureInfo(window) {
    const source = window && window.media && typeof window.media === 'object' && window.media.lastImageFailure;
    if (!source || typeof source !== 'object') return null;
    const stage = String(source.stage || '').trim().toLowerCase();
    const action = String(source.action || '').trim().toLowerCase();
    const rawCode = String(source.code || '').trim().toUpperCase().replace(/[^A-Z0-9_]+/g, '_').replace(/^IMG_/, '');
    if (!imageFailureStages[stage] || !imageFailureActions[action]) return null;
    const httpValue = Number(source.http);
    const atValue = Number(source.at);
    const count = value => {
      const number = Number(value);
      return Number.isFinite(number) && number >= 0 ? Math.trunc(number) : 0;
    };
    return {
      stage,
      stageLabel: imageFailureStages[stage],
      action,
      actionLabel: imageFailureActions[action],
      code: imageFailureCodes.has(rawCode) ? rawCode : 'UNKNOWN',
      http: Number.isFinite(httpValue) && httpValue >= 100 && httpValue <= 599 ? Math.trunc(httpValue) : null,
      at: Number.isFinite(atValue) && atValue >= 0 ? atValue : null,
      attempts: count(source.attempts),
      clicks: count(source.clicks),
      feedback: Object.prototype.hasOwnProperty.call(imageFailureFeedback, source.feedback) ? source.feedback : 'none',
    };
  }

  function imageFailureMarkup(window) {
    const failure = imageFailureInfo(window);
    if (!failure) return '';
    const uncertain = failure.stage === 'send' && (failure.feedback === 'unknown' || failure.code === 'ECHO_UNCONFIRMED' || failure.code === 'UNKNOWN');
    const policyEdit = failure.stage === 'openlux' && failure.code === 'POLICY' && failure.action === 'edit';
    const headline = uncertain
      ? '图片发送回显未确认，未重发'
      : policyEdit
        ? 'OpenLux 拒绝本次原图编辑，未出图'
        : failure.stage === 'openlux'
          ? 'OpenLux 未完成本次图片请求'
          : failure.stage === 'grok' ? 'Grok 未完成本次图片请求' : '图片发送未完成';
    const noResult = failure.stage === 'openlux' && ['NETWORK', 'MODEL_TIMEOUT', 'INVALID_OUTPUT'].includes(failure.code);
    const output = failure.stage === 'send' ? '未确认' : noResult ? '未取得结果' : '未生成';
    const notice = failure.feedback === 'confirmed'
      ? (policyEdit ? '已在原对话发出换图提醒。' : '已在原对话说明情况。')
      : failure.feedback === 'pending' ? '正在排队发送反馈。'
      : failure.feedback === 'unknown' ? '反馈回显未确认，不重发。'
      : failure.feedback === 'held' ? '反馈未发出，原草稿已保留。'
      : '未自动重试。';
    const details = [
      `<span><b>反馈</b>${esc(imageFailureFeedback[failure.feedback])}</span>`,
      `<span><b>成图</b>${esc(output)}</span>`,
      `<span><b>阶段</b>${esc(failure.stageLabel)}</span>`,
      `<span><b>动作</b>${esc(failure.actionLabel)}</span>`,
      `<span><b>错误码</b>${esc(failure.code)}</span>`,
      failure.http === null ? '' : `<span><b>HTTP</b>${metric(failure.http)}</span>`,
      `<span><b>OpenLux 请求</b>${metric(failure.attempts)}</span>`,
      `<span><b>图片发送点击</b>${metric(failure.clicks)}</span>`,
      failure.at === null ? '' : `<span><b>时间</b>${esc(timeLabel(failure.at))}</span>`,
    ].filter(Boolean).join('');
    return `<div class="image-failure${uncertain ? ' is-uncertain' : ''}" role="status" aria-live="polite"><div class="image-failure-head"><strong>${esc(headline)}</strong><span>${uncertain ? '仅记录反馈，未发起重试。' : notice}</span></div><div class="image-failure-evidence">${details}</div></div>`;
  }

  function imageTurnMetadata(turn) {
    if (!turn || typeof turn !== 'object') return null;
    const action = imageActionLabels[String(turn.imageAction || '').trim().toLowerCase()] || '';
    const model = String(turn.imageModel ?? '').trim().slice(0, 48);
    const phase = String(turn.imagePhase ?? '').trim().slice(0, 48);
    const error = safeImageError(turn.imageError);
    const numberField = field => {
      const raw = turn[field];
      if (raw === null || raw === undefined || String(raw).trim() === '') return null;
      const value = Number(raw);
      return Number.isFinite(value) && value >= 0 ? metric(value) : null;
    };
    const imageMs = numberField('imageMs');
    const attempts = numberField('imageAttempts');
    const bytes = numberField('imageBytes');
    const previews = numberField('imagePreviews');
    const clicks = numberField('imageClicks');
    const echoes = numberField('imageEchoes');
    const fields = [];
    if (action) fields.push(['动作', action]);
    if (['openlux_generate_image', 'openlux_edit_image'].includes(turn.imageTool)) fields.push(['Grok 工具', esc(turn.imageTool)]);
    if (model) fields.push(['图片模型', model]);
    if (phase) fields.push(['模型阶段', phase]);
    if (error) fields.push(['错误码', error]);
    if (imageMs !== null) fields.push([turn.portraitReused ? '取图耗时' : '模型耗时', `${imageMs} ms`]);
    if (attempts !== null) fields.push(['模型尝试', attempts]);
    if (bytes !== null) fields.push(['结果字节', bytes]);
    if (previews !== null) fields.push(['预览帧', previews]);
    if (clicks !== null) fields.push(['鼠标点击', clicks]);
    if (echoes !== null) fields.push(['回显帧', echoes]);
    if (turn.imageEchoSource) fields.push(['回显依据', esc(turn.imageEchoSource)]);
    if (!fields.length) return null;
    const summary = [
      action ? `<span class="turn-summary-image-action">图片 <b>${esc(action)}</b></span>` : '',
      model ? `<span class="turn-summary-image-model">模型 <b>${esc(model)}</b></span>` : '',
      phase ? `<span class="turn-summary-image-phase">模型阶段 <b>${esc(phase)}</b></span>` : '',
      error ? `<span class="turn-summary-image-error">错误码 <b>${esc(error)}</b></span>` : '',
      imageMs !== null ? `<span>耗时 <b>${esc(imageMs)} ms</b></span>` : '',
      attempts !== null ? `<span>尝试 <b>${esc(attempts)}</b></span>` : '',
      bytes !== null ? `<span>结果 <b>${esc(bytes)} B</b></span>` : '',
      previews !== null ? `<span>预览帧 <b>${esc(previews)}</b></span>` : '',
      clicks !== null ? `<span>鼠标点击 <b>${esc(clicks)}</b></span>` : '',
      echoes !== null ? `<span>回显帧 <b>${esc(echoes)}</b></span>` : '',
    ].filter(Boolean).join('');
    return { fields, summary: `<span class="turn-summary-image">${summary}</span>` };
  }

  function turnSummary(window) {
    const turn = window && turnObject(window.turn);
    if (!turn) return '';
    const role = String(turn.role || '').trim() || (turn.writingTask ? '文字创作' : '普通聊天');
    const phase = String(turn.phase || '').trim() || '处理中';
    const validation = String(turn.validation || '').trim();
    const hasClicks = turn.clicks !== undefined && turn.clicks !== null && String(turn.clicks).trim() !== '';
    const actionCount = hasClicks ? Number(turn.clicks) : NaN;
    const delivery = String(turn.delivery || '').trim().toLowerCase();
    const fileBytes = Number(turn.fileBytes);
    const fileEchoes = Number(turn.fileEchoes);
    const copies = Number(turn.fullCopies);
    const draft = window.hasWork === true;
    const image = imageTurnMetadata(turn);
    const outcome = /未确认|回显不确定/.test(phase) ? ' is-unconfirmed' : '';
    const pieces = [
      `<span>角色 <b>${esc(role.slice(0, 24))}</b></span>`,
      `<span class="turn-summary-phase${outcome}">${esc(phase.slice(0, 48))}</span>`,
    ];
    const toolNames = Array.isArray(turn.toolNames) ? turn.toolNames.map(value => String(value || '').trim()).filter(Boolean).slice(0, 4) : [];
    if (toolNames.length) pieces.push(`<span class="turn-summary-tools">工具 <b>${esc(toolNames.map(toolLabel).join(' · '))}</b></span>`);
    if (turn.githubChecked) pieces.push(`<span>GitHub <b>${turn.githubVerified ? '已核验 ' + metric(turn.githubVerified) + ' 库' : '未核实'}</b></span>`);
    if (Number(turn.groupBatchSize) > 1) pieces.push('<span>合并判定 <b>' + metric(turn.groupBatchSize) + ' 条消息</b></span>');
    if (turn.contextHits !== undefined && turn.contextHits !== null) pieces.push(`<span>上下文命中 <b>${metric(turn.contextHits)}</b></span>`);
    if (turn.providerStatus) pieces.push(`<span>模型状态 <b>${esc(providerLabel(turn.providerStatus))}</b></span>`);
    if (turn.modelRoute === 'codex' || turn.routeModel === 'Codex CLI') pieces.push('<span class="turn-summary-codex">Codex CLI 接管</span>');
    if (turn.transferStatus) pieces.push(`<span>代回群聊 <b>${esc(String(turn.transferStatus).slice(0, 42))}</b></span>`);
    if (validation) pieces.push(`<span>校验 <b>${esc(validation.slice(0, 24))}</b></span>`);
    if (delivery === 'markdown') pieces.push('<span class="turn-summary-delivery">Markdown 文件</span>');
    if (Number.isFinite(fileBytes) && fileBytes >= 0) pieces.push(`<span>文件字节 <b>${metric(fileBytes)} B</b></span>`);
    if (Number.isFinite(actionCount)) pieces.push(`<span>发送点击 <b>${metric(actionCount)}</b></span>`);
    if (Number.isFinite(fileEchoes) && fileEchoes >= 0) pieces.push(`<span>文件回显帧 <b>${metric(fileEchoes)}</b></span>`);
    if (Number.isFinite(copies) && copies > 0) pieces.push(`<span>全文核对 <b>${metric(copies)}</b></span>`);
    if (turn.editorSource) pieces.push(`<span>输入方式 <b>${esc(editorSourceLabel(turn.editorSource))}</b></span>`);
    if (draft) pieces.push('<span class="turn-summary-draft">可复制成稿</span>');
    if (image) pieces.push(image.summary);
    const latency = latencyInfo(turn);
    if (latency.total !== null) pieces.push(`<span class="turn-summary-latency">总耗时 <b>${metric(latency.total)} ms</b></span>`);
    return `<div class="turn-summary" aria-label="本轮状态">${pieces.join('')}</div>`;
  }

  function turnObject(turn) {
    if (!turn || typeof turn !== 'object') return null;
    return Object.values(turn).some(value => value !== null && value !== undefined && String(value).trim() !== '') ? turn : null;
  }

  function initials(title) {
    const chars = [...String(title || '?').trim()];
    return chars.slice(0, chars.length > 2 ? 2 : 1).join('') || '?';
  }

  function effectiveKind(window) {
    return window.kind === 'unknown' ? (state.kinds[window.id] || '') : window.kind;
  }

  const imageServiceStates = { checking: '检查中', available: '可用', unavailable: '不可用' };

  function renderImageService(service) {
    const row = $('#imageServiceLine');
    if (!row) return;
    const data = service && typeof service === 'object' ? service : {};
    const rawState = String(data.state || '').trim().toLowerCase();
    const knownState = Object.prototype.hasOwnProperty.call(imageServiceStates, rawState);
    const status = state.imageCheckBusy ? 'checking' : knownState ? rawState : 'checking';
    const fallback = imageServiceStates[status];
    const label = state.imageCheckBusy ? '检查中' : String(data.label || fallback).trim().slice(0, 48) || fallback;
    const provider = String(data.provider || 'OPENLUX').trim().slice(0, 32) || 'OPENLUX';
    const model = String(data.model || 'gpt-image-2.6-flare').trim().slice(0, 64) || 'gpt-image-2.6-flare';
    row.classList.remove('is-checking', 'is-available', 'is-unavailable');
    row.classList.add(`is-${status}`);
    const stateNode = $('#imageServiceState', row);
    if (stateNode) stateNode.textContent = label;
    row.title = `${provider} · ${model}`;
    row.setAttribute('aria-label', `Image 2.6 · ${label} · ${provider} · ${model}`);
    row.setAttribute('aria-busy', state.imageCheckBusy ? 'true' : 'false');
    row.disabled = state.imageCheckBusy || rawState === 'checking';
  }

  function renderGrokService(service) {
    const stateNode = $('#providerState');
    if (!stateNode) return;
    const row = stateNode.closest('.provider-line');
    if (!row) return;
    const data = service && typeof service === 'object' ? service : {};
    const rawState = String(data.state || '').trim().toLowerCase();
    const status = ['checking', 'available', 'unavailable', 'configured'].includes(rawState) ? rawState : 'configured';
    const fallback = {
      checking: 'Grok API 检查中',
      available: 'Grok API 可用',
      unavailable: 'Grok API 未连接',
      configured: 'Grok API 配置'
    }[status];
    const code = String(data.code || '').trim().slice(0, 32);
    const label = String(data.label || '').trim().slice(0, 64) || fallback;
    stateNode.textContent = label;
    row.classList.remove('is-checking', 'is-available', 'is-unavailable', 'is-configured');
    row.classList.add(`is-${status}`);
    row.title = code ? `${label} · ${providerLabel(code)}` : label;
    row.setAttribute('aria-label', label);
  }

  function renderPortrait(portrait) {
    const node = $('#portraitState');
    if (!node) return;
    const data = portrait && typeof portrait === 'object' ? portrait : {};
    if (data.bound === true) {
      const width = Number(data.width);
      const height = Number(data.height);
      const bytes = Number(data.bytes);
      const size = Number.isFinite(width) && Number.isFinite(height) ? `${Math.round(width)}×${Math.round(height)}` : '';
      const weight = Number.isFinite(bytes) && bytes > 0 ? `${bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB'}` : '';
      node.textContent = `本人原图已绑定${size ? ' · ' + size : ''}${weight ? ' · ' + weight : ''} · 可复用 ${Number(data.reusable) || 0} 张`;
      node.classList.add('is-bound');
      node.classList.remove('is-missing', 'is-pending');
    } else {
      node.textContent = data.error ? String(data.error).slice(0, 80) : '待绑定本人原图';
      node.classList.add('is-missing');
      node.classList.remove('is-bound', 'is-pending');
    }
  }

  function renderRouting(routing) {
    const data = routing && typeof routing === 'object' ? routing : {};
    const mode = data.mode === 'auto' ? 'auto' : 'main';
    const select = $('#modelRouteMode');
    if (select && !select.disabled && select.value !== mode) select.value = mode;
    const node = $('#routingState');
    if (!node) return;
    const fast = String(data.fast || 'grok-4.3');
    const main = String(data.main || 'grok-4.7');
    node.textContent = mode === 'main' ? `固定 ${main}` : `自动 · 轻量 ${fast} · 复杂 ${main}`;
  }

  function renderCodexFallback(data) {
    const control = $('#codexFallbackControl');
    const input = $('#codexFallbackToggle');
    const copy = $('#codexFallbackCopy');
    const status = $('#codexFallbackStatus');
    if (!control || !input || !copy || !status) return;
    const installed = data?.codexInstalled === true;
    const enabled = state.codexFallback === true;
    input.checked = enabled;
    input.disabled = state.codexFallbackBusy || (!installed && !enabled);
    control.dataset.enabled = String(enabled);
    control.dataset.installed = String(installed);
    copy.textContent = installed
      ? 'Grok 余额或权限不足时，允许本机 Codex CLI 接管本轮。对话、知识和参考图会发给 OpenAI，使用 Codex 账号额度；图片生成仍走 OpenLux。'
      : '未找到 Codex CLI。安装或登录不会由此开关代办。';
    status.textContent = state.codexFallbackBusy ? '保存中…' : !installed ? '未安装' : enabled ? '已开启接管' : '仅用 Grok';
    control.setAttribute('aria-label', installed ? 'Codex CLI 备用接管' : '未找到 Codex CLI');
  }

  async function saveCodexFallback(input) {
    if (!input || state.codexFallbackBusy || (state.data?.codexInstalled !== true && input.checked)) return;
    const previous = state.codexFallback === true;
    state.codexFallback = input.checked === true;
    state.codexFallbackBusy = true;
    renderCodexFallback(state.data);
    try {
      const result = await post('codex-fallback', { enabled: state.codexFallback });
      if (!result || result.ok !== true || typeof result.codexFallback !== 'boolean') throw new Error('返回状态无效');
      state.codexFallback = result.codexFallback;
      showToast(state.codexFallback ? 'Codex CLI 备用接管已开启' : 'Codex CLI 备用接管已关闭');
      await loadState();
    } catch (error) {
      state.codexFallback = previous;
      showToast(`Codex CLI 开关保存失败：${error.message}`, true);
    } finally {
      state.codexFallbackBusy = false;
      renderCodexFallback(state.data);
    }
  }

  function localDay(offset = 0) {
    const date = new Date();
    date.setHours(12, 0, 0, 0);
    date.setDate(date.getDate() + Number(offset || 0));
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  }

  function usageDayLabel(value) {
    const text = String(value || '');
    const date = new Date(`${text}T12:00:00`);
    if (!Number.isFinite(date.getTime())) return text || '本机日期';
    return date.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'short' });
  }

  function usageNumber(value, digits = 0) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    return number.toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: digits });
  }

  function usageUsd(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    return '$' + number.toLocaleString('en-US', { minimumFractionDigits: 4, maximumFractionDigits: number < .0001 ? 10 : 6 });
  }

  function usageMetric(item, amount, missing, format = usageNumber) {
    const finished = (item.calls || 0) - (item.pending || 0);
    if (finished <= 0 && item.pending) return '在途';
    if (finished > 0 && item[missing] >= finished) return '—';
    return format(item[amount] || 0);
  }

  function usageCost(item) {
    const cost = usageMetric(item, 'usd', 'unknownCost', usageUsd);
    return (item.estimatedCalls ? '≈' : '') + cost + (item.unknownCost && cost !== '—' ? '*' : '');
  }

  function usageProviderStats(item, name) {
    const calls = item.calls || 0;
    const notes = [];
    if (name === 'codex') {
      const tokens = usageMetric(item, 'tokens', 'unknownTokens');
      const turns = item.turns ? ` · ${usageNumber(item.turns)} 轮` : '';
      const pending = item.pending ? ` · 在途 ${usageNumber(item.pending)}` : '';
      return `<div class="usage-provider usage-provider-codex" data-provider="codex">
        <div class="usage-provider-head"><strong>Codex CLI</strong><span>${usageNumber(calls)} 次请求${turns}${pending}</span></div>
        <div class="usage-stat-grid usage-stat-grid-codex"><div><span>Token</span><b>${tokens}</b></div></div>
      </div>`;
    }
    if (item.unknownTokens) notes.push(`${usageNumber(item.unknownTokens)} 次未返回 Token`);
    if (item.unknownCost) notes.push(`${usageNumber(item.unknownCost)} 次未返回金额`);
    if (item.estimatedCalls) notes.push(`含 ${usageNumber(item.estimatedCalls)} 次估算，共 ${usageUsd(item.estimatedUsd)}`);
    const label = name === 'grok' ? 'Grok' : 'OpenLux';
    const unit = name === 'grok' ? (item.turns ? ` · ${usageNumber(item.turns)} 轮` : '') : ` · 提交 ${usageNumber(item.images || 0)} 张`;
    const pending = item.pending ? ` · 在途 ${usageNumber(item.pending)}` : '';
    return `<div class="usage-provider" data-provider="${name}">
      <div class="usage-provider-head"><strong>${label}</strong><span>${usageNumber(calls)} 次请求${unit}${pending}</span></div>
      <div class="usage-stat-grid">
        <div><span>Token</span><b>${usageMetric(item, 'tokens', 'unknownTokens')}</b></div>
        <div><span>费用 · USD</span><b title="已知金额 ${usageUsd(item.usd)}">${usageCost(item)}</b></div>
      </div>
      <div class="usage-parts"><span>输入 ${usageMetric(item, 'inputTokens', 'missingInput')}</span><span>输出 ${usageMetric(item, 'outputTokens', 'missingOutput')}</span><span>缓存 ${usageMetric(item, 'cachedTokens', 'missingCache')}</span></div>
      ${notes.length ? `<div class="usage-provider-note">${notes.join(' · ')}</div>` : ''}
    </div>`;
  }

  function usageBreakdownRow(w, legacy = false) {
    const g = w.grok || {}, o = w.openlux || {};
    const title = legacy ? '历史未分窗' : w.title;
    const action = legacy ? '' : `<button type="button" data-usage-jump="${esc(w.id)}" aria-label="${esc(w.title)} 明细与限额">明细与限额 ›</button>`;
    return `<tr><th scope="row" title="${esc(title)}">${esc(title)}</th>
      <td>${usageMetric(g, 'tokens', 'unknownTokens')}</td><td>${usageCost(g)}</td>
      <td>${usageMetric(o, 'tokens', 'unknownTokens')}</td><td>${usageNumber(o.images || 0)}</td><td>${usageCost(o)}</td><td>${action}</td></tr>`;
  }

  function usageLimitSummary(w) {
    const limits = w.limits || {}, q = w.quota || {};
    const enabled = Object.keys(limits).some(key => key !== 'imageUnitUsd' && limits[key] > 0);
    const blocked = Array.isArray(q.blocked) ? q.blocked : [];
    const reset = q.resetIn > 0 ? new Date(Date.now() + q.resetIn * 1000).toLocaleTimeString('zh-CN', {hour12:false}) : '';
    const label = blocked.length ? blocked.join(' · ') : enabled ? '限额内' : '未启用限额';
    const amount = q.reservedUsd ? ` · 已预留 ${usageUsd(q.reservedUsd)}` : '';
    const current = (v, max) => `${usageNumber(v || 0)}${max ? ' / ' + usageNumber(max) : ''}`;
    return `<div class="usage-quota ${blocked.length ? 'is-blocked' : ''}">
      <span>近 60 秒　${current(q.chatMinute, limits.chatPerMinute)} 轮　${current(q.imagesMinute, limits.imagesPerMinute)} 张</span>
      <span>今日　${current(q.imagesDay, limits.imagesPerDay)} 张　已计 ${usageUsd(q.spentUsd || 0)}${limits.dailyUsd ? ' / ' + usageUsd(limits.dailyUsd) : ''}${amount}</span>
      <strong>${esc(label)}</strong>${reset ? `<small>下一次额度释放 ${esc(reset)}</small>` : ''}
    </div>`;
  }

  function usageLimitForm(w) {
    const limits = w.limits || {}, scope = w.id;
    const draft = state.usageDrafts.get(scope) || {};
    const field = (key, label, money = false) => {
      const value = draft[key] ?? (limits[key] || '');
      return `<label><span>${label}</span><input type="number" min="0" step="${money ? 'any' : '1'}" inputmode="${money ? 'decimal' : 'numeric'}" data-limit-field="${key}" value="${esc(value)}" placeholder="${key === 'imageUnitUsd' ? '未设置' : '不限'}"></label>`;
    };
    return `<form class="usage-limit-form" data-usage-limit-form data-usage-scope="${esc(scope)}">
      <div class="usage-limit-head"><span>当前限额</span><small>保存后立即生效，空白或 0 表示不限</small></div>
      <div class="usage-limit-grid">
        ${field('chatPerMinute', 'Grok 每分钟轮数')}${field('imagesPerMinute', '生图每分钟张数')}${field('imagesPerDay', '生图每天张数')}${field('imageUnitUsd', 'OpenLux 每张预算 · USD', true)}
        ${field('dailyUsd', '每天合计 · USD', true)}${field('grokDailyUsd', 'Grok 每天 · USD', true)}${field('openluxDailyUsd', 'OpenLux 每天 · USD', true)}
      </div>
      <div class="usage-limit-note">Grok 按返回金额累计，最后一笔可能超额。设置合计或 OpenLux 金额上限时，须填每张预算才能生图。接口未返回金额时，按该预算估算。</div>
      <div class="usage-limit-actions"><span class="usage-limit-feedback" role="status" data-usage-limit-feedback>${esc(state.usageFeedback.get(scope) || '')}</span><button class="outline-button usage-limit-reset" type="button" data-usage-limit-reset>重置为不限</button><button class="primary-button small" type="submit">保存限额</button></div>
    </form>`;
  }

  function usageWindowStats(w) {
    const codex = w.codex && (w.codex.calls || w.codex.tokens || w.codex.pending) ? usageProviderStats(w.codex, 'codex') : '';
    return `<div class="usage-window-head"><div><span class="panel-kicker">${esc(kindLabel(w.kind))}</span><h3>${esc(w.title)}</h3></div><span class="usage-window-id">${w.selected ? '已选中' : '未选中'}</span></div>
      <div class="usage-provider-grid">${usageProviderStats(w.grok, 'grok')}${usageProviderStats(w.openlux, 'openlux')}${codex}</div>
      ${usageLimitSummary(w)}`;
  }

  function renderUsage(data) {
    const today = state.data?.usageDay || localDay();
    state.usageDate = data.date;
    $('#usageDate').max = today;
    $('#usageDate').value = data.date;
    $('#usageDayLabel').textContent = data.date === today ? '今天 · ' + usageDayLabel(today) : usageDayLabel(data.date);
    $('#usageNextDay').disabled = $('#usageTodayButton').disabled = data.date >= today;
    $('#usageStartedOn').textContent = data.startedOn ? '分窗统计始于 ' + data.startedOn : '';
    const codexTotals = data.totals.codex && (data.totals.codex.calls || data.totals.codex.tokens || data.totals.codex.pending)
      ? usageProviderStats(data.totals.codex, 'codex') : '';
    $('#usageTotals').innerHTML = usageProviderStats(data.totals.grok, 'grok') + usageProviderStats(data.totals.openlux, 'openlux') + codexTotals;
    const windows = data.windows || [];
    $('#usageBreakdown').innerHTML = windows.map(w => usageBreakdownRow(w)).join('');
    const old = data.unattributed || {};
    const legacyCount = (old.grok?.calls || 0) + (old.openlux?.calls || 0);
    $('#usageUnattributed').classList.toggle('is-hidden', !legacyCount);
    $('#usageUnattributed').innerHTML = legacyCount ? usageBreakdownRow(old, true) : '';
    const notes = [];
    if (legacyCount) notes.push(`${usageNumber(legacyCount)} 次未分窗请求只计入当天总量。`);
    if (data.startedOn && data.date <= data.startedOn) notes.push('启用分窗统计前的 OpenLux 费用无记录。');
    if (Object.values(data.totals).some(p => p.unknownCost || p.unknownTokens || p.estimatedCalls)) notes.push('— 表示未提供，≈ 含估算，* 仅含已知金额。');
    $('#usageHistoryNote').textContent = notes.join(' ');
    $('#usageHistoryNote').classList.toggle('is-hidden', !notes.length);
    $('#usageReportWarning').textContent = data.warning ? '本地账本提示　' + data.warning : '';
    $('#usageReportWarning').classList.toggle('is-hidden', !data.warning);
    $('#usageError').classList.add('is-hidden');
    const list = $('#usageWindowList');
    const cards = $$('.usage-window', list);
    // Keep the original form elements while new charges arrive, including focus and unfinished numbers.
    if (cards.length === windows.length && cards.every((card, i) => card.dataset.usageWindow === windows[i].id)) {
      cards.forEach((card, i) => {
        const w = windows[i];
        $('.usage-window-stats', card).innerHTML = usageWindowStats(w);
        card.classList.toggle('is-focused', w.id === state.usageScope);
        if (!state.usageDrafts.has(w.id)) {
          $$('[data-limit-field]', card).forEach(input => {
            const next = String(w.limits?.[input.dataset.limitField] || '');
            if (input !== document.activeElement && input.value !== next) input.value = next;
          });
        }
      });
    } else {
      list.innerHTML = windows.map(w => `<article class="usage-window ${w.id === state.usageScope ? 'is-focused' : ''}" data-usage-window="${esc(w.id)}">
        <div class="usage-window-stats">${usageWindowStats(w)}</div>${usageLimitForm(w)}</article>`).join('');
    }
    $('#usageEmpty').classList.toggle('is-hidden', windows.length > 0);
  }

  let usageRequest = 0;
  async function loadUsage({ date = state.usageDate || state.data?.usageDay || localDay(), force = false } = {}) {
    if (!force && state.usageData?.date === date && state.usageApiVersion === state.data?.usageVersion) {
      renderUsage(state.usageData);
      return;
    }
    const requestId = ++usageRequest;
    const version = state.data?.usageVersion;
    try {
      const result = await request(`usage?date=${encodeURIComponent(date)}`);
      if (requestId !== usageRequest) return;
      state.usageData = result;
      state.usageApiVersion = result.version ?? version;
      renderUsage(result);
    } catch (error) {
      if (requestId !== usageRequest) return;
      $('#usageError').textContent = error.message;
      $('#usageError').classList.remove('is-hidden');
      showToast(error.message, true);
    }
  }

  function markUsageDraft(form, note = '尚未保存') {
    const scope = form.dataset.usageScope;
    const draft = Object.fromEntries($$('[data-limit-field]', form).map(input => [input.dataset.limitField, input.value]));
    state.usageDrafts.set(scope, draft);
    state.usageFeedback.set(scope, note);
    $('[data-usage-limit-feedback]', form).textContent = note;
  }

  async function saveUsageLimits(form) {
    const scope = form.dataset.usageScope;
    if (!scope || !form.reportValidity()) return;
    const inputs = $$('[data-limit-field]', form);
    const limits = Object.fromEntries(inputs.map(input => [input.dataset.limitField, Number(input.value)]));
    const feedback = $('[data-usage-limit-feedback]', form);
    const controls = $$('input, button', form);
    controls.forEach(control => { control.disabled = true; });
    feedback.textContent = '保存中…';
    try {
      const result = await post('limits', { scope, limits });
      const target = state.usageData?.windows.find(w => w.id === scope);
      if (target) target.limits = result.limits;
      state.usageDrafts.delete(scope);
      state.usageFeedback.set(scope, '已保存');
      feedback.textContent = '已保存';
      showToast('本窗限额已保存');
      await loadUsage({ force: true });
    } catch (error) {
      feedback.textContent = '保存失败';
      state.usageFeedback.set(scope, '保存失败');
      showToast(error.message, true);
    } finally {
      controls.forEach(control => { control.disabled = false; });
    }
  }

  async function focusUsageWindow(scope) {
    state.usageScope = scope;
    await switchView('usage');
    const target = $(`[data-usage-window="${CSS.escape(scope)}"]`);
    target?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  function syncUsageVersion(next, previous, scopesChanged) {
    const today = next.usageDay;
    const midnight = today && previous?.usageDay && previous.usageDay !== today;
    if (midnight && state.usageDate === previous.usageDay) state.usageDate = today;
    if (scopesChanged) state.usageApiVersion = null;
    if ($('#view-usage').classList.contains('is-visible') &&
        (scopesChanged || midnight || (next.usageVersion !== previous?.usageVersion && state.usageApiVersion !== next.usageVersion))) {
      loadUsage({ force: true });
    }
  }

  function syncState(next) {
    if (!next || typeof next !== 'object') return;
    const previous = state.data;
    const catalogChanged = state.displayedCatalog !== state.ragCatalog;
    const previousWindows = previous?.windows || [];
    const windows = next.windows || [];
    const scopesChanged = windows.length !== previousWindows.length || windows.some((w, i) => {
      const prior = previousWindows[i];
      return w.id !== prior.id || w.title !== prior.title || w.selected !== prior.selected;
    });
    const oldSelected = new Set(state.selected);
    const changedLibrary = !state.data || next.knowledge !== state.data.knowledge || next.memories !== state.data.memories;
    state.data = next;
    if (!state.groupCooldownBusy && typeof next.groupCooldown === 'boolean' && (!previous || state.groupCooldown !== next.groupCooldown)) {
      state.groupCooldown = next.groupCooldown;
      renderGroupCooldown();
    }
    if (!state.packetBusy && typeof next.autoOpenPackets === 'boolean' && (!previous || state.autoOpenPackets !== next.autoOpenPackets)) {
      state.autoOpenPackets = next.autoOpenPackets;
      renderPacketControl();
    }
    if (!state.codexFallbackBusy && typeof next.codexFallback === 'boolean' && (!previous || state.codexFallback !== next.codexFallback)) {
      state.codexFallback = next.codexFallback;
    }
    renderCodexFallback(next);
    syncUsageVersion(next, previous, scopesChanged);
    if (!state.selectionDirty) state.groupReplies = new Map((next.windows || []).filter(w => w.groupConsent).map(w => [w.id, w.selected && !w.readOnly]));
    if (changedLibrary && $('#view-library').classList.contains('is-visible')) loadLibrary();
    const serverSelected = new Set((next.windows || []).filter(w => w.selected).map(w => w.id));
    state.serverSelected = new Set(serverSelected);
    state.selected = state.selectionDirty ? new Set([...oldSelected].filter(id => (next.windows || []).some(w => w.id === id))) : serverSelected;
    state.kinds = { ...state.kinds, ...Object.fromEntries((next.windows || []).filter(w => w.kind !== 'unknown').map(w => [w.id, w.kind])) };
    reconcileMediaSends(next);
    $('#sideModel').textContent = next.model ? String(next.model) : '未配置模型';
    renderGrokService(next.grokService);
    renderImageService(next.imageService);
    renderPortrait(next.portrait);
    renderRouting(next.routing);
    $('#idleSwitch').checked = next.idleSwitch === true;
    $('.idle-option').classList.toggle('is-hold', next.idleSwitch === true);
    const focusPolicy = $('#focusPolicy');
    if (focusPolicy) focusPolicy.textContent = next.directedInput ? '窗口独立核验 · 不主动切换前台' : next.idleSwitch === true ? '当前允许切前台，应用选择后关闭' : '仅在目标已位于前台时发送';
    if (!state.adaptiveDirty) $('#adaptiveToggle').checked = next.adaptive === true;
    const persona = $('#personaInput');
    const savedPersona = typeof next.persona === 'string' ? next.persona : '';
    if (!state.personaDirty && document.activeElement !== persona && persona.value !== savedPersona) {
      persona.value = savedPersona;
      updatePersonaCount();
    } else if (!previous) updatePersonaCount();
    renderHealth();
    renderTakeoverNote();
    const focused = document.activeElement;
    const editingWindow = focused && focused.matches('input, select') && focused.closest('#windowGrid');
    if (!editingWindow && !state.mediaDrag && !state.windowInteraction) renderWindowList();
    updateCaptureCounters();
    if (!previous || JSON.stringify(previous.events?.slice(0, 6)) !== JSON.stringify(next.events?.slice(0, 6))) renderActivity();
    renderMetrics();
    if (changedLibrary || catalogChanged || scopesChanged) renderRagSummary();
    if (!previous || JSON.stringify(previous.skills) !== JSON.stringify(next.skills)) renderRoleSkills();
    state.displayedCatalog = state.ragCatalog;
    if ($('#view-library').classList.contains('is-visible') && state.contextVersion !== contextVersion()) loadContext();
    if (!changedLibrary && (scopesChanged || catalogChanged) && $('#view-library').classList.contains('is-visible')) renderLibrary();
  }

  function renderHealth() {
    const data = state.data || {};
    const badge = $('#healthBadge');
    const healthy = data.healthy === true;
    const selected = selectedWindows();
    const waiting = selected.some(window => !captureReady(window));
    const activeHold = selected.find(window => captureReady(window) && statusLevel(window.status) === 'hold');
    const lastResult = (data.events || []).find(e => recentEvent(e) && ['hold','confirmed'].includes(statusLevel(e.status)));
    const recentHold = lastResult && statusLevel(lastResult.status) === 'hold' ? lastResult : null;
    let text = '请查看窗口状态';
    let level = 'off';
    if (data.paused) {
      text = data.engine === 'legacy' ? '发送已暂停' : '监听已暂停';
      level = 'paused';
    } else if (waiting) {
      text = selected.some(captureReady) ? '部分窗口已连接' : '等待微信独立窗口';
      level = 'off';
    } else if (!healthy) {
      text = selected.length ? '本机连接异常' : '请查看窗口状态';
      level = 'off';
    } else if (activeHold) {
      text = healthLabel(activeHold.status);
      level = 'hold';
    } else if (recentHold) {
      text = `最近 · ${healthLabel(recentHold.status)}`;
      level = 'hold';
    } else if (data.engine === 'studio' && !selected.length) {
      text = '等待选择';
      level = 'paused';
    } else {
      text = data.engine === 'legacy' ? '旧服务监听中' : '监听中';
      level = 'ok';
    }
    badge.classList.toggle('is-off', level === 'off');
    badge.classList.toggle('is-paused', level === 'paused');
    badge.classList.toggle('is-hold', level === 'hold');
    badge.classList.toggle('is-ok', level === 'ok');
    $('#healthText').textContent = text;
    const pauseLabel = data.engine === 'legacy' ? '暂停发送' : '暂停监听';
    $('#pauseLabel').textContent = data.paused ? (data.engine === 'legacy' ? '继续发送' : '继续监听') : pauseLabel;
    const pauseIcon = $('#pauseBtn [data-icon]');
    const icon = data.paused ? 'play' : 'pause';
    if (pauseIcon.dataset.icon !== icon) {
      pauseIcon.dataset.icon = icon;
      pauseIcon.innerHTML = icons[icon];
    }
    $('#pauseBtn').setAttribute('aria-label', data.paused ? `继续${data.engine === 'legacy' ? '发送' : '监听'}` : pauseLabel);
  }

  function renderTakeoverNote() {
    const data = state.data || {};
    const selected = selectedWindows();
    const waiting = selected.some(window => !captureReady(window));
    const heading = $('#takeoverHeading');
    const copy = $('#takeoverCopy');
    const status = $('#engineLabel');
    if (!heading || !copy || !status) return;
    $('#takeoverNote').dataset.waiting = String(waiting || data.paused || !selected.length || data.healthy !== true);
    if (data.paused) {
      heading.textContent = '监听已暂停';
      copy.textContent = '保留当前勾选，继续后只处理新消息。';
      status.textContent = '监听已暂停';
    } else if (!selected.length) {
      heading.textContent = '等待选择窗口';
      copy.textContent = '选择微信独立窗口，应用后开始处理新消息。';
      status.textContent = '等待选择';
    } else if (waiting) {
      const connected = selected.filter(captureReady).length;
      heading.textContent = connected ? '部分窗口已连接' : '等待微信独立窗口';
      copy.textContent = `已保留 ${selected.length} 个勾选，窗口恢复后只处理新消息。`;
      status.textContent = connected ? String(connected) + ' 个监听中' : '等待连接';
    } else if (data.healthy !== true) {
      heading.textContent = '本机连接异常';
      copy.textContent = '正在检查本机服务与窗口连接。';
      status.textContent = '连接异常';
    } else {
      heading.textContent = '监听就绪';
      copy.textContent = '仅处理新消息，发送前核对原窗口和完整草稿。';
      status.textContent = '监听中';
    }
  }

  function renderGroupCooldown() {
    const input = $('#groupCooldownToggle');
    const control = $('#groupCooldownControl');
    const copy = $('#groupCooldownCopy');
    const status = $('#groupCooldownStatus');
    if (!input || !control || !copy || !status) return;
    const enabled = state.groupCooldown === true;
    input.checked = enabled;
    input.disabled = state.groupCooldownBusy;
    control.dataset.enabled = String(enabled);
    copy.textContent = enabled
      ? '减少插话，回复后合并 10 秒内的普通群消息，优先回应 @我。'
      : '当前高频接话，没被 @ 也会参与。开启后减少插话，合并 10 秒内的消息。';
    status.textContent = state.groupCooldownBusy ? '保存中…' : enabled ? '回复后合并 10 秒' : '实时回复';
  }

  async function saveGroupCooldown(input) {
    if (!input || state.groupCooldownBusy) return;
    const previous = state.groupCooldown === true;
    const enabled = input.checked === true;
    state.groupCooldown = enabled;
    state.groupCooldownBusy = true;
    renderGroupCooldown();
    try {
      const result = await post('group-cooldown', { enabled });
      if (!result || result.ok !== true || typeof result.groupCooldown !== 'boolean') throw new Error('返回状态无效');
      state.groupCooldown = result.groupCooldown;
      showToast(result.groupCooldown ? '群聊省话模式已开启' : '群聊已恢复实时回复');
      await loadState();
    } catch (error) {
      state.groupCooldown = previous;
      showToast(`群聊省话模式保存失败：${error.message}`, true);
    } finally {
      state.groupCooldownBusy = false;
      renderGroupCooldown();
    }
  }

  function renderPacketControl() {
    const input = $('#autoOpenPacketsToggle');
    const control = $('#packetControl');
    const copy = $('#packetControlCopy');
    const status = $('#packetControlStatus');
    if (!input || !control || !copy || !status) return;
    const enabled = state.autoOpenPackets === true;
    input.checked = enabled;
    input.disabled = state.packetBusy;
    control.dataset.enabled = String(enabled);
    copy.textContent = enabled
      ? '只处理已勾选且可操作窗口的新红包，领取后自动关掉红包详情；不记录金额。'
      : '不会点开新红包，也不侦测新红包，关闭后无记录行为。';
    status.textContent = state.packetBusy ? '保存中…' : enabled ? '自动点开' : '未开启';
  }

  async function saveAutoOpenPackets(input) {
    if (!input || state.packetBusy) return;
    const previous = state.autoOpenPackets === true;
    const enabled = input.checked === true;
    state.autoOpenPackets = enabled;
    state.packetBusy = true;
    renderPacketControl();
    try {
      const result = await post('auto-open-packets', { enabled });
      if (!result || result.ok !== true || typeof result.autoOpenPackets !== 'boolean') throw new Error('返回状态无效');
      state.autoOpenPackets = result.autoOpenPackets;
      showToast(result.autoOpenPackets ? '自动拆红包已开启' : '自动拆红包已关闭');
      await loadState();
    } catch (error) {
      state.autoOpenPackets = previous;
      showToast(`自动拆红包保存失败：${error.message}`, true);
    } finally {
      state.packetBusy = false;
      renderPacketControl();
    }
  }

  function renderMetrics() {
    const data = state.data || {};
    const windows = data.windows || [];
    const stats = ragStats();
    const mergedKnowledge = stats.total + stats.manual;
    const readable = windows.filter(window => captureReady(window)).length;
    const model = String(data.model || '').trim();
    const hero = JSON.stringify([readable, state.selected.size, model]);
    if (hero !== state.heroMetrics) {
      $('#heroMetrics').innerHTML = `<div><strong>${readable}</strong><span>可读窗口</span></div><div><strong>${state.selected.size}</strong><span>已选窗口</span></div><div class="hero-model-metric"><strong title="${esc(model || '未配置')}">${esc(model || '未配置')}</strong><span>当前模型</span></div>`;
      state.heroMetrics = hero;
    }
    $('#windowCount').textContent = windows.length;
    const pending = state.selectionDirty || state.selected.size !== state.serverSelected.size || [...state.selected].some(id => !state.serverSelected.has(id));
    const applyCount = $('#applyCount');
    applyCount.classList.toggle('is-dirty', pending);
    applyCount.textContent = pending
      ? `${state.selected.size} 个窗口待应用 · 服务端已选 ${state.serverSelected.size}`
      : (state.selected.size ? state.selected.size + ' 个窗口已勾选' : '应用后停止所有窗口');
    $('#memoryStat').textContent = stats.memories;
    $('#knowledgeStat').textContent = mergedKnowledge;
    renderStudioCapabilities();
  }

  function renderStudioCapabilities() {
    const node = $('#studioCapabilities');
    if (!node) return;
    const roles = [...new Set((state.data?.skills || [])
      .map(skill => String(skill?.role || '').trim())
      .filter(Boolean))].slice(0, 2);
    const roleLabel = roles.length ? `按需角色 ${roles.join(' · ')}` : '按需角色未挂载';
    const stats = ragStats();
    const ragLabel = state.ragCatalog.available ? 'RAG 已关联 ' + stats.available + ' / ' + stats.total + ' 条' : 'RAG 未就绪';
    const tools = harnessTools();
    const harness = state.data?.harness?.enabled === true ? `本机 Harness 已启用 · ${tools.length} 项工具` : '本机 Harness 未就绪';
    node.title = tools.map(toolLabel).join(' · ');
    node.textContent = `${roleLabel} · ${ragLabel} · ${harness}`;
  }

  const latencyStages = [
    ['captureMs', '捕获到识别'],
    ['dispatchMs', '识别到处理'],
    ['ragMs', 'RAG 检索'],
    ['modelMs', 'Grok HTTP'],
    ['imageMs', 'Image 2.6'],
    ['queueMs', '待发队列'],
    ['sendMs', '核验与回显'],
    ['totalMs', '总耗时']
  ];

  function latencyValue(value) {
    if (value === null || value === undefined || value === '') return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? Math.round(number) : null;
  }

  function latencyInfo(turn) {
    const source = turn && typeof turn.latency === 'object' && turn.latency ? turn.latency : null;
    if (!source) return { detail: '', total: null };
    const entries = latencyStages.map(([key, label]) => {
      const value = latencyValue(source[key]);
      return value === null ? null : [label, `${value} ms`];
    }).filter(Boolean);
    if (!entries.length) return { detail: '', total: null };
    const total = latencyValue(source.totalMs);
    const detail = `<div class="turn-info-latency"><span class="turn-info-latency-title">阶段耗时</span><div class="turn-info-latency-grid">${entries.map(([label, value]) => `<div><span>${label}</span><b>${esc(value)}</b></div>`).join('')}</div></div>`;
    return { detail, total };
  }

  function currentTurnInfo(window) {
    if (!window || !state.selected.has(window.id)) return '';
    const turn = window.turn && typeof window.turn === 'object' ? window.turn : null;
    const hasTurn = turn && Object.values(turn).some(value => value !== null && value !== undefined && String(value).trim() !== '');
    if (!hasTurn) return '<div class="turn-info turn-info-empty" aria-label="当前调用"><span class="turn-info-note">本轮暂无调用记录</span></div>';
    const textField = (value, fallback = '未提供', max = 96) => {
      const text = String(value ?? '').trim();
      return esc((text || fallback).slice(0, max));
    };
    const image = imageTurnMetadata(turn);
    const imageFailure = imageFailureInfo(window);
    const latency = latencyInfo(turn);
    const fields = [
      ['来源字符', metric(turn.sourceChars)],
      ['规则文件', metric(turn.ruleFiles)],
      ['知识条目', metric(turn.knowledge)],
      ['输入 tokens', metric(turn.inputTokens)],
      ['缓存 tokens', metric(turn.cachedTokens)],
      ['输出 tokens', metric(turn.outputTokens)],
      ['全文核对次数', metric(turn.fullCopies)],
      ['回显匹配字数', metric(turn.visibleEchoChars)]
    ];
    const toolNames = Array.isArray(turn.toolNames) ? turn.toolNames.map(value => String(value || '').trim()).filter(Boolean).slice(0, 8) : [];
    if (toolNames.length) fields.push(['本轮工具', textField(toolNames.map(toolLabel).join(' · '), '无', 180)]);
    if (turn.toolSteps !== undefined && turn.toolSteps !== null) fields.push(['工具步骤', metric(turn.toolSteps)]);
    if (turn.editorSource) fields.push(['输入方式', editorSourceLabel(turn.editorSource)]);
    if (turn.emptyWrites) fields.push(['输入未落字', metric(turn.emptyWrites) + ' 次']);
    if (turn.textEchoSource) fields.push(['文字回显', textField(turn.textEchoSource)]);
    if (turn.contextHits !== undefined && turn.contextHits !== null) fields.push(['上下文命中', metric(turn.contextHits)]);
    if (Number(turn.groupBatchSize) > 1) fields.push(['合并判定', metric(turn.groupBatchSize) + ' 条消息']);
    if (turn.recentTurns !== undefined && turn.recentTurns !== null) fields.push(['近期轮次', metric(turn.recentTurns)]);
    if (turn.contextSaved !== undefined && turn.contextSaved !== null) fields.push(['原文已记录', turn.contextSaved === true ? '是' : '否']);
    if (turn.draftRecovered === true) fields.push(['草稿状态', '已认回本轮原稿']);
    if (turn.providerStatus) fields.push(['模型状态', providerLabel(turn.providerStatus)]);
    if (turn.modelRoute) fields.push(['模型路由', ({fast:'轻量文字',main:'主模型',vision:'视觉理解',skill:'专业创作',codex:'Codex CLI 接管'})[turn.modelRoute] || '主模型']);
    if (turn.routeModel) fields.push(['实际模型', textField(turn.routeModel, '未提供', 40)]);
    if (turn.codexTokens !== undefined && turn.codexTokens !== null) fields.push(['Codex tokens', metric(turn.codexTokens)]);
    if (turn.codexMs !== undefined && turn.codexMs !== null) fields.push(['Codex 耗时', metric(turn.codexMs) + ' ms']);
    if (turn.routeFallback === true) fields.push(['路由回退', turn.modelRoute === 'codex' ? 'Grok 失败 · 已由 Codex CLI 接管' : '已回到主模型']);
    if (turn.contextMode === 'speaker') fields.push(['群聊上下文', turn.quotedWork ? '本群引用稿件' : turn.quotedText ? '当前发言人和引用' : '当前发言人']);
    if (turn.quotedWork) fields.push(['稿件来源', '本窗口已确认的 MD 文件']);
    if (turn.repeatedDraft) fields.push(['重复拟答', '主模型已复核']);
    if (turn.nativeReanchored) fields.push(['原消息定位', '原生字段已核对']);
    if (turn.sourceRechecks) fields.push(['原消息复核', metric(turn.sourceRechecks)]);
    if (turn.portraitReference) fields.push(['引用肖像', metric(turn.portraitReference)]);
    if (turn.portraitDecision) fields.push(['肖像用途', ({photo:'交付肖像',reply:'仅文字回应',skip:'不接话',inspect:'看图理解'})[turn.portraitDecision] || '待判断']);
    if (turn.portraitUsed === true) fields.push(['本人角色板', '已作为参考']);
    if (turn.portraitReused === true) fields.push(['复用来源', turn.portraitScope === '个人资产' ? '个人资产' : '本窗口']);
    if (turn.portraitAsset) fields.push(['肖像编号', metric(turn.portraitAsset)]);
    if (turn.portraitIndexError) fields.push(['肖像索引', '写入失败']);
    if (turn.portraitMissing === true) fields.push(['本人角色板', '未绑定']);
    if (turn.transferStatus) fields.push(['代回群聊', textField(turn.transferStatus, '未提供', 56)]);
    if (turn.stickerMemory === 'learned') fields.push(['表情本地记忆', '已记住，下次直接查本地记录']);
    if (turn.stickerMemory === 'hit') fields.push(['表情本地记忆', '已复用，未重复送视觉模型']);
    if (turn.visionSource && turn.stickerMemory !== 'hit') fields.push(['Grok 看图', textField(turn.visionSource)]);
    if (turn.visionKind) fields.push(['视觉内容', ({sticker:'贴图', animated:'动图采样', image:'图片'})[turn.visionKind] || '图片']);
    if (turn.visionInputFrames) fields.push(['视觉输入帧', metric(turn.visionInputFrames)]);
    if (turn.originalPhase) fields.push(['原图取图', textField(turn.originalPhase)]);
    if (turn.visionSize) fields.push(['Grok 输入尺寸', textField(turn.visionSize)]);
    const visualRoute = { edit: '编辑原图', director_edit: '导演改图', normal: '常规对话', write: '看图写作', mario_portrait: '个人素材' }[turn.visualDelivery];
    if (visualRoute) fields.push(['看图判断', textField(visualRoute)]);
    if (turn.editSource) fields.push(['图片模型参考', textField(turn.editSource)]);
    if (turn.editSize) fields.push(['Image 2.6 输入尺寸', textField(turn.editSize)]);
    if (turn.generatedSize || turn.imageSize) fields.push(['出图尺寸', textField(turn.generatedSize || turn.imageSize)]);
    if (turn.delivery === 'image' && !turn.imageError && !imageFailure) fields.push(['交付', '图片']);
    if (turn.cacheStatus) fields.push(['本地暂存', textField(turn.cacheStatus)]);
    if (String(turn.delivery || '').trim().toLowerCase() === 'markdown') fields.push(['交付', 'Markdown 文件']);
    if (turn.fileBytes !== undefined && turn.fileBytes !== null && turn.fileBytes !== '') fields.push(['文件字节', `${metric(turn.fileBytes)} B`]);
    if (turn.clicks !== undefined && turn.clicks !== null && turn.clicks !== '') fields.push(['发送点击', metric(turn.clicks)]);
    if (turn.fileEchoes !== undefined && turn.fileEchoes !== null && turn.fileEchoes !== '') fields.push(['文件回显帧', metric(turn.fileEchoes)]);
    if (turn.attachmentCount) {
      const states = {read:'已读', partial:'部分读取', missing:'未匹配下载件', unbound:'目录未绑定', ambiguous:'同名文件待核对', too_large:'文件过大', unsupported:'格式暂不支持', unreadable:'解析失败'};
      const labels = (turn.attachmentStatus || []).map(key => states[key] || '未知');
      fields.push(['收到的附件', metric(turn.attachmentCount)], ['已读取', metric(turn.attachmentsRead)],
                  ['附件正文字符', metric(turn.attachmentChars)], ['读取结果', textField(labels.join(' · '))]);
    }
    if (image) fields.push(...image.fields);
    if (turn.validation) fields.push(['仓库校验', textField(turn.validation)], ['分段', metric(turn.sections)], ['镜头', metric(turn.cuts)]);
    return `<div class="turn-info" aria-label="当前调用"><div class="turn-info-head"><span class="turn-info-title">当前调用</span><span class="turn-info-phase">${textField(turn.phase, '状态未提供', 120)}</span></div><div class="turn-info-route"><span>模型<b>${textField(turn.model)}</b></span><span>角色<b>${textField(turn.role, turn.writingTask ? '文字创作' : '普通聊天', 24)}</b></span><span>来源<b>${textField(turn.source)}</b></span></div><div class="turn-info-metrics">${fields.map(([label, value]) => `<div><span>${label}</span><b>${value}</b></div>`).join('')}</div>${latency.detail}</div>`;
  }

  function windowVisible(window) {
    const term = state.search.toLowerCase();
    const kind = effectiveKind(window);
    const matchesTerm = !term || `${window.title || ''} ${kindLabel(kind)} ${window.status || ''}`.toLowerCase().includes(term);
    return (state.filter === 'all' || kind === state.filter) && matchesTerm;
  }

  function currentImageStage(window) {
    const turn = window && window.turn && typeof window.turn === 'object' ? window.turn : null;
    if (!turn || !String(turn.imageAction || '').trim()) return '';
    return String(turn.imagePhase || '').trim() || '图片请求处理中';
  }

  function mediaEvidence(window) {
    const media = mediaInfo(window);
    if (!media) return { summary: '', detail: '', reference: '', send: '' };
    const imageQueue = Number(media.pendingImages) || Number(media.rendering) || Number(media.waitingImages)
      ? `排队 ${media.pendingImages} · 生图中 ${media.rendering} · 待发图片 ${media.waitingImages}` : '';
    const failure = imageFailureInfo(window);
    const imageStage = String(window.media.activeImagePhase || '').trim() || (failure ? '' : currentImageStage(window));
    const imageHistory = failure ? '' : String(window.media.imageStatus || '').trim();
    const failureMarkup = imageFailureMarkup(window);
    const imageLine = [
      failureMarkup,
      imageQueue ? `<div class="image-model image-model-queue" aria-live="polite">${esc(imageQueue)}</div>` : '',
      imageStage ? `<div class="image-model image-model-current" aria-live="polite">本轮图片：${esc(imageStage)}</div>` : '',
      imageHistory ? `<div class="image-model image-model-history">历史图片回执：${esc(imageHistory)}</div>` : ''
    ].join('');
    const summary = `<div class="media-summary"><span class="media-summary-label">${media.autoFolder ? '微信目录已绑定' : '媒体'}</span><span>收到 <b>${media.received}</b></span><span>图片 <b>${media.images}</b></span><span>贴图 <b>${media.stickers}</b></span><span>动图 <b>${media.animated}</b></span></div>${imageLine}`;
    const receive = [['收到', media.received], ['图片', media.images], ['贴图', media.stickers], ['动图', media.animated]];
    const process = [['匹配原图', media.originals], ['原图输入', media.originalInputs], ['预览图输入', media.previewInputs], ['查看器取图', media.viewerOriginals], ['查看器尝试', media.viewerAttempts], ['等待参考图', media.waitingPhotos], ['追问已排队', media.photoFollowups], ['视觉', media.vision], ['生成', media.generated], ['编辑', media.edits], ['预览帧', media.previews], ['发送动作', media.actions], ['回显帧', media.echoes], ['确认', media.confirmed], ['未确认', media.unknown], ['引用旧图', media.visibleReferences], ['本地选图', media.localImages]];
    process.push(['Grok 生图调用', media.imageTools], ['图片模型提交', media.imageRequests], ['生图失败', media.imageFailed], ['发图复核', media.imageRechecks], ['补充确认', media.lateImages]);
    if (media.rwTemp) process.push(['RWTemp 原图匹配', media.rwTempMatches]);
    const cells = values => values.map(([label, value]) => `<div><span>${label}</span><b>${value}</b></div>`).join('');
    const folder = canUploadReference(window) ? `<div class="media-folder"><button type="button" class="media-folder-button" data-reference-folder data-reference-folder-scope="${esc(window.id)}" data-reference-folder-enabled="${media.folderBound ? 'false' : 'true'}">${media.folderBound ? '解除原图目录' : '选择本会话的原图目录'}</button><span>${media.autoFolder ? '已关联本会话，照片从 RWTemp 或微信查看器取原图' : '仅匹配近期同图，取消勾选即解除'}</span></div>` : '';
    const stickerNote = (media.stickerInputs || media.stickerDecisions || media.stickerSkips || media.stickerRecovered || media.stickerLearned || media.stickerHits)
      ? '<div class="image-model">表情先记入本地索引，后续按上下文直接复用记录</div>' : '';
    const stickerProcess = [['贴图送视觉', media.stickerInputs], ['贴图模型决策', media.stickerDecisions], ['贴图不接话', media.stickerSkips], ['贴图滚动找回', media.stickerRecovered], ['本地记住表情', media.stickerLearned], ['复用本地表情', media.stickerHits]];
    process.push(...stickerProcess, ['上下文原图命中', metric(window.media.indexedReferences)]);
    const detail = `<div class="evidence-layer"><span class="evidence-layer-title">媒体接收</span><div class="evidence-grid media-grid">${cells(receive)}</div></div><div class="evidence-layer"><span class="evidence-layer-title">媒体处理</span>${state.data?.imageModel ? `<div class="image-model">图片模型 · ${esc(state.data.imageModel)}</div>` : ''}${stickerNote}<div class="evidence-grid media-grid">${cells(process)}</div></div>${folder}`;
    const ref = pendingReference(window);
    const status = ref ? mediaStatus(window.id, ref.id) : null;
    const reference = ref && !media.autoFolder && canUploadReference(window) ? `<div class="media-reference ${status?.pending ? 'is-pending' : ''}" data-reference-zone data-reference-scope="${esc(window.id)}" data-reference-event="${esc(ref.id)}" tabindex="0"><div class="media-reference-copy"><strong>新${esc(referenceKinds[ref.kind] || '媒体')}原图</strong><span>拖入或选择原图 · 仅作参考</span></div><label class="media-reference-button">选择原图<input data-reference-input type="file" accept=".png,.jpg,.jpeg,.webp,.gif,.bmp,image/png,image/jpeg,image/webp,image/gif,image/bmp" ${status?.pending ? 'disabled' : ''}></label><span class="media-reference-status ${status?.error ? 'is-error' : status?.pending ? 'is-pending' : ''}">${esc(status?.text || '不会发送消息')}</span></div>` : '';
    return { summary, detail, reference, send: localImageMarkup(window) };
  }

  function packetCount(packet, key) {
    const value = Number(packet?.[key]);
    return Number.isFinite(value) ? Math.max(0, Math.trunc(value)) : 0;
  }

  function redPacketKey(window) {
    const packet = window && window.redPackets;
    if (!packet || typeof packet !== 'object') return '';
    const counts = ['seen', 'opened', 'claimed', 'missed', 'pending'].map(key => packetCount(packet, key));
    const status = String(packet.lastStatus || '').trim().slice(0, 80);
    const at = Number(packet.at);
    return [...counts, status, Number.isFinite(at) ? Math.max(0, Math.trunc(at)) : 0].join('|');
  }

  function packetSummary(window) {
    const packet = window && window.redPackets;
    if (!packet || typeof packet !== 'object') return '';
    const seen = packetCount(packet, 'seen');
    const opened = packetCount(packet, 'opened');
    const claimed = packetCount(packet, 'claimed');
    const missed = packetCount(packet, 'missed');
    const pending = packetCount(packet, 'pending');
    const status = String(packet.lastStatus || '').trim().slice(0, 80);
    if (!seen && !opened && !claimed && !missed && !pending && !status) return '';
    return `<div class="packet-summary" title="${esc(status || '红包状态')}"><span class="packet-summary-label">红包</span><span>发现 <b>${seen}</b></span><span>点开 <b>${opened}</b></span>${claimed ? `<span>领取 <b>${claimed}</b></span>` : ''}${missed ? `<span>未确认 <b>${missed}</b></span>` : ''}${pending ? `<span>待处理 <b>${pending}</b></span>` : ''}${status ? `<em>${esc(status)}</em>` : ''}</div>`;
  }

  function bindMediaReferences() {
    $$('[data-reference-zone]').forEach(zone => {
      const input = $('input[data-reference-input]', zone);
      let dragDepth = 0;
      zone.addEventListener('dragenter', event => { event.preventDefault(); dragDepth += 1; state.mediaDrag = true; zone.classList.add('is-dragging'); });
      zone.addEventListener('dragover', event => { event.preventDefault(); if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'; });
      zone.addEventListener('dragleave', event => { event.preventDefault(); dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) { state.mediaDrag = false; zone.classList.remove('is-dragging'); } });
      zone.addEventListener('drop', event => { event.preventDefault(); dragDepth = 0; state.mediaDrag = false; zone.classList.remove('is-dragging'); uploadReference(zone.dataset.referenceScope, zone.dataset.referenceEvent, event.dataTransfer?.files); });
      input?.addEventListener('change', event => { uploadReference(zone.dataset.referenceScope, zone.dataset.referenceEvent, event.target.files); event.target.value = ''; });
    });
  }

  function bindReferenceFolders() {
    $$('[data-reference-folder]').forEach(button => button.addEventListener('click', async () => {
      if (button.disabled) return;
      const scope = button.dataset.referenceFolderScope;
      const enabled = button.dataset.referenceFolderEnabled === 'true';
      button.disabled = true;
      try {
        const result = await post('reference-folder', { scope, enabled });
        if (!result || result.ok !== true || typeof result.bound !== 'boolean') throw new Error('folder');
        showToast(result.bound ? '本会话原图目录已启用' : enabled ? '原图目录未改变' : '本会话原图目录已解除');
        await loadState();
      } catch (_) {
        showToast('原图目录未改变', true);
        await loadState();
      } finally {
        button.disabled = false;
      }
    }));
  }

  function stageLocalImage(scope, files) {
    const list = files ? [...files] : [];
    const window = (state.data?.windows || []).find(item => item.id === scope);
    if (!canSendLocalImage(window)) {
      clearMediaSend(scope);
      renderWindowList();
      return;
    }
    if (list.length !== 1 || !validLocalImageFile(list[0])) {
      const tooLarge = list.length === 1 && list[0] && list[0].size > 12 * 1024 * 1024;
      state.mediaSends.set(scope, { phase: 'invalid', text: tooLarge ? '文件超过 12MiB' : '仅支持静态 PNG、JPEG、WebP', file: null });
      state.windowInteraction = false;
      renderWindowList();
      return;
    }
    state.mediaSends.set(scope, { phase: 'ready', text: '已选择 1 张图片', file: list[0], ticket: '' });
    state.windowInteraction = false;
    renderWindowList();
  }

  function cancelLocalImage(scope) {
    clearMediaSend(scope);
    state.windowInteraction = false;
    renderWindowList();
  }

  async function confirmLocalImage(scope) {
    const pending = localImageStatus(scope);
    const window = (state.data?.windows || []).find(item => item.id === scope);
    if (!pending || pending.phase !== 'ready' || !pending.file || !canSendLocalImage(window)) return;
    const file = pending.file;
    pending.phase = 'sending';
    pending.text = '正在排队…';
    pending.file = null;
    let ticket;
    try {
      ticket = crypto.randomUUID();
    } catch (_) {
      pending.phase = 'failed';
      pending.text = '本地图片未排队，未重试';
      state.mediaSends.set(scope, pending);
      state.windowInteraction = false;
      renderWindowList();
      showToast('本地图片未排队，未重试', true);
      return;
    }
    pending.ticket = ticket;
    state.mediaSends.set(scope, pending);
    state.windowInteraction = false;
    renderWindowList();
    try {
      const result = await request(`send-image?scope=${encodeURIComponent(scope)}&ticket=${encodeURIComponent(ticket)}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
      if (!result || result.ok !== true || result.queued !== true) throw new Error('queue');
      const current = state.mediaSends.get(scope);
      if (!current || current.ticket !== ticket) return;
      current.phase = 'queued';
      current.text = '已排队，等待本机回显';
      current.file = null;
      state.mediaSends.set(scope, current);
      showToast('本地图片已排队，等待本机回显');
      await loadState().catch(() => {});
    } catch (_) {
      const current = state.mediaSends.get(scope);
      if (!current || current.ticket !== ticket) return;
      current.phase = 'failed';
      current.text = '提交结果未确认，未重试';
      current.file = null;
      state.mediaSends.set(scope, current);
      state.windowInteraction = false;
      showToast('提交结果未确认，未重试', true);
      renderWindowList();
    }
  }

  function bindLocalImageActions() {
    $$('[data-local-image-picker-zone]').forEach(zone => {
      const input = $('input[data-local-image-input]', zone);
      let dragDepth = 0;
      zone.addEventListener('dragenter', event => { event.preventDefault(); dragDepth += 1; state.mediaDrag = true; zone.classList.add('is-dragging'); });
      zone.addEventListener('dragover', event => { event.preventDefault(); if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'; });
      zone.addEventListener('dragleave', event => { event.preventDefault(); dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) { state.mediaDrag = false; zone.classList.remove('is-dragging'); } });
      zone.addEventListener('drop', event => { event.preventDefault(); dragDepth = 0; state.mediaDrag = false; zone.classList.remove('is-dragging'); stageLocalImage(zone.dataset.localImageScope, event.dataTransfer?.files); });
      input?.addEventListener('change', event => { stageLocalImage(zone.dataset.localImageScope, event.target.files); event.target.value = ''; });
    });
    $$('[data-local-image-confirm]').forEach(button => button.addEventListener('click', () => confirmLocalImage(button.dataset.localImageScope)));
    $$('[data-local-image-cancel]').forEach(button => button.addEventListener('click', () => cancelLocalImage(button.dataset.localImageScope)));
  }

  async function fetchWorkText(scope) {
    const result = await request(`work?scope=${encodeURIComponent(scope)}`);
    if (!result || typeof result.text !== 'string' || !result.text.trim()) throw new Error('empty');
    return result.text;
  }

  async function copyWorkPrompt(scope, button) {
    if (!scope || button.dataset.busy === 'true') return;
    button.dataset.busy = 'true';
    button.disabled = true;
    try {
      await navigator.clipboard.writeText(await fetchWorkText(scope));
      button.textContent = '已复制提示词';
      showToast('提示词已复制到剪贴板');
    } catch (_) {
      showToast('提示词未复制', true);
    } finally {
      button.dataset.busy = 'false';
      button.disabled = false;
    }
  }

  async function saveWorkMarkdown(scope, button) {
    if (!scope || button.dataset.busy === 'true') return;
    button.dataset.busy = 'true';
    button.disabled = true;
    try {
      const text = await fetchWorkText(scope);
      const blob = new Blob(['\ufeff', text], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'Mario-工作提示词.md';
      link.style.display = 'none';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 0);
      button.textContent = '已开始下载';
      showToast('已提交 Markdown 下载');
    } catch (_) {
      showToast('Markdown 未保存', true);
    } finally {
      button.dataset.busy = 'false';
      button.disabled = false;
    }
  }

  async function openSpool(scope) {
    const win = state.data?.windows?.find(w => w.id === scope && w.selected && !w.readOnly);
    if (!win) return;
    const dialog = $('#spoolDialog');
    const list = $('#spoolList');
    dialog.dataset.scope = scope;
    $('#spoolHeading').textContent = win.title;
    list.textContent = '正在读取文件索引…';
    dialog.showModal();
    const route = 'spool?scope=' + encodeURIComponent(scope);
    const phase = { DONE: '已留存', QUEUED: '待发', HELD: '未点击', CONFIRMED: '本机回显已确认',
      CONFIRMED_LATE: '已补充确认', UNKNOWN: '回显未确认，不重发', CANCELLED: '已撤销', FAILED: '未完成' };
    try {
      const { items } = await request(route);
      if (!dialog.open || dialog.dataset.scope !== scope) return;
      list.innerHTML = items.map(file => {
        const kind = file.ticket.startsWith('reference-') ? '参考图' : file.ticket.startsWith('generated-image-') ? '成图' : file.filename.endsWith('.md') ? '长稿' : '本地图片';
        const name = esc(file.filename);
        const link = API + route + '&ticket=' + encodeURIComponent(file.ticket);
        const when = new Date(file.at * 1000).toLocaleString('zh-CN', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
        const size = file.bytes >= 1048576 ? (file.bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(file.bytes / 1024)) + ' KB';
        return `<div class="spool-item"><div><strong>${esc(kind)} · ${name}</strong><small>${esc(when)} · ${size} · ${esc(phase[file.phase] || '已留存')}</small></div><a class="work-prompt-button" download="${name}" href="${esc(link)}">另存</a></div>`;
      }).join('') || '<div class="spool-list-note">这个窗口还没有暂存文件</div>';
    } catch (_) {
      if (dialog.dataset.scope === scope) list.textContent = '暂存区不可用，请检查窗口选择。';
    }
  }

  function bindWorkPrompts() {
    $$('[data-spool]').forEach(button => button.addEventListener('click', () => openSpool(button.dataset.spool)));
    $$('[data-work-prompt]').forEach(button => button.addEventListener('click', () => copyWorkPrompt(button.dataset.workScope, button)));
    $$('[data-work-save]').forEach(button => button.addEventListener('click', () => saveWorkMarkdown(button.dataset.workScope, button)));
  }

  async function uploadReference(scope, eventId, files) {
    const list = files ? [...files] : [];
    const key = mediaUploadKey(scope, eventId);
    if (list.length !== 1 || !validReferenceFile(list[0])) {
      const tooLarge = list.length === 1 && list[0] && list[0].size > 12 * 1024 * 1024;
      state.mediaUploads.set(key, { text: tooLarge ? '文件超过 12MiB' : '仅支持单张图片文件', error: true, pending: false });
      state.windowInteraction = false;
      renderWindowList();
      return;
    }
    state.mediaUploads.set(key, { text: '正在关联…', error: false, pending: true });
    state.windowInteraction = false;
    renderWindowList();
    try {
      await request(`reference?scope=${encodeURIComponent(scope)}&event=${encodeURIComponent(eventId)}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: list[0] });
      state.mediaUploads.set(key, { text: '原图已关联', error: false, pending: false });
      showToast('原图已关联');
      await loadState();
    } catch (_) {
      state.mediaUploads.set(key, { text: '原图未关联，引用不匹配、已失效或未授权', error: true, pending: false });
      showToast('原图未关联，引用不匹配、已失效或未授权', true);
      state.windowInteraction = false;
      renderWindowList();
    }
  }

  function localImageMarkup(window) {
    if (!canSendLocalImage(window)) return '';
    const pending = localImageStatus(window.id);
    const title = esc(window.title || '当前窗口');
    if (!pending || pending.phase === 'invalid') {
      const status = pending ? `<span class="media-send-status is-error">${esc(pending.text)}</span>` : '';
      return `<div class="media-send-zone" data-local-image-picker-zone data-local-image-scope="${esc(window.id)}"><div class="media-send-copy"><strong>发送本地图片</strong><span>只支持静态 PNG、JPEG、WebP</span></div><label class="media-send-button">选择图片<input data-local-image-input type="file" accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"></label>${status}</div>`;
    }
    const statusClass = pending.phase === 'queued' ? 'is-ok' : pending.phase === 'failed' ? 'is-error' : 'is-pending';
    const actions = pending.phase === 'ready' ? `<div class="media-send-actions"><button type="button" class="media-send-confirm" data-local-image-confirm data-local-image-scope="${esc(window.id)}">确认发送</button><button type="button" class="media-send-cancel" data-local-image-cancel data-local-image-scope="${esc(window.id)}">取消</button></div>` : '';
    return `<div class="media-send-pending" data-local-image-pending data-local-image-scope="${esc(window.id)}"><div class="media-send-copy"><strong>目标窗口 ${title}</strong><span>${pending.phase === 'ready' ? '已选择 1 张图片' : '本地图片处理状态'}</span></div><span class="media-send-status ${statusClass}">${esc(pending.text)}</span>${actions}</div>`;
  }

  function windowListKey(windows) {
    const captureCounters = new Set(['frames', 'ocr', 'ocrReused', 'nativeFields', 'groupCooldown', 'groupCollected']);
    const stableWindows = windows.map(window => {
      const copy = { ...window, quota: window.quota?.blocked, redPackets: redPacketKey(window) };
      captureCounters.forEach(key => { delete copy[key]; });
      return copy;
    });
    const mapEntries = map => [...map.entries()].map(([key, value]) => [key, value && typeof value === 'object'
      ? { phase: value.phase, text: value.text, error: value.error, pending: value.pending }
      : value]);
    return JSON.stringify({
      windows: stableWindows,
      selected: [...state.selected].sort(),
      serverSelected: [...state.serverSelected].sort(),
      groupReplies: [...state.groupReplies.entries()].sort(),
      kinds: state.kinds,
      filter: state.filter,
      search: state.search,
      mediaUploads: mapEntries(state.mediaUploads),
      mediaSends: mapEntries(state.mediaSends),
      paused: state.data?.paused === true,
      engine: state.data?.engine || ''
    });
  }

  function updateCaptureCounters() {
    const windows = new Map((state.data?.windows || []).map(window => [window.id, window]));
    $$('.window-card').forEach(card => {
      const id = $('input[data-id]', card)?.dataset.id;
      const window = id ? windows.get(id) : null;
      if (!window) return;
      const cadence = $('.group-cadence', card);
      if (cadence) {
        const label = groupCadenceLabel(window);
        if (label !== cadence.textContent) cadence.textContent = label;
      }
      const linkLayer = $$('.evidence-layer', card)[0];
      const linkMetrics = linkLayer ? $$('b', linkLayer) : [];
      [['nativeFields', 0], ['frames', 2], ['ocr', 3], ['ocrReused', 4]].forEach(([key, index]) => {
        const node = linkMetrics[index];
        if (node && node.dataset.captureCounter !== key) node.dataset.captureCounter = key;
      });
      $$('[data-capture-counter]', card).forEach(node => {
        const key = node.dataset.captureCounter;
        if (key in window && node.textContent !== metric(window[key])) node.textContent = metric(window[key]);
      });
    });
  }

  function renderWindowList(force = false) {
    const windows = (state.data && Array.isArray(state.data.windows) ? state.data.windows : []).filter(windowVisible);
    const signature = windowListKey(windows);
    if (!force && signature === state.windowListSignature) return;
    state.windowListSignature = signature;
    $('#windowEmpty').classList.toggle('is-hidden', windows.length > 0);
    const open = new Set($$('.evidence-details[open]').map(d => d.closest('article').querySelector('input').dataset.id));
    $('#windowGrid').innerHTML = windows.map(windowCard).join('');
    $$('.evidence-details').forEach(d => { d.open = open.has(d.closest('article').querySelector('input').dataset.id); });
    $$('.window-card input[data-id]').forEach(input => input.addEventListener('change', () => {
      const id = input.dataset.id;
      clearMediaSends();
      if (input.checked) state.selected.add(id); else state.selected.delete(id);
      state.selectionDirty = true;
      renderWindowList(); renderMetrics(); renderHealth(); renderTakeoverNote(); state.windowInteraction = false;
    }));
    $$('input[data-group-replies]').forEach(input => input.addEventListener('change', () => {
      state.groupReplies.set(input.dataset.groupReplies, input.checked);
      state.selectionDirty = true; renderMetrics(); state.windowInteraction = false;
    }));
    $$('.kind-choice select').forEach(select => select.addEventListener('change', () => { state.kinds[select.dataset.id] = select.value; renderWindowList(); renderMetrics(); state.windowInteraction = false; }));
    bindMediaReferences();
    bindReferenceFolders();
    bindLocalImageActions();
    bindWorkPrompts();
    $$('[data-group-draft]').forEach(button => button.addEventListener('click', async () => {
      const restore = button.dataset.groupDraft === 'restore';
      const scope = button.dataset.id;
      button.disabled = true;
      try {
        const result = await post(restore ? 'restore-group-draft' : 'park-group-draft', { scope });
        showToast(restore ? `已恢复 ${result.characters} 字，未发送` : `已在本机暂存 ${result.characters} 字，旧稿不会发送`);
        await loadState();
      } catch (error) {
        showToast(error.message, true);
        button.disabled = false;
      }
    }));
    updateCaptureCounters();
  }

  function windowCard(window) {
    const kind = effectiveKind(window); const unknown = window.kind === 'unknown'; const selected = state.selected.has(window.id);
    const unavailable = window.available === false;
    const ready = captureReady(window);
    const currentStatus = state.data?.paused ? '监听已暂停' : !ready ? (unavailable ? '等待微信独立窗口' : window.selected ? window.status || '正在核对窗口' : '未选择') : window.readOnly && window.selected && window.available && ['监测中','已重建基线','只读监测'].includes(window.status) ? '只读监测' : window.status || '等待状态';
    const availabilityLabel = state.data?.paused ? '监听已暂停' : ready ? '可读' : unavailable ? '未连接' : window.selected ? '核验中' : '可选择';
    const kindOption = unknown ? `<div class="kind-choice"><span>指定类型</span><select data-id="${esc(window.id)}" aria-label="${esc(window.title)} 类型"><option value="" ${!kind ? 'selected' : ''}>请选择</option><option value="dm" ${kind === 'dm' ? 'selected' : ''}>私聊</option><option value="group" ${kind === 'group' ? 'selected' : ''}>群聊</option></select></div>` : '';
    const consent = kind === 'group' && selected ? `<label class="group-consent"><input type="checkbox" data-group-replies="${esc(window.id)}" ${state.groupReplies.get(window.id) ? 'checked' : ''}>允许本群自动回复</label>` : '';
    const indexLabel = window.selected ? '<span class="scope-knowledge">知识 ' + metric(window.indexedCards) + '</span>' + contextSummary(window) : '';
    const receipt = receiptLabel(window.lastReceipt);
    const pendingLabel = window.queuedReplies > 0 ? `<span class="queued-count">待发 <b>${metric(window.queuedReplies)}</b></span>` : '';
    const groupCadence = window.kind === 'group' ? '<span class="group-cadence" title="新消息继续记录，明确点名优先处理"></span>' : '';
    const draftAction = selected && ready && !window.readOnly && window.groupConsent && window.canManageDraft && (window.savedGroupDraft || window.editorOccupied)
      ? `<div class="draft-row"><span>${window.savedGroupDraft ? '原稿已在本机暂存' : '输入框有草稿，已保留'}</span><button type="button" class="work-prompt-button" data-group-draft="${window.savedGroupDraft ? 'restore' : 'park'}" data-id="${esc(window.id)}">${window.savedGroupDraft ? '恢复原稿' : '暂存并腾空'}</button></div>` : '';
    const receiptMarkup = receipt ? `<div class="history-receipt"><span class="window-receipt ${receipt.className}" title="${esc(receipt.text)}">${esc(receipt.text)}</span></div>` : '';
    const media = mediaEvidence(window);
    const manuscript = window.hasWork === true ? `<button class="work-prompt-button" type="button" data-work-prompt data-work-scope="${esc(window.id)}">复制提示词</button><button class="work-prompt-button work-md-button" type="button" data-work-save data-work-scope="${esc(window.id)}">保存 MD</button>` : '';
    const spool = selected && window.selected && !window.readOnly ? `<button class="work-prompt-button" type="button" data-spool="${esc(window.id)}">本地暂存</button>` : '';
    const quotaNote = (window.quota?.blocked || []).join(' · ');
    const usageAction = `<button class="work-prompt-button usage-window-button ${quotaNote ? 'at-limit' : ''}" title="${esc(quotaNote || '按日查看用量并设置本窗限额')}" type="button" data-usage-scope="${esc(window.id)}">${quotaNote ? '限额已生效' : '用量与限额'}</button>`;
    const workActions = manuscript || spool ? `<div class="work-actions">${manuscript}${spool}</div>` : '';
    const evidence = `<details class="evidence-details"><summary>处理详情${media.summary ? `<span>${mediaInfo(window).received} 个媒体事件</span>` : ''}</summary>${receiptMarkup}${currentTurnInfo(window)}<div class="evidence-layer"><span class="evidence-layer-title">消息链路</span><div class="evidence-grid"><div><span>原生字段</span><b>${metric(window.nativeFields)}</b></div><div><span>待发回复</span><b>${metric(window.queuedReplies)}</b></div><div><span>WGC 帧</span><b>${metric(window.frames)}</b></div><div><span>OCR</span><b>${metric(window.ocr)}</b></div><div><span>复用正文</span><b>${metric(window.ocrReused)}</b></div><div><span>检索次数</span><b>${metric(window.retrievals)}</b></div><div><span>带知识</span><b>${metric(window.withKnowledge)}</b></div><div><span>Grok 决策</span><b>${metric(window.modelDecisions)}</b></div><div><span>导演 Skill 使用</span><b>${metric(window.directorUses)}</b></div><div><span>编剧 Skill 使用</span><b>${metric(window.writerUses)}</b></div><div><span>模型选择不接话</span><b>${metric(window.ambient)}</b></div><div><span>滚动找回</span><b>${metric(window.scrollRecovered)}</b></div><div><span>原生文字找回</span><b>${metric(window.nativeRecovered)}</b></div><div><span>原消息再定位</span><b>${metric(window.nativeReanchored)}</b></div><div><span>模型出稿</span><b>${metric(window.drafts)}</b></div><div><span>未执行发送</span><b>${metric(window.held)}</b></div><div><span>回显确认</span><b>${metric(window.confirmed)}</b></div><div><span>未确认</span><b>${metric(window.unknown)}</b></div><div><span>预览帧</span><b>${metric(window.previewFrames)}</b></div><div><span>发送动作</span><b>${metric(window.buttonActions)}</b></div><div><span>回显帧</span><b>${metric(window.echoFrames)}</b></div><div><span>后台已回</span><b>${metric(window.backgroundConfirmed)}</b></div><div><span>发前复核</span><b>${metric(window.rechecks)}</b></div>${window.kind === 'group' ? `<div><span>点名</span><b>${metric(window.mentions)}</b></div><div><span>处理中请求</span><b>${metric(window.groupRequests)}</b></div><div><span>插话后保留</span><b>${metric(window.retainedRequests)}</b></div><div><span>分条点名</span><b>${metric(window.joinedMentions)}</b></div><div><span>重新对齐</span><b>${metric(window.alignmentResets)}</b></div>` : ''}</div></div>${media.detail}${media.send}</details>`;
    return `<article class="window-card ${selected ? 'is-selected' : ''} ${unavailable ? 'is-unavailable' : ''}">
      <div class="card-top"><label class="checkbox-wrap" title="${selected ? '取消授权' : '选择窗口'}"><input type="checkbox" data-id="${esc(window.id)}" ${selected ? 'checked' : ''} ${unavailable && !selected ? 'disabled' : ''}><span class="checkmark"></span></label><div class="window-glyph is-${kindClass(kind)}">${esc(initials(window.title))}</div><div class="window-copy"><div class="window-title" title="${esc(window.title)}">${esc(window.title || '未命名窗口')}</div><div class="window-sub"><span class="kind-pill ${kindClass(kind)}">${kindLabel(kind)}</span><span class="available ${ready ? '' : 'off'}"><i class="available-dot"></i>${availabilityLabel}</span>${indexLabel}</div></div>${usageAction}</div>
      ${media.summary}${media.reference}${packetSummary(window)}<div class="card-bottom"><div class="window-status-line"><span class="window-status ${statusClass(currentStatus)}" title="${esc(currentStatus)}">${esc(currentStatus)}</span>${groupCadence}</div><span class="window-stat">${pendingLabel}<span>入站 <b>${metric(window.inbound)}</b></span><span>已回 <b>${metric(window.confirmed)}</b></span></span></div>${draftAction}${turnSummary(window)}${consent}${workActions}${evidence}${kindOption}</article>`;
  }

  function renderActivity() {
    const events = state.data && Array.isArray(state.data.events) ? state.data.events.slice(0, 6) : [];
    $('#activityEmpty').classList.toggle('is-hidden', events.length > 0);
    $('#activityList').innerHTML = events.map(event => `<div class="activity-row"><span class="activity-time">${timeLabel(event.at)}</span><span class="activity-title">${esc(event.title || '状态更新')}</span><span class="activity-status ${statusLevel(event.status) === 'hold' || /失败|暂停|不确定/.test(event.status || '') ? 'is-warn' : ''}">${esc(event.status || '记录')}</span></div>`).join('');
  }

  function updatePersonaCount() { $('#personaCount').textContent = `${$('#personaInput').value.length} / 2000`; }

  let latestRequest = 0;
  async function loadState() {
    const requestId = ++latestRequest;
    try {
      const next = await request('state');
      if (requestId === latestRequest) syncState(next);
    } catch (error) {
      if (requestId === latestRequest) renderOffline(error.message);
    }
  }

  function renderOffline(message) {
    const badge = $('#healthBadge');
    badge.classList.add('is-off'); badge.classList.remove('is-paused', 'is-hold', 'is-ok');
    $('#healthText').textContent = message || '控制服务离线';
  }

  async function checkImageService() {
    if (state.imageCheckBusy) return;
    state.imageCheckBusy = true;
    renderImageService(state.data?.imageService);
    try {
      await post('image-check', {});
      showToast('图片模型检查已发起');
      await loadState();
    } catch (error) {
      showToast(error.message, true);
    } finally {
      state.imageCheckBusy = false;
      renderImageService(state.data?.imageService);
    }
  }

  async function applySelection() {
    const invalid = (state.data?.windows || []).find(w => state.selected.has(w.id) && w.kind === 'unknown' && !effectiveKind(w));
    if (invalid) { showToast(`请先指定「${invalid.title}」是私聊还是群聊`, true); return; }
    const button = $('#applyBtn'); button.disabled = true;
    try {
      const wasLegacy = state.data?.engine === 'legacy';
      const applied = await post('apply', { selected: [...state.selected], kinds: Object.fromEntries([...state.selected].map(id => [id, effectiveKind((state.data.windows || []).find(w => w.id === id))])), allowGroupReplies: [...state.groupReplies].filter(([id, yes]) => yes && state.selected.has(id)).map(([id]) => id), idleSwitch: false });
      if (applied?.ragCatalog) state.ragCatalog = parseRagCatalog(applied.ragCatalog);
      state.selectionDirty = false;
      showToast(wasLegacy ? '选择已应用，正在平稳接管旧监听' : '选择已应用，监听权限已更新'); await loadState();
    } catch (error) { showToast(error.message, true); } finally { button.disabled = false; }
  }

  async function togglePause() {
    const paused = !(state.data && state.data.paused === true); $('#pauseBtn').disabled = true;
    if (paused) { clearMediaSends(); renderWindowList(); }
    try { await post('pause', { paused }); const noun = state.data?.engine === 'legacy' ? '发送' : '监听'; showToast(paused ? `${noun}已暂停` : `${noun}已继续`); await loadState(); } catch (error) { showToast(error.message, true); } finally { $('#pauseBtn').disabled = false; }
  }

  async function savePersona() {
    const persona = clampText($('#personaInput').value);
    try { await post('persona', { persona, adaptive: $('#adaptiveToggle').checked }); state.personaDirty = false; state.adaptiveDirty = false; showToast('身份设定已保存'); await loadState(); } catch (error) { showToast(error.message, true); }
  }

  function validPortraitFile(file) {
    if (!file || typeof file.size !== 'number' || file.size <= 0 || file.size > 12 * 1024 * 1024) return false;
    const type = String(file.type || '').toLowerCase();
    if (['image/png', 'image/jpeg', 'image/jpg', 'image/webp'].includes(type)) return true;
    return !type && /\.(png|jpe?g|webp)$/i.test(String(file.name || ''));
  }

  async function uploadPortrait(file) {
    const node = $('#portraitState');
    if (!validPortraitFile(file)) {
      showToast(file && file.size > 12 * 1024 * 1024 ? '角色板超过 12 MiB' : '仅支持 PNG、JPEG、WebP 角色板', true);
      return;
    }
    if (node) {
      node.textContent = '正在绑定本地原图…';
      node.classList.add('is-pending');
    }
    try {
      const result = await request('portrait', { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
      renderPortrait(result?.portrait);
      showToast('本人角色板已绑定');
      await loadState();
    } catch (error) {
      renderPortrait(state.data?.portrait);
      showToast(error.message, true);
    }
  }

  async function saveRouting() {
    const select = $('#modelRouteMode');
    if (!select) return;
    select.disabled = true;
    try {
      const result = await post('router', { mode: select.value === 'main' ? 'main' : 'auto' });
      renderRouting(result?.routing || { mode: select.value });
      showToast('模型路由已保存');
      await loadState();
    } catch (error) {
      select.value = state.data?.routing?.mode === 'main' ? 'main' : 'auto';
      renderRouting(state.data?.routing);
      showToast(error.message, true);
    } finally {
      select.disabled = false;
    }
  }

  async function loadLibrary() {
    try {
      const query = new URLSearchParams({ q: state.librarySearch, scope: state.libraryScope });
      const result = await request(`library?${query}`);
      if (query.get('scope') !== state.libraryScope || query.get('q') !== state.librarySearch) return;
      state.library = Array.isArray(result.items) ? result.items : []; renderLibrary();
    } catch (error) { showToast(error.message, true); }
  }

  async function loadRepositories() {
    if (state.repositoriesLoading) return;
    state.repositoriesLoading = true;
    try {
      state.repositories = parseRepositories(await request('repositories'));
      renderLibrary();
    } catch (_) {
      if (!state.repositories.available) renderRepositories();
    } finally {
      state.repositoriesLoading = false;
    }
  }

  function contextVersion() {
    const target = contextWindow();
    const meta = contextMeta(target);
    return [target?.id || '', meta.updatedAt, meta.count].join('/');
  }

  async function loadContext({ more = false } = {}) {
    const target = contextWindow();
    const scope = target?.id || '';
    const queryText = state.contextSearch;
    if (more && state.contextLoadingMore) return;
    if (!more) state.contextLoadingMore = false;
    const requestId = ++state.contextRequestId;
    if (!more) state.contextVersion = contextVersion();
    if (state.contextScope !== scope) {
      state.context = [];
      state.contextScope = scope;
      state.contextHasMore = false;
      renderContext();
    }
    if (!scope) {
      state.contextScope = '';
      state.context = [];
      state.contextHasMore = false;
      renderContext();
      return;
    }
    const query = new URLSearchParams({ scope, q: queryText });
    if (more && state.context.length) query.set('before', String(state.context[state.context.length - 1].id));
    if (more) {
      state.contextLoadingMore = true;
      $('#contextMore').disabled = true;
      $('#contextMore').textContent = '正在读取…';
    }
    try {
      const result = await request(`context?${query}`);
      if (requestId !== state.contextRequestId || scope !== (contextWindow()?.id || '') || queryText !== state.contextSearch) return;
      state.contextScope = scope;
      const items = Array.isArray(result.items) ? result.items.filter(item => item && typeof item === 'object') : [];
      if (more) {
        const existing = new Set(state.context.map(item => String(item.id)));
        state.context = state.context.concat(items.filter(item => !existing.has(String(item.id))));
      } else {
        state.context = items;
      }
      state.contextHasMore = result.hasMore === true;
      state.contextLoadedAt = Date.now();
      state.contextLoadingMore = false;
      renderContext();
    } catch (error) {
      if (requestId !== state.contextRequestId) return;
      if (!more) state.context = [];
      state.contextScope = scope;
      renderContext(error.message);
    } finally {
      if (requestId === state.contextRequestId) state.contextLoadingMore = false;
    }
  }

  function contextRow(item) {
    const itemId = Number(item.id);
    const direction = String(item.direction || '').toLowerCase() === 'right' ? '我方' : '对方';
    const speaker = String(item.speaker || '').trim();
    const text = String(item.text ?? '');
    const preview = text.replace(/\s+/g, ' ').trim().slice(0, 100) || '（空消息）';
    return `<details class="context-row context-entry ${direction === '我方' ? 'is-right' : 'is-left'}"><summary><span class="context-direction">${direction}</span><div class="context-copy"><strong>${esc(speaker || direction)}</strong><span>${esc(preview)}</span></div><span class="context-time">${timeLabel(item.at)}</span>${Number.isInteger(itemId) && itemId > 0 ? `<button class="delete-item context-delete" data-context-delete="${itemId}" type="button" aria-label="删除这条原文"><span data-icon="trash"></span></button>` : ''}</summary><pre class="context-original">${esc(text)}</pre></details>`;
  }

  function renderContext(error = '') {
    const list = $('#contextList');
    const empty = $('#contextEmpty');
    const count = $('#contextCount');
    const label = $('#contextScopeLabel');
    if (!list || !empty || !count || !label) return;
    const target = contextWindow();
    const meta = contextMeta(target);
    label.textContent = target ? `${target.title || '当前窗口'} · 本机明文` : '选择一个已勾选窗口';
    count.textContent = target ? `${meta.count || state.context.length} 条原文` : '—';
    const opened = new Set(Array.from(list.querySelectorAll('details[open] [data-context-delete]'), node => node.dataset.contextDelete));
    list.innerHTML = error ? `<div class="context-error">${esc(error)}</div>` : state.context.map(contextRow).join('');
    for (const node of list.querySelectorAll('[data-context-delete]')) {
      if (opened.has(node.dataset.contextDelete)) node.closest('details').open = true;
    }
    empty.textContent = error ? '本机原文接口暂不可用' : target ? '当前窗口还没有本机原文' : '先勾选一个窗口';
    empty.classList.toggle('is-hidden', Boolean(error) || state.context.length > 0);
    list.classList.toggle('is-hidden', !error && state.context.length === 0);
    const more = $('#contextMore');
    if (more) {
      more.classList.toggle('is-hidden', Boolean(error) || !state.contextHasMore);
      more.disabled = state.contextLoadingMore;
      more.textContent = state.contextLoadingMore ? '正在读取…' : '读取更早原文';
    }
    installIcons(list);
    $$('[data-context-delete]', list).forEach(button => button.addEventListener('click', async () => {
      const scope = state.contextScope;
      if (scope !== contextWindow()?.id) return;
      const id = Number(button.dataset.contextDelete);
      if (!scope || !Number.isInteger(id) || id <= 0) return;
      button.disabled = true;
      try {
        await post('delete-context', { scope, id });
        showToast('原文已删除');
        await loadContext();
        await loadState();
      } catch (deleteError) {
        button.disabled = false;
        showToast(deleteError.message, true);
      }
    }));
  }

  function ragCardRow(card) {
    const target = ragWindow(card);
    const available = ragCardAvailable(card);
    const availability = available ? '当前已授权' : !card.scope ? '未绑定' : target.known ? '未选中' : '未绑定';
    const category = card.category || '未分类';
    return `<div class="library-row library-row-rag ${available ? 'is-available' : 'is-unavailable'}"><span class="library-type rag" data-icon="library"></span><span class="library-text"><strong class="rag-card-title" title="${esc(card.title || '未命名索引')}">${esc(card.title || '未命名索引')}</strong><span class="rag-card-category">${esc(category)}</span><span class="rag-card-keywords">关键词 ${card.keywords}</span></span><span class="library-meta"><span>${esc(target.label)}</span><span class="rag-availability ${available ? 'is-available' : 'is-unavailable'}">${availability}</span></span><span class="rag-readonly">只读</span></div>`;
  }

  function renderLibrary() {
    renderRepositories();
    state.ragVisible = visibleRagCards();
    const rows = state.library.map(item => `<div class="library-row"><span class="library-type ${item.kind === 'memory' ? 'memory' : ''}" data-icon="${item.kind === 'memory' ? 'spark' : 'bookmark'}"></span><span class="library-text" title="${esc(item.text)}">${esc(item.text)}</span><span class="library-meta">${esc(scopeLabel(item.scope))} · ${timeLabel(item.at)}</span><button class="delete-item" data-delete="${Number(item.id)}" type="button" aria-label="删除记录"><span data-icon="trash"></span></button></div>`).join('');
    const ragRows = state.ragVisible.map(ragCardRow).join('');
    const total = state.library.length + state.ragVisible.length + visibleRepositories().length;
    $('#libraryCount').textContent = `${total} 条记录`;
    $('#libraryEmpty').classList.toggle('is-hidden', total > 0);
    const emptyTitle = $('#libraryEmpty strong');
    const emptyMessage = $('#libraryEmpty span:last-child');
    if (!total && emptyTitle && emptyMessage) {
      if (!state.ragCatalog.available) {
        emptyTitle.textContent = state.ragCatalog.status === 'missing' ? '授权索引目录缺失' : '授权索引当前不可用';
        emptyMessage.textContent = '当前仅展示手动笔记与动态记忆，请检查本机索引目录。';
      } else if (!state.ragCatalog.cards.length) {
        emptyTitle.textContent = '授权索引为空';
        emptyMessage.textContent = '当前仅展示手动笔记与动态记忆。';
      } else if (state.librarySearch || state.libraryScope !== '*') {
        emptyTitle.textContent = '没有匹配的知识或记忆';
        emptyMessage.textContent = '换个关键词或窗口范围。';
      } else {
        emptyTitle.textContent = '还没有知识或记忆';
        emptyMessage.textContent = '添加一条稳定事实，或等待已授权窗口产生可验证记忆。';
      }
    }
    $('#libraryList').innerHTML = rows + ragRows;
    installIcons($('#libraryList'));
    $$('[data-delete]').forEach(button => button.addEventListener('click', async () => { try { await post('delete', { id: Number(button.dataset.delete) }); showToast('记录已删除'); await loadState(); await loadLibrary(); } catch (error) { showToast(error.message, true); } }));
  }

  function fillScopes() {
    const windows = state.data?.windows || []; const selects = [$('#libraryScope'), $('#knowledgeScope')];
    selects.forEach(select => { const current = select.value; select.innerHTML = (select.id === 'libraryScope' ? '<option value="*">全部窗口</option>' : '<option value="*">所有窗口共享（仅填可公开内容）</option>') + windows.map(w => `<option value="${esc(w.id)}">${esc(w.title)}</option>`).join(''); if ([...select.options].some(o => o.value === current)) select.value = current; });
  }

  async function addKnowledge() {
    const text = clampText($('#knowledgeInput').value);
    if (!text.trim()) { showToast('写点内容再保存', true); return; }
    try { await post('knowledge', { text, scope: $('#knowledgeScope').value || '*' }); $('#knowledgeDialog').close(); $('#knowledgeInput').value = ''; showToast('知识已写入'); await loadState(); await loadLibrary(); } catch (error) { showToast(error.message, true); }
  }

  async function forgetScope() {
    const scope = $('#libraryScope').value;
    if (!scope || scope === '*') { showToast('先在上方选择一个窗口', true); return; }
    try { await post('forget', { scope }); showToast('该窗口本机原文与记忆已清除'); await loadState(); await loadLibrary(); await loadContext(); } catch (error) { showToast(error.message, true); }
  }

  function switchView(view) {
    $('.main-content').scrollTop = 0;
    $$('.nav-item').forEach(item => item.classList.toggle('is-active', item.dataset.view === view));
    $$('[data-view-panel]').forEach(panel => panel.classList.toggle('is-visible', panel.dataset.viewPanel === view));
    $('#applyBar').classList.toggle('is-hidden', view !== 'live');
    $('#crumbLabel').textContent = view === 'live' ? '实时监测' : view === 'identity' ? '身份设定' : view === 'usage' ? '用量与限额' : '知识与记忆';
    if (view === 'library') { fillScopes(); loadRepositories(); loadLibrary(); loadContext(); }
    if (view === 'usage') return loadUsage();
  }

  function bind() {
    installIcons();
    const liveLede = $('#view-live .lede');
    if (liveLede) liveLede.textContent = 'Mario 按你的身份设定聊天，需要创作时读取编剧或导演 Skill。';
    $('#voiceTest').addEventListener('click', async () => {
      if (state.personaDirty) { showToast('先保存设定再预览'); return; }
      const button = $('#voiceTest');
      button.disabled = true; button.textContent = '生成中…';
      try { $('#voicePreview').textContent = (await post('preview', {})).reply; }
      catch (error) { showToast(error.message, true); }
      finally { button.disabled = false; button.textContent = '再试一句'; }
    });
    $$('.nav-item').forEach(item => item.addEventListener('click', () => switchView(item.dataset.view)));
    $$('.filter').forEach(item => item.addEventListener('click', () => { $$('.filter').forEach(i => i.classList.remove('is-active')); item.classList.add('is-active'); state.filter = item.dataset.filter; renderWindowList(); }));
    $('#windowSearch').addEventListener('input', event => { state.search = event.target.value.trim(); renderWindowList(); });
    $('#windowGrid').addEventListener('pointerdown', event => { if (event.target.closest('input,select,[data-local-image-confirm],[data-local-image-cancel]')) state.windowInteraction = true; });
    $('#windowGrid').addEventListener('focusin', event => { if (event.target.matches('input,select')) state.windowInteraction = true; });
    $('#windowGrid').addEventListener('focusout', () => { setTimeout(() => { if (!$('#windowGrid :focus')) state.windowInteraction = false; }, 0); });
    $('#windowGrid').addEventListener('click', event => {
      const button = event.target.closest('[data-usage-scope]');
      if (button) focusUsageWindow(button.dataset.usageScope);
    });
    $('#groupCooldownToggle')?.addEventListener('change', event => saveGroupCooldown(event.currentTarget));
    $('#autoOpenPacketsToggle')?.addEventListener('change', event => saveAutoOpenPackets(event.currentTarget));
    $('#codexFallbackToggle')?.addEventListener('change', event => saveCodexFallback(event.currentTarget));
    $('#applyBtn').addEventListener('click', applySelection); $('#pauseBtn').addEventListener('click', togglePause); $('#personaSave').addEventListener('click', savePersona);
    $('#imageServiceLine').addEventListener('click', checkImageService);
    $('#portraitInput')?.addEventListener('change', event => { const file = event.target.files?.[0]; event.target.value = ''; uploadPortrait(file); });
    $('#modelRouteMode')?.addEventListener('change', saveRouting);
    $('#personaInput').addEventListener('input', () => { state.personaDirty = true; updatePersonaCount(); }); $('#adaptiveToggle').addEventListener('change', () => { state.adaptiveDirty = true; savePersona(); });
    $('#librarySearch').addEventListener('input', event => { clearTimeout(state.librarySearchTimer); state.librarySearch = event.target.value.trim(); renderRepositories(); state.librarySearchTimer = setTimeout(loadLibrary, 280); });
    $('#libraryScope').addEventListener('change', event => { state.libraryScope = event.target.value; state.library = []; renderLibrary(); loadLibrary(); loadContext(); });
    $('#contextSearch').addEventListener('input', event => { clearTimeout(state.contextSearchTimer); state.contextSearch = event.target.value.trim(); state.context = []; state.contextHasMore = false; state.contextSearchTimer = setTimeout(loadContext, 220); });
    $('#contextMore').addEventListener('click', () => loadContext({ more: true }));
    $('#addKnowledgeBtn').addEventListener('click', () => { fillScopes(); $('#knowledgeScope').value = state.libraryScope; $('#knowledgeDialog').showModal(); }); $('#knowledgeSave').addEventListener('click', event => { event.preventDefault(); addKnowledge(); }); $('#forgetBtn').addEventListener('click', forgetScope);
    $('#usageDate').addEventListener('change', event => { state.usageDate = event.target.value || localDay(); loadUsage({ date: state.usageDate, force: true }); });
    $('#usagePreviousDay').addEventListener('click', () => {
      const date = new Date(`${state.usageDate || localDay()}T12:00:00`);
      date.setDate(date.getDate() - 1);
      state.usageDate = date.toISOString().slice(0, 10);
      loadUsage({ date: state.usageDate, force: true });
    });
    $('#usageNextDay').addEventListener('click', () => {
      const date = new Date(`${state.usageDate || localDay()}T12:00:00`);
      date.setDate(date.getDate() + 1);
      const next = date.toISOString().slice(0, 10);
      if (next > localDay()) return;
      state.usageDate = next;
      loadUsage({ date: state.usageDate, force: true });
    });
    $('#usageTodayButton').addEventListener('click', () => { state.usageDate = localDay(); loadUsage({ date: state.usageDate, force: true }); });
    $('#usageBreakdown').addEventListener('click', event => {
      const link = event.target.closest('[data-usage-jump]');
      if (link) focusUsageWindow(link.dataset.usageJump);
    });
    $('#usageWindowList').addEventListener('input', event => {
      const form = event.target.closest('[data-usage-limit-form]');
      if (form) markUsageDraft(form);
    });
    $('#usageWindowList').addEventListener('submit', event => {
      const form = event.target.closest('[data-usage-limit-form]');
      if (!form) return;
      event.preventDefault();
      saveUsageLimits(form);
    });
    $('#usageWindowList').addEventListener('click', event => {
      const reset = event.target.closest('[data-usage-limit-reset]');
      if (reset) {
        const form = reset.closest('[data-usage-limit-form]');
        $$('[data-limit-field]', form).forEach(input => { input.value = ''; });
        markUsageDraft(form, '已清空，保存后生效');
      }
    });
  }

  async function boot() {
    bind();
    async function poll() {
      await loadState();
      state.pollTimer = setTimeout(poll, document.hidden ? 1000 : POLL_MS);
    }
    await poll();
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
