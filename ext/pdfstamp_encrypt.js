// 印記 Yinji：加密另存。壓平章、AES-256（R6）加密、讀回驗證通過才寫檔。開啟密碼預設不設，只鎖權限。
// 密碼不寫 console、不進任何檔案；qpdf 輸出一律靜音（見 qpdf_worker.js）。
// 注意：JS 字串無法清零，下面的 fill("") 只清掉參數陣列的副本，密碼字串本身要等垃圾回收。

import { outputName } from "./yinji_name.js";
import { matchesView } from "./yinji_same.js";
import {
  confirmPages,
  currentBytes,
  pagesKey,
  isSameName,
  isWrittenTo,
  loadFolderFile,
  localPath,
  pickFile,
  rememberFolderFile,
  restoreFile,
  watchEdits,
} from "./pdfstamp_save.js";
import { pdfStampBindSecurity } from "./pdfstamp_security.js";

const t = (key, args) => chrome.i18n.getMessage(key, args);

// showSaveFilePicker 之前不能 await，所以開啟密碼模式與「這次能不能存」的判斷要先讀進記憶體；
// 固定密碼本身只在用到的那一刻才留在變數裡（這裡讀了只算布林值）。
let openMode = "none"; // "none"＝不設；"prompt"＝每次輸入；"fixed"＝固定一組
let blocker = null; // null＝可存；否則是要顯示的訊息鍵
function loadSettings() {
  chrome.storage.local.get(["yinjiOpenMode", "yinjiOpenPassword", "yinjiOwnerPassword"]).then(values => {
    openMode = values.yinjiOpenMode ?? "none";
    blocker = null;
    if (openMode === "fixed") {
      const open = (values.yinjiOpenPassword ?? "").normalize("NFKC");
      if (!open) {
        blocker = "encryptNoFixedPassword";
      } else if (isOwnerPassword(open, values.yinjiOwnerPassword)) {
        blocker = "errSamePassword";
      }
    }
  });
}
if (window.top === window) {
  loadSettings();
  chrome.storage.onChanged.addListener((_changes, area) => {
    if (area === "local") {
      loadSettings();
    }
  });
}

// 開啟密碼（已 NFKC）和擁有者密碼相同時，權限限制會失效。
function isOwnerPassword(userPassword, ownerPassword) {
  return !!ownerPassword && userPassword === ownerPassword.normalize("NFKC");
}

// 失敗訊息附的階段代碼：
// E1 存檔視窗　E2 讀設定／輸入密碼　E3 pdf.js 取得文件內容　E4 qpdf 壓平＋加密　E5 讀回驗證
// E6 Worker（建立、載入、逾時、錯誤）　E7 建立寫入串流　E8 寫入　E9 關閉寫入串流
// 原因只收白名單格式（結束碼、固定代號、驗證欄位名稱、例外類別名稱），例外訊息等自由文字一律不顯示。
const WHY_RE = /^(?:(?:exit|json-exit|no-password-open-exit)--?\d+(?:-no-output)?|worker-(?:timeout|error|messageerror)|mismatch:[A-Za-z.]+(?:,[A-Za-z.]+)*|[A-Z][A-Za-z]{2,39})$/;

function stageError(stage, why) {
  return Object.assign(new Error(why), { stage, why });
}

// 沿用原本的例外，只補上階段代碼與原因（已有代碼的不改）。
async function inStage(stage, work) {
  try {
    return await work();
  } catch (reason) {
    if (reason && typeof reason === "object" && !reason.stage) {
      reason.stage = stage;
      reason.why = reason.name; // 只取類別名稱，不取訊息
    }
    throw reason;
  }
}

// Worker 逾時：基礎 60 秒，每 10 MB 再加 10 秒（實測 54 MB 約 1.7 秒，這是卡死時的上限）。
// yinjiWorkerTimeoutMs 只給測試縮短逾時用。
const WORKER_TIMEOUT_BASE_MS = 60_000;
const WORKER_TIMEOUT_PER_10MB_MS = 10_000;
function workerTimeout(bytes) {
  return globalThis.yinjiWorkerTimeoutMs ?? WORKER_TIMEOUT_BASE_MS + Math.ceil(bytes / 10_000_000) * WORKER_TIMEOUT_PER_10MB_MS;
}

// 一次 qpdf 呼叫＝一個新 Worker，用完 terminate。
// output 是 qpdf 寫出結果的路徑（/out.pdf，或讀回驗證用的 /out.json）。
function runQpdf(input, args, output = "/out.pdf") {
  // 有警告但成功時 qpdf 結束碼是 3（例如 macOS Quartz 產生的 PDF 有「object has offset 0」，qpdf 會自行修正）。
  // --warning-exit-0 讓這種情況回 0，真正的錯誤（2，含密碼錯誤與壞檔）不受影響；警告文字一律不外流。
  // 插在輸入檔之後，與呼叫端的 args 同一個陣列，呼叫端事後 fill("") 仍會清掉。2026-12-10 實測 WASM qpdf 12.2.0；2026-12-11 自編 12.4.3 經 qpdf-build/smoke-test.mjs 對照，--json 欄位與結束碼與 12.2.0 相同（warning-exit-0、密碼錯誤回 2 皆同）。
  args.splice(1, 0, "--warning-exit-0");
  return new Promise((resolve, reject) => {
    const worker = new Worker(chrome.runtime.getURL("content/web/qpdf_worker.js"));
    const timer = setTimeout(() => done(reject, stageError("E6", "worker-timeout")), workerTimeout(input.length));
    function done(fn, value) {
      clearTimeout(timer);
      worker.terminate();
      fn(value);
    }
    worker.onmessage = ({ data }) => done(resolve, data);
    // 不讓錯誤文字（可能含參數）進 console；error 與 messageerror 都當失敗。
    worker.onerror = event => {
      event.preventDefault();
      done(reject, stageError("E6", "worker-error"));
    };
    worker.onmessageerror = () => done(reject, stageError("E6", "worker-messageerror"));
    const copy = input.slice();
    worker.postMessage({ input: copy.buffer, args, output }, [copy.buffer]);
  });
}

// 讀回驗證：R6／AESv3、權限位、頁數、用開啟密碼（或空密碼）可開且不是靠擁有者密碼；
// 有開啟密碼時，沒有密碼必須打不開。
// 用 --json 把結果寫成檔案再解析，不依賴 stdout（qpdf 的輸出一律靜音）。
const EXPECTED_CAPABILITIES = {
  accessibility: true,
  extract: false,
  modify: false,
  modifyannotations: false,
  modifyassembly: false,
  modifyforms: false,
  modifyother: false,
  printhigh: true,
  printlow: true,
};

async function verify(data, userPassword, pages) {
  const args = ["/in.pdf", "--json=latest", "--json-key=encrypt", "--json-key=pages"];
  if (userPassword) {
    args.push(`--password=${userPassword}`);
  }
  args.push("--", "/out.json");
  const { code, out } = await runQpdf(data, args, "/out.json");
  args.fill(""); // 只清掉參數陣列的副本；密碼字串本身無法清零
  if (code !== 0 || !out) {
    throw stageError("E5", `json-exit-${code}`);
  }
  const { encrypt, pages: list } = JSON.parse(new TextDecoder().decode(out));
  const { capabilities, parameters } = encrypt;
  // 只列出沒通過的檢查項目名稱（固定清單，不含值）。
  const failed = Object.entries({
    encrypted: [encrypt.encrypted, true],
    // 開啟密碼（或空密碼）能開，而且不是靠擁有者密碼開的；否則權限限制形同虛設。
    userpasswordmatched: [encrypt.userpasswordmatched, true],
    ownerpasswordmatched: [encrypt.ownerpasswordmatched, false],
    R: [parameters.R, 6],
    bits: [parameters.bits, 256],
    method: [parameters.method, "AESv3"],
    streammethod: [parameters.streammethod, "AESv3"],
    stringmethod: [parameters.stringmethod, "AESv3"],
    pages: [list.length, pages],
    ...Object.fromEntries(Object.entries(EXPECTED_CAPABILITIES).map(([key, value]) => [`cap.${key}`, [capabilities[key], value]])),
  }).filter(([, [actual, expected]]) => actual !== expected);
  if (failed.length) {
    throw stageError("E5", `mismatch:${failed.map(([key]) => key).join(",")}`);
  }
  if (userPassword) {
    // 沒有密碼必須開不起來（qpdf 以結束碼 2 回報密碼錯誤）。
    const locked = await runQpdf(data, ["/in.pdf", "--show-npages"]);
    if (locked.code !== 2) {
      throw stageError("E5", `no-password-open-exit-${locked.code}`);
    }
  }
}

function randomOwnerPassword() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  const password = btoa(String.fromCharCode(...bytes));
  bytes.fill(0); // 只清掉位元組陣列；base64 字串無法清零
  return password;
}

// 每次加密輸入開啟密碼：輸入兩次。取消回傳 null。ownerPassword 用來擋下與擁有者密碼相同的輸入。
// 必須在開存檔視窗之前問：瀏覽器在存檔視窗確認取代時就清空該檔，之後才問的話，
// 對話框開著時關分頁或重整，原檔會停在空檔。按「確定」本身是新的使用者手勢，之後仍開得了存檔視窗。
function askPassword(ownerPassword) {
  return new Promise(resolve => {
    const dialog = document.createElement("dialog");
    dialog.id = "pdfstampPasswordDialog";
    const form = document.createElement("form");
    form.method = "dialog";
    const add = (tag, props) => {
      const element = Object.assign(document.createElement(tag), props);
      form.append(element);
      return element;
    };
    add("div", { className: "yj-lock" }).setAttribute("aria-hidden", "true");
    add("h3", { textContent: t("promptTitle") });
    add("p", { id: "pdfstampPromptWarning", textContent: t("warnPrompt") });
    add("label", { htmlFor: "pdfstampPw1", textContent: t("promptPassword") });
    const first = add("input", { type: "password", id: "pdfstampPw1", autocomplete: "off" });
    add("label", { htmlFor: "pdfstampPw2", textContent: t("promptConfirm") });
    const second = add("input", { type: "password", id: "pdfstampPw2", autocomplete: "off" });
    const problem = add("p", { id: "pdfstampPromptError", role: "alert" });
    // 錯誤寫在出錯的欄位下方。
    const fail = (field, key) => {
      for (const input of [first, second]) {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
      }
      field.setAttribute("aria-invalid", "true");
      field.setAttribute("aria-describedby", problem.id);
      field.after(problem);
      problem.textContent = t(key);
      field.focus();
    };
    const actions = add("div", { className: "yj-actions" });
    const cancel = Object.assign(document.createElement("button"),
      { type: "button", id: "pdfstampPromptCancel", textContent: t("promptCancel") });
    const ok = Object.assign(document.createElement("button"),
      { type: "submit", id: "pdfstampPromptOk", textContent: t("promptOk") });
    actions.append(ok, cancel);
    dialog.append(form);
    document.body.append(dialog);
    let result = null;
    ok.onclick = event => {
      event.preventDefault();
      const entered = first.value.normalize("NFKC");
      if (!entered || entered !== second.value.normalize("NFKC")) {
        fail(entered ? second : first, entered ? "promptMismatch" : "promptEmpty");
        return;
      }
      if (isOwnerPassword(entered, ownerPassword)) {
        fail(first, "errSamePassword");
        return;
      }
      result = entered;
      dialog.close();
    };
    cancel.onclick = () => dialog.close();
    dialog.addEventListener("close", () => {
      first.value = second.value = "";
      dialog.remove();
      resolve(result); // Esc 也走這裡，result 維持 null
    });
    // PDF.js 的編輯器在 window／document 上聽按鍵與剪貼事件，章是選取狀態時，在密碼欄按全選、
    // 刪除、貼上、Esc 會作用到章而不是欄位。事件停在對話框，不往外傳。
    for (const type of ["keydown", "keyup", "copy", "cut", "paste"]) {
      dialog.addEventListener(type, event => {
        event.stopPropagation();
        if (type === "keydown" && (event.metaKey || event.ctrlKey) && ["s", "p"].includes(event.key.toLowerCase())) {
          event.preventDefault(); // 否則會開瀏覽器自己的「儲存網頁」「列印」
        }
      });
    }
    dialog.showModal();
    first.focus();
  });
}

// 刪掉選存檔時瀏覽器已建立的空檔；不支援或失敗回傳 false（呼叫端要如實告知使用者）。
async function removeFile(handle) {
  if (typeof handle?.remove !== "function") {
    return false;
  }
  try {
    await handle.remove();
    return true;
  } catch {
    return false;
  }
}

// 長時間處理中的對話框（加密另存、縮小檔案）：擋住操作，Esc 不關。
function busyDialog() {
  const dialog = Object.assign(document.createElement("dialog"), { id: "pdfstampBusy", textContent: t("photoProcessing") });
  dialog.addEventListener("cancel", event => event.preventDefault());
  dialog.addEventListener("keydown", event => {
    event.stopPropagation();
    if ((event.metaKey || event.ctrlKey) && ["s", "p"].includes(event.key.toLowerCase())) {
      event.preventDefault(); // 否則會開瀏覽器自己的「儲存網頁」「列印」
    }
  });
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

async function pdfStampEncryptSave(app) {
  if (app._saveInProgress || !app.pdfDocument) {
    return;
  }
  // 先擋下一定會失敗的設定，免得先建出檔案再報錯。
  if (blocker) {
    window.alert(t(blocker));
    return;
  }
  const { pdfDocument } = app;
  const filename = app._docFilename;
  const source = app._downloadUrl;
  let handle = null;
  let writable = null;
  let busy = null;
  let intact = false; // 選到原檔：原內容已寫回，之後還沒被取代
  let userPassword = "";
  let previousHash; // 選到原檔前的已存狀態
  app._saveInProgress = true;
  try {
    if (pagesKey(pdfDocument) && !(await confirmPages(pdfDocument))) {
      return;
    }
    if (openMode === "prompt") {
      const { yinjiOwnerPassword } = await inStage("E2", () => chrome.storage.local.get("yinjiOwnerPassword"));
      const entered = await askPassword(yinjiOwnerPassword);
      if (entered === null) {
        return; // 取消：還沒開存檔視窗，什麼都沒動。
      }
      userPassword = entered;
    }
    // 開存檔視窗前不能有耗時的 await（要保住使用者手勢）。
    handle = await inStage("E1", () => pickFile(outputName(filename)));
    if (isSameName(handle.name, filename)) {
      previousHash = app._pdfStampSavedHash;
      app._pdfStampSavedHash = null; // 選定當下原檔就被清空：寫入成功前一律視為未存
    }
    busy = busyDialog(); // 逐頁比對在長文件要一段時間
    // 選到原檔：先把原內容寫回去，之後比對、加密期間磁碟上是完整的（最後的寫入到 close 才取代檔案）。
    if (isSameName(handle.name, filename)) {
      intact = await restoreFile(handle, pdfDocument);
      if (!intact) {
        throw stageError("E7", "RestoreFailed");
      }
    }
    const stored = await inStage("E2", () => chrome.storage.local.get(["yinjiOpenPassword", "yinjiOwnerPassword"]));
    if (openMode === "fixed") {
      userPassword = (stored.yinjiOpenPassword ?? "").normalize("NFKC");
      if (!userPassword) {
        throw Object.assign(new Error("fixed"), { noFixed: true });
      }
    }
    const pages = pdfDocument.pagesMapper.pagesNumber;
    const order = pagesKey(pdfDocument);
    const { hash } = pdfDocument.annotationStorage.serializable; // 寫出的是這一版；之後的改動仍算未存
    const edited = !!(order || pdfDocument.annotationStorage.size);
    const data = await inStage("E3", () => currentBytes(pdfDocument));
    // 先讓 qpdf 原樣重寫一次（壞檔在這裡修復），確認和畫面一致，之後壓平與加密都以這份為準。
    const clean = await inStage("E4", async () => {
      const result = await runQpdf(data, ["/in.pdf", "--", "/out.pdf"]);
      if (result.code !== 0 || !result.out) {
        throw stageError("E4", `exit-${result.code}${result.out ? "" : "-no-output"}`);
      }
      return result.out;
    });
    await inStage("E5", async () => {
      if (!(await matchesView(pdfDocument, edited, data, clean))) {
        throw stageError("E5", "mismatch:content");
      }
    });
    const args = [
      "/in.pdf",
      "--flatten-annotations=print",
      "--encrypt",
      `--user-password=${userPassword}`,
      `--owner-password=${stored.yinjiOwnerPassword || randomOwnerPassword()}`,
      "--bits=256",
      "--print=full",
      "--extract=n",
      "--modify=none",
      "--annotate=n",
      "--form=n",
      "--assemble=n",
      "--accessibility=y",
      "--",
      "/out.pdf",
    ];
    const encrypted = await inStage("E4", async () => {
      const result = await runQpdf(clean, args);
      args.fill(""); // 只清掉參數陣列的副本；密碼字串本身無法清零
      if (result.code !== 0 || !result.out) {
        throw stageError("E4", `exit-${result.code}${result.out ? "" : "-no-output"}`);
      }
      return result.out;
    });
    await inStage("E5", () => verify(encrypted, userPassword, pages));
    writable = await inStage("E7", () => handle.createWritable());
    await inStage("E8", () => writable.write(encrypted));
    await inStage("E9", () => writable.close());
    intact = false;
    if (isSameName(handle.name, filename)) {
      // file: 文件要重讀確認：同名檔可能在別的資料夾。
      busy.remove();
      const local = source.startsWith("file:");
      if (local && !(await isWrittenTo(source, encrypted))) {
        app._pdfStampSavedHash = previousHash; // 原檔沒改
        app.setTitle();
        window.alert(t("encryptElsewhere", [handle.name, localPath(source)]));
        return;
      }
      pdfDocument._pdfStampDisk = encrypted;
      app._pdfStampSavedHash = hash; // 原檔已含章（加密版）
      app._yjSavedPages = order;
      rememberFolderFile(source, handle);
      watchEdits(app);
      app.setTitle();
    }
  } catch (reason) {
    if (!handle && reason.name === "AbortError") {
      return; // 使用者取消存檔視窗：什麼都不做。
    }
    await writable?.abort().catch(() => {});
    busy?.remove();
    // 選到原檔：不能刪，寫回原內容。其他檔名：刪掉，不留空檔。
    const original = handle !== null && isSameName(handle.name, filename);
    // 先前已寫回、之後沒被取代（寫入串流要到 close 成功才換掉檔案）：這次寫不回去也還是完整的。
    const restored = original && ((await restoreFile(handle, pdfDocument)) || intact);
    if (original) {
      if (restored) {
        app._pdfStampSavedHash = previousHash; // 原檔寫回了：回到選定前的狀態（沒救回來維持未存）
      }
      app.setTitle();
    }
    const removed = handle && !original ? await removeFile(handle) : true;
    const code = reason.stage ? t("encryptCode", [`${reason.stage} ${WHY_RE.test(reason.why) ? reason.why : "Error"}`]) : "";
    const message = original
      ? t(restored ? "encryptRestored" : "encryptRestoreFailed", [handle.name]) + code
      : !removed
        ? t("encryptLeftover", [handle.name]) + code
        : reason.noFixed || reason.folderUnusable
          ? t(reason.noFixed ? "encryptNoFixedPassword" : "folderUnusable")
          : t("encryptFailed") + code;
    window.alert(message);
  } finally {
    busy?.remove();
    userPassword = "";
    app._saveInProgress = false;
  }
}

function pdfStampBindEncrypt(app) {
  pdfStampBindSecurity(app);
  // showSaveFilePicker 之前不能 await：開文件時（以及切回分頁時）先把記住的原檔 handle 讀進記憶體。
  const load = () => loadFolderFile(app._downloadUrl);
  app.eventBus.on("documentloaded", load);
  window.addEventListener("focus", load);
  for (const id of ["pdfstampEncrypt", "pdfstampSecondaryEncrypt"]) {
    const button = document.getElementById(id);
    // 嵌在網頁裡的檢視器不能開存檔視窗，也讀不到設定：不給加密按鈕。
    if (window.top !== window) {
      button.style.display = "none";
      continue;
    }
    button.title = t("encryptButton");
    button.querySelector("span").textContent = t("encryptButton");
    button.addEventListener("click", () => pdfStampEncryptSave(app));
  }
}

export { busyDialog, pdfStampBindEncrypt, removeFile, runQpdf };
