(() => {
  const isTest = typeof globalThis !== "undefined" && Boolean(globalThis.__IDM_TEST__);
  if (!isTest && typeof window !== "undefined" && window.__idmCopyPageProbeLoaded) return;
  if (!isTest && typeof window !== "undefined") window.__idmCopyPageProbeLoaded = true;

  const YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;
  const FB_ID_RE = /^\d{8,22}$/;
  const FB_PERMALINK_RE =
    /facebook\.com\/(?:.*\/videos\/(?:pcb\.\d+\/)?\d+|reel\/\d+|watch\/?\?(?:.*&)?v=\d+)/i;

  const FB_ID_KEYS = [
    "videoID",
    "videoId",
    "video_id",
    "videoFBID",
    "selectedVideoId",
    "targetVideoID"
  ];
  const FB_URL_KEYS = ["permalink_url", "videoUrl", "url"];
  const FB_VIDEO_SIGNAL_KEYS = [
    "playable_url",
    "playable_url_quality_hd",
    "browser_native_hd_url",
    "browser_native_sd_url",
    "dash_manifest",
    "sphericalVideoFallbackUrls"
  ];
  const FB_DIRECT_KEYS = [
    "playable_url_quality_hd",
    "browser_native_hd_url",
    "playable_url",
    "browser_native_sd_url"
  ];

  function isHttpUrl(val) {
    return typeof val === "string" && /^https?:\/\//i.test(val.trim());
  }

  function extractYtIdFromUrl(rawUrl) {
    if (typeof rawUrl !== "string" || !rawUrl) return "";
    try {
      const u = new URL(rawUrl, "https://www.youtube.com");
      const v = u.searchParams.get("v");
      if (v && YT_ID_RE.test(v)) return v;
      const m = /\/(?:shorts|embed|live)\/([A-Za-z0-9_-]{11})/.exec(u.pathname);
      if (m && YT_ID_RE.test(m[1])) return m[1];
      if (u.hostname.toLowerCase().includes("youtu.be")) {
        const seg = u.pathname.split("/").filter(Boolean)[0] || "";
        if (YT_ID_RE.test(seg)) return seg;
      }
    } catch {
      // ignore invalid URL
    }
    return "";
  }

  function extractFbIdFromPermalink(rawUrl) {
    if (typeof rawUrl !== "string") return "";
    let m = /\/videos\/(?:pcb\.\d+\/)?(\d{8,22})/i.exec(rawUrl);
    if (m) return m[1];
    m = /\/reel\/(\d{8,22})/i.exec(rawUrl);
    if (m) return m[1];
    m = /[?&]v=(\d{8,22})/i.exec(rawUrl);
    return m ? m[1] : "";
  }

  function extractFbVideoFromObj(rootObj, maxDepth = 4) {
    const out = { videoId: "", permalink: "", directUrl: "" };
    if (!rootObj || typeof rootObj !== "object") return out;

    const visited = new WeakSet();
    const budget = { left: 120 };

    function walk(obj, depth) {
      if (!obj || typeof obj !== "object" || depth > maxDepth || budget.left <= 0) return;
      if (typeof obj.nodeType === "number") return;
      if (visited.has(obj)) return;
      visited.add(obj);
      budget.left -= 1;

      if (Array.isArray(obj)) {
        const len = Math.min(obj.length, 12);
        for (let i = 0; i < len && budget.left > 0; i++) {
          walk(obj[i], depth + 1);
          if (out.videoId && out.directUrl) return;
        }
        return;
      }

      try {
        for (const k of FB_ID_KEYS) {
          if (Object.prototype.hasOwnProperty.call(obj, k)) {
            const val = obj[k] != null ? String(obj[k]).trim() : "";
            if (!out.videoId && FB_ID_RE.test(val)) {
              out.videoId = val;
            }
          }
        }

        const hasVideoSignal = FB_VIDEO_SIGNAL_KEYS.some(
          (k) => Object.prototype.hasOwnProperty.call(obj, k) && Boolean(obj[k])
        );
        if (hasVideoSignal) {
          if (!out.videoId && obj.id != null) {
            const idStr = String(obj.id).trim();
            if (FB_ID_RE.test(idStr)) out.videoId = idStr;
          }
          if (!out.directUrl) {
            for (const dk of FB_DIRECT_KEYS) {
              if (isHttpUrl(obj[dk])) {
                out.directUrl = obj[dk].trim();
                break;
              }
            }
          }
        }

        for (const uk of FB_URL_KEYS) {
          const val = obj[uk];
          if (!out.permalink && typeof val === "string" && FB_PERMALINK_RE.test(val)) {
            out.permalink = val.trim();
            if (!out.videoId) {
              const pid = extractFbIdFromPermalink(out.permalink);
              if (pid) out.videoId = pid;
            }
          }
        }

        if (out.videoId && (out.permalink || out.directUrl)) return;

        const keys = Object.keys(obj);
        const cap = Math.min(keys.length, 40);
        for (let i = 0; i < cap && budget.left > 0; i++) {
          const k = keys[i];
          if (k === "return" || k === "_owner" || k === "stateNode" || k === "parentNode") continue;
          const v = obj[k];
          if (v && typeof v === "object") {
            walk(v, depth + 1);
            if (out.videoId && (out.permalink || out.directUrl)) return;
          }
        }
      } catch {
        // ignore getter exceptions on host/React internals
      }
    }

    walk(rootObj, 0);
    return out;
  }

  function probeYouTube(video, result) {
    const candidates = [];
    const seen = new Set();
    const pushNode = (n) => {
      if (n && !seen.has(n)) {
        seen.add(n);
        candidates.push(n);
      }
    };

    try {
      if (typeof video.closest === "function") {
        for (const sel of [
          ".html5-video-player",
          "#movie_player",
          "ytd-player",
          "ytd-video-preview",
          "#inline-preview-player"
        ]) {
          const el = video.closest(sel);
          if (el) pushNode(el);
        }
      }
      let cur = video;
      for (let d = 0; cur && d < 8; d++, cur = cur.parentElement) {
        if (d > 0 && typeof cur.querySelectorAll === "function" && cur.querySelectorAll("video").length > 1) {
          break;
        }
        pushNode(cur);
      }
    } catch {
      // ignore DOM traversal error
    }

    for (const el of candidates) {
      try {
        const apis = [
          typeof el.getVideoData === "function" ? el : null,
          el.player_ && typeof el.player_.getVideoData === "function" ? el.player_ : null,
          typeof el.getPlayer === "function" ? el.getPlayer() : null
        ];
        for (const player of apis) {
          if (!player) continue;
          const vd = typeof player.getVideoData === "function" ? player.getVideoData() : null;
          if (vd && typeof vd.video_id === "string" && YT_ID_RE.test(vd.video_id)) {
            result.videoId = vd.video_id;
            result.url = `https://www.youtube.com/watch?v=${vd.video_id}`;
            if (typeof vd.title === "string" && vd.title.trim()) {
              result.title = vd.title.trim();
            }
            return true;
          }
          if (typeof player.getVideoUrl === "function") {
            const vid = extractYtIdFromUrl(player.getVideoUrl());
            if (vid) {
              result.videoId = vid;
              result.url = `https://www.youtube.com/watch?v=${vid}`;
              return true;
            }
          }
        }
        const dataVid = el.data && typeof el.data.videoId === "string" ? el.data.videoId.trim() : "";
        if (YT_ID_RE.test(dataVid)) {
          result.videoId = dataVid;
          result.url = `https://www.youtube.com/watch?v=${dataVid}`;
          return true;
        }
      } catch {
        // continue checking other candidate nodes
      }
    }
    return false;
  }

  function probeFacebook(video, result) {
    try {
      let node = video;
      for (let depth = 0; node && depth < 10; depth++, node = node.parentElement) {
        if (depth > 0 && typeof node.querySelectorAll === "function") {
          if (node.querySelectorAll("video").length > 1) break;
        }
        let keys = [];
        try {
          keys = Object.keys(node);
        } catch {
          keys = [];
        }
        for (const k of keys) {
          if (k.startsWith("__reactProps$")) {
            const found = extractFbVideoFromObj(node[k], 4);
            if (found.directUrl && !result.directUrl) result.directUrl = found.directUrl;
            if (found.videoId || found.permalink) {
              result.videoId = found.videoId || extractFbIdFromPermalink(found.permalink);
              result.url =
                found.permalink && (!result.videoId || found.permalink.includes(result.videoId))
                  ? found.permalink
                  : `https://www.facebook.com/watch/?v=${result.videoId}`;
              return true;
            }
          } else if (k.startsWith("__reactFiber$")) {
            let fiber = node[k];
            for (let step = 0; fiber && step < 25; step++, fiber = fiber.return) {
              const found = extractFbVideoFromObj(fiber.memoizedProps || fiber.pendingProps, 4);
              if (found.directUrl && !result.directUrl) result.directUrl = found.directUrl;
              if (found.videoId || found.permalink) {
                result.videoId = found.videoId || extractFbIdFromPermalink(found.permalink);
                result.url =
                  found.permalink && (!result.videoId || found.permalink.includes(result.videoId))
                    ? found.permalink
                    : `https://www.facebook.com/watch/?v=${result.videoId}`;
                return true;
              }
            }
          }
        }
      }
    } catch {
      // ignore fiber inspection errors
    }
    return false;
  }

  function probeDirectPlayer(video, result) {
    try {
      const candidates = [];
      if (isHttpUrl(video.currentSrc)) candidates.push(video.currentSrc.trim());
      if (isHttpUrl(video.src)) candidates.push(video.src.trim());
      if (typeof video.querySelectorAll === "function") {
        for (const s of video.querySelectorAll("source")) {
          if (isHttpUrl(s && s.src)) candidates.push(s.src.trim());
        }
      }

      // HLS.js / Video.js / JWPlayer instances attached in MAIN world
      const hlsUrls = [
        video._hls && video._hls.url,
        video.hls && video.hls.url,
        video.player &&
          video.player.tech_ &&
          video.player.tech_.vhs &&
          video.player.tech_.vhs.playlists &&
          video.player.tech_.vhs.playlists.master &&
          video.player.tech_.vhs.playlists.master.uri
      ];
      for (const u of hlsUrls) {
        if (isHttpUrl(u)) candidates.push(u.trim());
      }

      const vjsEl = typeof video.closest === "function" ? video.closest(".video-js") : null;
      const vjsPlayer = video.player || (vjsEl && vjsEl.player);
      if (vjsPlayer && typeof vjsPlayer.currentSrc === "function") {
        const u = vjsPlayer.currentSrc();
        if (isHttpUrl(u)) candidates.push(u.trim());
      }

      if (typeof window !== "undefined" && typeof window.jwplayer === "function") {
        const jwEl = typeof video.closest === "function" ? video.closest(".jwplayer") : null;
        const jwId = video.id || (jwEl && jwEl.id) || "";
        if (jwId) {
          const item = window.jwplayer(jwId)?.getPlaylistItem?.();
          if (item && isHttpUrl(item.file)) candidates.push(item.file.trim());
        }
      }

      if (!result.directUrl && candidates.length > 0) {
        result.directUrl = candidates[0];
      }
    } catch {
      // ignore direct player probing errors
    }
  }

  function probeVideoElement(video) {
    const result = { url: "", videoId: "", directUrl: "", title: "" };
    if (!video) return result;
    const host =
      (typeof location !== "undefined" && location.hostname ? location.hostname : "").toLowerCase();

    if (
      host.includes("youtube.com") ||
      host.includes("youtu.be") ||
      host.includes("youtube-nocookie.com")
    ) {
      probeYouTube(video, result);
    } else if (host.includes("facebook.com") || host.includes("fb.watch")) {
      probeFacebook(video, result);
    }

    probeDirectPlayer(video, result);
    return result;
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("idm-probe-video", () => {
      try {
        const video =
          typeof document !== "undefined" && document.querySelector
            ? document.querySelector('[data-idm-probe="1"]')
            : null;
        if (!video) return;
        const result = probeVideoElement(video);
        video.setAttribute("data-idm-probe-result", JSON.stringify(result));
      } catch {
        // ignore probe dispatch errors
      }
    });
  }

  if (isTest) {
    globalThis.__idmPageProbeTest = {
      probeVideoElement,
      extractFbVideoFromObj,
      extractYtIdFromUrl
    };
  }
})();
