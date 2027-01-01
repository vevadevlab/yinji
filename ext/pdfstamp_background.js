// 背景程式啟動時：限制 storage.local 的讀取範圍，並清掉已移除功能留下的設定。
"use strict";
// 固定的開啟密碼與擁有者密碼存在 storage.local：只讓擴充功能自己的頁面讀，內容腳本讀不到。
chrome.storage.local.setAccessLevel?.({ accessLevel: "TRUSTED_CONTEXTS" }).catch(() => {});
// 2026-12-11 移除的功能：檔名後綴、除錯模式。
chrome.storage.local.remove(["yinjiSuffix", "yinjiDebug"]);
chrome.runtime.onStartup.addListener(() => {}); // 瀏覽器啟動時叫醒，執行上面的清除
// 點工具列的印記圖示：開空白檢視器分頁（tabs.create 不需要 tabs 權限）。
chrome.action.onClicked.addListener(() => {
  chrome.tabs.create({ url: chrome.runtime.getURL("content/web/viewer.html") });
});
