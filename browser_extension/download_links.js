const downloadConfigDefaults = {
  autoIntercept: true,
  filterByExt: false,
  extensions: "zip rar 7z exe msi pdf mp4 mkv avi mov wmv webm mp3 flac m4a iso dmg apk tar gz"
};

function matchesExtensionFilter(url, filename, filterText) {
  const allowed = (filterText || "").toLowerCase().split(/[\s,;]+/)
    .map((ext) => ext.replace(/^\./, "")).filter(Boolean);
  if (!allowed.length) return true;
  const candidate = filename || new URL(url).pathname;
  const ext = /\.([a-z0-9]{1,8})$/i.exec(candidate);
  return Boolean(ext && allowed.includes(ext[1].toLowerCase()));
}

if (typeof window !== "undefined") {
  // Leave inline documents and media alone unless the link explicitly requests a download.
  const directDownloadPath = /\.(zip|rar|7z|exe|msi|iso|dmg|apk|tar|gz|bz2|xz|zst|deb|rpm|appimage)$/i;
  let downloadConfig;
  const readDownloadConfig = () => chrome.storage.local.get(downloadConfigDefaults)
    .then((config) => { downloadConfig = config; })
    .catch(() => {});

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && Object.keys(downloadConfigDefaults).some((key) => key in changes)) {
      readDownloadConfig();
    }
  });
  readDownloadConfig();

  window.addEventListener("mousedown", (event) => {
    if (event.altKey) chrome.runtime.sendMessage({ type: "ALT_BYPASS" }).catch(() => {});
  }, true);

  window.addEventListener("click", (event) => {
    if (!downloadConfig?.autoIntercept || !event.cancelable || event.defaultPrevented ||
        event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;

    const link = event.composedPath().find((node) => node instanceof HTMLAnchorElement && node.hasAttribute("href"));
    if (!link) return;
    let url;
    try {
      url = new URL(link.href);
    } catch {
      return;
    }
    if (!["http:", "https:"].includes(url.protocol) || url.hostname === "127.0.0.1") return;

    const filename = link.getAttribute("download");
    // Microsoft Store web installers use product IDs in place of filenames.
    const storeInstaller = url.origin === "https://get.microsoft.com" &&
      /^\/installer\/download\/[a-z0-9]+\/?$/i.test(url.pathname);
    const officeInstaller = url.origin === "https://c2rsetup.officeapps.live.com" &&
      /^\/c2r\/download\.aspx$/i.test(url.pathname);
    if (filename === null && !storeInstaller && !officeInstaller && !directDownloadPath.test(url.pathname)) return;
    const filterFilename = filename || (storeInstaller || officeInstaller ? "installer.exe" : "");
    if (downloadConfig.filterByExt && !matchesExtensionFilter(url.href, filterFilename, downloadConfig.extensions)) return;

    event.preventDefault();
    event.stopImmediatePropagation();
    const sameOrigin = url.origin === location.origin;
    const allowReferrer = !link.relList.contains("noreferrer") &&
      link.referrerPolicy !== "no-referrer" &&
      !(location.protocol === "https:" && url.protocol === "http:");
    const payload = { url: url.href, filename: filename || "" };
    if (allowReferrer) payload.referer = sameOrigin ? location.href.split("#")[0] : location.origin + "/";

    (async () => {
      try {
        const result = await chrome.runtime.sendMessage({ type: "CAPTURE_DOWNLOAD_LINK", payload });
        if (result?.ok) return;
      } catch {
        // The extension may have been reloaded since this page opened.
      }
      window.alert("Could not send the download to IDM. Open IDM or reload this page and try again.");
    })();
  }, true);
}
