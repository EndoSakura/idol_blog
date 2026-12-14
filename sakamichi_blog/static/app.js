/* Sakamichi Blog Grabber & Monitor — PC + iOS Safari PWA Frontend */

const state = {
  tab: "feed",
  sites: {},
  members: [],
  posts: [],
  postsOffset: 0,
  gallery: [],
  config: null,
  monitor: null,
  access: null,
  feedFilter: { site: "", starred: false, downloaded: false },
  gallerySite: "",
  galleryQuery: "",
  gallerySource: "all",
  ig: {
    posts: [],
    stories: [],
    offset: 0,
    groupAccounts: [],
    site: "",
    starred: false,
    downloaded: false,
    contentKind: "posts",
    handle: "",
    memberLabel: "",
    grabbing: false,
    grabbingStories: false,
  },
  tiktok: { videos: [], offset: 0, hasMore: false, site: "", downloaded: false, memberKey: "", memberLabel: "", q: "" },
  youtube: { videos: [], offset: 0, channels: [], site: "", channelKey: "", memberKey: "", memberLabel: "", q: "" },
  x: {
    posts: [],
    offset: 0,
    hasMore: false,
    sources: { by_site: {}, accounts: [], tags: [] },
    site: "",
    sourceType: "",
    sourceKey: "",
    hasMedia: false,
    downloaded: false,
    q: "",
    mgrOpen: false,
  },
  tabRefresh: {
    debounceTimer: null,
    inflight: {},
    lastDoneAt: {},
    pillTimers: {},
    seq: 0,
  },
  memberFilter: { site: "", starred: false, q: "" },
  memberHub: {
    siteId: "",
    memberId: "",
    subTab: "overview",
    data: null,
    prevTab: "members",
    prevScrollY: 0,
    loading: false,
    syncing: false,
    syncNote: "",
    syncedAt: {},
  },
  lightbox: { items: [], index: 0, mode: "fit" },
  reader: {
    kind: "blog",
    post: null,
    openKey: "",
    langMode: localStorage.getItem("sakamichi_lang_mode") || "bilingual",
    layoutMode: "strip",
    textExpanded: false,
    translating: false,
  },
  aliasEditingKey: "",
  grabbing: false,
  sse: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function decodeHtmlEntities(s) {
  return String(s ?? "")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ");
}

function safeHref(url) {
  const s = String(url ?? "").trim();
  return /^https?:\/\//i.test(s) ? esc(s) : "#";
}

function zipUrl(siteId, postId) {
  return `/api/zip/${encodeURIComponent(siteId)}/${encodeURIComponent(postId)}`;
}

function igZipUrl(siteId, shortcode) {
  return `/api/ig/zip/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}`;
}

function igLocalImgUrl(siteId, shortcode, idx, download = false, thumb = false) {
  const qs = download ? "?download=1" : thumb ? "?thumb=1" : "";
  return `/api/ig/image/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}/${idx}${qs}`;
}

function igPreviewUrl(siteId, shortcode, idx = 1, thumb = false) {
  return `/api/ig/preview/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}/${idx}${thumb ? "?thumb=1" : ""}`;
}

function igVideoUrl(siteId, shortcode, idx = "", download = false) {
  const base = idx
    ? `/api/ig/video/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}/${idx}`
    : `/api/ig/video/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}`;
  return `${base}${download ? "?download=1" : ""}`;
}

function xLocalImgUrl(siteId, tweetId, idx, download = false, thumb = false) {
  const qs = download ? "?download=1" : thumb ? "?thumb=1" : "";
  return `/api/x/image/${encodeURIComponent(siteId)}/${encodeURIComponent(tweetId)}/${idx}${qs}`;
}

function xPreviewUrl(siteId, tweetId, idx = 1, thumb = false) {
  return `/api/x/preview/${encodeURIComponent(siteId)}/${encodeURIComponent(tweetId)}/${idx}${thumb ? "?thumb=1" : ""}`;
}

function xAvatarUrl(rawUrl) {
  if (!rawUrl) return "";
  return `/api/x/avatar?url=${encodeURIComponent(rawUrl)}`;
}

function xZipUrl(siteId, tweetId) {
  return `/api/x/zip/${encodeURIComponent(siteId)}/${encodeURIComponent(tweetId)}`;
}

function fmtShortTime(pub) {
  const s = String(pub || "").trim();
  if (s.length >= 16) return s.slice(5, 16);
  if (s.length >= 10) return s.slice(5, 10);
  return s;
}

async function copyPostImagesForQQ(kind, siteId, id, url = "", triggerBtn = null) {
  const prevText = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = prevText.length <= 3 ? "⏳" : "复制中...";
  }
  try {
    const endpoint =
      kind === "ig"
        ? "/api/ig/posts/copy-images"
        : kind === "x"
        ? "/api/x/posts/copy-images"
        : "/api/posts/copy-images";
    const body =
      kind === "ig"
        ? { site_id: siteId, shortcode: id }
        : kind === "x"
        ? { site_id: siteId, tweet_id: id }
        : { site_id: siteId, post_id: id, url: url || "" };
    const res = await api(endpoint, { method: "POST", body });
    const acts = [];
    if (res.saved_dir) {
      acts.push({ label: "📂 打开文件夹", onClick: () => openFolder(res.saved_dir) });
    }
    toast(res.message || `已复制 ${res.count || 0} 张原图到剪贴板，去 QQ 按 Ctrl+V 即可发送！`, "ok", acts);
    if (kind === "ig") {
      if (state.tab === "instagram") loadIgPosts(true).catch(() => {});
    } else if (kind === "x") {
      if (state.tab === "x") loadXPosts(true).catch(() => {});
    } else {
      if (state.tab === "feed") loadPosts(true).catch(() => {});
    }
    if (state.tab === "member-detail") loadMemberHub({ silent: true }).catch(() => {});
    if (res.post && !$("#postModal").classList.contains("hidden")) {
      const openKey = kind === "ig" ? `ig:${siteId}:${id}` : kind === "x" ? `x:${siteId}:${id}` : `${siteId}:${id}`;
      if (state.reader.openKey === openKey) {
        if (kind === "ig") renderIgModalContent(res.post);
        else if (kind === "x") renderXModalContent(res.post);
        else renderPostModalContent(res.post);
      }
    }
    return res;
  } catch (err) {
    toast(`复制图片失败：${err.message}`, "err");
    return null;
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = prevText;
    }
  }
}

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {}
  }
  // Fallback for iOS Safari / plain LAN HTTP where navigator.clipboard is unavailable
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {}
  ta.remove();
  return ok;
}

function siteLabel(siteId) {
  if (state.sites[siteId]?.name_zh) return state.sites[siteId].name_zh;
  return siteId === "sakurazaka46"
    ? "樱坂46"
    : siteId === "hinatazaka46"
    ? "日向坂46"
    : siteId === "nogizaka46"
    ? "乃木坂46"
    : siteId === "bokuao"
    ? "仆青"
    : siteId === "following"
    ? "我的关注"
    : siteId === "other"
    ? "其他"
    : siteId;
}

function siteBadge(siteId) {
  const cls =
    siteId === "sakurazaka46"
      ? "badge-sakura"
      : siteId === "hinatazaka46"
      ? "badge-hinata"
      : siteId === "nogizaka46"
      ? "badge-nogi"
      : siteId === "bokuao"
      ? "badge-bokuao"
      : "badge-hinata";
  return `<span class="badge ${cls}">${esc(siteLabel(siteId))}</span>`;
}

function proxyImg(url, thumb = false) {
  if (!url) return "";
  if (url.startsWith("/")) return url;
  return `/api/proxy-image?url=${encodeURIComponent(url)}${thumb ? "&thumb=1" : ""}`;
}

function localImgUrl(siteId, postId, idx, download = false, thumb = false) {
  const qs = download ? "?download=1" : thumb ? "?thumb=1" : "";
  return `/api/image/${encodeURIComponent(siteId)}/${encodeURIComponent(postId)}/${idx}${qs}`;
}

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body === "object") {
    opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
    opts.body = JSON.stringify(opts.body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (err) {
    renderDisconnectedState();
    throw new Error("无法连接本地服务（请确认后端服务已启动）");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.candidates) {
    throw new Error(data.error || data.message || `HTTP ${res.status}`);
  }
  return data;
}

function renderDisconnectedState() {
  const dot = $("#monitorDot");
  const label = $("#monitorLabel");
  if (dot) {
    dot.classList.remove("on");
    dot.classList.add("err");
  }
  if (label) {
    label.textContent = "服务已断开 · 请重新启动";
  }
}

function toast(msg, kind = "", actions = [], duration = 0) {
  const stack = $("#toastStack");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  const hasActions = Array.isArray(actions) && actions.length > 0;
  const ttl = duration || (hasActions ? 9500 : 3800);

  const row = document.createElement("div");
  row.className = "toast-row";
  const msgEl = document.createElement("div");
  msgEl.className = "toast-msg";
  msgEl.textContent = msg;
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.textContent = "✕";
  closeBtn.setAttribute("aria-label", "关闭提示");
  row.append(msgEl, closeBtn);
  el.appendChild(row);

  let timer = null;
  const dismiss = () => {
    clearTimeout(timer);
    el.style.opacity = "0";
    el.style.transition = "opacity 0.22s";
    setTimeout(() => el.remove(), 230);
  };
  closeBtn.addEventListener("click", dismiss);

  if (hasActions) {
    const actWrap = document.createElement("div");
    actWrap.className = "toast-actions";
    actions.forEach((act) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `toast-act-btn${act.primary ? " primary" : ""}`;
      btn.textContent = act.label;
      btn.addEventListener("click", () => {
        try {
          act.onClick?.();
        } finally {
          if (act.dismiss !== false) dismiss();
        }
      });
      actWrap.appendChild(btn);
    });
    el.appendChild(actWrap);
  }

  const startTimer = () => {
    clearTimeout(timer);
    timer = setTimeout(dismiss, ttl);
  };
  el.addEventListener("mouseenter", () => clearTimeout(timer));
  el.addEventListener("mouseleave", startTimer);

  stack.appendChild(el);
  startTimer();
}

/* ============ Theme ============ */
function initTheme() {
  const saved = localStorage.getItem("sakamichi_theme");
  const dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("#btnTheme").textContent = dark ? "☀️" : "🌙";
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("sakamichi_theme", next);
  $("#btnTheme").textContent = next === "dark" ? "☀️" : "🌙";
}

/* ============ Tabs & Active-Refresh Controller ============ */
const DEFAULT_TAB_COOLDOWNS = {
  feed: 90,
  instagram: 300,
  tiktok: 300,
  youtube: 600,
  x: 180,
};

function setTabSyncPill(tab, text, mode = "") {
  const pill = $(`#syncPill-${tab}`);
  if (!pill) return;
  clearTimeout(state.tabRefresh.pillTimers[tab]);
  if (!text) {
    pill.classList.add("hidden");
    pill.classList.remove("syncing", "ok");
    pill.textContent = "";
    return;
  }
  pill.textContent = text;
  pill.classList.remove("hidden", "syncing", "ok");
  if (mode) pill.classList.add(mode);
  if (mode !== "syncing") {
    state.tabRefresh.pillTimers[tab] = setTimeout(() => {
      pill.classList.add("hidden");
    }, 3800);
  }
}

function scheduleTabBackgroundRefresh(tab, { siteId = "", force = false } = {}) {
  const refreshable = ["feed", "instagram", "tiktok", "youtube", "x"];
  if (!refreshable.includes(tab)) return;
  const cfg = state.config?.tab_refresh || {};
  if (!force && cfg.enabled === false) return;

  clearTimeout(state.tabRefresh.debounceTimer);
  const mySeq = ++state.tabRefresh.seq;
  const debounceMs = force ? 0 : Math.max(250, Number(cfg.debounce_ms ?? 800));

  state.tabRefresh.debounceTimer = setTimeout(async () => {
    if (mySeq !== state.tabRefresh.seq && !force) return;
    if (state.tab !== tab) return;
    if (state.tabRefresh.inflight[tab]) return;

    const cooldownKey = tab === "x" ? `x:${siteId || "all"}` : tab;
    const cdSec = Number(cfg.cooldown_seconds?.[tab] ?? DEFAULT_TAB_COOLDOWNS[tab] ?? 180);
    const lastTs = Math.max(
      state.tabRefresh.lastDoneAt[cooldownKey] || 0,
      tab === "x" && siteId ? state.tabRefresh.lastDoneAt["x:all"] || 0 : 0
    );
    if (!force && cdSec > 0 && lastTs > 0 && Date.now() - lastTs < cdSec * 1000) {
      return;
    }

    state.tabRefresh.inflight[tab] = true;
    setTabSyncPill(tab, tab === "x" ? "🔄 正在拉取最新 X..." : "🔄 后台检查更新...", "syncing");
    try {
      const res = await api("/api/tabs/refresh", {
        method: "POST",
        body: { tab, site_id: siteId || null, force },
      });
      if (!res.skipped) {
        state.tabRefresh.lastDoneAt[cooldownKey] = Date.now();
      }
      if (res.stats) renderStats(res.stats);

      const newCnt = Number(res.new_count || 0);
      if (state.tab === tab) {
        if (newCnt > 0 || (tab === "x" && !state.x.posts.length && res.fetched > 0)) {
          if (tab === "feed") await loadPosts(true).catch(() => {});
          else if (tab === "instagram") await loadIgPosts(true).catch(() => {});
          else if (tab === "tiktok") await loadTiktokVideos(true).catch(() => {});
          else if (tab === "youtube") await loadYoutubeVideos(true).catch(() => {});
          else if (tab === "x") await loadXPosts(true).catch(() => {});
        }
        if (res.skipped) {
          setTabSyncPill(tab, "", "");
        } else if (newCnt > 0) {
          setTabSyncPill(tab, `✨ 已更新 +${newCnt} 条`, "ok");
        } else {
          setTabSyncPill(tab, "✓ 已是最新", "ok");
        }
      } else {
        setTabSyncPill(tab, "", "");
      }
    } catch {
      if (state.tab === tab) {
        setTabSyncPill(tab, "⚠️ 后台刷新受限", "");
      } else {
        setTabSyncPill(tab, "", "");
      }
    } finally {
      state.tabRefresh.inflight[tab] = false;
    }
  }, debounceMs);
}

function updateGlobalRefreshBtn(tab) {
  const b = $("#btnCheckNow");
  if (!b) return;
  const label = b.querySelector(".hide-sm") || b;
  const map = {
    feed: ["刷新博客", "立即检查四团官网最新博客"],
    instagram: ["刷新 IG", "刷新当前筛选分类（含我的关注）的最新 IG 帖子"],
    "hinata-msg": ["刷新 MSG", "同步大野 愛実最新日向坂 Message"],
    gallery: ["刷新画廊", "重新加载本地图片画廊"],
    tiktok: ["刷新 TikTok", "同步四团官方最新 TikTok 视频"],
    youtube: ["刷新 YouTube", "同步四团官方 YouTube 频道视频"],
    x: ["刷新 X", "刷新 X 第三方动态"],
    members: ["刷新成员", "重新加载成员列表"],
    schedule: ["刷新日程", "同步三坂道与仆青官网最新 Live 日程"],
    stats: ["刷新统计", "重新统计全站多维度数据"],
    settings: ["检查更新", "检查官方博客更新"],
  };
  const [txt, tip] = map[tab] || ["刷新当前", "刷新当前页面数据"];
  label.textContent = txt;
  b.title = tip;
}

function bumpTabBadge(tab, delta = 1) {
  if (!tab || state.tab === tab) return;
  const pill = document.querySelector(`.nav-pill[data-tab="${tab}"]`);
  if (!pill) return;
  let badge = pill.querySelector(".nav-badge");
  if (!badge) {
    badge = document.createElement("span");
    badge.className = "nav-badge";
    badge.dataset.cnt = "0";
    pill.appendChild(badge);
  }
  const next = (Number(badge.dataset.cnt || 0) || 0) + delta;
  badge.dataset.cnt = String(next);
  badge.textContent = next > 99 ? "99+" : `+${next}`;
}

function clearTabBadge(tab) {
  if (!tab) return;
  document.querySelector(`.nav-pill[data-tab="${tab}"] .nav-badge`)?.remove();
}

const _READ_STORAGE_KEY = "sakamichi_read_keys_v1";
const _readSet = (() => {
  try {
    const arr = JSON.parse(localStorage.getItem(_READ_STORAGE_KEY) || "[]");
    return new Set(Array.isArray(arr) ? arr : []);
  } catch {
    return new Set();
  }
})();

function isItemRead(key) {
  return Boolean(key && _readSet.has(key));
}

function markItemRead(key) {
  if (!key || _readSet.has(key)) return;
  _readSet.add(key);
  try {
    const arr = Array.from(_readSet).slice(-800);
    localStorage.setItem(_READ_STORAGE_KEY, JSON.stringify(arr));
  } catch {}
}

function switchTab(tab, opts = {}) {
  state.tab = tab;
  clearTabBadge(tab);
  updateGlobalRefreshBtn(tab);
  if (tab !== "member-detail") {
    try {
      localStorage.setItem("sakamichi_active_tab", tab);
    } catch {}
  }
  $$(".tab-panel").forEach((el) => el.classList.toggle("active", el.id === `tab-${tab}`));
  const navHighlight = tab === "member-detail" ? "members" : tab;
  $$(".nav-pill, .mtab").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === navHighlight));
  $("#heroSection").classList.toggle(
    "hidden",
    tab !== "feed" && tab !== "members"
  );
  if (tab !== "member-detail" && !opts.keepHash && location.hash.startsWith("#member/")) {
    try {
      history.replaceState(null, "", location.pathname + location.search);
    } catch {}
  }
  if (tab === "feed") {
    scheduleTabBackgroundRefresh("feed", { siteId: state.feedFilter.site || "" });
  }
  if (tab === "hinata-msg") {
    loadHinataMessages().catch(() => {});
  }
  if (tab === "stats") {
    loadStatsDashboard().catch(() => {});
  }
  if (tab === "instagram") {
    renderIgQuickChips();
    renderIgAccountsBar();
    loadIgAuthStatus().catch(() => {});
    loadIgPosts(true).catch(() => {});
    scheduleTabBackgroundRefresh("instagram", { siteId: state.ig.site || "" });
  }
  if (tab === "gallery") loadGallery().catch(() => {});
  if (tab === "tiktok") {
    loadTiktokVideos().catch(() => {});
    loadTkAutoDlMembers().catch(() => {});
    loadTkAuthStatus().catch(() => {});
    scheduleTabBackgroundRefresh("tiktok", { siteId: state.tiktok.site || "" });
  }
  if (tab === "youtube") {
    loadYoutubeVideos().catch(() => {});
    scheduleTabBackgroundRefresh("youtube", { siteId: state.youtube.site || "" });
  }
  if (tab === "x") {
    renderXSourcesBar();
    loadXPosts(true).catch(() => {});
    scheduleTabBackgroundRefresh("x", { siteId: state.x.site || "" });
  }
  if (tab === "members") renderMembers();
  if (tab === "schedule") loadLiveSchedule().catch(() => {});
  if (tab === "settings") {
    loadNotifications().catch(() => {});
    loadCacheStats();
    loadAuthOverview().catch(() => {});
  }
}

/* Re-pull the list of whichever tab is currently visible. */
function refreshActiveTabView() {
  if (state.tab === "feed") return loadPosts(true);
  if (state.tab === "instagram") return loadIgPosts(true);
  if (state.tab === "tiktok") return loadTiktokVideos(true);
  if (state.tab === "youtube") return loadYoutubeVideos(true);
  if (state.tab === "x") return loadXPosts(true);
  if (state.tab === "gallery") return loadGallery();
  return Promise.resolve();
}

/* Keep the proxy fields visibly tied to the master switch. */
function syncProxyInputsState() {
  const on = Boolean($("#cfgProxyEnabled")?.checked);
  ["#cfgProxy", "#cfgProxyHosts", "#btnTestProxy"].forEach((sel) => {
    const el = $(sel);
    if (el) el.disabled = !on;
  });
  const wrap = $("#cfgProxy")?.closest("label");
  if (wrap) wrap.style.opacity = on ? "1" : "0.5";
  const wrap2 = $("#cfgProxyHosts")?.closest("label");
  if (wrap2) wrap2.style.opacity = on ? "1" : "0.5";
}

/* Show a muted explanation when a source has no older pages left (instead of a bare gap). */
function setLoadMoreHint(hintId, hasMore, text) {
  const el = document.getElementById(hintId);
  if (!el) return;
  if (hasMore || !text) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = text;
  el.classList.remove("hidden");
}

/* ============ Bootstrap & SSE ============ */
async function bootstrap() {
  const blogGrid = $("#blogGrid");
  if (blogGrid && !state.posts.length) renderSkeletonGrid(blogGrid, 8, "card");

  const [data, memData, postData] = await Promise.all([
    api("/api/bootstrap"),
    api("/api/members"),
    api("/api/posts?limit=16&offset=0"),
  ]);

  state.config = data.config;
  state.monitor = data.monitor;
  state.access = data.access;
  state.youtube.channels = data.youtube_channels || [];
  state.ig.groupAccounts = data.ig_group_accounts || [];
  state.x.sources = data.x_sources || { by_site: {}, accounts: [], tags: [] };
  (data.sites || []).forEach((s) => (state.sites[s.site_id] = s));
  renderMonitorStatus(data.monitor);
  renderStats(postData.stats || data.stats);
  renderCacheStats(data.cache);
  renderYoutubeChannelBar();
  renderXSourcesBar();
  populateSettingsForm(data.config);
  renderPhoneModalData(data.access);

  state.members = memData.members || [];
  renderQuickChips();
  renderIgQuickChips();
  if (state.tab === "instagram") renderIgAccountsBar();
  if (state.tab === "members") renderMembers();

  const batch = postData.posts || [];
  state.posts = batch;
  state.postsOffset = state.posts.length;
  renderPosts();
  const hasMore = postData.has_more !== undefined ? Boolean(postData.has_more) : batch.length >= 16;
  $("#btnLoadMorePosts")?.classList.toggle("hidden", !hasMore);

  connectSSE();
  handleMemberHashRoute();
  if (!location.hash.startsWith("#member/")) {
    try {
      const savedTab = localStorage.getItem("sakamichi_active_tab");
      if (savedTab && savedTab !== "feed" && $(`#tab-${savedTab}`)) {
        switchTab(savedTab);
      }
    } catch {}
  }
  if (state.tab === "feed") {
    scheduleTabBackgroundRefresh("feed", { siteId: state.feedFilter.site || "" });
  }
}

function renderStats(stats) {
  if (!stats) return;
  const igStoryNote = stats.ig_stories ? `(含快拍${stats.ig_stories})` : "";
  const igPart = stats.ig_posts ? ` · IG ${stats.ig_posts}${igStoryNote}` : "";
  const tkPart = stats.tiktok_videos ? ` · TikTok ${stats.tiktok_videos}` : "";
  const ytPart = stats.youtube_videos ? ` · YouTube ${stats.youtube_videos}` : "";
  const xPart = stats.x_posts ? ` · X ${stats.x_posts}` : "";
  $("#statsSummary").textContent = `成员 ${stats.members} · 博客 ${stats.posts} · 原图 ${stats.downloaded_images}${igPart}${tkPart}${ytPart}${xPart}`;
}

function renderMonitorStatus(mon) {
  if (!mon) return;
  state.monitor = mon;
  const dot = $("#monitorDot");
  const label = $("#monitorLabel");
  const toggleBtn = $("#btnToggleMonitor");
  if (mon.running) {
    dot.classList.remove("err");
    dot.classList.add("on");
    label.textContent = mon.last_check_at
      ? `监控中 · 上次 ${mon.last_check_at.slice(11)}`
      : `监控中 · 每${mon.interval_seconds}秒`;
    if (toggleBtn) toggleBtn.textContent = "暂停监控";
  } else {
    dot.classList.remove("on", "err");
    label.textContent = "监控已暂停";
    if (toggleBtn) toggleBtn.textContent = "开启监控";
  }
}

function connectSSE() {
  if (!window.EventSource) return;
  if (state.sse) {
    try {
      state.sse.close();
    } catch {}
  }
  let wasDisconnected = false;
  const es = new EventSource("/api/events");
  state.sse = es;
  es.onopen = () => {
    if (wasDisconnected) {
      wasDisconnected = false;
      toast("已重新连接到本地服务", "ok");
      loadMembers().catch(() => {});
      if (state.tab === "feed") loadPosts(true).catch(() => {});
      if (state.tab === "instagram") loadIgPosts(true).catch(() => {});
      if (state.tab === "gallery") loadGallery().catch(() => {});
      if (state.tab === "tiktok") loadTiktokVideos().catch(() => {});
      if (state.tab === "settings") {
        loadNotifications().catch(() => {});
        loadCacheStats();
      }
    }
  };
  es.onerror = () => {
    wasDisconnected = true;
    renderDisconnectedState();
  };
  es.addEventListener("monitor_status", (e) => {
    try {
      renderMonitorStatus(JSON.parse(e.data));
    } catch {}
  });
  es.addEventListener("new_post", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const acts = [];
      if (ev.site_id && ev.post_id && ev.post_id !== "test") {
        acts.push({
          label: "📖 查看 / 翻译",
          primary: true,
          onClick: () => openPostModal(ev.site_id, ev.post_id),
        });
      }
      if (ev.saved_dir) {
        acts.push({
          label: "📂 打开文件夹",
          onClick: () => openFolder(ev.saved_dir),
        });
      }
      toast(`${ev.headline} ${ev.summary}`, "ok", acts);
      bumpTabBadge("feed", 1);
      if (window.Notification && Notification.permission === "granted" && state.config?.notifications?.browser_push) {
        new Notification(ev.headline, { body: ev.summary });
      }
      loadPosts(true);
      if (state.tab === "gallery") loadGallery().catch(() => {});
      if (state.tab === "settings") loadNotifications().catch(() => {});
    } catch {}
  });
  es.addEventListener("post_grabbed", () => {
    loadPosts(true);
    if (state.tab === "gallery" && (state.gallerySource === "blog" || state.gallerySource === "all")) loadGallery().catch(() => {});
    if (state.tab === "member-detail") loadMemberHub({ silent: true }).catch(() => {});
  });
  es.addEventListener("new_ig_post", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const acts = [];
      if (ev.site_id && ev.shortcode) {
        acts.push({
          label: "📖 查看 / 翻译",
          primary: true,
          onClick: () => openIgPostModal(ev.site_id, ev.shortcode),
        });
      }
      if (ev.saved_dir) {
        acts.push({
          label: "📂 打开文件夹",
          onClick: () => openFolder(ev.saved_dir),
        });
      }
      toast(`${ev.headline} ${ev.summary}`, "ok", acts);
      bumpTabBadge("feed", 1);
      if (window.Notification && Notification.permission === "granted" && state.config?.notifications?.browser_push) {
        new Notification(ev.headline, { body: ev.summary });
      }
      if (state.tab === "instagram") loadIgPosts(true).catch(() => {});
      if (state.tab === "gallery" && (state.gallerySource === "ig" || state.gallerySource === "all")) loadGallery().catch(() => {});
      if (state.tab === "settings") loadNotifications().catch(() => {});
    } catch {}
  });
  es.addEventListener("ig_post_grabbed", () => {
    if (state.tab === "instagram") loadIgPosts(true).catch(() => {});
    if (state.tab === "gallery" && (state.gallerySource === "ig" || state.gallerySource === "all")) loadGallery().catch(() => {});
    if (state.tab === "member-detail") loadMemberHub({ silent: true }).catch(() => {});
  });
  es.addEventListener("x_post_grabbed", () => {
    if (state.tab === "x") loadXPosts(true).catch(() => {});
  });
  es.addEventListener("new_tiktok_video", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const acts = [{ label: "🎬 查看 TikTok", primary: true, onClick: () => switchTab("tiktok") }];
      if (ev.saved_dir) acts.push({ label: "📂 打开文件夹", onClick: () => openFolder(ev.saved_dir) });
      toast(`${ev.headline} ${ev.summary}`, "ok", acts);
      bumpTabBadge("feed", 1);
      if (window.Notification && Notification.permission === "granted" && state.config?.notifications?.browser_push) {
        new Notification(ev.headline, { body: ev.summary });
      }
      if (state.tab === "tiktok") loadTiktokVideos().catch(() => {});
      if (state.tab === "settings") loadNotifications().catch(() => {});
    } catch {}
  });
  es.addEventListener("new_youtube_video", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const acts = [{ label: "📺 查看 YouTube", primary: true, onClick: () => switchTab("youtube") }];
      toast(`${ev.headline} ${ev.summary}`, "ok", acts);
      bumpTabBadge("feed", 1);
      if (window.Notification && Notification.permission === "granted" && state.config?.notifications?.browser_push) {
        new Notification(ev.headline, { body: ev.summary });
      }
      if (state.tab === "youtube") loadYoutubeVideos().catch(() => {});
      if (state.tab === "settings") loadNotifications().catch(() => {});
    } catch {}
  });
  es.addEventListener("tiktok_progress", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const label = `HD ${ev.percent}% (${formatBytes(ev.done_bytes)}/${formatBytes(ev.total_bytes)})`;
      (state.tiktok.activeDownloads ||= {})[`${ev.site_id}:${ev.video_id}`] = label;
      const card = document.querySelector(`.tk-card[data-site="${CSS.escape(ev.site_id)}"][data-vid="${CSS.escape(ev.video_id)}"]`);
      const btn = card?.querySelector('.tk-actions [data-action="download"]');
      if (btn) {
        btn.disabled = true;
        btn.textContent = label;
      }
    } catch {}
  });
  es.addEventListener("tiktok_downloaded", (e) => {
    try {
      const v = JSON.parse(e.data);
      if (state.tiktok.activeDownloads) {
        delete state.tiktok.activeDownloads[`${v.site_id}:${v.video_id}`];
      }
      const acts = [];
      const openTarget = v.hd_local_path || v.saved_dir;
      if (openTarget) {
        acts.push({
          label: "📂 打开文件夹",
          primary: true,
          onClick: () => openFolder(openTarget),
        });
      }
      acts.push({
        label: "▶️ 立即播放",
        onClick: () => openVideoPlayer(v),
      });
      toast(
        `HD 原视频下载完成：${(v.matched_member_names || []).join("/") || siteLabel(v.site_id)} (${formatBytes(v.hd_size_bytes)})`,
        "ok",
        acts,
        12000
      );
    } catch {}
    if (state.tab === "tiktok") loadTiktokVideos().catch(() => {});
    if (state.tab === "member-detail") loadMemberHub({ silent: true }).catch(() => {});
  });
  es.addEventListener("tiktok_error", (e) => {
    try {
      const ev = JSON.parse(e.data);
      toast(`HD 视频下载失败：${ev.error}`, "err");
      if (state.tab === "tiktok") loadTiktokVideos();
    } catch {}
  });
}

// Recover SSE & refresh state automatically when returning to iOS Safari / PWA from background
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  if (!state.sse || state.sse.readyState === EventSource.CLOSED) {
    connectSSE();
  }
  api("/api/monitor/status").then(renderMonitorStatus).catch(() => {});
  if (state.tab === "feed") loadPosts(true).catch(() => {});
});

/* ============ Quick Search & Grab ============ */
let acTimer = null;
let acSeq = 0;

function renderQuickChips() {
  const wrap = $("#quickChips");
  const starred = state.members.filter((m) => m.starred);
  const popularNames = ["山下瞳月", "森田光", "田村保乃", "山崎天", "金村美玖", "小坂菜绪", "正源司阳子", "藤嶌果步"];
  let chips = starred.slice(0, 10);
  if (chips.length < 6) {
    for (const zh of popularNames) {
      const found = state.members.find((m) => m.name_zh === zh && !chips.some((c) => c.member_key === m.member_key));
      if (found) chips.push(found);
      if (chips.length >= 8) break;
    }
  }
  wrap.innerHTML = chips
    .map((m) => {
      const dotCls =
        m.site_id === "sakurazaka46"
          ? "dot-sakura"
          : m.site_id === "nogizaka46"
          ? "dot-nogi"
          : m.site_id === "bokuao"
          ? "dot-bokuao"
          : "dot-hinata";
      const star = m.starred ? "★ " : "";
      return `<button class="qchip" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}" data-name="${esc(m.name_zh || m.name_ja)}">
        <span class="dot ${dotCls}"></span>${star}${esc(m.name_zh || m.name_ja)}
      </button>`;
    })
    .join("");

  wrap.querySelectorAll(".qchip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#quickSearchInput").value = btn.dataset.name;
      grabMember({ site_id: btn.dataset.site, member_id: btn.dataset.id });
    });
  });
}

async function handleAutocomplete() {
  const q = $("#quickSearchInput").value.trim();
  const box = $("#autocompleteList");
  const seq = ++acSeq;
  if (!q) {
    box.classList.add("hidden");
    return;
  }
  try {
    const data = await api(`/api/members?q=${encodeURIComponent(q)}`);
    if (seq !== acSeq) return; // Discard stale out-of-order response
    const items = (data.members || []).slice(0, 8);
    if (!items.length) {
      box.innerHTML = `<div class="ac-item"><div class="ac-main"><div class="ac-meta">未找到匹配「${esc(q)}」的成员</div></div></div>`;
      box.classList.remove("hidden");
      return;
    }
    box.innerHTML = items
      .map((m) => {
        const av = m.avatar_url ? proxyImg(m.avatar_url) : "";
        const aliases = (m.aliases || []).slice(0, 5).join(" / ");
        return `<div class="ac-item" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}" data-zh="${esc(m.name_zh)}">
          ${av ? `<img class="ac-avatar" src="${av}" loading="lazy" alt="" />` : `<div class="ac-avatar"></div>`}
          <div class="ac-main">
            <div class="ac-name-row">
              <span class="ac-zh">${esc(m.name_zh || m.name_ja)}</span>
              <span class="ac-ja">${esc(m.name_ja)}</span>
              ${siteBadge(m.site_id)}
            </div>
            <div class="ac-meta">别名: ${esc(aliases)}${m.latest_update_hint ? ` · 最近更新 ${esc(m.latest_update_hint)}` : ""}</div>
          </div>
          <button type="button" class="primary-btn small ac-grab-btn">抓图</button>
        </div>`;
      })
      .join("");
    box.classList.remove("hidden");

    box.querySelectorAll(".ac-item").forEach((row) => {
      row.addEventListener("click", () => {
        box.classList.add("hidden");
        $("#quickSearchInput").value = row.dataset.zh;
        grabMember({ site_id: row.dataset.site, member_id: row.dataset.id });
      });
    });
  } catch {
    if (seq === acSeq) box.classList.add("hidden");
  }
}

async function grabMember(payload) {
  if (state.grabbing) {
    toast("正在抓取中，请稍候...");
    return;
  }
  const btn = $("#btnQuickGrab");
  const count = Number($("#grabCount").value || 1);
  const panel = $("#grabResultPanel");
  $("#autocompleteList").classList.add("hidden");
  state.grabbing = true;
  btn.disabled = true;
  btn.textContent = "抓取中...";

  try {
    const res = await api("/api/grab-member", {
      method: "POST",
      body: { ...payload, count },
    });

    if (!res.ok) {
      if (res.candidates && res.candidates.length) {
        panel.innerHTML = `
          <div class="result-head">
            <strong>${esc(res.message)}</strong>
            <button type="button" class="ghost-btn small" id="btnCloseCand">关闭</button>
          </div>
          <div class="quick-chips">
            ${res.candidates
              .map(
                (c) => `<button type="button" class="qchip cand-btn" data-site="${esc(c.member.site_id)}" data-id="${esc(c.member.member_id)}" data-zh="${esc(c.member.name_zh)}">
                  ${siteBadge(c.member.site_id)} ${esc(c.member.name_zh)} (${esc(c.member.name_ja)})
                </button>`
              )
              .join("")}
          </div>`;
        panel.classList.remove("hidden");
        $("#btnCloseCand")?.addEventListener("click", () => panel.classList.add("hidden"));
        panel.querySelectorAll(".cand-btn").forEach((b) => {
          b.addEventListener("click", () => {
            $("#quickSearchInput").value = b.dataset.zh;
            grabMember({ site_id: b.dataset.site, member_id: b.dataset.id });
          });
        });
      } else {
        toast(res.message || "抓取失败", "err");
      }
      return;
    }

    renderGrabResult(res);
    const firstDir = res.results?.[0]?.saved_dir;
    const firstPost = res.results?.[0]?.post;
    const grabActs = [];
    if (firstDir) {
      grabActs.push({ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(firstDir) });
    }
    if (firstPost?.site_id && firstPost?.post_id) {
      grabActs.push({ label: "📖 查看 / 翻译", onClick: () => openPostModal(firstPost.site_id, firstPost.post_id) });
    }
    toast(
      `已抓取 ${res.member.name_zh} 最新 ${res.total_posts} 篇，共 ${res.total_images} 张图片！`,
      "ok",
      grabActs
    );
    loadPosts(true);
    if (state.tab === "gallery") loadGallery().catch(() => {});
  } catch (err) {
    toast(`抓取失败：${err.message}`, "err");
  } finally {
    state.grabbing = false;
    btn.disabled = false;
    btn.textContent = "抓取图片";
  }
}

function renderGrabResult(res) {
  const panel = $("#grabResultPanel");
  const m = res.member;
  const blocksHtml = (res.results || [])
    .map((item, bIdx) => {
      const p = item.post;
      const imgs = (p.images || []).filter((i) => i.downloaded);
      const imgGrid = imgs.length
        ? `<div class="img-strip">
            ${imgs
              .map(
                (img, idx) => `<div class="img-tile" data-bidx="${bIdx}" data-iidx="${idx}">
                  <img src="${localImgUrl(p.site_id, p.post_id, img.idx)}" loading="lazy" alt="" />
                  <span class="img-tile-idx">${img.idx}/${imgs.length}</span>
                </div>`
              )
              .join("")}
          </div>`
        : `<p class="form-help">这篇博客没有附带图片。</p>`;

      return `<div class="result-post-block">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          ${siteBadge(p.site_id)}
          <strong>${esc(p.title || "(无标题)")}</strong>
          <span class="blog-date">${esc(p.published_at)}</span>
          <span class="badge badge-ok">共 ${item.total_images} 张（新下 ${item.downloaded_now}）</span>
        </div>
        <div class="result-actions">
          ${imgs.length ? `<button class="primary-btn small copy-qq-batch-btn" data-bidx="${bIdx}">📋 复制全部图片 (发QQ)</button>` : ""}
          ${imgs.length ? `<button class="ghost-btn small share-batch-btn" data-bidx="${bIdx}">📱 存到相册 / 分享</button>` : ""}
          ${imgs.length ? `<a class="ghost-btn small" href="${zipUrl(p.site_id, p.post_id)}" download>📦 打包 ZIP</a>` : ""}
          <button class="ghost-btn small open-dir-btn" data-path="${esc(item.saved_dir)}">📂 打开本地文件夹</button>
          <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">🔗 官网原文</a>
        </div>
        ${imgGrid}
      </div>`;
    })
    .join("");

  panel.innerHTML = `
    <div class="result-head">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span style="font-size:16px;font-weight:700;">✅ ${esc(m.name_zh || m.name_ja)} 抓图完成</span>
        <span class="blog-date">${esc(m.name_ja)}</span>
      </div>
      <button class="ghost-btn small" id="btnCloseResult">收起</button>
    </div>
    ${blocksHtml}
  `;
  panel.classList.remove("hidden");
  panel.scrollIntoView({ behavior: "smooth", block: "nearest" });

  $("#btnCloseResult").addEventListener("click", () => panel.classList.add("hidden"));

  panel.querySelectorAll(".open-dir-btn").forEach((b) => {
    b.addEventListener("click", () => openFolder(b.dataset.path));
  });

  panel.querySelectorAll(".img-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      const bIdx = Number(tile.dataset.bidx);
      const iIdx = Number(tile.dataset.iidx);
      const p = res.results[bIdx].post;
      const lbItems = p.images
        .filter((i) => i.downloaded)
        .map((i) => ({
          kind: "blog",
          src: localImgUrl(p.site_id, p.post_id, i.idx),
          downloadUrl: localImgUrl(p.site_id, p.post_id, i.idx, true),
          origUrl: i.url,
          localPath: i.local_path || p.saved_dir || "",
          siteId: p.site_id,
          postId: p.post_id,
          filename: i.filename || `${p.post_id}_${i.idx}.jpg`,
          caption: `${p.member_name_zh || p.member_name_ja} · ${p.title || "无标题"} (${p.published_at})`,
        }));
      openLightbox(lbItems, iIdx);
    });
  });

  panel.querySelectorAll(".copy-qq-batch-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = res.results[Number(btn.dataset.bidx)].post;
      copyPostImagesForQQ("blog", p.site_id, p.post_id, p.url, btn);
    });
  });

  panel.querySelectorAll(".share-batch-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const bIdx = Number(btn.dataset.bidx);
      const p = res.results[bIdx].post;
      const imgs = (p.images || []).filter((i) => i.downloaded);
      await shareImagesToPhone(
        imgs.map((i) => ({ url: localImgUrl(p.site_id, p.post_id, i.idx), name: i.filename || `img_${i.idx}.jpg` })),
        `${p.member_name_zh || p.member_name_ja} 博客图片`,
        `/api/zip/${encodeURIComponent(p.site_id)}/${encodeURIComponent(p.post_id)}`
      );
    });
  });
}

async function shareImagesToPhone(items, title, zipFallbackUrl) {
  if (!items.length) return;
  try {
    if (navigator.share && navigator.canShare) {
      toast("正在准备原图，请稍候...");
      const files = [];
      for (const it of items.slice(0, 15)) {
        const resp = await fetch(it.url);
        const blob = await resp.blob();
        files.push(new File([blob], it.name, { type: blob.type || "image/jpeg" }));
      }
      if (navigator.canShare({ files })) {
        await navigator.share({ files, title });
        return;
      }
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
  }
  // Plain LAN HTTP on iOS Safari doesn't allow Web Share API; fallback gracefully
  if (zipFallbackUrl) {
    toast("已开始下载 ZIP 压缩包（iOS 也可点开大图后长按直接存入相册）");
    const a = document.createElement("a");
    a.href = zipFallbackUrl;
    a.setAttribute("download", "");
    document.body.appendChild(a);
    a.click();
    a.remove();
  } else {
    toast("提示：点击图片全屏后，长按图片即可直接「存储到“照片”」");
  }
}

function debounce(fn, wait = 120) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

function renderSkeletonGrid(gridEl, count = 8, kind = "card") {
  if (!gridEl) return;
  const html =
    kind === "gallery"
      ? `<div class="skeleton-card gal-skel"><div class="skeleton-cover"></div></div>`
      : `<div class="skeleton-card"><div class="skeleton-cover"></div><div class="skeleton-body"><div class="skeleton-line short"></div><div class="skeleton-line"></div><div class="skeleton-line med"></div></div></div>`;
  gridEl.innerHTML = Array.from({ length: count }, () => html).join("");
}

/* ============ Blog Feed ============ */
async function loadPosts(reset = true) {
  if (reset) {
    state.postsOffset = 0;
    const grid = $("#blogGrid");
    if (grid && !state.posts.length) renderSkeletonGrid(grid, 8, "card");
    const keepLimit = Math.min(200, Math.max(16, state.posts.length || 16));
    const qs = new URLSearchParams({
      limit: String(keepLimit),
      offset: "0",
    });
    if (state.feedFilter.site) qs.set("site_id", state.feedFilter.site);
    if (state.feedFilter.starred) qs.set("starred_only", "1");
    if (state.feedFilter.downloaded) qs.set("downloaded_only", "1");

    const data = await api(`/api/posts?${qs.toString()}`);
    renderStats(data.stats);
    const batch = data.posts || [];
    state.posts = batch;
    state.postsOffset = state.posts.length;
    renderPosts();
    const hasMore =
      state.ig.site === "following"
        ? true
        : data.has_more !== undefined
        ? Boolean(data.has_more)
        : batch.length >= keepLimit;
    $("#btnLoadMorePosts").classList.toggle("hidden", !hasMore);
    return;
  }

  // On-demand backfill + cache: load next 10 chronologically older posts across all members
  const btn = $("#btnLoadMorePosts");
  const prevLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "正在加载/抓取更早 10 篇...";
  try {
    const res = await api("/api/posts/load-more", {
      method: "POST",
      body: {
        site_id: state.feedFilter.site || null,
        offset: state.posts.length,
        count: 10,
        starred_only: state.feedFilter.starred,
        downloaded_only: state.feedFilter.downloaded,
      },
    });
    if (res.stats) renderStats(res.stats);
    if (Array.isArray(res.all_posts)) {
      state.posts = res.all_posts;
    } else {
      const existingKeys = new Set(state.posts.map((x) => `${x.site_id}:${x.post_id}`));
      const fresh = (res.posts || []).filter((x) => !existingKeys.has(`${x.site_id}:${x.post_id}`));
      state.posts = [...state.posts, ...fresh];
    }
    state.postsOffset = state.posts.length;
    renderPosts();
    btn.classList.toggle("hidden", !res.has_more);
    if (res.fetched_from_web > 0) {
      const extra = res.new_count > 0 ? `新收录并缓存 ${res.new_count} 篇更早博客` : `已从官网补充更早历史页并缓存`;
      toast(`已加载更早博客（${extra}）`, "ok");
    } else if (!(res.posts || []).length && !res.has_more) {
      toast("已经到底啦，没有更早的博客了");
    }
  } catch (err) {
    toast(`加载更多博客失败：${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = prevLabel;
  }
}

function renderPosts() {
  const grid = $("#blogGrid");
  if (!state.posts.length) {
    grid.innerHTML = `<div class="empty-state">暂无博客记录，点击右上角「拉取最新列表」或在顶部搜索成员抓图吧！</div>`;
    return;
  }

  grid.innerHTML = state.posts
    .map((p, idx) => {
      const dlImgs = (p.images || []).filter((i) => i.downloaded && i.exists);
      const actualDl = dlImgs.length;
      const coverSrc = actualDl
        ? localImgUrl(p.site_id, p.post_id, dlImgs[0].idx, false, true)
        : p.cover_url
        ? proxyImg(p.cover_url, true)
        : "";
      const imgLoadAttr = idx < 4 ? `loading="eager" fetchpriority="high"` : `loading="lazy"`;
      const dlBadge =
        actualDl > 0
          ? `<span class="badge badge-ok">已存 ${actualDl} 图</span>`
          : p.image_count > 0
          ? `<span class="badge" style="background:rgba(0,0,0,0.55);color:#fff;">${p.image_count} 图</span>`
          : "";
      const trBadge = p.translated ? `<span class="badge badge-tr">译</span>` : "";
      const displayTitle = decodeHtmlEntities(p.title_zh || p.title || "(无标题)");
      const subOrigTitle = p.title_zh && p.title && p.title_zh !== p.title ? `<div class="blog-title-sub">${esc(decodeHtmlEntities(p.title))}</div>` : "";
      const rawExcerpt = p.body_zh ? p.body_zh : p.excerpt || p.body_text || "";
      const displayExcerpt = decodeHtmlEntities(rawExcerpt).replace(/\s+/g, " ").trim().slice(0, 120);
      const isTextOnly = !coverSrc && p.detail_fetched && (p.image_count || 0) === 0;
      const readCls = isItemRead(`blog:${p.site_id}:${p.post_id}`) ? " is-read" : "";

      return `<article class="blog-card${readCls}" data-site="${esc(p.site_id)}" data-id="${esc(p.post_id)}">
        ${
          isTextOnly
            ? `<div style="display:flex;justify-content:space-between;align-items:center;padding:10px 12px 0;gap:6px;">
                <div style="display:flex;gap:4px;align-items:center;">${siteBadge(p.site_id)}${trBadge}</div>
                <span class="badge">📝 纯文字</span>
              </div>`
            : `<div class="blog-cover" data-action="detail">
                ${coverSrc ? `<img src="${coverSrc}" ${imgLoadAttr} decoding="async" alt="" />` : `<div class="blog-cover-empty">${p.image_count > 0 ? `🖼️ 待抓取（约 ${p.image_count} 张）` : "🖼️ 点击抓取原图"}</div>`}
                <div class="blog-cover-badges">
                  <div style="display:flex;gap:4px;align-items:center;">${siteBadge(p.site_id)}${trBadge}</div>
                  ${dlBadge}
                </div>
              </div>`
        }
        <div class="blog-body">
          <div class="blog-meta-row">
            <span class="blog-member${p.member_id ? " blog-member-link" : ""}" data-action="member" data-site="${esc(p.site_id)}" data-mid="${esc(p.member_id || "")}">${esc(p.member_name_zh || p.member_name_ja)}</span>
            <span class="blog-date">${esc(p.published_at)}</span>
          </div>
          <h3 class="blog-title" data-action="detail">${esc(displayTitle)}</h3>
          ${subOrigTitle}
          <p class="blog-excerpt">${esc(displayExcerpt)}</p>
          <div class="blog-actions">
            <button class="primary-btn small" data-action="grab">${actualDl > 0 ? "查看/补抓" : "一键抓图"}</button>
            ${actualDl > 0 || p.image_count > 0 || !p.detail_fetched ? `<button class="ghost-btn small btn-copy-qq" data-action="copy-qq" title="一键复制全部原图到剪贴板，去 QQ 按 Ctrl+V 一次发送" style="flex:0 0 auto;padding:7px 9px;">📋</button>` : ""}
            ${actualDl > 0 && p.saved_dir ? `<button class="ghost-btn small" data-action="folder" title="打开本地保存文件夹" style="flex:0 0 auto;padding:7px 9px;">📂</button>` : ""}
            ${actualDl > 0 ? `<a class="ghost-btn small" href="${zipUrl(p.site_id, p.post_id)}" download>ZIP</a>` : ""}
            <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">原文</a>
          </div>
        </div>
      </article>`;
    })
    .join("");

  grid.querySelectorAll(".blog-card").forEach((card) => {
    const siteId = card.dataset.site;
    const postId = card.dataset.id;
    card.querySelectorAll('[data-action="detail"]').forEach((el) => {
      el.addEventListener("click", () => openPostModal(siteId, postId));
    });
    card.querySelector('[data-action="member"]')?.addEventListener("click", (e) => {
      const mid = e.currentTarget.dataset.mid;
      if (mid) {
        e.stopPropagation();
        openMemberHub(siteId, mid);
      }
    });
    card.querySelector('[data-action="folder"]')?.addEventListener("click", () => {
      const post = state.posts.find((x) => x.site_id === siteId && x.post_id === postId);
      if (post?.saved_dir) openFolder(post.saved_dir);
    });
    card.querySelector('[data-action="copy-qq"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      const post = state.posts.find((x) => x.site_id === siteId && x.post_id === postId);
      copyPostImagesForQQ("blog", siteId, postId, post?.url || "", e.currentTarget);
    });
    const grabBtn = card.querySelector('[data-action="grab"]');
    grabBtn.addEventListener("click", async () => {
      const post = state.posts.find((x) => x.site_id === siteId && x.post_id === postId);
      const actualDl = (post?.images || []).filter((i) => i.downloaded && i.exists).length;
      if (actualDl > 0) {
        openPostModal(siteId, postId);
        return;
      }
      grabBtn.disabled = true;
      grabBtn.textContent = "抓图中...";
      try {
        const res = await api("/api/posts/grab", {
          method: "POST",
          body: { site_id: siteId, post_id: postId, url: post?.url || "" },
        });
        toast(
          `抓取成功：共 ${res.total_images} 张图片`,
          "ok",
          res.saved_dir ? [{ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(res.saved_dir) }] : []
        );
        await loadPosts(true);
        openPostModal(siteId, postId);
      } catch (err) {
        toast(`抓图失败：${err.message}`, "err");
      } finally {
        grabBtn.disabled = false;
        grabBtn.textContent = "一键抓图";
      }
    });
  });
}

function buildDisplayImages(p) {
  const dlByIdx = new Map();
  const dlByUrl = new Map();
  (p.images || []).forEach((i) => {
    if (i.downloaded && i.exists) {
      dlByIdx.set(Number(i.idx), i);
      if (i.url) dlByUrl.set(i.url, i);
    }
  });
  const urls = p.image_urls || [];
  if (urls.length) {
    return urls.map((u, k) => {
      const idx = k + 1;
      const dl = dlByIdx.get(idx) || dlByUrl.get(u);
      if (dl) {
        return {
          kind: "blog",
          src: localImgUrl(p.site_id, p.post_id, dl.idx),
          downloadUrl: localImgUrl(p.site_id, p.post_id, dl.idx, true),
          origUrl: dl.url || u,
          localPath: dl.local_path || p.saved_dir || "",
          siteId: p.site_id,
          postId: p.post_id,
          filename: dl.filename || `${p.post_id}_${idx}.jpg`,
          idx,
          downloaded: true,
        };
      }
      return {
        kind: "blog",
        src: proxyImg(u),
        downloadUrl: proxyImg(u),
        origUrl: u,
        localPath: "",
        siteId: p.site_id,
        postId: p.post_id,
        filename: `${p.post_id}_${idx}.jpg`,
        idx,
        downloaded: false,
      };
    });
  }
  return (p.images || [])
    .filter((i) => i.downloaded && i.exists)
    .map((i) => ({
      kind: "blog",
      src: localImgUrl(p.site_id, p.post_id, i.idx),
      downloadUrl: localImgUrl(p.site_id, p.post_id, i.idx, true),
      origUrl: i.url,
      localPath: i.local_path || p.saved_dir || "",
      siteId: p.site_id,
      postId: p.post_id,
      filename: i.filename || `${p.post_id}_${i.idx}.jpg`,
      idx: i.idx,
      downloaded: true,
    }));
}

function buildArticleBlocks(p) {
  const blocks = p.translated_blocks?.length ? p.translated_blocks : p.content_blocks || [];
  if (blocks.length) return blocks;
  const jaLines = (p.body_text || "").split("\n");
  const zhLines = (p.body_zh || "").split("\n");
  const out = [];
  let gap = false;
  let zhPtr = 0;
  for (const raw of jaLines) {
    const line = raw.trim();
    if (!line) {
      if (out.length) gap = true;
      continue;
    }
    while (zhPtr < zhLines.length && !zhLines[zhPtr].trim()) zhPtr++;
    const zh = zhPtr < zhLines.length ? zhLines[zhPtr++].trim() : "";
    out.push({ type: "text", text: line, text_zh: zh, gap });
    gap = false;
  }
  return out;
}

function renderPostModalContent(p) {
  state.reader.post = p;
  const body = $("#postModalBody");
  const displayImgs = buildDisplayImages(p);
  const dlImgs = displayImgs.filter((i) => i.downloaded);
  const blocks = buildArticleBlocks(p);
  const hasInterleavedImages = blocks.some((b) => b.type === "image");
  const langMode = state.reader.langMode || state.config?.translation?.default_view_mode || "bilingual";
  const layoutMode = hasInterleavedImages ? state.reader.layoutMode : "strip";

  const titlePrimary =
    langMode === "ja"
      ? p.title || "(无标题)"
      : p.title_zh || p.title || "(无标题)";
  const titleSecondary =
    langMode === "bilingual" && p.title_zh && p.title && p.title_zh !== p.title
      ? ` · 原题：${p.title}`
      : "";

  $("#postModalTitle").textContent = titlePrimary;
  const memNameHtml = p.member_id
    ? `<span class="blog-member-link" id="pmMemberJump">${esc(p.member_name_zh || p.member_name_ja)}</span>`
    : esc(p.member_name_zh || p.member_name_ja);
  $("#postModalMeta").innerHTML = `${siteBadge(p.site_id)} ${memNameHtml} (${esc(p.member_name_ja)}) · ${esc(p.published_at)}${esc(titleSecondary)}`;
  $("#pmMemberJump")?.addEventListener("click", () => {
    $("#postModal").classList.add("hidden");
    openMemberHub(p.site_id, p.member_id);
  });

  const trEnabled = state.config?.translation?.enabled !== false;
  const trStatus = state.reader.translating
    ? `<span class="tr-status-pill">🌐 正在翻译为中文...</span>`
    : p.translated
    ? `<span class="tr-status-pill">✅ 已译 (${esc(p.translated_engine || "google")})</span>`
    : `<span class="tr-status-pill">日文原文</span>`;

  const imgStripHtml =
    displayImgs.length && layoutMode === "strip"
      ? `<div class="pm-photo-head">
          <span class="pm-photo-count">🖼️ 共 ${displayImgs.length} 张图片${dlImgs.length ? `（已保存 ${dlImgs.length} 张到本地）` : " · 点击任意图片查看大图"}</span>
          ${hasInterleavedImages ? `<button type="button" class="ghost-btn small" id="btnPmLayoutTop">📖 切到图文混排</button>` : ""}
        </div>
        <div class="img-strip pm-photo-grid">
          ${displayImgs
            .map(
              (im, k) => `<div class="img-tile pm-tile" data-idx="${k}">
                <img src="${im.src}" loading="lazy" alt="" />
                <span class="img-tile-idx">${k + 1}/${displayImgs.length}</span>
                ${im.downloaded ? `<span class="img-tile-dl" title="已保存原图到本地">✓</span>` : ""}
              </div>`
            )
            .join("")}
        </div>`
      : !displayImgs.length
      ? `<p class="form-help">这篇博客没有附带图片。</p>`
      : "";

  // Build 46log-style bilingual / Chinese / original reader HTML
  let readerHtml = "";
  if (blocks.length) {
    const parts = blocks
      .map((blk) => {
        if (blk.type === "image") {
          if (layoutMode !== "article") return "";
          const imgObj =
            displayImgs.find((x) => Number(x.idx) === Number(blk.idx)) ||
            displayImgs.find((x) => x.origUrl === blk.url);
          if (!imgObj) return "";
          const lbIdx = displayImgs.indexOf(imgObj);
          return `<div class="ar-photo pm-tile" data-idx="${lbIdx}">
            <img src="${imgObj.src}" loading="lazy" alt="" />
            <span class="ar-photo-idx">${lbIdx + 1} / ${displayImgs.length}</span>
          </div>`;
        }
        const ja = blk.text || "";
        const zh = blk.text_zh || "";
        const gapCls = blk.gap ? " gap" : "";
        if (langMode === "ja" || !p.translated) {
          return `<div class="ar-block${gapCls}"><div class="ar-ja solo">${esc(ja)}</div></div>`;
        }
        if (langMode === "zh") {
          return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh || ja)}</div></div>`;
        }
        // bilingual mode (46log style)
        if (!zh || zh === ja) {
          return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh || ja)}</div></div>`;
        }
        return `<div class="ar-block${gapCls}">
          <div class="ar-zh">${esc(zh)}</div>
          <div class="ar-ja">${esc(ja)}</div>
        </div>`;
      })
      .join("");
    readerHtml = `<div class="article-reader">${parts}</div>`;
  } else if (p.body_text) {
    readerHtml = `<div class="post-text-box">${esc(langMode !== "ja" && p.body_zh ? p.body_zh : p.body_text)}</div>`;
  }

  const trToolbarHtml =
    trEnabled && (p.body_text || p.title)
      ? `<div class="tr-toolbar">
          <div class="tr-seg" id="trLangSeg">
            <button type="button" class="tr-seg-btn ${langMode === "zh" ? "active" : ""}" data-lang="zh">🇨🇳 中文</button>
            <button type="button" class="tr-seg-btn ${langMode === "bilingual" ? "active" : ""}" data-lang="bilingual">🔀 双语对照</button>
            <button type="button" class="tr-seg-btn ${langMode === "ja" ? "active" : ""}" data-lang="ja">🇯🇵 原文</button>
          </div>
          <div class="tr-right">
            ${trStatus}
            ${
              hasInterleavedImages
                ? `<button type="button" class="ghost-btn small" id="btnPmLayout">${layoutMode === "article" ? "🖼️ 切回顶部图集" : "📖 图文混排"}</button>`
                : ""
            }
            <button type="button" class="ghost-btn small" id="btnPmTranslate" ${state.reader.translating ? "disabled" : ""}>${p.translated ? "🔄 重译" : "🌐 翻译中文"}</button>
            ${p.body_zh ? `<button type="button" class="ghost-btn small" id="btnPmCopyZh">📋 复制中文</button>` : ""}
          </div>
        </div>`
      : "";

  const textSectionHtml =
    layoutMode === "article" || !displayImgs.length
      ? `${trToolbarHtml}${readerHtml}`
      : readerHtml || trToolbarHtml
      ? `<details class="pm-text-details" id="pmTextDetails" ${state.reader.textExpanded ? "open" : ""}>
          <summary class="pm-text-summary">
            <span>📝 博客文字 & 中文翻译（点击展开）</span>
            <span class="pm-text-summary-right">${trStatus}</span>
          </summary>
          <div class="pm-text-body">
            ${trToolbarHtml}
            ${readerHtml}
          </div>
        </details>`
      : "";

  body.innerHTML = `
    <div class="result-actions pm-top-actions">
      <button class="primary-btn small" id="pmGrabBtn">${dlImgs.length ? "重新检测/补抓原图" : "⚡ 立即保存全部原图到本地"}</button>
      ${displayImgs.length ? `<button class="ghost-btn small btn-copy-qq" id="pmCopyQqBtn" title="复制全部原图到剪贴板，切到 QQ 按 Ctrl+V 即可一次发出">📋 复制全部图片 (发QQ)</button>` : ""}
      ${dlImgs.length ? `<button class="ghost-btn small" id="pmShareBtn">📱 存到相册 / 分享</button>` : ""}
      ${displayImgs.length ? `<a class="ghost-btn small" href="${zipUrl(p.site_id, p.post_id)}" download>📦 打包 ZIP</a>` : ""}
      ${p.saved_dir ? `<button class="ghost-btn small" id="pmOpenDir">📂 打开本地文件夹</button>` : ""}
      <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">🔗 官网原文</a>
    </div>

    ${imgStripHtml}
    ${textSectionHtml}
  `;

  // Bind reader controls
  $("#pmTextDetails")?.addEventListener("toggle", (e) => {
    const isOpen = e.currentTarget.open;
    state.reader.textExpanded = isOpen;
    const trCfg = state.config?.translation || {};
    if (
      isOpen &&
      trCfg.enabled !== false &&
      trCfg.auto_translate_on_open !== false &&
      state.reader.langMode !== "ja" &&
      !p.translated &&
      !state.reader.translating &&
      (p.body_text || p.title)
    ) {
      triggerPostTranslation(p.site_id, p.post_id, false);
    }
  });

  $("#trLangSeg")?.querySelectorAll(".tr-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = btn.dataset.lang;
      state.reader.langMode = next;
      state.reader.textExpanded = true;
      localStorage.setItem("sakamichi_lang_mode", next);
      if (next !== "ja" && !p.translated && !state.reader.translating) {
        renderPostModalContent(p);
        triggerPostTranslation(p.site_id, p.post_id, false);
      } else {
        renderPostModalContent(p);
      }
    });
  });

  const togglePmLayout = () => {
    state.reader.layoutMode = state.reader.layoutMode === "article" ? "strip" : "article";
    if (state.reader.layoutMode === "article") state.reader.textExpanded = true;
    renderPostModalContent(p);
  };
  $("#btnPmLayout")?.addEventListener("click", togglePmLayout);
  $("#btnPmLayoutTop")?.addEventListener("click", togglePmLayout);

  $("#btnPmTranslate")?.addEventListener("click", () => {
    triggerPostTranslation(p.site_id, p.post_id, Boolean(p.translated));
  });

  $("#btnPmCopyZh")?.addEventListener("click", async () => {
    const fullZh = [p.title_zh || p.title, p.body_zh].filter(Boolean).join("\n\n");
    const ok = await copyText(fullZh);
    toast(ok ? "已复制中文译文" : "复制失败", ok ? "ok" : "err");
  });

  $("#pmGrabBtn").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const prevLabel = b.textContent;
    b.disabled = true;
    b.textContent = "抓取中...";
    try {
      const res = await api("/api/posts/grab", {
        method: "POST",
        body: { site_id: p.site_id, post_id: p.post_id, url: p.url, force_refresh: dlImgs.length > 0 },
      });
      toast(`已保存 ${res.total_images} 张图片`, "ok");
      await loadPosts(true);
      openPostModal(p.site_id, p.post_id);
    } catch (err) {
      toast(`抓图失败：${err.message}`, "err");
      b.disabled = false;
      b.textContent = prevLabel;
    }
  });

  $("#pmOpenDir")?.addEventListener("click", () => openFolder(p.saved_dir));
  $("#pmCopyQqBtn")?.addEventListener("click", (e) => {
    copyPostImagesForQQ("blog", p.site_id, p.post_id, p.url, e.currentTarget);
  });
  $("#pmShareBtn")?.addEventListener("click", () =>
    shareImagesToPhone(
      displayImgs.map((i) => ({ url: i.src, name: i.filename })),
      `${p.member_name_zh || p.member_name_ja} 博客图片`,
      `/api/zip/${encodeURIComponent(p.site_id)}/${encodeURIComponent(p.post_id)}`
    )
  );

  body.querySelectorAll(".pm-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      const idx = Number(tile.dataset.idx);
      openLightbox(
        displayImgs.map((im) => ({
          ...im,
          caption: `${p.member_name_zh || p.member_name_ja} · ${p.title_zh || p.title || "无标题"}`,
        })),
        idx
      );
    });
  });
}

async function triggerPostTranslation(siteId, postId, force = false) {
  const key = `${siteId}:${postId}`;
  if (state.reader.translating) return;
  state.reader.translating = true;
  if (state.reader.post && state.reader.openKey === key) {
    renderPostModalContent(state.reader.post);
  }
  try {
    const res = await api("/api/posts/translate", {
      method: "POST",
      body: { site_id: siteId, post_id: postId, force },
    });
    const updated = res.post;
    // Update cached post in feed list so title_zh shows immediately on cards too
    const idx = state.posts.findIndex((x) => x.site_id === siteId && x.post_id === postId);
    if (idx >= 0 && updated) {
      state.posts[idx] = { ...state.posts[idx], ...updated };
      renderPosts();
    }
    state.reader.translating = false;
    if (updated && state.reader.openKey === key && !$("#postModal").classList.contains("hidden")) {
      renderPostModalContent(updated);
    }
    if (!res.cached) {
      toast("博客已翻译为中文并缓存", "ok");
    }
  } catch (err) {
    state.reader.translating = false;
    toast(`翻译失败：${err.message}`, "err");
    if (state.reader.post && state.reader.openKey === key && !$("#postModal").classList.contains("hidden")) {
      renderPostModalContent(state.reader.post);
    }
  }
}

async function openPostModal(siteId, postId) {
  const modal = $("#postModal");
  const body = $("#postModalBody");
  const key = `${siteId}:${postId}`;
  state.reader.kind = "blog";
  state.reader.openKey = key;
  state.reader.translating = false;
  state.reader.layoutMode = "strip";
  state.reader.textExpanded = false;
  $("#postModalTitle").textContent = "加载中...";
  $("#postModalMeta").textContent = "";
  body.innerHTML = `<div class="empty-state">正在读取博客图片与内容...</div>`;
  modal.classList.remove("hidden");

  try {
    const data = await api(`/api/posts/${encodeURIComponent(siteId)}/${encodeURIComponent(postId)}`);
    if (state.reader.openKey !== key) return;
    const p = data.post;
    const hasImgs = (p.image_urls || []).length > 0 || (p.images || []).some((i) => i.downloaded && i.exists);
    state.reader.textExpanded = !hasImgs;
    renderPostModalContent(p);

    // Only auto-translate immediately if text is expanded (e.g. text-only post); photo posts translate on expand!
    const trCfg = state.config?.translation || {};
    if (
      !hasImgs &&
      trCfg.enabled !== false &&
      trCfg.auto_translate_on_open !== false &&
      state.reader.langMode !== "ja" &&
      !p.translated &&
      (p.body_text || p.title)
    ) {
      triggerPostTranslation(siteId, postId, false);
    }
  } catch (err) {
    body.innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
  }
}

/* ============ Gallery ============ */
async function loadGallery() {
  const qs = new URLSearchParams({ limit: "150", source: state.gallerySource || "all" });
  if (state.gallerySite) qs.set("site_id", state.gallerySite);
  const grid = $("#galleryGrid");
  if (grid && !state.gallery.length) renderSkeletonGrid(grid, 10, "gallery");
  let data;
  try {
    data = await api(`/api/gallery?${qs.toString()}`);
  } catch (err) {
    grid.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    return;
  }
  state.gallery = data.images || [];
  renderGallery();
}

function renderGallery() {
  const grid = $("#galleryGrid");
  const mode = state.gallerySource || "all";
  const q = (state.galleryQuery || "").trim().toLowerCase();
  const list = q
    ? state.gallery.filter(
        (img) =>
          (img.member_name_zh || "").toLowerCase().includes(q) ||
          (img.member_name_ja || "").toLowerCase().includes(q) ||
          (img.handle || "").toLowerCase().includes(q) ||
          (img.title || img.caption || "").toLowerCase().includes(q)
      )
    : state.gallery;
  if (!list.length) {
    grid.innerHTML = `<div class="empty-state">${
      q
        ? `没有匹配「${esc(state.galleryQuery)}」的本地原图`
        : mode === "ig"
        ? "本地还没有抓取过 Instagram 原图，去「Instagram」页搜一个成员名字试试吧！"
        : "本地还没有抓取过图片，去顶部搜一个成员名字试试吧！"
    }</div>`;
    return;
  }
  grid.innerHTML = list
    .map((img, idx) => {
      const isIg = img.source === "ig" || (mode === "ig" && !img.post_id);
      const isStory = isIg && img.post_type === "story";
      const imgSrc = isIg
        ? igLocalImgUrl(img.site_id, img.shortcode, img.idx, false, true)
        : localImgUrl(img.site_id, img.post_id, img.idx, false, true);
      const who = img.member_name_zh || img.member_name_ja || (img.handle ? `@${img.handle}` : "");
      const srcPrefix = isStory ? "⚡ " : mode === "all" ? (isIg ? "📷 " : "📝 ") : "";
      const imgLoadAttr = idx < 6 ? `loading="eager" fetchpriority="high"` : `loading="lazy"`;
      return `<div class="gal-card" data-idx="${idx}">
        <img src="${imgSrc}" ${imgLoadAttr} decoding="async" alt="" />
        <div class="gal-overlay">
          <span>${srcPrefix}${esc(who)}</span>
          <span>${esc(fmtShortTime(img.published_at))}</span>
        </div>
      </div>`;
    })
    .join("");

  grid.querySelectorAll(".gal-card").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.dataset.idx);
      openLightbox(
        list.map((im) => {
          const isIg = im.source === "ig" || (mode === "ig" && !im.post_id);
          const src = isIg
            ? igLocalImgUrl(im.site_id, im.shortcode, im.idx)
            : localImgUrl(im.site_id, im.post_id, im.idx);
          const dlSrc = isIg
            ? igLocalImgUrl(im.site_id, im.shortcode, im.idx, true)
            : localImgUrl(im.site_id, im.post_id, im.idx, true);
          const who = im.member_name_zh || im.member_name_ja || (im.handle ? `@${im.handle}` : "");
          const cap = isIg
            ? `${who} (@${im.handle || ""}) · ${(im.caption_zh || im.caption || "Instagram").slice(0, 40)} (${im.published_at})`
            : `${who} · ${im.title || "无标题"} (${im.published_at})`;
          return {
            kind: isIg ? "ig" : "blog",
            src,
            downloadUrl: dlSrc,
            origUrl: im.post_url || im.url,
            localPath: im.local_path || im.saved_dir || "",
            siteId: im.site_id,
            postId: isIg ? im.shortcode : im.post_id,
            filename: im.filename || `${isIg ? im.shortcode : im.post_id}_${im.idx}.jpg`,
            caption: cap,
          };
        }),
        idx
      );
    });
  });
}

/* ============ TikTok HD Videos ============ */
function formatBytes(n) {
  const v = Number(n || 0);
  if (!v) return "";
  if (v >= 1024 * 1024 * 1024) return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  if (v >= 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
  if (v >= 1024) return `${Math.round(v / 1024)} KB`;
  return `${v} B`;
}

function formatBytesZero(n) {
  return formatBytes(n) || "0 B";
}

async function loadTiktokVideos(reset = true) {
  if (reset) {
    state.tiktok.offset = 0;
    const tkGrid = $("#tiktokGrid");
    if (tkGrid && !state.tiktok.videos.length) renderSkeletonGrid(tkGrid, 8, "card");
    const qs = new URLSearchParams({ limit: "24", offset: "0" });
    if (state.tiktok.site) qs.set("site_id", state.tiktok.site);
    if (state.tiktok.downloaded) qs.set("downloaded_only", "1");
    if (state.tiktok.memberKey) qs.set("member_key", state.tiktok.memberKey);
    if (state.tiktok.q) qs.set("q", state.tiktok.q);

    let data;
    try {
      data = await api(`/api/tiktok/videos?${qs.toString()}`);
    } catch (err) {
      $("#tiktokGrid").innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
      return;
    }
    state.tiktok.videos = data.videos || [];
    state.tiktok.offset = state.tiktok.videos.length;
    state.tiktok.hasMore = Boolean(data.has_more);
    renderStats(data.stats);
    renderTiktokTagIndicator();
    renderTiktokGrid();
    $("#btnLoadMoreTiktok")?.classList.toggle("hidden", !state.tiktok.hasMore);
    setLoadMoreHint(
      "hintLoadMoreTiktok",
      state.tiktok.hasMore,
      "已到本地存档最早一条；TikTok 官方号的历史视频可继续往后翻，点上面的刷新按钮会重新同步。"
    );
    return;
  }

  const btn = $("#btnLoadMoreTiktok");
  const prevLabel = btn?.textContent || "加载更多（获取更早 10 条）";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "正在加载/抓取更早 10 条...";
  }
  try {
    const res = await api("/api/tiktok/load-more", {
      method: "POST",
      body: {
        site_id: state.tiktok.site || null,
        member_key: state.tiktok.memberKey || null,
        q: state.tiktok.q || "",
        downloaded_only: state.tiktok.downloaded,
        offset: state.tiktok.videos.length,
        count: 10,
      },
    });
    if (res.stats) renderStats(res.stats);
    if (Array.isArray(res.all_videos)) {
      state.tiktok.videos = res.all_videos;
    } else {
      const seen = new Set(state.tiktok.videos.map((x) => `${x.site_id}:${x.video_id}`));
      const fresh = (res.videos || []).filter((x) => !seen.has(`${x.site_id}:${x.video_id}`));
      state.tiktok.videos = [...state.tiktok.videos, ...fresh];
    }
    state.tiktok.offset = state.tiktok.videos.length;
    state.tiktok.hasMore = Boolean(res.has_more);
    renderTiktokTagIndicator();
    renderTiktokGrid();
    btn?.classList.toggle("hidden", !state.tiktok.hasMore);
    if (res.fetched_from_web > 0) {
      setLoadMoreHint(
        "hintLoadMoreTiktok",
        false,
        `本次向镜像多抓了 ${res.fetched_from_web} 条${res.new_count > 0 ? `（新增 ${res.new_count} 条）` : "（都是已有的）"}；继续点「加载更多」会继续往前翻。`
      );
    } else {
      setLoadMoreHint(
        "hintLoadMoreTiktok",
        state.tiktok.hasMore,
        "已翻到该账号最早一页（TikTok 镜像只回溯这么多），更早的视频无法再取。"
      );
    }
    if (res.new_count > 0) {
      toast(`已新抓取并缓存 ${res.new_count} 条更早 TikTok 视频`, "ok");
    }
  } catch (err) {
    toast(`加载更多 TikTok 失败：${err.message}`, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  }
}

function renderTiktokTagIndicator() {
  const wrap = $("#tkActiveTagWrap");
  if (state.tiktok.memberKey) {
    wrap.innerHTML = `当前筛选成员：<b>${esc(state.tiktok.memberLabel || state.tiktok.memberKey)}</b> <button class="ghost-btn small" id="btnClearTkMember" style="margin-left:6px;">清除</button>`;
    $("#btnClearTkMember")?.addEventListener("click", () => {
      state.tiktok.memberKey = "";
      state.tiktok.memberLabel = "";
      loadTiktokVideos();
    });
  } else {
    wrap.textContent = `共 ${state.tiktok.videos.length} 条视频`;
  }
}

function renderTiktokGrid() {
  const grid = $("#tiktokGrid");
  const list = state.tiktok.videos;
  if (!list.length) {
    grid.innerHTML = `<div class="empty-state">暂无 TikTok 视频记录，请点击右上角「🔄 同步最新视频」抓取两团官方账号视频与封面！</div>`;
    return;
  }

  grid.innerHTML = list
    .map((v) => {
      const coverSrc = `/api/tiktok/cover/${encodeURIComponent(v.site_id)}/${encodeURIComponent(v.video_id)}`;
      const mNames = v.matched_member_names || [];
      const mKeys = v.matched_member_keys || [];
      const tagCls =
        v.site_id === "hinatazaka46"
          ? "tk-mtag hinata"
          : v.site_id === "nogizaka46"
          ? "tk-mtag nogi"
          : v.site_id === "bokuao"
          ? "tk-mtag bokuao"
          : "tk-mtag";
      const shownNames = mNames.slice(0, 2);
      const extraTagCnt = Math.max(0, mNames.length - shownNames.length);
      const memberTagsHtml = shownNames.length
        ? shownNames
            .map((nm, i) => `<button type="button" class="${tagCls}" data-mkey="${esc(mKeys[i] || "")}" data-mlabel="${esc(nm)}">#${esc(nm)}</button>`)
            .join("") + (extraTagCnt > 0 ? `<span class="alias-tag" title="${esc(mNames.slice(2).join(", "))}">+${extraTagCnt}</span>` : "")
        : `<span class="alias-tag">团体 / 未标成员</span>`;

      const dlBadge = v.downloaded
        ? `<span class="badge badge-ok">${esc(v.quality_label || "HD")} · ${formatBytes(v.hd_size_bytes)}</span>`
        : "";

      return `<article class="tk-card" data-site="${esc(v.site_id)}" data-vid="${esc(v.video_id)}">
        <div class="tk-cover" data-action="${v.downloaded ? "play" : "download"}" style="background:linear-gradient(135deg,#1e293b,#0f172a);">
          <img src="${coverSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.display='none';this.parentElement.querySelector('.tk-cover-fallback')?.classList.remove('hidden');" />
          <div class="tk-cover-fallback hidden" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:16px;text-align:center;color:rgba(255,255,255,0.75);font-size:12.5px;line-height:1.4;">${esc((v.title || "TikTok 视频").slice(0, 48))}</div>
          <div class="tk-cover-badges">
            ${siteBadge(v.site_id)}
            ${dlBadge}
          </div>
          <div class="tk-play-pill">${v.downloaded ? "▶" : "☁️"}</div>
          <div class="tk-cover-footer">
            <span>▶ ${esc(v.views_text || "-")}</span>
            <span>${esc(fmtShortTime(v.published_at))}</span>
          </div>
        </div>
        <div class="tk-body">
          <div class="tk-member-tags">${memberTagsHtml}</div>
          <p class="tk-title">${esc(v.title || "(无文案)")}</p>
          <div class="tk-actions">
            ${
              v.downloaded
                ? `<button type="button" class="primary-btn small" data-action="play">▶️ 播放</button>
                   <button type="button" class="ghost-btn small" data-action="folder" title="在资源管理器中定位该视频" style="flex:0 0 auto;padding:7px 9px;">📂</button>
                   <a class="ghost-btn small" href="/api/tiktok/video/${encodeURIComponent(v.site_id)}/${encodeURIComponent(v.video_id)}?download=1" download>⬇️ MP4</a>`
                : `<button type="button" class="primary-btn small" data-action="download"${state.tiktok.activeDownloads?.[`${v.site_id}:${v.video_id}`] ? " disabled" : ""}>${esc(state.tiktok.activeDownloads?.[`${v.site_id}:${v.video_id}`] || "⚡ 下载 HD")}</button>`
            }
            <a class="ghost-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">原链</a>
          </div>
        </div>
      </article>`;
    })
    .join("");

  grid.querySelectorAll(".tk-card").forEach((card) => {
    const siteId = card.dataset.site;
    const videoId = card.dataset.vid;
    const vid = list.find((x) => x.site_id === siteId && x.video_id === videoId);

    card.querySelectorAll(".tk-mtag").forEach((tbtn) => {
      tbtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!tbtn.dataset.mkey) return;
        state.tiktok.memberKey = tbtn.dataset.mkey;
        state.tiktok.memberLabel = tbtn.dataset.mlabel;
        state.tiktok.q = "";
        $("#tkQueryInput").value = "";
        loadTiktokVideos();
      });
    });

    card.querySelectorAll('[data-action="play"]').forEach((el) => {
      el.addEventListener("click", () => openVideoPlayer(vid));
    });
    card.querySelector('[data-action="folder"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      const target = vid?.hd_local_path || vid?.saved_dir;
      if (target) openFolder(target);
    });

    card.querySelectorAll('[data-action="download"]').forEach((el) => {
      el.addEventListener("click", async () => {
        const dlKey = `${siteId}:${videoId}`;
        (state.tiktok.activeDownloads ||= {})[dlKey] = "解析 HD 中...";
        const dlBtn = card.querySelector('.tk-actions [data-action="download"]');
        if (dlBtn) {
          dlBtn.disabled = true;
          dlBtn.textContent = "解析 HD 中...";
        }
        toast("已加入后台队列：正通过 tiksave.io 8线程下载 HD 原视频（实时显示进度）");
        try {
          await api("/api/tiktok/download", {
            method: "POST",
            body: { site_id: siteId, video_id: videoId, async: true },
          });
        } catch (err) {
          if (state.tiktok.activeDownloads) delete state.tiktok.activeDownloads[dlKey];
          toast(`HD 下载失败：${err.message}`, "err");
          if (dlBtn) {
            dlBtn.disabled = false;
            dlBtn.textContent = "⚡ 下载 HD";
          }
        }
      });
    });
  });
}

function openVideoPlayer(v) {
  if (!v || !v.downloaded) return;
  const modal = $("#videoModal");
  const player = $("#hdVideoPlayer");
  const videoSrc = `/api/tiktok/video/${encodeURIComponent(v.site_id)}/${encodeURIComponent(v.video_id)}`;
  const dlSrc = `${videoSrc}?download=1`;
  const coverSrc = `/api/tiktok/cover/${encodeURIComponent(v.site_id)}/${encodeURIComponent(v.video_id)}`;
  const names = (v.matched_member_names || []).join(" · ") || siteLabel(v.site_id);

  $("#videoModalTitle").textContent = `${names} · ${v.quality_label || "HD"} 原视频`;
  $("#videoModalMeta").textContent = `${v.published_at || ""} · ${formatBytes(v.hd_size_bytes)} · ${v.title || ""}`.slice(0, 120);
  player.poster = coverSrc;
  player.src = videoSrc;
  player.load();

  $("#videoModalActions").innerHTML = `
    <a class="primary-btn small" href="${dlSrc}" download>⬇️ 保存 HD MP4</a>
    ${v.hd_local_path || v.saved_dir ? `<button type="button" class="ghost-btn small" id="vmOpenDir">📂 打开本地文件夹</button>` : ""}
    <a class="ghost-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">🔗 TikTok 原链接</a>
  `;
  $("#vmOpenDir")?.addEventListener("click", () => openFolder(v.hd_local_path || v.saved_dir));
  modal.classList.remove("hidden");
}

function closeVideoPlayer() {
  const player = $("#hdVideoPlayer");
  player.pause();
  player.removeAttribute("src");
  player.load();
  $("#videoModal").classList.add("hidden");
}

/* ============ Official YouTube Videos (Browse-Only) ============ */
function renderYoutubeChannelBar() {
  const bar = $("#ytChannelLinks");
  const filterWrap = $("#ytChannelFilters");
  const chs = state.youtube.channels || [];
  if (bar && chs.length) {
    bar.innerHTML = chs
      .map((c) => {
        const dotCls =
          c.site_id === "sakurazaka46"
            ? "dot-sakura"
            : c.site_id === "nogizaka46"
            ? "dot-nogi"
            : c.site_id === "bokuao"
            ? "dot-bokuao"
            : "dot-hinata";
        return `<a class="yt-ch-link" href="${safeHref(c.channel_url)}" target="_blank" rel="noopener">
          <span class="dot ${dotCls}" style="width:6px;height:6px;border-radius:50%;"></span>
          ${esc(c.channel_name)} ↗
        </a>`;
      })
      .join("");
  }
  if (filterWrap && chs.length) {
    const visibleChs = state.youtube.site ? chs.filter((c) => c.site_id === state.youtube.site) : chs;
    filterWrap.innerHTML =
      `<button class="chip ${!state.youtube.channelKey ? "active" : ""}" data-ch="">全部频道</button>` +
      visibleChs
        .map(
          (c) => `<button class="chip ${state.youtube.channelKey === c.channel_key ? "active" : ""}" data-ch="${esc(c.channel_key)}">${esc(c.channel_name)}</button>`
        )
        .join("");
    filterWrap.querySelectorAll("[data-ch]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.youtube.channelKey = btn.dataset.ch;
        renderYoutubeChannelBar();
        loadYoutubeVideos().catch(() => {});
      });
    });
  }
}

async function loadYoutubeVideos(reset = true) {
  if (reset) {
    state.youtube.offset = 0;
    const ytGrid = $("#youtubeGrid");
    if (ytGrid && !state.youtube.videos.length) renderSkeletonGrid(ytGrid, 8, "card");
  }
  const pageSize = 24;
  const qs = new URLSearchParams({ limit: String(pageSize), offset: String(state.youtube.offset) });
  if (state.youtube.site) qs.set("site_id", state.youtube.site);
  if (state.youtube.channelKey) qs.set("channel_key", state.youtube.channelKey);
  if (state.youtube.memberKey) qs.set("member_key", state.youtube.memberKey);
  if (state.youtube.q) qs.set("q", state.youtube.q);

  let data;
  try {
    data = await api(`/api/youtube/videos?${qs.toString()}`);
  } catch (err) {
    if (reset) $("#youtubeGrid").innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    return;
  }
  if (data.channels?.length) state.youtube.channels = data.channels;
  const batch = data.videos || [];
  if (reset) {
    state.youtube.videos = batch;
  } else {
    const seen = new Set(state.youtube.videos.map((x) => `${x.site_id}:${x.video_id}`));
    state.youtube.videos = [...state.youtube.videos, ...batch.filter((x) => !seen.has(`${x.site_id}:${x.video_id}`))];
  }
  state.youtube.offset = state.youtube.videos.length;
  renderStats(data.stats);
  renderYoutubeChannelBar();
  renderYoutubeTagIndicator();
  renderYoutubeGrid();
  const ytHasMore = data.has_more !== undefined ? Boolean(data.has_more) : batch.length >= pageSize;
  $("#btnLoadMoreYoutube")?.classList.toggle("hidden", !ytHasMore);
  setLoadMoreHint(
    "hintLoadMoreYoutube",
    ytHasMore,
    "已到本地存档最早一条；YouTube 官方 RSS 每个频道只给最近 15 条，更早的视频请点卡片上的「去 YouTube」。"
  );
}

function renderYoutubeTagIndicator() {
  const wrap = $("#ytActiveTagWrap");
  if (!wrap) return;
  if (state.youtube.memberKey) {
    wrap.innerHTML = `当前筛选成员：<b>${esc(state.youtube.memberLabel || state.youtube.memberKey)}</b> <button class="ghost-btn small" id="btnClearYtMember" style="margin-left:6px;">清除</button>`;
    $("#btnClearYtMember")?.addEventListener("click", () => {
      state.youtube.memberKey = "";
      state.youtube.memberLabel = "";
      loadYoutubeVideos().catch(() => {});
    });
  } else {
    wrap.textContent = `共 ${state.youtube.videos.length} 条 YouTube 视频`;
  }
}

function renderYoutubeGrid() {
  const grid = $("#youtubeGrid");
  const list = state.youtube.videos;
  if (!list.length) {
    grid.innerHTML = `<div class="empty-state">暂无 YouTube 视频记录，请点击右上角「🔄 同步最新 YouTube」拉取四团 7 个官方频道视频！</div>`;
    return;
  }

  grid.innerHTML = list
    .map((v, idx) => {
      const thumbSrc = `/api/youtube/cover/${encodeURIComponent(v.video_id)}`;
      const mNames = v.matched_member_names || [];
      const mKeys = v.matched_member_keys || [];
      const tagCls =
        v.site_id === "hinatazaka46"
          ? "tk-mtag hinata"
          : v.site_id === "nogizaka46"
          ? "tk-mtag nogi"
          : v.site_id === "bokuao"
          ? "tk-mtag bokuao"
          : "tk-mtag";
      const memberTagsHtml = mNames.length
        ? mNames
            .slice(0, 6)
            .map((nm, i) => `<button type="button" class="${tagCls}" data-mkey="${esc(mKeys[i] || "")}" data-mlabel="${esc(nm)}">#${esc(nm)}</button>`)
            .join("")
        : `<span class="alias-tag">${esc(v.channel_name)}</span>`;

      return `<article class="yt-card" data-idx="${idx}">
        <div class="yt-thumb" data-action="open">
          <img src="${thumbSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.opacity=0.2" />
          <div class="tk-cover-badges">
            ${siteBadge(v.site_id)}
            <span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">${esc(v.channel_name)}</span>
          </div>
          <div class="tk-play-pill">▶</div>
          <div class="tk-cover-footer">
            <span>YouTube</span>
            <span>${esc(fmtShortTime(v.published_at))}</span>
          </div>
        </div>
        <div class="tk-body">
          <div class="tk-member-tags">${memberTagsHtml}</div>
          <h3 class="blog-title" data-action="open" style="margin:0;">${esc(v.title || "(无标题)")}</h3>
          <div class="tk-actions">
            <button type="button" class="primary-btn small" data-action="open">▶️ 详情 / 播放</button>
            <a class="ghost-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">📺 去 YouTube</a>
          </div>
        </div>
      </article>`;
    })
    .join("");

  grid.querySelectorAll(".yt-card").forEach((card) => {
    const vid = list[Number(card.dataset.idx)];
    card.querySelectorAll(".tk-mtag").forEach((tbtn) => {
      tbtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!tbtn.dataset.mkey) return;
        state.youtube.memberKey = tbtn.dataset.mkey;
        state.youtube.memberLabel = tbtn.dataset.mlabel;
        state.youtube.q = "";
        $("#ytQueryInput").value = "";
        loadYoutubeVideos().catch(() => {});
      });
    });
    card.querySelectorAll('[data-action="open"]').forEach((el) => {
      el.addEventListener("click", () => openYoutubeModal(vid));
    });
  });
}

function openYoutubeModal(v) {
  if (!v) return;
  const modal = $("#ytModal");
  $("#ytModalTitle").textContent = v.title || "YouTube 视频";
  const mStr = (v.matched_member_names || []).length ? ` · 成员：${v.matched_member_names.join(" / ")}` : "";
  $("#ytModalMeta").innerHTML = `${siteBadge(v.site_id)} ${esc(v.channel_name)} · ${esc(v.published_at || "")}${esc(mStr)}`;
  $("#ytEmbedFrame").src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(v.video_id)}?rel=0`;

  $("#ytModalActions").innerHTML = `
    <a class="primary-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">📺 在 YouTube 打开原页</a>
    <button type="button" class="ghost-btn small" id="btnCopyYtUrl">📋 复制视频链接</button>
  `;
  $("#btnCopyYtUrl")?.addEventListener("click", async () => {
    const ok = await copyText(v.video_url);
    toast(ok ? "已复制 YouTube 视频链接" : "复制失败", ok ? "ok" : "err");
  });

  const descEl = $("#ytModalDesc");
  if (v.description) {
    descEl.textContent = v.description;
    descEl.classList.remove("hidden");
  } else {
    descEl.classList.add("hidden");
  }
  modal.classList.remove("hidden");
}

function closeYoutubeModal() {
  $("#ytEmbedFrame").src = "";
  $("#ytModal").classList.add("hidden");
}

/* ============ X (Twitter) / Third-Party Aggregator ============ */
function renderXSourcesBar() {
  const bar = $("#xSourcesBar");
  const src = state.x.sources || { by_site: {}, accounts: [], tags: [] };
  const targetSite = state.x.site;
  let accounts = [];
  let tags = [];
  if (targetSite && src.by_site?.[targetSite]) {
    accounts = src.by_site[targetSite].accounts || [];
    tags = src.by_site[targetSite].tags || [];
  } else {
    accounts = src.accounts || [];
    tags = src.tags || [];
  }
  if (bar) {
    const showAccounts = !state.x.sourceType || state.x.sourceType === "account";
    const showTags = !state.x.sourceType || state.x.sourceType === "tag";
    const acctPills = showAccounts
      ? accounts.map((a) => {
          const active = state.x.sourceKey === a.source_key;
          return `<span class="x-src-pill ${active ? "active" : ""}" data-stype="account" data-skey="${esc(a.source_key)}" data-site="${esc(a.site_id)}">
            <span>@${esc(a.handle)}</span>
            <span style="opacity:0.75;">· ${esc(a.label)}</span>
            <a class="x-src-ext" href="${safeHref(a.x_url)}" target="_blank" rel="noopener" title="在 X 打开">↗</a>
          </span>`;
        })
      : [];
    const tagPills = showTags
      ? tags.map((t) => {
          const active = state.x.sourceKey === t.source_key;
          return `<span class="x-src-pill ${active ? "active" : ""}" data-stype="tag" data-skey="${esc(t.source_key)}" data-site="${esc(t.site_id)}">
            <span>#${esc(t.tag)}</span>
            <a class="x-src-ext" href="${safeHref(t.x_url)}" target="_blank" rel="noopener" title="在 X 查看标签">↗</a>
          </span>`;
        })
      : [];
    const clearBtn = state.x.sourceKey
      ? `<button type="button" class="ghost-btn small" id="btnClearXSource">清除来源筛选</button>`
      : "";
    bar.innerHTML = [...acctPills, ...tagPills].join("") + clearBtn;

    bar.querySelectorAll(".x-src-ext").forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
    bar.querySelectorAll(".x-src-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        const key = pill.dataset.skey;
        if (state.x.sourceKey === key) {
          state.x.sourceKey = "";
        } else {
          state.x.sourceKey = key;
        }
        renderXSourcesBar();
        loadXPosts(true).catch(() => {});
      });
    });
    $("#btnClearXSource")?.addEventListener("click", () => {
      state.x.sourceKey = "";
      renderXSourcesBar();
      loadXPosts(true).catch(() => {});
    });
  }
  if (state.x.mgrOpen) renderXSourceManager();
}

function renderXSourceManager() {
  const listEl = $("#xSourceMgrList");
  if (!listEl) return;
  const src = state.x.sources || { accounts: [], tags: [] };
  const targetSite = state.x.site;
  const accts = targetSite ? src.by_site?.[targetSite]?.accounts || [] : src.accounts || [];
  const tags = targetSite ? src.by_site?.[targetSite]?.tags || [] : src.tags || [];
  const items = [
    ...accts.map((a) => ({
      site_id: a.site_id,
      source_type: "account",
      value: a.handle,
      display: `${siteLabel(a.site_id)} · @${a.handle} (${a.label})`,
      is_preset: Boolean(a.is_preset),
    })),
    ...tags.map((t) => ({
      site_id: t.site_id,
      source_type: "tag",
      value: t.tag,
      display: `${siteLabel(t.site_id)} · #${t.tag}`,
      is_preset: Boolean(t.is_preset),
    })),
  ];
  listEl.innerHTML = items
    .map(
      (it, idx) => `<span class="x-sm-tag">
        <span>${esc(it.display)}</span>
        <button type="button" class="x-sm-del" data-idx="${idx}" title="${it.is_preset ? "隐藏该预设" : "删除该自定义项"}">✕</button>
      </span>`
    )
    .join("");
  listEl.querySelectorAll(".x-sm-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const it = items[Number(btn.dataset.idx)];
      if (!it) return;
      try {
        const res = await api("/api/x/sources/remove", {
          method: "POST",
          body: { site_id: it.site_id, source_type: it.source_type, value: it.value, is_preset: it.is_preset },
        });
        state.x.sources = res.sources || state.x.sources;
        if (state.x.sourceKey === `@${it.value}` || state.x.sourceKey === `#${it.value}`) {
          state.x.sourceKey = "";
        }
        renderXSourcesBar();
        toast(`已移除 ${it.value}`, "ok");
      } catch (err) {
        toast(`操作失败：${err.message}`, "err");
      }
    });
  });
}

async function loadXPosts(reset = true) {
  const updateXCounter = (stats) => {
    const wrap = $("#xActiveFilterWrap");
    if (!wrap) return;
    const parts = [];
    if (state.x.sourceKey) parts.push(`来源: ${state.x.sourceKey}`);
    if (state.x.q) parts.push(`关键词: ${state.x.q}`);
    wrap.textContent = parts.length
      ? `${parts.join(" · ")} · 显示 ${state.x.posts.length} 条`
      : `已收录 ${stats?.x_posts ?? state.x.posts.length} 条 X 动态 · 当前显示 ${state.x.posts.length} 条`;
  };

  if (reset) {
    state.x.offset = 0;
    const xGrid = $("#xGrid");
    if (xGrid && !state.x.posts.length) renderSkeletonGrid(xGrid, 8, "card");
    const qs = new URLSearchParams({ limit: "16", offset: "0" });
    if (state.x.site) qs.set("site_id", state.x.site);
    if (state.x.sourceType) qs.set("source_type", state.x.sourceType);
    if (state.x.sourceKey) qs.set("source_key", state.x.sourceKey);
    if (state.x.hasMedia) qs.set("has_media", "1");
    if (state.x.downloaded) qs.set("downloaded_only", "1");
    if (state.x.q) qs.set("q", state.x.q);

    const data = await api(`/api/x/posts?${qs.toString()}`);
    state.x.posts = data.posts || [];
    state.x.offset = state.x.posts.length;
    state.x.hasMore = data.has_more !== undefined ? Boolean(data.has_more) : state.x.posts.length >= 16;
    renderStats(data.stats);
    updateXCounter(data.stats);
    renderXPosts();
    $("#btnLoadMoreX")?.classList.toggle("hidden", !state.x.hasMore);
    setLoadMoreHint(
      "hintLoadMoreX",
      state.x.hasMore,
      "已到本地存档最早一条；X 内容来自第三方镜像分页，继续加载会自动往前多抓一页。"
    );
    return;
  }

  const btn = $("#btnLoadMoreX");
  const prevLabel = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "正在加载更早 10 条...";
  }
  try {
    const res = await api("/api/x/load-more", {
      method: "POST",
      body: {
        site_id: state.x.site || null,
        source_type: state.x.sourceType || null,
        source_key: state.x.sourceKey || null,
        has_media: state.x.hasMedia,
        downloaded_only: state.x.downloaded,
        q: state.x.q || "",
        offset: state.x.posts.length,
        count: 10,
      },
    });
    if (res.stats) renderStats(res.stats);
    if (Array.isArray(res.all_posts)) {
      state.x.posts = res.all_posts;
    } else {
      const seen = new Set(state.x.posts.map((x) => `${x.site_id}:${x.tweet_id}`));
      state.x.posts = [...state.x.posts, ...(res.posts || []).filter((x) => !seen.has(`${x.site_id}:${x.tweet_id}`))];
    }
    state.x.offset = state.x.posts.length;
    state.x.hasMore = Boolean(res.has_more);
    updateXCounter(res.stats);
    renderXPosts();
    btn?.classList.toggle("hidden", !state.x.hasMore);
    setLoadMoreHint("hintLoadMoreX", state.x.hasMore, "已到第三方镜像能回溯的最早一页。");
    if (res.new_count > 0) {
      toast(`已补充加载并缓存 ${res.new_count} 条更早 X 动态`, "ok");
    } else if (!(res.posts || []).length && !res.has_more) {
      toast("已经到底啦，没有更多 X 动态了");
    }
  } catch (err) {
    toast(`加载更多 X 动态失败：${err.message}`, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  }
}

function buildXPostCardHtml(p) {
  const dlImgs = (p.images || []).filter((i) => i.downloaded && i.exists);
  const actualDl = dlImgs.length;
  const hasImgs = (p.image_urls || []).length > 0 || actualDl > 0;
  const coverSrc = actualDl
    ? xLocalImgUrl(p.site_id, p.tweet_id, dlImgs[0].idx, false, true)
    : hasImgs
    ? xPreviewUrl(p.site_id, p.tweet_id, 1, true)
    : "";
  const dlBadge =
    actualDl > 0
      ? `<span class="badge badge-ok">已存 ${actualDl} 图</span>`
      : (p.image_count || (p.image_urls || []).length) > 0
      ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">${p.image_count || p.image_urls.length} 图</span>`
      : p.has_video
      ? `<span class="badge" style="background:rgba(0,0,0,0.68);color:#fff;">🎬 视频推文</span>`
      : "";
  const srcBadge = p.source_key ? `<span class="badge badge-x">${esc(p.source_key)}</span>` : "";
  const trBadge = p.translated ? `<span class="badge badge-tr">译</span>` : "";
  const avSrc = p.author_avatar ? xAvatarUrl(p.author_avatar) : "";
  const snippet = (p.text_zh || p.text || "").trim();
  const memberChips = (p.matched_member_names || [])
    .slice(0, 4)
    .map((nm) => `<span class="alias-tag">${esc(nm)}</span>`)
    .join("");
  const primaryLabel = actualDl > 0 ? "查看原图/翻译" : hasImgs ? "⚡ 抓原图" : "📖 详情/翻译";

  return `<article class="blog-card x-card" data-site="${esc(p.site_id)}" data-id="${esc(p.tweet_id)}">
    ${
      coverSrc
        ? `<div class="blog-cover" data-action="detail">
            <img src="${coverSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.opacity=0.25" />
            <div class="blog-cover-badges">
              <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;">${siteBadge(p.site_id)}${srcBadge}${trBadge}</div>
              ${dlBadge}
            </div>
          </div>`
        : `<div style="display:flex;justify-content:space-between;align-items:center;padding:12px 14px 0;gap:6px;flex-wrap:wrap;">
            <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;">${siteBadge(p.site_id)}${srcBadge}${trBadge}</div>
            ${dlBadge}
          </div>`
    }
    <div class="blog-body">
      <div class="x-author-row">
        ${avSrc ? `<img class="x-avatar" src="${avSrc}" loading="lazy" alt="" onerror="this.style.display='none'" />` : ""}
        <div class="x-author-meta">
          <div class="x-author-name">${esc(p.author_name || p.handle)}</div>
          <div class="x-author-handle">@${esc(p.handle)} · ${esc(fmtShortTime(p.published_at))}</div>
        </div>
      </div>
      <div class="x-text-snippet" data-action="detail" style="cursor:pointer;">${esc(snippet || "(纯媒体推文)")}</div>
      ${memberChips ? `<div class="tk-member-tags" style="margin-bottom:8px;">${memberChips}</div>` : ""}
      <div class="blog-actions">
        <button class="primary-btn small" data-action="grab">${primaryLabel}</button>
        ${hasImgs ? `<button class="ghost-btn small btn-copy-qq" data-action="copy-qq" title="一键复制全部原图到剪贴板，去 QQ 按 Ctrl+V 即可发送" style="flex:0 0 auto;padding:7px 9px;">📋</button>` : ""}
        ${actualDl > 0 && p.saved_dir ? `<button class="ghost-btn small" data-action="folder" title="打开本地保存文件夹" style="flex:0 0 auto;padding:7px 9px;">📂</button>` : ""}
        ${actualDl > 0 ? `<a class="ghost-btn small" href="${xZipUrl(p.site_id, p.tweet_id)}" download>ZIP</a>` : ""}
        <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">原推文</a>
      </div>
    </div>
  </article>`;
}

function renderXPosts() {
  const grid = $("#xGrid");
  if (!grid) return;
  if (!state.x.posts.length) {
    grid.innerHTML = `<div class="empty-state">暂无 X 第三方动态，系统正在或可点击上方「🔄 刷新 X 动态」立即拉取（或直接粘贴 x.com 推文链接抓取）</div>`;
    return;
  }
  grid.innerHTML = state.x.posts.map(buildXPostCardHtml).join("");

  grid.querySelectorAll(".x-card").forEach((card) => {
    const siteId = card.dataset.site;
    const tid = card.dataset.id;
    const post = state.x.posts.find((x) => x.site_id === siteId && x.tweet_id === tid);
    card.querySelectorAll('[data-action="detail"]').forEach((el) => {
      el.addEventListener("click", () => openXPostModal(siteId, tid));
    });
    card.querySelector('[data-action="folder"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (post?.saved_dir) openFolder(post.saved_dir);
    });
    card.querySelector('[data-action="copy-qq"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      copyPostImagesForQQ("x", siteId, tid, post?.url || "", e.currentTarget);
    });
    const grabBtn = card.querySelector('[data-action="grab"]');
    grabBtn?.addEventListener("click", async () => {
      const actualDl = (post?.images || []).filter((i) => i.downloaded && i.exists).length;
      const hasImgs = (post?.image_urls || []).length > 0;
      if (actualDl > 0 || !hasImgs) {
        openXPostModal(siteId, tid);
        return;
      }
      const prev = grabBtn.textContent;
      grabBtn.disabled = true;
      grabBtn.textContent = "抓图中...";
      try {
        const res = await api("/api/x/grab", {
          method: "POST",
          body: { site_id: siteId, tweet_id: tid },
        });
        toast(
          `X 原图保存完成：共 ${res.total_images} 张`,
          "ok",
          res.saved_dir ? [{ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(res.saved_dir) }] : []
        );
        await loadXPosts(true);
        openXPostModal(siteId, tid);
      } catch (err) {
        toast(`抓取 X 图片失败：${err.message}`, "err");
      } finally {
        grabBtn.disabled = false;
        grabBtn.textContent = prev;
      }
    });
  });
}

function buildXDisplayImages(p) {
  const rowByIdx = new Map();
  (p.images || []).forEach((i) => rowByIdx.set(Number(i.idx), i));
  const total = Math.max((p.image_urls || []).length, (p.images || []).length);
  const out = [];
  for (let idx = 1; idx <= total; idx++) {
    const row = rowByIdx.get(idx);
    if (row && row.downloaded && row.exists) {
      out.push({
        kind: "x",
        src: xLocalImgUrl(p.site_id, p.tweet_id, idx),
        downloadUrl: xLocalImgUrl(p.site_id, p.tweet_id, idx, true),
        origUrl: row.url || p.url,
        localPath: row.local_path || p.saved_dir || "",
        siteId: p.site_id,
        postId: p.tweet_id,
        filename: row.filename || `${p.tweet_id}_${idx}.jpg`,
        idx,
        downloaded: true,
      });
    } else {
      out.push({
        kind: "x",
        src: xPreviewUrl(p.site_id, p.tweet_id, idx),
        downloadUrl: xPreviewUrl(p.site_id, p.tweet_id, idx),
        origUrl: row?.url || (p.image_urls || [])[idx - 1] || p.url,
        localPath: "",
        siteId: p.site_id,
        postId: p.tweet_id,
        filename: `${p.tweet_id}_${idx}.jpg`,
        idx,
        downloaded: false,
      });
    }
  }
  return out;
}

async function openXPostModal(siteId, tweetId) {
  const modal = $("#postModal");
  const body = $("#postModalBody");
  const openKey = `x:${siteId}:${tweetId}`;
  state.reader.kind = "x";
  state.reader.openKey = openKey;
  state.reader.translating = false;
  state.reader.textExpanded = true;
  $("#postModalTitle").textContent = "加载推文中...";
  $("#postModalMeta").textContent = "";
  body.innerHTML = `<div class="empty-state">正在读取 X 动态详情...</div>`;
  modal.classList.remove("hidden");
  try {
    const data = await api(`/api/x/posts/${encodeURIComponent(siteId)}/${encodeURIComponent(tweetId)}`);
    const p = data.post;
    if (state.reader.openKey !== openKey) return;
    renderXModalContent(p);
    const trCfg = state.config?.translation || {};
    if (
      trCfg.enabled !== false &&
      trCfg.auto_translate_on_open !== false &&
      state.reader.langMode !== "ja" &&
      !p.translated &&
      (p.text || "").trim()
    ) {
      triggerXTranslation(siteId, tweetId, false);
    }
  } catch (err) {
    body.innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
  }
}

function renderXModalContent(p) {
  state.reader.kind = "x";
  state.reader.post = p;
  const body = $("#postModalBody");
  const displayImgs = buildXDisplayImages(p);
  const dlImgs = displayImgs.filter((i) => i.downloaded);
  const langMode = state.reader.langMode || state.config?.translation?.default_view_mode || "bilingual";

  $("#postModalTitle").textContent = `${p.author_name || "@" + p.handle} · X 动态`;
  $("#postModalMeta").innerHTML = `${siteBadge(p.site_id)} <span class="badge badge-x">@${esc(p.handle)}</span> ${p.source_label ? `<span class="alias-tag">${esc(p.source_label)}</span>` : ""} · ${esc(p.published_at || "")}`;

  const trEnabled = state.config?.translation?.enabled !== false;
  const trStatus = state.reader.translating
    ? `<span class="tr-status-pill">🌐 正在翻译推文...</span>`
    : p.translated
    ? `<span class="tr-status-pill">✅ 已译 (${esc(p.translated_engine || "google")})</span>`
    : `<span class="tr-status-pill">原文</span>`;

  const imgStripHtml = displayImgs.length
    ? `<div class="pm-photo-head">
        <span class="pm-photo-count">🖼️ 共 ${displayImgs.length} 张原图${dlImgs.length ? ` · 已保存 ${dlImgs.length} 图到本地` : " · 点击图片查看大图"}</span>
      </div>
      <div class="img-strip pm-photo-grid">
        ${displayImgs
          .map(
            (im, k) => `<div class="img-tile pm-tile" data-idx="${k}">
              <img src="${im.src}" loading="lazy" alt="" />
              <span class="img-tile-idx">${k + 1}/${displayImgs.length}</span>
              ${im.downloaded ? `<span class="img-tile-dl" title="已保存原图到本地">✓</span>` : ""}
            </div>`
          )
          .join("")}
      </div>`
    : p.has_video
    ? `<p class="form-help">🎬 该推文为视频推文，可点下方「🔗 X 原推文」打开观看。</p>`
    : "";

  const blocks = (p.translated_blocks && p.translated_blocks.length)
    ? p.translated_blocks
    : (p.text || "").split("\n").filter((x) => x.trim()).map((ln) => ({ type: "text", text: ln.trim(), text_zh: "" }));

  let readerHtml = "";
  if (blocks.length) {
    const parts = blocks
      .filter((b) => b.type === "text")
      .map((blk) => {
        const ja = blk.text || "";
        const zh = blk.text_zh || "";
        const gapCls = blk.gap ? " gap" : "";
        if (langMode === "ja" || !p.translated) {
          return `<div class="ar-block${gapCls}"><div class="ar-ja solo">${esc(ja)}</div></div>`;
        }
        if (langMode === "zh" || !zh || zh === ja) {
          return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh || ja)}</div></div>`;
        }
        return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh)}</div><div class="ar-ja">${esc(ja)}</div></div>`;
      })
      .join("");
    readerHtml = `<div class="article-reader">${parts}</div>`;
  }

  const trToolbar =
    trEnabled && (p.text || "").trim()
      ? `<div class="tr-toolbar">
          <div class="tr-seg" id="xTrLangSeg">
            <button type="button" class="tr-seg-btn ${langMode === "zh" ? "active" : ""}" data-lang="zh">🇨🇳 中文</button>
            <button type="button" class="tr-seg-btn ${langMode === "bilingual" ? "active" : ""}" data-lang="bilingual">🔀 双语对照</button>
            <button type="button" class="tr-seg-btn ${langMode === "ja" ? "active" : ""}" data-lang="ja">🇯🇵 原文</button>
          </div>
          <div class="tr-right">
            ${trStatus}
            <button type="button" class="ghost-btn small" id="btnXPmTranslate" ${state.reader.translating ? "disabled" : ""}>${p.translated ? "🔄 重译" : "🌐 翻译中文"}</button>
            ${p.text_zh ? `<button type="button" class="ghost-btn small" id="btnXPmCopyZh">📋 复制中文</button>` : ""}
          </div>
        </div>`
      : "";

  body.innerHTML = `
    <div class="result-actions pm-top-actions">
      ${displayImgs.length ? `<button class="primary-btn small" id="xPmGrabBtn">${dlImgs.length ? "重新检测/补抓原图" : "⚡ 保存全部原图到本地"}</button>` : ""}
      ${displayImgs.length ? `<button class="ghost-btn small btn-copy-qq" id="xPmCopyQqBtn" title="复制全部原图到剪贴板，去 QQ 按 Ctrl+V 即可发送">📋 复制全部图片 (发QQ)</button>` : ""}
      ${dlImgs.length ? `<button class="ghost-btn small" id="xPmShareBtn">📱 存到相册 / 分享</button>` : ""}
      ${displayImgs.length ? `<a class="ghost-btn small" href="${xZipUrl(p.site_id, p.tweet_id)}" download>📦 打包 ZIP</a>` : ""}
      ${p.saved_dir ? `<button class="ghost-btn small" id="xPmOpenDir">📂 打开本地文件夹</button>` : ""}
      <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">🔗 X 原推文</a>
    </div>
    ${imgStripHtml}
    ${trToolbar}
    ${readerHtml}
  `;

  $("#xTrLangSeg")?.querySelectorAll(".tr-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = btn.dataset.lang;
      state.reader.langMode = next;
      localStorage.setItem("sakamichi_lang_mode", next);
      if (next !== "ja" && !p.translated && !state.reader.translating) {
        renderXModalContent(p);
        triggerXTranslation(p.site_id, p.tweet_id, false);
      } else {
        renderXModalContent(p);
      }
    });
  });

  $("#btnXPmTranslate")?.addEventListener("click", () => {
    triggerXTranslation(p.site_id, p.tweet_id, Boolean(p.translated));
  });
  $("#btnXPmCopyZh")?.addEventListener("click", async () => {
    const ok = await copyText(p.text_zh || p.text || "");
    toast(ok ? "已复制中文译文" : "复制失败", ok ? "ok" : "err");
  });
  $("#xPmGrabBtn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const prev = b.textContent;
    b.disabled = true;
    b.textContent = "抓图中...";
    try {
      const res = await api("/api/x/grab", {
        method: "POST",
        body: { site_id: p.site_id, tweet_id: p.tweet_id, force_refresh: dlImgs.length > 0 },
      });
      toast(`已保存 ${res.total_images} 张原图`, "ok");
      await loadXPosts(true);
      openXPostModal(p.site_id, p.tweet_id);
    } catch (err) {
      toast(`抓图失败：${err.message}`, "err");
      b.disabled = false;
      b.textContent = prev;
    }
  });
  $("#xPmOpenDir")?.addEventListener("click", () => openFolder(p.saved_dir));
  $("#xPmCopyQqBtn")?.addEventListener("click", (e) => {
    copyPostImagesForQQ("x", p.site_id, p.tweet_id, p.url, e.currentTarget);
  });
  $("#xPmShareBtn")?.addEventListener("click", () =>
    shareImagesToPhone(
      displayImgs.map((i) => ({ url: i.src, name: i.filename })),
      `${p.author_name || "@" + p.handle} X 原图`,
      xZipUrl(p.site_id, p.tweet_id)
    )
  );
  body.querySelectorAll(".pm-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      openLightbox(
        displayImgs.map((im) => ({
          ...im,
          caption: `${p.author_name || "@" + p.handle} (${p.published_at || ""})`,
        })),
        Number(tile.dataset.idx)
      );
    });
  });
}

async function triggerXTranslation(siteId, tweetId, force = false) {
  const key = `x:${siteId}:${tweetId}`;
  if (state.reader.translating) return;
  state.reader.translating = true;
  if (state.reader.post && state.reader.openKey === key) renderXModalContent(state.reader.post);
  try {
    const res = await api("/api/x/translate", {
      method: "POST",
      body: { site_id: siteId, tweet_id: tweetId, force },
    });
    const updated = res.post;
    const idx = state.x.posts.findIndex((x) => x.site_id === siteId && x.tweet_id === tweetId);
    if (idx >= 0 && updated) {
      state.x.posts[idx] = { ...state.x.posts[idx], ...updated };
      renderXPosts();
    }
    state.reader.translating = false;
    if (updated && state.reader.openKey === key && !$("#postModal").classList.contains("hidden")) {
      renderXModalContent(updated);
    }
    if (!res.cached) toast("推文翻译完成并已缓存", "ok");
  } catch (err) {
    state.reader.translating = false;
    if (state.reader.post && state.reader.openKey === key) renderXModalContent(state.reader.post);
    toast(`翻译失败：${err.message}`, "err");
  }
}

/* ============ Member Instagram (Blog-Parity Grabbing & Bilingual Reader) ============ */
let igAcTimer = null;
let igAcSeq = 0;

function renderIgQuickChips() {
  const wrap = $("#igQuickChips");
  if (!wrap) return;
  const igMembers = state.members.filter((m) => m.instagram_handle);
  const starred = igMembers.filter((m) => m.starred);
  const popularNames = ["金村美玖", "田村保乃", "藤吉夏铃", "山崎天", "守屋丽奈", "贺喜遥香", "井上和", "八木仁爱", "安纳苍衣"];
  let chips = starred.slice(0, 10);
  if (chips.length < 8) {
    for (const zh of popularNames) {
      const found = state.members.find(
        (m) => m.name_zh === zh && !chips.some((c) => c.member_key === m.member_key)
      );
      if (found) chips.push(found);
      if (chips.length >= 9) break;
    }
  }
  wrap.innerHTML = chips
    .map((m) => {
      const dotCls =
        m.site_id === "sakurazaka46"
          ? "dot-sakura"
          : m.site_id === "nogizaka46"
          ? "dot-nogi"
          : m.site_id === "bokuao"
          ? "dot-bokuao"
          : "dot-hinata";
      const star = m.starred ? "★ " : "";
      return `<button class="qchip" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}" data-name="${esc(m.name_zh || m.name_ja)}">
        <span class="dot ${dotCls}"></span>${star}${esc(m.name_zh || m.name_ja)}
      </button>`;
    })
    .join("");

  wrap.querySelectorAll(".qchip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#igSearchInput").value = btn.dataset.name;
      grabIgMember({ site_id: btn.dataset.site, member_id: btn.dataset.id });
    });
  });
}

function renderIgAccountsBar() {
  const bar = $("#igAccountsBar");
  if (!bar) return;
  let accts = state.members.filter((m) => m.instagram_handle);
  if (state.ig.site) accts = accts.filter((m) => m.site_id === state.ig.site);
  if (state.ig.starred) accts = accts.filter((m) => m.starred);
  accts.sort((a, b) => {
    const sDiff = (b.starred ? 1 : 0) - (a.starred ? 1 : 0);
    if (sDiff) return sDiff;
    return String(b.latest_activity_at || "").localeCompare(String(a.latest_activity_at || ""));
  });

  const groupAccts = state.ig.groupAccounts || [];
  const filteredGroups = state.ig.site ? groupAccts.filter((g) => g.site_id === state.ig.site) : groupAccts;

  if (!accts.length && !filteredGroups.length) {
    bar.innerHTML = "";
    return;
  }

  const pills = [];
  if (state.ig.handle) {
    pills.push(`<button type="button" class="ig-acct-pill active" data-clear-handle="1">✕ 显示全部 (${esc(state.ig.memberLabel || "@" + state.ig.handle)})</button>`);
  }
  accts.forEach((m) => {
    const isAct = state.ig.handle && state.ig.handle.toLowerCase() === m.instagram_handle.toLowerCase();
    const dotCls =
      m.site_id === "sakurazaka46"
        ? "dot-sakura"
        : m.site_id === "nogizaka46"
        ? "dot-nogi"
        : m.site_id === "bokuao"
        ? "dot-bokuao"
        : "dot-hinata";
    pills.push(`<button type="button" class="ig-acct-pill ${isAct ? "active" : ""}" data-handle="${esc(m.instagram_handle)}" data-label="${esc(m.name_zh || m.name_ja)}" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}">
      <span class="dot ${dotCls}" style="width:6px;height:6px;border-radius:50%;"></span>
      <span>${m.starred ? "★ " : ""}${esc(m.name_zh || m.name_ja)}</span>
      <span class="ig-handle-sub">@${esc(m.instagram_handle)}</span>
    </button>`);
  });
  filteredGroups.forEach((g) => {
    const isAct = state.ig.handle && state.ig.handle.toLowerCase() === g.handle.toLowerCase();
    pills.push(`<button type="button" class="ig-acct-pill ${isAct ? "active" : ""}" data-handle="${esc(g.handle)}" data-label="${esc(g.name_zh)}" data-site="${esc(g.site_id)}">
      <span>🏛️ ${esc(g.name_zh)}</span>
      <span class="ig-handle-sub">@${esc(g.handle)}</span>
    </button>`);
  });

  bar.innerHTML = pills.join("");
  bar.querySelector('[data-clear-handle="1"]')?.addEventListener("click", () => {
    state.ig.handle = "";
    state.ig.memberLabel = "";
    renderIgAccountsBar();
    loadIgPosts(true).catch(() => {});
  });
  bar.querySelectorAll("[data-handle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const h = btn.dataset.handle;
      if (state.ig.handle && state.ig.handle.toLowerCase() === h.toLowerCase()) {
        state.ig.handle = "";
        state.ig.memberLabel = "";
      } else {
        state.ig.handle = h;
        state.ig.memberLabel = btn.dataset.label || `@${h}`;
      }
      renderIgAccountsBar();
      loadIgPosts(true).catch(() => {});
    });
  });
}

async function handleIgAutocomplete() {
  const input = $("#igSearchInput");
  const box = $("#igAutocompleteList");
  if (!input || !box) return;
  const q = input.value.trim();
  const seq = ++igAcSeq;
  if (!q || q.startsWith("@") || /^https?:\/\//i.test(q)) {
    box.classList.add("hidden");
    return;
  }
  try {
    const data = await api(`/api/members?q=${encodeURIComponent(q)}`);
    if (seq !== igAcSeq) return;
    const items = (data.members || []).slice(0, 8);
    if (!items.length) {
      box.innerHTML = `<div class="ac-item"><div class="ac-main"><div class="ac-meta">未找到匹配「${esc(q)}」的成员，也可直接输入 @IG用户名</div></div></div>`;
      box.classList.remove("hidden");
      return;
    }
    box.innerHTML = items
      .map((m) => {
        const av = m.avatar_url ? proxyImg(m.avatar_url) : "";
        const igTag = m.instagram_handle
          ? `<span class="badge badge-ig">@${esc(m.instagram_handle)}</span>`
          : `<span class="alias-tag">点击自动探测官网 IG</span>`;
        return `<div class="ac-item" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}" data-zh="${esc(m.name_zh)}">
          ${av ? `<img class="ac-avatar" src="${av}" loading="lazy" alt="" />` : `<div class="ac-avatar"></div>`}
          <div class="ac-main">
            <div class="ac-name-row">
              <span class="ac-zh">${esc(m.name_zh || m.name_ja)}</span>
              <span class="ac-ja">${esc(m.name_ja)}</span>
              ${siteBadge(m.site_id)}
              ${igTag}
            </div>
            <div class="ac-meta">别名: ${esc((m.aliases || []).slice(0, 5).join(" / "))}</div>
          </div>
          <button type="button" class="primary-btn small ac-grab-btn">抓 IG</button>
        </div>`;
      })
      .join("");
    box.classList.remove("hidden");

    box.querySelectorAll(".ac-item").forEach((row) => {
      row.addEventListener("click", () => {
        box.classList.add("hidden");
        $("#igSearchInput").value = row.dataset.zh;
        grabIgMember({ site_id: row.dataset.site, member_id: row.dataset.id });
      });
    });
  } catch {
    if (seq === igAcSeq) box.classList.add("hidden");
  }
}

async function grabIgMember(payload) {
  if (state.ig.grabbing) {
    toast("正在抓取 IG 原图中，请稍候...");
    return;
  }
  const btn = $("#btnIgQuickGrab");
  const count = Number($("#igGrabCount")?.value || 1);
  const panel = $("#igGrabResultPanel");
  $("#igAutocompleteList")?.classList.add("hidden");
  state.ig.grabbing = true;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "抓取中...";
  }
  try {
    const res = await api("/api/ig/grab-member", {
      method: "POST",
      body: { ...payload, count, force_refresh: true },
    });
    if (!res.ok) {
      if (res.candidates && res.candidates.length) {
        panel.innerHTML = `
          <div class="result-head">
            <strong>${esc(res.message)}</strong>
            <button type="button" class="ghost-btn small" id="btnCloseIgCand">关闭</button>
          </div>
          <div class="quick-chips">
            ${res.candidates
              .map(
                (c) => `<button type="button" class="qchip ig-cand-btn" data-site="${esc(c.member.site_id)}" data-id="${esc(c.member.member_id)}" data-zh="${esc(c.member.name_zh)}">
                  ${siteBadge(c.member.site_id)} ${esc(c.member.name_zh)} ${c.member.instagram_handle ? `(@${esc(c.member.instagram_handle)})` : ""}
                </button>`
              )
              .join("")}
          </div>`;
        panel.classList.remove("hidden");
        $("#btnCloseIgCand")?.addEventListener("click", () => panel.classList.add("hidden"));
        panel.querySelectorAll(".ig-cand-btn").forEach((b) => {
          b.addEventListener("click", () => {
            $("#igSearchInput").value = b.dataset.zh;
            grabIgMember({ site_id: b.dataset.site, member_id: b.dataset.id });
          });
        });
      } else {
        toast(res.message || "抓取 IG 失败", "err");
      }
      return;
    }

    renderIgGrabResult(res);
    const firstDir = res.results?.[0]?.saved_dir;
    const firstPost = res.results?.[0]?.post;
    const acts = [];
    if (firstDir) acts.push({ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(firstDir) });
    if (firstPost?.site_id && firstPost?.shortcode) {
      acts.push({ label: "📖 查看 / 翻译", onClick: () => openIgPostModal(firstPost.site_id, firstPost.shortcode) });
    }
    const who = res.member?.name_zh || `@${res.handle}`;
    const storyNote = res.stories_included
      ? `（另含当前在架快拍${Number(res.stories_new || 0) > 0 ? `，新增 ${Number(res.stories_new)} 条` : "，均已存档"}）`
      : "";
    toast(`已抓取 ${who} 最新 ${res.total_posts} 条 IG，共 ${res.total_images} 张原图！${storyNote}`, "ok", acts);
    await loadMembers().catch(() => {});
    renderIgAccountsBar();
    await loadIgPosts(true);
  } catch (err) {
    toast(`抓取 IG 失败：${err.message}`, "err");
  } finally {
    state.ig.grabbing = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "抓取 IG 原图";
    }
  }
}

function renderIgGrabResult(res) {
  const panel = $("#igGrabResultPanel");
  if (!panel) return;
  const m = res.member;
  const who = m ? `${m.name_zh || m.name_ja} (@${res.handle})` : `@${res.handle}`;
  const blocksHtml = (res.results || [])
    .map((item, bIdx) => {
      const p = item.post;
      const isStory = p.post_type === "story" || Boolean(p.is_story);
      const imgs = (p.images || []).filter((i) => i.downloaded);
      const vidCnt = Number(item.total_videos || p.video_count || 0);
      const capHead =
        (p.caption || "").trim().split("\n")[0]?.slice(0, 60) ||
        (isStory ? `⚡ 24h 快拍 · ${vidCnt > 0 ? "原视频" : "原图"}` : "(无配文)");
      const imgGrid = imgs.length
        ? `<div class="img-strip">
            ${imgs
              .map(
                (img, idx) => `<div class="img-tile ig-tile" data-bidx="${bIdx}" data-iidx="${idx}">
                  <img src="${igLocalImgUrl(p.site_id, p.shortcode, img.idx)}" loading="lazy" alt="" />
                  ${img.is_video ? `<span class="img-tile-video">${img.video_downloaded ? "🎬 视频" : "🎬"}</span>` : ""}
                  <span class="img-tile-idx">${img.idx}/${imgs.length}</span>
                </div>`
              )
              .join("")}
          </div>`
        : `<p class="form-help">这条动态没有可保存的图片。</p>`;

      return `<div class="result-post-block">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          ${siteBadge(p.site_id)}
          ${isStory ? `<span class="badge badge-story">⚡ 快拍</span>` : ""}
          <strong>${esc(capHead)}</strong>
          <span class="blog-date">${esc(p.published_at)}</span>
          <span class="badge badge-ok">共 ${item.total_images} 图${vidCnt > 0 ? ` + ${vidCnt} 视频` : ""}（新下 ${item.downloaded_now}）</span>
        </div>
        <div class="result-actions">
          <button class="primary-btn small ig-open-modal-btn" data-site="${esc(p.site_id)}" data-sc="${esc(p.shortcode)}">📖 查看 / 双语翻译</button>
          ${imgs.length ? `<button class="ghost-btn small btn-copy-qq ig-copy-qq-btn" data-bidx="${bIdx}">📋 复制全部图片 (发QQ)</button>` : ""}
          ${imgs.length ? `<button class="ghost-btn small ig-share-btn" data-bidx="${bIdx}">📱 存到相册 / 分享</button>` : ""}
          ${imgs.length ? `<a class="ghost-btn small" href="${igZipUrl(p.site_id, p.shortcode)}" download>📦 打包 ZIP</a>` : ""}
          <button class="ghost-btn small ig-open-dir-btn" data-path="${esc(item.saved_dir)}">📂 打开本地文件夹</button>
          <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">🔗 IG 原帖</a>
        </div>
        ${imgGrid}
      </div>`;
    })
    .join("");

  panel.innerHTML = `
    <div class="result-head">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span style="font-size:16px;font-weight:700;">✅ ${esc(who)} IG 抓图完成</span>
      </div>
      <button class="ghost-btn small" id="btnCloseIgResult">收起</button>
    </div>
    ${blocksHtml}
  `;
  panel.classList.remove("hidden");
  panel.scrollIntoView({ behavior: "smooth", block: "nearest" });

  $("#btnCloseIgResult")?.addEventListener("click", () => panel.classList.add("hidden"));
  panel.querySelectorAll(".ig-open-dir-btn").forEach((b) => b.addEventListener("click", () => openFolder(b.dataset.path)));
  panel.querySelectorAll(".ig-open-modal-btn").forEach((b) =>
    b.addEventListener("click", () => openIgPostModal(b.dataset.site, b.dataset.sc))
  );
  panel.querySelectorAll(".ig-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      const bIdx = Number(tile.dataset.bidx);
      const iIdx = Number(tile.dataset.iidx);
      const p = res.results[bIdx].post;
      const lbItems = (p.images || [])
        .filter((i) => i.downloaded)
        .map((i) => ({
          kind: "ig",
          src: igLocalImgUrl(p.site_id, p.shortcode, i.idx),
          downloadUrl: igLocalImgUrl(p.site_id, p.shortcode, i.idx, true),
          origUrl: p.url,
          localPath: i.local_path || p.saved_dir || "",
          siteId: p.site_id,
          postId: p.shortcode,
          filename: i.filename || `${p.shortcode}_${i.idx}.jpg`,
          caption: `${p.member_name_zh || "@" + p.handle} (${p.published_at})`,
        }));
      openLightbox(lbItems, iIdx);
    });
  });
  panel.querySelectorAll(".ig-copy-qq-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = res.results[Number(btn.dataset.bidx)].post;
      copyPostImagesForQQ("ig", p.site_id, p.shortcode, p.url, btn);
    });
  });
  panel.querySelectorAll(".ig-share-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const p = res.results[Number(btn.dataset.bidx)].post;
      const imgs = (p.images || []).filter((i) => i.downloaded);
      await shareImagesToPhone(
        imgs.map((i) => ({ url: igLocalImgUrl(p.site_id, p.shortcode, i.idx), name: i.filename || `ig_${i.idx}.jpg` })),
        `${p.member_name_zh || "@" + p.handle} Instagram 图片`,
        igZipUrl(p.site_id, p.shortcode)
      );
    });
  });
}

async function grabIgStories(payload) {
  if (state.ig.grabbingStories) {
    toast("正在获取快拍中，请稍候...");
    return;
  }
  const btn = $("#btnIgGrabStories");
  const panel = $("#igGrabResultPanel");
  $("#igAutocompleteList")?.classList.add("hidden");
  state.ig.grabbingStories = true;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "抓快拍中...";
  }
  try {
    const res = await api("/api/ig/stories/grab-member", {
      method: "POST",
      body: { ...payload, force_refresh: true },
    });
    if (!res.ok) {
      if (res.candidates && res.candidates.length && panel) {
        panel.innerHTML = `
          <div class="result-head">
            <strong>${esc(res.message)}</strong>
            <button type="button" class="ghost-btn small" id="btnCloseIgCand">关闭</button>
          </div>
          <div class="quick-chips">
            ${res.candidates
              .map(
                (c) => `<button type="button" class="qchip ig-cand-btn" data-site="${esc(c.member.site_id)}" data-id="${esc(c.member.member_id)}" data-zh="${esc(c.member.name_zh)}">
                  ${siteBadge(c.member.site_id)} ${esc(c.member.name_zh)} ${c.member.instagram_handle ? `(@${esc(c.member.instagram_handle)})` : ""}
                </button>`
              )
              .join("")}
          </div>`;
        panel.classList.remove("hidden");
        $("#btnCloseIgCand")?.addEventListener("click", () => panel.classList.add("hidden"));
        panel.querySelectorAll(".ig-cand-btn").forEach((b) => {
          b.addEventListener("click", () => {
            $("#igSearchInput").value = b.dataset.zh;
            grabIgStories({ site_id: b.dataset.site, member_id: b.dataset.id });
          });
        });
      } else {
        toast(res.message || "获取 IG 快拍失败", "err");
      }
      return;
    }

    if (res.empty) {
      toast(res.message || `@${res.handle} 当前 24 小时内暂无公开快拍`);
      return;
    }

    renderIgGrabResult(res);
    const firstDir = res.results?.[0]?.saved_dir;
    const firstStory = res.results?.[0]?.post;
    const acts = [];
    if (firstDir) acts.push({ label: "📂 打开快拍目录", primary: true, onClick: () => openFolder(firstDir) });
    if (firstStory?.site_id && firstStory?.shortcode) {
      acts.push({ label: "⚡ 立即查看", onClick: () => openIgPostModal(firstStory.site_id, firstStory.shortcode) });
    }
    const who = res.member?.name_zh || `@${res.handle}`;
    const vidPart = res.total_videos > 0 ? `（含 ${res.total_videos} 个视频）` : "";
    toast(`已永久存档 ${who} 的 ${res.total_stories} 条 24h 快拍${vidPart}！`, "ok", acts);
    await loadIgPosts(true);
  } catch (err) {
    toast(`抓取快拍失败：${err.message}`, "err");
  } finally {
    state.ig.grabbingStories = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⚡ 抓快拍";
    }
  }
}

async function loadIgStoriesStrip() {
  const strip = $("#igStoriesStrip");
  if (!strip) return;
  try {
    const qs = new URLSearchParams({ limit: "60" });
    if (state.ig.site) qs.set("site_id", state.ig.site);
    if (state.ig.starred) qs.set("starred_only", "1");
    const data = await api(`/api/ig/stories?${qs.toString()}`);
    const list = data.stories || [];
    state.ig.stories = list;
    if (!list.length) {
      strip.classList.add("hidden");
      strip.innerHTML = "";
      return;
    }
    const byHandle = new Map();
    list.forEach((s) => {
      const h = (s.handle || "").toLowerCase();
      if (!byHandle.has(h)) {
        byHandle.set(h, {
          handle: s.handle,
          siteId: s.site_id,
          name: s.member_name_zh || s.member_name_ja || `@${s.handle}`,
          items: [],
          latestAt: s.published_at || "",
        });
      }
      byHandle.get(h).items.push(s);
    });
    const groups = Array.from(byHandle.values());
    strip.innerHTML = `
      <div class="ig-stories-strip-head">
        <span>⚡ <b>IG 快拍存档</b> · 已保存 ${groups.length} 位成员共 ${list.length} 条 24h 快拍（永久本地保存防过期）</span>
        <button type="button" class="ghost-btn small" id="btnStripToggleStories">${state.ig.contentKind === "stories" ? "返回全部动态" : "仅看全部快拍 →"}</button>
      </div>
      <div class="ig-stories-row">
        ${groups
          .map((g) => {
            const first = g.items[0];
            const dlFirst = (first.images || []).find((i) => i.downloaded && i.exists);
            const thumb = dlFirst
              ? igLocalImgUrl(first.site_id, first.shortcode, dlFirst.idx)
              : first.cover_url
              ? igPreviewUrl(first.site_id, first.shortcode, 1)
              : "";
            const isAct = state.ig.handle && state.ig.handle.toLowerCase() === (g.handle || "").toLowerCase();
            return `<button type="button" class="ig-story-ring-item ${isAct ? "active" : ""}" data-handle="${esc(g.handle)}" data-label="${esc(g.name)}" data-sc="${esc(first.shortcode)}" data-site="${esc(first.site_id)}" title="${esc(g.name)} (@${esc(g.handle)}) · ${g.items.length} 条快拍">
              <div class="ig-story-ring">
                ${thumb ? `<img class="ig-story-ring-avatar" src="${thumb}" loading="lazy" decoding="async" alt="" />` : `<div class="ig-story-ring-avatar">${esc(g.name.slice(0, 1))}</div>`}
                <span class="ig-story-count">${g.items.length}</span>
              </div>
              <span class="ig-story-name">${esc(g.name)}</span>
              <span class="ig-story-time">${esc(fmtShortTime(g.latestAt))}</span>
            </button>`;
          })
          .join("")}
      </div>`;
    strip.classList.remove("hidden");

    $("#btnStripToggleStories")?.addEventListener("click", () => {
      state.ig.contentKind = state.ig.contentKind === "stories" ? "all" : "stories";
      $("#igKindFilters")?.querySelectorAll("[data-kind]").forEach((b) => b.classList.toggle("active", b.dataset.kind === state.ig.contentKind));
      loadIgPosts(true).catch(() => {});
    });
    strip.querySelectorAll(".ig-story-ring-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const h = btn.dataset.handle;
        if (state.ig.handle && state.ig.handle.toLowerCase() === h.toLowerCase() && state.ig.contentKind === "stories") {
          openIgPostModal(btn.dataset.site, btn.dataset.sc);
          return;
        }
        state.ig.handle = h;
        state.ig.memberLabel = btn.dataset.label || `@${h}`;
        state.ig.contentKind = "stories";
        $("#igKindFilters")?.querySelectorAll("[data-kind]").forEach((b) => b.classList.toggle("active", b.dataset.kind === "stories"));
        renderIgAccountsBar();
        loadIgPosts(true).catch(() => {});
      });
    });
  } catch {
    strip.classList.add("hidden");
  }
}

async function loadIgPosts(reset = true) {
  const updateIgCounter = (stats) => {
    const wrap = $("#igActiveFilterWrap");
    if (wrap) {
      const igMembersCnt = stats?.ig_members || state.members.filter((m) => m.instagram_handle).length;
      const kindLbl = state.ig.contentKind === "stories" ? "快拍" : state.ig.contentKind === "posts" ? "帖子" : "动态";
      wrap.textContent = state.ig.handle
        ? `筛选: ${state.ig.memberLabel || "@" + state.ig.handle} · ${state.ig.posts.length} 条${kindLbl}`
        : `已登记 ${igMembersCnt} 位成员 IG · 当前显示 ${state.ig.posts.length} 条${kindLbl}`;
    }
  };

  if (reset) {
    state.ig.offset = 0;
    const igGrid = $("#igGrid");
    if (igGrid && !state.ig.posts.length) renderSkeletonGrid(igGrid, 8, "card");
    const qs = new URLSearchParams({ limit: "16", offset: "0" });
    if (state.ig.site) qs.set("site_id", state.ig.site);
    if (state.ig.starred) qs.set("starred_only", "1");
    if (state.ig.downloaded) qs.set("downloaded_only", "1");
    if (state.ig.contentKind && state.ig.contentKind !== "all") qs.set("content_kind", state.ig.contentKind);
    if (state.ig.handle) qs.set("handle", state.ig.handle);

    const data = await api(`/api/ig/posts?${qs.toString()}`);
    renderStats(data.stats);
    const batch = data.posts || [];
    state.ig.posts = batch;
    state.ig.offset = state.ig.posts.length;
    renderIgPosts();
    const hasMore =
      state.ig.site === "following"
        ? true
        : data.has_more !== undefined
        ? Boolean(data.has_more)
        : batch.length >= 16;
    $("#btnLoadMoreIgPosts")?.classList.toggle("hidden", !hasMore);
    setLoadMoreHint(
      "hintLoadMoreIg",
      hasMore,
      state.ig.handle
        ? `已到本地存档最早一条（该成员共 ${state.ig.posts.length} 条）；要更早的可在搜索框粘贴帖子链接直接抓取。`
        : "已到本地存档最早一条；IG 镜像每位成员只公开最近 12 条，更早的内容需要用帖子链接直接抓取。"
    );
    updateIgCounter(data.stats);
    loadIgStoriesStrip();
    return;
  }

  const btn = $("#btnLoadMoreIgPosts");
  const prevLabel = btn?.textContent || "加载更多（获取更早 10 条）";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "正在加载/抓取更早 10 条...";
  }
  try {
    const res = await api("/api/ig/load-more", {
      method: "POST",
      body: {
        site_id: state.ig.site || null,
        handle: state.ig.handle || null,
        starred_only: state.ig.starred,
        downloaded_only: state.ig.downloaded,
        content_kind: state.ig.contentKind || "all",
        offset: state.ig.posts.length,
        count: 10,
      },
    });
    if (res.stats) renderStats(res.stats);
    if (Array.isArray(res.all_posts)) {
      state.ig.posts = res.all_posts;
    } else {
      const seen = new Set(state.ig.posts.map((x) => `${x.site_id}:${x.shortcode}`));
      const fresh = (res.posts || []).filter((x) => !seen.has(`${x.site_id}:${x.shortcode}`));
      state.ig.posts = [...state.ig.posts, ...fresh];
    }
    state.ig.offset = state.ig.posts.length;
    renderIgPosts();
    btn?.classList.toggle("hidden", !res.has_more);
    if (res.checked_members > 0) {
      setLoadMoreHint(
        "hintLoadMoreIg",
        false,
        `本轮补抓了 ${res.checked_members} 位成员${res.new_count > 0 ? `，新增 ${res.new_count} 条` : "（暂无新增）"}；继续点「加载更多」会一轮轮把全团历史补齐。`
      );
    } else {
      setLoadMoreHint(
        "hintLoadMoreIg",
        Boolean(res.has_more),
        "已到本地存档最早一条；稍等片刻再点「加载更多」会继续补抓其他成员。"
      );
    }
    updateIgCounter(res.stats);
    if (res.new_count > 0) {
      toast(`已新抓取 ${res.checked_members} 位成员并缓存 ${res.new_count} 条 IG 动态`, "ok");
    }
  } catch (err) {
    toast(`加载更多 IG 失败：${err.message}`, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  }
}

function renderIgPosts() {
  const grid = $("#igGrid");
  if (!grid) return;
  if (!state.ig.posts.length) {
    grid.innerHTML = `<div class="empty-state">${
      state.ig.contentKind === "stories"
        ? "暂无 IG 快拍存档。可在上方输入成员简称并点击「⚡ 抓快拍」，或点击工具栏「⚡ 刷新快拍」拉取并永久保存 24h 快拍！"
        : "暂无 Instagram 动态记录。可直接在上方输入成员简称（如「寿司」「保乃」「贺喜」「仁爱」）秒抓最新原图，或点击「🔎 同步官网 IG」后点「🔄 刷新动态」！"
    }</div>`;
    return;
  }

  grid.innerHTML = state.ig.posts
    .map((p, idx) => {
      const isStory = p.post_type === "story" || Boolean(p.is_story);
      const dlImgs = (p.images || []).filter((i) => i.downloaded && i.exists);
      const actualDl = dlImgs.length;
      const vidCount = Number(p.video_count || 0) || (p.post_type === "video" || p.video_url || p.video_b64 ? 1 : 0);
      const dlVids = (p.images || []).filter((i) => i.is_video && i.video_downloaded && i.video_exists);
      const hasLocalVid = Boolean(p.video_downloaded && p.video_exists) || dlVids.length > 0;
      const isVideoOnly = (p.post_type === "video" || isStory) && vidCount > 0 && (p.image_count || 0) <= 1;
      const coverSrc = actualDl
        ? igLocalImgUrl(p.site_id, p.shortcode, dlImgs[0].idx, false, true)
        : p.image_count > 0 || p.cover_url || p.cover_b64
        ? igPreviewUrl(p.site_id, p.shortcode, 1, true)
        : "";
      const imgLoadAttr = idx < 4 ? `loading="eager" fetchpriority="high"` : `loading="lazy"`;
      const typeTag =
        vidCount > 0 && (p.image_count || 0) > 1
          ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">📷 ${p.image_count} · 🎬 ${vidCount}</span>`
          : vidCount > 0
          ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">🎬 视频</span>`
          : p.image_count > 1
          ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">📷 ${p.image_count} 图</span>`
          : "";
      const dlBadge = hasLocalVid
        ? `<span class="badge badge-ok">${isVideoOnly ? "🎬 已存视频" : `已存 ${actualDl}图+视频`}</span>`
        : actualDl > 0
        ? `<span class="badge badge-ok">${vidCount > 0 ? `已存封面 · 🎬` : `已存 ${actualDl} 图`}</span>`
        : typeTag;
      const storyBadge = isStory ? `<span class="badge badge-story">⚡ 快拍</span>` : "";
      const trBadge = p.translated ? `<span class="badge badge-tr">译</span>` : "";
      const displayCap = decodeHtmlEntities(p.caption_zh || p.caption || "")
        .replace(/[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe0e\ufe0f\ufeff\u2800\u3164]+/g, "")
        .trim();
      const firstLine =
        displayCap.split("\n").find((ln) => ln.trim()) ||
        (isStory ? `⚡ 24h 快拍 · ${vidCount > 0 ? "原视频" : "原图"}` : `@${p.handle}`);
      const excerpt = displayCap.replace(/\n+/g, " ").slice(0, 95);
      const primaryLabel = hasLocalVid
        ? "▶️ 看视频"
        : isVideoOnly
        ? "🎬 抓视频"
        : actualDl > 0
        ? "查看/补抓"
        : isStory
        ? "⚡ 存档快拍"
        : "一键抓图";

      return `<article class="blog-card ig-card" data-site="${esc(p.site_id)}" data-sc="${esc(p.shortcode)}">
        <div class="blog-cover" data-action="detail">
          ${coverSrc ? `<img src="${coverSrc}" ${imgLoadAttr} decoding="async" alt="" onerror="this.style.opacity=0.2" />` : `<div class="blog-cover-empty">暂无封面</div>`}
          <div class="blog-cover-badges">
            <div style="display:flex;gap:4px;align-items:center;">${siteBadge(p.site_id)}${storyBadge}${trBadge}</div>
            ${dlBadge}
          </div>
          ${vidCount > 0 ? `<div class="tk-play-pill">▶</div>` : ""}
        </div>
        <div class="blog-body">
          <div class="blog-meta-row">
            <span class="blog-member${p.member_id ? " blog-member-link" : ""}" data-action="member" data-mid="${esc(p.member_id || "")}">${esc(p.member_name_zh || p.member_name_ja || "@" + p.handle)} <span style="font-weight:400;font-size:11px;color:var(--text-3);">@${esc(p.handle)}</span></span>
            <span class="blog-date">${esc(p.published_at)}</span>
          </div>
          <h3 class="blog-title" data-action="detail">${esc(firstLine.slice(0, 48))}</h3>
          <p class="blog-excerpt">${esc(excerpt)}</p>
          <div class="blog-actions">
            <button class="primary-btn small" data-action="grab">${primaryLabel}</button>
            ${actualDl > 0 || p.image_count > 0 || p.cover_url || p.cover_b64 ? `<button class="ghost-btn small btn-copy-qq" data-action="copy-qq" title="一键复制全部原图到剪贴板，去 QQ 按 Ctrl+V 一次发送" style="flex:0 0 auto;padding:7px 9px;">📋</button>` : ""}
            ${(actualDl > 0 || hasLocalVid) && p.saved_dir ? `<button class="ghost-btn small" data-action="folder" title="打开本地保存文件夹" style="flex:0 0 auto;padding:7px 9px;">📂</button>` : ""}
            ${actualDl > 0 || hasLocalVid ? `<a class="ghost-btn small" href="${igZipUrl(p.site_id, p.shortcode)}" download>ZIP</a>` : ""}
            <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">原帖</a>
          </div>
        </div>
      </article>`;
    })
    .join("");

  grid.querySelectorAll(".ig-card").forEach((card) => {
    const siteId = card.dataset.site;
    const sc = card.dataset.sc;
    card.querySelectorAll('[data-action="detail"]').forEach((el) => {
      el.addEventListener("click", () => openIgPostModal(siteId, sc));
    });
    card.querySelector('[data-action="member"]')?.addEventListener("click", (e) => {
      const mid = e.currentTarget.dataset.mid;
      if (mid) {
        e.stopPropagation();
        openMemberHub(siteId, mid);
      }
    });
    card.querySelector('[data-action="folder"]')?.addEventListener("click", () => {
      const post = state.ig.posts.find((x) => x.site_id === siteId && x.shortcode === sc);
      if (post?.saved_dir) openFolder(post.saved_dir);
    });
    card.querySelector('[data-action="copy-qq"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      const post = state.ig.posts.find((x) => x.site_id === siteId && x.shortcode === sc);
      copyPostImagesForQQ("ig", siteId, sc, post?.url || "", e.currentTarget);
    });
    const grabBtn = card.querySelector('[data-action="grab"]');
    grabBtn?.addEventListener("click", async () => {
      const post = state.ig.posts.find((x) => x.site_id === siteId && x.shortcode === sc);
      const actualDl = (post?.images || []).filter((i) => i.downloaded && i.exists).length;
      const vidCnt = Number(post?.video_count || 0) || (post?.post_type === "video" ? 1 : 0);
      const hasVid = Boolean(post?.video_downloaded && post?.video_exists) || (post?.images || []).some((i) => i.video_downloaded && i.video_exists);
      if ((vidCnt > 0 && hasVid) || (vidCnt === 0 && actualDl > 0)) {
        openIgPostModal(siteId, sc);
        return;
      }
      const prevLabel = grabBtn.textContent;
      grabBtn.disabled = true;
      grabBtn.textContent = vidCnt > 0 ? "下载视频中..." : "抓图中...";
      try {
        const res = await api("/api/ig/grab", {
          method: "POST",
          body: { site_id: siteId, shortcode: sc },
        });
        const vidMsg = res.total_videos > 0 ? ` + ${res.total_videos - (res.videos_failed_count || 0)} 个视频` : "";
        toast(
          `IG 抓取成功：共 ${res.total_images} 图${vidMsg}`,
          "ok",
          res.saved_dir ? [{ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(res.saved_dir) }] : []
        );
        await loadIgPosts(true);
        openIgPostModal(siteId, sc);
      } catch (err) {
        toast(`IG 抓取失败：${err.message}`, "err");
      } finally {
        grabBtn.disabled = false;
        grabBtn.textContent = prevLabel;
      }
    });
  });
}

function buildIgDisplayImages(p) {
  const rowByIdx = new Map();
  (p.images || []).forEach((i) => {
    rowByIdx.set(Number(i.idx), i);
  });
  const total = Math.max((p.image_urls || []).length, (p.images || []).length, p.cover_url || p.cover_b64 ? 1 : 0);
  const out = [];
  for (let idx = 1; idx <= total; idx++) {
    const row = rowByIdx.get(idx);
    const isDl = Boolean(row && row.downloaded && row.exists);
    const isVid = Boolean(row?.is_video) || (idx === 1 && p.post_type === "video");
    const vidDl = Boolean(row?.video_downloaded && row?.video_exists) || (idx === 1 && Boolean(p.video_downloaded && p.video_exists));
    if (isDl) {
      out.push({
        kind: "ig",
        src: igLocalImgUrl(p.site_id, p.shortcode, idx),
        downloadUrl: igLocalImgUrl(p.site_id, p.shortcode, idx, true),
        origUrl: p.url,
        localPath: row.local_path || p.saved_dir || "",
        siteId: p.site_id,
        postId: p.shortcode,
        filename: row.filename || `${p.shortcode}_${idx}.jpg`,
        idx,
        downloaded: true,
        isVideo: isVid,
        videoDownloaded: vidDl,
        videoSizeBytes: Number(row?.video_size_bytes || (idx === 1 ? p.video_size_bytes : 0) || 0),
        videoSrc: vidDl ? igVideoUrl(p.site_id, p.shortcode, idx) : "",
        videoDownloadUrl: vidDl ? igVideoUrl(p.site_id, p.shortcode, idx, true) : "",
      });
    } else {
      out.push({
        kind: "ig",
        src: igPreviewUrl(p.site_id, p.shortcode, idx),
        downloadUrl: igPreviewUrl(p.site_id, p.shortcode, idx),
        origUrl: p.url,
        localPath: "",
        siteId: p.site_id,
        postId: p.shortcode,
        filename: `${p.shortcode}_${idx}.jpg`,
        idx,
        downloaded: false,
        isVideo: isVid,
        videoDownloaded: vidDl,
        videoSizeBytes: Number(row?.video_size_bytes || (idx === 1 ? p.video_size_bytes : 0) || 0),
        videoSrc: vidDl ? igVideoUrl(p.site_id, p.shortcode, idx) : "",
        videoDownloadUrl: vidDl ? igVideoUrl(p.site_id, p.shortcode, idx, true) : "",
      });
    }
  }
  return out;
}

function renderIgModalContent(p) {
  state.reader.kind = "ig";
  state.reader.post = p;
  const body = $("#postModalBody");
  const displayImgs = buildIgDisplayImages(p);
  const dlImgs = displayImgs.filter((i) => i.downloaded);
  const videoItems = displayImgs.filter((i) => i.isVideo);
  if (!videoItems.length && (p.post_type === "video" || p.video_url || p.video_b64 || (p.video_count || 0) > 0)) {
    const hasTopVid = Boolean(p.video_downloaded && p.video_exists);
    videoItems.push({
      idx: 1,
      src: displayImgs[0]?.src || igPreviewUrl(p.site_id, p.shortcode, 1),
      isVideo: true,
      videoDownloaded: hasTopVid,
      videoSizeBytes: Number(p.video_size_bytes || 0),
      videoSrc: hasTopVid ? igVideoUrl(p.site_id, p.shortcode) : "",
      videoDownloadUrl: hasTopVid ? igVideoUrl(p.site_id, p.shortcode, "", true) : "",
    });
  }
  const hasAnyVideo = videoItems.length > 0;
  const allVideosSaved = hasAnyVideo && videoItems.every((v) => v.videoDownloaded);
  const langMode = state.reader.langMode || state.config?.translation?.default_view_mode || "bilingual";

  const who = p.member_name_zh || p.member_name_ja || `@${p.handle}`;
  const isStory = p.post_type === "story" || Boolean(p.is_story);
  $("#postModalTitle").textContent = `${who} · ${isStory ? "Instagram 24h 快拍" : "Instagram 动态"}`;
  const igMemHtml = p.member_id
    ? `<span class="blog-member-link" id="igPmMemberJump">${esc(who)}</span>`
    : esc(who);
  $("#postModalMeta").innerHTML = `${siteBadge(p.site_id)} ${isStory ? `<span class="badge badge-story">⚡ 快拍</span> ` : ""}${igMemHtml} <span class="badge badge-ig">@${esc(p.handle)}</span> · ${esc(p.published_at)}${p.likes_count ? ` · ❤️ ${p.likes_count}` : ""}`;
  $("#igPmMemberJump")?.addEventListener("click", () => {
    $("#postModal").classList.add("hidden");
    openMemberHub(p.site_id, p.member_id);
  });

  const trEnabled = state.config?.translation?.enabled !== false;
  const trStatus = state.reader.translating
    ? `<span class="tr-status-pill">🌐 正在翻译配文...</span>`
    : p.translated
    ? `<span class="tr-status-pill">✅ 已译 (${esc(p.translated_engine || "google")})</span>`
    : `<span class="tr-status-pill">原文配文</span>`;

  const videoSectionHtml = hasAnyVideo
    ? `<div class="ig-video-section">
        ${videoItems
          .map(
            (vi, vk) => `<div class="ig-video-card" id="igVidCard_${vi.idx}">
              ${
                vi.videoDownloaded
                  ? `<video controls playsinline webkit-playsinline preload="metadata" poster="${vi.src}" src="${vi.videoSrc}"></video>
                     <div class="ig-video-bar">
                       <span>🎬 IG 原视频${videoItems.length > 1 ? ` #${vk + 1}（第 ${vi.idx} 项）` : ""}${vi.videoSizeBytes ? ` · ${formatBytes(vi.videoSizeBytes)}` : ""}</span>
                       <div class="inline-actions">
                         <a class="ghost-btn small" href="${vi.videoDownloadUrl}" download>⬇️ 保存 MP4</a>
                       </div>
                     </div>`
                  : `<div class="ig-video-placeholder">
                       <img src="${vi.src}" alt="" />
                       <div class="ig-video-placeholder-cta">
                         <button type="button" class="primary-btn small ig-dl-video-btn">⚡ 下载并播放 IG 原视频${videoItems.length > 1 ? `（含第 ${vi.idx} 项）` : ""}</button>
                       </div>
                     </div>`
              }
            </div>`
          )
          .join("")}
      </div>`
    : "";

  const imgStripHtml = displayImgs.length
    ? `<div class="pm-photo-head">
        <span class="pm-photo-count">🖼️ 共 ${displayImgs.length} 项媒体${hasAnyVideo ? `（含 ${videoItems.length} 个视频）` : ""}${dlImgs.length ? ` · 已保存 ${dlImgs.length} 图到本地` : " · 点击任意图片查看大图"}</span>
      </div>
      <div class="img-strip pm-photo-grid">
        ${displayImgs
          .map(
            (im, k) => `<div class="img-tile pm-tile" data-idx="${k}">
              <img src="${im.src}" loading="lazy" alt="" />
              ${im.isVideo ? `<span class="img-tile-video">${im.videoDownloaded ? "🎬 视频" : "🎬 未下"}</span>` : ""}
              <span class="img-tile-idx">${k + 1}/${displayImgs.length}</span>
              ${im.downloaded ? `<span class="img-tile-dl" title="已保存原图到本地">✓</span>` : ""}
            </div>`
          )
          .join("")}
      </div>`
    : `<p class="form-help">这条动态没有附带图片。</p>`;

  const blocks = (p.translated_blocks && p.translated_blocks.length)
    ? p.translated_blocks
    : (p.caption || "").split("\n").filter((x) => x.trim()).map((ln) => ({ type: "text", text: ln.trim(), text_zh: "" }));

  let readerHtml = "";
  if (blocks.length) {
    const parts = blocks
      .filter((b) => b.type === "text")
      .map((blk) => {
        const ja = blk.text || "";
        const zh = blk.text_zh || "";
        const gapCls = blk.gap ? " gap" : "";
        if (langMode === "ja" || !p.translated) {
          return `<div class="ar-block${gapCls}"><div class="ar-ja solo">${esc(ja)}</div></div>`;
        }
        if (langMode === "zh") {
          return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh || ja)}</div></div>`;
        }
        if (!zh || zh === ja) {
          return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh || ja)}</div></div>`;
        }
        return `<div class="ar-block${gapCls}"><div class="ar-zh">${esc(zh)}</div><div class="ar-ja">${esc(ja)}</div></div>`;
      })
      .join("");
    readerHtml = `<div class="article-reader">${parts}</div>`;
  }

  const igTrToolbar =
    trEnabled && (p.caption || "").trim()
      ? `<div class="tr-toolbar">
          <div class="tr-seg" id="igTrLangSeg">
            <button type="button" class="tr-seg-btn ${langMode === "zh" ? "active" : ""}" data-lang="zh">🇨🇳 中文</button>
            <button type="button" class="tr-seg-btn ${langMode === "bilingual" ? "active" : ""}" data-lang="bilingual">🔀 双语对照</button>
            <button type="button" class="tr-seg-btn ${langMode === "ja" ? "active" : ""}" data-lang="ja">🇯🇵 原文</button>
          </div>
          <div class="tr-right">
            ${trStatus}
            <button type="button" class="ghost-btn small" id="btnIgPmTranslate" ${state.reader.translating ? "disabled" : ""}>${p.translated ? "🔄 重译" : "🌐 翻译中文"}</button>
            ${p.caption_zh ? `<button type="button" class="ghost-btn small" id="btnIgPmCopyZh">📋 复制中文</button>` : ""}
          </div>
        </div>`
      : "";

  const igTextSection =
    readerHtml || igTrToolbar
      ? displayImgs.length
        ? `<details class="pm-text-details" id="igPmTextDetails" ${state.reader.textExpanded ? "open" : ""}>
            <summary class="pm-text-summary">
              <span>📝 IG 配文 & 中文翻译（点击展开）</span>
              <span class="pm-text-summary-right">${trStatus}</span>
            </summary>
            <div class="pm-text-body">${igTrToolbar}${readerHtml}</div>
          </details>`
        : `${igTrToolbar}${readerHtml}`
      : "";

  body.innerHTML = `
    <div class="result-actions pm-top-actions">
      <button class="primary-btn small" id="igPmGrabBtn">${hasAnyVideo && !allVideosSaved ? "🎬 立即保存全部图片与原视频" : dlImgs.length ? "重新检测/补抓原图" : "⚡ 立即保存全部原图到本地"}</button>
      ${displayImgs.length ? `<button class="ghost-btn small btn-copy-qq" id="igPmCopyQqBtn" title="复制全部原图到剪贴板，切到 QQ 按 Ctrl+V 即可一次发出">📋 复制全部图片 (发QQ)</button>` : ""}
      ${dlImgs.length ? `<button class="ghost-btn small" id="igPmShareBtn">📱 存到相册 / 分享</button>` : ""}
      ${displayImgs.length || hasAnyVideo ? `<a class="ghost-btn small" href="${igZipUrl(p.site_id, p.shortcode)}" download>📦 打包 ZIP</a>` : ""}
      ${p.saved_dir ? `<button class="ghost-btn small" id="igPmOpenDir">📂 打开本地文件夹</button>` : ""}
      <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">🔗 Instagram 原帖</a>
    </div>
    ${videoSectionHtml}
    ${imgStripHtml}
    ${igTextSection}
  `;

  $("#igPmTextDetails")?.addEventListener("toggle", (e) => {
    const isOpen = e.currentTarget.open;
    state.reader.textExpanded = isOpen;
    const trCfg = state.config?.translation || {};
    if (
      isOpen &&
      trCfg.enabled !== false &&
      trCfg.auto_translate_on_open !== false &&
      state.reader.langMode !== "ja" &&
      !p.translated &&
      !state.reader.translating &&
      (p.caption || "").trim()
    ) {
      triggerIgTranslation(p.site_id, p.shortcode, false);
    }
  });

  $("#igTrLangSeg")?.querySelectorAll(".tr-seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = btn.dataset.lang;
      state.reader.langMode = next;
      localStorage.setItem("sakamichi_lang_mode", next);
      if (next !== "ja" && !p.translated && !state.reader.translating) {
        renderIgModalContent(p);
        triggerIgTranslation(p.site_id, p.shortcode, false);
      } else {
        renderIgModalContent(p);
      }
    });
  });

  $("#btnIgPmTranslate")?.addEventListener("click", () => triggerIgTranslation(p.site_id, p.shortcode, Boolean(p.translated)));
  $("#btnIgPmCopyZh")?.addEventListener("click", async () => {
    const ok = await copyText(p.caption_zh || p.caption || "");
    toast(ok ? "已复制中文配文" : "复制失败", ok ? "ok" : "err");
  });
  const triggerIgGrabFromModal = async (btn, forceRefresh) => {
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = hasAnyVideo ? "下载原图与视频中..." : "抓取中...";
    try {
      const res = await api("/api/ig/grab", {
        method: "POST",
        body: { site_id: p.site_id, shortcode: p.shortcode, force_refresh: forceRefresh },
      });
      const vidSaved = Math.max(0, (res.total_videos || 0) - (res.videos_failed_count || 0));
      const msg = res.total_videos
        ? `已保存 ${res.total_images} 图 + ${vidSaved}/${res.total_videos} 视频`
        : `已保存 ${res.total_images} 张 IG 原图`;
      toast(msg, res.videos_failed_count ? "err" : "ok");
      await loadIgPosts(true);
      openIgPostModal(p.site_id, p.shortcode);
    } catch (err) {
      toast(`IG 抓取失败：${err.message}`, "err");
      btn.disabled = false;
      btn.textContent = prev;
    }
  };
  $("#igPmGrabBtn")?.addEventListener("click", (e) => {
    triggerIgGrabFromModal(e.currentTarget, dlImgs.length > 0 && (!hasAnyVideo || allVideosSaved));
  });
  body.querySelectorAll(".ig-dl-video-btn").forEach((btn) => {
    btn.addEventListener("click", () => triggerIgGrabFromModal(btn, false));
  });
  $("#igPmCopyQqBtn")?.addEventListener("click", (e) => {
    copyPostImagesForQQ("ig", p.site_id, p.shortcode, p.url, e.currentTarget);
  });
  $("#igPmOpenDir")?.addEventListener("click", () => openFolder(p.saved_dir));
  $("#igPmShareBtn")?.addEventListener("click", () =>
    shareImagesToPhone(
      displayImgs.map((i) => ({ url: i.src, name: i.filename })),
      `${who} Instagram 图片`,
      igZipUrl(p.site_id, p.shortcode)
    )
  );
  body.querySelectorAll(".pm-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      const idx = Number(tile.dataset.idx);
      openLightbox(
        displayImgs.map((im) => ({
          ...im,
          caption: `${who} (@${p.handle}) · ${p.published_at}`,
        })),
        idx
      );
    });
  });
}

async function triggerIgTranslation(siteId, shortcode, force = false) {
  const key = `ig:${siteId}:${shortcode}`;
  if (state.reader.translating) return;
  state.reader.translating = true;
  if (state.reader.post && state.reader.openKey === key) renderIgModalContent(state.reader.post);
  try {
    const res = await api("/api/ig/translate", {
      method: "POST",
      body: { site_id: siteId, shortcode, force },
    });
    const updated = res.post;
    const idx = state.ig.posts.findIndex((x) => x.site_id === siteId && x.shortcode === shortcode);
    if (idx >= 0 && updated) {
      state.ig.posts[idx] = { ...state.ig.posts[idx], ...updated };
      renderIgPosts();
    }
    state.reader.translating = false;
    if (updated && state.reader.openKey === key && !$("#postModal").classList.contains("hidden")) {
      renderIgModalContent(updated);
    }
    if (!res.cached) toast("IG 配文已翻译为中文并缓存", "ok");
  } catch (err) {
    state.reader.translating = false;
    toast(`翻译失败：${err.message}`, "err");
    if (state.reader.post && state.reader.openKey === key && !$("#postModal").classList.contains("hidden")) {
      renderIgModalContent(state.reader.post);
    }
  }
}

async function openIgPostModal(siteId, shortcode) {
  const modal = $("#postModal");
  const body = $("#postModalBody");
  const key = `ig:${siteId}:${shortcode}`;
  state.reader.kind = "ig";
  state.reader.openKey = key;
  state.reader.translating = false;
  state.reader.textExpanded = false;
  $("#postModalTitle").textContent = "加载中...";
  $("#postModalMeta").textContent = "";
  body.innerHTML = `<div class="empty-state">正在读取 Instagram 图片与动态...</div>`;
  modal.classList.remove("hidden");
  try {
    const data = await api(`/api/ig/posts/${encodeURIComponent(siteId)}/${encodeURIComponent(shortcode)}`);
    if (state.reader.openKey !== key) return;
    const p = data.post;
    const hasImgs = (p.image_urls || []).length > 0 || Boolean(p.cover_url || p.cover_b64);
    state.reader.textExpanded = !hasImgs;
    renderIgModalContent(p);
  } catch (err) {
    body.innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
  }
}

/* ============ Members & Aliases ============ */
async function loadMembers() {
  const data = await api("/api/members");
  state.members = data.members || [];
  renderQuickChips();
  renderIgQuickChips();
  if (state.tab === "instagram") renderIgAccountsBar();
  if (state.tab === "members") renderMembers();
}

function renderMembers() {
  const grid = $("#memberGrid");
  let list = state.members;
  if (state.memberFilter.site) list = list.filter((m) => m.site_id === state.memberFilter.site);
  if (state.memberFilter.starred) list = list.filter((m) => m.starred);
  const q = state.memberFilter.q.trim().toLowerCase();
  if (q) {
    list = list.filter(
      (m) =>
        (m.name_zh || "").toLowerCase().includes(q) ||
        (m.name_ja || "").toLowerCase().includes(q) ||
        (m.instagram_handle || "").toLowerCase().includes(q) ||
        (m.aliases || []).some((a) => a.toLowerCase().includes(q))
    );
  }
  if (!list.length) {
    grid.innerHTML = `<div class="empty-state">没有符合条件的成员</div>`;
    return;
  }

  const siteOrder = { sakurazaka46: 0, hinatazaka46: 1, nogizaka46: 2, bokuao: 3 };
  const genOrder = (g) => {
    const m = String(g || "").match(/^(\d+)/);
    return m ? Number(m[1]) : 99;
  };
  const groups = new Map();
  list.forEach((m) => {
    const gen = m.generation || "其他";
    const gKey = `${m.site_id}::${gen}`;
    if (!groups.has(gKey)) {
      groups.set(gKey, { site_id: m.site_id, generation: gen, items: [] });
    }
    groups.get(gKey).items.push(m);
  });
  const sortedGroups = Array.from(groups.values()).sort((a, b) => {
    const sa = siteOrder[a.site_id] ?? 9;
    const sb = siteOrder[b.site_id] ?? 9;
    if (sa !== sb) return sa - sb;
    return genOrder(a.generation) - genOrder(b.generation);
  });

  const sortMode = $("#memberSortSelect")?.value || "generation";
  const renderOneMemberCard = (m) => {
    const av = m.avatar_url ? proxyImg(m.avatar_url, true) : "";
    const monogram = (m.name_zh || m.name_ja || "?").slice(0, 1);
    const profParts = [];
    if (m.birthday) profParts.push(`<span style="white-space:nowrap;">🎂 ${esc(m.birthday)}</span>`);
    if (m.height_cm > 0) profParts.push(`<span style="white-space:nowrap;">📏 ${m.height_cm}cm</span>`);
    if (m.blood_type && m.blood_type !== "不明") profParts.push(`<span style="white-space:nowrap;">🩸 ${esc(m.blood_type)}型</span>`);
    if (m.birthplace) profParts.push(`<span style="white-space:nowrap;">📍 ${esc(m.birthplace)}</span>`);
    const profLine = profParts.length ? `<div class="stat-text" style="font-size:11.5px;margin-top:2px;display:flex;flex-wrap:wrap;gap:2px 6px;">${profParts.join("")}</div>` : "";
    const allAliases = m.aliases || [];
    const shownAliases = allAliases.slice(0, 2);
    const extraAliasCnt = Math.max(0, allAliases.length - shownAliases.length);
    const tags = shownAliases.map((a) => `<span class="alias-tag">${esc(a)}</span>`).join("") + (extraAliasCnt > 0 ? `<span class="alias-tag" title="${esc(allAliases.slice(2).join(", "))}">+${extraAliasCnt}</span>` : "");
    return `<div class="member-card" data-key="${esc(m.member_key)}" data-site="${esc(m.site_id)}" data-id="${esc(m.member_id)}">
        <div class="member-top" data-action="hub" title="点击进入 ${esc(m.name_zh || m.name_ja)} 专属主页">
          ${av ? `<img class="member-avatar" src="${av}" loading="lazy" decoding="async" alt="" />` : `<div class="member-avatar">${esc(monogram)}</div>`}
          <div class="member-info">
            <div class="member-name-row">
              <span class="member-zh">${esc(m.name_zh || m.name_ja)}</span>
              ${siteBadge(m.site_id)}
            </div>
            <div class="member-ja">${esc(m.name_ja)}</div>
            ${profLine}
            <div class="member-upd">${m.latest_update_hint ? `最近更新: ${esc(m.latest_update_hint)}` : ""}</div>
          </div>
          <button class="star-btn ${m.starred ? "starred" : ""}" data-action="star" title="关注/取消关注">
            ${m.starred ? "★" : "☆"}
          </button>
        </div>
        <div class="alias-tags" data-action="hub" style="cursor:pointer;">${tags}</div>
        <div class="member-actions">
          <button class="primary-btn small" data-action="hub" style="flex:1;">👤 主页</button>
          <button class="ghost-btn small" data-action="grab" title="一键抓取最新博客原图">📥 抓图</button>
          <button class="ghost-btn small" data-action="ig" title="${m.instagram_handle ? "抓取该成员最新 Instagram 原图 (@" + esc(m.instagram_handle) + ")" : "探测并抓取该成员 Instagram"}">📷</button>
          <button class="ghost-btn small" data-action="tiktok" title="查看该成员的 TikTok 视频">🎬</button>
          <button class="ghost-btn small" data-action="alias" title="编辑简称与 IG 账号">✏️</button>
        </div>
      </div>`;
  };

  if (sortMode === "generation") {
    grid.innerHTML = sortedGroups
      .map(
        (grp) => `
        <div style="grid-column:1 / -1;display:flex;align-items:center;justify-content:space-between;padding:8px 14px;margin-top:6px;border-radius:10px;background:var(--bg-soft);border-left:4px solid var(--accent);">
          <strong style="font-size:14px;">${esc(siteLabel(grp.site_id))} · ${esc(grp.generation)}</strong>
          <span class="stat-text">${grp.items.length} 人</span>
        </div>
        ${grp.items.map(renderOneMemberCard).join("")}`
      )
      .join("");
  } else {
    const todayMd = new Date().toISOString().slice(5, 10);
    const bdayDays = (b) => {
      if (!b || b.length < 10) return 9999;
      const md = b.slice(5, 10);
      const [m1, d1] = todayMd.split("-").map(Number);
      const [m2, d2] = md.split("-").map(Number);
      const diff = (m2 - m1) * 31 + (d2 - d1);
      return diff >= 0 ? diff : diff + 372;
    };
    const sorted = [...list].sort((a, b) => {
      if (sortMode === "height_desc") return (b.height_cm || 0) - (a.height_cm || 0);
      if (sortMode === "height_asc") return (a.height_cm || 999) - (b.height_cm || 999);
      if (sortMode === "age_asc") return (b.birthday || "").localeCompare(a.birthday || "");
      if (sortMode === "age_desc") return (a.birthday || "9999").localeCompare(b.birthday || "9999");
      if (sortMode === "birthday_soon") return bdayDays(a.birthday) - bdayDays(b.birthday);
      if (sortMode === "blood") return (a.blood_type || "ZZ").localeCompare(b.blood_type || "ZZ");
      return 0;
    });
    grid.innerHTML = sorted.map(renderOneMemberCard).join("");
  }

  grid.querySelectorAll(".member-card").forEach((card) => {
    const key = card.dataset.key;
    const siteId = card.dataset.site;
    const memberId = card.dataset.id;
    const mem = state.members.find((x) => x.member_key === key);

    card.querySelectorAll(".member-ig-link").forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
    card.querySelectorAll('[data-action="hub"]').forEach((el) => {
      el.addEventListener("click", () => openMemberHub(siteId, memberId));
    });

    card.querySelector('[data-action="star"]').addEventListener("click", async (e) => {
      e.stopPropagation();
      const next = !mem.starred;
      try {
        const res = await api("/api/members/star", { method: "POST", body: { member_key: key, starred: next } });
        mem.starred = next;
        if (state.config) state.config.starred_members = res.starred_members || [];
        renderMembers();
        renderQuickChips();
        toast(next ? `已关注 ★ ${mem.name_zh}` : `已取消关注 ${mem.name_zh}`);
      } catch (err) {
        toast(`操作失败：${err.message}`, "err");
      }
    });

    card.querySelector('[data-action="grab"]').addEventListener("click", () => {
      switchTab("feed");
      $("#quickSearchInput").value = mem.name_zh || mem.name_ja;
      grabMember({ site_id: siteId, member_id: memberId });
    });

    card.querySelector('[data-action="ig"]').addEventListener("click", () => {
      switchTab("instagram");
      $("#igSearchInput").value = mem.name_zh || mem.name_ja;
      grabIgMember({ site_id: siteId, member_id: memberId });
    });

    card.querySelector('[data-action="tiktok"]').addEventListener("click", () => {
      state.tiktok.site = "";
      state.tiktok.downloaded = false;
      state.tiktok.memberKey = key;
      state.tiktok.memberLabel = mem.name_zh || mem.name_ja;
      state.tiktok.q = "";
      $("#tkQueryInput").value = "";
      $("#tkSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.toggle("active", b.dataset.site === ""));
      $("#btnTkDownloaded")?.classList.remove("active");
      switchTab("tiktok");
    });

    card.querySelector('[data-action="alias"]').addEventListener("click", () => {
      openAliasModalForMember(mem);
    });
  });
}

function openAliasModalForMember(mem) {
  if (!mem) return;
  const key = mem.member_key || `${mem.site_id}:${mem.member_id}`;
  state.aliasEditingKey = key;
  $("#aliasModalTitle").textContent = `编辑成员设置：${mem.name_zh || mem.name_ja} (${mem.name_ja})`;
  $("#aliasBuiltinHint").textContent = `当前全部可用搜索词：${(mem.aliases || []).join(" / ")}`;
  const custom = (state.config?.custom_aliases || {})[key] || [];
  $("#aliasInput").value = custom.join(", ");
  const igInp = $("#igHandleInput");
  if (igInp) igInp.value = (state.config?.custom_ig_handles || {})[key] || mem.instagram_handle || "";
  $("#aliasModal").classList.remove("hidden");
}

/* ============ Dedicated Member Hub Page ============ */
function handleMemberHashRoute() {
  const m = /^#member\/([^/]+)\/([^/]+)$/.exec(location.hash || "");
  if (m) {
    openMemberHub(decodeURIComponent(m[1]), decodeURIComponent(m[2]), { fromHash: true });
  } else if (state.tab === "member-detail") {
    switchTab(state.memberHub.prevTab || "members", { keepHash: true });
  }
}

async function openMemberHub(siteId, memberId, opts = {}) {
  if (!siteId || !memberId) return;
  if (state.tab !== "member-detail") {
    state.memberHub.prevTab = state.tab || "members";
    state.memberHub.prevScrollY = window.scrollY || 0;
  }
  state.memberHub.siteId = siteId;
  state.memberHub.memberId = memberId;
  state.memberHub.subTab = opts.subTab || "overview";

  if (!opts.fromHash) {
    const nextHash = `#member/${encodeURIComponent(siteId)}/${encodeURIComponent(memberId)}`;
    if (location.hash !== nextHash) {
      try {
        history.pushState(null, "", nextHash);
      } catch {
        location.hash = nextHash;
      }
    }
  }

  switchTab("member-detail", { keepHash: true });
  const backBtn = $("#btnMemberHubBack");
  if (backBtn) {
    const prevName =
      state.memberHub.prevTab === "feed"
        ? "返回最新博客"
        : state.memberHub.prevTab === "instagram"
        ? "返回 Instagram"
        : state.memberHub.prevTab === "gallery"
        ? "返回图片画廊"
        : "返回成员列表";
    backBtn.textContent = `← ${prevName}`;
  }
  window.scrollTo({ top: 0, behavior: "instant" });
  await loadMemberHub({ silent: false });

  // Auto-sync on first visit (or if > 5 minutes since last sync for this member), debounced against rapid clicks
  const mkey = `${siteId}:${memberId}`;
  const lastTs = state.memberHub.syncedAt[mkey] || 0;
  clearTimeout(state.memberHub.syncTimer);
  if (Date.now() - lastTs > 5 * 60 * 1000) {
    state.memberHub.syncTimer = setTimeout(() => {
      if (state.tab === "member-detail" && state.memberHub.siteId === siteId && state.memberHub.memberId === memberId) {
        autoSyncMemberHub(siteId, memberId, false);
      }
    }, 350);
  }
}

async function autoSyncMemberHub(siteId, memberId, forceRefresh = false) {
  const mkey = `${siteId}:${memberId}`;
  state.memberHub.syncing = true;
  state.memberHub.syncNote = "🔄 正在自动拉取最新博客与 IG...";
  updateMemberHubSyncBadge();
  try {
    const res = await api(`/api/members/${encodeURIComponent(siteId)}/${encodeURIComponent(memberId)}/auto-sync`, {
      method: "POST",
      body: { force_refresh: forceRefresh },
    });
    state.memberHub.syncedAt[mkey] = Date.now();
    if (state.memberHub.siteId !== siteId || state.memberHub.memberId !== memberId) return;
    state.memberHub.syncing = false;
    const bNew = res.blog?.new_count || 0;
    const iNew = res.ig?.new_count || 0;
    const sNew = res.ig?.stories_new || 0;
    const bTot = res.hub?.counts?.posts || 0;
    const iTot = res.hub?.counts?.ig_posts || 0;
    if (bNew || iNew || sNew) {
      const sPart = sNew ? ` · 新快拍 ${sNew}` : "";
      state.memberHub.syncNote = `✨ 已自动更新（新博客 ${bNew} · 新 IG ${iNew}${sPart}）`;
    } else {
      state.memberHub.syncNote = `✅ 已同步最新（博客 ${bTot} · IG ${iTot}）`;
    }
    if (res.hub) {
      state.memberHub.data = res.hub;
      renderMemberHubHero(res.hub);
      renderMemberHubSubTabs(res.hub.counts);
      renderMemberHubBody(res.hub);
    }
    // Keep member list's discovered IG handle fresh in memory
    if (res.ig?.handle) {
      const inList = state.members.find((x) => x.member_key === mkey);
      if (inList && !inList.instagram_handle) inList.instagram_handle = res.ig.handle;
    }
  } catch (err) {
    if (state.memberHub.siteId === siteId && state.memberHub.memberId === memberId) {
      state.memberHub.syncing = false;
      state.memberHub.syncNote = `⚠️ 自动更新部分受限`;
      updateMemberHubSyncBadge();
    }
  }
}

function updateMemberHubSyncBadge() {
  const el = $("#mhSyncStatus");
  if (!el) return;
  if (!state.memberHub.syncNote) {
    el.classList.add("hidden");
    return;
  }
  el.textContent = state.memberHub.syncNote;
  el.classList.toggle("syncing", Boolean(state.memberHub.syncing));
  el.classList.remove("hidden");
}

async function loadMemberHub({ silent = false } = {}) {
  const { siteId, memberId } = state.memberHub;
  if (!siteId || !memberId) return;
  const hero = $("#memberHubHero");
  const content = $("#memberHubContent");
  if (!silent && hero && content) {
    hero.innerHTML = `<div class="empty-state" style="padding:20px;">正在加载成员专属主页...</div>`;
    content.innerHTML = "";
  }
  state.memberHub.loading = true;
  try {
    const data = await api(`/api/members/${encodeURIComponent(siteId)}/${encodeURIComponent(memberId)}/hub`);
    if (state.memberHub.siteId !== siteId || state.memberHub.memberId !== memberId) return;
    state.memberHub.data = data;
    renderMemberHubHero(data);
    renderMemberHubSubTabs(data.counts);
    renderMemberHubBody(data);
  } catch (err) {
    if (hero) hero.innerHTML = `<div class="empty-state">加载成员主页失败：${esc(err.message)}</div>`;
  } finally {
    state.memberHub.loading = false;
  }
}

function renderMemberHubSubTabs(counts = {}) {
  if ($("#mhCntBlogs")) $("#mhCntBlogs").textContent = String(counts.posts || 0);
  if ($("#mhCntIg")) $("#mhCntIg").textContent = String(counts.ig_posts || 0);
  if ($("#mhCntPhotos")) $("#mhCntPhotos").textContent = String(counts.total_images || 0);
  if ($("#mhCntTiktok")) $("#mhCntTiktok").textContent = String(counts.tiktok_videos || 0);
  if ($("#mhCntYoutube")) $("#mhCntYoutube").textContent = String(counts.youtube_videos || 0);
  $("#memberHubTabs")?.querySelectorAll("[data-sub]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.sub === state.memberHub.subTab);
  });
}

function renderMemberHubHero(data) {
  const hero = $("#memberHubHero");
  if (!hero) return;
  const m = data.member;
  const c = data.counts || {};
  const av = m.avatar_url ? proxyImg(m.avatar_url) : "";
  const allAliases = m.aliases || [];
  const aliasesHtml = allAliases
    .slice(0, 7)
    .map((a) => `<span class="alias-tag">${esc(a)}</span>`)
    .join("");
  const extraAliasHint = allAliases.length > 7 ? `<span class="alias-tag">+${allAliases.length - 7}</span>` : "";
  const siteAccentCls =
    m.site_id === "sakurazaka46"
      ? "mh-accent-sakura"
      : m.site_id === "nogizaka46"
      ? "mh-accent-nogi"
      : m.site_id === "bokuao"
      ? "mh-accent-bokuao"
      : "mh-accent-hinata";
  hero.className = `card member-hub-hero ${siteAccentCls}`;

  hero.innerHTML = `
    <div class="mh-profile-row">
      ${av ? `<img class="mh-avatar-lg" id="mhAvatarImg" src="${av}" alt="${esc(m.name_zh || m.name_ja)}" title="点击查看大图" />` : `<div class="mh-avatar-lg"></div>`}
      <div class="mh-info">
        <div class="mh-title-row">
          <h1>${esc(m.name_zh || m.name_ja)}</h1>
          ${siteBadge(m.site_id)}
          ${m.instagram_handle ? `<span class="badge badge-ig">@${esc(m.instagram_handle)}</span>` : ""}
          <span id="mhSyncStatus" class="mh-sync-pill${state.memberHub.syncing ? " syncing" : ""}${state.memberHub.syncNote ? "" : " hidden"}">${esc(state.memberHub.syncNote || "")}</span>
          <button type="button" class="mh-star-pill ${m.starred ? "starred" : ""}" id="mhStarBtn" title="关注/取消关注">
            ${m.starred ? "★ 已关注" : "☆ 关注"}
          </button>
        </div>
        <div class="mh-sub-ja">${esc(m.name_ja)}${m.latest_update_hint ? ` · 博客最近更新：${esc(m.latest_update_hint)}` : ""}</div>
        <div class="mh-links-row">
          ${m.blog_url ? `<a class="mh-ext-link" href="${safeHref(m.blog_url)}" target="_blank" rel="noopener">📝 官网博客 ↗</a>` : ""}
          ${m.official_profile_url ? `<a class="mh-ext-link" href="${safeHref(m.official_profile_url)}" target="_blank" rel="noopener">🌐 官网个人页 ↗</a>` : ""}
          ${m.ig_profile_url ? `<a class="mh-ext-link" href="${safeHref(m.ig_profile_url)}" target="_blank" rel="noopener">📷 Instagram 主页 ↗</a>` : ""}
        </div>
        ${aliasesHtml ? `<div class="alias-tags" style="margin-top:8px;">${aliasesHtml}${extraAliasHint}</div>` : ""}
      </div>
    </div>

    <div class="mh-actions-row">
      <button type="button" class="primary-btn small" id="mhGrabBlogBtn">⚡ 抓最新博客原图</button>
      <button type="button" class="primary-btn small" id="mhGrabIgBtn" style="background:linear-gradient(135deg,#f09433,#dc2743,#bc1888);">📷 抓最新 IG 原图</button>
      <button type="button" class="ghost-btn small ig-story-grab-btn" id="mhGrabStoriesBtn">⚡ 抓 24h 快拍</button>
      <button type="button" class="ghost-btn small" id="mhEditBtn">✏️ 编辑简称 / IG</button>
      ${m.blog_member_dir ? `<button type="button" class="ghost-btn small" id="mhOpenBlogDir">📂 博客文件夹</button>` : ""}
      ${m.ig_member_dir ? `<button type="button" class="ghost-btn small" id="mhOpenIgDir">📂 IG 文件夹</button>` : ""}
    </div>

    <div class="mh-stats-row">
      <div class="mh-kpi ${!(c.total_images || 0) ? "zero" : ""}" data-jump="photos"><span class="mh-kpi-val">${c.total_images || 0}</span><span class="mh-kpi-lbl">🖼️ 本地原图</span></div>
      <div class="mh-kpi ${!(c.posts || 0) ? "zero" : ""}" data-jump="blogs"><span class="mh-kpi-val">${c.posts || 0}</span><span class="mh-kpi-lbl">📝 博客文章</span></div>
      <div class="mh-kpi ${!(c.ig_posts || 0) ? "zero" : ""}" data-jump="ig"><span class="mh-kpi-val">${c.ig_posts || 0}</span><span class="mh-kpi-lbl">📷 Instagram</span></div>
      <div class="mh-kpi ${!(c.tiktok_videos || 0) ? "zero" : ""}" data-jump="tiktok"><span class="mh-kpi-val">${c.tiktok_videos || 0}</span><span class="mh-kpi-lbl">🎬 TikTok</span></div>
      <div class="mh-kpi ${!(c.youtube_videos || 0) ? "zero" : ""}" data-jump="youtube"><span class="mh-kpi-val">${c.youtube_videos || 0}</span><span class="mh-kpi-lbl">📺 YouTube</span></div>
    </div>
  `;

  $("#mhAvatarImg")?.addEventListener("click", () => {
    openLightbox([{ src: av, downloadUrl: av, origUrl: m.avatar_url, filename: `${m.name_zh || m.member_id}_avatar.jpg`, caption: `${m.name_zh || m.name_ja} (${m.name_ja}) 官方公式照` }], 0);
  });

  $("#mhStarBtn")?.addEventListener("click", async () => {
    const next = !m.starred;
    try {
      const res = await api("/api/members/star", { method: "POST", body: { member_key: m.member_key, starred: next } });
      m.starred = next;
      const inList = state.members.find((x) => x.member_key === m.member_key);
      if (inList) inList.starred = next;
      if (state.config) state.config.starred_members = res.starred_members || [];
      renderMemberHubHero(data);
      renderQuickChips();
      toast(next ? `已关注 ★ ${m.name_zh}` : `已取消关注 ${m.name_zh}`);
    } catch (err) {
      toast(`操作失败：${err.message}`, "err");
    }
  });

  $("#mhEditBtn")?.addEventListener("click", () => openAliasModalForMember(m));
  $("#mhOpenBlogDir")?.addEventListener("click", () => openFolder(m.blog_member_dir));
  $("#mhOpenIgDir")?.addEventListener("click", () => openFolder(m.ig_member_dir));

  $("#mhGrabBlogBtn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "抓取博客中...";
    try {
      const res = await api("/api/grab-member", {
        method: "POST",
        body: { site_id: m.site_id, member_id: m.member_id, count: 1 },
      });
      if (!res.ok) {
        toast(res.message || "抓取失败", "err");
      } else {
        const firstDir = res.results?.[0]?.saved_dir;
        toast(
          `已抓取 ${m.name_zh} 最新博客（共 ${res.total_images} 张原图）`,
          "ok",
          firstDir ? [{ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(firstDir) }] : []
        );
        await loadMemberHub({ silent: true });
      }
    } catch (err) {
      toast(`抓取博客失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "⚡ 抓最新博客原图";
    }
  });

  $("#mhSyncBlogBtn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "同步博客中...";
    try {
      const res = await api(`/api/members/${encodeURIComponent(m.site_id)}/${encodeURIComponent(m.member_id)}/sync-blog`, {
        method: "POST",
        body: { pages: 2 },
      });
      toast(`已从官网同步 ${m.name_zh} 博客 ${res.fetched} 篇（新增 ${res.new_count} 篇）`, "ok");
      await loadMemberHub({ silent: true });
    } catch (err) {
      toast(`同步博客失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🔄 同步官网博客列表";
    }
  });

  $("#mhGrabIgBtn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "抓取 IG 中...";
    try {
      const res = await api("/api/ig/grab-member", {
        method: "POST",
        body: { site_id: m.site_id, member_id: m.member_id, count: 1 },
      });
      if (!res.ok) {
        toast(res.message || "抓取 IG 失败", "err");
      } else {
        const firstDir = res.results?.[0]?.saved_dir;
        toast(
          `已抓取 ${m.name_zh} 最新 IG（共 ${res.total_images} 张原图）`,
          "ok",
          firstDir ? [{ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(firstDir) }] : []
        );
        await loadMembers().catch(() => {});
        await loadMemberHub({ silent: true });
      }
    } catch (err) {
      toast(`抓取 IG 失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "📷 抓最新 IG 原图";
    }
  });

  $("#mhGrabStoriesBtn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "抓快拍中...";
    try {
      const res = await api("/api/ig/stories/grab-member", {
        method: "POST",
        body: { site_id: m.site_id, member_id: m.member_id, force_refresh: true },
      });
      if (!res.ok) {
        toast(res.message || "抓取快拍失败", "err");
      } else if (res.empty) {
        toast(res.message || `${m.name_zh || m.name_ja} 当前 24h 内暂无公开快拍`);
      } else {
        const firstDir = res.results?.[0]?.saved_dir;
        toast(
          `已永久存档 ${m.name_zh || m.name_ja} 的 ${res.total_stories} 条 24h 快拍！`,
          "ok",
          firstDir ? [{ label: "📂 打开快拍目录", primary: true, onClick: () => openFolder(firstDir) }] : []
        );
        await loadMemberHub({ silent: true });
      }
    } catch (err) {
      toast(`抓取快拍失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "⚡ 抓 24h 快拍";
    }
  });

  hero.querySelectorAll("[data-jump]").forEach((box) => {
    box.addEventListener("click", () => {
      state.memberHub.subTab = box.dataset.jump;
      renderMemberHubSubTabs(data.counts);
      renderMemberHubBody(data);
    });
  });
}

function buildBlogCardHtml(p) {
  const dlImgs = (p.images || []).filter((i) => i.downloaded && i.exists);
  const actualDl = dlImgs.length;
  const coverSrc = actualDl ? localImgUrl(p.site_id, p.post_id, dlImgs[0].idx) : p.cover_url ? proxyImg(p.cover_url) : "";
  const dlBadge =
    actualDl > 0
      ? `<span class="badge badge-ok">已存 ${actualDl} 图</span>`
      : p.image_count > 0
      ? `<span class="badge" style="background:rgba(0,0,0,0.55);color:#fff;">${p.image_count} 图</span>`
      : "";
  const trBadge = p.translated ? `<span class="badge badge-tr">译</span>` : "";
  const displayTitle = p.title_zh || p.title || "(无标题)";
  const subOrigTitle = p.title_zh && p.title && p.title_zh !== p.title ? `<div class="blog-title-sub">${esc(p.title)}</div>` : "";
  const displayExcerpt = p.body_zh ? p.body_zh.slice(0, 95) : p.excerpt || p.body_text?.slice(0, 90) || "";

  return `<article class="blog-card mh-blog-card" data-site="${esc(p.site_id)}" data-id="${esc(p.post_id)}">
    <div class="blog-cover" data-action="detail">
      ${coverSrc ? `<img src="${coverSrc}" loading="lazy" alt="" />` : `<div class="blog-cover-empty">暂无封面图</div>`}
      <div class="blog-cover-badges">
        <div style="display:flex;gap:4px;align-items:center;">${siteBadge(p.site_id)}${trBadge}</div>
        ${dlBadge}
      </div>
    </div>
    <div class="blog-body">
      <div class="blog-meta-row">
        <span class="blog-member">${esc(p.member_name_zh || p.member_name_ja)}</span>
        <span class="blog-date">${esc(p.published_at)}</span>
      </div>
      <h3 class="blog-title" data-action="detail">${esc(displayTitle)}</h3>
      ${subOrigTitle}
      <p class="blog-excerpt">${esc(displayExcerpt)}</p>
      <div class="blog-actions">
        <button class="primary-btn small" data-action="grab">${actualDl > 0 ? "查看/补抓" : "一键抓图"}</button>
        ${actualDl > 0 || p.image_count > 0 || !p.detail_fetched ? `<button class="ghost-btn small btn-copy-qq" data-action="copy-qq" title="一键复制全部原图到剪贴板，去 QQ 按 Ctrl+V 一次发送" style="flex:0 0 auto;padding:7px 9px;">📋</button>` : ""}
        ${actualDl > 0 && p.saved_dir ? `<button class="ghost-btn small" data-action="folder" title="打开本地保存文件夹" style="flex:0 0 auto;padding:7px 9px;">📂</button>` : ""}
        ${actualDl > 0 ? `<a class="ghost-btn small" href="${zipUrl(p.site_id, p.post_id)}" download>ZIP</a>` : ""}
        <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">原文</a>
      </div>
    </div>
  </article>`;
}

function buildIgCardHtml(p) {
  const isStory = p.post_type === "story" || Boolean(p.is_story);
  const dlImgs = (p.images || []).filter((i) => i.downloaded && i.exists);
  const actualDl = dlImgs.length;
  const vidCount = Number(p.video_count || 0) || (p.post_type === "video" || p.video_url || p.video_b64 ? 1 : 0);
  const hasLocalVid = Boolean(p.video_downloaded && p.video_exists) || (p.images || []).some((i) => i.video_downloaded && i.video_exists);
  const isVideoOnly = (p.post_type === "video" || isStory) && vidCount > 0 && (p.image_count || 0) <= 1;
  const coverSrc = actualDl
    ? igLocalImgUrl(p.site_id, p.shortcode, dlImgs[0].idx)
    : p.image_count > 0 || p.cover_url || p.cover_b64
    ? igPreviewUrl(p.site_id, p.shortcode, 1)
    : "";
  const typeTag =
    vidCount > 0 && (p.image_count || 0) > 1
      ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">📷 ${p.image_count} · 🎬 ${vidCount}</span>`
      : vidCount > 0
      ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">🎬 视频</span>`
      : p.image_count > 1
      ? `<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">📷 ${p.image_count} 图</span>`
      : "";
  const dlBadge = hasLocalVid
    ? `<span class="badge badge-ok">${isVideoOnly ? "🎬 已存视频" : `已存 ${actualDl}图+视频`}</span>`
    : actualDl > 0
    ? `<span class="badge badge-ok">${vidCount > 0 ? `已存封面 · 🎬` : `已存 ${actualDl} 图`}</span>`
    : typeTag;
  const storyBadge = isStory ? `<span class="badge badge-story">⚡ 快拍</span>` : "";
  const trBadge = p.translated ? `<span class="badge badge-tr">译</span>` : "";
  const displayCap = (p.caption_zh || p.caption || "").replace(/[\ufe0e\ufe0f\u200b-\u200f\u2060\ufeff\u2800]+/g, "").trim();
  const firstLine =
    displayCap.split("\n").find((ln) => ln.trim()) ||
    (isStory ? `⚡ 24h 快拍 · ${vidCount > 0 ? "原视频" : "原图"}` : `@${p.handle}`);
  const excerpt = displayCap.replace(/\n+/g, " ").slice(0, 95);

  return `<article class="blog-card mh-ig-card" data-site="${esc(p.site_id)}" data-sc="${esc(p.shortcode)}">
    <div class="blog-cover" data-action="detail">
      ${coverSrc ? `<img src="${coverSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.opacity=0.2" />` : `<div class="blog-cover-empty">暂无封面</div>`}
      <div class="blog-cover-badges">
        <div style="display:flex;gap:4px;align-items:center;">${siteBadge(p.site_id)}${storyBadge}${trBadge}</div>
        ${dlBadge}
      </div>
      ${vidCount > 0 ? `<div class="tk-play-pill">▶</div>` : ""}
    </div>
    <div class="blog-body">
      <div class="blog-meta-row">
        <span class="blog-member">@${esc(p.handle)}</span>
        <span class="blog-date">${esc(p.published_at)}</span>
      </div>
      <h3 class="blog-title" data-action="detail">${esc(firstLine.slice(0, 48))}</h3>
      <p class="blog-excerpt">${esc(excerpt)}</p>
      <div class="blog-actions">
        <button class="primary-btn small" data-action="grab">${hasLocalVid ? "▶️ 看视频" : isVideoOnly ? "🎬 抓视频" : actualDl > 0 ? "查看/补抓" : "一键抓图"}</button>
        ${actualDl > 0 || p.image_count > 0 || p.cover_url || p.cover_b64 ? `<button class="ghost-btn small btn-copy-qq" data-action="copy-qq" title="一键复制全部原图到剪贴板，去 QQ 按 Ctrl+V 一次发送" style="flex:0 0 auto;padding:7px 9px;">📋</button>` : ""}
        ${(actualDl > 0 || hasLocalVid) && p.saved_dir ? `<button class="ghost-btn small" data-action="folder" title="打开本地保存文件夹" style="flex:0 0 auto;padding:7px 9px;">📂</button>` : ""}
        ${actualDl > 0 || hasLocalVid ? `<a class="ghost-btn small" href="${igZipUrl(p.site_id, p.shortcode)}" download>ZIP</a>` : ""}
        <a class="ghost-btn small" href="${safeHref(p.url)}" target="_blank" rel="noopener">原帖</a>
      </div>
    </div>
  </article>`;
}

function bindMemberHubCards(rootEl, data) {
  rootEl.querySelectorAll(".mh-blog-card").forEach((card) => {
    const sid = card.dataset.site;
    const pid = card.dataset.id;
    const post = (data.posts || []).find((x) => x.site_id === sid && x.post_id === pid);
    card.querySelectorAll('[data-action="detail"]').forEach((el) => el.addEventListener("click", () => openPostModal(sid, pid)));
    card.querySelector('[data-action="folder"]')?.addEventListener("click", () => {
      if (post?.saved_dir) openFolder(post.saved_dir);
    });
    card.querySelector('[data-action="copy-qq"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      copyPostImagesForQQ("blog", sid, pid, post?.url || "", e.currentTarget);
    });
    const gb = card.querySelector('[data-action="grab"]');
    gb?.addEventListener("click", async () => {
      const actualDl = (post?.images || []).filter((i) => i.downloaded && i.exists).length;
      if (actualDl > 0) {
        openPostModal(sid, pid);
        return;
      }
      gb.disabled = true;
      gb.textContent = "抓图中...";
      try {
        const res = await api("/api/posts/grab", { method: "POST", body: { site_id: sid, post_id: pid, url: post?.url || "" } });
        toast(`抓取成功：共 ${res.total_images} 张图片`, "ok");
        await loadMemberHub({ silent: true });
        openPostModal(sid, pid);
      } catch (err) {
        toast(`抓图失败：${err.message}`, "err");
        gb.disabled = false;
        gb.textContent = "一键抓图";
      }
    });
  });

  rootEl.querySelectorAll(".mh-ig-card, .mh-story-tile").forEach((card) => {
    const sid = card.dataset.site;
    const sc = card.dataset.sc;
    const allIg = [...(data.ig_posts || []), ...(data.ig_stories || [])];
    const post = allIg.find((x) => x.site_id === sid && x.shortcode === sc);
    if (card.classList.contains("mh-story-tile")) {
      card.addEventListener("click", () => openIgPostModal(sid, sc));
      return;
    }
    card.querySelectorAll('[data-action="detail"]').forEach((el) => el.addEventListener("click", () => openIgPostModal(sid, sc)));
    card.querySelector('[data-action="folder"]')?.addEventListener("click", () => {
      if (post?.saved_dir) openFolder(post.saved_dir);
    });
    card.querySelector('[data-action="copy-qq"]')?.addEventListener("click", (e) => {
      e.stopPropagation();
      copyPostImagesForQQ("ig", sid, sc, post?.url || "", e.currentTarget);
    });
    const gb = card.querySelector('[data-action="grab"]');
    gb?.addEventListener("click", async () => {
      const actualDl = (post?.images || []).filter((i) => i.downloaded && i.exists).length;
      const vidCnt = Number(post?.video_count || 0) || (post?.post_type === "video" ? 1 : 0);
      const hasVid = Boolean(post?.video_downloaded && post?.video_exists) || (post?.images || []).some((i) => i.video_downloaded && i.video_exists);
      if ((vidCnt > 0 && hasVid) || (vidCnt === 0 && actualDl > 0)) {
        openIgPostModal(sid, sc);
        return;
      }
      const prevLabel = gb.textContent;
      gb.disabled = true;
      gb.textContent = vidCnt > 0 ? "下载视频中..." : "抓图中...";
      try {
        const res = await api("/api/ig/grab", { method: "POST", body: { site_id: sid, shortcode: sc } });
        const vidMsg = res.total_videos > 0 ? ` + ${res.total_videos - (res.videos_failed_count || 0)} 视频` : "";
        toast(`IG 抓取成功：共 ${res.total_images} 图${vidMsg}`, "ok");
        await loadMemberHub({ silent: true });
        openIgPostModal(sid, sc);
      } catch (err) {
        toast(`IG 抓取失败：${err.message}`, "err");
        gb.disabled = false;
        gb.textContent = prevLabel;
      }
    });
  });

  rootEl.querySelectorAll(".mh-photo-tile").forEach((el) => {
    el.addEventListener("click", () => {
      const idx = Number(el.dataset.idx);
      const imgs = data.images || [];
      openLightbox(
        imgs.map((im) => {
          const isIg = im.source === "ig";
          return {
            kind: isIg ? "ig" : "blog",
            src: isIg ? igLocalImgUrl(im.site_id, im.shortcode, im.idx) : localImgUrl(im.site_id, im.post_id, im.idx),
            downloadUrl: isIg ? igLocalImgUrl(im.site_id, im.shortcode, im.idx, true) : localImgUrl(im.site_id, im.post_id, im.idx, true),
            origUrl: im.post_url || im.url,
            localPath: im.local_path || im.saved_dir || "",
            siteId: im.site_id,
            postId: isIg ? im.shortcode : im.post_id,
            filename: im.filename || `${isIg ? im.shortcode : im.post_id}_${im.idx}.jpg`,
            caption: `${data.member.name_zh || data.member.name_ja} · ${isIg ? "Instagram" : im.title || "博客"} (${im.published_at || ""})`,
          };
        }),
        idx
      );
    });
  });

  rootEl.querySelectorAll(".mh-tk-card").forEach((card) => {
    const vid = (data.tiktok_videos || [])[Number(card.dataset.idx)];
    if (!vid) return;
    card.querySelectorAll('[data-action="play"]').forEach((el) => el.addEventListener("click", () => openVideoPlayer(vid)));
    card.querySelector('[data-action="folder"]')?.addEventListener("click", () => {
      const target = vid.hd_local_path || vid.saved_dir;
      if (target) openFolder(target);
    });
    card.querySelectorAll('[data-action="download"]').forEach((el) => {
      el.addEventListener("click", async () => {
        const b = card.querySelector('.tk-actions [data-action="download"]');
        if (b) {
          b.disabled = true;
          b.textContent = "解析 HD 中...";
        }
        toast("已加入后台队列：正下载 HD 原视频...");
        try {
          await api("/api/tiktok/download", { method: "POST", body: { site_id: vid.site_id, video_id: vid.video_id, async: true } });
        } catch (err) {
          toast(`HD 下载失败：${err.message}`, "err");
          if (b) {
            b.disabled = false;
            b.textContent = "⚡ 下载 HD";
          }
        }
      });
    });
  });

  rootEl.querySelectorAll(".mh-yt-card").forEach((card) => {
    const vid = (data.youtube_videos || [])[Number(card.dataset.idx)];
    if (!vid) return;
    card.querySelectorAll('[data-action="open"]').forEach((el) => el.addEventListener("click", () => openYoutubeModal(vid)));
  });

  rootEl.querySelectorAll("[data-switch-sub]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.memberHub.subTab = btn.dataset.switchSub;
      renderMemberHubSubTabs(data.counts);
      renderMemberHubBody(data);
    });
  });
}

function renderMemberHubBody(data) {
  const rootEl = $("#memberHubContent");
  if (!rootEl) return;
  const sub = state.memberHub.subTab || "overview";
  const posts = data.posts || [];
  const igPosts = data.ig_posts || [];
  const igStories = data.ig_stories || [];
  const imgs = data.images || [];
  const tks = data.tiktok_videos || [];
  const yts = data.youtube_videos || [];

  const renderPhotoTiles = (list) =>
    `<div class="gallery-grid">${list
      .map((im, idx) => {
        const isIg = im.source === "ig";
        const isSt = isIg && im.post_type === "story";
        const src = isIg ? igLocalImgUrl(im.site_id, im.shortcode, im.idx) : localImgUrl(im.site_id, im.post_id, im.idx);
        return `<div class="gal-card mh-photo-tile" data-idx="${idx}">
          <img src="${src}" loading="lazy" decoding="async" alt="" />
          <div class="gal-overlay">
            <span>${isSt ? "⚡ 快拍" : isIg ? "📷 IG" : "📝 博客"}</span>
            <span>${esc(fmtShortTime(im.published_at))}</span>
          </div>
        </div>`;
      })
      .join("")}</div>`;

  const renderStoryTiles = (list) =>
    `<div class="mh-stories-row">${list
      .map((s) => {
        const dlImgs = (s.images || []).filter((i) => i.downloaded && i.exists);
        const cov = dlImgs.length
          ? igLocalImgUrl(s.site_id, s.shortcode, dlImgs[0].idx)
          : s.cover_url
          ? igPreviewUrl(s.site_id, s.shortcode, 1)
          : "";
        const isVid = Number(s.video_count || 0) > 0;
        const hasVid = Boolean(s.video_downloaded && s.video_exists) || (s.images || []).some((i) => i.video_downloaded && i.video_exists);
        return `<div class="mh-story-tile" data-site="${esc(s.site_id)}" data-sc="${esc(s.shortcode)}">
          ${cov ? `<img src="${cov}" loading="lazy" decoding="async" alt="" />` : `<div class="blog-cover-empty">快拍</div>`}
          <div class="blog-cover-badges">
            <span class="badge badge-story">⚡ 快拍</span>
            ${hasVid || dlImgs.length ? `<span class="badge badge-ok">${hasVid ? "已存视频" : "已存"}</span>` : ""}
          </div>
          ${isVid ? `<div class="tk-play-pill">▶</div>` : ""}
          <div class="mh-story-overlay">
            <span>${isVid ? "🎬 视频" : "📷 原图"}</span>
            <span>${esc(fmtShortTime(s.published_at))}</span>
          </div>
        </div>`;
      })
      .join("")}</div>`;

  const renderTkCards = (list) =>
    `<div class="tiktok-grid">${list
      .map((v, idx) => {
        const coverSrc = `/api/tiktok/cover/${encodeURIComponent(v.site_id)}/${encodeURIComponent(v.video_id)}`;
        const dlBadge = v.downloaded ? `<span class="badge badge-ok">${esc(v.quality_label || "HD")} · ${formatBytes(v.hd_size_bytes)}</span>` : "";
        return `<article class="tk-card mh-tk-card" data-idx="${idx}">
          <div class="tk-cover" data-action="${v.downloaded ? "play" : "download"}">
            <img src="${coverSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.opacity=0.2" />
            <div class="tk-cover-badges">${siteBadge(v.site_id)}${dlBadge}</div>
            ${v.downloaded ? `<div class="tk-play-pill">▶</div>` : ""}
            <div class="tk-cover-footer"><span>▶ ${esc(v.views_text || "-")}</span><span>${esc(fmtShortTime(v.published_at))}</span></div>
          </div>
          <div class="tk-body">
            <p class="tk-title">${esc(v.title || "(无文案)")}</p>
            <div class="tk-actions">
              ${
                v.downloaded
                  ? `<button type="button" class="primary-btn small" data-action="play">▶️ 播放</button>
                     <button type="button" class="ghost-btn small" data-action="folder" style="flex:0 0 auto;padding:7px 9px;">📂</button>`
                  : `<button type="button" class="primary-btn small" data-action="download"${state.tiktok.activeDownloads?.[`${v.site_id}:${v.video_id}`] ? " disabled" : ""}>${esc(state.tiktok.activeDownloads?.[`${v.site_id}:${v.video_id}`] || "⚡ 下载 HD")}</button>`
              }
              <a class="ghost-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">原链</a>
            </div>
          </div>
        </article>`;
      })
      .join("")}</div>`;

  const renderYtCards = (list) =>
    `<div class="youtube-grid">${list
      .map((v, idx) => {
        const thumbSrc = `/api/youtube/cover/${encodeURIComponent(v.video_id)}`;
        return `<article class="yt-card mh-yt-card" data-idx="${idx}">
          <div class="yt-thumb" data-action="open">
            <img src="${thumbSrc}" loading="lazy" decoding="async" alt="" onerror="this.style.opacity=0.2" />
            <div class="tk-cover-badges">${siteBadge(v.site_id)}<span class="badge" style="background:rgba(0,0,0,0.62);color:#fff;">${esc(v.channel_name)}</span></div>
            <div class="tk-play-pill">▶</div>
            <div class="tk-cover-footer"><span>YouTube</span><span>${esc(fmtShortTime(v.published_at))}</span></div>
          </div>
          <div class="tk-body">
            <h3 class="blog-title" data-action="open" style="margin:0;">${esc(v.title || "(无标题)")}</h3>
            <div class="tk-actions">
              <button type="button" class="primary-btn small" data-action="open">▶️ 详情 / 播放</button>
              <a class="ghost-btn small" href="${safeHref(v.video_url)}" target="_blank" rel="noopener">📺 去 YouTube</a>
            </div>
          </div>
        </article>`;
      })
      .join("")}</div>`;

  let html = "";
  if (sub === "overview") {
    const sections = [];
    if (imgs.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>🖼️ 最新本地原图（博客 + IG，共 ${imgs.length} 张）</h3><button class="ghost-btn small" data-switch-sub="photos">查看全部 →</button></div>
        ${renderPhotoTiles(imgs.slice(0, 12))}
      </section>`);
    }
    if (igStories.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>⚡ IG 快拍存档（${igStories.length} 条）</h3><button class="ghost-btn small" data-switch-sub="ig">查看全部 →</button></div>
        ${renderStoryTiles(igStories.slice(0, 8))}
      </section>`);
    }
    if (posts.length && igPosts.length) {
      sections.push(`<div class="mh-two-col">
        <section class="mh-section">
          <div class="mh-section-head"><h3>📝 最新博客（${posts.length} 篇）</h3><button class="ghost-btn small" data-switch-sub="blogs">全部 →</button></div>
          <div class="blog-grid">${posts.slice(0, 4).map(buildBlogCardHtml).join("")}</div>
        </section>
        <section class="mh-section">
          <div class="mh-section-head"><h3>📷 最新 Instagram（${igPosts.length} 条）</h3><button class="ghost-btn small" data-switch-sub="ig">全部 →</button></div>
          <div class="blog-grid">${igPosts.slice(0, 4).map(buildIgCardHtml).join("")}</div>
        </section>
      </div>`);
    } else if (posts.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>📝 最新博客（共 ${posts.length} 篇）</h3><button class="ghost-btn small" data-switch-sub="blogs">查看全部 →</button></div>
        <div class="blog-grid">${posts.slice(0, 8).map(buildBlogCardHtml).join("")}</div>
      </section>`);
    } else if (igPosts.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>📷 最新 Instagram（共 ${igPosts.length} 条）</h3><button class="ghost-btn small" data-switch-sub="ig">查看全部 →</button></div>
        <div class="blog-grid">${igPosts.slice(0, 8).map(buildIgCardHtml).join("")}</div>
      </section>`);
    }
    if (tks.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>🎬 相关 TikTok 视频（共 ${tks.length} 条）</h3><button class="ghost-btn small" data-switch-sub="tiktok">查看全部 →</button></div>
        ${renderTkCards(tks.slice(0, 4))}
      </section>`);
    }
    if (yts.length) {
      sections.push(`<section class="mh-section">
        <div class="mh-section-head"><h3>📺 相关 YouTube 视频（共 ${yts.length} 条）</h3><button class="ghost-btn small" data-switch-sub="youtube">查看全部 →</button></div>
        ${renderYtCards(yts.slice(0, 4))}
      </section>`);
    }
    html =
      sections.join("") ||
      `<div class="card"><div class="empty-state">${
        state.memberHub.syncing
          ? `🔄 正在自动同步 ${esc(data.member.name_zh || data.member.name_ja)} 的最新博客与 Instagram，请稍候...`
          : `本地暂未收录 ${esc(data.member.name_zh || data.member.name_ja)} 的内容，可点上方「⚡ 抓最新博客原图」或「📷 抓最新 IG 原图」一键获取！`
      }</div></div>`;
  } else if (sub === "blogs") {
    html = posts.length
      ? `<div class="blog-grid">${posts.map(buildBlogCardHtml).join("")}</div>`
      : `<div class="card"><div class="empty-state">${state.memberHub.syncing ? "🔄 正在自动同步博客列表中..." : "暂无该成员博客记录，请点击上方「🔄 刷新主页」或「⚡ 抓最新博客原图」。"}</div></div>`;
  } else if (sub === "ig") {
    const parts = [];
    if (igStories.length) {
      parts.push(`<section class="mh-section"><div class="mh-section-head"><h3>⚡ 24h IG 快拍永久存档（${igStories.length} 条）</h3></div>${renderStoryTiles(igStories)}</section>`);
    }
    if (igPosts.length) {
      parts.push(`<section class="mh-section"><div class="mh-section-head"><h3>📷 Instagram 帖子动态（${igPosts.length} 条）</h3></div><div class="blog-grid">${igPosts.map(buildIgCardHtml).join("")}</div></section>`);
    }
    html =
      parts.join("") ||
      `<div class="card"><div class="empty-state">${
        state.memberHub.syncing
          ? "🔄 正在自动探测并拉取 Instagram 动态与快拍..."
          : data.member.instagram_handle
          ? `暂未拉取 @${esc(data.member.instagram_handle)} 的动态或快拍，点击上方「📷 抓最新 IG 原图」或「⚡ 抓 24h 快拍」即可获取！`
          : `官网暂未登记该成员个人 IG 账号，可点「✏️ 编辑简称 / IG」手动绑定或点「📷 抓最新 IG 原图」自动探测。`
      }</div></div>`;
  } else if (sub === "photos") {
    html = imgs.length
      ? renderPhotoTiles(imgs)
      : `<div class="card"><div class="empty-state">本地暂未保存该成员原图，请先抓取她的博客或 IG 原图。</div></div>`;
  } else if (sub === "tiktok") {
    html = tks.length
      ? renderTkCards(tks)
      : `<div class="card"><div class="empty-state">暂未在已同步的官方 TikTok 中匹配到该成员标签，可去「TikTok」页同步更多页数。</div></div>`;
  } else if (sub === "youtube") {
    html = yts.length
      ? renderYtCards(yts)
      : `<div class="card"><div class="empty-state">暂未在已同步的官方 YouTube 中匹配到该成员视频，可去「YouTube」页点击「同步最新 YouTube」。</div></div>`;
  }

  rootEl.innerHTML = html;
  bindMemberHubCards(rootEl, data);
}

/* ============ Settings & Notifications ============ */
function populateSettingsForm(cfg) {
  if (!cfg) return;
  $("#cfgInterval").value = cfg.monitor?.interval_seconds ?? 60;
  $("#cfgAutoDl").value = cfg.monitor?.auto_download_mode ?? "all";
  $("#cfgNotifyMode").value = cfg.monitor?.notify_mode ?? "all";
  $("#cfgLayout").value = cfg.folder_layout ?? "by_member";
  $("#cfgDownloadDir").value = cfg.download_dir ?? "";
  const proxyUrl = cfg.http_proxy ?? "";
  const proxySwitch = $("#cfgProxyEnabled");
  if (proxySwitch) {
    proxySwitch.checked = cfg.proxy_enabled === undefined ? Boolean(proxyUrl) : Boolean(cfg.proxy_enabled);
  }
  $("#cfgProxy").value = proxyUrl;
  $("#cfgProxyHosts").value = Array.isArray(cfg.proxy_hosts) ? cfg.proxy_hosts.join(", ") : "";
  syncProxyInputsState();
  $("#cfgWinToast").checked = cfg.notifications?.windows_toast !== false;
  if ($("#cfgQuietHours")) $("#cfgQuietHours").checked = Boolean(cfg.notifications?.quiet_hours_enabled);
  $("#cfgWebhookType").value = cfg.notifications?.webhook_type ?? "none";
  $("#cfgBarkUrl").value = cfg.notifications?.bark_url ?? "";
  $("#cfgWebhookUrl").value = cfg.notifications?.webhook_url ?? "";
  $("#cfgTgToken").value = cfg.notifications?.telegram_bot_token ?? "";
  $("#cfgTgChat").value = cfg.notifications?.telegram_chat_id ?? "";
  $("#cfgScKey").value = cfg.notifications?.serverchan_key ?? "";
  $("#cfgPpToken").value = cfg.notifications?.pushplus_token ?? "";
  $("#cfgCacheEnabled").checked = cfg.cache?.enabled !== false;
  $("#cfgCacheMaxGb").value = cfg.cache?.max_size_gb ?? 10;
  $("#cfgCacheListTtl").value = cfg.cache?.list_ttl_seconds ?? 45;
  $("#cfgCacheDetailTtl").value = cfg.cache?.detail_ttl_hours ?? 168;
  $("#cfgCacheImageTtl").value = cfg.cache?.image_ttl_days ?? 30;
  $("#cfgCacheMinInterval").value = cfg.cache?.min_host_interval_ms ?? 250;
  $("#cfgTrEnabled").checked = cfg.translation?.enabled !== false;
  $("#cfgTrAutoOpen").checked = cfg.translation?.auto_translate_on_open !== false;
  $("#cfgTrAutoNew").checked = Boolean(cfg.translation?.auto_translate_new);
  $("#cfgTrEngine").value = cfg.translation?.engine ?? "auto";
  $("#cfgTrViewMode").value = cfg.translation?.default_view_mode ?? "bilingual";
  $("#cfgTrBaseUrl").value = cfg.translation?.openai_base_url ?? "https://api.openai.com/v1";
  $("#cfgTrApiKey").value = cfg.translation?.openai_api_key ?? "";
  $("#cfgTrModel").value = cfg.translation?.openai_model ?? "gpt-4o-mini";
  if ($("#cfgStealthJitter")) $("#cfgStealthJitter").checked = cfg.monitor?.stealth_jitter !== false;
  if ($("#cfgIgMonitorEnabled")) $("#cfgIgMonitorEnabled").checked = cfg.instagram?.monitor_enabled !== false;
  if ($("#cfgIgMonitorScope")) $("#cfgIgMonitorScope").value = cfg.instagram?.monitor_scope ?? "starred_only";
  if ($("#cfgIgIntervalMin")) $("#cfgIgIntervalMin").value = cfg.instagram?.monitor_interval_minutes ?? 30;
  if ($("#cfgIgBatchSize")) $("#cfgIgBatchSize").value = cfg.instagram?.monitor_batch_size ?? 4;
  if ($("#cfgIgStoriesEnabled")) $("#cfgIgStoriesEnabled").checked = cfg.instagram?.stories_enabled !== false;
  if ($("#cfgIgAutoDownloadStories")) $("#cfgIgAutoDownloadStories").checked = cfg.instagram?.auto_download_stories !== false;
  if ($("#cfgTkMonitorEnabled")) $("#cfgTkMonitorEnabled").checked = cfg.tiktok?.monitor_enabled !== false;
  if ($("#cfgTkIntervalMin")) $("#cfgTkIntervalMin").value = cfg.tiktok?.monitor_interval_minutes ?? 30;
  if ($("#cfgTkAutoDl")) $("#cfgTkAutoDl").value = cfg.tiktok?.auto_download_mode ?? "none";
  if ($("#cfgYtMonitorEnabled")) $("#cfgYtMonitorEnabled").checked = cfg.youtube?.monitor_enabled !== false;
  if ($("#cfgYtIntervalMin")) $("#cfgYtIntervalMin").value = cfg.youtube?.monitor_interval_minutes ?? 45;
  if ($("#cfgTabRefreshEnabled")) $("#cfgTabRefreshEnabled").checked = cfg.tab_refresh?.enabled !== false;
  toggleWebhookFields();
  toggleTranslationFields();
}

function toggleTranslationFields() {
  const eng = $("#cfgTrEngine")?.value || "auto";
  $("#wrapOpenAiTr")?.classList.toggle("hidden", eng === "google");
}

function renderCacheStats(st) {
  if (!st || !$("#cacheUsageText")) return;
  const maxGb = Number(st.max_size_gb || 10);
  const pct = Math.min(100, Number(st.used_percent || 0));
  $("#cacheUsageText").textContent = `${st.enabled ? "已启用" : "已停用"} · 已用 ${formatBytesZero(st.used_bytes)} / ${maxGb.toFixed(1)} GB`;
  $("#cachePercentText").textContent = `${pct.toFixed(1)}%`;
  $("#cacheBarFill").style.width = `${Math.max(pct, st.used_bytes > 0 ? 1 : 0)}%`;
  $("#cacheHitRate").textContent = `${Number(st.hit_rate || 0).toFixed(1)}%`;
  $("#cacheSavedReq").textContent = `${st.saved_requests || 0} 次`;
  $("#cacheSavedBytes").textContent = formatBytesZero(st.saved_bytes);
  $("#cacheEntries").textContent = `${st.entry_count || 0} 条`;

  const g = st.by_group || {};
  const img = g.image || { count: 0, bytes: 0 };
  const html = g.html || { count: 0, bytes: 0 };
  const apiCat = g.api || { count: 0, bytes: 0 };
  const expPart = st.expired_count ? ` · 已过期 ${st.expired_count} 条` : "";
  $("#cacheCatsText").textContent =
    `分类明细：图片 ${img.count} 条 (${formatBytesZero(img.bytes)}) · ` +
    `网页 ${html.count} 条 (${formatBytesZero(html.bytes)}) · ` +
    `接口 ${apiCat.count} 条 (${formatBytesZero(apiCat.bytes)})${expPart}`;
}

async function loadCacheStats() {
  try {
    const st = await api("/api/cache/stats");
    renderCacheStats(st);
  } catch {}
}

function toggleWebhookFields() {
  const t = $("#cfgWebhookType").value;
  $("#wrapBarkUrl").classList.toggle("hidden", t !== "bark");
  $("#wrapWebhookUrl").classList.toggle("hidden", !["discord", "feishu", "dingtalk", "wecom", "custom"].includes(t));
  $("#wrapTelegram").classList.toggle("hidden", t !== "telegram");
  $("#wrapServerChan").classList.toggle("hidden", t !== "serverchan");
  $("#wrapPushPlus").classList.toggle("hidden", t !== "pushplus");
}

async function loadNotifications() {
  const data = await api("/api/notifications");
  const list = data.notifications || [];
  const box = $("#notifList");
  if (!list.length) {
    box.innerHTML = `<p class="form-help">暂无更新通知记录，后台监控检测到新博客后会自动显示在这里。</p>`;
    return;
  }
  box.innerHTML = list
    .map(
      (n, idx) => `<div class="notif-item" data-idx="${idx}">
        <div class="notif-item-head">
          <span>${siteBadge(n.site_id)} ${esc(n.member_name_zh || n.member_name_ja)} · ${esc(n.title || "无标题")}</span>
          <span class="blog-date">${esc((n.created_at || "").slice(5, 16))}</span>
        </div>
        <div class="notif-item-meta">共 ${n.image_count} 图 · 推送渠道: ${esc((n.channels || []).join(", "))}</div>
        <div class="notif-item-actions">
          ${n.site_id && n.post_id && n.post_id !== "test" ? `<button type="button" class="ghost-btn small" data-action="view">📖 查看 / 翻译</button>` : ""}
          ${n.saved_dir ? `<button type="button" class="ghost-btn small" data-action="folder">📂 打开文件夹</button>` : ""}
        </div>
      </div>`
    )
    .join("");

  box.querySelectorAll(".notif-item").forEach((el) => {
    const n = list[Number(el.dataset.idx)];
    el.querySelector('[data-action="view"]')?.addEventListener("click", () => {
      const pid = String(n.post_id || "");
      if (pid.startsWith("ig:")) {
        openIgPostModal(n.site_id, pid.slice(3));
      } else if (pid.startsWith("tt:")) {
        switchTab("tiktok");
      } else if (pid.startsWith("yt:")) {
        switchTab("youtube");
      } else {
        openPostModal(n.site_id, n.post_id);
      }
    });
    el.querySelector('[data-action="folder"]')?.addEventListener("click", () => openFolder(n.saved_dir));
  });
}

function renderPhoneModalData(access) {
  if (!access) return;
  const primary = access.primary_lan_url || window.location.origin;
  $("#lanUrlInput").value = primary;
  $("#qrBox").innerHTML = access.qr_svg || `<p class="form-help">请在手机浏览器直接输入下方地址</p>`;
  const apiSample = `${primary}/api/quick-grab?q=瞳月&format=zip`;
  $("#shortcutApiBox").textContent = apiSample;
}

async function openFolder(path) {
  try {
    await api("/api/open-folder", { method: "POST", body: { path: path || "" } });
    toast("已在电脑上打开保存目录", "ok");
  } catch (err) {
    toast(`打开目录失败：${err.message}`, "err");
  }
}

/* ============ Lightbox (Zero-Crop Fit + Long-Image Scroll + 100% Zoom + iOS Swipe) ============ */
function setLightboxMode(mode) {
  const valid = mode === "width" || mode === "actual" ? mode : "fit";
  state.lightbox.mode = valid;
  const stage = $("#lbStage");
  if (stage) {
    stage.classList.remove("lb-mode-fit", "lb-mode-width", "lb-mode-actual");
    stage.classList.add(`lb-mode-${valid}`);
    stage.scrollTop = 0;
    stage.scrollLeft = 0;
  }
  const btn = $("#lbZoomBtn");
  if (btn) {
    btn.textContent =
      valid === "fit" ? "🔍 适应窗口" : valid === "width" ? "📜 长图原宽滚动" : "🔎 100% 原图";
    btn.classList.toggle("active", valid !== "fit");
  }
}

function cycleLightboxMode() {
  const order = ["fit", "width", "actual"];
  const curIdx = order.indexOf(state.lightbox.mode || "fit");
  setLightboxMode(order[(curIdx + 1) % order.length]);
}

function _toLbThumbUrl(src) {
  if (!src) return "";
  if (src.startsWith("/api/") && !src.includes("thumb=") && !src.includes("download=")) {
    return src + (src.includes("?") ? "&thumb=1" : "?thumb=1");
  }
  return src;
}

function _preloadLightboxNeighbors(items, index) {
  if (!items || items.length <= 1) return;
  const targets = [(index + 1) % items.length, (index - 1 + items.length) % items.length];
  targets.forEach((idx) => {
    const it = items[idx];
    if (it?.src) {
      const pre = new Image();
      pre.src = it.src;
    }
  });
}

function renderLightboxThumbs() {
  const wrap = $("#lbThumbs");
  if (!wrap) return;
  const { items, index } = state.lightbox;
  if (!items || items.length <= 1) {
    wrap.classList.add("hidden");
    wrap.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  // Rebuild only when item list changes
  if (wrap._itemsRef !== items) {
    wrap._itemsRef = items;
    wrap.innerHTML = items
      .map((it, idx) => {
        const thumbSrc = _toLbThumbUrl(it.src);
        return `<button type="button" class="lb-thumb-item${idx === index ? " active" : ""}" data-lb-idx="${idx}" title="第 ${idx + 1} 张">
          <img src="${esc(thumbSrc)}" loading="lazy" decoding="async" alt="" />
        </button>`;
      })
      .join("");
    wrap.querySelectorAll(".lb-thumb-item").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const idx = Number(btn.dataset.lbIdx);
        if (!Number.isNaN(idx) && idx !== state.lightbox.index) {
          state.lightbox.index = idx;
          updateLightboxView();
        }
      });
    });
  } else {
    wrap.querySelectorAll(".lb-thumb-item").forEach((btn, idx) => {
      btn.classList.toggle("active", idx === index);
    });
  }
  const activeBtn = wrap.querySelector(".lb-thumb-item.active");
  activeBtn?.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" });
}

function openLightbox(items, startIndex = 0) {
  if (!items.length) return;
  state.lightbox = { items, index: startIndex, mode: "fit" };
  $("#lightbox").classList.remove("hidden");
  document.body.style.overflow = "hidden";
  updateLightboxView();
}

function closeLightbox() {
  $("#lightbox").classList.add("hidden");
  document.body.style.overflow = "";
}

function updateLightboxView() {
  const { items, index } = state.lightbox;
  const cur = items[index];
  if (!cur) return;
  const multi = items.length > 1;
  $("#lbPrev")?.classList.toggle("hidden", !multi);
  $("#lbNext")?.classList.toggle("hidden", !multi);
  $("#lbCounter").textContent = `${index + 1} / ${items.length}`;
  $("#lbCaption").textContent = cur.caption || "";
  const dimBadge = $("#lbDimBadge");
  if (dimBadge) {
    dimBadge.textContent = "";
    dimBadge.classList.add("hidden");
  }
  setLightboxMode("fit");
  const img = $("#lbImg");
  const spinner = $("#lbSpinner");
  spinner?.classList.remove("hidden");
  img.style.opacity = "0";
  img.src = cur.src;
  if (img.complete && img.naturalWidth > 0) {
    spinner?.classList.add("hidden");
    img.style.opacity = "1";
  }
  $("#lbDownloadLink").href = cur.downloadUrl || cur.src;
  $("#lbDownloadLink").setAttribute("download", cur.filename || "image.jpg");
  $("#lbOrigLink").href = cur.origUrl || cur.src;
  $("#lbLocateBtn")?.classList.toggle("hidden", !cur.localPath);
  $("#lbPostBtn")?.classList.toggle("hidden", !(cur.siteId && cur.postId));
  renderLightboxThumbs();
  _preloadLightboxNeighbors(items, index);
}

function stepLightbox(delta) {
  const len = state.lightbox.items.length;
  if (len <= 1) return;
  state.lightbox.index = (state.lightbox.index + delta + len) % len;
  updateLightboxView();
}

/* ============ Event Bindings ============ */
function bindEvents() {
  $("#btnTheme").addEventListener("click", toggleTheme);
  $("#brandHome").addEventListener("click", () => switchTab("feed"));
  $$(".nav-pill, .mtab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

  // Quick search
  const input = $("#quickSearchInput");
  input.addEventListener("input", () => {
    clearTimeout(acTimer);
    acTimer = setTimeout(handleAutocomplete, 120);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const q = input.value.trim();
      if (q) grabMember({ query: q });
    } else if (e.key === "Escape") {
      $("#autocompleteList").classList.add("hidden");
    }
  });
  $("#btnQuickGrab").addEventListener("click", () => {
    const q = input.value.trim();
    if (!q) {
      toast("请先输入成员中文名或简称（如：瞳月、小光、寿司）");
      input.focus();
      return;
    }
    grabMember({ query: q });
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".search-box-wrap")) {
      $("#autocompleteList").classList.add("hidden");
      $("#igAutocompleteList")?.classList.add("hidden");
    }
  });

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      switchTab("feed");
      input.focus();
      input.select();
    }
    if (!$("#lightbox").classList.contains("hidden")) {
      if (e.key === "Escape") closeLightbox();
      if (e.key === "ArrowLeft") stepLightbox(-1);
      if (e.key === "ArrowRight") stepLightbox(1);
      if (e.key === "z" || e.key === "Z" || e.key === " ") {
        e.preventDefault();
        cycleLightboxMode();
      }
      if (e.key === "0") {
        e.preventDefault();
        setLightboxMode("fit");
      }
      if (e.key === "d" || e.key === "D") {
        e.preventDefault();
        $("#lbDownloadLink")?.click();
      }
    } else if (!$("#videoModal").classList.contains("hidden")) {
      if (e.key === "Escape") closeVideoPlayer();
      if ((e.key === "ArrowUp" || e.key === "ArrowDown") && state.tiktok.videos?.length) {
        e.preventDefault();
        const dlList = state.tiktok.videos.filter((x) => x.downloaded);
        const curIdx = dlList.findIndex((x) => x.video_id === state._playingTkVideoId);
        if (curIdx >= 0 && dlList.length > 1) {
          const nextIdx = (curIdx + (e.key === "ArrowDown" ? 1 : -1) + dlList.length) % dlList.length;
          openVideoPlayer(dlList[nextIdx]);
        }
      }
    } else if (!$("#ytModal").classList.contains("hidden") && e.key === "Escape") {
      closeYoutubeModal();
    } else if (e.key === "Escape") {
      ["#postModal", "#aliasModal", "#phoneModal"].forEach((sel) => {
        const el = $(sel);
        if (el && !el.classList.contains("hidden")) el.classList.add("hidden");
      });
    }
  });

  // Member Hub navigation & browser back/forward support
  $("#btnMemberHubBack")?.addEventListener("click", () => {
    const prev = state.memberHub.prevTab || "members";
    const prevY = state.memberHub.prevScrollY || 0;
    switchTab(prev);
    window.scrollTo({ top: prevY, behavior: "instant" });
  });
  $("#btnMemberHubRefresh")?.addEventListener("click", () => {
    const { siteId, memberId } = state.memberHub;
    if (siteId && memberId) {
      autoSyncMemberHub(siteId, memberId, true);
    }
  });
  $("#memberHubTabs")?.querySelectorAll("[data-sub]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.memberHub.subTab = btn.dataset.sub;
      if (state.memberHub.data) {
        renderMemberHubSubTabs(state.memberHub.data.counts);
        renderMemberHubBody(state.memberHub.data);
      }
    });
  });
  window.addEventListener("hashchange", handleMemberHashRoute);

  // Feed filters
  $("#feedSiteFilters").querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#feedSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.feedFilter.site = btn.dataset.site;
      loadPosts(true);
    });
  });
  $("#btnFeedStarred").addEventListener("click", (e) => {
    state.feedFilter.starred = !state.feedFilter.starred;
    e.currentTarget.classList.toggle("active", state.feedFilter.starred);
    loadPosts(true);
  });
  $("#btnFeedDownloaded").addEventListener("click", (e) => {
    state.feedFilter.downloaded = !state.feedFilter.downloaded;
    e.currentTarget.classList.toggle("active", state.feedFilter.downloaded);
    loadPosts(true);
  });
  $("#btnLoadMorePosts").addEventListener("click", () => loadPosts(false));
  $("#btnRefreshFeed").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "拉取中...";
    try {
      const res = await api("/api/posts/refresh", { method: "POST", body: {} });
      toast(`已刷新官网列表（新增 ${res.new_count} 篇）`, "ok");
      await loadPosts(true);
    } catch (err) {
      toast(`刷新失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "拉取最新列表";
    }
  });

  // Topbar check now: blog + every media tab, so one press covers all sources
  $("#btnCheckNow").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const label = b.querySelector(".hide-sm") || b;
    const original = label.textContent;
    const tab = state.tab || "feed";
    b.disabled = true;
    label.textContent = "刷新中...";
    const showSyncOutcome = (summary, res, hasNew = false) => {
      const errs = Array.isArray(res?.errors) ? res.errors.filter(Boolean) : [];
      const warns = Array.isArray(res?.warnings) ? res.warnings.filter(Boolean) : [];
      if (errs.length > 0) {
        const detail = errs.slice(0, 3).join("；") + (errs.length > 3 ? ` 等共 ${errs.length} 项` : "");
        toast(`⚠️ ${summary}｜受限/失败(${errs.length})：${detail}`, "err", [], 10000);
      } else if (warns.length > 0) {
        toast(`⚠️ ${summary}｜提示：${warns.slice(0, 2).join("；")}`, "", [], 8000);
      } else {
        toast(summary, hasNew ? "ok" : "");
      }
    };
    try {
      if (tab === "instagram") {
        let memberKey = null;
        if (state.ig.handle) {
          if (state.ig.site === "other") {
            memberKey = `other:ig:${state.ig.handle}`;
          } else {
            const m = state.members.find((x) => (x.instagram_handle || "").toLowerCase() === state.ig.handle.toLowerCase());
            const g = (state.ig.groupAccounts || []).find((x) => (x.handle || "").toLowerCase() === state.ig.handle.toLowerCase());
            memberKey = m ? m.member_key : g ? `${g.site_id}:official_ig` : `other:ig:${state.ig.handle}`;
          }
        }
        label.textContent = state.ig.site === "following" ? "拉取我的关注..." : "拉取 IG 中...";
        const res = await api("/api/ig/refresh", {
          method: "POST",
          body: {
            site_id: state.ig.site || null,
            member_key: memberKey,
            starred_only: state.ig.starred,
            limit_members: state.ig.site ? 12 : 10,
            force_refresh: true,
          },
        });
        showSyncOutcome(
          `IG 刷新完成：检查 ${res.checked_members || 0} 位（拉取 ${res.fetched || 0} 条，新增 ${res.new_count || 0} 条）`,
          res,
          (res.new_count || 0) > 0
        );
        await loadIgPosts(true);
        return;
      }
      if (tab === "hinata-msg") {
        await syncHinataMessages();
        return;
      }
      if (tab === "schedule") {
        await syncLiveSchedule();
        return;
      }
      if (tab === "tiktok") {
        const pages = Number($("#tkSyncPages")?.value || 2);
        const res = await api("/api/tiktok/sync", {
          method: "POST",
          body: { site_id: state.tiktok.site || null, pages, download_covers: true, force_refresh: true },
        });
        showSyncOutcome(
          `TikTok 刷新完成：共 ${res.fetched || 0} 条（新增 ${res.new_count || 0} 条）`,
          res,
          (res.new_count || 0) > 0
        );
        await loadTiktokVideos();
        return;
      }
      if (tab === "youtube") {
        const res = await api("/api/youtube/sync", {
          method: "POST",
          body: { site_id: state.youtube.site || null, channel_key: state.youtube.channelKey || null, force_refresh: true },
        });
        showSyncOutcome(
          `YouTube 刷新完成：共 ${res.fetched || 0} 条（新增 ${res.new_count || 0} 条）`,
          res,
          (res.new_count || 0) > 0
        );
        await loadYoutubeVideos();
        return;
      }
      if (tab === "x") {
        const res = await api("/api/tabs/refresh", { method: "POST", body: { tab: "x", site_id: state.x.site || null, force: true } });
        showSyncOutcome(`X 刷新完成：新增 ${res.new_count || 0} 条`, res, (res.new_count || 0) > 0);
        await loadXPosts(true);
        return;
      }
      if (tab === "stats") {
        await loadStatsDashboard();
        toast("全站统计已刷新", "ok");
        return;
      }
      if (tab === "gallery") {
        await loadGallery();
        toast("画廊已刷新", "ok");
        return;
      }
      if (tab === "members") {
        await loadMembers();
        renderMembers();
        toast("成员列表已刷新", "ok");
        return;
      }
      const res = await api("/api/monitor/check-now", { method: "POST", body: {} });
      renderMonitorStatus(res.monitor);
      const blogCnt = (res.new_posts || []).length;
      showSyncOutcome(
        blogCnt > 0 ? `博客刷新完成：发现 ${blogCnt} 篇新博客！` : "博客刷新完成，暂无新文章",
        res,
        blogCnt > 0
      );
      await loadPosts(true);
    } catch (err) {
      toast(`刷新失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      updateGlobalRefreshBtn(state.tab || "feed");
    }
  });

  // Phone modal
  $("#btnPhoneModal").addEventListener("click", () => $("#phoneModal").classList.remove("hidden"));
  $("#btnCopyLanUrl").addEventListener("click", async () => {
    const val = $("#lanUrlInput").value;
    const ok = await copyText(val);
    toast(ok ? "已复制手机访问地址" : "复制失败，请手动选中复制", ok ? "ok" : "");
  });
  $("#btnCopyShortcutApi").addEventListener("click", async () => {
    const val = $("#shortcutApiBox").textContent;
    const ok = await copyText(val);
    toast(ok ? "已复制 iOS 快捷指令接口地址" : "复制失败，请手动选中复制", ok ? "ok" : "");
  });

  // Gallery
  $("#gallerySourceSeg")?.querySelectorAll("[data-src]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#gallerySourceSeg").querySelectorAll("[data-src]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.gallerySource = btn.dataset.src;
      loadGallery().catch(() => {});
    });
  });
  $("#gallerySiteFilters").querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#gallerySiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.gallerySite = btn.dataset.site;
      loadGallery();
    });
  });
  $("#btnRefreshGallery").addEventListener("click", () => loadGallery().catch(() => {}));
  $("#btnOpenRootFolder").addEventListener("click", () => openFolder(""));
  const onGalleryFilterInput = debounce((val) => {
    state.galleryQuery = val;
    renderGallery();
  }, 120);
  $("#galleryFilterInput")?.addEventListener("input", (e) => onGalleryFilterInput(e.target.value));

  // Floating Back-to-Top
  const backTopBtn = $("#btnBackTop");
  if (backTopBtn) {
    window.addEventListener(
      "scroll",
      () => backTopBtn.classList.toggle("hidden", window.scrollY < 420),
      { passive: true }
    );
    backTopBtn.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
  }

  // Instagram tab controls
  const igInput = $("#igSearchInput");
  if (igInput) {
    igInput.addEventListener("input", () => {
      clearTimeout(igAcTimer);
      igAcTimer = setTimeout(handleIgAutocomplete, 120);
    });
    igInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const q = igInput.value.trim();
        if (q) grabIgMember({ query: q });
      } else if (e.key === "Escape") {
        $("#igAutocompleteList")?.classList.add("hidden");
      }
    });
  }
  $("#btnIgQuickGrab")?.addEventListener("click", () => {
    const q = ($("#igSearchInput")?.value || "").trim();
    if (!q) {
      toast("请输入成员中文简称（如：寿司、保乃、贺喜、仁爱）或 @IG用户名");
      $("#igSearchInput")?.focus();
      return;
    }
    grabIgMember({ query: q });
  });
  $("#btnIgLatestLink")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const q = ($("#igSearchInput")?.value || "").trim();
    const payload = q ? { query: q } : state.ig.handle ? { handle: state.ig.handle, site_id: state.ig.site || null } : null;
    if (!payload) {
      toast("请输入成员中文简称或 @IG用户名，再查最新链接");
      $("#igSearchInput")?.focus();
      return;
    }
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "查询中...";
    try {
      const res = await api("/api/ig/latest-link", { method: "POST", body: payload });
      if (!res.ok) {
        toast(res.message || "所有镜像都没返回结果，请稍后再试", "err");
        return;
      }
      const who = res.member?.name_zh || `@${res.handle}`;
      const sourceNote = (res.sources || [])
        .filter((s) => s.ok)
        .map((s) => `${s.name}=${s.newest || "-"}`)
        .join(" · ");
      toast(
        `${who} 最新：${res.shortcode}（${res.published_at || "时间未知"}，来自 ${res.source}）`,
        res.is_new ? "ok" : "",
        [
          {
            label: "📋 复制链接",
            onClick: async () => {
              const okCopy = await copyText(res.url);
              toast(okCopy ? "已复制最新帖子链接" : res.url, okCopy ? "ok" : "");
            },
          },
          {
            label: res.is_new ? "⚡ 立即抓取这条" : "📖 已存档，查看",
            primary: true,
            onClick: () => {
              if (res.is_new) grabIgMember({ handle: res.handle, site_id: res.member?.site_id || state.ig.site || null });
              else if (res.member?.site_id) openIgPostModal(res.member.site_id, res.shortcode);
            },
          },
        ],
        20000
      );
      console.info(`[IG latest] ${sourceNote}`);
      if (res.is_new && res.grab) await loadIgPosts(true).catch(() => {});
    } catch (err) {
      toast(`查询最新链接失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = label || "🔗 最新链接";
    }
  });
  $("#btnIgGrabStories")?.addEventListener("click", () => {
    const q = ($("#igSearchInput")?.value || "").trim();
    if (!q) {
      if (state.ig.handle) {
        grabIgStories({ handle: state.ig.handle, site_id: state.ig.site || null });
        return;
      }
      toast("请输入成员中文简称（如：寿司、保乃、贺喜、仁爱）或 @IG用户名");
      $("#igSearchInput")?.focus();
      return;
    }
    grabIgStories({ query: q });
  });
  $("#igKindFilters")?.querySelectorAll("[data-kind]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#igKindFilters").querySelectorAll("[data-kind]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.ig.contentKind = btn.dataset.kind || "all";
      loadIgPosts(true).catch(() => {});
    });
  });
  $("#btnIgRefreshStories")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "抓快拍中...";
    try {
      let memberKey = null;
      if (state.ig.handle) {
        const m = state.members.find((x) => (x.instagram_handle || "").toLowerCase() === state.ig.handle.toLowerCase());
        if (m) memberKey = m.member_key;
      }
      const res = await api("/api/ig/stories/refresh", {
        method: "POST",
        body: {
          site_id: state.ig.site || null,
          member_key: memberKey,
          starred_only: state.ig.starred,
          limit_members: 8,
          auto_download: true,
          force_refresh: true,
        },
      });
      toast(
        `已检查 ${res.checked_members} 位成员快拍（发现 ${res.fetched} 条，新存档 ${res.new_count} 条）`,
        "ok"
      );
      await loadIgPosts(true);
    } catch (err) {
      toast(`刷新快拍失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "⚡ 刷新快拍";
    }
  });
  $("#igSiteFilters")?.querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#igSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.ig.site = btn.dataset.site;
      state.ig.handle = "";
      state.ig.memberLabel = "";
      renderIgAccountsBar();
      loadIgPosts(true).catch(() => {});
    });
  });
  $("#btnIgStarred")?.addEventListener("click", (e) => {
    state.ig.starred = !state.ig.starred;
    e.currentTarget.classList.toggle("active", state.ig.starred);
    renderIgAccountsBar();
    loadIgPosts(true).catch(() => {});
  });
  $("#btnIgDownloaded")?.addEventListener("click", (e) => {
    state.ig.downloaded = !state.ig.downloaded;
    e.currentTarget.classList.toggle("active", state.ig.downloaded);
    loadIgPosts(true).catch(() => {});
  });
  $("#btnLoadMoreIgPosts")?.addEventListener("click", () => loadIgPosts(false).catch(() => {}));
  $("#btnIgOpenFolder")?.addEventListener("click", () => openFolder("__instagram__"));

  async function loadCustomIgAccounts() {
    const listEl = $("#igCustomList");
    if (!listEl) return;
    try {
      const res = await api("/api/ig/custom-accounts");
      const accounts = res.accounts || [];
      if (!accounts.length) {
        listEl.innerHTML = `<span class="stat-text">暂无自定义监控账号，可在上方输入账号 ID 或主页链接添加。</span>`;
        return;
      }
      listEl.innerHTML = accounts
        .map(
          (a) => `
          <span class="chip" style="display:inline-flex;align-items:center;gap:6px;">
            <a href="${safeHref(a.profile_url)}" target="_blank" rel="noopener" style="color:inherit;text-decoration:none;">
              ${esc(a.label ? `${a.label} (@${a.handle})` : `@${a.handle}`)}
            </a>
            <button type="button" class="ghost-btn small ig-custom-del-btn" data-handle="${esc(a.handle)}" title="删除监控" style="padding:0 5px;min-height:auto;line-height:1.2;">✕</button>
          </span>`
        )
        .join("");
      listEl.querySelectorAll(".ig-custom-del-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const handle = btn.dataset.handle || "";
          if (!handle) return;
          try {
            await api("/api/ig/custom-accounts/remove", {
              method: "POST",
              body: { handle },
            });
            toast(`已移除 @${handle} 的监控`, "ok");
            await loadCustomIgAccounts();
            renderIgAccountsBar();
            if (state.ig.handle && state.ig.handle.toLowerCase() === handle.toLowerCase()) {
              state.ig.handle = "";
            }
            loadIgPosts(true).catch(() => {});
          } catch (err) {
            toast(`删除失败：${err.message}`, "err");
          }
        });
      });
    } catch (err) {
      listEl.innerHTML = `<span class="stat-text">加载失败：${esc(err.message)}</span>`;
    }
  }

  async function submitCustomIgAccount() {
    const targetInput = $("#igCustomTargetInput");
    const labelInput = $("#igCustomLabelInput");
    const target = (targetInput?.value || "").trim();
    const label = (labelInput?.value || "").trim();
    if (!target) {
      toast("请输入 Instagram 账号 ID 或主页链接", "err");
      return;
    }
    const btn = $("#btnIgCustomAdd");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/ig/custom-accounts", {
        method: "POST",
        body: { target, label },
      });
      if (targetInput) targetInput.value = "";
      if (labelInput) labelInput.value = "";
      const h = res.account?.handle || target;
      toast(res.already_exists ? `@${h} 已在监控列表中` : `已添加 @${h} 到「其他」监控`, "ok");
      await loadCustomIgAccounts();
      renderIgAccountsBar();
    } catch (err) {
      toast(`添加失败：${err.message}`, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  $("#btnIgCustomManage")?.addEventListener("click", () => {
    const panel = $("#igCustomPanel");
    if (!panel) return;
    const willShow = panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !willShow);
    if (willShow) loadCustomIgAccounts();
  });
  $("#btnIgCustomAdd")?.addEventListener("click", submitCustomIgAccount);
  $("#igCustomTargetInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitCustomIgAccount();
    }
  });
  $("#btnIgSyncHandles")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "扫描官网中...";
    toast("正在扫描四团官网成员个人页，自动发现官方 IG 账号...");
    try {
      const res = await api("/api/ig/sync-handles", {
        method: "POST",
        body: { site_id: state.ig.site || null },
      });
      await loadMembers();
      renderIgAccountsBar();
      toast(`扫描完成：共登记 ${res.discovered_count} 位成员的官方 IG 账号！`, "ok");
    } catch (err) {
      toast(`同步 IG 账号失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🔎 同步官网 IG";
    }
  });
  $("#btnIgRefresh")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "拉取中...";
    try {
      let memberKey = null;
      if (state.ig.handle) {
        if (state.ig.site === "other") {
          memberKey = `other:ig:${state.ig.handle}`;
        } else {
          const m = state.members.find((x) => (x.instagram_handle || "").toLowerCase() === state.ig.handle.toLowerCase());
          const g = (state.ig.groupAccounts || []).find((x) => (x.handle || "").toLowerCase() === state.ig.handle.toLowerCase());
          memberKey = m ? m.member_key : g ? `${g.site_id}:official_ig` : `other:ig:${state.ig.handle}`;
        }
      }
      const res = await api("/api/ig/refresh", {
        method: "POST",
        body: {
          site_id: state.ig.site || null,
          member_key: memberKey,
          starred_only: state.ig.starred,
          limit_members: state.ig.site ? 12 : 10,
          force_refresh: true,
        },
      });
      toast(`已刷新 ${res.checked_members} 位成员 IG（拉取 ${res.fetched} 条，新增 ${res.new_count} 条）`, "ok");
      await loadIgPosts(true);
    } catch (err) {
      toast(`刷新 IG 动态失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🔄 刷新动态";
    }
  });
  $("#btnIgCheckNow")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "检查中...";
    try {
      const res = await api("/api/ig/check-now", { method: "POST", body: {} });
      const cnt = (res.new_posts || []).length;
      toast(
        cnt > 0
          ? `检查 ${res.checked_members} 位成员 IG：发现 ${cnt} 条新动态并已处理！`
          : `已检查 ${res.checked_members} 位成员 IG，暂无新动态`,
        cnt > 0 ? "ok" : ""
      );
      if (state.tab === "instagram") loadIgPosts(true).catch(() => {});
    } catch (err) {
      toast(`检查 IG 更新失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "📷 立即查 IG";
    }
  });
  $("#btnTkCheckNow")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "检查中...";
    try {
      const res = await api("/api/tiktok/check-now", { method: "POST", body: {} });
      const cnt = (res.new_videos || []).length;
      toast(
        cnt > 0
          ? `检查 ${res.checked_accounts} 个官方 TikTok：发现 ${cnt} 条新视频！`
          : `已检查 ${res.checked_accounts} 个官方 TikTok，暂无新视频`,
        cnt > 0 ? "ok" : ""
      );
      if (state.tab === "tiktok") loadTiktokVideos().catch(() => {});
    } catch (err) {
      toast(`检查 TikTok 失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🎬 立即查 TikTok";
    }
  });
  $("#btnYtCheckNow")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "检查中...";
    try {
      const res = await api("/api/youtube/check-now", { method: "POST", body: {} });
      const cnt = (res.new_videos || []).length;
      toast(
        cnt > 0
          ? `检查 ${res.checked_channels} 个官方 YouTube：发现 ${cnt} 条新视频！`
          : `已检查 ${res.checked_channels} 个官方 YouTube，暂无新视频`,
        cnt > 0 ? "ok" : ""
      );
      if (state.tab === "youtube") loadYoutubeVideos().catch(() => {});
    } catch (err) {
      toast(`检查 YouTube 失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "📺 立即查 YouTube";
    }
  });

  // TikTok tab controls
  $("#tkSiteFilters").querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#tkSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.tiktok.site = btn.dataset.site;
      loadTiktokVideos();
    });
  });
  $("#btnTkDownloaded").addEventListener("click", (e) => {
    state.tiktok.downloaded = !state.tiktok.downloaded;
    e.currentTarget.classList.toggle("active", state.tiktok.downloaded);
    loadTiktokVideos();
  });
  $("#btnTkOpenFolder").addEventListener("click", () => openFolder("__tiktok__"));
  $("#btnLoadMoreTiktok")?.addEventListener("click", () => loadTiktokVideos(false).catch(() => {}));
  $("#btnLoadMoreYoutube")?.addEventListener("click", () => loadYoutubeVideos(false).catch(() => {}));
  $("#btnSyncTiktok").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const pages = Number($("#tkSyncPages").value || 2);
    b.disabled = true;
    b.textContent = "同步中...";
    toast(`正在同步樱坂46 / 日向坂46 / 乃木坂46 / 仆青官方 TikTok（各 ${pages} 页）与封面...`);
    try {
      const res = await api("/api/tiktok/sync", {
        method: "POST",
        body: { site_id: state.tiktok.site || null, pages, download_covers: true, force_refresh: true },
      });
      toast(`同步完成：共 ${res.fetched} 条（新增 ${res.new_count} 条，匹配成员标签 ${res.matched_count} 条）`, "ok");
      await loadTiktokVideos();
    } catch (err) {
      toast(`同步 TikTok 失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🔄 同步最新视频";
    }
  });
  $("#btnTkFilter").addEventListener("click", () => {
    state.tiktok.memberKey = "";
    state.tiktok.memberLabel = "";
    state.tiktok.q = $("#tkQueryInput").value.trim();
    loadTiktokVideos();
  });
  $("#tkQueryInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const val = e.currentTarget.value.trim();
      if (/^https?:\/\/.*tiktok\.com/i.test(val)) {
        $("#btnTkGrab").click();
      } else {
        $("#btnTkFilter").click();
      }
    }
  });
  $("#btnTkGrab").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const val = $("#tkQueryInput").value.trim();
    if (!val) {
      toast("请输入成员中文名/简称（如：桃实、果步、爱季）或粘贴 TikTok 视频链接");
      return;
    }
    b.disabled = true;
    b.textContent = "下载 HD 中...";
    try {
      if (/^https?:\/\/.*tiktok\.com/i.test(val)) {
        toast("正在通过 tiksave.io 解析并下载 HD 原视频...");
        const res = await api("/api/tiktok/download-url", { method: "POST", body: { url: val } });
        await loadTiktokVideos();
        openVideoPlayer(res.video);
      } else {
        toast(`正在查找「${val}」的 TikTok 视频并下载 HD 原视频...`);
        const res = await api("/api/tiktok/download-member", {
          method: "POST",
          body: { query: val, site_id: state.tiktok.site || null, count: 1, sync_pages: 3 },
        });
        if (!res.ok) {
          toast(res.message || "未找到匹配视频", "err");
        } else {
          const v = res.videos[0];
          state.tiktok.memberKey = res.member.member_key;
          state.tiktok.memberLabel = res.member.name_zh;
          state.tiktok.q = "";
          await loadTiktokVideos();
          openVideoPlayer(v);
        }
      }
    } catch (err) {
      toast(`抓 HD 视频失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "⚡ 抓 HD 原视频";
    }
  });
  $("#btnCloseVideoModal").addEventListener("click", closeVideoPlayer);
  $("#videoModal").addEventListener("click", (e) => {
    if (e.target === $("#videoModal")) closeVideoPlayer();
  });

  // YouTube tab controls (browse-only)
  $("#ytSiteFilters")?.querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#ytSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.youtube.site = btn.dataset.site;
      state.youtube.channelKey = "";
      renderYoutubeChannelBar();
      loadYoutubeVideos().catch(() => {});
    });
  });
  $("#btnSyncYoutube")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "同步中...";
    toast("正在同步四团 7 个官方 YouTube 频道最新视频...");
    try {
      const res = await api("/api/youtube/sync", {
        method: "POST",
        body: {
          site_id: state.youtube.site || null,
          channel_key: state.youtube.channelKey || null,
          force_refresh: true,
        },
      });
      toast(`YouTube 同步完成：共 ${res.fetched} 条（新增 ${res.new_count} 条，匹配成员 ${res.matched_count} 条）`, "ok");
      await loadYoutubeVideos();
    } catch (err) {
      toast(`同步 YouTube 失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "🔄 同步最新 YouTube";
    }
  });
  $("#btnYtFilter")?.addEventListener("click", () => {
    state.youtube.memberKey = "";
    state.youtube.memberLabel = "";
    state.youtube.q = $("#ytQueryInput").value.trim();
    loadYoutubeVideos().catch(() => {});
  });
  $("#ytQueryInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("#btnYtFilter")?.click();
    }
  });
  $("#btnCloseYtModal")?.addEventListener("click", closeYoutubeModal);
  $("#ytModal")?.addEventListener("click", (e) => {
    if (e.target === $("#ytModal")) closeYoutubeModal();
  });

  // X / Third-Party tab controls (on-demand only)
  $("#xSiteFilters")?.querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#xSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.x.site = btn.dataset.site;
      state.x.sourceKey = "";
      renderXSourcesBar();
      loadXPosts(true).catch(() => {});
      scheduleTabBackgroundRefresh("x", { siteId: state.x.site || "" });
    });
  });
  $("#xSiteFilters")?.querySelectorAll("[data-stype]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#xSiteFilters").querySelectorAll("[data-stype]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.x.sourceType = btn.dataset.stype;
      state.x.sourceKey = "";
      renderXSourcesBar();
      loadXPosts(true).catch(() => {});
    });
  });
  $("#btnXHasMedia")?.addEventListener("click", (e) => {
    state.x.hasMedia = !state.x.hasMedia;
    e.currentTarget.classList.toggle("active", state.x.hasMedia);
    loadXPosts(true).catch(() => {});
  });
  $("#btnXDownloaded")?.addEventListener("click", (e) => {
    state.x.downloaded = !state.x.downloaded;
    e.currentTarget.classList.toggle("active", state.x.downloaded);
    loadXPosts(true).catch(() => {});
  });
  $("#btnLoadMoreX")?.addEventListener("click", () => loadXPosts(false).catch(() => {}));
  $("#btnXOpenFolder")?.addEventListener("click", () => openFolder("__x__"));
  $("#btnSyncX")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "刷新中...";
    setTabSyncPill("x", "🔄 正在拉取最新 X...", "syncing");
    try {
      const res = await api("/api/tabs/refresh", {
        method: "POST",
        body: { tab: "x", site_id: state.x.site || null, force: true },
      });
      state.tabRefresh.lastDoneAt[`x:${state.x.site || "all"}`] = Date.now();
      toast(`X 动态已更新（拉取 ${res.fetched} 条，新增 ${res.new_count} 条）`, "ok");
      setTabSyncPill("x", res.new_count > 0 ? `✨ 已更新 +${res.new_count} 条` : "✓ 已是最新", "ok");
      await loadXPosts(true);
    } catch (err) {
      toast(`刷新 X 失败：${err.message}`, "err");
      setTabSyncPill("x", "", "");
    } finally {
      b.disabled = false;
      b.textContent = "🔄 刷新 X 动态";
    }
  });
  $("#btnXManageSources")?.addEventListener("click", () => {
    state.x.mgrOpen = !state.x.mgrOpen;
    $("#xSourceManager")?.classList.toggle("hidden", !state.x.mgrOpen);
    if (state.x.mgrOpen) renderXSourceManager();
  });
  $("#btnCloseXSourceMgr")?.addEventListener("click", () => {
    state.x.mgrOpen = false;
    $("#xSourceManager")?.classList.add("hidden");
  });
  $("#btnXAddSource")?.addEventListener("click", async () => {
    const siteId = $("#xAddSite")?.value || "sakurazaka46";
    const sourceType = $("#xAddType")?.value || "account";
    const value = ($("#xAddValue")?.value || "").trim();
    const label = ($("#xAddLabel")?.value || "").trim();
    if (!value) {
      toast("请输入要添加的 @X账号 或 #标签名称");
      $("#xAddValue")?.focus();
      return;
    }
    try {
      const res = await api("/api/x/sources/add", {
        method: "POST",
        body: { site_id: siteId, source_type: sourceType, value, label },
      });
      state.x.sources = res.sources || state.x.sources;
      $("#xAddValue").value = "";
      $("#xAddLabel").value = "";
      renderXSourcesBar();
      toast("已添加自定义 X 来源", "ok");
    } catch (err) {
      toast(`添加失败：${err.message}`, "err");
    }
  });
  $("#btnXFilter")?.addEventListener("click", () => {
    state.x.q = ($("#xQueryInput")?.value || "").trim();
    loadXPosts(true).catch(() => {});
  });
  const handleXGrabUrl = async () => {
    const val = ($("#xQueryInput")?.value || "").trim();
    if (!/^https?:\/\/.*(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com)\/.*\/status\/\d+/i.test(val)) {
      toast("请粘贴有效的 X 推文链接（如 https://x.com/.../status/...），或点「筛选」搜索内容");
      return;
    }
    const b = $("#btnXGrabUrl");
    const prev = b.textContent;
    b.disabled = true;
    b.textContent = "抓取中...";
    try {
      const res = await api("/api/x/grab-url", {
        method: "POST",
        body: { url: val, site_id: state.x.site || null, download: true },
      });
      const acts = [];
      if (res.saved_dir) acts.push({ label: "📂 打开文件夹", primary: true, onClick: () => openFolder(res.saved_dir) });
      toast(`已抓取推文（共 ${res.total_images || 0} 张原图）`, "ok", acts);
      state.x.q = "";
      $("#xQueryInput").value = "";
      await loadXPosts(true);
      if (res.post?.site_id && res.post?.tweet_id) openXPostModal(res.post.site_id, res.post.tweet_id);
    } catch (err) {
      toast(`抓取推文失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = prev;
    }
  };
  $("#btnXGrabUrl")?.addEventListener("click", handleXGrabUrl);
  $("#xQueryInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const val = e.currentTarget.value.trim();
      if (/^https?:\/\/.*\/status\/\d+/i.test(val)) {
        handleXGrabUrl();
      } else {
        $("#btnXFilter")?.click();
      }
    }
  });

  // Members
  $("#memberSiteFilters").querySelectorAll("[data-site]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#memberSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.memberFilter.site = btn.dataset.site;
      renderMembers();
    });
  });
  $("#btnMemberStarred").addEventListener("click", (e) => {
    state.memberFilter.starred = !state.memberFilter.starred;
    e.currentTarget.classList.toggle("active", state.memberFilter.starred);
    renderMembers();
  });
  const onMemberFilterInput = debounce((val) => {
    state.memberFilter.q = val;
    renderMembers();
  }, 120);
  $("#memberFilterInput").addEventListener("input", (e) => onMemberFilterInput(e.target.value));
  $("#memberSortSelect")?.addEventListener("change", () => renderMembers());
  $("#btnSyncMembers").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    b.textContent = "同步中...";
    try {
      const res = await api("/api/members/sync", { method: "POST", body: { fetch_avatars: true } });
      toast(`已同步官网 ${res.synced_count} 位现役成员`, "ok");
      await loadMembers();
    } catch (err) {
      toast(`同步失败：${err.message}`, "err");
    } finally {
      b.disabled = false;
      b.textContent = "同步官网名单";
    }
  });

  // Save aliases & optional custom IG handle
  $("#btnSaveAliases").addEventListener("click", async () => {
    const key = state.aliasEditingKey;
    const raw = $("#aliasInput").value;
    const igRaw = ($("#igHandleInput")?.value || "").trim();
    try {
      const res = await api("/api/members/aliases", { method: "POST", body: { member_key: key, aliases: raw } });
      state.config.custom_aliases = state.config.custom_aliases || {};
      state.config.custom_aliases[key] = res.aliases;
      const curMem = state.members.find((x) => x.member_key === key);
      const prevCustomIg = (state.config?.custom_ig_handles || {})[key] || "";
      const effectiveCur = prevCustomIg || curMem?.instagram_handle || "";
      if (igRaw.replace(/^@/, "") !== effectiveCur) {
        const igRes = await api("/api/members/ig-handle", { method: "POST", body: { member_key: key, handle: igRaw } });
        state.config.custom_ig_handles = state.config.custom_ig_handles || {};
        if (igRes.instagram_handle) {
          state.config.custom_ig_handles[key] = igRes.instagram_handle;
        } else {
          delete state.config.custom_ig_handles[key];
        }
      }
      $("#aliasModal").classList.add("hidden");
      await loadMembers();
      if (state.tab === "member-detail") await loadMemberHub({ silent: true }).catch(() => {});
      toast("成员设置已保存", "ok");
    } catch (err) {
      toast(`保存失败：${err.message}`, "err");
    }
  });

  // Settings form
  $("#cfgWebhookType").addEventListener("change", toggleWebhookFields);
  $("#cfgTrEngine").addEventListener("change", toggleTranslationFields);
  $("#settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const dlDir = $("#cfgDownloadDir").value.trim();
    const patch = {
      folder_layout: $("#cfgLayout").value,
      http_proxy: $("#cfgProxy").value.trim(),
      proxy_enabled: Boolean($("#cfgProxyEnabled")?.checked),
      proxy_hosts: ($("#cfgProxyHosts")?.value || "")
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean),
      monitor: {
        interval_seconds: Math.max(15, Number($("#cfgInterval").value || 60)),
        auto_download_mode: $("#cfgAutoDl").value,
        notify_mode: $("#cfgNotifyMode").value,
        stealth_jitter: $("#cfgStealthJitter") ? $("#cfgStealthJitter").checked : true,
      },
      notifications: {
        windows_toast: $("#cfgWinToast").checked,
        quiet_hours_enabled: $("#cfgQuietHours") ? $("#cfgQuietHours").checked : false,
        webhook_type: $("#cfgWebhookType").value,
        bark_url: $("#cfgBarkUrl").value.trim(),
        webhook_url: $("#cfgWebhookUrl").value.trim(),
        telegram_bot_token: $("#cfgTgToken").value.trim(),
        telegram_chat_id: $("#cfgTgChat").value.trim(),
        serverchan_key: $("#cfgScKey").value.trim(),
        pushplus_token: $("#cfgPpToken").value.trim(),
      },
      cache: {
        enabled: $("#cfgCacheEnabled").checked,
        max_size_gb: Math.max(0.5, Number($("#cfgCacheMaxGb").value || 10)),
        list_ttl_seconds: Math.max(10, Number($("#cfgCacheListTtl").value || 45)),
        detail_ttl_hours: Math.max(1, Number($("#cfgCacheDetailTtl").value || 168)),
        image_ttl_days: Math.max(1, Number($("#cfgCacheImageTtl").value || 30)),
        min_host_interval_ms: Math.max(0, Number($("#cfgCacheMinInterval").value || 250)),
      },
      translation: {
        enabled: $("#cfgTrEnabled").checked,
        auto_translate_on_open: $("#cfgTrAutoOpen").checked,
        auto_translate_new: $("#cfgTrAutoNew").checked,
        engine: $("#cfgTrEngine").value,
        default_view_mode: $("#cfgTrViewMode").value,
        openai_base_url: $("#cfgTrBaseUrl").value.trim() || "https://api.openai.com/v1",
        openai_api_key: $("#cfgTrApiKey").value.trim(),
        openai_model: $("#cfgTrModel").value.trim() || "gpt-4o-mini",
      },
      instagram: {
        monitor_enabled: $("#cfgIgMonitorEnabled") ? $("#cfgIgMonitorEnabled").checked : true,
        monitor_scope: $("#cfgIgMonitorScope")?.value || "starred_only",
        monitor_interval_minutes: Math.max(10, Number($("#cfgIgIntervalMin")?.value || 30)),
        monitor_batch_size: Math.max(1, Math.min(15, Number($("#cfgIgBatchSize")?.value || 4))),
        stories_enabled: $("#cfgIgStoriesEnabled") ? $("#cfgIgStoriesEnabled").checked : true,
        auto_download_stories: $("#cfgIgAutoDownloadStories") ? $("#cfgIgAutoDownloadStories").checked : true,
      },
      tiktok: {
        monitor_enabled: $("#cfgTkMonitorEnabled") ? $("#cfgTkMonitorEnabled").checked : true,
        monitor_interval_minutes: Math.max(10, Number($("#cfgTkIntervalMin")?.value || 30)),
        auto_download_mode: $("#cfgTkAutoDl")?.value || "none",
      },
      youtube: {
        monitor_enabled: $("#cfgYtMonitorEnabled") ? $("#cfgYtMonitorEnabled").checked : true,
        monitor_interval_minutes: Math.max(15, Number($("#cfgYtIntervalMin")?.value || 45)),
      },
      tab_refresh: {
        enabled: $("#cfgTabRefreshEnabled") ? $("#cfgTabRefreshEnabled").checked : true,
      },
    };
    if (dlDir) patch.download_dir = dlDir;
    try {
      const res = await api("/api/config", { method: "POST", body: patch });
      state.config = res.config;
      populateSettingsForm(res.config);
      renderMonitorStatus(res.monitor);
      if (res.cache) renderCacheStats(res.cache);
      toast("设置已保存并立即生效", "ok");
    } catch (err) {
      toast(`保存失败：${err.message}`, "err");
    }
  });

  $("#cfgProxyEnabled")?.addEventListener("change", syncProxyInputsState);

  $("#btnTestProxy")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const box = $("#proxyTestResult");
    btn.disabled = true;
    btn.textContent = "测试中...";
    if (box) box.textContent = "正在逐个探测（约 10 秒）…";
    try {
      const res = await api("/api/proxy/test", { method: "POST", body: {} });
      if (!box) return;
      const rows = (res.results || []).map((r) => {
        const mark = r.ok ? "✅" : "❌";
        const status = r.status ? `HTTP ${r.status}` : "无响应";
        const note = r.note ? ` · ${r.note}` : "";
        return `<div>${mark} ${esc(r.name)} — ${status} · ${r.ms}ms${
          r.bytes ? ` · ${(r.bytes / 1024).toFixed(0)}KB` : ""
        }${note}</div>`;
      });
      box.innerHTML =
        `<div style="margin-bottom:6px;">可用 <b>${res.usable}/${res.total}</b> 项；Instagram 公开接口：<b>${
          res.ig_ready ? "可用（可直连官方）" : "不可用（继续走镜像）"
        }</b></div>` + rows.join("");
      if (!res.proxy_enabled) {
        box.insertAdjacentHTML(
          "afterbegin",
          `<div>⚠️ 代理未启用（${res.proxy_url ? "地址已填写但开关关闭" : "尚未填写地址"}），以下是直连结果。</div>`
        );
      }
      toast(
        res.ig_ready ? "代理可用，Instagram 已可直连官方接口" : "代理已生效，但 Instagram 接口被限流，可换个节点再测",
        res.ig_ready ? "ok" : ""
      );
    } catch (err) {
      if (box) box.textContent = `测试失败：${err.message}`;
      toast(`测试代理失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "🔍 测试代理连通性";
    }
  });

  $("#btnToggleMonitor").addEventListener("click", async () => {
    const ep = state.monitor?.running ? "/api/monitor/stop" : "/api/monitor/start";
    try {
      const res = await api(ep, { method: "POST", body: {} });
      renderMonitorStatus(res.monitor);
      toast(res.monitor.running ? "已开启后台实时监控" : "已暂停后台监控", "ok");
    } catch (err) {
      toast(`切换监控失败：${err.message}`, "err");
    }
  });

  $("#btnTestNotify").addEventListener("click", async () => {
    try {
      const res = await api("/api/notifications/test", { method: "POST", body: {} });
      if (res.warning) {
        toast(res.warning, "err");
      } else {
        toast(`测试通知已触发：${(res.channels || []).join(", ")}`, "ok");
      }
    } catch (err) {
      toast(`测试通知失败：${err.message}`, "err");
    }
  });

  $("#btnBrowserNotifyPerm").addEventListener("click", async () => {
    if (!window.Notification) {
      toast("当前浏览器不支持 Web 桌面通知（iOS 请使用 Bark 推送）");
      return;
    }
    const perm = await Notification.requestPermission();
    toast(perm === "granted" ? "浏览器桌面通知已授权" : "通知权限未开启", perm === "granted" ? "ok" : "");
  });
  $("#btnRefreshNotifs").addEventListener("click", loadNotifications);
  $("#btnRefreshCache").addEventListener("click", async () => {
    await loadCacheStats();
    toast("缓存统计已刷新");
  });
  $("#btnPruneCache").addEventListener("click", async () => {
    try {
      const res = await api("/api/cache/clear", { method: "POST", body: { expired_only: true } });
      if (res.stats) renderCacheStats(res.stats);
      toast(`已清理 ${res.removed_entries} 条过期缓存（释放 ${formatBytesZero(res.removed_bytes)}）`, "ok");
    } catch (err) {
      toast(`清理缓存失败：${err.message}`, "err");
    }
  });
  $("#btnClearCache").addEventListener("click", async () => {
    if (!window.confirm("确定清空全部本地缓存吗？（不会删除已下载的博客原图与 TikTok 视频）")) return;
    try {
      const res = await api("/api/cache/clear", { method: "POST", body: { expired_only: false } });
      if (res.stats) renderCacheStats(res.stats);
      toast(`已清空 ${res.removed_entries} 条缓存（释放 ${formatBytesZero(res.removed_bytes)}）`, "ok");
    } catch (err) {
      toast(`清空缓存失败：${err.message}`, "err");
    }
  });

  // Modal closes
  $$("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => $(`#${btn.dataset.close}`).classList.add("hidden"));
  });
  $$(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => {
      if (e.target === bd) bd.classList.add("hidden");
    });
  });

  // Lightbox controls, long-image auto-scroll/zoom & touch swipe for iOS
  $("#lbClose").addEventListener("click", closeLightbox);
  $("#lbPrev").addEventListener("click", () => stepLightbox(-1));
  $("#lbNext").addEventListener("click", () => stepLightbox(1));
  $("#lbZoomBtn")?.addEventListener("click", cycleLightboxMode);
  let _lbDragMoved = false;
  $("#lbImg").addEventListener("click", (e) => {
    e.stopPropagation();
    if (_lbDragMoved) {
      _lbDragMoved = false;
      return;
    }
    cycleLightboxMode();
  });
  $("#lbImg").addEventListener("load", () => {
    const img = $("#lbImg");
    const stage = $("#lbStage");
    $("#lbSpinner")?.classList.add("hidden");
    img.style.opacity = "1";
    const nw = img.naturalWidth || 0;
    const nh = img.naturalHeight || 0;
    const dimBadge = $("#lbDimBadge");
    if (dimBadge && nw && nh) {
      const ratio = nh / nw;
      const isUltraLong = ratio >= 2.2;
      dimBadge.textContent = isUltraLong ? `${nw}×${nh} · 长图` : `${nw}×${nh}`;
      dimBadge.classList.remove("hidden");
      // On desktop PC, auto-enable readable-width vertical scroll for ultra-tall stitched strips (ratio >= 2.2)
      if (isUltraLong && window.innerWidth >= 820 && stage && nh > stage.clientHeight * 1.25) {
        setLightboxMode("width");
      }
    }
  });
  $("#lbImg").addEventListener("error", () => {
    $("#lbSpinner")?.classList.add("hidden");
    $("#lbImg").style.opacity = "1";
  });
  $("#lbCopyBtn")?.addEventListener("click", () => {
    const cur = state.lightbox.items[state.lightbox.index];
    if (cur?.src) copyImageToClipboard(cur.src);
  });
  $("#lbShareBtn").addEventListener("click", () => {
    const cur = state.lightbox.items[state.lightbox.index];
    if (cur) shareImagesToPhone([{ url: cur.src, name: cur.filename }], cur.caption, "");
  });
  $("#lbLocateBtn")?.addEventListener("click", () => {
    const cur = state.lightbox.items[state.lightbox.index];
    if (cur?.localPath) openFolder(cur.localPath);
  });
  $("#lbPostBtn")?.addEventListener("click", () => {
    const cur = state.lightbox.items[state.lightbox.index];
    if (cur?.siteId && cur?.postId) {
      closeLightbox();
      if (cur.kind === "ig") {
        openIgPostModal(cur.siteId, cur.postId);
      } else if (cur.kind === "x") {
        openXPostModal(cur.siteId, cur.postId);
      } else {
        openPostModal(cur.siteId, cur.postId);
      }
    }
  });

  let touchStartX = 0;
  let touchStartY = 0;
  let multiTouch = false;
  $("#lbStage").addEventListener("touchstart", (e) => {
    multiTouch = e.touches.length > 1;
    if (!multiTouch) {
      touchStartX = e.changedTouches[0].clientX;
      touchStartY = e.changedTouches[0].clientY;
    }
  }, { passive: true });
  $("#lbStage").addEventListener("touchend", (e) => {
    if (multiTouch) {
      multiTouch = false;
      return;
    }
    if (state.lightbox.mode === "actual") return;
    const dx = e.changedTouches[0].clientX - touchStartX;
    const dy = e.changedTouches[0].clientY - touchStartY;
    if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      stepLightbox(dx < 0 ? 1 : -1);
    }
  }, { passive: true });
  // Desktop drag-to-pan in zoomed modes (width / actual)
  let panActive = false;
  let panStartX = 0;
  let panStartY = 0;
  let panScrollL = 0;
  let panScrollT = 0;
  $("#lbStage").addEventListener("mousedown", (e) => {
    if (e.button !== 0 || state.lightbox.mode === "fit") return;
    const stage = $("#lbStage");
    if (e.target !== $("#lbImg") && e.target !== stage) return;
    panActive = true;
    _lbDragMoved = false;
    panStartX = e.clientX;
    panStartY = e.clientY;
    panScrollL = stage.scrollLeft;
    panScrollT = stage.scrollTop;
    stage.classList.add("lb-panning");
  });
  window.addEventListener("mousemove", (e) => {
    if (!panActive) return;
    const dx = e.clientX - panStartX;
    const dy = e.clientY - panStartY;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) _lbDragMoved = true;
    const stage = $("#lbStage");
    if (stage) {
      stage.scrollLeft = panScrollL - dx;
      stage.scrollTop = panScrollT - dy;
    }
  });
  window.addEventListener("mouseup", () => {
    if (!panActive) return;
    panActive = false;
    $("#lbStage")?.classList.remove("lb-panning");
    setTimeout(() => { _lbDragMoved = false; }, 30);
  });

  $("#lbStage").addEventListener("click", (e) => {
    const stage = $("#lbStage");
    if (_lbDragMoved) {
      _lbDragMoved = false;
      return;
    }
    // Guard against clicking the vertical/horizontal scrollbar on PC
    if (e.target === stage && e.offsetX < stage.clientWidth && e.offsetY < stage.clientHeight) {
      closeLightbox();
    }
  });
}

initTheme();
bindEvents();
bootstrap().catch((err) => toast(`初始化失败：${err.message}`, "err"));

// ---- Hinatazaka Message (大野 愛実) ----
const _hmState = { msgType: "", query: "", limit: 200, loadingMore: false, noMore: false };

function renderHinataAuthStatus(st) {
  const badge = $("#hmAuthStatusBadge");
  const banner = $("#hmExpiredBanner");
  if (!badge) return;
  if (!st || !st.logged_in) {
    badge.textContent = "⚪ 未登录";
    badge.title = "点击右侧「🔑 凭证」登录";
    banner?.classList.add("hidden");
  } else if (st.expired) {
    badge.textContent = "🔴 已失效";
    badge.title = "登录凭证已失效，请重新登录";
    banner?.classList.remove("hidden");
  } else {
    badge.textContent = "🟢 已登录";
    badge.title = `凭证更新时间：${st.updated_at || "有效"}`;
    banner?.classList.add("hidden");
  }
}

function formatHinataTime(isoStr) {
  if (!isoStr) return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) {
    return isoStr.replace("T", " ").replace("Z", "");
  }
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

async function copyImageToClipboard(imgUrl) {
  try {
    if (!navigator.clipboard || !window.ClipboardItem) {
      throw new Error("当前浏览器环境不支持剪贴板写入图片（需 HTTPS 或 localhost）");
    }
    const resp = await fetch(imgUrl);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    let pngBlob = blob;
    if (blob.type !== "image/png") {
      const bmp = await createImageBitmap(blob);
      const canvas = document.createElement("canvas");
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(bmp, 0, 0);
      pngBlob = await new Promise((resolve, reject) =>
        canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("转码 PNG 失败"))), "image/png")
      );
    }
    await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
    toast("图片已复制到剪贴板", "ok");
  } catch (err) {
    toast(`复制图片失败：${err.message}`, "err");
  }
}

async function loadHinataMessages() {
  const grid = $("#hmGrid");
  if (!grid) return;
  const qs = new URLSearchParams({ group_id: "84", limit: String(_hmState.limit || 200) });
  if (_hmState.msgType) qs.set("msg_type", _hmState.msgType);
  if (_hmState.query) qs.set("q", _hmState.query);
  const res = await api(`/api/hinata-msg/messages?${qs.toString()}`);
  renderHinataAuthStatus(res.status);
  const msgs = res.messages || [];
  if (!msgs.length) {
    grid.className = "";
    grid.style.cssText = "max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:14px;";
    grid.innerHTML = `<div class="empty-state">暂无消息记录。请先点击右上角「🔑 登录 / 更新凭证」，再点击「🔄 同步最新消息」。</div>`;
    return;
  }

  if (_hmState.viewMode === "gallery") {
    const mediaMsgs = msgs.filter((m) => (m.msg_type === "picture" || m.msg_type === "video") && m.local_file_path);
    grid.className = "gallery-grid";
    grid.style.cssText = "";
    if (!mediaMsgs.length) {
      grid.className = "";
      grid.style.cssText = "max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:14px;";
      grid.innerHTML = `<div class="empty-state">当前筛选下暂无图片或视频消息。</div>`;
      return;
    }
    const hmPicItems = mediaMsgs
      .filter((m) => m.msg_type === "picture")
      .map((m) => ({
        src: `/api/hinata-msg/media/${m.msg_id}`,
        downloadUrl: `/api/hinata-msg/media/${m.msg_id}?download=1`,
        localPath: m.local_file_path || "",
        filename: `hinata_msg_${m.msg_id}.jpg`,
        caption: `大野 愛実 MSG · ${formatHinataTime(m.published_at)}`,
        msgId: String(m.msg_id),
      }));
    grid.innerHTML = mediaMsgs
      .map((m, idx) => {
        const isVid = m.msg_type === "video";
        const thumbSrc = `/api/hinata-msg/media/${m.msg_id}?thumb=1`;
        const tStr = formatHinataTime(m.published_at).slice(5, 16);
        return `<div class="gal-card" data-hm-gal-idx="${idx}" data-hm-id="${m.msg_id}" data-hm-type="${esc(m.msg_type)}">
          <img src="${thumbSrc}" ${idx < 6 ? 'loading="eager" fetchpriority="high"' : 'loading="lazy"'} decoding="async" alt="" />
          ${isVid ? `<div class="tk-play-pill" style="pointer-events:none;">▶</div>` : ""}
          <div class="gal-overlay">
            <span>${isVid ? "🎬 视频" : "🖼️ 图片"}</span>
            <span>${esc(tStr)}</span>
          </div>
        </div>`;
      })
      .join("");
    const mediaMap = new Map(mediaMsgs.map((m) => [String(m.msg_id), m]));
    grid.querySelectorAll(".gal-card").forEach((el) => {
      el.addEventListener("click", () => {
        const mid = el.dataset.hmId;
        const m = mediaMap.get(mid);
        if (!m) return;
        if (m.msg_type === "video") {
          const mediaUrl = `/api/hinata-msg/media/${m.msg_id}`;
          openVideoPlayer(mediaUrl, `大野 愛実 MSG · ${formatHinataTime(m.published_at)}`, `${mediaUrl}?download=1`, m.local_file_path || "");
        } else {
          const pIdx = Math.max(0, hmPicItems.findIndex((it) => it.msgId === mid));
          openLightbox(hmPicItems, pIdx);
        }
      });
    });
    return;
  }

  grid.className = "";
  grid.style.cssText = "max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:14px;";
  const ohnoMember = (state.members || []).find(
    (mm) => mm.site_id === "hinatazaka46" && ((mm.name_ja || "").includes("大野") || (mm.name_zh || "").includes("大野"))
  );
  const fallbackAvatarUrl = ohnoMember?.avatar_url ? proxyImg(ohnoMember.avatar_url) : "";
  const avatarHtml = `<img src="/api/hinata-msg/avatar" onerror="this.onerror=null;${fallbackAvatarUrl ? `this.src='${fallbackAvatarUrl}'` : "this.style.display='none'"}" alt="大野 愛実" style="width:36px;height:36px;border-radius:50%;object-fit:cover;flex-shrink:0;box-shadow:0 2px 6px rgba(2,132,199,0.22);" />`;

  let lastDate = "";
  grid.innerHTML = msgs
    .map((m) => {
      const timeStr = formatHinataTime(m.published_at);
      const datePart = timeStr.slice(0, 10);
      const hmPart = timeStr.slice(11, 16) || timeStr;
      let dateSep = "";
      if (datePart && datePart !== lastDate) {
        lastDate = datePart;
        dateSep = `
          <div style="display:flex;justify-content:center;margin:6px 0 2px;">
            <span style="font-size:11px;color:var(--text-3);background:rgba(128,128,128,0.12);padding:3px 12px;border-radius:999px;">${esc(datePart)}</span>
          </div>`;
      }
      const mediaUrl = `/api/hinata-msg/media/${m.msg_id}`;
      const dlUrl = `${mediaUrl}?download=1`;
      let mediaHtml = "";
      let mediaActions = "";
      if (m.msg_type === "picture" && m.local_file_path) {
        mediaHtml = `<div style="margin-top:8px;"><img src="${mediaUrl}?thumb=1" data-hm-lb="${m.msg_id}" loading="lazy" decoding="async" title="点击查看原图" style="max-width:100%;max-height:460px;border-radius:12px;display:block;object-fit:contain;background:rgba(0,0,0,0.04);cursor:zoom-in;" /></div>`;
        mediaActions = `
          <a class="ghost-btn small" href="${dlUrl}" download style="padding:3px 8px;font-size:12px;">⬇️ 下载原图</a>
          <button type="button" class="ghost-btn small" data-hm-copy-img="${mediaUrl}" style="padding:3px 8px;font-size:12px;">📋 复制图片</button>
          <button type="button" class="ghost-btn small" data-hm-open-dir="${esc(m.local_file_path)}" style="padding:3px 8px;font-size:12px;">📂 定位</button>`;
      } else if (m.msg_type === "video" && m.local_file_path) {
        const poster = m.local_thumb_path ? ` poster="${mediaUrl}?thumb=1"` : "";
        mediaHtml = `<div style="margin-top:8px;"><video src="${mediaUrl}"${poster} controls preload="metadata" style="max-width:100%;max-height:460px;border-radius:12px;display:block;background:#000;"></video></div>`;
        mediaActions = `
          <a class="ghost-btn small" href="${dlUrl}" download style="padding:3px 8px;font-size:12px;">⬇️ 下载原视频</a>
          <button type="button" class="ghost-btn small" data-hm-open-dir="${esc(m.local_file_path)}" style="padding:3px 8px;font-size:12px;">📂 定位</button>`;
      }
      const hasText = Boolean((m.text || "").trim());
      const hasZh = Boolean((m.text_zh || "").trim());
      const textActions = hasText
        ? `
          <button type="button" class="ghost-btn small" data-hm-copy-text="${m.msg_id}" style="padding:3px 8px;font-size:12px;">📋 复制</button>
          <button type="button" class="ghost-btn small" data-hm-translate="${m.msg_id}" style="padding:3px 8px;font-size:12px;">${hasZh ? "🔄 重译" : "🌐 翻译"}</button>
          ${hasZh ? `<button type="button" class="ghost-btn small" data-hm-copy-zh="${m.msg_id}" style="padding:3px 8px;font-size:12px;">📋 复制译文</button>` : ""}`
        : "";
      const zhHtml = hasZh
        ? `<div class="hm-zh-box" style="margin-top:8px;padding:8px 10px;border-radius:8px;background:rgba(255,255,255,0.65);border-left:3px solid #38bdf8;white-space:pre-wrap;line-height:1.55;font-size:13.5px;color:#1e293b;">${esc(m.text_zh)}</div>`
        : "";

      return `${dateSep}
        <div data-hm-id="${m.msg_id}" style="display:flex;align-items:flex-start;gap:10px;">
          ${avatarHtml}
          <div style="flex:1;min-width:0;max-width:620px;">
            <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:4px;">
              <span style="font-size:13px;font-weight:600;">大野 愛実</span>
              <span style="font-size:11px;color:var(--text-3);">${esc(hmPart)}</span>
            </div>
            <div style="background:rgba(56,189,248,0.11);border:1px solid rgba(56,189,248,0.28);border-radius:4px 16px 16px 16px;padding:11px 14px;">
              ${hasText ? `<div class="hm-orig-text" style="white-space:pre-wrap;line-height:1.6;font-size:14.5px;">${esc(m.text)}</div>` : ""}
              ${zhHtml}
              ${mediaHtml}
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:5px;">
              ${textActions}
              ${mediaActions}
            </div>
          </div>
        </div>`;
    })
    .join("");

  const msgMap = new Map(msgs.map((m) => [String(m.msg_id), m]));
  const hmPicItems = msgs
    .filter((m) => m.msg_type === "picture" && m.local_file_path)
    .map((m) => ({
      src: `/api/hinata-msg/media/${m.msg_id}`,
      downloadUrl: `/api/hinata-msg/media/${m.msg_id}?download=1`,
      localPath: m.local_file_path || "",
      filename: `hinata_msg_${m.msg_id}.jpg`,
      caption: `大野 愛実 MSG · ${m.published_at || ""}`,
      msgId: String(m.msg_id),
    }));
  grid.querySelectorAll("[data-hm-lb]").forEach((imgEl) => {
    imgEl.addEventListener("click", () => {
      const idx = Math.max(0, hmPicItems.findIndex((it) => it.msgId === imgEl.dataset.hmLb));
      openLightbox(hmPicItems, idx);
    });
  });
  grid.querySelectorAll("[data-hm-copy-img]").forEach((btn) => {
    btn.addEventListener("click", () => copyImageToClipboard(btn.dataset.hmCopyImg));
  });
  grid.querySelectorAll("[data-hm-open-dir]").forEach((btn) => {
    btn.addEventListener("click", () => openFolder(btn.dataset.hmOpenDir));
  });
  grid.querySelectorAll("[data-hm-copy-text]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = msgMap.get(btn.dataset.hmCopyText);
      if (m?.text && (await copyText(m.text))) toast("已复制原文", "ok");
    });
  });
  grid.querySelectorAll("[data-hm-copy-zh]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = msgMap.get(btn.dataset.hmCopyZh);
      if (m?.text_zh && (await copyText(m.text_zh))) toast("已复制译文", "ok");
    });
  });
  grid.querySelectorAll("[data-hm-translate]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const msgId = Number(btn.dataset.hmTranslate || 0);
      if (!msgId) return;
      const m = msgMap.get(String(msgId));
      const force = Boolean(m?.text_zh);
      btn.disabled = true;
      btn.textContent = "翻译中...";
      try {
        await api("/api/hinata-msg/translate", {
          method: "POST",
          body: { msg_id: msgId, force },
        });
        await loadHinataMessages();
      } catch (err) {
        toast(`翻译失败：${err.message}`, "err");
        btn.disabled = false;
        btn.textContent = force ? "🔄 重新翻译" : "🌐 翻译";
      }
    });
  });
}

async function triggerHinataLogin() {
  const btn = $("#btnHmLogin");
  const rbtn = $("#btnHmRelogin");
  if (btn) btn.disabled = true;
  if (rbtn) rbtn.disabled = true;
  toast("正在打开登录浏览器窗口，请在弹出窗口中完成 Google 登录...");
  try {
    const res = await api("/api/hinata-msg/login", { method: "POST", body: { timeout: 300 } });
    toast(res.message || "登录成功，已保存凭证", "ok");
    await loadHinataMessages();
  } catch (err) {
    toast(`登录失败：${err.message}`, "err");
  } finally {
    if (btn) btn.disabled = false;
    if (rbtn) rbtn.disabled = false;
  }
}

async function syncHinataMessages() {
  const btn = $("#btnHmSync");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "同步中...";
  }
  try {
    const res = await api("/api/hinata-msg/sync", {
      method: "POST",
      body: { group_id: 84, count: 200, incremental: true },
    });
    toast(`同步完成：获取 ${res.fetched} 条（新增 ${res.new_count} 条）`, "ok");
    await loadHinataMessages();
  } catch (err) {
    toast(err.message || "同步失败", "err");
    await loadHinataMessages().catch(() => {});
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🔄 同步最新消息";
    }
  }
}

$("#btnHmLogin")?.addEventListener("click", triggerHinataLogin);
$("#btnHmRelogin")?.addEventListener("click", triggerHinataLogin);
async function loadMoreHinataMessages() {
  if (_hmState.loadingMore || _hmState.noMore || state.tab !== "hinata-msg") return;
  const btn = $("#btnHmLoadMore");
  _hmState.loadingMore = true;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "加载更早消息中...";
  }
  try {
    const res = await api("/api/hinata-msg/sync", {
      method: "POST",
      body: { group_id: 84, count: 200, incremental: false, backfill: true },
    });
    const fetched = Number(res.fetched || 0);
    const newCount = Number(res.new_count || 0);
    if (fetched === 0 || (newCount === 0 && fetched <= 5)) {
      _hmState.noMore = true;
      if (btn) btn.textContent = "已加载全部历史消息";
    } else {
      _hmState.limit = (_hmState.limit || 200) + 200;
      await loadHinataMessages();
      if (btn) {
        btn.disabled = false;
        btn.textContent = "📥 加载更早历史消息";
      }
    }
  } catch (err) {
    toast(`加载更早消息失败：${err.message}`, "err");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "📥 加载更早历史消息";
    }
  } finally {
    _hmState.loadingMore = false;
  }
}

$("#btnHmSync")?.addEventListener("click", syncHinataMessages);
$("#btnHmLoadMore")?.addEventListener("click", loadMoreHinataMessages);

if (typeof IntersectionObserver !== "undefined") {
  const hmBtn = $("#btnHmLoadMore");
  if (hmBtn) {
    const hmObserver = new IntersectionObserver(
      (entries) => {
        if (entries.some((en) => en.isIntersecting)) {
          loadMoreHinataMessages();
        }
      },
      { rootMargin: "300px 0px" }
    );
    hmObserver.observe(hmBtn);
  }
}
$("#btnHmOpenFolder")?.addEventListener("click", () => openFolder("__hinata_msg__"));
$("#hmTypeFilters")?.querySelectorAll("[data-type]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#hmTypeFilters").querySelectorAll("[data-type]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    _hmState.msgType = btn.dataset.type || "";
    loadHinataMessages().catch(() => {});
  });
});
$("#hmViewSwitch")?.querySelectorAll("[data-view]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#hmViewSwitch").querySelectorAll("[data-view]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    _hmState.viewMode = btn.dataset.view || "chat";
    loadHinataMessages().catch(() => {});
  });
});
$("#hmQueryInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    _hmState.query = e.currentTarget.value.trim();
    loadHinataMessages().catch(() => {});
  }
});

if (typeof es !== "undefined" && es) {
  es.addEventListener("hinata_msg_new", (e) => {
    try {
      const ev = JSON.parse(e.data);
      toast(`💬 大野 愛実 有 ${ev.new_count || 1} 条新 MSG`, "ok", [
        { label: "📂 打开 MSG 目录", primary: true, onClick: () => openFolder("__hinata_msg__") },
      ]);
      if (state.tab === "hinata-msg") loadHinataMessages().catch(() => {});
    } catch {}
  });
  es.addEventListener("hinata_msg_expired", () => {
    renderHinataAuthStatus({ logged_in: true, expired: true });
    toast("⚠️ 日向坂 MSG 登录凭证已失效，请点击「立即二次登录」", "err");
  });
}

// ---- Multi-dimensional Analytics Dashboard ----
let _echartsPromise = null;
function ensureEchartsLoaded() {
  if (typeof echarts !== "undefined") return Promise.resolve();
  if (_echartsPromise) return _echartsPromise;
  _echartsPromise = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "/static/echarts.min.js";
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => {
      _echartsPromise = null;
      reject(new Error("ECharts 加载失败"));
    };
    document.head.appendChild(s);
  });
  return _echartsPromise;
}

async function loadStatsDashboard() {
  const root = $("#statsDashboardRoot");
  if (!root) return;
  root.innerHTML = `<div class="empty-state">正在统计各维度数据...</div>`;
  try {
    const [data] = await Promise.all([
      api("/api/stats/dashboard"),
      ensureEchartsLoaded().catch(() => {}),
    ]);
    renderStatsDashboard(data);
    const tsEl = $("#statsUpdatedAt");
    if (tsEl) tsEl.textContent = `更新于 ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    root.innerHTML = `<div class="empty-state">加载统计失败：${esc(err.message)}</div>`;
  }
}

let _statsCharts = [];
function _disposeStatsCharts() {
  _statsCharts.forEach((c) => {
    try {
      c.dispose();
    } catch {}
  });
  _statsCharts = [];
}

window.addEventListener("resize", () => {
  _statsCharts.forEach((c) => {
    try {
      c.resize();
    } catch {}
  });
});

function renderStatsDashboard(data) {
  const root = $("#statsDashboardRoot");
  if (!root || !data) return;
  _disposeStatsCharts();

  const ov = data.overview || {};
  const st = data.storage || {};
  const bySite = data.by_site || {};
  const byGen = data.by_generation || [];
  const trend = data.daily_trend || [];
  const topMembers = data.top_members || [];
  const hourly = data.hourly_distribution || [];
  const weekday = data.weekday_distribution || [];
  const heatmap7x24 = data.heatmap_7x24 || [];
  const pulse = data.today_pulse || {};
  const photoKings = data.photo_kings || [];
  const nightOwls = data.night_owls || [];
  const earlyBirds = data.early_birds || [];
  const hashtags = data.trending_hashtags || [];
  const msgIns = data.msg_insights || {};

  const peakHourObj = hourly.reduce((a, b) => ((b.total || 0) > (a.total || 0) ? b : a), { hour: 0, total: 0 });
  const delta7d = pulse.avg_7d > 0 ? Math.round(((pulse.total - pulse.avg_7d) / pulse.avg_7d) * 100) : 0;
  const deltaBadge =
    pulse.avg_7d > 0
      ? `<span class="badge" style="background:${delta7d >= 0 ? "rgba(16,185,129,0.16);color:#059669" : "rgba(245,158,11,0.16);color:#d97706"};">${delta7d >= 0 ? "↑" : "↓"} 较7日均 ${delta7d >= 0 ? "+" : ""}${delta7d}%</span>`
      : "";

  const pulseHtml = `
    <div class="stats-pulse-bar">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <strong style="font-size:14px;">⚡ 今日实时脉搏 (${esc(pulse.date || "")})</strong>
        <span style="font-size:18px;font-weight:800;color:#0284c7;">+${pulse.total || 0} 条</span>
        <span class="stat-text">7日日均 ${pulse.avg_7d || 0} 条</span>
        ${deltaBadge}
      </div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;font-size:12.5px;">
        <span>📝 博客 <b>${pulse.blog || 0}</b></span>
        <span>📷 IG帖 <b>${pulse.ig_post || 0}</b></span>
        <span>⚡ 快拍 <b>${pulse.ig_story || 0}</b></span>
        <span>🎬 TT <b>${pulse.tiktok || 0}</b></span>
        <span>💬 MSG <b>${pulse.msg || 0}</b></span>
      </div>
    </div>`;

  const risk = data.risk_control || { total: 0, today: 0, by_platform: {}, by_kind: {}, recent: [] };
  const kpis = [
    { icon: "📝", label: "官方博客", value: `${ov.blog_posts || 0} 篇`, sub: `已存原图 ${ov.blog_images || 0} 张`, accent: "#ec4899" },
    { icon: "📷", label: "Instagram", value: `${ov.ig_posts || 0} 帖`, sub: `快拍 ${ov.ig_stories || 0} · 媒体 ${ov.ig_images || 0}`, accent: "#8b5cf6" },
    { icon: "🎬", label: "TikTok", value: `${ov.tiktok_videos || 0} 条`, sub: `已存 HD ${ov.tiktok_downloaded || 0} 条`, accent: "#06b6d4" },
    { icon: "📺", label: "YouTube", value: `${ov.youtube_videos || 0} 条`, sub: "官方频道视频记录", accent: "#ef4444" },
    { icon: "💬", label: "日向坂 MSG", value: `${ov.hinata_msg_total || 0} 条`, sub: `日均 ${msgIns.avg_per_day || 0} 条 · 译 ${ov.hinata_msg_translated || 0}`, accent: "#0ea5e9" },
    { icon: "💾", label: "本地存档空间", value: formatBytes(st.total_bytes || 0), sub: `共 ${st.total_files || 0} 个本地文件`, accent: "#10b981" },
    { icon: "🛡️", label: "后台风控拦截", value: `今日 ${risk.today || 0} 次`, sub: `累计 ${risk.total || 0} 次${risk.last_at ? " · 最近 " + risk.last_at.slice(5, 16) : ""}`, accent: "#f59e0b" },
  ];

  const kpiHtml = `
    <div class="stats-kpi-grid">
      ${kpis
        .map(
          (k) => `
        <div class="blog-card" style="padding:14px 16px;border-top:3px solid ${k.accent};">
          <div class="stat-text" style="display:flex;align-items:center;gap:6px;margin-bottom:6px;">
            <span>${k.icon}</span><span>${esc(k.label)}</span>
          </div>
          <div style="font-size:23px;font-weight:800;margin-bottom:4px;letter-spacing:-0.02em;">${esc(k.value)}</div>
          <div class="stat-text" style="font-size:12px;">${esc(k.sub)}</div>
        </div>`
        )
        .join("")}
    </div>`;

  // 12月坂道寿星日历（基于官方公开资料）
  const decBirthdays = [
    { day: 1, name: "大越 ひなの", group: "乃木坂46 · 6期生" },
    { day: 1, name: "佐藤 愛桜", group: "樱坂46 · 4期生" },
    { day: 7, name: "大田 美月", group: "日向坂46 · 5期生" },
    { day: 17, name: "岡本 姫奈", group: "乃木坂46 · 5期生" },
    { day: 19, name: "幸阪 茉里乃", group: "樱坂46 · 2期生" },
    { day: 22, name: "浅井 恋乃未", group: "樱坂46 · 4期生" },
    { day: 26, name: "片山 紗希", group: "日向坂46 · 5期生" },
    { day: 26, name: "下田 衣珠季", group: "日向坂46 · 5期生" },
    { day: 31, name: "宮地 すみれ", group: "日向坂46 · 4期生" },
  ];
  const todayDay = new Date().getDate();
  const bdayHtml = decBirthdays
    .map((b) => {
      const diff = b.day - todayDay;
      const status =
        diff === 0
          ? `<span class="badge" style="background:#ef4444;color:#fff;">🎉 今天生日</span>`
          : diff > 0
          ? `<span class="badge" style="background:rgba(14,165,233,0.16);color:#0284c7;">还有 ${diff} 天</span>`
          : `<span class="stat-text">已过</span>`;
      return `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 4px;border-bottom:1px solid rgba(128,128,128,0.12);font-size:12.5px;">
          <div><strong>12/${String(b.day).padStart(2, "0")}</strong> · ${esc(b.name)} <span class="stat-text">(${esc(b.group)})</span></div>
          ${status}
        </div>`;
    })
    .join("");

  const maxTagCnt = Math.max(1, ...hashtags.map((h) => h.count || 0));
  const tagColors = ["#0ea5e9", "#8b5cf6", "#ec4899", "#10b981", "#f59e0b", "#6366f1"];
  const hashtagHtml = hashtags
    .map((h, idx) => {
      const size = Math.round(12 + (h.count / maxTagCnt) * 7);
      const col = tagColors[idx % tagColors.length];
      return `<span style="display:inline-flex;align-items:center;gap:4px;padding:4px 10px;border-radius:999px;background:${col}18;color:${col};font-size:${size}px;font-weight:600;">#${esc(h.tag)}<small style="opacity:0.7;font-size:11px;">${h.count}</small></span>`;
    })
    .join("");

  const owlHtml = (list, emoji) =>
    list.length
      ? list
          .map(
            (m, i) => `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 2px;border-bottom:1px solid rgba(128,128,128,0.1);font-size:12.5px;">
            <span>${emoji} <strong>${i + 1}.</strong> <a href="#member/${encodeURIComponent(m.site_id)}/${encodeURIComponent(m.member_id)}" style="color:inherit;text-decoration:none;">${esc(m.name)}</a> <span class="stat-text">${esc(siteLabel(m.site_id))}</span></span>
            <span class="badge">${m.count} 次</span>
          </div>`
          )
          .join("")
      : `<span class="stat-text">暂无数据</span>`;

  const genRows = byGen
    .map((g) => {
      const igPct = g.members > 0 ? Math.round((g.ig_members / g.members) * 100) : 0;
      return `
        <tr style="border-bottom:1px solid rgba(128,128,128,0.14);">
          <td style="padding:8px;font-weight:600;">${esc(siteLabel(g.site_id))} · ${esc(g.generation)}</td>
          <td style="padding:8px;">${g.members} 人</td>
          <td style="padding:8px;">${g.ig_members}/${g.members} (${igPct}%)</td>
          <td style="padding:8px;">${g.blog_posts} 篇</td>
          <td style="padding:8px;">${g.ig_posts} 帖 / ${g.ig_stories} 快拍</td>
        </tr>`;
    })
    .join("");

  const platLabels = { instagram: "IG", tiktok: "TikTok", hinata_msg: "MSG", blog: "博客", x: "X" };
  const kindLabels = { "429": "429 限流", auth_expired: "凭证失效", fallback: "回退镜像", blocked: "风控拦截" };
  const riskPlatTags = Object.entries(risk.by_platform || {})
    .map(([k, v]) => `<span class="badge">${esc(platLabels[k] || k)} ${v} 次</span>`)
    .join(" ");
  const riskKindTags = Object.entries(risk.by_kind || {})
    .map(([k, v]) => `<span class="badge" style="background:rgba(245,158,11,0.16);color:#d97706;">${esc(kindLabels[k] || k)} ${v} 次</span>`)
    .join(" ");
  const riskRecentRows = (risk.recent || [])
    .slice(0, 8)
    .map(
      (ev) => `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid rgba(128,128,128,0.12);font-size:12px;">
        <span style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"><b>[${esc(platLabels[ev.platform] || ev.platform)}]</b> ${esc(kindLabels[ev.kind] || ev.kind)} · ${esc(ev.detail || "")}</span>
        <span class="stat-text" style="flex-shrink:0;">${esc((ev.at || "").slice(5, 16))}</span>
      </div>`
    )
    .join("");
  const riskHtml = `
    <div class="blog-card" style="padding:14px 16px;margin-bottom:14px;border-left:4px solid #f59e0b;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <strong style="font-size:14.5px;">🛡️ 后台风控与限流统计</strong>
          <span class="badge" style="background:rgba(245,158,11,0.18);color:#d97706;">今日 ${risk.today || 0} 次 · 累计 ${risk.total || 0} 次</span>
          ${riskPlatTags} ${riskKindTags}
        </div>
        <button type="button" class="ghost-btn small" id="btnResetRiskStats">清零统计</button>
      </div>
      ${riskRecentRows ? `<div>${riskRecentRows}</div>` : `<div class="stat-text" style="font-size:12.5px;">暂无风控/限流记录，所有平台运行正常。</div>`}
    </div>`;

  root.innerHTML = `
    ${pulseHtml}
    ${kpiHtml}
    ${riskHtml}

    <div class="stats-section-head">
      <h2>🕒 一、时间规律与活跃热力图（日本时间 JST）</h2>
      <span class="stat-text">洞察全站 7×24 作息指纹、黄金发帖高峰与近两周波动趋势</span>
    </div>

    <div class="blog-card" style="padding:16px;margin-bottom:14px;">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:4px;">
        <h3 style="margin:0;font-size:15px;">🔥 7 × 24 星期×小时发帖热力矩阵（JST）</h3>
        <span class="badge">🔥 全站黄金高峰：JST ${String(peakHourObj.hour).padStart(2, "0")}:00 (${peakHourObj.total} 条)</span>
      </div>
      <div id="chartHeatmap7x24" style="width:100%;height:240px;"></div>
    </div>

    <div class="stats-grid-2-1">
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">⏰ 24 小时各平台发帖堆叠分布（JST）</h3>
        <div id="chartHourlyJst" style="width:100%;height:250px;"></div>
      </div>
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">📅 星期活跃度分布（JST）</h3>
        <div id="chartWeekdayJst" style="width:100%;height:250px;"></div>
      </div>
    </div>

    <div class="stats-grid-2-1">
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">📈 近 14 天各平台更新趋势</h3>
        <div id="chartDailyTrend" style="width:100%;height:250px;"></div>
      </div>
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">💾 本地磁盘空间分布</h3>
        <div id="chartStoragePie" style="width:100%;height:250px;"></div>
      </div>
    </div>

    <div class="stats-section-head">
      <h2>🏢 二、团体基因与期别结构对比</h2>
      <span class="stat-text">多维雷达对比四团生态特征与各期别更新贡献</span>
    </div>

    <div class="stats-grid-2">
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">🕸️ 四团多维生态雷达图</h3>
        <div id="chartGroupRadar" style="width:100%;height:310px;"></div>
      </div>
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">🎓 各期别博客与 IG 产出对比</h3>
        <div id="chartGenCompare" style="width:100%;height:310px;"></div>
      </div>
    </div>

    <div class="stats-section-head">
      <h2>🌟 三、成员画像、作息与趣味榜单</h2>
      <span class="stat-text">劳模排行、图王密度、深夜党/早起党、热门话题与寿星日历</span>
    </div>

    <div class="stats-grid-2">
      <div class="blog-card" style="padding:16px;min-width:0;">
        <h3 style="margin:0 0 6px;font-size:15px;">🏆 成员活跃度排行 Top 12</h3>
        <div id="chartTopMembers" style="width:100%;height:320px;"></div>
      </div>
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 10px;font-size:15px;">🔥 近期热门话题标签云（IG + TikTok）</h3>
        <div style="display:flex;flex-wrap:wrap;gap:7px;align-items:center;">
          ${hashtagHtml || `<span class="stat-text">暂无标签数据</span>`}
        </div>
      </div>
    </div>

    <div class="stats-grid-3">
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 10px;font-size:15px;">🌙 深夜发帖党（JST 23:00~04:59）</h3>
        ${owlHtml(nightOwls, "🌙")}
      </div>
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 10px;font-size:15px;">☀️ 早起元气党（JST 06:00~10:59）</h3>
        ${owlHtml(earlyBirds, "☀️")}
      </div>
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 10px;font-size:15px;">📸 高产图王（本地已存原图 Top 8）</h3>
        ${photoKings
          .map(
            (m, i) => `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 2px;border-bottom:1px solid rgba(128,128,128,0.1);font-size:12.5px;">
            <span><strong>${i + 1}.</strong> <a href="#member/${encodeURIComponent(m.site_id)}/${encodeURIComponent(m.member_id)}" style="color:inherit;text-decoration:none;">${esc(m.name_zh || m.name_ja)}</a></span>
            <span class="stat-text">博客 ${m.blog_imgs} · IG ${m.ig_imgs}</span>
          </div>`
          )
          .join("") || `<span class="stat-text">暂无数据</span>`}
      </div>
    </div>

    <div class="stats-grid-2">
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 10px;font-size:15px;">💬 大野 愛実 MSG 发信画像</h3>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px;">
          <div style="padding:10px;border-radius:10px;background:rgba(14,165,233,0.09);">
            <div class="stat-text">日均发信</div>
            <div style="font-size:18px;font-weight:700;">${msgIns.avg_per_day || 0} 条/天</div>
          </div>
          <div style="padding:10px;border-radius:10px;background:rgba(139,92,246,0.09);">
            <div class="stat-text">最爱发信时段</div>
            <div style="font-size:18px;font-weight:700;">JST ${String(msgIns.peak_hour_jst || 0).padStart(2, "0")}:00</div>
          </div>
          <div style="padding:10px;border-radius:10px;background:rgba(16,185,129,0.09);">
            <div class="stat-text">平均文字长度</div>
            <div style="font-size:18px;font-weight:700;">${msgIns.avg_text_len || 0} 字</div>
          </div>
          <div style="padding:10px;border-radius:10px;background:rgba(245,158,11,0.09);">
            <div class="stat-text">覆盖活跃天数</div>
            <div style="font-size:18px;font-weight:700;">${msgIns.active_days || 0} 天</div>
          </div>
        </div>
        <div class="stat-text">类型分布：文字 ${ov.hinata_msg_text || 0} · 图片 ${ov.hinata_msg_picture || 0} · 视频 ${ov.hinata_msg_video || 0}</div>
      </div>
      <div class="blog-card" style="padding:16px;">
        <h3 style="margin:0 0 8px;font-size:15px;">🎂 12 月坂道寿星日历</h3>
        ${bdayHtml}
      </div>
    </div>

    <div class="blog-card" style="padding:16px;overflow-x:auto;">
      <h3 style="margin:0 0 10px;font-size:15px;">📋 各期别明细数据表</h3>
      <table style="width:100%;border-collapse:collapse;font-size:13px;text-align:left;">
        <thead>
          <tr style="border-bottom:1px solid rgba(128,128,128,0.25);color:var(--text-3);">
            <th style="padding:8px;">团体 · 期别</th>
            <th style="padding:8px;">成员数</th>
            <th style="padding:8px;">个人 IG 开设率</th>
            <th style="padding:8px;">博客文章</th>
            <th style="padding:8px;">IG 帖子 / 快拍</th>
          </tr>
        </thead>
        <tbody>${genRows}</tbody>
      </table>
    </div>
  `;

  root.querySelector("#btnResetRiskStats")?.addEventListener("click", async () => {
    try {
      await api("/api/risk-stats/reset", { method: "POST", body: {} });
      toast("已清零风控统计", "ok");
      loadStatsDashboard();
    } catch (err) {
      toast(`清零失败：${err.message}`, "err");
    }
  });

  if (typeof echarts === "undefined") return;
  const isDark = document.documentElement.dataset.theme === "dark";
  const textColor = isDark ? "#cbd5e1" : "#475569";
  const splitColor = isDark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)";

  const initChart = (id, option) => {
    const el = document.getElementById(id);
    if (!el) return;
    const ch = echarts.init(el);
    ch.setOption(option);
    _statsCharts.push(ch);
  };

  // 0) 7x24 JST Heatmap
  const maxHeat = Math.max(1, ...heatmap7x24.map((x) => x[2] || 0));
  initChart("chartHeatmap7x24", {
    tooltip: {
      position: "top",
      formatter: (p) => `${weekday[p.value[1]]?.label || ""} JST ${String(p.value[0]).padStart(2, "0")}:00<br/>共发布 <b>${p.value[2]}</b> 条`,
    },
    grid: { left: 42, right: 16, top: 12, bottom: 28 },
    xAxis: { type: "category", data: Array.from({ length: 24 }, (_, i) => `${i}时`), splitArea: { show: true }, axisLabel: { color: textColor, fontSize: 11 } },
    yAxis: { type: "category", data: weekday.map((w) => w.label), splitArea: { show: true }, axisLabel: { color: textColor, fontSize: 11 } },
    visualMap: {
      min: 0,
      max: maxHeat,
      show: false,
      inRange: { color: isDark ? ["#1e293b", "#0369a1", "#0ea5e9", "#f59e0b", "#ef4444"] : ["#f1f5f9", "#bae6fd", "#38bdf8", "#f59e0b", "#ef4444"] },
    },
    series: [
      {
        type: "heatmap",
        data: heatmap7x24,
        label: { show: false },
        emphasis: { itemStyle: { shadowBlur: 8, shadowColor: "rgba(0,0,0,0.35)" } },
      },
    ],
  });

  // 0.5) Four-group 6D Radar
  const gIds = ["sakurazaka46", "hinatazaka46", "nogizaka46", "bokuao"];
  const gColors = ["#f472b6", "#38bdf8", "#a855f7", "#3b82f6"];
  const maxOf = (fn) => Math.max(1, ...gIds.map((id) => fn(bySite[id] || {})));
  initChart("chartGroupRadar", {
    tooltip: {},
    legend: { bottom: 0, textStyle: { color: textColor, fontSize: 11 } },
    radar: {
      radius: "62%",
      center: ["50%", "46%"],
      axisName: { color: textColor, fontSize: 11 },
      splitLine: { lineStyle: { color: splitColor } },
      indicator: [
        { name: "成员数", max: maxOf((s) => s.members || 0) },
        { name: "IG覆盖", max: maxOf((s) => s.ig_members || 0) },
        { name: "博客", max: maxOf((s) => s.blog_posts || 0) },
        { name: "IG帖", max: maxOf((s) => s.ig_posts || 0) },
        { name: "TikTok", max: maxOf((s) => s.tiktok_videos || 0) },
        { name: "YouTube", max: maxOf((s) => s.youtube_videos || 0) },
      ],
    },
    series: [
      {
        type: "radar",
        data: gIds.map((id, i) => {
          const s = bySite[id] || {};
          return {
            name: siteLabel(id),
            value: [s.members || 0, s.ig_members || 0, s.blog_posts || 0, s.ig_posts || 0, s.tiktok_videos || 0, s.youtube_videos || 0],
            itemStyle: { color: gColors[i] },
            areaStyle: { opacity: 0.14 },
          };
        }),
      },
    ],
  });

  // 1) 24-hour JST stacked bar
  initChart("chartHourlyJst", {
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0, textStyle: { color: textColor, fontSize: 11 } },
    grid: { left: 36, right: 12, top: 34, bottom: 26 },
    xAxis: { type: "category", data: hourly.map((h) => `${h.hour}时`), axisLabel: { color: textColor, fontSize: 11 } },
    yAxis: { type: "value", axisLabel: { color: textColor, fontSize: 11 }, splitLine: { lineStyle: { color: splitColor } } },
    series: [
      { name: "博客", type: "bar", stack: "all", itemStyle: { color: "#ec4899" }, data: hourly.map((h) => h.blog) },
      { name: "IG帖", type: "bar", stack: "all", itemStyle: { color: "#8b5cf6" }, data: hourly.map((h) => h.ig_post) },
      { name: "快拍", type: "bar", stack: "all", itemStyle: { color: "#f59e0b" }, data: hourly.map((h) => h.ig_story) },
      { name: "TikTok", type: "bar", stack: "all", itemStyle: { color: "#06b6d4" }, data: hourly.map((h) => h.tiktok) },
      { name: "MSG", type: "bar", stack: "all", itemStyle: { color: "#0ea5e9", borderRadius: [4, 4, 0, 0] }, data: hourly.map((h) => h.msg) },
    ],
  });

  // 2) Weekday bar
  initChart("chartWeekdayJst", {
    tooltip: { trigger: "axis" },
    grid: { left: 36, right: 12, top: 16, bottom: 26 },
    xAxis: { type: "category", data: weekday.map((w) => w.label), axisLabel: { color: textColor, fontSize: 12 } },
    yAxis: { type: "value", axisLabel: { color: textColor, fontSize: 11 }, splitLine: { lineStyle: { color: splitColor } } },
    series: [
      {
        name: "总更新量",
        type: "bar",
        barWidth: "52%",
        itemStyle: {
          borderRadius: [6, 6, 0, 0],
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "#38bdf8" },
            { offset: 1, color: "#6366f1" },
          ]),
        },
        data: weekday.map((w) => w.total),
      },
    ],
  });

  // 3) 14-day multi-series trend area line
  initChart("chartDailyTrend", {
    tooltip: { trigger: "axis" },
    legend: { top: 0, textStyle: { color: textColor, fontSize: 11 } },
    grid: { left: 36, right: 16, top: 34, bottom: 26 },
    xAxis: { type: "category", boundaryGap: false, data: trend.map((d) => d.date.slice(5)), axisLabel: { color: textColor, fontSize: 11 } },
    yAxis: { type: "value", axisLabel: { color: textColor, fontSize: 11 }, splitLine: { lineStyle: { color: splitColor } } },
    series: [
      { name: "博客", type: "line", smooth: true, areaStyle: { opacity: 0.14 }, itemStyle: { color: "#ec4899" }, data: trend.map((d) => d.blog) },
      { name: "IG帖", type: "line", smooth: true, areaStyle: { opacity: 0.14 }, itemStyle: { color: "#8b5cf6" }, data: trend.map((d) => d.ig_post) },
      { name: "TikTok", type: "line", smooth: true, itemStyle: { color: "#06b6d4" }, data: trend.map((d) => d.tiktok) },
      { name: "MSG", type: "line", smooth: true, itemStyle: { color: "#0ea5e9" }, data: trend.map((d) => d.msg) },
    ],
  });

  // 4) Storage donut chart
  const stItems = (st.breakdown || []).filter((x) => x.bytes > 0);
  initChart("chartStoragePie", {
    tooltip: {
      trigger: "item",
      formatter: (p) => `${p.name}<br/>占用：${formatBytes(p.value)} (${p.percent}%)<br/>文件数：${p.data.files}`,
    },
    legend: { bottom: 0, textStyle: { color: textColor, fontSize: 11 } },
    series: [
      {
        type: "pie",
        radius: ["42%", "70%"],
        center: ["50%", "44%"],
        itemStyle: { borderRadius: 6, borderColor: isDark ? "#1e293b" : "#fff", borderWidth: 2 },
        label: { show: false },
        data: stItems.map((x) => ({ name: x.label, value: x.bytes, files: x.files })),
      },
    ],
  });

  // 5) Top 12 active members horizontal stacked bar
  const top12 = topMembers.slice(0, 12).reverse();
  initChart("chartTopMembers", {
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0, textStyle: { color: textColor, fontSize: 11 } },
    grid: { left: 78, right: 16, top: 30, bottom: 20 },
    xAxis: { type: "value", axisLabel: { color: textColor, fontSize: 11 }, splitLine: { lineStyle: { color: splitColor } } },
    yAxis: { type: "category", data: top12.map((m) => m.name_zh || m.name_ja), axisLabel: { color: textColor, fontSize: 11 } },
    series: [
      { name: "博客", type: "bar", stack: "m", itemStyle: { color: "#ec4899" }, data: top12.map((m) => m.blog_count) },
      { name: "IG帖", type: "bar", stack: "m", itemStyle: { color: "#8b5cf6" }, data: top12.map((m) => m.ig_post_count) },
      { name: "快拍", type: "bar", stack: "m", itemStyle: { color: "#f59e0b", borderRadius: [0, 4, 4, 0] }, data: top12.map((m) => m.ig_story_count) },
    ],
  });

  // 6) Generation grouped bar
  const genFiltered = byGen.filter((g) => g.generation !== "官方吉祥物");
  initChart("chartGenCompare", {
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0, textStyle: { color: textColor, fontSize: 11 } },
    grid: { left: 40, right: 12, top: 30, bottom: 52 },
    xAxis: {
      type: "category",
      data: genFiltered.map((g) => `${siteLabel(g.site_id).slice(0, 2)}${g.generation.replace("生", "")}`),
      axisLabel: { color: textColor, fontSize: 11, rotate: 30 },
    },
    yAxis: { type: "value", axisLabel: { color: textColor, fontSize: 11 }, splitLine: { lineStyle: { color: splitColor } } },
    series: [
      { name: "博客", type: "bar", itemStyle: { color: "#ec4899", borderRadius: [4, 4, 0, 0] }, data: genFiltered.map((g) => g.blog_posts) },
      { name: "IG帖", type: "bar", itemStyle: { color: "#8b5cf6", borderRadius: [4, 4, 0, 0] }, data: genFiltered.map((g) => g.ig_posts) },
    ],
  });
}

$("#btnRefreshStats")?.addEventListener("click", () => loadStatsDashboard().catch(() => {}));

// ---- Instagram Session Auth UI ----
function renderIgAuthStatus(st) {
  const badge = $("#igAuthStatusBadge");
  if (!badge) return;
  if (!st || !st.logged_in) {
    badge.textContent = "⚪ 镜像模式";
    badge.title = "未登录个人 IG（当前走第三方镜像源），点击「🔑 IG 凭证」登录后可开启高速直连";
  } else if (st.expired) {
    badge.textContent = "🔴 凭证失效";
    badge.title = "IG 登录凭证已失效（当前自动兜底镜像源），点击「🔑 IG 凭证」重新登录";
  } else {
    badge.textContent = "🟢 高速直连";
    badge.title = `已登录 IG 账号（${st.updated_at || "有效"}），优先高速直连，异常自动兜底镜像源`;
  }
}

async function loadIgAuthStatus() {
  try {
    const st = await api("/api/ig/auth/status");
    renderIgAuthStatus(st);
  } catch {}
}

$("#btnIgLoginAuth")?.addEventListener("click", async (e) => {
  const b = e.currentTarget;
  b.disabled = true;
  b.textContent = "登录中...";
  toast("正在打开 Instagram 登录窗口，请在弹出浏览器中完成登录（需保持代理开启）...");
  try {
    const res = await api("/api/ig/auth/login", { method: "POST", body: { timeout: 300 } });
    toast(res.message || "IG 登录成功，已启用高速直连模式", "ok");
    await loadIgAuthStatus();
  } catch (err) {
    toast(`IG 登录失败：${err.message}`, "err");
  } finally {
    b.disabled = false;
    b.textContent = "🔑 IG 凭证";
  }
});

// ---- TikTok Per-Member & Global Auto HD Download UI ----
function renderTkAutoDlBadge(mode, memberCount) {
  const badge = $("#tkAutoDlBadge");
  const seg = $("#tkAutoDlModeSeg");
  if (seg) {
    seg.querySelectorAll("[data-mode]").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
  }
  if (!badge) return;
  const parts = [];
  if (mode === "all") parts.push("全部自动HD");
  else if (mode === "starred_only") parts.push("星标自动HD");
  if (memberCount > 0) parts.push(`指定${memberCount}人`);
  badge.textContent = parts.length ? `⚡ ${parts.join(" + ")}` : "";
}

async function loadTkAutoDlMembers() {
  const listEl = $("#tkAutoDlList");
  const mode = state.config?.tiktok?.auto_download_mode || "none";
  try {
    const res = await api("/api/tiktok/auto-download-members");
    const members = res.members || [];
    renderTkAutoDlBadge(mode, members.length);
    if (!listEl) return;
    if (!members.length) {
      listEl.innerHTML = `<span class="stat-text">暂无指定自动下载成员。添加后，后台监控到包含该成员标签的新 TikTok 视频会自动下载 HD 原视频到本地。</span>`;
      return;
    }
    listEl.innerHTML = members
      .map(
        (m) => `
        <span class="chip" style="display:inline-flex;align-items:center;gap:6px;">
          <span>${esc(m.name_zh || m.name_ja)} <small style="opacity:0.7;">(${esc(siteLabel(m.site_id))})</small></span>
          <button type="button" class="ghost-btn small tk-autodl-del-btn" data-key="${esc(m.member_key)}" title="移除" style="padding:0 5px;min-height:auto;line-height:1.2;">✕</button>
        </span>`
      )
      .join("");
    listEl.querySelectorAll(".tk-autodl-del-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.dataset.key || "";
        if (!key) return;
        try {
          await api("/api/tiktok/auto-download-members/remove", { method: "POST", body: { member_key: key } });
          toast("已移除自动下载成员", "ok");
          await loadTkAutoDlMembers();
        } catch (err) {
          toast(`移除失败：${err.message}`, "err");
        }
      });
    });
  } catch (err) {
    listEl.innerHTML = `<span class="stat-text">加载失败：${esc(err.message)}</span>`;
  }
}

async function submitTkAutoDlMember() {
  const input = $("#tkAutoDlInput");
  const query = (input?.value || "").trim();
  if (!query) {
    toast("请输入成员中文名或简称", "err");
    return;
  }
  const btn = $("#btnTkAutoDlAdd");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/tiktok/auto-download-members", { method: "POST", body: { query } });
    if (input) input.value = "";
    toast(`已添加「${res.member?.name_zh || query}」到 TikTok 自动下载 HD 列表`, "ok");
    await loadTkAutoDlMembers();
  } catch (err) {
    toast(`添加失败：${err.message}`, "err");
  } finally {
    if (btn) btn.disabled = false;
  }
}

$("#btnTkAutoDlManage")?.addEventListener("click", () => {
  const panel = $("#tkAutoDlPanel");
  if (!panel) return;
  const willShow = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !willShow);
  if (willShow) loadTkAutoDlMembers();
});
$("#btnTkAutoDlAdd")?.addEventListener("click", submitTkAutoDlMember);
$("#tkAutoDlInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    submitTkAutoDlMember();
  }
});

$("#tkAutoDlModeSeg")?.querySelectorAll("[data-mode]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const mode = btn.dataset.mode || "none";
    try {
      const updated = await api("/api/config", {
        method: "POST",
        body: { tiktok: { auto_download_mode: mode } },
      });
      if (updated?.config) state.config = updated.config;
      else if (state.config?.tiktok) state.config.tiktok.auto_download_mode = mode;
      const modeName = mode === "all" ? "全部新视频" : mode === "starred_only" ? "仅星标成员" : "关闭";
      toast(`TikTok 全局自动下载 HD 已设为：${modeName}`, "ok");
      await loadTkAutoDlMembers();
    } catch (err) {
      toast(`保存失败：${err.message}`, "err");
    }
  });
});

if (typeof es !== "undefined" && es) {
  es.addEventListener("ig_refresh_progress", (e) => {
    try {
      const ev = JSON.parse(e.data);
      const b = $("#btnCheckNow");
      if (b && b.disabled && state.tab === "instagram") {
        const label = b.querySelector(".hide-sm") || b;
        const shortName = (ev.name || "").slice(0, 6);
        label.textContent = `IG ${ev.done}/${ev.total} ${shortName}`;
      }
    } catch {}
  });
}

// ---- TikTok Session Auth UI ----
function renderTkAuthStatus(st) {
  const badge = $("#tkAuthStatusBadge");
  if (!badge) return;
  if (!st || !st.logged_in) {
    badge.textContent = "⚪ 镜像模式";
    badge.title = "未登录 TikTok（当前走第三方中转源，存在同步延迟）；点击「🔑 凭证」登录后启用官网实时直连";
  } else if (st.expired) {
    badge.textContent = "🔴 凭证失效";
    badge.title = "TikTok 登录态失效（当前自动兜底镜像源），点击「🔑 凭证」重新登录";
  } else {
    badge.textContent = "🟢 官网直连";
    badge.title = `已登录 TikTok（${st.updated_at || "有效"}），优先实时抓取官网最新视频，异常自动兜底镜像源`;
  }
}

async function loadTkAuthStatus() {
  try {
    const st = await api("/api/tiktok/auth/status");
    renderTkAuthStatus(st);
  } catch {}
}

$("#btnTkLoginAuth")?.addEventListener("click", async (e) => {
  const b = e.currentTarget;
  b.disabled = true;
  b.textContent = "登录中...";
  toast("正在打开 TikTok 登录窗口，请在弹出浏览器中完成登录（需保持代理开启）...");
  try {
    const res = await api("/api/tiktok/auth/login", { method: "POST", body: { timeout: 300 } });
    toast(res.message || "TikTok 登录成功，已启用官网实时直连", "ok");
    await loadTkAuthStatus();
  } catch (err) {
    toast(`TikTok 登录失败：${err.message}`, "err");
  } finally {
    b.disabled = false;
    b.textContent = "🔑 凭证";
  }
});

// ---- Unified Platform Auth Credentials Overview (Settings Tab) ----
async function loadAuthOverview() {
  const grid = $("#authOverviewGrid");
  if (!grid) return;
  try {
    const [hm, ig, tk] = await Promise.all([
      api("/api/hinata-msg/status").catch(() => ({})),
      api("/api/ig/auth/status").catch(() => ({})),
      api("/api/tiktok/auth/status").catch(() => ({})),
    ]);
    renderHinataAuthStatus(hm);
    renderIgAuthStatus(ig);
    renderTkAuthStatus(tk);

    const items = [
      {
        key: "hm",
        icon: "💬",
        title: "日向坂46 Message",
        desc: "大野 愛実 文字/原图/原视频抓取（支持自动静默续期）",
        st: hm,
        loginEp: "/api/hinata-msg/login",
        logoutEp: "",
      },
      {
        key: "ig",
        icon: "📷",
        title: "Instagram 凭证",
        desc: "高速直连 + ❤️ 我的关注流（异常自动兜底镜像源）",
        st: ig,
        loginEp: "/api/ig/auth/login",
        logoutEp: "/api/ig/auth/logout",
      },
      {
        key: "tk",
        icon: "🎬",
        title: "TikTok 凭证",
        desc: "四团官方 TikTok 官网实时直连（异常自动兜底镜像源）",
        st: tk,
        loginEp: "/api/tiktok/auth/login",
        logoutEp: "/api/tiktok/auth/logout",
      },
    ];

    grid.innerHTML = items
      .map((it) => {
        const st = it.st || {};
        const badge = !st.logged_in
          ? `<span class="badge" style="background:rgba(148,163,184,0.18);color:var(--text-2);">⚪ 未登录</span>`
          : st.expired
          ? `<span class="badge" style="background:rgba(239,68,68,0.18);color:#dc2626;">🔴 已失效</span>`
          : `<span class="badge" style="background:rgba(34,197,94,0.18);color:#16a34a;">🟢 有效</span>`;
        const tsLine = st.updated_at ? `最近更新：${esc(st.updated_at)}` : "尚未保存本地会话凭证";
        return `
          <div style="padding:12px 14px;border-radius:12px;border:1px solid var(--border);background:var(--bg-soft);display:flex;flex-direction:column;justify-content:space-between;gap:10px;">
            <div>
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;">
                <strong style="font-size:14px;">${it.icon} ${esc(it.title)}</strong>
                ${badge}
              </div>
              <div class="stat-text" style="font-size:12px;margin-bottom:4px;">${esc(it.desc)}</div>
              <div class="stat-text" style="font-size:11.5px;">${tsLine}</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="primary-btn small auth-ov-login" data-ep="${it.loginEp}" data-title="${esc(it.title)}">🔑 ${st.logged_in ? "重新登录" : "立即登录"}</button>
              ${st.logged_in && it.logoutEp ? `<button type="button" class="ghost-btn small auth-ov-logout" data-ep="${it.logoutEp}" data-title="${esc(it.title)}">清除凭证</button>` : ""}
            </div>
          </div>`;
      })
      .join("");

    grid.querySelectorAll(".auth-ov-login").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ep = btn.dataset.ep;
        const title = btn.dataset.title;
        btn.disabled = true;
        btn.textContent = "登录中...";
        toast(`正在打开 ${title} 登录窗口，请在弹出浏览器中完成登录...`);
        try {
          const res = await api(ep, { method: "POST", body: { timeout: 300 } });
          toast(res.message || `${title} 登录成功`, "ok");
          await loadAuthOverview();
        } catch (err) {
          toast(`${title} 登录失败：${err.message}`, "err");
          await loadAuthOverview();
        }
      });
    });

    grid.querySelectorAll(".auth-ov-logout").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ep = btn.dataset.ep;
        const title = btn.dataset.title;
        try {
          await api(ep, { method: "POST", body: {} });
          toast(`已清除 ${title}`, "ok");
          await loadAuthOverview();
        } catch (err) {
          toast(`清除失败：${err.message}`, "err");
        }
      });
    });
  } catch (err) {
    grid.innerHTML = `<span class="stat-text">加载凭证状态失败：${esc(err.message)}</span>`;
  }
}

$("#btnRefreshAuthOverview")?.addEventListener("click", () => loadAuthOverview().catch(() => {}));

// ---- Official Live & Event Schedule Tab ----
const _schedState = {
  site: "",
  cat: "PRIMARY",
  events: [],
  today: new Date().toISOString().slice(0, 10),
  syncedAt: "",
  fcInstance: null,
};

let _fcPromise = null;
function ensureFullCalendarLoaded() {
  if (typeof FullCalendar !== "undefined") return Promise.resolve();
  if (_fcPromise) return _fcPromise;
  _fcPromise = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "/static/fullcalendar.min.js";
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => {
      _fcPromise = null;
      reject(new Error("FullCalendar 加载失败"));
    };
    document.head.appendChild(s);
  });
  return _fcPromise;
}

const _SCHED_PRIMARY_CATS = new Set(["LIVE", "EVENT"]);
const _SCHED_CAT_META = {
  LIVE: { label: "🎤 LIVE", primary: true },
  EVENT: { label: "🤝 活动", primary: true },
  TV: { label: "📺 TV", primary: false },
  RADIO: { label: "📻 广播", primary: false },
  MAGAZINE: { label: "📖 杂志", primary: false },
  RELEASE: { label: "💿 发行", primary: false },
  BIRTHDAY: { label: "🎂 生日", primary: false },
  WEB: { label: "🌐 WEB", primary: false },
  OTHER: { label: "📌 通告", primary: false },
};
const _SCHED_SITE_COLORS = {
  sakurazaka46: { bg: "#e8799c", softBg: "rgba(232,121,156,0.18)", softText: "#be185d" },
  hinatazaka46: { bg: "#0ea5e9", softBg: "rgba(14,165,233,0.16)", softText: "#0369a1" },
  nogizaka46: { bg: "#8b5cf6", softBg: "rgba(139,92,246,0.16)", softText: "#6d28d9" },
  bokuao: { bg: "#2563eb", softBg: "rgba(37,99,235,0.16)", softText: "#1d4ed8" },
};

function _schedCountdownBadge(eventDate, todayStr) {
  const t0 = new Date(`${todayStr}T00:00:00`);
  const t1 = new Date(`${eventDate}T00:00:00`);
  const diff = Math.round((t1 - t0) / 86400000);
  if (diff === 0) return `<span class="sched-countdown today">🔥 今天开演</span>`;
  if (diff === 1) return `<span class="sched-countdown today">⚡ 明天</span>`;
  if (diff > 1) return `<span class="sched-countdown">还有 ${diff} 天</span>`;
  return `<span class="sched-countdown past">已结束 (${Math.abs(diff)} 天前)</span>`;
}

function openScheduleEventModal(ev) {
  if (!ev || !$("#modalTitle") || !$("#postModal")) return;
  const c = (ev.category || "LIVE").toUpperCase();
  const meta = _SCHED_CAT_META[c] || _SCHED_CAT_META.OTHER;
  const timeStr = [ev.open_time ? `開場 ${ev.open_time}` : "", ev.start_time ? `開演 ${ev.start_time}` : ""].filter(Boolean).join(" / ");
  $("#modalTitle").textContent = ev.title || "活动详情";
  $("#modalMeta").innerHTML = `${siteBadge(ev.site_id)} <span class="badge">${esc(meta.label)}</span> ${_schedCountdownBadge(ev.event_date, _schedState.today)} · 📅 ${esc(ev.event_date)} (${esc(ev.weekday || "")})`;
  $("#modalBody").innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;padding:6px 0;">
      ${ev.venue ? `<div><strong>📍 会场：</strong>${esc(ev.area ? `${ev.area} · ` : "")}${esc(ev.venue)}</div>` : ""}
      ${timeStr ? `<div><strong>🕒 时间：</strong>${esc(timeStr)}</div>` : ""}
      ${ev.url ? `<div style="margin-top:6px;"><a class="primary-btn" href="${safeHref(ev.url)}" target="_blank" rel="noopener">🔗 打开官网活动页面</a></div>` : ""}
    </div>`;
  $("#postModal").classList.remove("hidden");
}

function renderLiveSchedule() {
  const hero = $("#schedHeroWrap");
  const calEl = $("#schedCalendarRoot");
  const sum = $("#schedSummaryBar");
  if (!hero || !calEl) return;
  const allEvents = _schedState.events || [];
  const todayStr = _schedState.today || new Date().toISOString().slice(0, 10);

  const catMode = _schedState.cat || "PRIMARY";
  const events = allEvents.filter((ev) => {
    const c = (ev.category || "LIVE").toUpperCase();
    if (catMode === "PRIMARY") return _SCHED_PRIMARY_CATS.has(c);
    if (catMode === "ALL") return true;
    return c === catMode;
  });

  if (sum) {
    const upPrimary = allEvents.filter((e) => e.event_date >= todayStr && _SCHED_PRIMARY_CATS.has((e.category || "").toUpperCase())).length;
    const upSec = allEvents.filter((e) => e.event_date >= todayStr && !_SCHED_PRIMARY_CATS.has((e.category || "").toUpperCase())).length;
    sum.textContent = `当前筛选共 ${events.length} 条日程（即将举行：Live/活动 ${upPrimary} 场 · 通告 ${upSec} 条）${_schedState.syncedAt ? ` · 上次官网同步：${_schedState.syncedAt}` : ""}`;
  }

  // Deduplicate upcoming hero cards by (site_id + title) so multi-day tours show date range cleanly
  const groupedUpcoming = [];
  const seenTour = new Map();
  allEvents
    .filter((e) => e.event_date >= todayStr && _SCHED_PRIMARY_CATS.has((e.category || "").toUpperCase()))
    .forEach((ev) => {
      const k = `${ev.site_id}:${ev.title}`;
      if (!seenTour.has(k)) {
        const entry = { ...ev, end_date: ev.event_date, count: 1 };
        seenTour.set(k, entry);
        groupedUpcoming.push(entry);
      } else {
        const entry = seenTour.get(k);
        if (ev.event_date > entry.end_date) entry.end_date = ev.event_date;
        entry.count += 1;
      }
    });

  hero.innerHTML = groupedUpcoming.slice(0, 4)
    .map((ev) => {
      const dateRange = ev.end_date !== ev.event_date ? `${ev.event_date} ~ ${ev.end_date.slice(5)} (${ev.count} 场)` : `${ev.event_date} (${ev.weekday || ""})`;
      const timeStr = [ev.open_time ? `開場 ${ev.open_time}` : "", ev.start_time ? `開演 ${ev.start_time}` : ""].filter(Boolean).join(" / ");
      return `<div class="sched-hero-card site-${esc(ev.site_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
          <div style="display:flex;gap:5px;align-items:center;">${siteBadge(ev.site_id)}<span class="badge">${esc(ev.category || "LIVE")}</span></div>
          ${_schedCountdownBadge(ev.event_date, todayStr)}
        </div>
        <div style="font-size:14.5px;font-weight:700;line-height:1.35;">${esc(ev.title)}</div>
        <div class="stat-text" style="font-size:12.5px;">📅 ${esc(dateRange)}${timeStr ? ` · 🕒 ${esc(timeStr)}` : ""}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:auto;padding-top:4px;">
          <span class="stat-text" style="font-size:12px;">${ev.venue ? `📍 ${esc(ev.area ? `${ev.area} · ` : "")}${esc(ev.venue)}` : ""}</span>
          ${ev.url ? `<a class="ghost-btn small" href="${safeHref(ev.url)}" target="_blank" rel="noopener">官网</a>` : ""}
        </div>
      </div>`;
    })
    .join("");

  if (typeof FullCalendar === "undefined") {
    calEl.innerHTML = `<div class="empty-state">日历组件加载中...</div>`;
    return;
  }

  const fcEvents = events.map((ev) => {
    const c = (ev.category || "LIVE").toUpperCase();
    const isPrim = _SCHED_PRIMARY_CATS.has(c);
    const col = _SCHED_SITE_COLORS[ev.site_id] || _SCHED_SITE_COLORS.sakurazaka46;
    const prefix = isPrim ? `${siteLabel(ev.site_id).slice(0, 2)}` : `${(_SCHED_CAT_META[c] || _SCHED_CAT_META.OTHER).label.split(" ")[0]} ${siteLabel(ev.site_id).slice(0, 2)}`;
    const isDark = document.documentElement.dataset.theme === "dark";
    return {
      id: ev.event_id,
      title: `[${prefix}] ${ev.title}`,
      start: ev.start_time ? `${ev.event_date}T${ev.start_time}:00` : ev.event_date,
      allDay: !ev.start_time,
      backgroundColor: isPrim ? col.bg : col.softBg,
      borderColor: isPrim ? col.bg : "transparent",
      textColor: isPrim ? "#ffffff" : isDark ? "#e2e8f0" : col.softText,
      classNames: isPrim ? ["is-primary-ev"] : ["is-secondary-ev"],
      extendedProps: { rawEvent: ev },
    };
  });

  if (_schedState.fcInstance) {
    _schedState.fcInstance.removeAllEvents();
    _schedState.fcInstance.addEventSource(fcEvents);
    _schedState.fcInstance.updateSize();
    return;
  }

  const isMobile = window.innerWidth < 720;
  const fc = new FullCalendar.Calendar(calEl, {
    initialView: isMobile ? "listMonth" : "dayGridMonth",
    locale: "zh-cn",
    firstDay: 1,
    height: "auto",
    eventDisplay: "block",
    dayMaxEvents: 4,
    moreLinkText: (n) => `+${n} 项`,
    noEventsText: "当前月份暂无匹配的日程",
    buttonText: { today: "今天", month: "月历", week: "周", list: "日程列表" },
    headerToolbar: {
      left: "prev,next today",
      center: "title",
      right: "dayGridMonth,dayGridWeek,listMonth",
    },
    events: fcEvents,
    eventTimeFormat: { hour: "2-digit", minute: "2-digit", hour12: false },
    eventContent: (arg) => {
      const ev = arg.event.extendedProps?.rawEvent;
      if (!ev) return true;
      if (arg.view.type.startsWith("list")) {
        const venue = ev.venue ? ` · 📍 ${ev.area ? ev.area + " " : ""}${ev.venue}` : "";
        return { html: `<span><strong>${esc(arg.event.title)}</strong><span class="stat-text" style="margin-left:6px;font-size:12px;">${esc(venue)}</span></span>` };
      }
      const tm = arg.timeText ? `<span style="opacity:0.9;margin-right:3px;">${esc(arg.timeText)}</span>` : "";
      return { html: `<div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${tm}${esc(arg.event.title)}</div>` };
    },
    eventClick: (info) => {
      info.jsEvent.preventDefault();
      openScheduleEventModal(info.event.extendedProps?.rawEvent);
    },
  });
  fc.render();
  _schedState.fcInstance = fc;
}

async function loadLiveSchedule() {
  const calEl = $("#schedCalendarRoot");
  if (calEl && !_schedState.events.length) {
    calEl.innerHTML = `<div class="empty-state">正在加载日历组件与官网日程...</div>`;
  }
  const qs = new URLSearchParams({ include_past: "1" });
  if (_schedState.site) qs.set("site_id", _schedState.site);
  const [data] = await Promise.all([
    api(`/api/live-events?${qs.toString()}`),
    ensureFullCalendarLoaded().catch(() => {}),
  ]);
  _schedState.events = data.events || [];
  _schedState.today = data.today || _schedState.today;
  _schedState.syncedAt = data.synced_at || "";
  renderLiveSchedule();
}

async function syncLiveSchedule() {
  const btn = $("#btnSyncSchedule");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "同步官网中...";
  }
  try {
    const res = await api("/api/live-events/sync", {
      method: "POST",
      body: { site_id: _schedState.site || null },
    });
    const errs = Array.isArray(res.errors) ? res.errors.filter(Boolean) : [];
    if (errs.length) {
      toast(`已同步 ${res.count || 0} 条日程，部分站点提示：${errs.join("；")}`, "err");
    } else {
      toast(`官网日程同步完成：共收录 ${res.count || 0} 场 Live/通告`, "ok");
    }
    await loadLiveSchedule();
  } catch (err) {
    toast(`同步日程失败：${err.message}`, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🔄 同步官网日程";
    }
  }
}

$("#btnSyncSchedule")?.addEventListener("click", syncLiveSchedule);
$("#schedSiteFilters")?.querySelectorAll("[data-site]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#schedSiteFilters").querySelectorAll("[data-site]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    _schedState.site = btn.dataset.site || "";
    loadLiveSchedule().catch(() => {});
  });
});
$("#schedCatFilters")?.querySelectorAll("[data-cat]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("#schedCatFilters").querySelectorAll("[data-cat]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    _schedState.cat = btn.dataset.cat || "PRIMARY";
    renderLiveSchedule();
  });
});
