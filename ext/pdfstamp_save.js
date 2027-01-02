// file: PDF 的存檔：用系統存檔視窗覆寫原檔。

import {
  getDirectory,
  getFolderFile,
  setDirectory,
  setFolderFile,
} from "../extensions/chromium/options/handle_db.js";

// showSaveFilePicker 之前不能 await，所以資料夾 handle 要先讀進記憶體。
let directory = null;
async function loadDirectory() {
  try {
    directory = await getDirectory();
    // 資料夾被刪除或搬走時，存檔視窗不會報錯、只會開在別處，所以先探一下。
    await directory?.values().next();
  } catch (reason) {
    if (reason.name === "NotFoundError") {
      directory = null;
      await setDirectory(null);
    } else if (reason.name !== "NotAllowedError") {
      console.error(`pdfStampSave: ${reason.name}: ${reason.message}`);
    }
  }
}
// 嵌在網頁裡的檢視器不能開存檔視窗，瀏覽器也不准它讀資料夾設定。
if (window.top === window) {
  localStorage.removeItem("pdfstamp.recentDirs"); // 舊版記過開啟過的資料夾
  loadDirectory();
  new BroadcastChannel("pdfstamp").onmessage = loadDirectory;
  window.addEventListener("focus", loadDirectory);
}

// 記住的原檔 handle（資料夾網址 → handle）：當 startIn 用，存檔視窗就開在原資料夾。
const folderFiles = new Map();
const folderOf = url => new URL(".", url).href;

async function loadFolderFile(url) {
  if (window.top !== window || !url.startsWith("file:")) {
    return;
  }
  const folder = folderOf(url);
  try {
    const handle = await getFolderFile(folder);
    if (handle) {
      folderFiles.set(folder, handle);
    }
  } catch (reason) {
    console.error(`pdfStampSave: ${reason.name}: ${reason.message}`);
  }
}

// 只在確認存回原檔後呼叫；handle 為 null 代表忘掉。
async function rememberFolderFile(url, handle) {
  if (!url.startsWith("file:")) {
    return;
  }
  const folder = folderOf(url);
  if (handle) {
    folderFiles.set(folder, handle);
  } else {
    folderFiles.delete(folder);
  }
  try {
    await setFolderFile(folder, handle);
  } catch (reason) {
    console.error(`pdfStampSave: ${reason.name}: ${reason.message}`);
  }
}

// 瀏覽器拿不到 file: 原檔的 handle，也不給選定檔案的路徑：寫完後重讀原檔比對，相同才算存回原檔。
// fetch 不支援 file:，用 XMLHttpRequest（PDF.js 讀 file: 也是）。讀不到視為沒改到。
function readFile(url) {
  return new Promise(resolve => {
    const request = new XMLHttpRequest();
    request.open("GET", url);
    request.responseType = "arraybuffer";
    request.onload = () => resolve(new Uint8Array(request.response));
    request.onerror = () => resolve(null);
    request.send();
  });
}

async function isWrittenTo(url, data) {
  const now = await readFile(url);
  return now?.length === data.length && now.every((byte, i) => byte === data[i]);
}

// file: 網址轉成本機路徑，給使用者看。
function localPath(url) {
  const { host, pathname } = new URL(url);
  let path = pathname;
  try {
    path = decodeURIComponent(pathname);
  } catch {}
  if (host) {
    return `\\\\${host}${path.replaceAll("/", "\\")}`; // 網路磁碟
  }
  return /^\/[A-Za-z]:/.test(path) ? path.slice(1).replaceAll("/", "\\") : path;
}

// remembered：記住的原檔 handle，優先於預設存檔資料夾。
function pickFile(suggestedName, remembered = null, source = "") {
  const options = {
    suggestedName,
    id: localStorage.getItem("pdfstamp.pickerId") || "pdf-stamp",
    types: [{ description: "PDF", accept: { "application/pdf": [".pdf"] } }],
  };
  if (remembered) {
    return window.showSaveFilePicker({ ...options, startIn: remembered }).catch(reason => {
      if (reason.name === "AbortError" || reason.name === "SecurityError") {
        throw reason;
      }
      // 記住的 handle 已失效：忘掉它，走原本的邏輯（不動預設資料夾）。
      rememberFolderFile(source, null);
      return pickFile(suggestedName);
    });
  }
  const startIn = directory ?? "desktop";
  return window
    .showSaveFilePicker({ ...options, startIn })
    .catch(reason => {
      if (
        startIn === "desktop" ||
        reason.name === "AbortError" ||
        reason.name === "SecurityError"
      ) {
        throw reason;
      }
      // 指定的資料夾已失效：清掉設定，退回桌面。
      directory = null;
      setDirectory(null);
      if (!navigator.userActivation.isActive) {
        throw Object.assign(new Error(chrome.i18n.getMessage("folderUnusable")), { folderUnusable: true });
      }
      return window.showSaveFilePicker({ ...options, startIn: "desktop" });
    });
}

// 拖移、縮放不會通知 viewer，存檔後靠這裡讓標題的「*」重新出現。
let watching = false;
function watchEdits(app) {
  if (watching) {
    return;
  }
  watching = true;
  const refresh = () => {
    if (app._pdfStampSavedHash !== undefined) {
      setTimeout(() => app.setTitle());
    }
  };
  window.addEventListener("pointerup", refresh, true);
  window.addEventListener("keyup", refresh, true);
}

// 存檔視窗選到的是不是原檔。寧可多認（macOS 檔名不分大小寫）：認錯只是不刪檔。
function isSameName(a, b) {
  const fold = name => name.normalize("NFC").toLowerCase();
  return fold(a) === fold(b);
}

// 選到原檔時瀏覽器當下就把它清空，這裡把磁碟上原本應有的內容寫回去。
// 本次工作階段覆寫過就用那一版；否則用 getData()（開檔時的原始位元組，有開啟密碼的仍是原密碼）。
// 不用 saveDocument()：它會把還沒存的章寫進原檔。
async function restoreFile(handle, pdfDocument) {
  let writable = null;
  try {
    const data = pdfDocument._pdfStampDisk ?? (await pdfDocument.getData());
    writable = await handle.createWritable();
    await writable.write(data);
    await writable.close();
    return true;
  } catch {
    await writable?.abort().catch(() => {});
    return false;
  }
}

// 頁面被刪除、重排、貼上後的現況；沒動過（含還原回原狀）是空字串。
function pagesKey(pdfDocument) {
  const mapping = pdfDocument.pagesMapper.getMapping();
  if (!mapping || (mapping.length === pdfDocument.numPages && mapping.every((id, i) => id === i + 1))) {
    return "";
  }
  return mapping.join(",");
}

// 目前看到的文件（頁面順序、章、表單值）的位元組。saveDocument 與 getData 都不理會頁面變動，改過頁面要走 extractPages。
async function currentBytes(pdfDocument) {
  if (pagesKey(pdfDocument)) {
    const { pageInfos, copyLevels } = pdfDocument.pagesMapper.getPageMappingForSaving();
    const data = await pdfDocument.extractPages(pageInfos, copyLevels);
    if (!data) {
      throw new Error(chrome.i18n.getMessage("pagesSaveFailed"));
    }
    return data;
  }
  return pdfDocument.annotationStorage.size > 0 ? pdfDocument.saveDocument() : pdfDocument.getData();
}

// 改過頁面的簽章文件，寫出前先問（簽章會失效）。
async function confirmPages(pdfDocument) {
  if (!pagesKey(pdfDocument)) {
    return true;
  }
  const { info } = await pdfDocument.getMetadata();
  return !info.IsSignaturesPresent || window.confirm(chrome.i18n.getMessage("pagesSigned"));
}

async function pdfStampSave(app) {
  const { pdfDocument } = app;
  const { annotationStorage } = pdfDocument;
  const filename = app._docFilename;
  const source = app._downloadUrl; // file: 網址（呼叫端只在 file: 文件走到這裡）
  const previousHash = app._pdfStampSavedHash;
  let handle = null;
  let writable = null;

  app._saveInProgress = true;
  try {
    // 取消簽章確認就什麼都不做；按「確定」本身是新的手勢，之後仍開得了存檔視窗。
    if (pagesKey(pdfDocument) && !(await confirmPages(pdfDocument))) {
      return;
    }
    // 必須在任何 await 之前呼叫，保住使用者手勢。
    handle = await pickFile(filename, folderFiles.get(folderOf(source)), source);
    // 選定當下瀏覽器就把該檔清空了：寫入成功前一律視為未存。
    app._pdfStampSavedHash = null;
    await app.pdfScriptingManager.dispatchWillSave();
    const { hash } = annotationStorage.serializable;
    const pages = pagesKey(pdfDocument);
    const data = await currentBytes(pdfDocument);
    writable = await handle.createWritable();
    await writable.write(data);
    await writable.close();
    if (!(await isWrittenTo(source, data))) {
      // 存到別的位置了：原檔沒改，回到選定前的狀態。
      app._pdfStampSavedHash = previousHash ?? null;
      watchEdits(app);
      app.setTitle();
      window.alert(chrome.i18n.getMessage("saveElsewhere", [handle.name, localPath(source)]));
      return;
    }
    pdfDocument._pdfStampDisk = data; // 原檔現在的內容；之後存檔失敗時寫回這一版
    rememberFolderFile(source, handle);
    annotationStorage.resetModified();
    app._pdfStampSavedHash = hash;
    app._yjSavedPages = pages;
    delete app._mergedDocumentNeedsSaving;
    watchEdits(app);
    await app.pdfScriptingManager.dispatchDidSave();
  } catch (reason) {
    if (!handle && reason.name === "AbortError") {
      return; // 使用者取消：什麼都不做。
    }
    console.error(`pdfStampSave: ${reason.name}: ${reason.message}`);
    await writable?.abort().catch(() => {});
    if (!handle) {
      window.alert(chrome.i18n.getMessage("pickerFailed", [reason.message]));
      return;
    }
    // 選到原檔：寫回原內容（章仍算未存）。
    const restored = isSameName(handle.name, filename) && (await restoreFile(handle, pdfDocument));
    window.alert(chrome.i18n.getMessage(restored ? "saveRestored" : "saveFailed", [reason.message, handle.name]));
  } finally {
    app._saveInProgress = false;
  }
}

export {
  confirmPages,
  currentBytes,
  pagesKey,
  isSameName,
  isWrittenTo,
  loadFolderFile,
  localPath,
  pdfStampSave,
  pickFile,
  rememberFolderFile,
  restoreFile,
  watchEdits,
};
