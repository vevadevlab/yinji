// 印記 Yinji：檢視器工具列的「插入頁面／開啟」、照片面板與空白檢視器。全程在本機：檔案只讀進記憶體，不上傳、不寫 console、不進任何儲存區。
// 沒有文件時照片就是新的 PDF、PDF 直接開啟；已有文件時插在目前頁之後（走 app.onSaveAndLoad，不開 enableMerge 的介面）。

import { getDocument } from "pdfjs-lib";
import { currentBytes, pagesKey } from "./pdfstamp_save.js";
import { detectQuad, flatten, inset, isConvex, isWhole, order, place, plan, rotateQuad, scanBase, toPdf, warp } from "./scan_core.js";

const t = key => chrome.i18n.getMessage(key);
const PREVIEW_LONG = 1600; // 預覽用縮圖的長邊
const SOURCE_LONG = 5000; // 原圖長邊上限（輸出最多 3508，再大只是耗記憶體）
const IMAGE_ACCEPT = "image/jpeg,image/png,image/webp,.heic,.heif";

const isPdf = file => file.type === "application/pdf" || /\.pdf$/i.test(file.name);

function canvasOf(width, height) {
  return Object.assign(document.createElement("canvas"), { width, height });
}

const context = canvas => canvas.getContext("2d", { willReadFrequently: true });

function element(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

const button = (id, key, props) => element("button", { id, type: "button", textContent: t(key), ...props });

// 按鈕前面的線條圖示（自繪）。
function icon(d) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  svg.setAttribute("viewBox", "0 0 18 18");
  svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", d);
  svg.append(path);
  return svg;
}
const ROTATE_ICON = "M14.5 9a5.5 5.5 0 1 1-1.9-4.2L15 7m0-3.7V7h-3.7";
const OPEN_ICON = "M10.5 2.5H5A1.5 1.5 0 0 0 3.5 4v10A1.5 1.5 0 0 0 5 15.5h8a1.5 1.5 0 0 0 1.5-1.5V6.5zm0 0v4h4M9 13V8.5M7 10.5l2-2 2 2";

function fileInput(id, accept, onFile) {
  const input = element("input", { id, type: "file", accept, hidden: true });
  input.onchange = () => {
    const [file] = input.files;
    input.value = "";
    if (file) {
      onFile(file);
    }
  };
  document.body.append(input);
  return input;
}

// 面板：左邊原照片與四個可拖的角點，右邊結果；底部取消｜旋轉、去陰影｜加入。
function photoPanel(app, add) {
  let source = null; // 原圖（已依 EXIF 轉正、依按鈕旋轉）
  let small = null; // 預覽用縮圖
  let quad = null; // 四角，source 的像素座標；手動拖過的是 [x, y, true]
  let name = "";
  let busy = false;

  const svgElement = tag => document.createElementNS("http://www.w3.org/2000/svg", tag);
  const stage = child => element("div", { className: "scan-stage" }, child); // 固定大小的欄位，畫面在裡面置中縮放
  const pane = (key, child, props) =>
    element("div", props, element("div", { className: "scan-caption", textContent: t(key) }), stage(child));
  const view = element("canvas", { id: "scan-source" });
  const layer = (id, child) => {
    const svg = svgElement("svg");
    svg.id = id;
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.append(child);
    return svg;
  };
  const dim = svgElement("path"); // 框外壓暗
  const polygon = svgElement("polygon");
  const shade = layer("scan-shade", dim);
  const outline = layer("scan-outline", polygon);
  const handles = [0, 1, 2, 3].map(() => {
    const handle = element("button", { type: "button", className: "scan-handle", tabIndex: -1 });
    handle.setAttribute("aria-label", t("scanCorner"));
    return handle;
  });
  const frame = element("div", { id: "scan-frame" }, view, shade, outline, ...handles);
  const result = element("canvas", { id: "scan-result" });
  result.setAttribute("aria-label", t("scanResult"));
  const hint = element("p", { id: "scan-hint", textContent: t("scanOriginal") }); // 只在沒抓到邊時顯示
  const bad = element("p", { id: "scan-bad", role: "alert", textContent: t("scanBadQuad"), hidden: true });
  const status = element("p", { id: "scan-status", role: "status" });
  const addButton = button("scan-add", "photoCreate", { className: "primary", autofocus: true });
  const rotateButton = button("scan-rotate", "scanRotate");
  rotateButton.prepend(icon(ROTATE_ICON));
  // 分段控制：去陰影（預設）／原色。
  const shadow = button("scan-shadow", "scanShadow");
  const color = button("scan-color", "scanColor");
  const mode = element("div", { className: "scan-mode", role: "group" }, shadow, color);
  const cancelButton = button("scan-cancel", "photoCancel");
  const title = element("h2", { id: "scan-title", textContent: t("photoTitle") });
  const dialog = element("dialog", { id: "pdfstampPhotoDialog" }, title,
    element("div", { className: "scan-panes" },
      pane("scanSource", frame, { id: "scan-original" }),
      pane("scanResult", result, { className: "scan-output" })),
    element("div", { className: "scan-note" }, hint, bad, status),
    element("div", { className: "scan-actions" },
      cancelButton, element("div", { className: "scan-tools" }, rotateButton, mode), addButton));
  dialog.setAttribute("aria-labelledby", title.id);
  document.body.append(dialog);
  const registered = app.overlayManager.register(dialog);
  const shadowOn = () => shadow.getAttribute("aria-pressed") === "true";
  const setShadow = on => {
    shadow.setAttribute("aria-pressed", String(on));
    color.setAttribute("aria-pressed", String(!on));
  };

  function makeSmall() {
    const scale = Math.min(1, PREVIEW_LONG / Math.max(source.width, source.height));
    small = canvasOf(Math.round(source.width * scale), Math.round(source.height * scale));
    const ctx = context(small);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(source, 0, 0, small.width, small.height);
  }

  const wholeQuad = () => [[0, 0], [source.width, 0], [source.width, source.height], [0, source.height]];

  function drawQuad() {
    const points = order(quad).map(([x, y]) => `${x},${y}`).join(" ");
    polygon.setAttribute("points", points);
    dim.setAttribute("d", `M0 0H${source.width}V${source.height}H0ZM${points}Z`);
    handles.forEach((handle, i) => {
      handle.style.left = `${(quad[i][0] / source.width) * 100}%`;
      handle.style.top = `${(quad[i][1] / source.height) * 100}%`;
    });
  }

  function showSource() {
    view.width = small.width;
    view.height = small.height;
    view.getContext("2d").drawImage(small, 0, 0);
    for (const svg of [shade, outline]) {
      svg.setAttribute("viewBox", `0 0 ${source.width} ${source.height}`);
    }
    drawQuad();
  }

  // 拉正（與去陰影），回傳 { canvas, page }。from 是 source 或它的縮圖。
  function render(from) {
    // 四角幾乎就在照片角落（沒抓到邊、輕碰角點）：用整張，不湊 A4，免得變形。
    const whole = isWhole(order(quad), source.width, source.height);
    // 手把與框留在使用者放的位置；只有輸出把拖過的角內收（自動抓到的已收過）。
    const corners = whole ? wholeQuad() : inset(order(quad), source.width, source.height, p => p[2]);
    const scale = from.width / source.width;
    const { width, height, page } = plan(corners, source.width, source.height, !whole);
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    const input = context(from).getImageData(0, 0, from.width, from.height);
    let out = warp(input, corners.map(([x, y]) => [x * scale, y * scale]), w, h);
    if (shadowOn()) {
      out = flatten(out);
    }
    const canvas = canvasOf(w, h);
    context(canvas).putImageData(new ImageData(out.data, w, h), 0, 0);
    return { canvas, page };
  }

  function preview() {
    const ok = isConvex(order(quad));
    bad.hidden = ok;
    addButton.disabled = !ok || busy;
    if (!ok) {
      result.width = result.height = 0;
      return;
    }
    const { canvas, page } = render(small);
    // 照頁面比例畫：看得到留白。
    const scale = Math.max(canvas.width / page[0], canvas.height / page[1]);
    result.width = Math.round(page[0] * scale);
    result.height = Math.round(page[1] * scale);
    const ctx = result.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, result.width, result.height);
    ctx.drawImage(canvas, ...place(canvas.width, canvas.height, [result.width, result.height]));
  }

  function setBusy(value) {
    busy = value;
    for (const control of [addButton, rotateButton, shadow, color, cancelButton, ...handles]) {
      control.disabled = value;
    }
    status.textContent = value ? t("photoProcessing") : "";
  }

  cancelButton.onclick = () => app.overlayManager.close(dialog);
  rotateButton.onclick = () => {
    const turned = canvasOf(source.height, source.width);
    const ctx = context(turned);
    ctx.translate(turned.width, 0);
    ctx.rotate(Math.PI / 2);
    ctx.drawImage(source, 0, 0);
    quad = rotateQuad(quad, source.height);
    source = turned;
    makeSmall();
    showSource();
    preview();
  };
  for (const [control, on] of [[shadow, true], [color, false]]) {
    control.onclick = () => {
      if (shadowOn() !== on) {
        setShadow(on);
        preview();
      }
    };
  }
  handles.forEach((handle, i) => {
    handle.addEventListener("pointerdown", event => {
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      // 抓的位置和角點的差距：拖的時候角點不跳到游標上。
      const rect = frame.getBoundingClientRect();
      const toSource = e => [((e.clientX - rect.left) / rect.width) * source.width, ((e.clientY - rect.top) / rect.height) * source.height];
      const start = toSource(event);
      const offset = [quad[i][0] - start[0], quad[i][1] - start[1]];
      // 抓到的角可能超出照片 5%：範圍要納入它現在的位置，不然一碰就跳回照片邊。
      const [fromX, fromY] = quad[i];
      const clamp = (value, from, max) => Math.min(Math.max(max, from), Math.max(Math.min(0, from), value));
      handle.onpointermove = e => {
        const [x, y] = toSource(e);
        quad[i] = [clamp(x + offset[0], fromX, source.width), clamp(y + offset[1], fromY, source.height), true];
        drawQuad();
      };
      handle.onpointerup = handle.onpointercancel = () => {
        handle.onpointermove = handle.onpointerup = handle.onpointercancel = null;
        preview();
      };
    });
  });
  addButton.onclick = async () => {
    setBusy(true);
    try {
      await new Promise(done => setTimeout(done, 30)); // 讓「處理中」先畫出來
      const { canvas, page } = render(source);
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.92));
      const data = toPdf(new Uint8Array(await blob.arrayBuffer()), canvas.width, canvas.height, page);
      await add(data, `${scanBase(name, t("scanSuffix"))}.pdf`, () => app.overlayManager.close(dialog));
    } catch (reason) {
      window.alert(`${t("photoFailed")}\n${reason.message}`);
    } finally {
      setBusy(false);
      if (source) {
        addButton.disabled = !isConvex(order(quad));
      }
    }
  };

  // 與密碼對話框相同：PDF.js 的編輯器在 window／document 聽按鍵與剪貼事件，面板開著時不可作用到章。
  for (const type of ["keydown", "keyup", "copy", "cut", "paste"]) {
    dialog.addEventListener(type, event => {
      event.stopPropagation();
      if (type === "keydown" && (event.metaKey || event.ctrlKey) && ["s", "p"].includes(event.key.toLowerCase())) {
        event.preventDefault(); // 否則會開瀏覽器自己的「儲存網頁」「列印」
      }
    });
  }
  for (const type of ["dragover", "drop"]) {
    dialog.addEventListener(type, event => event.preventDefault()); // 拖進面板的檔案不可讓瀏覽器打開
  }
  dialog.addEventListener("close", () => {
    source = small = quad = null;
    view.width = result.width = 0;
  });

  return {
    dialog,
    async open(file) {
      const url = URL.createObjectURL(file);
      const picture = new Image();
      try {
        picture.src = url;
        await picture.decode(); // <img> 解碼會依 EXIF 轉正
      } catch {
        window.alert(t("scanDecodeError"));
        return;
      } finally {
        URL.revokeObjectURL(url);
      }
      try {
        await registered;
        const limit = Math.min(1, SOURCE_LONG / Math.max(picture.naturalWidth, picture.naturalHeight));
        source = canvasOf(
          Math.max(1, Math.round(picture.naturalWidth * limit)),
          Math.max(1, Math.round(picture.naturalHeight * limit)));
        const ctx = context(source);
        ctx.fillStyle = "#fff"; // 透明背景當白紙
        ctx.fillRect(0, 0, source.width, source.height);
        ctx.drawImage(picture, 0, 0, source.width, source.height);
        name = file.name;
        makeSmall();
        const found = detectQuad(context(small).getImageData(0, 0, small.width, small.height));
        hint.hidden = !!found;
        quad = found
          ? found.map(([x, y]) => [(x * source.width) / small.width, (y * source.height) / small.height])
          : wholeQuad();
        setShadow(true);
        setBusy(false);
        showSource();
        addButton.textContent = app.pdfDocument ? t("photoInsert") : t("photoCreate"); // 每次打開依目前狀態決定
        await app.overlayManager.open(dialog);
        preview();
      } catch {
        // 記憶體不足之類：不可無聲失敗。
        if (dialog.open) {
          app.overlayManager.close(dialog);
        }
        source = small = quad = null;
        window.alert(t("scanDecodeError"));
      }
    },
  };
}

// 插在目前頁之後。合併會整份重寫：先把未存的章與表單值寫進來源，並記住磁碟上原檔的內容（存檔失敗時寫回）。
async function insertPage(app, data, close) {
  const pdfDocument = app.pdfDocument;
  // 看文件宣告的旗標：getSignatures() 解析不了的簽章也要提醒。
  const { info } = await pdfDocument.getMetadata();
  if (info.IsSignaturesPresent && !window.confirm(t("photoSigned"))) {
    return;
  }
  app.pdfViewer._layerProperties.annotationEditorUIManager?.endCurrentEditing();
  const disk = pdfDocument._pdfStampDisk ?? (await pdfDocument.getData());
  // null＝沿用目前文件；有未存內容時改用寫好的位元組（此時 annotationStorage 不會再套一次）。
  const changed = pdfDocument.annotationStorage.size > 0 || pagesKey(pdfDocument);
  const base = changed ? await currentBytes(pdfDocument) : null;
  const page = app.page;
  const abort = new AbortController();
  app.eventBus.on("pagesinit", () => (app.page = page + 1), { once: true, signal: abort.signal });
  app._yjKeepSidebar = pdfDocument.pagesMapper.pagesNumber > 1; // 單頁變多頁才自動開縮圖窗格（patch.py）
  await app.onSaveAndLoad({
    data: { pageInfos: [{ document: base }, { document: data, insertAfter: page - 1, yjUntrusted: true }] },
  });
  if (app.pdfDocument === pdfDocument) {
    abort.abort();
    delete app._yjKeepSidebar;
    throw new Error("merge");
  }
  app.pdfDocument._pdfStampDisk = disk;
  close();
}

// 要插入的 PDF 先試開：回傳 { reason（不能插入的語系鍵）, signed（它有數位簽章）}。
async function inspectPdf(data) {
  const task = getDocument({ data: data.slice() }); // worker 會拿走緩衝區，給它複本
  let locked = false;
  task.onPassword = () => {
    locked = true;
    task.destroy();
  };
  try {
    const pdfDocument = await task.promise;
    if (await isEncrypted(pdfDocument)) {
      return { reason: "pdfEncrypted" };
    }
    for (let i = 1; i <= pdfDocument.numPages; i++) {
      await pdfDocument.getPage(i);
    }
    const { info } = await pdfDocument.getMetadata();
    return { signed: !!info.IsSignaturesPresent };
  } catch {
    return { reason: locked ? "pdfEncrypted" : "pdfBad" };
  } finally {
    await task.destroy();
  }
}

async function isEncrypted(pdfDocument) {
  const { info } = await pdfDocument.getMetadata();
  return !!info.EncryptFilterName;
}

// blank：分頁沒有帶網址（點工具列圖示開的空白檢視器）。
function pdfStampBindPhoto(app, blank) {
  const toolbarButton = document.getElementById("pdfstampPhoto");
  // 嵌在網頁裡的檢視器不給插入頁面。
  if (window.top !== window) {
    toolbarButton.style.display = "none";
    return;
  }
  const label = () => {
    const text = t(app.pdfDocument ? "toolbarInsert" : "toolbarOpen");
    toolbarButton.title = text;
    toolbarButton.querySelector("span").textContent = text;
  };
  label();
  app.eventBus.on("documentloaded", label);
  app.eventBus.on("documenterror", label);

  let panel = null;
  const getPanel = () =>
    (panel ||= photoPanel(app, async (data, filename, close) => {
      if (app.pdfDocument) {
        await insertPage(app, data, close);
        return;
      }
      close();
      app._mergedDocumentNeedsSaving = true; // 還沒存過的新 PDF：關分頁要提醒
      await app.open({ data, filename });
    }));

  const openPdf = async file => {
    const data = new Uint8Array(await file.arrayBuffer());
    // 檢視器只認 .pdf 結尾的檔名，否則會改叫 document.pdf。沒有原檔位置：儲存是下載，不覆蓋原檔。
    const filename = isPdf(file) && /\.pdf$/i.test(file.name) ? file.name : `${file.name}.pdf`;
    try {
      await app.open({ data, filename });
    } catch {} // 檢視器自己顯示錯誤訊息
  };
  const insertPdf = async file => {
    const data = new Uint8Array(await file.arrayBuffer());
    const { reason, signed } = await inspectPdf(data);
    if (reason) {
      window.alert(t(reason));
      return;
    }
    if (signed && !window.confirm(t("photoSignedInsert"))) {
      return;
    }
    try {
      await insertPage(app, data, () => {});
    } catch {
      window.alert(t("pdfBad"));
    }
  };

  const accept = `${IMAGE_ACCEPT},application/pdf,.pdf`;
  const photoInput = fileInput("pdfstampPhotoFile", accept, file => {
    if (!isPdf(file)) {
      getPanel().open(file);
    } else if (app.pdfDocument) {
      insertPdf(file);
    } else {
      openPdf(file);
    }
  });
  const pick = async () => {
    const { pdfDocument } = app;
    if (pdfDocument && (await isEncrypted(pdfDocument))) {
      window.alert(t("photoEncrypted"));
      return;
    }
    photoInput.click();
  };
  toolbarButton.addEventListener("click", pick);

  // 沒有文件時不列印（Ctrl+P 由列印服務攔下後呼叫 window.print）；面板開著時也不列印。
  const print = window.print;
  window.print = () => {
    if (app.pdfDocument && !panel?.dialog.open) {
      print();
    }
  };

  if (!blank) {
    return;
  }
  const locked = ["pdfstampRedact", "pdfstampSecondaryRedact", "printButton", "downloadButton", "secondaryPrint", "secondaryDownload", "pdfstampEncrypt", "pdfstampSecondaryEncrypt"]
    .map(id => document.getElementById(id));
  locked.forEach(control => (control.disabled = true));

  const openFile = file => (isPdf(file) ? openPdf(file) : getPanel().open(file));
  const openInput = fileInput("pdfstampOpenFile", accept, openFile);
  const choice = button("pdfstampBlankOpen", "scanLink");
  choice.onclick = () => openInput.click();
  const heading = element("h1", { textContent: t("blankTitle") });
  const panelBlank = element("div", { id: "pdfstampBlank" },
    icon(OPEN_ICON), heading, element("p", { textContent: t("scanPick") }), choice);
  document.getElementById("mainContainer").append(panelBlank);
  const highlight = on => {
    panelBlank.classList.toggle("yj-drag", on);
    heading.textContent = t(on ? "blankDrop" : "blankTitle");
  };

  const abort = new AbortController();
  const { signal } = abort;
  window.addEventListener("dragover", event => {
    event.preventDefault();
    if (event.dataTransfer.types.includes("Files")) {
      highlight(true);
    }
  }, { signal });
  // relatedTarget 是 null＝拖出了視窗。
  window.addEventListener("dragleave", event => event.relatedTarget || highlight(false), { signal });
  window.addEventListener("drop", event => {
    event.preventDefault();
    highlight(false);
    const file = event.dataTransfer.files[0];
    if (file && !panel?.dialog.open) {
      openFile(file);
    }
  }, { signal });

  app.eventBus.on("documentloaded", () => {
    abort.abort(); // 有文件之後不接拖放
    panelBlank.remove();
    locked.forEach(control => (control.disabled = false));
  }, { once: true });
}

export { pdfStampBindPhoto };
