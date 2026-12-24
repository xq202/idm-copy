const statusText = document.getElementById("status");
const retryButton = document.getElementById("retry");
let sending = false;
let sent = false;

async function sendDownload() {
  if (sending || sent) return;
  sending = true;
  retryButton.hidden = true;
  statusText.textContent = "Đang gửi link đến IDM…";
  try {
    const url = "https://c2rsetup.officeapps.live.com/c2r/download.aspx" + location.search;
    const result = await chrome.runtime.sendMessage({
      type: "CAPTURE_DOWNLOAD_LINK",
      payload: { url }
    });
    if (!result?.ok) throw new Error("IDM unavailable");
    sent = true;
    statusText.textContent = "Đã gửi link đến IDM. Bạn có thể đóng tab này.";
  } catch {
    statusText.textContent = "Không kết nối được với IDM. Hãy mở IDM và thử lại.";
    retryButton.hidden = false;
  } finally {
    sending = false;
  }
}

retryButton.addEventListener("click", sendDownload);
sendDownload();
