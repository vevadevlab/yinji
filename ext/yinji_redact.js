// 印記 Yinji：打馬賽克。在頁面上拉框，另存新檔：整份文件每一頁都重畫成圖片（框內蓋上自製的灰階馬賽克），
// 新檔只由這些圖片組成，不帶任何原始物件（文字、字型、註記、表單、附件、書籤、屬性、XMP、結構樹）。
// 畫的是檢視器裡看到的那份文件；寫出前重新打開新檔檢查，沒過就不寫檔。

import { AnnotationMode } from "pdfjs-lib";
import { removeFile } from "./pdfstamp_encrypt.js";
import { currentBytes, isSameName, pagesKey, pickFile, restoreFile } from "./pdfstamp_save.js";
import { scanBase, toPdfPages } from "./scan_core.js";
import { openDocument } from "./yinji_same.js";

const t = (key, args) => chrome.i18n.getMessage(key, args);
const DPI = 200;
const MAX_PIXELS = 16_000_000; // 超大頁（工程圖）的上限
const MAX_SIDE = 16384; // 極窄長的頁：單邊超過瀏覽器的畫布上限會畫成空白
// 馬賽克：純由格子座標算出，和框下內容無關。範圍對齊 JPEG 的最大編碼區塊（16 像素），
// 裡面的像素只由圖案決定，解碼後和圖案幾乎一樣，檢查的容許值才能壓得很小。
const ALIGN = 16;
const MARGIN = 2; // 框外多蓋的像素：字的抗鋸齒邊與取整
const CELL_PT = 8.64; // 方塊邊長（紙面約 3 mm；200 dpi 下 24 像素，8 的倍數：JPEG 區塊內只有一個色調）
const TONES = [96, 128, 160, 192]; // 和白紙、黑字都分得清楚
const TOLERANCE = 8; // 檢查容許的 JPEG 誤差（每個色版）

// 擋下來的原因（訊息鍵）；其他例外一律回報「遮蔽失敗」。
const refuse = key => Object.assign(new Error(key), { yjKey: key });
const normalize = text => text.normalize("NFKC").replace(/\s+/g, "").toLowerCase();

// ---- 頁面 ----

// rect：[x1, y1, x2, y2]，PDF 使用者座標。
const inside = ([x, y], [x1, y1, x2, y2]) => x >= x1 && x <= x2 && y >= y1 && y <= y2;
const overlaps = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
const normalized = ([a, b, c, d]) => [Math.min(a, c), Math.min(b, d), Math.max(a, c), Math.max(b, d)];

const onViewport = (viewport, [x1, y1, x2, y2]) =>
  normalized([...viewport.convertToViewportPoint(x1, y1), ...viewport.convertToViewportPoint(x2, y2)]);

const scaleFor = page => {
  const { width, height } = page.getViewport({ scale: 1 });
  return Math.min(DPI / 72, Math.sqrt(MAX_PIXELS / (width * height)), MAX_SIDE / Math.max(width, height));
};

async function renderPage(page, scale, options = {}) {
  const viewport = page.getViewport({ scale });
  const canvas = Object.assign(document.createElement("canvas"), {
    width: Math.max(1, Math.round(viewport.width)), height: Math.max(1, Math.round(viewport.height)),
  });
  await page.render({ canvas, viewport, background: "#fff", ...options }).promise;
  return { canvas, viewport };
}

// ---- 馬賽克 ----

const tone = (column, row) => {
  let hash = (Math.imul(column, 374761393) + Math.imul(row, 668265263)) | 0;
  hash = Math.imul(hash ^ (hash >>> 13), 1274126177);
  return TONES[(hash >>> 16) & 3];
};

// 框在輸出圖片上蓋住的範圍（像素，向外取整；每邊至少兩格）與方塊邊長。viewport：輸出用的那個。
function mosaicArea(viewport, rect) {
  const [x1, y1, x2, y2] = onViewport(viewport, rect);
  const cell = Math.max(8, Math.round((CELL_PT * viewport.scale) / 8) * 8);
  const left = Math.floor((x1 - MARGIN) / ALIGN) * ALIGN;
  const top = Math.floor((y1 - MARGIN) / ALIGN) * ALIGN;
  const right = Math.max(Math.ceil((x2 + MARGIN) / ALIGN) * ALIGN, left + 2 * cell);
  const bottom = Math.max(Math.ceil((y2 + MARGIN) / ALIGN) * ALIGN, top + 2 * cell);
  return { area: [left, top, right, bottom], cell };
}

// 格線從頁面左上角起算：重疊的框圖案一致。map：輸出像素 → 畫布座標（畫面預覽用）。
function paintMosaic(context, { area: [left, top, right, bottom], cell }, map = box => box) {
  const first = from => Math.floor(Math.max(0, from) / cell) * cell;
  for (let y = first(top); y < bottom; y += cell) {
    for (let x = first(left); x < right; x += cell) {
      const inArea = [Math.max(x, left), Math.max(y, top), Math.min(x + cell, right), Math.min(y + cell, bottom)];
      const [x1, y1, x2, y2] = map(inArea).map(Math.round);
      const gray = tone(x / cell, y / cell);
      context.fillStyle = `rgb(${gray} ${gray} ${gray})`;
      context.fillRect(x1, y1, x2 - x1, y2 - y1);
    }
  }
}

// 圖片裡框住的範圍是否整塊就是馬賽克。最外圈 MARGIN 不比（鄰近彩色內容的色度會滲進來），框仍在比對範圍內。
function isMosaic(context, { area, cell }) {
  const { width, height } = context.canvas;
  const left = Math.max(0, area[0] + MARGIN);
  const top = Math.max(0, area[1] + MARGIN);
  const across = Math.min(width, area[2] - MARGIN) - left;
  const down = Math.min(height, area[3] - MARGIN) - top;
  if (across <= 0 || down <= 0) {
    return true;
  }
  return context.getImageData(left, top, across, down).data.every((value, i) => {
    const at = i >> 2;
    const expected = tone(Math.floor((left + (at % across)) / cell), Math.floor((top + Math.floor(at / across)) / cell));
    return i % 4 === 3 || Math.abs(value - expected) <= TOLERANCE;
  });
}

// 長文件逐頁處理：畫布用完立刻歸零，不等回收。
const release = canvas => {
  canvas.width = canvas.height = 0;
};

// ---- 表單欄位 ----

// 檢視器欄位裡顯示的字（pdf.js annotation_layer 的取值順序：改過的值、外觀串流裡的字、/V）。
// 輸出一律照這個字重畫：外觀串流可能和它不同（畫成圖形）或根本沒有。
function shownText(storage, data) {
  const stored = storage.getRawValue(data.id);
  const raw = stored?.value ?? data.fieldValue;
  if (data.fieldType === "Ch") {
    const values = [raw ?? []].flat();
    // 可編輯下拉的自填值不在選項內：照 /V 畫。
    return data.combo ? (data.options.find(o => values.includes(o.exportValue))?.exportValue ?? values[0] ?? "") : values;
  }
  const painted = stored?.value === undefined ? data.textContent?.join("\n") : null;
  const text = stored?.formattedValue || painted;
  if (text) {
    return data.comb ? text.replace(/\s+/g, "") : text;
  }
  const value = String(raw ?? "");
  return data.maxLen ? value.slice(0, data.maxLen) : value;
}

const widgetsOf = async page => (await page.getAnnotations()).filter(data => data.subtype === "Widget");

// 頁碼 → 該頁的欄位（含不用重畫的，之後照順序對應到另開的文件）。畫不出和檢視器一致的欄位就拒絕。
async function formFields(pdfDocument) {
  const storage = pdfDocument.annotationStorage;
  const pages = new Map();
  for (let number = 1; number <= pdfDocument.pagesMapper.pagesNumber; number++) {
    const page = await pdfDocument.getPage(number);
    const fields = (await widgetsOf(page)).map(data => {
      // 本來就看不到的欄位（隱藏、面積零、在可見範圍外）沒有東西要畫，不做下面的檢查。
      const rect = normalized(data.rect);
      const unseen = data.hidden || rect[0] === rect[2] || rect[1] === rect[3] || !overlaps(rect, page.view);
      // 有自己畫布的欄位（不跟著頁面旋轉）沒改過時，檢視器顯示的就是外觀串流。
      const redraw = (data.fieldType === "Tx" || data.fieldType === "Ch") &&
        !(data.hasOwnCanvas && storage.getRawValue(data.id)?.value === undefined);
      const value = redraw ? shownText(storage, data) : null;
      const listBox = data.fieldType === "Ch" && !data.combo;
      // 密碼欄只畫外觀串流；清單方塊的非英文選項沒有可用的字型。
      if (!unseen && ((data.password && (data.hasAppearance || value)) ||
          (listBox && data.options.some(o => /[^\x20-\x7e]/.test(o.displayValue))))) {
        throw refuse("redactFields");
      }
      return { name: data.fieldName, redraw, value, ink: !listBox && !unseen && !!value?.trim?.() };
    });
    if (fields.length) {
      pages.set(number, fields);
    }
  }
  return pages;
}

// 把欄位要顯示的值放進另開文件的 annotationStorage（不動檢視器那份）。yjSans：見 patch.py。
async function fillFields(source, fields) {
  for (const [number, list] of fields) {
    const widgets = await widgetsOf(await source.getPage(number));
    if (widgets.length !== list.length || widgets.some((data, i) => data.fieldName !== list[i].name)) {
      throw refuse("redactFields");
    }
    list.forEach((field, i) => {
      field.id = widgets[i].id;
      field.rect = widgets[i].rect;
      if (field.redraw) {
        source.annotationStorage.setValue(field.id, { value: field.value, yjSans: true });
      }
    });
  }
}

// ---- 要畫的文件 ----

// 另開的文件沿用使用者在「圖層」面板切換的結果（依名稱對應；同名有一個隱藏就隱藏）。
async function layersFor(pdfDocument, shown) {
  const config = await pdfDocument.getOptionalContentConfig();
  const visible = new Map();
  for (const [, group] of shown) {
    visible.set(group.name, (visible.get(group.name) ?? true) && group.visible);
  }
  for (const [id, group] of config) {
    if (visible.has(group.name)) {
      config.setVisibility(id, visible.get(group.name), false);
    }
  }
  return config;
}

const pixels = async (page, config) => {
  const { canvas } = await renderPage(page, Math.min(1, scaleFor(page)), {
    annotationMode: AnnotationMode.DISABLE, optionalContentConfigPromise: Promise.resolve(config),
  });
  const { width, height } = canvas;
  const data = new Uint32Array(canvas.getContext("2d").getImageData(0, 0, width, height).data.buffer);
  release(canvas);
  return { width, height, data };
};

// 沒有未寫出的改動、也沒有表單欄位，就直接畫檢視器開著的那份（框就是畫在它上面）。
// 否則另開一份（改過就開寫出版），並逐頁比對頁面內容和檢視器一致：寫出版重新解析後頁序若不同（例如壞掉的 xref），黑框會塗錯頁。
async function openView(app, pdfDocument, progress) {
  const shown = await app.pdfViewer.optionalContentConfigPromise;
  const fields = await formFields(pdfDocument);
  if (!pagesKey(pdfDocument) && !pdfDocument.annotationStorage.size && !fields.size) {
    return { source: pdfDocument, config: shown, fields, close: () => {} };
  }
  const { task, pdfDocument: source } = await openDocument(await currentBytes(pdfDocument));
  try {
    const config = await layersFor(source, shown);
    const total = pdfDocument.pagesMapper.pagesNumber;
    if (source.numPages !== total) {
      throw refuse("redactUnsupported");
    }
    for (let number = 1; number <= total; number++) {
      progress(number, total);
      const before = await pixels(await pdfDocument.getPage(number), shown);
      const after = await pixels(await source.getPage(number), config);
      if (before.width !== after.width || before.height !== after.height ||
          before.data.some((value, i) => value !== after.data[i])) {
        throw refuse("redactUnsupported");
      }
    }
    await fillFields(source, fields);
    return { source, config, fields, close: () => task.destroy() };
  } catch (reason) {
    await task.destroy();
    throw reason;
  }
}

// ---- 別處是否還有框住的文字 ----

const measure = document.createElement("canvas").getContext("2d");
measure.font = "100px sans-serif";

// 逐字算位置（字寬按比例分配）：中心落在框內的連續字為一段；框外、裁切範圍內的是看得到的其餘文字。
async function splitText(page, rects) {
  const { items } = await page.getTextContent();
  const boxed = [];
  let rest = "";
  for (const { str, width, height, transform } of items) {
    if (!str?.trim()) {
      continue;
    }
    const [a, b, , , x, y] = transform;
    const length = Math.hypot(a, b) || 1;
    const [ux, uy] = [a / length, b / length];
    const chars = [...str];
    const widths = chars.map(c => measure.measureText(c).width);
    const scale = width / (widths.reduce((sum, w) => sum + w, 0) || 1);
    let at = 0;
    let run = "";
    chars.forEach((char, i) => {
      const middle = at + (widths[i] * scale) / 2;
      at += widths[i] * scale;
      const up = (height || length) * 0.35;
      const center = [x + ux * middle - uy * up, y + uy * middle + ux * up];
      if (rects.some(rect => inside(center, rect))) {
        run += char;
        rest += "\0";
        return;
      }
      if (run) {
        boxed.push(run);
        run = "";
      }
      if (inside(center, page.view)) {
        rest += char;
      }
    });
    if (run) {
      boxed.push(run);
    }
  }
  return { boxed, rest };
}

// 太短的片段（單一中文字、兩個以下的英數）到處都有，不拿來比對。
const worthSearching = text => text.length >= (/[^\x00-\x7f]/.test(text) ? 2 : 3);

// 框住的文字（含框到的註記與欄位值）在哪幾頁還有沒被框到的。抽不到字（掃描件）就是空的。
async function textElsewhere(pdfDocument, boxes) {
  const storage = pdfDocument.annotationStorage;
  const edits = [...(storage.serializable.map?.values() ?? [])];
  const replaced = new Set(edits.map(value => value.id).filter(Boolean));
  const secrets = new Set();
  const pages = [];
  const total = pdfDocument.pagesMapper.pagesNumber;
  for (let number = 1; number <= total; number++) {
    const rects = boxes.get(number) ?? [];
    const page = await pdfDocument.getPage(number);
    const { boxed, rest } = await splitText(page, rects);
    const covered = rect => rect && rects.some(r => overlaps(r, normalized(rect)));
    const left = [rest];
    const add = (value, rect) => {
      for (const line of [value].flat()) {
        if (typeof line !== "string") {
          continue;
        }
        if (covered(rect)) {
          line.split(/[\r\n]+/).forEach(part => secrets.add(normalize(part)));
        } else {
          left.push(line);
        }
      }
    };
    boxed.forEach(run => secrets.add(normalize(run)));
    for (const annotation of await page.getAnnotations()) {
      const widget = annotation.subtype === "Widget";
      if (replaced.has(annotation.id)) {
        continue;
      }
      // 便利貼的內容只在彈出視窗：框到時算框住的文字，但它不會出現在圖片上。
      if (widget || annotation.subtype === "FreeText" || covered(annotation.rect)) {
        const value = widget && (storage.getRawValue(annotation.id)?.value ?? annotation.fieldValue);
        add(widget ? value : annotation.contentsObj?.str, annotation.rect);
        if (annotation.fieldType === "Tx" && shownText(storage, annotation) !== value) {
          add(shownText(storage, annotation), annotation.rect);
        }
      }
    }
    for (const value of edits) {
      if (value.pageIndex === number - 1) {
        add(value.value, value.rect);
      }
    }
    pages.push(normalize(left.join("\0")));
  }
  const wanted = [...secrets].filter(worthSearching);
  return pages.flatMap((text, i) => (wanted.some(secret => text.includes(secret)) ? [i + 1] : []));
}

// ---- 重畫與檢查 ----

// 有值的欄位要真的畫出字來（pdf.js 畫不出時只會默默略過）：和清空值的版本比，一樣就拒絕。
async function checkInk(source, page, options, drawn, fields) {
  const inked = fields.filter(field => field.redraw && field.ink);
  if (!inked.length) {
    return;
  }
  for (const field of inked) {
    source.annotationStorage.setValue(field.id, { value: "" });
  }
  const { canvas } = await renderPage(page, scaleFor(page), options);
  for (const { rect } of inked) {
    const [x1, y1, x2, y2] = onViewport(drawn.viewport, rect);
    const area = [Math.floor(x1), Math.floor(y1), Math.max(1, Math.ceil(x2 - x1)), Math.max(1, Math.ceil(y2 - y1))];
    const [shown, blank] = [drawn.canvas, canvas].map(c => c.getContext("2d").getImageData(...area).data);
    if (shown.every((value, i) => value === blank[i])) {
      throw refuse("redactFields");
    }
  }
  release(canvas);
}

// 重畫一頁並蓋上馬賽克。回傳圖片、頁面尺寸，與蓋住的範圍（檢查用）。
async function redactedPage(source, page, config, rects, fields) {
  const options = { annotationMode: AnnotationMode.ENABLE_STORAGE, optionalContentConfigPromise: Promise.resolve(config) };
  const { canvas, viewport } = await renderPage(page, scaleFor(page), options);
  const context = canvas.getContext("2d");
  await checkInk(source, page, options, { canvas, viewport }, fields);
  const areas = rects.map(rect => mosaicArea(viewport, rect));
  context.setTransform(1, 0, 0, 1, 0, 0);
  context.globalAlpha = 1;
  context.globalCompositeOperation = "source-over";
  areas.forEach(area => paintMosaic(context, area));
  const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.92));
  const size = page.getViewport({ scale: 1 });
  const image = {
    jpeg: new Uint8Array(await blob.arrayBuffer()),
    width: canvas.width, height: canvas.height, size: [size.width, size.height],
  };
  release(canvas);
  return { image, areas };
}

// 新檔只有圖片頁、頁數相同、框裡整塊是馬賽克（解開寫進新檔的那張 JPEG 逐像素比對）；任何一項不符就不寫檔。
async function check(output, images, areas, progress) {
  const total = images.length;
  const { task, pdfDocument } = await openDocument(output);
  try {
    const { info, metadata } = await pdfDocument.getMetadata();
    const extras = [
      metadata, info.Title, info.Author, info.Subject, info.Keywords,
      await pdfDocument.getOutline(), await pdfDocument.getAttachments(),
      await pdfDocument.getFieldObjects(), await pdfDocument.getMarkInfo(),
      [...(await pdfDocument.getOptionalContentConfig())].length,
    ];
    if (pdfDocument.numPages !== total || extras.some(Boolean)) {
      throw refuse("redactFailed");
    }
    for (let number = 1; number <= total; number++) {
      progress(number, total);
      const page = await pdfDocument.getPage(number);
      if ((await page.getTextContent()).items.length || (await page.getAnnotations()).length ||
          (await page.getStructTree())) {
        throw refuse("redactFailed");
      }
      if (areas.has(number)) {
        const bitmap = await createImageBitmap(new Blob([images[number - 1].jpeg], { type: "image/jpeg" }),
          { colorSpaceConversion: "none" });
        const canvas = Object.assign(document.createElement("canvas"), { width: bitmap.width, height: bitmap.height });
        const context = canvas.getContext("2d", { willReadFrequently: true });
        context.drawImage(bitmap, 0, 0);
        bitmap.close();
        if (!areas.get(number).every(area => isMosaic(context, area))) {
          throw refuse("redactHidden");
        }
        release(canvas);
      }
      page.cleanup();
    }
  } finally {
    await task.destroy();
  }
}

// boxes：頁碼 → [rect]。回傳通過檢查的位元組。
async function redact(app, pdfDocument, boxes, progress) {
  const total = pdfDocument.pagesMapper.pagesNumber;
  const images = [];
  const areas = new Map();
  const { source, config, fields, close } = await openView(app, pdfDocument, progress);
  try {
    for (let number = 1; number <= total; number++) {
      progress(number, total);
      const page = await source.getPage(number);
      const redacted = await redactedPage(source, page, config, boxes.get(number) ?? [], fields.get(number) ?? []);
      images.push(redacted.image);
      if (redacted.areas.length) {
        areas.set(number, redacted.areas);
      }
      page.cleanup();
    }
  } finally {
    await close();
  }
  const output = toPdfPages(images);
  await check(output, images, areas, progress);
  return output;
}

// ---- 介面 ----

function element(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

// 一個確定、一個取消的對話框。按「確定」是新的使用者手勢，之後開得了存檔視窗。
function ask(message, okLabel = t("redactSave")) {
  return new Promise(resolve => {
    const ok = element("button", { type: "button", id: "pdfstampConfirmOk", textContent: okLabel });
    const cancel = element("button", { type: "button", id: "pdfstampConfirmCancel", textContent: t("promptCancel") });
    const dialog = element("dialog", { id: "pdfstampConfirmDialog" },
      element("p", { textContent: message }), element("div", { className: "yj-actions" }, ok, cancel));
    let result = false;
    ok.onclick = () => {
      result = true;
      dialog.close();
    };
    cancel.onclick = () => dialog.close();
    dialog.addEventListener("keydown", event => event.stopPropagation());
    dialog.addEventListener("close", () => {
      dialog.remove();
      resolve(result);
    });
    document.body.append(dialog);
    dialog.showModal();
    ok.focus();
  });
}

function pdfStampBindRedact(app) {
  // 工具列按鈕，以及窄視窗時「更多」選單裡的同一顆。
  const buttons = ["pdfstampRedact", "pdfstampSecondaryRedact"].map(id => document.getElementById(id));
  for (const button of buttons) {
    // 嵌在網頁裡的檢視器不能開存檔視窗。
    if (window.top !== window) {
      button.style.display = "none";
      continue;
    }
    button.title = t("redactButton");
    button.querySelector("span").textContent = t("redactButton");
  }
  if (window.top !== window) {
    return;
  }

  const boxes = new Map(); // 頁碼 → [rect]
  let active = false;
  let busy = false;

  const save = element("button", { type: "button", id: "pdfstampRedactSave" });
  const cancel = element("button", { type: "button", id: "pdfstampRedactCancel", textContent: t("photoCancel") });
  const status = element("span", { id: "pdfstampRedactStatus", role: "status" });
  const bar = element("div", { id: "pdfstampRedactBar", hidden: true }, status, save, cancel);
  document.getElementById("mainContainer").append(bar);

  const count = () => [...boxes.values()].reduce((sum, list) => sum + list.length, 0);
  const progress = (number, total) => {
    status.textContent = `${t("photoProcessing")} ${number}/${total}`;
  };
  const update = () => {
    save.disabled = busy || !count();
    cancel.disabled = busy;
    save.textContent = t("redactSave");
    status.textContent = busy ? t("photoProcessing") : count() ? "" : t("redactHint");
  };

  // 預覽就是輸出會蓋的那一塊：同樣的範圍與圖案，換到畫面的座標（含使用者旋轉）。
  function place(node, view, rect) {
    const { viewport, pdfPage } = view;
    const output = pdfPage.getViewport({ scale: scaleFor(pdfPage) });
    const { area, cell } = mosaicArea(output, rect);
    const onScreen = ([a, b, c, d]) =>
      onViewport(viewport, [...output.convertToPdfPoint(a, b), ...output.convertToPdfPoint(c, d)]);
    const clipped = [Math.max(0, area[0]), Math.max(0, area[1]),
      Math.min(Math.round(output.width), area[2]), Math.min(Math.round(output.height), area[3])];
    const [x1, y1, x2, y2] = onScreen(clipped);
    const k = output.scale / viewport.scale;
    const canvas = node.querySelector("canvas") ?? node.appendChild(element("canvas"));
    canvas.width = Math.round((x2 - x1) * k);
    canvas.height = Math.round((y2 - y1) * k);
    paintMosaic(canvas.getContext("2d"), { area: clipped, cell }, box => {
      const [a, b, c, d] = onScreen(box);
      return [(a - x1) * k, (b - y1) * k, (c - x1) * k, (d - y1) * k];
    });
    node.style.left = `${(x1 / viewport.width) * 100}%`;
    node.style.top = `${(y1 / viewport.height) * 100}%`;
    node.style.width = `${((x2 - x1) / viewport.width) * 100}%`;
    node.style.height = `${((y2 - y1) / viewport.height) * 100}%`;
  }

  // 每一頁蓋一層接拖曳的透明層；頁面重畫時上游會清掉子元素，所以每次 pagerendered 重建。
  function draw(number) {
    const view = app.pdfViewer.getPageView(number - 1);
    view?.div.querySelector(".yj-redactLayer")?.remove();
    if (!active || !view) {
      return;
    }
    const layer = element("div", { className: "yj-redactLayer" });
    for (const rect of boxes.get(number) ?? []) {
      const remove = element("button", { type: "button", textContent: "×", title: t("redactRemove") });
      remove.setAttribute("aria-label", t("redactRemove"));
      const box = element("div", { className: "yj-redactBox" }, remove);
      place(box, view, rect);
      remove.onpointerdown = event => event.stopPropagation();
      remove.onclick = () => {
        const list = boxes.get(number);
        list.splice(list.indexOf(rect), 1);
        if (!list.length) {
          boxes.delete(number);
        }
        draw(number);
        update();
      };
      layer.append(box);
    }
    layer.onpointerdown = event => {
      if (busy || event.button !== 0) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      layer.setPointerCapture(event.pointerId);
      const bounds = layer.getBoundingClientRect();
      const { viewport } = view;
      const at = e => [
        (Math.min(Math.max(e.clientX - bounds.left, 0), bounds.width) / bounds.width) * viewport.width,
        (Math.min(Math.max(e.clientY - bounds.top, 0), bounds.height) / bounds.height) * viewport.height,
      ];
      const start = at(event);
      const ghost = element("div", { className: "yj-redactBox" });
      layer.append(ghost);
      const rectTo = e => normalized([...viewport.convertToPdfPoint(...start), ...viewport.convertToPdfPoint(...at(e))]);
      layer.onpointermove = e => place(ghost, view, rectTo(e));
      // 被系統中斷時不會有 pointerup：清掉還沒登記的預覽，免得看起來像已經遮住。
      layer.onpointercancel = () => {
        draw(number);
        update();
      };
      layer.onpointerup = e => {
        const end = at(e);
        layer.onpointermove = layer.onpointerup = layer.onpointercancel = null;
        if (Math.abs(end[0] - start[0]) > 4 && Math.abs(end[1] - start[1]) > 4) {
          boxes.set(number, [...(boxes.get(number) ?? []), rectTo(e)]);
        }
        draw(number);
        update();
      };
    };
    view.div.append(layer);
  }

  const drawAll = () => {
    for (let number = 1; number <= app.pagesCount; number++) {
      draw(number);
    }
  };

  function setActive(on) {
    active = on;
    boxes.clear();
    bar.hidden = !on;
    buttons[0].setAttribute("aria-pressed", String(on));
    buttons[0].classList.toggle("toggled", on);
    if (app.pdfDocument) {
      drawAll();
    }
    update();
  }

  const toggle = async () => {
    app.secondaryToolbar?.close();
    if (busy || !app.pdfDocument) {
      return;
    }
    if (active) {
      setActive(false);
      return;
    }
    const { info } = await app.pdfDocument.getMetadata();
    if (info.EncryptFilterName || app.pdfDocument.isPureXfa) {
      window.alert(t(info.EncryptFilterName ? "redactEncrypted" : "redactUnsupported"));
      return;
    }
    app.pdfViewer._layerProperties.annotationEditorUIManager?.endCurrentEditing();
    app.eventBus.dispatch("switchannotationeditormode", { source: app, mode: 0 });
    setActive(true);
  };
  for (const button of buttons) {
    button.addEventListener("click", toggle);
  }
  cancel.onclick = () => setActive(false);
  app.eventBus.on("pagerendered", ({ pageNumber }) => active && draw(pageNumber));
  // 頁面增刪重排、換文件後框的頁碼不再對得上：清掉。
  for (const name of ["pagesedited", "pagesinit"]) {
    app.eventBus.on(name, () => active && !busy && setActive(false));
  }
  app.eventBus.on("switchannotationeditormode", ({ mode }) => mode > 0 && active && !busy && setActive(false));
  window.addEventListener("keydown", event => {
    if (active && !busy && event.key === "Escape" && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      event.stopImmediatePropagation();
      setActive(false);
    }
  }, { capture: true });

  save.onclick = async () => {
    if (busy || app._saveInProgress) {
      return;
    }
    // 按下時就複製框與文件：確認框、存檔視窗期間即時的 boxes 可能被清空。
    const { pdfDocument } = app;
    const marked = new Map([...boxes].map(([number, list]) => [number, list.map(rect => [...rect])]));
    const order = pagesKey(pdfDocument);
    const changed = () => !marked.size || app.pdfDocument !== pdfDocument || pagesKey(pdfDocument) !== order;
    if (!marked.size) {
      return;
    }
    const filename = app._docFilename;
    let handle = null;
    let writable = null;
    app._saveInProgress = true;
    try {
      busy = true;
      update();
      const { info } = await pdfDocument.getMetadata();
      const elsewhere = await textElsewhere(pdfDocument, marked);
      // 確認框開著時不算忙碌：頁面被改動仍要能清掉框。
      busy = false;
      update();
      if (changed()) {
        throw refuse("redactFailed");
      }
      const message = [
        info.IsSignaturesPresent && t("redactSigned"),
        elsewhere.length && t("redactTextElsewhere", [elsewhere.join(", ")]),
        t("redactConfirm"),
      ].filter(Boolean).join("\n");
      if (!(await ask(message))) {
        return;
      }
      handle = await pickFile(`${scanBase(filename, t("redactSuffix"))}.pdf`);
      if (isSameName(handle.name, filename)) {
        // 選到原檔：瀏覽器已清空它，寫回去，不在原檔上遮蔽。
        const restored = await restoreFile(handle, pdfDocument);
        window.alert(restored ? t("redactSameName") : t("saveFailed", [t("redactFailed"), handle.name]));
        return;
      }
      busy = true;
      update();
      if (changed()) {
        throw refuse("redactFailed");
      }
      const data = await redact(app, pdfDocument, marked, progress);
      if (changed()) {
        throw refuse("redactFailed");
      }
      writable = await handle.createWritable();
      await writable.write(data);
      await writable.close();
      busy = false;
      setActive(false);
    } catch (reason) {
      if (!handle && reason.name === "AbortError") {
        return;
      }
      console.error(`yjRedact: ${reason.name}: ${reason.message}`);
      await writable?.abort().catch(() => {});
      const removed = !handle || (await removeFile(handle));
      const why = reason.yjKey ? t(reason.yjKey) : `${t("redactFailed")}\n${reason.message}`;
      window.alert(removed ? why : `${why}\n${t("redactLeftover", [handle.name])}`);
    } finally {
      busy = false;
      app._saveInProgress = false;
      // 忙碌時改頁不會清框（見 pagesedited）：框的頁碼已對不上，這裡補清。
      if (active && (app.pdfDocument !== pdfDocument || pagesKey(pdfDocument) !== order)) {
        setActive(false);
      }
      update();
    }
  };
}

export { ask, pdfStampBindRedact };
