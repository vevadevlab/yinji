// 印記 Yinji：pdf.js 編不出的文字（中文等）用系統字型畫成含透明遮罩的圖片，當註記或表單欄位的外觀串流。
// 不嵌字型；qpdf 壓平與其他閱讀器看到的就是這張圖。由 patch.py 複製到 src/core/。
import { LINE_DESCENT_FACTOR, LINE_FACTOR } from "../shared/util.js";
import { createImage } from "./editor/pdf_images.js";
import { Dict } from "./primitives.js";

const SCALE = 4; // 每點幾個像素（約 288 dpi）
const MAX_PIXELS = 16e6;
const MAX_SIDE = 8192; // 畫布單邊上限

/**
 * 在 width×height（點，左上角原點）的透明畫布上執行 draw(ctx)，把圖片放進 changes。
 * 回傳 { resources, content }：content 把圖片鋪滿 [0 0 width height]。
 * 畫不出來（畫布配置失敗等）回傳 null，由呼叫端退回上游做法。
 */
async function imageAppearance(xref, changes, width, height, color, draw) {
  const scale = Math.min(
    SCALE,
    Math.sqrt(MAX_PIXELS / (width * height)),
    MAX_SIDE / width,
    MAX_SIDE / height
  );
  const side = length =>
    Math.min(MAX_SIDE, Math.max(1, Math.ceil(length * scale)));
  let imageStream, smaskStream;
  try {
    const canvas = new OffscreenCanvas(side(width), side(height));
    const ctx = canvas.getContext("2d");
    ctx.scale(canvas.width / width, canvas.height / height);
    ctx.fillStyle = `rgb(${color[0]} ${color[1]} ${color[2]})`;
    draw(ctx);
    ({ imageStream, smaskStream } = await createImage(canvas, xref));
  } catch {
    return null;
  }
  if (smaskStream) {
    const smaskRef = xref.getNewTemporaryRef();
    changes.put(smaskRef, { data: smaskStream });
    imageStream.dict.set("SMask", smaskRef);
  }
  const imageRef = xref.getNewTemporaryRef();
  changes.put(imageRef, { data: imageStream });

  const xobject = new Dict(xref);
  xobject.set("YjText", imageRef);
  const resources = new Dict(xref);
  resources.set("XObject", xobject);
  return { resources, content: `q ${width} 0 0 ${height} 0 0 cm /YjText Do Q` };
}

const setSize = (ctx, size) => (ctx.font = `${size}px sans-serif`);
// PDF 的 /DA 可以寫出超大數字（解析成 Infinity）：那種字級當沒指定，否則下面的縮小迴圈跑不完。
const usable = size => (Number.isFinite(size) && size > 0 ? size : 0);
const widest = (ctx, lines) =>
  Math.max(...lines.map(line => ctx.measureText(line).width));

/** 文字註記：版面同上游的 Helvetica 路徑（靠左上、放不下就整體縮小）。 */
function freeTextImage(xref, changes, { value, width, height, fontSize, color }) {
  const lines = value.split("\n");
  fontSize = usable(fontSize) || 12;
  return imageAppearance(xref, changes, width, height, color, ctx => {
    setSize(ctx, fontSize);
    const size =
      fontSize *
      Math.min(
        1,
        width / widest(ctx, lines),
        height / (LINE_FACTOR * fontSize * lines.length)
      );
    setSize(ctx, size);
    lines.forEach((line, i) => {
      ctx.fillText(
        line,
        0,
        (LINE_FACTOR - LINE_DESCENT_FACTOR + i * LINE_FACTOR) * size
      );
    });
  });
}

/** 依目前字型把一行折成不超過 width 的多行：英文詞不拆（比整行還寬才拆），中文逐字可斷。 */
function wrap(ctx, line, width) {
  const fits = text => ctx.measureText(text.trimEnd()).width <= width;
  const chunks = [""];
  for (const token of line.match(/\s|[^\s\u2E80-\uFFFF]+|./gu) || []) {
    for (const part of fits(token) ? [token] : Array.from(token)) {
      const last = chunks.length - 1;
      if (chunks[last] && !fits(chunks[last] + part)) {
        chunks.push(part);
      } else {
        chunks[last] += part;
      }
    }
  }
  return chunks;
}

/**
 * 表單文字欄位：邊距與基線位置同上游（左右 2、上 1），支援對齊、多行折行、comb。
 * fontSize 為 0 表示自動；指定的字級放不下時縮小，不裁字。
 */
function fieldImage(
  xref,
  changes,
  { lines, width, height, fontSize, color, alignment, multiLine, maxLen, comb }
) {
  const hPadding = 2;
  const vPadding = 1;
  const offset = (textWidth, room) => {
    if (alignment === 1) {
      return (room - textWidth) / 2;
    }
    return alignment === 2 ? room - textWidth - hPadding : hPadding;
  };
  return imageAppearance(xref, changes, width, height, color, ctx => {
    if (multiLine) {
      let size = usable(fontSize) || 12;
      let rows;
      for (;;) {
        setSize(ctx, size);
        rows = lines.flatMap(line => wrap(ctx, line, width - 2 * hPadding));
        if (
          size <= 1 ||
          (vPadding + rows.length * size * LINE_FACTOR <= height &&
            widest(ctx, rows) <= width - hPadding)
        ) {
          break;
        }
        size *= 0.95;
      }
      rows.forEach((row, i) => {
        ctx.fillText(
          row,
          offset(ctx.measureText(row).width, width),
          vPadding + size + i * size * LINE_FACTOR
        );
      });
      return;
    }

    // 單行：中文字身約 1.15 em，高度至少留這麼多。
    const limit = Math.min(
      usable(fontSize) || height / LINE_FACTOR,
      height / 1.2
    );
    const chars = comb ? Array.from(lines[0]) : lines;
    const room = comb ? width / maxLen : width - 2 * hPadding;
    setSize(ctx, limit);
    const size = limit * Math.min(1, room / widest(ctx, chars));
    setSize(ctx, size);
    // 上游的垂直置中（ascent 1、descent 0.35）。
    const baseline =
      height -
      ((height - LINE_FACTOR * size) / 2 + LINE_DESCENT_FACTOR * size);
    if (!comb) {
      const textWidth = ctx.measureText(lines[0]).width;
      ctx.fillText(lines[0], offset(textWidth, width), baseline);
      return;
    }
    let shift = 0;
    if (alignment === 1) {
      shift = Math.floor((width - room * chars.length) / (2 * room)) * room;
    } else if (alignment === 2) {
      shift = width - room * chars.length;
    }
    chars.forEach((char, i) => {
      const x = shift + i * room + (room - ctx.measureText(char).width) / 2;
      ctx.fillText(char, x, baseline);
    });
  });
}

export { fieldImage, freeTextImage };
