(() => {
  const isTest = typeof globalThis !== "undefined" && Boolean(globalThis.__IDM_TEST__);
  if (!isTest && typeof window !== "undefined" && window.__idmCopyContentLoaded) return;
  if (!isTest && typeof window !== "undefined") window.__idmCopyContentLoaded = true;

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

  let showPanel = true;
  let hiddenOnSite = false;
  let isVideoSite = false;
  let myFrameId = 0;
  let sniffedMedia = [];
  let resolvedMedia = null;
  let resolving = false;
  let resolveSeq = 0;
  let activeMediaEl = null;
  let activeContextKey = "";
  let lastResolvedContextKey = "";
  let lastContextInfo = null;
  let lastReportedContextKey = "";
  let navigationStartMs = typeof performance !== "undefined" && performance.now ? performance.now() : 0;
  let hoveredMediaEl = null;
  let hoveredAt = 0;
  let pointerOverPanel = false;
  let lastPlayedMediaEl = null;
  let menuOpen = false;
  let repositionRaf = 0;

  let hostEl = null;
  let shadow = null;
  let barEl = null;
  let menuEl = null;
  let badgeEl = null;

  function safeSendMessage(msg, cb) {
    try {
      if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.sendMessage) {
        if (cb) {
          chrome.runtime.sendMessage(msg, cb);
        } else {
          const p = chrome.runtime.sendMessage(msg);
          if (p && typeof p.catch === "function") p.catch(() => {});
        }
      }
    } catch {
      // ignore extension context errors
    }
  }

  // Hold Alt while clicking any link to let browser download instead of IDM
  if (!isTest && typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener(
      "mousedown",
      (e) => {
        if (e && e.altKey) {
          safeSendMessage({ type: "ALT_BYPASS" });
        }
      },
      true
    );
  }

  function ensureWidget() {
    if (hostEl || typeof document === "undefined" || !document.documentElement) return;
    hostEl = document.createElement("div");
    hostEl.id = "idm-copy-floating-host";
    hostEl.style.cssText =
      "position:fixed;top:-9999px;left:-9999px;z-index:2147483647;pointer-events:auto;font-family:'Segoe UI',Tahoma,sans-serif;";
    shadow = hostEl.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        .wrap { position: relative; display: inline-flex; flex-direction: column; align-items: flex-end; user-select: none; }
        .bar {
          display: inline-flex; align-items: center; gap: 6px;
          background: linear-gradient(180deg, #3b8ef3 0%, #1d6fd8 55%, #1557ad 100%);
          color: #ffffff; border: 1px solid #0e3d7a; border-radius: 4px;
          box-shadow: 0 3px 10px rgba(0,0,0,0.28);
          padding: 4px 8px; font-size: 12px; font-weight: 600; cursor: pointer;
          line-height: 1.2;
        }
        .bar:hover { filter: brightness(1.06); }
        .badge {
          background: rgba(255,255,255,0.22); border-radius: 9px;
          padding: 1px 6px; font-size: 11px; font-weight: 700;
        }
        .close {
          margin-left: 2px; padding: 0 4px; border-radius: 3px;
          font-size: 13px; line-height: 1; opacity: 0.85;
        }
        .close:hover { background: rgba(255,255,255,0.25); opacity: 1; }
        .menu {
          display: none; margin-top: 4px; min-width: 270px; max-width: 360px;
          max-height: 330px; overflow-y: auto;
          background: #ffffff; color: #111827;
          border: 1px solid #94a3b8; border-radius: 4px;
          box-shadow: 0 8px 24px rgba(0,0,0,0.28);
          padding: 4px 0; font-size: 12px;
        }
        .menu.open { display: block; }
        .hdr {
          padding: 5px 10px; font-size: 11px; font-weight: 700;
          color: #475569; background: #f1f5f9; border-bottom: 1px solid #e2e8f0;
          white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
        }
        .subhdr {
          padding: 4px 10px; font-size: 10px; font-weight: 700; text-transform: uppercase;
          color: #64748b; background: #f8fafc; border-top: 1px solid #e2e8f0; border-bottom: 1px solid #e2e8f0;
        }
        .item {
          display: flex; align-items: center; justify-content: space-between; gap: 8px;
          padding: 6px 10px; cursor: pointer; border-bottom: 1px solid #f1f5f9;
        }
        .item:hover { background: #dbeafe; color: #0f172a; }
        .item-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .item-tag {
          font-size: 10px; font-weight: 700; color: #1d4ed8;
          background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 3px; padding: 1px 5px;
        }
        .scan-btn {
          display: block; width: calc(100% - 16px); margin: 6px 8px;
          padding: 5px 8px; background: #eff6ff; color: #1d4ed8;
          border: 1px solid #93c5fd; border-radius: 3px; font-size: 11px; font-weight: 600;
          cursor: pointer; text-align: center;
        }
        .scan-btn:hover { background: #dbeafe; }
        .note { padding: 8px 10px; color: #64748b; font-size: 11px; }
      </style>
      <div class="wrap">
        <div class="bar" id="bar">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M8 1v8M4.5 6.5L8 10l3.5-3.5M2.5 13h11" stroke="#8cf058" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
          <span id="barText">Download this video</span>
          <span class="badge" id="badge" style="display:none"></span>
          <span>▾</span>
          <span class="close" id="closeBtn" title="Hide on this site">×</span>
        </div>
        <div class="menu" id="menu"></div>
      </div>
    `;
    document.documentElement.appendChild(hostEl);
    barEl = shadow.getElementById("bar");
    menuEl = shadow.getElementById("menu");
    badgeEl = shadow.getElementById("badge");

    hostEl.addEventListener("mouseenter", () => {
      pointerOverPanel = true;
    });
    hostEl.addEventListener("mouseleave", () => {
      pointerOverPanel = false;
    });

    barEl.addEventListener("click", (e) => {
      if (e.target && e.target.id === "closeBtn") {
        hiddenOnSite = true;
        hideWidget();
        safeSendMessage({
          type: "HIDE_HOST_PANEL",
          host: location.hostname.toLowerCase()
        });
        return;
      }
      e.stopPropagation();

      if (!menuOpen && (!activeMediaEl || !activeMediaEl.isConnected)) {
        activeMediaEl = findBestVideoElement();
      }
      const ctx = resolveVideoContext(activeMediaEl);
      if (ctx.key !== activeContextKey) {
        invalidateResolved(ctx.key);
      }
      lastContextInfo = ctx;
      reportActiveContext(ctx);

      menuOpen = !menuOpen;
      menuEl.classList.toggle("open", menuOpen);
      if (menuOpen) {
        renderMenu(ctx);
        const needResolve =
          ctx.canResolveViaYtdlp &&
          (!resolvedMedia || !resolvedMedia.ok || lastResolvedContextKey !== ctx.key) &&
          !resolving;
        if (needResolve) {
          triggerResolve(ctx);
        }
      }
    });

    document.addEventListener(
      "click",
      (e) => {
        if (menuOpen && e.target !== hostEl) {
          menuOpen = false;
          if (menuEl) menuEl.classList.remove("open");
        }
      },
      true
    );
  }

  function hideWidget() {
    if (hostEl) {
      hostEl.style.top = "-9999px";
      hostEl.style.left = "-9999px";
    }
    menuOpen = false;
    pointerOverPanel = false;
    if (menuEl) menuEl.classList.remove("open");
  }

  function formatSize(bytes) {
    if (!bytes || bytes <= 0) return "";
    const mb = bytes / (1024 * 1024);
    if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
    if (mb >= 1) return `${mb.toFixed(1)} MB`;
    return `${Math.round(bytes / 1024)} KB`;
  }

  function isVideoHostUrl(rawUrl) {
    try {
      const host = new URL(rawUrl).hostname.toLowerCase();
      return VIDEO_HOSTS.some((d) => host === d || host.endsWith("." + d));
    } catch {
      return false;
    }
  }

  function canonicalizeUrl(rawUrl) {
    const s = String(rawUrl || "").trim();
    if (!s) return "";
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

  function extractVideoIdFromUrl(rawUrl) {
    const canonical = canonicalizeUrl(rawUrl);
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
      if (host.includes("vimeo.com")) {
        const m = /\/(?:video\/)?(\d{5,15})/.exec(u.pathname);
        if (m) return m[1];
      }
      if (host.includes("dailymotion.com") || host === "dai.ly") {
        const m = /\/video\/([A-Za-z0-9]+)/i.exec(u.pathname);
        if (m) return m[1];
      }
      if (host.includes("bilibili.com")) {
        const m = /\/video\/(BV[A-Za-z0-9]+|av\d+)/i.exec(u.pathname);
        if (m) return m[1];
      }
    } catch {
      // ignore
    }
    return "";
  }

  function isFeedHomepageUrl(rawUrl) {
    if (!rawUrl) return true;
    if (extractVideoIdFromUrl(rawUrl)) return false;
    try {
      const u = new URL(rawUrl);
      const host = u.hostname.toLowerCase();
      const path = (u.pathname || "/").replace(/\/+$/, "") || "/";
      if (host.includes("facebook.com") || host.includes("fb.watch")) {
        if (
          path === "/" ||
          path === "/watch" ||
          path === "/reel" ||
          path === "/reels" ||
          path === "/videos" ||
          path === "/video" ||
          path === "/home.php" ||
          path === "/gaming" ||
          path.startsWith("/groups")
        ) {
          return true;
        }
        return !/\/(?:videos|reel|watch)/i.test(path);
      }
      if (host.includes("youtube.com") || host.includes("youtube-nocookie.com")) {
        return (
          path === "/" ||
          path.startsWith("/feed") ||
          path === "/results" ||
          path === "/gaming" ||
          path === "/shorts" ||
          path.startsWith("/@") ||
          path.startsWith("/channel/") ||
          path.startsWith("/c/")
        );
      }
      if (host.includes("tiktok.com")) {
        return path === "/" || path === "/foryou" || path === "/following" || path === "/explore" || path === "/live";
      }
      if (host.includes("instagram.com")) {
        return path === "/" || path === "/reels" || path === "/explore";
      }
      if (host === "x.com" || host.endsWith(".x.com") || host.includes("twitter.com")) {
        return path === "/" || path === "/home" || path === "/explore" || path === "/search" || path.startsWith("/i/");
      }
      if (host.includes("reddit.com")) {
        return !/\/comments\//i.test(path);
      }
      if (
        host.includes("bilibili.com") ||
        host.includes("vimeo.com") ||
        host.includes("dailymotion.com") ||
        host.includes("twitch.tv")
      ) {
        return path === "/";
      }
      return false;
    } catch {
      return false;
    }
  }

  function isInsideIgnoredChrome(el, stopNode) {
    let cur = el && el.parentElement;
    while (cur && cur !== stopNode) {
      const tag = (cur.tagName || "").toUpperCase();
      if (tag === "NAV" || tag === "ASIDE" || tag === "FOOTER") return true;
      const role = cur.getAttribute ? (cur.getAttribute("role") || "").toLowerCase() : "";
      if (role === "navigation" || role === "banner" || role === "complementary") return true;
      const aria = cur.getAttribute ? (cur.getAttribute("aria-label") || "").toLowerCase() : "";
      if (aria.includes("comment") || aria.includes("bình luận")) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function findLinkInSingleVideoContainer(videoEl, selector, regex, maxDepth = 14) {
    if (!videoEl) return "";
    const baseHref = typeof location !== "undefined" && location.href ? location.href : "https://localhost/";
    let node = videoEl.parentElement;
    for (let depth = 0; node && depth < maxDepth; depth++, node = node.parentElement) {
      if (typeof node.querySelectorAll === "function" && node.querySelectorAll("video").length > 1) {
        break;
      }
      const links = typeof node.querySelectorAll === "function" ? node.querySelectorAll(selector) : [];
      for (const a of links) {
        if (!a || isInsideIgnoredChrome(a, node)) continue;
        const rawHref = (a.href || (a.getAttribute && a.getAttribute("href")) || "").trim();
        if (!rawHref) continue;
        let absHref = rawHref;
        try {
          absHref = new URL(rawHref, baseHref).toString();
        } catch {
          continue;
        }
        if (regex.test(absHref)) {
          return absHref;
        }
      }
    }
    return "";
  }

  function getDirectVideoSrc(videoEl) {
    if (!videoEl) return "";
    const candidates = [];
    if (videoEl.currentSrc) candidates.push(videoEl.currentSrc);
    if (videoEl.src) candidates.push(videoEl.src);
    if (typeof videoEl.querySelectorAll === "function") {
      for (const s of videoEl.querySelectorAll("source")) {
        if (s && s.src) candidates.push(s.src);
      }
    }
    for (const c of candidates) {
      const s = String(c || "").trim();
      if (/^https?:\/\//i.test(s)) return s;
    }
    return "";
  }

  function probeVideoInPageWorld(videoEl) {
    const empty = { url: "", videoId: "", directUrl: "", title: "" };
    if (!videoEl || typeof window === "undefined" || typeof videoEl.setAttribute !== "function") {
      return empty;
    }
    try {
      if (typeof videoEl.removeAttribute === "function") {
        videoEl.removeAttribute("data-idm-probe-result");
      }
      videoEl.setAttribute("data-idm-probe", "1");
      if (typeof window.dispatchEvent === "function") {
        const evt =
          typeof CustomEvent === "function"
            ? new CustomEvent("idm-probe-video")
            : { type: "idm-probe-video" };
        window.dispatchEvent(evt);
      }
      const raw =
        typeof videoEl.getAttribute === "function"
          ? videoEl.getAttribute("data-idm-probe-result")
          : "";
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          return {
            url: typeof parsed.url === "string" ? parsed.url.trim() : "",
            videoId: typeof parsed.videoId === "string" ? parsed.videoId.trim() : "",
            directUrl: typeof parsed.directUrl === "string" ? parsed.directUrl.trim() : "",
            title: typeof parsed.title === "string" ? parsed.title.trim() : ""
          };
        }
      }
    } catch {
      // ignore probe serialization error
    } finally {
      try {
        if (typeof videoEl.removeAttribute === "function") {
          videoEl.removeAttribute("data-idm-probe");
          videoEl.removeAttribute("data-idm-probe-result");
        }
      } catch {
        // ignore cleanup failure
      }
    }
    return empty;
  }

  function resolveVideoContext(videoEl) {
    const pageHref = typeof location !== "undefined" && location.href ? location.href : "";
    const curCanonical = canonicalizeUrl(pageHref);
    const host =
      (typeof location !== "undefined" && location.hostname ? location.hostname : "").toLowerCase();

    const probe = videoEl ? probeVideoInPageWorld(videoEl) : { url: "", videoId: "", directUrl: "", title: "" };
    const domDirect = videoEl ? getDirectVideoSrc(videoEl) : "";
    const directSrc =
      probe.directUrl && /^https?:\/\//i.test(probe.directUrl) ? probe.directUrl : domDirect;

    let candidateUrl = "";
    let videoId = "";
    const title = probe.title || "";

    if (probe.url && /^https?:\/\//i.test(probe.url)) {
      candidateUrl = canonicalizeUrl(probe.url);
      videoId = probe.videoId || extractVideoIdFromUrl(candidateUrl);
    } else if (probe.videoId) {
      videoId = probe.videoId;
      if (host.includes("youtube.com") || host.includes("youtu.be") || host.includes("youtube-nocookie.com")) {
        candidateUrl = `https://www.youtube.com/watch?v=${videoId}`;
      } else if (host.includes("facebook.com") || host.includes("fb.watch")) {
        candidateUrl = `https://www.facebook.com/watch/?v=${videoId}`;
      }
    }

    const totalVideosOnPage =
      typeof document !== "undefined" && document.querySelectorAll
        ? document.querySelectorAll("video").length
        : 1;
    const curHasId = Boolean(extractVideoIdFromUrl(curCanonical));

    if (!candidateUrl && videoEl) {
      if (host.includes("youtube.com") || host.includes("youtu.be") || host.includes("youtube-nocookie.com")) {
        if (curHasId && totalVideosOnPage <= 1) {
          candidateUrl = curCanonical;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(
            videoEl,
            'a[href*="/watch"], a[href*="/shorts/"]',
            /youtube\.com\/(?:watch\?.*v=|shorts\/)[A-Za-z0-9_-]{11}/i,
            8
          );
          if (!candidateUrl && curHasId) candidateUrl = curCanonical;
        }
      } else if (host.includes("facebook.com") || host.includes("fb.watch")) {
        const fbLinkRe =
          /facebook\.com\/(?:.*\/videos\/(?:pcb\.\d+\/)?\d+|reel\/\d+|watch\/?\?(?:.*&)?v=\d+)/i;
        if (curHasId && fbLinkRe.test(pageHref) && totalVideosOnPage <= 1) {
          candidateUrl = pageHref;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(
            videoEl,
            'a[href*="/videos/"], a[href*="/reel/"], a[href*="/watch"]',
            fbLinkRe,
            10
          );
          if (!candidateUrl && curHasId && fbLinkRe.test(pageHref)) {
            candidateUrl = pageHref;
          }
        }
      } else if (host.includes("tiktok.com")) {
        const ttRe = /tiktok\.com\/@[^/]+\/video\/\d+/i;
        if (curHasId && ttRe.test(pageHref) && totalVideosOnPage <= 1) {
          candidateUrl = curCanonical;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(videoEl, 'a[href*="/video/"]', ttRe, 10);
          if (!candidateUrl && curHasId) candidateUrl = curCanonical;
        }
      } else if (host.includes("instagram.com")) {
        const igRe = /instagram\.com\/(?:[^/]+\/)?(?:reel|p|tv)\/[^/?#]+/i;
        if (curHasId && igRe.test(pageHref) && totalVideosOnPage <= 1) {
          candidateUrl = curCanonical;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(
            videoEl,
            'a[href*="/reel/"], a[href*="/p/"], a[href*="/tv/"]',
            igRe,
            10
          );
          if (!candidateUrl && curHasId) candidateUrl = curCanonical;
        }
      } else if (host === "x.com" || host.endsWith(".x.com") || host.includes("twitter.com")) {
        const xRe = /(?:x|twitter)\.com\/[^/]+\/status\/\d+/i;
        if (curHasId && xRe.test(pageHref) && totalVideosOnPage <= 1) {
          candidateUrl = curCanonical;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(videoEl, 'a[href*="/status/"]', xRe, 10);
          if (!candidateUrl && curHasId) candidateUrl = curCanonical;
        }
      } else if (host.includes("reddit.com")) {
        const rdRe = /reddit\.com\/r\/[^/]+\/comments\/[^/?#]+/i;
        if (curHasId && rdRe.test(pageHref) && totalVideosOnPage <= 1) {
          candidateUrl = curCanonical;
        } else {
          candidateUrl = findLinkInSingleVideoContainer(videoEl, 'a[href*="/comments/"]', rdRe, 10);
          if (!candidateUrl && curHasId) candidateUrl = curCanonical;
        }
      }
    }

    const finalUrl = canonicalizeUrl(candidateUrl) || curCanonical;
    const finalVideoId = videoId || extractVideoIdFromUrl(finalUrl);
    const isDedicatedVideoUrl = Boolean(finalVideoId) || !isFeedHomepageUrl(finalUrl);
    const isStreamManifest = /\.(m3u8|mpd)(?:$|[?#])/i.test(directSrc);
    const canResolveViaYtdlp =
      ((isVideoSite || isVideoHostUrl(finalUrl)) && isDedicatedVideoUrl) || isStreamManifest;

    const key = `${finalUrl}|${finalVideoId}|${directSrc}`;
    return {
      key,
      url: finalUrl,
      videoId: finalVideoId,
      directSrc,
      title,
      isDedicatedVideoUrl,
      canResolveViaYtdlp
    };
  }

  function collectOtherVideoSrcs(currentVideoEl) {
    const others = new Set();
    if (typeof document === "undefined" || !document.querySelectorAll) return others;
    for (const v of document.querySelectorAll("video")) {
      if (v === currentVideoEl) continue;
      if (v.currentSrc && /^https?:\/\//i.test(v.currentSrc)) others.add(v.currentSrc.trim());
      if (v.src && /^https?:\/\//i.test(v.src)) others.add(v.src.trim());
      if (typeof v.querySelectorAll === "function") {
        for (const s of v.querySelectorAll("source")) {
          if (s && s.src && /^https?:\/\//i.test(s.src)) others.add(s.src.trim());
        }
      }
    }
    return others;
  }

  function partitionSniffedMedia(ctx, sniffedList, otherVideoSrcs, frameId) {
    const primary = [];
    const other = [];
    const directSrc = ctx && ctx.directSrc ? ctx.directSrc : "";
    const ctxVid = ctx && ctx.videoId ? ctx.videoId : "";
    const otherSet = otherVideoSrcs instanceof Set ? otherVideoSrcs : new Set();

    for (const m of sniffedList || []) {
      if (!m || !m.url) continue;
      if (directSrc && m.url === directSrc) continue;

      if (otherSet.has(m.url)) {
        other.push(m);
        continue;
      }
      if (ctxVid && m.videoId && m.videoId !== ctxVid) {
        other.push(m);
        continue;
      }
      if (frameId != null && m.frameId != null && m.frameId !== frameId) {
        other.push(m);
        continue;
      }
      if (ctx && ctx.canResolveViaYtdlp && !ctxVid) {
        other.push(m);
        continue;
      }
      primary.push(m);
    }
    return { primary, other };
  }

  function invalidateResolved(nextKey = "") {
    resolveSeq += 1;
    resolvedMedia = null;
    resolving = false;
    activeContextKey = nextKey;
    lastResolvedContextKey = "";
  }

  function reportActiveContext(ctx) {
    if (!ctx) return;
    if (ctx.key === lastReportedContextKey) return;
    lastReportedContextKey = ctx.key;
    safeSendMessage({
      type: "SET_ACTIVE_VIDEO_CONTEXT",
      context: {
        url: ctx.url,
        videoId: ctx.videoId,
        directSrc: ctx.directSrc,
        title: ctx.title
      }
    });
  }

  function triggerResolve(ctx) {
    const activeCtx = ctx || resolveVideoContext(activeMediaEl);
    if (!activeCtx.url || !activeCtx.canResolveViaYtdlp) return;
    if (resolving && activeContextKey === activeCtx.key) return;

    const reqId = ++resolveSeq;
    const reqKey = activeCtx.key;
    const reqUrl = activeCtx.url;
    const reqVid = activeCtx.videoId;
    activeContextKey = reqKey;
    resolving = true;
    renderMenu(activeCtx);

    const resolveTarget =
      /\.(m3u8|mpd)(?:$|[?#])/i.test(activeCtx.directSrc) && !isVideoHostUrl(reqUrl)
        ? activeCtx.directSrc
        : reqUrl;

    safeSendMessage(
      { type: "RESOLVE_PAGE_MEDIA", url: resolveTarget, referer: location.href },
      (resp) => {
        if (reqId !== resolveSeq) return;
        resolving = false;
        if (resp && resp.ok && Array.isArray(resp.formats)) {
          resolvedMedia = {
            ...resp,
            _contextKey: reqKey,
            _contextUrl: reqUrl,
            _videoId: reqVid
          };
          lastResolvedContextKey = reqKey;
        } else {
          resolvedMedia = {
            ok: false,
            error: (resp && resp.error) || "No formats found",
            _contextKey: reqKey,
            _contextUrl: reqUrl,
            _videoId: reqVid
          };
        }
        const curCtx = lastContextInfo && lastContextInfo.key === reqKey ? lastContextInfo : activeCtx;
        updateBadge(curCtx);
        if (menuOpen) renderMenu(curCtx);
      }
    );
  }

  function sendFormat(payload, rowEl) {
    if (rowEl) {
      rowEl.textContent = "";
      const span = document.createElement("span");
      span.className = "item-name";
      span.textContent = "Sent to IDM ✓";
      rowEl.appendChild(span);
    }
    safeSendMessage({ type: "SEND_TO_IDM", payload }, () => {
      setTimeout(() => {
        menuOpen = false;
        if (menuEl) menuEl.classList.remove("open");
      }, 650);
    });
  }

  function makeMenuRow(nameText, tagText, titleAttr, onClick) {
    const row = document.createElement("div");
    row.className = "item";
    const nameSpan = document.createElement("span");
    nameSpan.className = "item-name";
    if (titleAttr) nameSpan.title = titleAttr;
    nameSpan.textContent = nameText;
    const tagSpan = document.createElement("span");
    tagSpan.className = "item-tag";
    tagSpan.textContent = tagText;
    row.appendChild(nameSpan);
    row.appendChild(tagSpan);
    row.addEventListener("click", () => onClick(row));
    return row;
  }

  function renderMenu(ctxArg) {
    if (!menuEl) return;
    const ctx = ctxArg || lastContextInfo || resolveVideoContext(activeMediaEl);
    menuEl.innerHTML = "";

    const hasValidResolved = Boolean(
      resolvedMedia &&
        resolvedMedia.ok &&
        resolvedMedia._contextKey === ctx.key &&
        Array.isArray(resolvedMedia.formats)
    );

    const hdr = document.createElement("div");
    hdr.className = "hdr";
    hdr.textContent =
      (hasValidResolved && resolvedMedia.title) || ctx.title || document.title || "Available Media";
    menuEl.appendChild(hdr);

    let count = 0;

    if (hasValidResolved) {
      const baseTitle = resolvedMedia.title || ctx.title || document.title || "video";
      const safeTitle = baseTitle.replace(/[<>:"/\\|?*]+/g, "_");
      for (const f of resolvedMedia.formats) {
        count++;
        const sz = formatSize(f.filesize);
        const labelText = `${f.label}${sz ? " (" + sz + ")" : ""}`;
        const tagText = (f.ext || "MP4").toUpperCase();
        menuEl.appendChild(
          makeMenuRow(labelText, tagText, "", (row) => {
            sendFormat(
              {
                url: f.target_url || resolvedMedia.page_url || ctx.url || location.href,
                title: resolvedMedia.title || ctx.title || "",
                filename: `${safeTitle}.${f.ext || "mp4"}`,
                referer: location.href,
                media_mode: f.media_mode || "ytdlp",
                media_format: f.format_id || ""
              },
              row
            );
          })
        );
      }
    }

    const otherVideoSrcs = collectOtherVideoSrcs(activeMediaEl);
    const { primary, other } = partitionSniffedMedia(ctx, sniffedMedia, otherVideoSrcs, myFrameId);

    // Direct stream belonging explicitly to activeMediaEl goes right at the top of active video options
    if (ctx.directSrc) {
      count++;
      const matchedSniff = sniffedMedia.find((m) => m.url === ctx.directSrc);
      const nameText = matchedSniff ? matchedSniff.filename : "Direct Video Stream";
      const tagText = matchedSniff ? matchedSniff.label : "VIDEO";
      const mediaMode = matchedSniff
        ? matchedSniff.media_mode || "http"
        : /\.(m3u8)(?:$|[?#])/i.test(ctx.directSrc)
          ? "hls"
          : /\.(mpd)(?:$|[?#])/i.test(ctx.directSrc)
            ? "ytdlp"
            : "http";
      menuEl.appendChild(
        makeMenuRow(nameText, tagText, ctx.directSrc, (row) => {
          sendFormat(
            {
              url: ctx.directSrc,
              filename: matchedSniff ? matchedSniff.filename : "",
              referer: location.href,
              media_mode: mediaMode
            },
            row
          );
        })
      );
    }

    for (const m of primary) {
      count++;
      menuEl.appendChild(
        makeMenuRow(m.filename, m.label, m.filename, (row) => {
          sendFormat(
            {
              url: m.url,
              filename: m.filename,
              referer: m.referer || location.href,
              media_mode: m.media_mode || "http"
            },
            row
          );
        })
      );
    }

    const resolvedMatchesCtx = Boolean(resolvedMedia && resolvedMedia._contextKey === ctx.key);
    if (resolving) {
      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "Detecting video qualities via IDM...";
      menuEl.appendChild(note);
      return;
    }

    if (ctx.canResolveViaYtdlp && (!resolvedMatchesCtx || !resolvedMedia.ok)) {
      if (count === 0) {
        const note = document.createElement("div");
        note.className = "note";
        note.textContent =
          resolvedMatchesCtx && resolvedMedia.error
            ? resolvedMedia.error
            : "Click Scan to detect all video qualities for this video.";
        menuEl.appendChild(note);
      }
      const btn = document.createElement("button");
      btn.className = "scan-btn";
      btn.textContent = "Scan HD / Audio formats via IDM";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        triggerResolve(ctx);
      });
      menuEl.appendChild(btn);
    } else if (!ctx.canResolveViaYtdlp && count === 0) {
      const note = document.createElement("div");
      note.className = "note";
      note.textContent =
        "Open the video post or play/hover the video directly to capture its exact link.";
      menuEl.appendChild(note);
    }

    if (other.length > 0) {
      const subhdr = document.createElement("div");
      subhdr.className = "subhdr";
      subhdr.textContent = "Other streams on this page";
      menuEl.appendChild(subhdr);
      for (const m of other.slice(0, 8)) {
        menuEl.appendChild(
          makeMenuRow(m.filename, m.label, m.filename, (row) => {
            sendFormat(
              {
                url: m.url,
                filename: m.filename,
                referer: m.referer || location.href,
                media_mode: m.media_mode || "http"
              },
              row
            );
          })
        );
      }
    }
  }

  function updateBadge(ctxArg) {
    if (!badgeEl) return;
    const ctx = ctxArg || lastContextInfo || { key: activeContextKey, videoId: "", directSrc: "" };
    const resolvedCount =
      resolvedMedia &&
      resolvedMedia._contextKey === ctx.key &&
      Array.isArray(resolvedMedia.formats)
        ? resolvedMedia.formats.length
        : 0;
    const otherVideoSrcs = collectOtherVideoSrcs(activeMediaEl);
    const { primary, other } = partitionSniffedMedia(ctx, sniffedMedia, otherVideoSrcs, myFrameId);
    const primaryTotal = resolvedCount + primary.length + (ctx.directSrc ? 1 : 0);
    const displayCount = primaryTotal > 0 ? primaryTotal : other.length;
    if (displayCount > 0) {
      badgeEl.textContent = String(displayCount);
      badgeEl.style.display = "inline-block";
    } else {
      badgeEl.style.display = "none";
    }
  }

  function isElementVisibleInViewport(v) {
    if (!v || typeof v.getBoundingClientRect !== "function") return null;
    if (typeof getComputedStyle === "function") {
      try {
        const cs = getComputedStyle(v);
        if (cs && (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0)) {
          return null;
        }
      } catch {
        // ignore detached style check
      }
    }
    const r = v.getBoundingClientRect();
    const vw = typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 1920;
    const vh = typeof window !== "undefined" && window.innerHeight ? window.innerHeight : 1080;
    const visW = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0));
    const visH = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    if (visW < 150 || visH < 90) return null;
    return { rect: r, visW, visH, vw, vh };
  }

  function findBestVideoElement() {
    if (typeof document === "undefined" || !document.querySelectorAll) return null;
    if (
      hoveredMediaEl &&
      hoveredMediaEl.isConnected !== false &&
      (pointerOverPanel || Date.now() - hoveredAt < 3000)
    ) {
      if (isElementVisibleInViewport(hoveredMediaEl)) {
        return hoveredMediaEl;
      }
    }

    const videos = Array.from(document.querySelectorAll("video"));
    let best = null;
    let bestScore = 0;
    for (const v of videos) {
      const vis = isElementVisibleInViewport(v);
      if (!vis) continue;
      const { rect: r, visW, visH, vh } = vis;
      const visArea = visW * visH;
      const rawArea = Math.max(1, r.width * r.height);
      const visRatio = visArea / rawArea;
      const centerY = (Math.max(r.top, 0) + Math.min(r.bottom, vh)) / 2;
      const centerBoost = 1 + 0.4 * Math.max(0, 1 - Math.abs(centerY - vh / 2) / Math.max(1, vh / 2));
      const ready = v.readyState === undefined || v.readyState >= 2;
      const isPlaying = !v.paused && !v.ended && ready;
      const playingBoost = isPlaying ? (v.muted ? 1.35 : 2.2) : 1.0;
      const playedBoost = v === lastPlayedMediaEl && !v.paused ? 1.3 : 1.0;
      const score = visArea * (0.3 + 0.7 * visRatio) * playingBoost * centerBoost * playedBoost;
      if (score > bestScore) {
        bestScore = score;
        best = v;
      }
    }
    if (best) return best;

    const audios = Array.from(document.querySelectorAll("audio[controls]"));
    const vh = typeof window !== "undefined" && window.innerHeight ? window.innerHeight : 1080;
    for (const a of audios) {
      const r = a.getBoundingClientRect();
      if (r.width >= 120 && r.height >= 20 && r.bottom > 0 && r.top < vh) {
        return a;
      }
    }
    return null;
  }

  function reposition() {
    if (!showPanel || hiddenOnSite) {
      hideWidget();
      return;
    }

    let target = null;
    if ((menuOpen || pointerOverPanel) && activeMediaEl && activeMediaEl.isConnected !== false) {
      target = activeMediaEl;
    } else {
      target = findBestVideoElement();
    }

    if (!target) {
      if (activeMediaEl !== null) {
        activeMediaEl = null;
        invalidateResolved("");
      }
      if (!menuOpen) hideWidget();
      return;
    }

    activeMediaEl = target;
    const ctx = resolveVideoContext(target);
    lastContextInfo = ctx;
    if (ctx.key !== activeContextKey) {
      invalidateResolved(ctx.key);
    }
    reportActiveContext(ctx);

    ensureWidget();
    updateBadge(ctx);
    const r = target.getBoundingClientRect();
    const barW = barEl ? barEl.offsetWidth || 168 : 168;
    const top = Math.max(6, Math.min(window.innerHeight - 36, r.top + 8));
    const left = Math.max(6, Math.min(window.innerWidth - barW - 8, r.right - barW - 8));
    hostEl.style.top = `${Math.round(top)}px`;
    hostEl.style.left = `${Math.round(left)}px`;
  }

  function scheduleReposition() {
    if (repositionRaf) return;
    if (typeof requestAnimationFrame === "function") {
      repositionRaf = requestAnimationFrame(() => {
        repositionRaf = 0;
        reposition();
      });
    } else {
      reposition();
    }
  }

  function syncState() {
    safeSendMessage({ type: "GET_TAB_STATE", url: location.href }, (resp) => {
      if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.lastError) return;
      if (!resp) return;
      sniffedMedia = Array.isArray(resp.media) ? resp.media : [];
      showPanel = resp.config ? resp.config.showVideoPanel !== false : true;
      isVideoSite = Boolean(resp.isVideoSite);
      hiddenOnSite = Boolean(resp.hidden);
      if (resp.frameId != null) myFrameId = resp.frameId;
      updateBadge(lastContextInfo);
      reposition();
    });
  }

  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (msg && msg.type === "MEDIA_UPDATED") {
        sniffedMedia = Array.isArray(msg.media) ? msg.media : [];
        updateBadge(lastContextInfo);
        if (menuOpen) renderMenu(lastContextInfo);
        reposition();
      } else if (msg && msg.type === "GET_ACTIVE_VIDEO_CONTEXT") {
        if (activeMediaEl && activeMediaEl.isConnected !== false) {
          const ctx = resolveVideoContext(activeMediaEl);
          sendResponse({ ok: true, context: ctx });
        } else if (typeof window !== "undefined" && window === window.top) {
          const best = findBestVideoElement();
          const ctx = resolveVideoContext(best);
          sendResponse({ ok: Boolean(best), context: ctx });
        }
      }
    });
  }

  const INPAGE_MEDIA_RE = /\.(mp4|webm|mkv|mov|m4v|flv|mp3|m4a|flac|ogg|aac|wav|m3u8|mpd)(?:$|[?#])/i;
  const INPAGE_IGNORE_RE = /\.(ts|m4s|key|vtt|srt)(?:$|[?#])/i;
  const reportedPageUrls = new Set();

  function reportDiscoveredUrls(urls) {
    const fresh = [];
    for (const raw of urls) {
      if (!raw || !/^https?:\/\//i.test(raw)) continue;
      if (INPAGE_IGNORE_RE.test(raw) || !INPAGE_MEDIA_RE.test(raw)) continue;
      if (reportedPageUrls.has(raw)) continue;
      reportedPageUrls.add(raw);
      fresh.push(raw);
    }
    if (fresh.length > 0) {
      safeSendMessage({
        type: "REPORT_PAGE_MEDIA",
        urls: fresh,
        referer: location.href
      });
    }
  }

  function scanDomAndPerformance() {
    const urls = [];
    if (activeMediaEl && activeMediaEl.isConnected !== false) {
      const direct = getDirectVideoSrc(activeMediaEl);
      if (direct) urls.push(direct);
    }
    if (typeof performance !== "undefined" && performance.getEntriesByType) {
      for (const ent of performance.getEntriesByType("resource")) {
        if (ent && ent.name && ent.startTime >= navigationStartMs) {
          urls.push(ent.name);
        }
      }
    }
    reportDiscoveredUrls(urls);
  }

  if (!isTest) {
    if (typeof PerformanceObserver !== "undefined") {
      try {
        const po = new PerformanceObserver((list) => {
          const urls = list.getEntries().map((e) => e && e.name).filter(Boolean);
          reportDiscoveredUrls(urls);
        });
        po.observe({ type: "resource", buffered: false });
      } catch {
        // ignore unsupported observer options
      }
    }

    if (typeof document !== "undefined" && document.addEventListener) {
      document.addEventListener(
        "pointermove",
        (e) => {
          const x = e.clientX;
          const y = e.clientY;
          for (const v of document.querySelectorAll("video")) {
            const vis = isElementVisibleInViewport(v);
            if (!vis) continue;
            const r = vis.rect;
            if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) {
              if (hoveredMediaEl !== v) {
                hoveredMediaEl = v;
                hoveredAt = Date.now();
                scheduleReposition();
              } else {
                hoveredAt = Date.now();
              }
              return;
            }
          }
        },
        { passive: true, capture: true }
      );

      for (const evtName of ["play", "playing", "loadedmetadata", "emptied"]) {
        document.addEventListener(
          evtName,
          (e) => {
            const t = e && e.target;
            if (!t || String(t.tagName).toUpperCase() !== "VIDEO") return;
            if (evtName === "play" || evtName === "playing") {
              lastPlayedMediaEl = t;
            }
            scheduleReposition();
          },
          true
        );
      }
    }

    let lastHref = location.href;
    setInterval(() => {
      if (location.href !== lastHref) {
        lastHref = location.href;
        navigationStartMs = typeof performance !== "undefined" && performance.now ? performance.now() : 0;
        activeMediaEl = null;
        hoveredMediaEl = null;
        lastPlayedMediaEl = null;
        lastContextInfo = null;
        lastReportedContextKey = "";
        invalidateResolved("");
        sniffedMedia = [];
        reportedPageUrls.clear();
        safeSendMessage({ type: "CLEAR_TAB_MEDIA", url: location.href });
        syncState();
      } else {
        reposition();
      }
      scanDomAndPerformance();
    }, 600);

    if (typeof window !== "undefined" && window.addEventListener) {
      window.addEventListener("scroll", scheduleReposition, { passive: true, capture: true });
      window.addEventListener("resize", scheduleReposition, { passive: true });
    }
    if (typeof MutationObserver !== "undefined" && typeof document !== "undefined" && document.documentElement) {
      new MutationObserver(() => {
        scheduleReposition();
        scanDomAndPerformance();
      }).observe(document.documentElement, {
        childList: true,
        subtree: true
      });
    }

    syncState();
    scanDomAndPerformance();
  }

  if (isTest) {
    globalThis.__idmContentTest = {
      canonicalizeUrl,
      extractVideoIdFromUrl,
      isFeedHomepageUrl,
      findLinkInSingleVideoContainer,
      getDirectVideoSrc,
      resolveVideoContext,
      partitionSniffedMedia,
      findBestVideoElement,
      setState: (opts = {}) => {
        if ("hoveredMediaEl" in opts) hoveredMediaEl = opts.hoveredMediaEl;
        if ("hoveredAt" in opts) hoveredAt = opts.hoveredAt;
        if ("pointerOverPanel" in opts) pointerOverPanel = opts.pointerOverPanel;
        if ("lastPlayedMediaEl" in opts) lastPlayedMediaEl = opts.lastPlayedMediaEl;
        if ("isVideoSite" in opts) isVideoSite = opts.isVideoSite;
        if ("myFrameId" in opts) myFrameId = opts.myFrameId;
      }
    };
  }
})();
