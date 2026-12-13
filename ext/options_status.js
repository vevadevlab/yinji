// 選項頁「已儲存」提示：偏好或加密設定寫入 storage 後顯示 2.5 秒（只讀 onChanged，不碰儲存邏輯）。
{
  const status = document.getElementById("yinji-save-status");
  let timer;
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "sync" && area !== "local") {
      return;
    }
    status.textContent = chrome.i18n.getMessage("savedStatus");
    status.classList.add("is-on");
    clearTimeout(timer);
    timer = setTimeout(() => status.classList.remove("is-on"), 2500);
  });
}
