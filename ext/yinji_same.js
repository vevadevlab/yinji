// 印記 Yinji：寫檔前重新打開 qpdf 的輸出，和畫面上的文件逐頁比對。
// qpdf 和 pdf.js 修復壞檔（例如錯的 xref）的方式不同，可能各自拿到不同的頁序或內容。

import { AnnotationMode, getDocument } from "pdfjs-lib";
import { AppOptions, OptionKind } from "./app_options.js";

const BLOCK = 8; // 有損比對以方塊平均值比，容許 JPEG 重壓的雜訊
const TOLERANCE = 32; // 方塊平均值每個色版最多差多少（0–255）

async function openDocument(data) {
  // 和檢視器同一組參數（字型、字元對應表、wasm），畫出來才和使用者看到的一樣。
  const task = getDocument({ ...AppOptions.getAll(OptionKind.API), data: data.slice() });
  return { task, pdfDocument: await task.promise };
}

// 尺寸、文字、註記內容與畫面。用 print intent：分頁在背景時 display 的繪製會停住。
async function snapshot(pdfDocument, number, annotations) {
  const page = await pdfDocument.getPage(number);
  const { items } = await page.getTextContent();
  const viewport = page.getViewport({ scale: 1 });
  const scale = Math.min(1, Math.sqrt(4_000_000 / (viewport.width * viewport.height)));
  const scaled = page.getViewport({ scale });
  const canvas = Object.assign(document.createElement("canvas"), {
    width: Math.max(1, Math.round(scaled.width)), height: Math.max(1, Math.round(scaled.height)),
  });
  await page.render({
    canvas, viewport: scaled, background: "#fff", intent: "print",
    annotationMode: annotations ? AnnotationMode.ENABLE : AnnotationMode.DISABLE,
  }).promise;
  const { width, height } = canvas;
  const { data } = canvas.getContext("2d").getImageData(0, 0, width, height);
  canvas.width = canvas.height = 0;
  const marks = annotations
    ? (await page.getAnnotations()).map(a => [a.subtype, a.rect, a.fieldName, a.fieldValue, a.contentsObj?.str, a.url])
    : [];
  return { text: JSON.stringify([viewport.width, viewport.height, items.map(i => [i.str, i.transform]), marks]),
           width, height, data };
}

function samePixels(a, b, lossy) {
  if (a.width !== b.width || a.height !== b.height) {
    return false;
  }
  if (!lossy) {
    return a.data.every((value, i) => value === b.data[i]);
  }
  for (let top = 0; top < a.height; top += BLOCK) {
    for (let left = 0; left < a.width; left += BLOCK) {
      const sum = [0, 0, 0];
      let count = 0;
      for (let y = top; y < Math.min(top + BLOCK, a.height); y++) {
        for (let x = left; x < Math.min(left + BLOCK, a.width); x++, count++) {
          const at = (y * a.width + x) * 4;
          sum.forEach((_, c) => (sum[c] += a.data[at + c] - b.data[at + c]));
        }
      }
      if (sum.some(value => Math.abs(value) > TOLERANCE * count)) {
        return false;
      }
    }
  }
  return true;
}

// a 可以是檢視器開著的那份（pagesMapper 是它目前的頁數）。
async function sameDocument(a, b, { annotations = true, lossy = false } = {}) {
  const total = a.pagesMapper.pagesNumber;
  if (b.numPages !== total) {
    return false;
  }
  for (let number = 1; number <= total; number++) {
    const before = await snapshot(a, number, annotations);
    const after = await snapshot(b, number, annotations);
    if (before.text !== after.text || !samePixels(before, after, lossy)) {
      return false;
    }
  }
  return true;
}

// output 是 qpdf 由 input 寫出的檔案；pdfDocument 是檢視器開著的那份。和畫面一致才回傳 true。
async function matchesView(pdfDocument, edited, input, output, options) {
  const tasks = [];
  const open = async data => {
    const opened = await openDocument(data);
    tasks.push(opened.task);
    return opened.pdfDocument;
  };
  try {
    let source = pdfDocument;
    if (edited) {
      // 有章、表單值或頁面操作：input 是 pdf.js 寫出版。頁面內容要和檢視器一致，註記以寫出版為準。
      source = await open(input);
      if (!(await sameDocument(pdfDocument, source, { annotations: false }))) {
        return false;
      }
    }
    return await sameDocument(source, await open(output), options);
  } finally {
    await Promise.all(tasks.map(task => task.destroy()));
  }
}

export { matchesView, openDocument };
