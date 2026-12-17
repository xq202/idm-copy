const DEFAULT_EXTS = "zip rar 7z exe msi pdf mp4 mkv avi mov wmv webm mp3 flac m4a iso dmg apk tar gz";

const statusBox = document.getElementById("statusBox");
const mediaList = document.getElementById("mediaList");
const scanVideoBtn = document.getElementById("scanVideoBtn");
const sendPageBtn = document.getElementById("sendPageBtn");
const autoIntercept = document.getElementById("autoIntercept");
const showVideoPanel = document.getElementById("showVideoPanel");
const filterByExt = document.getElementById("filterByExt");
const extensionsInput = document.getElementById("extensionsInput");
const portInput = document.getElementById("portInput");

let activeTab = null;
let activeVideoContext = null;
let sniffedItems = [];
let resolvedFormats = [];
let resolvedPageUrl = "";
let resolvedTitle = "";

function getTargetUrl() {
  if (activeVideoContext && activeVideoContext.url && /^https?:\/\//i.test(activeVideoContext.url)) {
    return activeVideoContext.url;
  }
  return (activeTab && activeTab.url) || "";
}

async function checkStatus(port) {
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/health`);
    const data = await resp.json();
    if (data && data.ok) {
      statusBox.textContent = `Connected to IDM Copy (active: ${data.active_downloads || 0})`;
      statusBox.className = "status ok";
      return;
    }
  } catch {
    // ignore
  }
  statusBox.textContent = `Disconnected — open IDM Copy (port ${port})`;
  statusBox.className = "status err";
}

function makeMediaRow(display, payload) {
  const row = document.createElement("div");
  row.className = "media-item";
  const nameSpan = document.createElement("span");
  nameSpan.className = "media-name";
  nameSpan.title = display;
  nameSpan.textContent = display;
  const btn = document.createElement("button");
  btn.className = "dl-mini";
  btn.textContent = "IDM";
  btn.addEventListener("click", () => {
    chrome.runtime.sendMessage({ type: "SEND_TO_IDM", payload }, () => {
      btn.textContent = "✓";
    });
  });
  row.appendChild(nameSpan);
  row.appendChild(btn);
  return row;
}

function renderMediaList(titlePrefix = "") {
  mediaList.innerHTML = "";
  const targetUrl = getTargetUrl();
  const baseTitle =
    titlePrefix ||
    resolvedTitle ||
    (activeVideoContext && activeVideoContext.title) ||
    (activeTab && activeTab.title) ||
    "video";
  const safeTitle = baseTitle.replace(/[<>:"/\\|?*]+/g, "_");

  const primaryEntries = [];
  const otherEntries = [];

  for (const f of resolvedFormats) {
    primaryEntries.push({
      display: `${f.label} (${(f.ext || "mp4").toUpperCase()})`,
      payload: {
        url: f.target_url || resolvedPageUrl || targetUrl,
        title: baseTitle,
        filename: `${safeTitle}.${f.ext || "mp4"}`,
        referer: (activeTab && activeTab.url) || "",
        media_mode: f.media_mode || "ytdlp",
        media_format: f.format_id || ""
      }
    });
  }

  const activeDirect =
    activeVideoContext && activeVideoContext.directSrc && /^https?:\/\//i.test(activeVideoContext.directSrc)
      ? activeVideoContext.directSrc
      : "";
  if (activeDirect) {
    const matched = sniffedItems.find((m) => m.url === activeDirect);
    primaryEntries.push({
      display: matched ? `${matched.filename} [${matched.label}]` : "Direct Video Stream (Active)",
      payload: {
        url: activeDirect,
        filename: matched ? matched.filename : "",
        referer: (activeTab && activeTab.url) || "",
        media_mode: matched ? matched.media_mode || "http" : "http"
      }
    });
  }

  const activeVid = (activeVideoContext && activeVideoContext.videoId) || "";
  for (const m of sniffedItems) {
    if (activeDirect && m.url === activeDirect) continue;
    const entry = {
      display: `${m.filename} [${m.label}]`,
      payload: {
        url: m.url,
        filename: m.filename,
        referer: m.referer || (activeTab && activeTab.url) || "",
        media_mode: m.media_mode || "http"
      }
    };
    if (activeVid && m.videoId && m.videoId !== activeVid) {
      otherEntries.push(entry);
    } else if (activeVid && m.videoId === activeVid) {
      primaryEntries.push(entry);
    } else if (!activeVid) {
      primaryEntries.push(entry);
    } else {
      otherEntries.push(entry);
    }
  }

  if (primaryEntries.length === 0 && otherEntries.length === 0) {
    mediaList.innerHTML = `<div class="media-item"><span class="media-name" style="color:#64748b">No streams sniffed yet. Click Detect above.</span></div>`;
    return;
  }

  if (activeVideoContext && activeVideoContext.videoId) {
    const ctxHdr = document.createElement("div");
    ctxHdr.className = "media-item";
    ctxHdr.style.background = "#eff6ff";
    const span = document.createElement("span");
    span.className = "media-name";
    span.style.fontWeight = "600";
    span.style.color = "#1d4ed8";
    span.textContent = activeVideoContext.title
      ? `Active video: ${activeVideoContext.title}`
      : `Active video ID: ${activeVideoContext.videoId}`;
    ctxHdr.appendChild(span);
    mediaList.appendChild(ctxHdr);
  }

  for (const ent of primaryEntries) {
    mediaList.appendChild(makeMediaRow(ent.display, ent.payload));
  }

  if (otherEntries.length > 0) {
    const divHdr = document.createElement("div");
    divHdr.className = "media-item";
    divHdr.style.background = "#f8fafc";
    const span = document.createElement("span");
    span.className = "media-name";
    span.style.color = "#64748b";
    span.style.fontSize = "11px";
    span.textContent = "Other streams on this page";
    divHdr.appendChild(span);
    mediaList.appendChild(divHdr);
    for (const ent of otherEntries) {
      mediaList.appendChild(makeMediaRow(ent.display, ent.payload));
    }
  }
}

chrome.storage.local.get(
  {
    port: 16888,
    autoIntercept: true,
    showVideoPanel: true,
    filterByExt: false,
    extensions: DEFAULT_EXTS
  },
  async (cfg) => {
    portInput.value = cfg.port;
    autoIntercept.checked = cfg.autoIntercept;
    showVideoPanel.checked = cfg.showVideoPanel;
    filterByExt.checked = cfg.filterByExt;
    extensionsInput.value = cfg.extensions;
    extensionsInput.disabled = !cfg.filterByExt;
    checkStatus(cfg.port);

    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    activeTab = tab || null;
    if (activeTab) {
      chrome.runtime.sendMessage(
        { type: "GET_TAB_STATE", tabId: activeTab.id, url: activeTab.url },
        (resp) => {
          if (resp) {
            sniffedItems = Array.isArray(resp.media) ? resp.media : [];
            if (resp.activeVideo && !activeVideoContext) {
              activeVideoContext = resp.activeVideo;
            }
            renderMediaList();
          }
        }
      );
      try {
        chrome.tabs.sendMessage(
          activeTab.id,
          { type: "GET_ACTIVE_VIDEO_CONTEXT" },
          (ctxResp) => {
            if (chrome.runtime.lastError) return;
            if (ctxResp && ctxResp.ok && ctxResp.context) {
              activeVideoContext = ctxResp.context;
              renderMediaList();
            }
          }
        );
      } catch {
        // content script may not run on privileged pages
      }
    }
  }
);

autoIntercept.addEventListener("change", () => {
  chrome.storage.local.set({ autoIntercept: autoIntercept.checked });
});

showVideoPanel.addEventListener("change", () => {
  chrome.storage.local.set({ showVideoPanel: showVideoPanel.checked });
});

filterByExt.addEventListener("change", () => {
  extensionsInput.disabled = !filterByExt.checked;
  chrome.storage.local.set({ filterByExt: filterByExt.checked });
});

extensionsInput.addEventListener("change", () => {
  chrome.storage.local.set({ extensions: extensionsInput.value });
});

portInput.addEventListener("change", () => {
  const port = Math.max(1024, Math.min(65535, Number(portInput.value) || 16888));
  portInput.value = port;
  chrome.storage.local.set({ port }, () => checkStatus(port));
});

scanVideoBtn.addEventListener("click", () => {
  const targetUrl = getTargetUrl();
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) return;
  scanVideoBtn.disabled = true;
  scanVideoBtn.textContent = "Scanning...";
  chrome.runtime.sendMessage(
    { type: "RESOLVE_PAGE_MEDIA", url: targetUrl, referer: (activeTab && activeTab.url) || targetUrl },
    (resp) => {
      scanVideoBtn.disabled = false;
      scanVideoBtn.textContent = "Detect Video Qualities (YouTube / Page)";
      if (resp && resp.ok && Array.isArray(resp.formats)) {
        resolvedFormats = resp.formats;
        resolvedPageUrl = resp.page_url || targetUrl;
        resolvedTitle = resp.title || "";
        renderMediaList(resolvedTitle);
      } else {
        mediaList.innerHTML = `<div class="media-item"><span class="media-name" style="color:#b91c1c">${(resp && resp.error) || "No downloadable video detected"}</span></div>`;
      }
    }
  );
});

sendPageBtn.addEventListener("click", () => {
  const targetUrl = getTargetUrl();
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) return;
  chrome.runtime.sendMessage(
    {
      type: "SEND_TO_IDM",
      payload: {
        url: targetUrl,
        title: (activeVideoContext && activeVideoContext.title) || "",
        referer: (activeTab && activeTab.url) || targetUrl
      }
    },
    () => window.close()
  );
});
