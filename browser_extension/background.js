if (typeof importScripts === "function") importScripts("download_links.js");

const DEFAULT_PORT = 16888;

const VIDEO_HOSTS = [
  "youtube.com",
  "youtu.be",
  "youtube-nocookie.com",
  "facebook.com",
  "fb.watch",
  "tiktok.com",
  "vimeo.com",
  "bilibili.com",
  "dailymotion.com",
  "dai.ly",
  "twitch.tv",
  "x.com",
  "twitter.com",
  "instagram.com",
  "soundcloud.com",
  "reddit.com",
  "v.redd.it",
  "vk.com",
  "ok.ru",
  "streamable.com"
];

const AD_MEDIA_DOMAINS = [
  "doubleclick.net",
  "googlesyndication.com",
  "imasdk.googleapis.com",
  "taboola.com",
  "outbrain.com",
  "adnxs.com",
  "rubiconproject.com",
  "pubmatic.com",
  "adsrvr.org",
  "criteo.com",
  "moatads.com",
  "innovid.com",
  "spotxchange.com"
];

const MEDIA_EXT_RE = /\.(mp4|webm|mkv|mov|m4v|flv|mp3|m4a|flac|ogg|aac|wav|m3u8|mpd)(?:$|[?#])/i;
const CHUNK_IGNORE_RE = /\.(ts|m4s|key|vtt|srt)(?:$|[?#])/i;

const tabMedia = new Map();
const tabUrls = new Map();
const tabActiveVideo = new Map();
const hiddenHosts = new Set();
let lastAltBypassMs = 0;

async function getConfig() {
  return chrome.storage.local.get({
    ...downloadConfigDefaults,
    port: DEFAULT_PORT,
    showVideoPanel: true
  });
}

const OFFICE_RULE_ID = 1;
const OFFICE_URL = "https://c2rsetup.officeapps.live.com/c2r/download.aspx";
let officeRuleUpdate = Promise.resolve();
const officeBypassTimers = new Map();

async function bypassOfficeRedirect(tabId) {
  if (!chrome.declarativeNetRequest || !Number.isInteger(tabId) || tabId < 0) return;
  const id = tabId + 100000;
  const previous = officeBypassTimers.get(tabId);
  if (previous) clearTimeout(previous);
  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds: [id],
    addRules: [{
      id,
      priority: 2,
      action: { type: "allow" },
      condition: {
        urlFilter: "|https://c2rsetup.officeapps.live.com/c2r/download.aspx",
        resourceTypes: ["main_frame"],
        tabIds: [tabId]
      }
    }]
  });
  officeBypassTimers.set(tabId, setTimeout(() => {
    officeBypassTimers.delete(tabId);
    chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds: [id] }).catch(() => {});
  }, 2500));
}

function updateOfficeRedirectRule() {
  if (!chrome.declarativeNetRequest) return Promise.resolve();
  officeRuleUpdate = officeRuleUpdate.catch(() => {}).then(async () => {
    const cfg = await getConfig();
    const enabled = cfg.autoIntercept &&
      (!cfg.filterByExt || matchesExtensionFilter(OFFICE_URL, "installer.exe", cfg.extensions));
    const addRules = enabled ? [{
      id: OFFICE_RULE_ID,
      priority: 1,
      action: {
        type: "redirect",
        redirect: { regexSubstitution: chrome.runtime.getURL("office_handoff.html") + "\\1" }
      },
      condition: {
        regexFilter: "^https://c2rsetup\\.officeapps\\.live\\.com/c2r/download\\.aspx(\\?.*)?$",
        isUrlFilterCaseSensitive: false,
        requestMethods: ["get"],
        resourceTypes: ["main_frame"]
      }
    }] : [];
    await chrome.declarativeNetRequest.updateDynamicRules({ removeRuleIds: [OFFICE_RULE_ID], addRules });
  });
  return officeRuleUpdate;
}

if (typeof chrome !== "undefined" && chrome.declarativeNetRequest && chrome.storage) {
  updateOfficeRedirectRule().catch((error) => console.error("Office redirect setup failed", error));
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && ["autoIntercept", "filterByExt", "extensions"].some((key) => key in changes)) {
      updateOfficeRedirectRule().catch((error) => console.error("Office redirect update failed", error));
    }
  });
}

function isVideoSiteUrl(rawUrl) {
  try {
    const host = new URL(rawUrl).hostname.toLowerCase();
    return VIDEO_HOSTS.some((d) => host === d || host.endsWith("." + d));
  } catch {
    return false;
  }
}

function normalizePageUrl(rawUrl) {
  if (!rawUrl) return "";
  try {
    const u = new URL(rawUrl);
    return `${u.origin}${u.pathname}${u.search}`;
  } catch {
    return String(rawUrl).trim();
  }
}

function isAdMediaUrl(rawUrl) {
  try {
    const host = new URL(rawUrl).hostname.toLowerCase();
    if (AD_MEDIA_DOMAINS.some((d) => host === d || host.endsWith("." + d))) {
      return true;
    }
    if (
      /^(?:googleads|pagead2|adservice\.google)\./i.test(host) ||
      host.includes(".adservice.google.")
    ) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

function extractFacebookVideoUrl(rawUrl) {
  try {
    const u = new URL(rawUrl);
    if (!u.hostname.toLowerCase().includes("fbcdn.net")) return "";
    const efg = u.searchParams.get("efg");
    if (!efg) return "";
    const b64 = efg.replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const jsonStr = atob(padded);
    const obj = JSON.parse(jsonStr);
    if (obj && obj.video_id) {
      return `https://www.facebook.com/watch/?v=${obj.video_id}`;
    }
  } catch {
    // ignore decode errors
  }
  return "";
}

function canonicalizeMediaUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return "";
  const fb = extractFacebookVideoUrl(s);
  if (fb) return fb;
  try {
    const u = new URL(s);
    const host = u.hostname.toLowerCase();
    if (
      host === "youtube.com" ||
      host.endsWith(".youtube.com") ||
      host === "youtube-nocookie.com" ||
      host.endsWith(".youtube-nocookie.com")
    ) {
      if (u.pathname === "/watch") {
        const v = u.searchParams.get("v") || "";
        if (/^[A-Za-z0-9_-]{11}$/.test(v)) {
          return `https://www.youtube.com/watch?v=${v}`;
        }
      }
      const embedMatch = /^\/(?:embed|live)\/([A-Za-z0-9_-]{11})/.exec(u.pathname);
      if (embedMatch) {
        return `https://www.youtube.com/watch?v=${embedMatch[1]}`;
      }
      const shortsMatch = /^\/shorts\/([A-Za-z0-9_-]{11})/.exec(u.pathname);
      if (shortsMatch) {
        return `https://www.youtube.com/shorts/${shortsMatch[1]}`;
      }
    } else if (host === "youtu.be" || host.endsWith(".youtu.be")) {
      const id = u.pathname.split("/").filter(Boolean)[0] || "";
      if (/^[A-Za-z0-9_-]{11}$/.test(id)) {
        return `https://www.youtube.com/watch?v=${id}`;
      }
    }
  } catch {
    // ignore invalid URL
  }
  return s;
}

function extractVideoId(rawUrl) {
  const canonical = canonicalizeMediaUrl(rawUrl);
  if (!canonical) return "";
  try {
    const u = new URL(canonical);
    const host = u.hostname.toLowerCase();
    if (
      host.includes("youtube.com") ||
      host.includes("youtu.be") ||
      host.includes("youtube-nocookie.com")
    ) {
      const v = u.searchParams.get("v") || "";
      if (/^[A-Za-z0-9_-]{11}$/.test(v)) return v;
      const m = /^\/(?:shorts|embed|live)\/([A-Za-z0-9_-]{11})/.exec(u.pathname);
      if (m) return m[1];
    }
    if (host.includes("facebook.com") || host.includes("fb.watch")) {
      let m = /\/videos\/(?:pcb\.\d+\/)?(\d{6,25})/i.exec(u.pathname);
      if (m) return m[1];
      m = /\/reel\/(\d{6,25})/i.exec(u.pathname);
      if (m) return m[1];
      const v = u.searchParams.get("v") || "";
      if (/^\d{6,25}$/.test(v)) return v;
    }
    if (host.includes("tiktok.com")) {
      const m = /\/video\/(\d+)/i.exec(u.pathname);
      if (m) return m[1];
    }
    if (host.includes("instagram.com")) {
      const m = /\/(?:reel|p|tv)\/([^/?#]+)/i.exec(u.pathname);
      if (m) return m[1];
    }
    if (host === "x.com" || host.endsWith(".x.com") || host.includes("twitter.com")) {
      const m = /\/status\/(\d+)/i.exec(u.pathname);
      if (m) return m[1];
    }
    if (host.includes("reddit.com")) {
      const m = /\/comments\/([^/?#]+)/i.exec(u.pathname);
      if (m) return m[1];
    }
  } catch {
    // ignore
  }
  return "";
}

async function isBridgeAlive(port) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 500);
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/health`, {
      method: "GET",
      signal: controller.signal
    });
    if (!resp.ok) return false;
    const json = await resp.json();
    return Boolean(json && json.ok);
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

async function getCookiesForUrl(targetUrl, pageUrl = "") {
  if (!chrome.cookies || !chrome.cookies.getAll) return "";
  const cookieMap = new Map();
  const urls = [targetUrl, pageUrl].filter((u) => u && /^https?:\/\//i.test(u));
  for (const u of urls) {
    try {
      const list = await chrome.cookies.getAll({ url: u });
      for (const c of list) {
        cookieMap.set(`${c.name}\0${c.domain}\0${c.path}`, `${c.name}=${c.value}`);
      }
    } catch {
      // ignore invalid URL
    }
  }
  return Array.from(cookieMap.values()).join("; ");
}

async function sendToIdm(payload, { port, includeRefererCookies = true } = {}) {
  port ??= (await getConfig()).port;
  const rawUrl = payload && payload.url ? payload.url : "";
  const cleanUrl =
    payload && payload.media_mode === "ytdlp" ? canonicalizeMediaUrl(rawUrl) : rawUrl;
  const cookies = payload.cookies || (await getCookiesForUrl(cleanUrl, includeRefererCookies ? payload.referer : ""));
  const body = {
    ...payload,
    url: cleanUrl,
    cookies,
    user_agent: payload.user_agent || navigator.userAgent
  };
  const resp = await fetch(`http://127.0.0.1:${port}/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
  return resp.ok;
}

async function resolveMediaViaIdm(targetUrl, referer = "") {
  const { port } = await getConfig();
  const cleanUrl = canonicalizeMediaUrl(targetUrl);
  const cookies = await getCookiesForUrl(cleanUrl, referer);
  const resp = await fetch(`http://127.0.0.1:${port}/resolve-media`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url: cleanUrl,
      referer: referer || cleanUrl,
      cookies,
      user_agent: navigator.userAgent
    })
  });
  return resp.json();
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(0)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb.toFixed(1)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

function inferFilename(url, disposition) {
  if (disposition) {
    const m = /filename\*?=(?:UTF-8''|")?([^";\r\n]+)/i.exec(disposition);
    if (m && m[1]) {
      try {
        return decodeURIComponent(m[1].replace(/"/g, "").trim());
      } catch {
        return m[1].replace(/"/g, "").trim();
      }
    }
  }
  try {
    const u = new URL(url);
    const seg = u.pathname.split("/").filter(Boolean).pop() || "media.mp4";
    return decodeURIComponent(seg);
  } catch {
    return "media.mp4";
  }
}

function updateTabBadge(tabId) {
  if (tabId < 0 || typeof chrome === "undefined" || !chrome.action || !chrome.action.setBadgeText) return;
  const list = tabMedia.get(tabId) || [];
  const text = list.length > 0 ? String(Math.min(99, list.length)) : "";
  chrome.action.setBadgeText({ tabId, text }).catch(() => {});
  if (text && chrome.action.setBadgeBackgroundColor) {
    chrome.action.setBadgeBackgroundColor({ tabId, color: "#1d6fd8" }).catch(() => {});
  }
}

function addMediaToTab(tabId, entry) {
  if (tabId < 0 || !entry || !entry.url) return false;
  const list = tabMedia.get(tabId) || [];
  const existingIdx = list.findIndex((item) => item.url === entry.url);
  if (existingIdx >= 0) {
    const prev = list[existingIdx];
    if ((!prev.size || prev.size <= 0) && entry.size > 0) {
      list[existingIdx] = { ...prev, size: entry.size, label: entry.label };
      tabMedia.set(tabId, list);
      if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.sendMessage) {
        chrome.tabs.sendMessage(tabId, { type: "MEDIA_UPDATED", media: list }).catch(() => {});
      }
      return true;
    }
    return false;
  }
  list.unshift(entry);
  if (list.length > 25) list.length = 25;
  tabMedia.set(tabId, list);
  updateTabBadge(tabId);
  if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.sendMessage) {
    chrome.tabs.sendMessage(tabId, { type: "MEDIA_UPDATED", media: list }).catch(() => {});
  }
  return true;
}

function stripByteRangeParams(rawUrl) {
  try {
    const u = new URL(rawUrl);
    let changed = false;
    for (const k of ["bytestart", "byteend", "range"]) {
      if (u.searchParams.has(k)) {
        u.searchParams.delete(k);
        changed = true;
      }
    }
    return changed ? u.toString() : rawUrl;
  } catch {
    return rawUrl;
  }
}

function isRawChunkUrl(rawUrl) {
  try {
    const u = new URL(rawUrl);
    const host = u.hostname.toLowerCase();
    if (host.includes("googlevideo.com") && u.pathname.includes("videoplayback")) {
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

function buildSniffedEntry(
  url,
  contentType = "",
  contentLength = -1,
  disposition = "",
  referer = "",
  meta = {}
) {
  const frameId = meta && meta.frameId != null ? meta.frameId : 0;
  const pageUrl = (meta && meta.pageUrl) || "";
  const detectedAt = Date.now();

  const fbWatchUrl = extractFacebookVideoUrl(url);
  if (fbWatchUrl) {
    const vid = fbWatchUrl.split("v=")[1] || "video";
    return {
      url: fbWatchUrl,
      filename: `facebook_${vid}.mp4`,
      ext: "mp4",
      label: "Facebook Video (HD + Audio)",
      size: -1,
      media_mode: "ytdlp",
      referer: referer || fbWatchUrl,
      videoId: vid,
      frameId,
      pageUrl,
      detectedAt
    };
  }

  const cleanUrl = stripByteRangeParams(url);
  const isHls = contentType.includes("mpegurl") || /\.m3u8(?:$|[?#])/i.test(cleanUrl);
  const isDash = contentType.includes("dash+xml") || /\.mpd(?:$|[?#])/i.test(cleanUrl);
  const extMatch = MEDIA_EXT_RE.exec(cleanUrl);
  let ext = extMatch ? extMatch[1].toLowerCase() : "";
  if (!ext) {
    if (isHls) ext = "m3u8";
    else if (isDash) ext = "mpd";
    else if (contentType.includes("webm")) ext = "webm";
    else if (contentType.includes("mpeg")) ext = "mp3";
    else if (contentType.startsWith("audio/")) ext = "m4a";
    else ext = "mp4";
  }

  const mediaMode = isHls ? "hls" : isDash ? "ytdlp" : "http";
  let filename = inferFilename(cleanUrl, disposition);
  if (!/\.[a-z0-9]{2,5}$/i.test(filename)) {
    filename = `${filename}.${ext === "m3u8" ? "mp4" : ext}`;
  } else if (isHls && filename.toLowerCase().endsWith(".m3u8")) {
    filename = filename.replace(/\.m3u8$/i, ".mp4");
  }

  const sizeTxt = formatBytes(contentLength);
  const kindLabel = isHls ? "HLS Stream" : isDash ? "DASH Stream" : ext.toUpperCase();
  const label = sizeTxt ? `${kindLabel} · ${sizeTxt}` : kindLabel;

  return {
    url: cleanUrl,
    filename,
    ext,
    label,
    size: contentLength,
    media_mode: mediaMode,
    referer,
    videoId: extractVideoId(cleanUrl),
    frameId,
    pageUrl,
    detectedAt
  };
}

function handleTabUpdated(tabId, changeInfo, _tab) {
  if (!changeInfo) return;
  const hasUrlChange = Boolean(changeInfo.url);
  const normUrl = hasUrlChange ? normalizePageUrl(changeInfo.url) : "";
  const prevUrl = tabUrls.get(tabId);
  if ((hasUrlChange && normUrl !== prevUrl) || changeInfo.status === "loading") {
    if (hasUrlChange) tabUrls.set(tabId, normUrl);
    tabMedia.delete(tabId);
    tabActiveVideo.delete(tabId);
    updateTabBadge(tabId);
    if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.sendMessage) {
      chrome.tabs.sendMessage(tabId, { type: "MEDIA_UPDATED", media: [] }).catch(() => {});
    }
  }
}

// ── Context Menu ─────────────────────────────────────────────────────────────

if (typeof chrome !== "undefined" && chrome.contextMenus && chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    chrome.contextMenus.removeAll(() => {
      chrome.contextMenus.create({
        id: "idm-download-link",
        title: "Download with IDM",
        contexts: ["link", "image", "video", "audio"]
      });
    });
  });
}

if (typeof chrome !== "undefined" && chrome.contextMenus && chrome.contextMenus.onClicked) {
  chrome.contextMenus.onClicked.addListener(async (info, tab) => {
    if (info.menuItemId !== "idm-download-link") return;
    const targetUrl = info.linkUrl || info.srcUrl;
    if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) return;
    try {
      await sendToIdm({
        url: targetUrl,
        referer: info.pageUrl || (tab && tab.url) || ""
      });
    } catch {
      // Bridge offline
    }
  });
}

// ── Media Network Sniffer ────────────────────────────────────────────────────

if (typeof chrome !== "undefined" && chrome.webRequest && chrome.webRequest.onHeadersReceived) {
  try {
    chrome.webRequest.onHeadersReceived.addListener(
      (details) => {
        if (details.tabId < 0) return;
        const url = details.url || "";
        if (!/^https?:\/\//i.test(url) || url.startsWith("http://127.0.0.1:")) return;
        if (CHUNK_IGNORE_RE.test(url) || isRawChunkUrl(url) || isAdMediaUrl(url)) return;

        let contentType = "";
        let contentLength = -1;
        let disposition = "";
        for (const h of details.responseHeaders || []) {
          const k = (h.name || "").toLowerCase();
          if (k === "content-type") contentType = (h.value || "").toLowerCase();
          else if (k === "content-length") contentLength = parseInt(h.value || "-1", 10) || -1;
          else if (k === "content-disposition") disposition = h.value || "";
        }

        const isHls = contentType.includes("mpegurl") || /\.m3u8(?:$|[?#])/i.test(url);
        const isDash = contentType.includes("dash+xml") || /\.mpd(?:$|[?#])/i.test(url);
        const isMediaMime =
          contentType.startsWith("video/") ||
          contentType.startsWith("audio/");
        const isMediaExt = MEDIA_EXT_RE.test(url);

        if (!isHls && !isDash && !isMediaMime && !isMediaExt) return;
        if (contentType.includes("mp2t")) return;
        if (!isHls && !isDash && contentLength > 0 && contentLength < 65536) return;

        const entry = buildSniffedEntry(
          url,
          contentType,
          contentLength,
          disposition,
          details.initiator || details.documentUrl || "",
          {
            frameId: details.frameId ?? 0,
            pageUrl: details.documentUrl || details.initiator || ""
          }
        );
        addMediaToTab(details.tabId, entry);
      },
      { urls: ["<all_urls>"] },
      ["responseHeaders"]
    );
  } catch {
    // Browser may require reload to grant newly added webRequest permission
  }
}

if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.onRemoved) {
  chrome.tabs.onRemoved.addListener((tabId) => {
    tabMedia.delete(tabId);
    tabUrls.delete(tabId);
    tabActiveVideo.delete(tabId);
  });
}

if (typeof chrome !== "undefined" && chrome.tabs && chrome.tabs.onUpdated) {
  chrome.tabs.onUpdated.addListener(handleTabUpdated);
}

// ── Automatic Download Interception ──────────────────────────────────────────

if (typeof chrome !== "undefined" && chrome.downloads && chrome.downloads.onCreated) {
  chrome.downloads.onCreated.addListener(async (downloadItem) => {
    const url = downloadItem.finalUrl || downloadItem.url;
    if (!url || !/^https?:\/\//i.test(url)) return;
    if (url.startsWith("http://127.0.0.1:")) return;
    if (Date.now() - lastAltBypassMs < 2500) return;

    const cfg = await getConfig();
    if (!cfg.autoIntercept) return;
    if (cfg.filterByExt && !matchesExtensionFilter(url, downloadItem.filename, cfg.extensions)) {
      return;
    }

    try {
      await chrome.downloads.pause(downloadItem.id);
    } catch {
      // Chrome may already have completed a small download.
      return;
    }

    let accepted = false;
    try {
      if (await isBridgeAlive(cfg.port)) {
        accepted = await sendToIdm({
          url,
          filename: downloadItem.filename || "",
          referer: downloadItem.referrer || ""
        }, { port: cfg.port });
      }
    } catch {
      // Resume the existing item if IDM is unreachable.
    }

    if (!accepted) {
      await chrome.downloads.resume(downloadItem.id).catch(() => {});
      return;
    }
    try {
      await chrome.downloads.cancel(downloadItem.id);
      await chrome.downloads.erase({ id: downloadItem.id });
    } catch {
      // The user may already have removed the item.
    }
  });
}

// ── Message Hub for content.js and popup.js ──────────────────────────────────

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    (async () => {
      if (msg.type === "ALT_BYPASS") {
        lastAltBypassMs = Date.now();
        if (sender.tab) await bypassOfficeRedirect(sender.tab.id).catch(() => {});
        sendResponse({ ok: true });
        return;
      }

      const cfg = await getConfig();
      if (msg.type === "CAPTURE_DOWNLOAD_LINK") {
        try {
          const ok = await sendToIdm(msg.payload, { port: cfg.port, includeRefererCookies: false });
          sendResponse({ ok });
        } catch {
          sendResponse({ ok: false });
        }
        return;
      }

      if (msg.type === "HIDE_HOST_PANEL") {
        if (msg.host) hiddenHosts.add(msg.host);
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === "CLEAR_TAB_MEDIA") {
        const tabId = sender.tab ? sender.tab.id : -1;
        if (tabId >= 0) {
          if (msg.url) tabUrls.set(tabId, normalizePageUrl(msg.url));
          tabMedia.delete(tabId);
          tabActiveVideo.delete(tabId);
          updateTabBadge(tabId);
        }
        sendResponse({ ok: true, media: [] });
        return;
      }

      if (msg.type === "SET_ACTIVE_VIDEO_CONTEXT") {
        const tabId = sender.tab ? sender.tab.id : -1;
        if (tabId >= 0) {
          if (msg.context) {
            tabActiveVideo.set(tabId, {
              ...msg.context,
              frameId: sender.frameId ?? 0,
              updatedAt: Date.now()
            });
          } else {
            tabActiveVideo.delete(tabId);
          }
        }
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === "REPORT_PAGE_MEDIA") {
        const tabId = sender.tab ? sender.tab.id : -1;
        const frameId = sender.frameId ?? 0;
        const pageUrl = msg.referer || (sender.tab && sender.tab.url) || "";
        const urls = Array.isArray(msg.urls) ? msg.urls : [];
        for (const rawUrl of urls) {
          const u = String(rawUrl || "").trim();
          if (
            !u ||
            !/^https?:\/\//i.test(u) ||
            CHUNK_IGNORE_RE.test(u) ||
            isRawChunkUrl(u) ||
            isAdMediaUrl(u) ||
            !MEDIA_EXT_RE.test(u)
          ) {
            continue;
          }
          addMediaToTab(tabId, buildSniffedEntry(u, "", -1, "", pageUrl, { frameId, pageUrl }));
        }
        sendResponse({ ok: true });
        return;
      }

      if (msg.type === "GET_TAB_STATE") {
        const tabId = msg.tabId ?? (sender.tab ? sender.tab.id : -1);
        const tabUrl = msg.url || (sender.tab ? sender.tab.url : "") || "";
        if (tabId >= 0 && sender.tab && (sender.frameId ?? 0) === 0 && sender.tab.url && !tabUrls.has(tabId)) {
          tabUrls.set(tabId, normalizePageUrl(sender.tab.url));
        }
        let host = "";
        try {
          host = new URL(tabUrl).hostname.toLowerCase();
        } catch {
          host = "";
        }
        sendResponse({
          media: tabMedia.get(tabId) || [],
          config: cfg,
          isVideoSite: isVideoSiteUrl(tabUrl),
          hidden: Boolean(host && hiddenHosts.has(host)),
          frameId: sender.frameId ?? 0,
          activeVideo: tabActiveVideo.get(tabId) || null,
          topUrl: (sender.tab && sender.tab.url) || ""
        });
        return;
      }

      if (msg.type === "RESOLVE_PAGE_MEDIA") {
        const targetUrl = msg.url || (sender.tab ? sender.tab.url : "");
        try {
          const res = await resolveMediaViaIdm(targetUrl, msg.referer || targetUrl);
          sendResponse(res);
        } catch {
          sendResponse({ ok: false, error: "IDM desktop app is not running" });
        }
        return;
      }

      if (msg.type === "SEND_TO_IDM") {
        try {
          const ok = await sendToIdm(msg.payload || {});
          sendResponse({ ok });
        } catch {
          sendResponse({ ok: false });
        }
        return;
      }
    })();
    return true;
  });
}

if (typeof globalThis !== "undefined" && globalThis.__IDM_TEST__) {
  globalThis.__idmBgTest = {
    normalizePageUrl,
    canonicalizeMediaUrl,
    extractVideoId,
    isAdMediaUrl,
    buildSniffedEntry,
    extractFacebookVideoUrl,
    tabMedia,
    tabUrls,
    tabActiveVideo,
    handleTabUpdated,
    addMediaToTab
  };
}
