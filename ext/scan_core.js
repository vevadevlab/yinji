// 印記 Yinji「加照片」的純函式：找紙角、透視拉正、長寬比、去陰影、PDF 寫入、檔名。
// 影像只做幾何與亮度校正，不生成任何像素內容。影像用 {width, height, data}（同 ImageData）。

import { detectCorners } from "./edge_detect.js";
import { cap } from "./yinji_name.js";

export const A4 = [595.28, 841.89]; // pt
const MAX_LONG = 3508; // A4 長邊 300dpi

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const image = (width, height) => ({ width, height, data: new Uint8ClampedArray(width * height * 4) });

// 排成左上、右上、右下、左下。
export function order(q) {
  const c = [0, 1].map(k => q.reduce((s, p) => s + p[k], 0) / 4);
  const s = [...q].sort((a, b) => Math.atan2(a[1] - c[1], a[0] - c[0]) - Math.atan2(b[1] - c[1], b[0] - c[0]));
  let first = 0;
  s.forEach((p, i) => {
    if (p[0] + p[1] < s[first][0] + s[first][1]) {
      first = i;
    }
  });
  return [0, 1, 2, 3].map(i => s[(first + i) % 4]);
}

// 依序（order 之後）的四點是不是凸四邊形。
export function isConvex(q) {
  return q.every((a, i) => {
    const b = q[(i + 1) % 4];
    const c = q[(i + 2) % 4];
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) > 1;
  });
}

// 整張圖順時針轉 90 度後，四角的新位置（height 是轉之前的高）。
export const rotateQuad = (q, height) => order(q.map(([x, y, ...mark]) => [height - y, x, ...mark]));

// 找紙張四角：回傳影像像素座標的四個點（紙角在照片外時最多超出 5%，warp 補白），
// 不確定時回傳 null（面板就用整張照片）。
// 抓到的角再內收，去掉頁面四周的桌面邊。在這裡收：面板顯示的就是收過的角。
export function detectQuad(img) {
  const found = detectCorners(img);
  return found && inset(found, img.width, img.height);
}

// 四角（order 之後）中 pick 選到的角，沿兩條鄰邊各內收 1%。「整張」判定（isWhole）收前或收後成立就不收。
// 回傳只有座標的新四角（不帶拖曳記號）。
export function inset(q, width, height, pick = () => true) {
  const plain = q.map(([x, y]) => [x, y]);
  const inner = plain.map((p, i) =>
    pick(q[i]) ? p.map((v, k) => v + 0.01 * (plain[(i + 1) % 4][k] + plain[(i + 3) % 4][k] - 2 * v)) : p);
  return isWhole(plain, width, height) || isWhole(inner, width, height) ? plain : inner;
}

// src -> dst 的 3x3 homography（列優先 9 個數）。
export function solveH(src, dst) {
  const M = [];
  for (let i = 0; i < 4; i++) {
    const [x, y] = src[i];
    const [u, v] = dst[i];
    M.push([x, y, 1, 0, 0, 0, -u * x, -u * y, u], [0, 0, 0, x, y, 1, -v * x, -v * y, v]);
  }
  for (let c = 0; c < 8; c++) {
    let p = c;
    for (let r = c + 1; r < 8; r++) {
      if (Math.abs(M[r][c]) > Math.abs(M[p][c])) {
        p = r;
      }
    }
    [M[c], M[p]] = [M[p], M[c]];
    for (let r = 0; r < 8; r++) {
      if (r !== c) {
        const f = M[r][c] / M[c][c];
        for (let k = c; k < 9; k++) {
          M[r][k] -= f * M[c][k];
        }
      }
    }
  }
  return [...M.map((r, i) => r[8] / r[i]), 1];
}

// 反向映射＋雙線性取樣；超出照片的部分留白。
export function warp(img, quad, W, H) {
  const h = solveH([[0, 0], [W, 0], [W, H], [0, H]], quad);
  const out = image(W, H);
  const s = img.data;
  const d = out.data;
  const sw = img.width;
  const sh = img.height;
  for (let y = 0, o = 0; y < H; y++) {
    for (let x = 0; x < W; x++, o += 4) {
      const z = h[6] * (x + 0.5) + h[7] * (y + 0.5) + 1;
      let u = (h[0] * (x + 0.5) + h[1] * (y + 0.5) + h[2]) / z - 0.5;
      let v = (h[3] * (x + 0.5) + h[4] * (y + 0.5) + h[5]) / z - 0.5;
      d[o + 3] = 255;
      if (u < -1 || v < -1 || u > sw || v > sh) {
        d[o] = d[o + 1] = d[o + 2] = 255;
        continue;
      }
      u = u < 0 ? 0 : u > sw - 1.001 ? sw - 1.001 : u;
      v = v < 0 ? 0 : v > sh - 1.001 ? sh - 1.001 : v;
      const x0 = u | 0;
      const y0 = v | 0;
      const fx = u - x0;
      const fy = v - y0;
      const i = (y0 * sw + x0) * 4;
      const j = i + sw * 4;
      for (let c = 0; c < 3; c++) {
        d[o + c] = (s[i + c] * (1 - fx) + s[i + 4 + c] * fx) * (1 - fy) + (s[j + c] * (1 - fx) + s[j + 4 + c] * fx) * fy;
      }
    }
  }
  return out;
}

// 以透視幾何估原件的寬高比（Zhang 白板掃描法）；退化或不合理時用邊長平均。
export function aspect(q, W, H) {
  const [tl, tr, br, bl] = q;
  const u0 = W / 2;
  const v0 = H / 2;
  const fallback = (dist(tl, tr) + dist(bl, br)) / (dist(tl, bl) + dist(tr, br));
  const m1 = [...tl, 1];
  const m2 = [...tr, 1];
  const m3 = [...bl, 1];
  const m4 = [...br, 1];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const k2 = dot(cross(m1, m4), m3) / dot(cross(m2, m4), m3);
  const k3 = dot(cross(m1, m4), m2) / dot(cross(m3, m4), m2);
  const n2 = m2.map((v, i) => k2 * v - m1[i]);
  const n3 = m3.map((v, i) => k3 * v - m1[i]);
  if (Math.abs(n2[2]) < 1e-3 || Math.abs(n3[2]) < 1e-3) {
    return fallback;
  }
  const f2 =
    -(
      n2[0] * n3[0] - (n2[0] * n3[2] + n2[2] * n3[0]) * u0 + n2[2] * n3[2] * u0 * u0 +
      (n2[1] * n3[1] - (n2[1] * n3[2] + n2[2] * n3[1]) * v0 + n2[2] * n3[2] * v0 * v0)
    ) / (n2[2] * n3[2]);
  const side = Math.max(W, H);
  if (!(f2 > (0.3 * side) ** 2 && f2 < (5 * side) ** 2)) {
    return fallback;
  }
  const length2 = n => ((n[0] - u0 * n[2]) ** 2 + (n[1] - v0 * n[2]) ** 2) / f2 + n[2] ** 2;
  return Math.sqrt(length2(n2) / length2(n3));
}

// 四角（order 之後）是不是都在照片角落 1% 內：是就當整張照片。
export const isWhole = (q, width, height) =>
  [[0, 0], [width, 0], [width, height], [0, height]].every(
    ([x, y], i) => Math.abs(q[i][0] - x) <= width * 0.01 && Math.abs(q[i][1] - y) <= height * 0.01
  );

// 輸出尺寸：width/height 是拉正後的像素（長邊取照片裡的實際長度，不放大，上限 A4 300dpi）；
// page 是 A4 頁面（pt）。snap=false（框是整張照片）時不把比例湊成 A4。
export function plan(quad, srcWidth, srcHeight, snap = true) {
  let ratio = aspect(quad, srcWidth, srcHeight);
  let landscape = ratio > 1;
  let long = landscape ? ratio : 1 / ratio;
  if (snap && Math.abs(long - Math.SQRT2) / Math.SQRT2 < 0.08) {
    long = Math.SQRT2;
    ratio = landscape ? long : 1 / long;
  }
  const edge = Math.max(...quad.map((p, i) => dist(p, quad[(i + 1) % 4])));
  const pixels = Math.max(1, Math.round(Math.min(MAX_LONG, edge)));
  const short = Math.max(1, Math.round(pixels / long));
  const [width, height] = landscape ? [pixels, short] : [short, pixels];
  return { width, height, page: landscape ? [A4[1], A4[0]] : [...A4] };
}

// 影像放進頁面：等比例、置中。回傳 [x, y, 寬, 高]。
export function place(width, height, [pageWidth, pageHeight]) {
  const scale = Math.min(pageWidth / width, pageHeight / height);
  const w = width * scale;
  const h = height * scale;
  return [(pageWidth - w) / 2, (pageHeight - h) / 2, w, h];
}

// 去陰影：分格取紙色（亮且低彩度），除掉光照。只做每個色版的線性增益，不改色階曲線。
// 紙的格子必須和主要紙面「亮度連續」（相鄰格相差 10% 以內）：色塊、反白區與它們裡面的亮點
// 不會被當成紙，改用周圍紙面的估計值，所以不會被漂白。
export function flatten(img) {
  const { width: w, height: h, data } = img;
  const C = Math.max(8, Math.round(w / 100));
  const gw = Math.ceil(w / C);
  const gh = Math.ceil(h / C);
  const n = gw * gh;
  const bg = [0, 1, 2].map(() => new Float32Array(n));
  const lum = new Float32Array(n);
  const medLum = new Float32Array(n);
  const medSat = new Float32Array(n);
  const sat = (r, g, b) => (Math.max(r, g, b) - Math.min(r, g, b)) / Math.max(r, g, b, 1);
  const buf = [];
  for (let gy = 0; gy < gh; gy++) {
    for (let gx = 0; gx < gw; gx++) {
      buf.length = 0;
      for (let y = gy * C; y < Math.min(h, (gy + 1) * C); y += 2) {
        for (let x = gx * C; x < Math.min(w, (gx + 1) * C); x += 2) {
          const i = (y * w + x) * 4;
          buf.push([0.3 * data[i] + 0.59 * data[i + 1] + 0.11 * data[i + 2], data[i], data[i + 1], data[i + 2]]);
        }
      }
      buf.sort((a, b) => a[0] - b[0]);
      const p = buf[Math.floor(buf.length * 0.85)];
      const m = buf[buf.length >> 1];
      const k = gy * gw + gx;
      for (let c = 0; c < 3; c++) {
        bg[c][k] = p[c + 1];
      }
      lum[k] = p[0];
      medLum[k] = m[0];
      medSat[k] = sat(m[1], m[2], m[3]);
    }
  }

  const paperSat = Array.from({ length: n }, (_, k) => sat(bg[0][k], bg[1][k], bg[2][k]));
  const middle = values => [...values].sort((a, b) => a - b)[n >> 1];
  const baseSat = middle(paperSat);
  const baseMedSat = middle(medSat);
  const candidate = k => paperSat[k] <= baseSat + 0.05 && medSat[k] <= baseMedSat + 0.05 && medLum[k] >= lum[k] * 0.7;
  const neighbours = k => {
    const x = k % gw;
    return [x > 0 ? k - 1 : -1, x < gw - 1 ? k + 1 : -1, k - gw, k + gw].filter(q => q >= 0 && q < n);
  };

  // 色塊邊緣和格線稍微不平行時，沿邊各格的紙色會從紙漸變到色塊，只比前一格就會一路走進色塊。
  // 漸變格＝比周圍 8 格的候選格暗超過 10%；漸變格和緊鄰它的格子都不當紙面，改用較遠的紙格推估。
  const around = k => {
    const x = k % gw;
    return [-gw - 1, -gw, -gw + 1, -1, 0, 1, gw - 1, gw, gw + 1]
      .map(d => k + d)
      .filter(q => q >= 0 && q < n && Math.abs((q % gw) - x) <= 1);
  };
  const ramp = Array.from({ length: n }, (_, k) => candidate(k) && around(k).some(q => candidate(q) && lum[k] < lum[q] * 0.9));
  const flat = Array.from({ length: n }, (_, k) => candidate(k) && !around(k).some(q => ramp[q]));

  // 淺灰底色塊和紙只差不到 10%，光看亮度比會被當成紙。差別在邊緣銳利度：陰影是漸層（相鄰幾格的落差相近），
  // 印刷色塊是一格之內的跳階。落差比前後兩側的同向落差（取較小的一側，色塊裡的文字格不算漸層）
  // 多出 5% 以上＝印刷邊緣，區域不跨過去。
  // 限制：邊緣銳利、深淺只差 5–10% 的硬陰影和淺灰色塊分不開，會保留下來。
  const sharp = (k, q) => {
    const step = lum[q] - lum[k];
    const sign = Math.sign(step);
    const d = q - k;
    const inside = (from, to) => to >= 0 && to < n && (Math.abs(d) !== 1 || ((to / gw) | 0) === ((from / gw) | 0));
    const before = inside(k, k - d) ? (lum[k] - lum[k - d]) * sign : 0;
    const after = inside(q, q + d) ? (lum[q + d] - lum[q]) * sign : 0;
    return Math.abs(step) - Math.max(0, Math.min(before, after)) > 0.05 * Math.max(lum[k], lum[q]);
  };

  // 最大的亮度連續區域＝紙面。
  const seen = new Uint8Array(n);
  let paper = [];
  for (let s = 0; s < n; s++) {
    if (seen[s] || !flat[s]) {
      continue;
    }
    const region = [s];
    seen[s] = 1;
    for (let i = 0; i < region.length; i++) {
      const k = region[i];
      for (const q of neighbours(k)) {
        if (!seen[q] && flat[q] && Math.min(lum[k], lum[q]) >= Math.max(lum[k], lum[q]) * 0.9 && !sharp(k, q)) {
          seen[q] = 1;
          region.push(q);
        }
      }
    }
    if (region.length > paper.length) {
      paper = region;
    }
  }
  const ok = new Uint8Array(n);
  for (const k of paper) {
    ok[k] = 1;
  }
  // 其他格由紙面向外擴散。
  for (let pass = 0; pass < gw + gh; pass++) {
    const add = [];
    for (let k = 0; k < n; k++) {
      if (ok[k]) {
        continue;
      }
      const near = neighbours(k).filter(q => ok[q]);
      if (near.length) {
        add.push([k, bg.map(channel => near.reduce((s, q) => s + channel[q], 0) / near.length)]);
      }
    }
    if (!add.length) {
      break;
    }
    for (const [k, values] of add) {
      values.forEach((value, c) => (bg[c][k] = value));
      ok[k] = 1;
    }
  }
  for (const channel of bg) {
    const copy = channel.slice();
    for (let y = 0; y < gh; y++) {
      for (let x = 0; x < gw; x++) {
        let sum = 0;
        let count = 0;
        for (let j = Math.max(0, y - 1); j <= Math.min(gh - 1, y + 1); j++) {
          for (let i = Math.max(0, x - 1); i <= Math.min(gw - 1, x + 1); i++) {
            sum += copy[j * gw + i];
            count++;
          }
        }
        channel[y * gw + x] = sum / count;
      }
    }
  }

  const out = image(w, h);
  const d = out.data;
  for (let y = 0; y < h; y++) {
    const fy = Math.min(gh - 1, Math.max(0, (y + 0.5) / C - 0.5));
    const y0 = fy | 0;
    const y1 = Math.min(gh - 1, y0 + 1);
    const ty = fy - y0;
    for (let x = 0; x < w; x++) {
      const fx = Math.min(gw - 1, Math.max(0, (x + 0.5) / C - 0.5));
      const x0 = fx | 0;
      const x1 = Math.min(gw - 1, x0 + 1);
      const tx = fx - x0;
      const i = (y * w + x) * 4;
      for (let c = 0; c < 3; c++) {
        const b = bg[c];
        const paperValue =
          (b[y0 * gw + x0] * (1 - tx) + b[y0 * gw + x1] * tx) * (1 - ty) +
          (b[y1 * gw + x0] * (1 - tx) + b[y1 * gw + x1] * tx) * ty;
        // 紙色的 97% 以上算白。
        d[i + c] = (data[i + c] / (Math.max(paperValue, 30) * 0.97)) * 255;
      }
      d[i + 3] = 255;
    }
  }
  return out;
}

// 單頁 PDF，JPEG 原樣嵌入（DCTDecode）。
export function toPdf(jpeg, pxWidth, pxHeight, page) {
  return toPdfPages([{ jpeg, width: pxWidth, height: pxHeight, size: page }]);
}

// 多頁版：每頁一張圖。images：[{ jpeg, width, height（像素）, size: [pt, pt] }]。
export function toPdfPages(images) {
  const encoder = new TextEncoder();
  const parts = [];
  const offsets = [];
  let length = 0;
  const put = s => {
    const bytes = typeof s === "string" ? encoder.encode(s) : s;
    parts.push(bytes);
    length += bytes.length;
  };
  const object = (number, body, stream) => {
    offsets[number] = length;
    put(`${number} 0 obj\n${body}\n`);
    if (stream) {
      put("stream\n");
      put(stream);
      put("\nendstream\n");
    }
    put("endobj\n");
  };
  const f = value => value.toFixed(2);
  put("%PDF-1.5\n%");
  put(new Uint8Array([0xe2, 0xe3, 0xcf, 0xd3, 0x0a]));
  object(1, "<</Type/Catalog/Pages 2 0 R>>");
  // 每頁三個物件：頁面、內容串流、圖片。
  object(2, `<</Type/Pages/Kids[${images.map((_, i) => `${3 + i * 3} 0 R`).join(" ")}]/Count ${images.length}>>`);
  images.forEach(({ jpeg, width, height, size }, i) => {
    const number = 3 + i * 3;
    const [x, y, w, h] = place(width, height, size);
    const content = encoder.encode(`q ${f(w)} 0 0 ${f(h)} ${f(x)} ${f(y)} cm /I Do Q`);
    object(number, `<</Type/Page/Parent 2 0 R/MediaBox[0 0 ${f(size[0])} ${f(size[1])}]/Resources<</XObject<</I ${number + 2} 0 R>>>>/Contents ${number + 1} 0 R>>`);
    object(number + 1, `<</Length ${content.length}>>`, content);
    object(
      number + 2,
      `<</Type/XObject/Subtype/Image/Width ${width}/Height ${height}/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/DCTDecode/Length ${jpeg.length}>>`,
      jpeg
    );
  });
  const count = 3 + images.length * 3;
  const xref = length;
  const entries = offsets.slice(1).map(offset => `${String(offset).padStart(10, "0")} 00000 n \n`).join("");
  put(`xref\n0 ${count}\n0000000000 65535 f \n${entries}trailer\n<</Size ${count}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`);
  const data = new Uint8Array(length);
  let offset = 0;
  for (const part of parts) {
    data.set(part, offset);
    offset += part.length;
  }
  return data;
}

// 原圖檔名 → 不含副檔名的「<原檔名><後綴>」。
export function scanBase(filename, suffix) {
  const base = filename
    .normalize("NFC")
    .replace(/\p{Cc}/gu, "")
    .replace(/[/\\:]/g, "-")
    .replace(/\.[^.]*$/, "")
    .trim()
    .replace(/^[.\s]+/, "");
  // 255 位元組扣掉後綴、序號與 .pdf。
  const room = 255 - new TextEncoder().encode(`${suffix}-999.pdf`).length;
  return `${cap(base, room).trim() || "Untitled"}${suffix}`.normalize("NFC");
}

// 第一個不存在的檔名：base.pdf、base-2.pdf、…
export async function freeName(base, exists) {
  let name = `${base}.pdf`;
  for (let i = 2; i < 1000 && (await exists(name)); i++) {
    name = `${base}-${i}.pdf`;
  }
  return name;
}
