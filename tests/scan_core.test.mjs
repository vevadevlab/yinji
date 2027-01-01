// 執行：node --test tests/scan_core.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { aspect, detectQuad, flatten, freeName, inset, isConvex, isWhole, order, place, plan, rotateQuad, scanBase, solveH, toPdf, warp } from "../ext/scan_core.js";
import { detectCorners } from "../ext/edge_detect.js";

const apply = (h, [x, y]) => {
  const z = h[6] * x + h[7] * y + h[8];
  return [(h[0] * x + h[1] * y + h[2]) / z, (h[3] * x + h[4] * y + h[5]) / z];
};
const near = (a, b, tolerance = 1e-6) => assert.ok(Math.abs(a - b) <= tolerance, `${a} != ${b}`);

test("homography 把四角對到四角", () => {
  const src = [[0, 0], [100, 0], [100, 200], [0, 200]];
  const dst = [[12, 7], [95, 20], [110, 190], [3, 170]];
  const h = solveH(src, dst);
  src.forEach((p, i) => apply(h, p).forEach((v, k) => near(v, dst[i][k])));
});

test("四角排序、凸性、旋轉", () => {
  const q = [[0, 0], [10, 0], [10, 20], [0, 20]];
  assert.deepEqual(order([q[2], q[0], q[3], q[1]]), q);
  assert.ok(isConvex(q));
  assert.ok(!isConvex(order([[0, 0], [10, 0], [2, 2], [0, 10]])));
  assert.deepEqual(rotateQuad(q, 30), [[10, 0], [30, 0], [30, 10], [10, 10]]);
});

// 以針孔相機投影一張已知比例的紙（傾斜），估回寬高比。
function project(width, height, W, H, f) {
  const [a, b] = [0.45, -0.35];
  return [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy]) => {
    const [x, y] = [(sx * width) / 2, (sy * height) / 2];
    const x1 = x * Math.cos(b);
    const z1 = -x * Math.sin(b);
    const y2 = y * Math.cos(a) - z1 * Math.sin(a);
    const z2 = y * Math.sin(a) + z1 * Math.cos(a) + 500;
    return [(f * x1) / z2 + W / 2, (f * y2) / z2 + H / 2];
  });
}

test("長寬比：透視下估回原比例；正面拍退回邊長", () => {
  near(aspect(project(210, 297, 3000, 4000, 3000), 3000, 4000), 210 / 297, 0.005);
  near(aspect([[0, 0], [200, 0], [200, 100], [0, 100]], 400, 300), 2);
});

test("輸出尺寸：A4 直橫、不放大、上限 300dpi", () => {
  const portrait = plan([[0, 0], [1000, 0], [1000, 1400], [0, 1400]], 1000, 1400);
  assert.deepEqual(portrait.page, [595.28, 841.89]);
  assert.equal(portrait.height, 1400);
  const landscape = plan([[0, 0], [6000, 0], [6000, 3000], [0, 3000]], 6000, 3000);
  assert.deepEqual(landscape.page, [841.89, 595.28]);
  assert.equal(landscape.width, 3508);
  assert.equal(landscape.height, 1754);
  const [x, y, w, h] = place(2000, 1000, [595.28, 841.89]);
  near(x, 0);
  near(w, 595.28);
  near(y * 2 + h, 841.89);
});

const solid = (width, height, color) => {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let i = 0; i < data.length; i += 4) {
    data.set([...color(((i / 4) % width), Math.floor(i / 4 / width)), 255], i);
  }
  return { width, height, data };
};
const at = (img, x, y) => [...img.data.slice((y * img.width + x) * 4, (y * img.width + x) * 4 + 3)];

test("warp 只做幾何：正矩形裁切的像素值不變", () => {
  const img = solid(40, 40, (x, y) => [x * 6, y * 6, 100]);
  const out = warp(img, [[10, 10], [30, 10], [30, 30], [10, 30]], 20, 20);
  assert.deepEqual(at(out, 0, 0), at(img, 10, 10));
  assert.deepEqual(at(out, 19, 19), at(img, 29, 29));
});

test("去陰影：陰影紙面變白；灰色塊、紅色塊、深色塊與其中亮點不漂白", () => {
  const light = x => (x < 300 ? 1 : x > 500 ? 0.65 : 1 - (0.35 * (x - 300)) / 200);
  const inside = (x, y, x0, y0, x1, y1) => x >= x0 && x < x1 && y >= y0 && y < y1;
  const paint = (x, y) => {
    if (inside(x, y, 40, 40, 240, 200)) return [128, 128, 128]; // 灰塊
    if (inside(x, y, 320, 40, 420, 140)) return [200, 30, 30]; // 紅章
    if (inside(x, y, 100, 300, 500, 500)) return inside(x, y, 250, 390, 270, 410) ? [235, 235, 235] : [40, 40, 40];
    return [235, 232, 228];
  };
  const out = flatten(solid(800, 600, (x, y) => paint(x, y).map(v => v * light(x))));
  for (const [x, y] of [[10, 10], [400, 250], [700, 300]]) {
    assert.ok(at(out, x, y).every(v => v >= 250), `紙面 ${x},${y} ${at(out, x, y)}`);
  }
  near(at(out, 140, 120)[0], 128 / (235 * 0.97) * 255, 6); // 灰塊中央：只除掉紙色
  const red = at(out, 370, 90);
  assert.ok(red[0] > 190 && red[1] < 45 && red[2] < 45, `紅章 ${red}`);
  assert.ok(at(out, 150, 350)[0] < 60, `深色塊 ${at(out, 150, 350)}`);
  assert.ok(at(out, 350, 450)[0] < 70, `深色塊（陰影側） ${at(out, 350, 450)}`);
});

test("去陰影：裁切框偏一點（色塊邊緣和格線不平行、邊緣有模糊）灰底列仍保留", () => {
  const [W, H] = [1000, 1400];
  const soft = d => Math.min(1, Math.max(0, d / 3 + 0.5)); // 約 3px 的模糊邊
  for (let slant = -16; slant <= 16; slant += 2) {
    const img = solid(W, H, (x, y) => {
      const skew = (slant * (x - 500)) / 840;
      const cover = soft(Math.min(y - 920 - skew, 1010 + skew - y, x - 80, 920 - x));
      const light = 1 - (0.25 * y) / H;
      return [232, 229, 224].map(v => (v + (170 - v) * cover) * light);
    });
    const out = flatten(img);
    const light = 1 - (0.25 * 965) / H;
    for (const x of [200, 500, 800]) {
      near(at(out, x, 965)[0], Math.min(255, (170 * light) / (232 * light * 0.97) * 255), 8);
    }
    assert.ok(at(out, 500, 600)[0] >= 250, `紙面 slant=${slant}`);
  }
});

// 淺灰列只比紙暗 9%（228／251），列內有字；右半邊有漸層陰影。
test("去陰影：淺灰底列（比紙暗不到 10%、列內有字）保留，漸層陰影照樣去掉", () => {
  const [W, H] = [1000, 1400];
  const light = x => (x < 500 ? 1 : x > 800 ? 0.55 : 1 - (0.45 * (x - 500)) / 300);
  const text = (x, y) => y >= 625 && y < 665 && ((x >= 100 && x < 260) || (x >= 600 && x < 720)) && (x % 12 < 5 || y % 14 < 3);
  const img = solid(W, H, (x, y) => {
    const row = x >= 80 && x < 920 && y >= 610 && y < 675;
    return (text(x, y) ? [30, 30, 30] : row ? [228, 228, 228] : [252, 251, 248]).map(v => v * light(x));
  });
  const out = flatten(img);
  for (const x of [400, 550, 850]) {
    near(at(out, x, 642)[0], (228 / (252 * 0.97)) * 255, 6); // 灰列
    assert.ok(at(out, x, 400).every(v => v >= 250), `紙面 x=${x} ${at(out, x, 400)}`);
  }
});

test("PDF：單頁、頁面尺寸、JPEG 原樣嵌入、xref 位移正確", () => {
  const jpeg = new Uint8Array([0xff, 0xd8, 1, 2, 3, 0xff, 0xd9]);
  const pdf = toPdf(jpeg, 100, 200, [595.28, 841.89]);
  const text = Buffer.from(pdf).toString("latin1");
  assert.match(text, /\/MediaBox\[0 0 595\.28 841\.89\]/);
  assert.match(text, /\/Filter\/DCTDecode\/Length 7>>\nstream\n\xff\xd8\x01\x02\x03\xff\xd9\nendstream/);
  const xref = Number(/startxref\n(\d+)/.exec(text)[1]);
  assert.equal(text.slice(xref, xref + 4), "xref");
  [...text.slice(xref).matchAll(/(\d{10}) 00000 n/g)].forEach((m, i) => assert.ok(text.startsWith(`${i + 1} 0 obj`, Number(m[1]))));
});

test("檔名：後綴、清理、長檔名、序號不覆蓋", async () => {
  assert.equal(scanBase("IMG_1.JPG", "-掃描"), "IMG_1-掃描");
  assert.equal(scanBase("a/b:c.d.png", "-scan"), "a-b-c.d-scan");
  assert.equal(scanBase(".jpg", "-scan"), "Untitled-scan");
  assert.ok(Buffer.byteLength(`${scanBase("長".repeat(200) + ".jpg", "-掃描")}-999.pdf`) <= 255);
  const taken = new Set(["x.pdf", "x-2.pdf"]);
  assert.equal(await freeName("x", async n => taken.has(n)), "x-3.pdf");
  assert.equal(await freeName("y", async () => false), "y.pdf");
});

test("整張照片（snap=false）不把比例湊成 A4", () => {
  const quad = [[0, 0], [300, 0], [300, 400], [0, 400]];
  const whole = plan(quad, 300, 400, false);
  assert.ok(Math.abs(whole.width / whole.height - 0.75) < 0.01);
  const snapped = plan(quad, 300, 400);
  assert.ok(Math.abs(snapped.height / snapped.width - Math.SQRT2) < 0.01);
});

const picture = (width, height, color) => {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      data.set([...color(x, y), 255], (y * width + x) * 4);
    }
  }
  return { width, height, data };
};

test("抓邊：深色桌面上的紙抓得到四角，只有桌面回 null", () => {
  const desk = [70, 55, 45];
  const paper = picture(600, 800, (x, y) => (x >= 90 && x < 510 && y >= 100 && y < 700 ? [230, 228, 222] : desk));
  const truth = [[90, 100], [510, 100], [510, 700], [90, 700]];
  detectQuad(paper).forEach((p, i) => p.forEach((v, k) => near(v, truth[i][k], 10)));
  assert.equal(detectQuad(picture(600, 800, () => desk)), null);
});

test("拉正：超出照片的部分補白，照片內的部分不動", () => {
  const grey = picture(100, 100, () => [80, 80, 80]);
  const { data } = warp(grey, [[-5, -5], [105, -5], [105, 105], [-5, 105]], 110, 110);
  const at = (x, y) => data[(y * 110 + x) * 4];
  for (const [x, y] of [[0, 0], [109, 0], [109, 109], [0, 109], [55, 1], [1, 55], [108, 55], [55, 108]]) {
    assert.equal(at(x, y), 255, `${x},${y}`);
  }
  for (const [x, y] of [[6, 6], [103, 103], [55, 55]]) {
    assert.equal(at(x, y), 80, `${x},${y}`);
  }
});

test("整張：四角都在照片角落 1% 內", () => {
  const near1 = [[9, 1], [1000, 0], [995, 1990], [0, 2000]];
  assert.ok(isWhole(near1, 1000, 2000));
  assert.ok(!isWhole([[11, 0], [1000, 0], [1000, 2000], [0, 2000]], 1000, 2000));
  assert.ok(!isWhole([[0, 0], [1000, 0], [1000, 1900], [0, 2000]], 1000, 2000));
});

test("自動抓到邊：四角內收 1%，拉正後四邊沒有深色桌面邊；沒抓到邊仍回 null", () => {
  const [W, H] = [1200, 1600];
  const paper = picture(W, H, (x, y) => (x >= 180 && x < 1020 && y >= 200 && y < 1400 ? [230, 228, 222] : [62, 47, 37]));
  const raw = detectCorners(paper);
  const found = detectQuad(paper);
  found.forEach((p, i) => p.forEach((v, k) =>
    near(v, raw[i][k] + 0.01 * (raw[(i + 1) % 4][k] + raw[(i + 3) % 4][k] - 2 * raw[i][k]))));
  // 拉正後左右上下中線上，從邊緣往內連續的深色像素數。
  const border = quad => {
    const { width, height } = plan(quad, W, H);
    const out = warp(paper, quad, width, height);
    const [mx, my] = [width >> 1, height >> 1];
    return [d => [mx, d], d => [mx, height - 1 - d], d => [d, my], d => [width - 1 - d, my]].map(line => {
      let d = 0;
      while (d < 40 && at(out, ...line(d))[0] < 150) d++;
      return d;
    });
  };
  const after = border(found);
  after.forEach((d, i) => assert.equal(d, 0, `邊 ${i} 仍有 ${d}px 深色`));
  // 抓邊本身不往紙外留邊：抓到的四角離紙邊 0.2% 內。
  [[180, 200], [1020, 200], [1020, 1400], [180, 1400]].forEach((p, i) => p.forEach((v, k) => near(v, raw[i][k], 4)));
  assert.equal(detectQuad(picture(W, H, () => [62, 47, 37])), null);
});

test("內收不改變「整張」判定", () => {
  const whole = [[9, 1], [1000, 0], [995, 1990], [0, 2000]];
  assert.deepEqual(inset(whole, 1000, 2000), whole);
  // 超出照片 1.2%：內收後會落進 1% 內，保持原樣。
  const outside = [[-12, -24], [1012, -24], [1012, 2024], [-12, 2024]];
  assert.deepEqual(inset(outside, 1000, 2000), outside);
});

test("手動拖過的角：只收拖過的那幾角，旋轉後記號跟著角走", () => {
  const q = [[100, 100, true], [900, 100], [900, 1500], [100, 1500]];
  const dragged = p => p[2];
  // 只有左上角收：沿上邊與左邊各 1%。
  assert.deepEqual(inset(q, 1000, 2000, dragged), [[108, 114], [900, 100], [900, 1500], [100, 1500]]);
  // 轉 90 度後左上角變成右上角。
  assert.deepEqual(inset(rotateQuad(q, 2000), 2000, 1000, dragged), [[500, 100], [1886, 108], [1900, 900], [500, 900]]);
  // 沒拖過（自動抓到、已收過）：不重複收。
  const plain = q.map(([x, y]) => [x, y]);
  assert.deepEqual(inset(plain, 1000, 2000, dragged), plain);
  // 拖了但四角仍是整張：不收。
  const whole = [[5, 5, true], [1000, 0], [1000, 2000], [0, 2000]];
  assert.deepEqual(inset(whole, 1000, 2000, dragged), [[5, 5], [1000, 0], [1000, 2000], [0, 2000]]);
});
