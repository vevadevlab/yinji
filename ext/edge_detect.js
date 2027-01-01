// 紙張四角偵測：邊緣 → 有方向的 Hough 直線 → 四邊形組合評分。純演算法，無模型、無相依。
// detectCorners({width, height, data}) -> [[x,y] 左上, 右上, 右下, 左下] 或 null（不確定）。
// 座標是輸入影像的像素；紙角在照片外時最多超出 5%。

export const PARAMS = {
  long: 480,       // 內部縮圖長邊
  edge: 2.5,       // 邊緣像素最小強度（每像素階差）
  cap: 8,          // 投票上限：避免文字、強反差壓過淡的紙邊
  peaks: 160,      // Hough 峰數
  lines: 48,       // 進入組合的有向邊數
  T: 9,            // 兩側階差達到此值視為完全支持
  color: 0.7,      // 只有顏色差、沒有「內側較亮」時的支持折扣
  minSide: 0.12,   // 邊長至少為短邊的比例
  minArea: 0.04,
  outside: 0.05,
  tilt: 0.55,      // 對邊夾角上限（弧度）
  ext: 0.5,        // 邊越過角仍延續的扣分
  go: 0.62,        // 兩側鄰邊同時延續超過此值：這一邊是假的（紙被切斷），淘汰
  one: 0.3,        // 只有單側延續時的扣分比重
  size: 0.05,      // 面積加分（取對數）
  dark: 0.25,      // 內側一圈偏暗的扣分
  accept: 0.62,    // 低於此分數回 null
  margin: 0,       // 向外留邊（對角線比例）；留邊會帶進桌面
};

// 先用邊緣法；它不確定時才退回亮度分割法（深色頁首、色帶、細長收據靠它補）
export function detectCorners(img, params = {}) {
  return byEdges(img, params) ?? bySegments(img);
}

function byEdges(img, params) {
  const P = { ...PARAMS, ...params };
  const s = shrink(img, P.long);
  const seen = [], veto = [];
  for (const c of search(s, P)) {
    if (c.score < P.accept || seen.length >= 16) break;
    const q = refine(s, c.q);
    if (seen.some(o => o.every((p, i) => Math.hypot(p[0] - q[i][0], p[1] - q[i][1]) < 2.5))) continue;
    seen.push(q);
    if (veto.some(v => q.every(p => contains(v, p, 6)))) continue;
    if (continues(s, q, P) > P.go) veto.push(q);
    else return finish(q, s, img, P);
  }
  return null;
}

const contains = (q, [x, y], slack) => q.every(([ax, ay], i) => {
  const [bx, by] = q[(i + 1) % 4];
  return (bx - ax) * (y - ay) - (by - ay) * (x - ax) >= -slack * Math.hypot(bx - ax, by - ay);
});

// 精修後的四邊：某一邊的兩側鄰邊是否都越過它繼續延伸（紙被切斷，例如深色頁首頁尾、超出照片）
function continues(s, q, P) {
  const e = q.map((a, i) => {
    const b = q[(i + 1) % 4], L = Math.hypot(b[0] - a[0], b[1] - a[1]), nx = -(b[1] - a[1]) / L, ny = (b[0] - a[0]) / L;
    const l = profile(s, { a: Math.atan2(ny, nx), r: nx * a[0] + ny * a[1] }, P).find(l => l.nx * nx + l.ny * ny > 0);
    const r = l && side(l, a, b);
    return r ? [r.ep, r.eq] : [0, 0];
  });
  return Math.max(...e.map((_, i) => Math.min(e[(i + 3) % 4][1], e[(i + 1) % 4][0])));
}

// 面積平均縮圖；v＝亮度－彩度（紙通常比桌面亮而不帶色）
export function shrink({ width: W, height: H, data }, long) {
  const scale = Math.max(1, Math.max(W, H) / long);
  const w = Math.round(W / scale), h = Math.round(H / scale), n = w * h;
  const rgb = new Float32Array(n * 3), cnt = new Uint32Array(n), xs = new Int32Array(W);
  for (let x = 0; x < W; x++) xs[x] = Math.min(w - 1, (x * w / W) | 0);
  for (let y = 0; y < H; y++) {
    const row = Math.min(h - 1, (y * h / H) | 0) * w;
    for (let x = 0, i = y * W * 4; x < W; x++, i += 4) {
      const k = row + xs[x], j = 3 * k;
      rgb[j] += data[i]; rgb[j + 1] += data[i + 1]; rgb[j + 2] += data[i + 2]; cnt[k]++;
    }
  }
  const v = new Float32Array(n);
  for (let k = 0; k < n; k++) {
    const r = rgb[3 * k] /= cnt[k], g = rgb[3 * k + 1] /= cnt[k], b = rgb[3 * k + 2] /= cnt[k];
    v[k] = 0.3 * r + 0.59 * g + 0.11 * b - 0.5 * (Math.max(r, g, b) - Math.min(r, g, b));
  }
  return { w, h, rgb, v, sx: W / w, sy: H / h };
}

// 三通道合併梯度（Di Zenzo 結構張量）＋非極大值抑制
function edges({ w, h, rgb }, P) {
  const n = w * h, mag = new Float32Array(n), ang = new Float32Array(n), out = [];
  for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) {
    const k = y * w + x;
    let xx = 0, yy = 0, xy = 0;
    for (let c = 0; c < 3; c++) {
      const a = rgb[3 * (k - w - 1) + c], b = rgb[3 * (k - w) + c], d = rgb[3 * (k - w + 1) + c], e = rgb[3 * (k - 1) + c];
      const f = rgb[3 * (k + 1) + c], g = rgb[3 * (k + w - 1) + c], i = rgb[3 * (k + w) + c], j = rgb[3 * (k + w + 1) + c];
      const gx = (d + 2 * f + j - a - 2 * e - g) / 8, gy = (g + 2 * i + j - a - 2 * b - d) / 8;
      xx += gx * gx; yy += gy * gy; xy += gx * gy;
    }
    ang[k] = 0.5 * Math.atan2(2 * xy, xx - yy); // 法線方向
    mag[k] = Math.sqrt((xx + yy + Math.sqrt((xx - yy) ** 2 + 4 * xy * xy)) / 6);
  }
  for (let y = 2; y < h - 2; y++) for (let x = 2; x < w - 2; x++) {
    const k = y * w + x, m = mag[k];
    if (m < P.edge) continue;
    const dx = Math.round(Math.cos(ang[k]) * 1.2), dy = Math.round(Math.sin(ang[k]) * 1.2);
    if (m >= mag[k + dy * w + dx] && m > mag[k - dy * w - dx]) out.push(k);
  }
  return { mag, ang, list: out };
}

const NA = 180;
function hough({ w, h }, E, P) {
  const R = Math.ceil(Math.hypot(w, h)) + 4, W = 2 * R, acc = new Float32Array(NA * W);
  const C = [], S = [];
  for (let a = 0; a < NA; a++) { C.push(Math.cos(a * Math.PI / NA)); S.push(Math.sin(a * Math.PI / NA)); }
  for (const k of E.list) {
    const x = k % w, y = (k / w) | 0, a0 = Math.round(E.ang[k] * NA / Math.PI), m = Math.min(P.cap, E.mag[k]);
    for (let d = -4; d <= 4; d++) {
      const a = (a0 + d + 2 * NA) % NA, r = x * C[a] + y * S[a] + R, i = r | 0, f = r - i;
      acc[a * W + i] += m * (1 - f); acc[a * W + i + 1] += m * f;
    }
  }
  const pk = [];
  for (let a = 0; a < NA; a++) for (let r = 2; r < W - 2; r++) {
    const m = acc[a * W + r];
    if (m < 60) continue;
    let top = true;
    for (let da = -2; da <= 2 && top; da++) {
      let b = a + da, q = r;
      if (b < 0 || b >= NA) { b = (b + NA) % NA; q = 2 * R - r; }
      for (let dr = -2; dr <= 2; dr++) {
        const o = acc[b * W + q + dr];
        if (o > m || (o === m && (da < 0 || (da === 0 && dr < 0)))) { top = false; break; }
      }
    }
    if (top) pk.push({ m, a: a * Math.PI / NA, r: r - R });
  }
  return pk.sort((p, q) => q.m - p.m).slice(0, P.peaks);
}

// 沿直線量兩側階差，做成前綴和；同一條線分兩個方向（哪側是紙）
function profile({ w, h, rgb, v }, { a, r }, P) {
  const nx = Math.cos(a), ny = Math.sin(a), ux = -ny, uy = nx, D = Math.ceil(Math.hypot(w, h)), L = 2 * D + 1;
  const dv = new Float32Array(L), dc = new Float32Array(L), on = new Uint8Array(L);
  let first = -1, last = -1;
  for (let i = 0; i < L; i++) {
    const t = i - D, x = nx * r + ux * t, y = ny * r + uy * t;
    let n = 0, sv = 0, c0 = 0, c1 = 0, c2 = 0;
    for (let o = 2; o <= 4; o++) {
      const x1 = Math.round(x + nx * o), y1 = Math.round(y + ny * o), x2 = Math.round(x - nx * o), y2 = Math.round(y - ny * o);
      if (x1 < 0 || y1 < 0 || x2 < 0 || y2 < 0 || x1 >= w || x2 >= w || y1 >= h || y2 >= h) continue;
      const p = y1 * w + x1, q = y2 * w + x2;
      n++; sv += v[p] - v[q]; c0 += rgb[3 * p] - rgb[3 * q]; c1 += rgb[3 * p + 1] - rgb[3 * q + 1]; c2 += rgb[3 * p + 2] - rgb[3 * q + 2];
    }
    if (!n) continue;
    if (first < 0) first = i;
    last = i; on[i] = 1; dv[i] = sv / n; dc[i] = Math.sqrt((c0 * c0 + c1 * c1 + c2 * c2) / 3) / n;
  }
  if (last - first < 20) return [];
  const out = [];
  for (const sign of [1, -1]) {
    const pre = new Float32Array(L + 1), cnt = new Int32Array(L + 1);
    let run = 0, best = 0;
    for (let i = 0; i < L; i++) {
      let f = 0;
      if (on[i]) {
        let sv = 0, sc = 0, n = 0;
        for (let j = Math.max(first, i - 2); j <= Math.min(last, i + 2); j++) { sv += dv[j]; sc += dc[j]; n++; }
        sv = sv * sign / n; sc /= n;
        f = Math.max(Math.min(1, sv / P.T), P.color * Math.min(1, sc / P.T - 0.3), -0.5);
        run = Math.max(0, run + f - 0.5); best = Math.max(best, run);
      }
      pre[i + 1] = pre[i] + f; cnt[i + 1] = cnt[i] + on[i];
    }
    if (best > 8) out.push({ nx: nx * sign, ny: ny * sign, r: r * sign, ux, uy, D, L, pre, cnt, best });
  }
  return out;
}

const mean = (l, a, b) => {
  const i = Math.max(0, Math.min(l.L, Math.round(a) + l.D)), j = Math.max(0, Math.min(l.L, Math.round(b) + l.D)), n = l.cnt[j] - l.cnt[i];
  return n > 0 ? [(l.pre[j] - l.pre[i]) / n, n] : [0, 0];
};
const cross2 = (a, b) => { // 兩條有向線的交點
  const d = a.nx * b.ny - a.ny * b.nx;
  return [(a.r * b.ny - b.r * a.ny) / d, (a.nx * b.r - b.nx * a.r) / d];
};

// 一條邊在兩角之間的支持度，以及越過兩角的延續
function side(l, p, q) {
  let a = p[0] * l.ux + p[1] * l.uy, b = q[0] * l.ux + q[1] * l.uy;
  const flip = a > b;
  if (flip) [a, b] = [b, a];
  const len = b - a, [f, n] = mean(l, a + 2, b - 2);
  const e = [mean(l, a - 22, a - 3), mean(l, b + 3, b + 22)].map(([m, c]) => c >= 2 ? Math.max(0, m) : 0);
  return { len, f, inside: n / Math.max(1, len - 4), ep: e[flip ? 1 : 0], eq: e[flip ? 0 : 1] };
}

export function search(s, P) {
  const { w, h } = s, E = edges(s, P);
  const ls = hough(s, E, P).flatMap(p => profile(s, p, P)).sort((a, b) => b.best - a.best).slice(0, P.lines);
  const pairs = [], minLen = P.minSide * Math.min(w, h), ct = -Math.cos(P.tilt);
  for (let i = 0; i < ls.length; i++) for (let j = i + 1; j < ls.length; j++) {
    const a = ls[i], b = ls[j];
    if (a.nx * b.nx + a.ny * b.ny > ct) continue;
    pairs.push([a, b, Math.atan2(a.ny - b.ny, a.nx - b.nx)]);
  }
  const mx = w * P.outside, my = h * P.outside, out = [];
  for (let i = 0; i < pairs.length; i++) for (let j = i + 1; j < pairs.length; j++) {
    const [a, c, t1] = pairs[i], [b, d, t2] = pairs[j];
    if (Math.abs(Math.cos(t1 - t2)) > 0.6) continue;
    const q = [cross2(a, b), cross2(b, c), cross2(c, d), cross2(d, a)];
    let ok = true;
    for (const [x, y] of q) if (!(x > -mx && y > -my && x < w + mx && y < h + my)) { ok = false; break; }
    if (!ok) continue;
    // 每個角都要在對面兩邊的內側
    const L = [a, b, c, d];
    for (let k = 0; k < 4 && ok; k++) for (const m of [2, 3]) {
      const l = L[(k + m) % 4], p = q[k];
      if (l.nx * p[0] + l.ny * p[1] - l.r < minLen * 0.6) { ok = false; break; }
    }
    if (!ok) continue;
    const A = area(q) / (w * h);
    if (A < P.minArea) continue;
    let sum = 0, min = 1, ext = 0, on = 0;
    const ep = [], eq = [];
    for (let k = 0; k < 4; k++) {
      const r = side(L[k], q[(k + 3) % 4], q[k]);
      if (r.len < minLen || r.inside < 0.6) { ok = false; break; }
      sum += r.f; min = Math.min(min, r.f); ep[k] = r.ep; eq[k] = r.eq;
      if (min < 0.3) { ok = false; break; }
    }
    if (!ok) continue;
    // 兩側鄰邊都越過這一邊繼續延伸，表示紙還沒完；只有單側則輕扣
    for (let k = 0; k < 4; k++) {
      const x = eq[(k + 3) % 4], y = ep[(k + 1) % 4];
      on = Math.max(on, Math.min(x, y));
      ext += Math.min(x, y) + P.one * (x + y) / 2;
    }
    if (on > P.go) continue;
    const score = 0.6 * sum / 4 + 0.4 * min - P.ext * ext / 4 + P.size * Math.log(A / 0.15);
    out.push({ score, q, min, mean: sum / 4, ext: ext / 4, on, A });
  }
  out.sort((a, b) => b.score - a.score);
  const top = out.slice(0, 300);
  for (const c of top) c.score -= P.dark * (c.dark = darkRim(s, c.q));
  return top.sort((a, b) => b.score - a.score);
}

// 四邊內側一圈明顯比紙色暗的比例：框到紙外（例如旁邊的鍵盤）時會偏高
function darkRim({ w, h, v }, q0) {
  const q = order(q0), z = [];
  for (let i = 0; i < 4; i++) {
    const a = q[i], b = q[(i + 1) % 4], L = Math.hypot(b[0] - a[0], b[1] - a[1]), nx = -(b[1] - a[1]) / L, ny = (b[0] - a[0]) / L;
    for (let k = 1; k < 30; k++) {
      const x = Math.round(a[0] + (b[0] - a[0]) * k / 30 + nx * 4), y = Math.round(a[1] + (b[1] - a[1]) * k / 30 + ny * 4);
      if (x >= 0 && y >= 0 && x < w && y < h) z.push(v[y * w + x]);
    }
  }
  z.sort((a, b) => a - b);
  const paper = z[Math.floor(z.length * 0.75)];
  return z.filter(t => t < paper * 0.6).length / z.length;
}

const area = q => Math.abs(q.reduce((s, p, i) => s + p[0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * p[1], 0)) / 2;

export function order(q) {
  const c = [0, 1].map(k => q.reduce((s, p) => s + p[k], 0) / 4);
  const s = [...q].sort((a, b) => Math.atan2(a[1] - c[1], a[0] - c[0]) - Math.atan2(b[1] - c[1], b[0] - c[0]));
  let first = 0;
  s.forEach((p, i) => { if (p[0] + p[1] < s[first][0] + s[first][1]) first = i; });
  return [0, 1, 2, 3].map(i => s[(first + i) % 4]);
}

// 每邊各段找階差最大的位置，重新配直線
export function refine({ w, h, rgb }, q0) {
  const q = order(q0);
  const at = (x, y, c) => rgb[3 * (Math.max(0, Math.min(h - 1, Math.round(y))) * w + Math.max(0, Math.min(w - 1, Math.round(x)))) + c];
  const lines = q.map((a, i) => {
    const b = q[(i + 1) % 4], L = Math.hypot(b[0] - a[0], b[1] - a[1]), ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L, nx = uy, ny = -ux;
    const pts = [], step = 6;
    for (let t = 4; t + step <= L - 4; t += step) {
      let best = 0, bo = 0;
      const prof = [];
      for (let o = -5; o <= 5; o++) {
        const m = [0, 0, 0];
        for (let k = 0; k < step; k++) for (let c = 0; c < 3; c++) m[c] += at(a[0] + ux * (t + k) + nx * o, a[1] + uy * (t + k) + ny * o, c) / step;
        prof.push(m);
      }
      for (let o = -3; o <= 3; o++) {
        let g = 0;
        for (let c = 0; c < 3; c++) g += (prof[o + 6][c] + prof[o + 7][c] * 0.5 - prof[o + 4][c] - prof[o + 3][c] * 0.5) ** 2;
        g = Math.sqrt(g) * (1 - 0.06 * Math.abs(o));
        if (g > best) { best = g; bo = o; }
      }
      if (best > 4) pts.push([t + step / 2, bo]);
    }
    if (pts.length < 4) return [a, b];
    // 穩健直線（Theil–Sen）
    const sl = [];
    for (let m = 0; m < pts.length; m++) for (let k = m + 1; k < pts.length; k++) sl.push((pts[k][1] - pts[m][1]) / (pts[k][0] - pts[m][0]));
    const med = z => z.sort((x, y) => x - y)[z.length >> 1], k = med(sl), c = med(pts.map(p => p[1] - k * p[0]));
    return [[a[0] + nx * c, a[1] + ny * c], [b[0] + nx * (c + k * L), b[1] + ny * (c + k * L)]];
  });
  const r = lines.map((l, i) => meet(...lines[(i + 3) % 4], ...l));
  return r.every((p, i) => p && Math.hypot(p[0] - q[i][0], p[1] - q[i][1]) < 10) ? r : q;
}

function meet(a, b, c, d) {
  const r = [b[0] - a[0], b[1] - a[1]], s = [d[0] - c[0], d[1] - c[1]], den = r[0] * s[1] - r[1] * s[0];
  if (Math.abs(den) < 1e-9) return null;
  const t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den;
  return [a[0] + t * r[0], a[1] + t * r[1]];
}

// 換回原圖座標並向外留邊
export function finish(q, s, img, P) {
  const big = q.map(([x, y]) => [(x + 0.5) * s.sx, (y + 0.5) * s.sy]), m = P.margin * Math.hypot(img.width, img.height);
  const lines = big.map((a, i) => {
    const b = big[(i + 1) % 4], L = Math.hypot(b[0] - a[0], b[1] - a[1]), nx = (b[1] - a[1]) / L * m, ny = -(b[0] - a[0]) / L * m;
    return [[a[0] + nx, a[1] + ny], [b[0] + nx, b[1] + ny]];
  });
  const mx = img.width * P.outside, my = img.height * P.outside;
  return lines.map((l, i) => {
    const p = meet(...lines[(i + 3) % 4], ...l);
    return [Math.min(img.width + mx, Math.max(-mx, p[0])), Math.min(img.height + my, Math.max(-my, p[1]))];
  });
}

// ---- 亮度分割法（原 classic_detect.js） ----
const bySegments = (() => {
const PARAMS = {
  long: 400,      // 內部縮圖長邊
  minBlob: 0.03,  // 連通塊最小面積比
  minArea: 0.04,  // 四邊形最小面積比
  T: 14,          // 邊兩側平均色差門檻
  seg: 14,        // 一段的長度（縮圖像素）
  step: 12,       // 亮度門檻掃描間隔
  rel: 0.2,       // 外推時的色差至少要有原側邊的幾成
  need: 0.8,      // 每邊通過段數比例
  outside: 0.05,  // 角可超出照片的比例
  inside: 0.6,    // 每邊在照片內的取樣比例
  margin: 0,      // 留邊（對角線比例）
};

function detectCorners(img, params = {}) {
  const P = { ...PARAMS, ...params };
  const s = shrink(img, P.long);
  // Otsu 門檻的候選優先；掃描門檻只在前者都不過時採用。同組由大到小
  const cands = candidates(s, P).sort((a, b) => a.tier - b.tier || area(b) - area(a));
  let veto = null;
  for (const q of cands) {
    if (veto && q.every(p => contains(veto, p, 6))) continue;
    const r = settle(s, q, P);
    if (r === "cut") veto = veto ?? q;
    else if (r) return finish(r, s.scale, img, P);
  }
  return null;
}

// 面積平均縮圖
function shrink({ width: W, height: H, data }, long) {
  const scale = Math.max(1, Math.max(W, H) / long);
  const w = Math.round(W / scale), h = Math.round(H / scale);
  const sum = new Float64Array(w * h * 3), n = new Uint32Array(w * h);
  const xs = new Int32Array(W);
  for (let x = 0; x < W; x++) xs[x] = Math.min(w - 1, (x * w / W) | 0);
  for (let y = 0; y < H; y++) {
    const row = Math.min(h - 1, (y * h / H) | 0) * w;
    for (let x = 0, i = y * W * 4; x < W; x++, i += 4) {
      const k = row + xs[x];
      sum[3 * k] += data[i]; sum[3 * k + 1] += data[i + 1]; sum[3 * k + 2] += data[i + 2]; n[k]++;
    }
  }
  const rgb = new Float32Array(w * h * 3);
  for (let i = 0; i < rgb.length; i++) rgb[i] = sum[i] / n[(i / 3) | 0];
  return { w, h, rgb, scale: W / w, sy: H / h };
}

// （亮度－彩度）分三類的 Otsu 門檻
function otsu2(hist, n) {
  const c = [0], m = [0];
  for (let i = 0; i < 256; i++) { c.push(c[i] + hist[i]); m.push(m[i] + i * hist[i]); }
  const part = (a, b) => { const k = c[b] - c[a]; return k ? (m[b] - m[a]) ** 2 / k : 0; };
  let best = -1, T = [85, 170];
  for (let a = 1; a < 255; a++) for (let b = a + 1; b < 256; b++) {
    const q = part(0, a) + part(a, b) + part(b, 256);
    if (q > best) { best = q; T = [a - 1, b - 1]; }
  }
  return T;
}

// 每個夠大的亮連通塊各出一個候選四邊形
function candidates({ w, h, rgb }, P) {
  const n = w * h, v = new Uint8Array(n), hist = new Array(256).fill(0);
  for (let i = 0; i < n; i++) {
    const r = rgb[3 * i], g = rgb[3 * i + 1], b = rgb[3 * i + 2];
    v[i] = Math.max(0, 0.3 * r + 0.59 * g + 0.11 * b - (Math.max(r, g, b) - Math.min(r, g, b)));
    hist[v[i]]++;
  }
  const out = [], stack = new Int32Array(n);
  // 三類 Otsu 加固定間隔掃描：亮桌面、反光時單靠 Otsu 分不出紙
  const levels = otsu2(hist, n);
  const scan = [];
  for (let T = 60; T <= 240; T += P.step) scan.push(T);
  for (const [T, tier] of [...levels.map(t => [t, 0]), ...scan.map(t => [t, 1])]) {
    const seen = new Uint8Array(n);
    for (let s = 0; s < n; s++) {
      if (seen[s] || v[s] <= T) continue;
      let top = 0, len = 0;
      const lo = new Int32Array(h).fill(w), hi = new Int32Array(h).fill(-1);
      stack[top++] = s; seen[s] = 1;
      while (top) {
        const k = stack[--top], x = k % w, y = (k / w) | 0;
        len++;
        if (x < lo[y]) lo[y] = x;
        if (x > hi[y]) hi[y] = x;
        if (x && !seen[k - 1] && v[k - 1] > T) { seen[k - 1] = 1; stack[top++] = k - 1; }
        if (x < w - 1 && !seen[k + 1] && v[k + 1] > T) { seen[k + 1] = 1; stack[top++] = k + 1; }
        if (y && !seen[k - w] && v[k - w] > T) { seen[k - w] = 1; stack[top++] = k - w; }
        if (y < h - 1 && !seen[k + w] && v[k + w] > T) { seen[k + w] = 1; stack[top++] = k + w; }
      }
      if (len < P.minBlob * n) continue;
      const q = quadOf(lo, hi);
      if (q && !out.some(o => o.every((p, i) => Math.hypot(p[0] - q[i][0], p[1] - q[i][1]) < 2))) out.push(Object.assign(q, { tier }));
    }
  }
  return out;
}

const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);

// 凸包後併邊到四邊（只向外擴）
function quadOf(lo, hi) {
  const pts = [];
  for (let y = 0; y < lo.length; y++) if (hi[y] >= 0) pts.push([lo[y], y], [hi[y] + 1, y], [lo[y], y + 1], [hi[y] + 1, y + 1]);
  pts.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const half = list => {
    const s = [];
    for (const p of list) { while (s.length > 1 && cross(s[s.length - 2], s[s.length - 1], p) <= 0) s.pop(); s.push(p); }
    s.pop();
    return s;
  };
  const hull = [...half(pts), ...half([...pts].reverse())];
  while (hull.length > 4) {
    let pick = null;
    const m = hull.length;
    for (let i = 0; i < m; i++) {
      const p = meet(hull[(i + m - 1) % m], hull[i], hull[(i + 2) % m], hull[(i + 1) % m], true);
      if (!p) continue;
      const a = Math.abs(cross(hull[i], p, hull[(i + 1) % m]));
      if (!pick || a < pick.a) pick = { a, i, p };
    }
    if (!pick) return null;
    hull[pick.i] = pick.p;
    hull.splice((pick.i + 1) % m, 1);
  }
  return hull.length === 4 ? order(hull) : null;
}

// 直線 ab 與 cd 的交點；beyond=true 時只接受落在 b、d 之後的交點
function meet(a, b, c, d, beyond = false) {
  const r = [b[0] - a[0], b[1] - a[1]], s = [d[0] - c[0], d[1] - c[1]];
  const den = r[0] * s[1] - r[1] * s[0];
  if (Math.abs(den) < 1e-9) return null;
  const t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den;
  const u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den;
  if (beyond && (t < 1 || u < 1)) return null;
  return [a[0] + t * r[0], a[1] + t * r[1]];
}

function order(q) {
  const c = [0, 1].map(k => q.reduce((s, p) => s + p[k], 0) / 4);
  const s = [...q].sort((a, b) => Math.atan2(a[1] - c[1], a[0] - c[0]) - Math.atan2(b[1] - c[1], b[0] - c[0]));
  let first = 0;
  s.forEach((p, i) => { if (p[0] + p[1] < s[first][0] + s[first][1]) first = i; });
  return [0, 1, 2, 3].map(i => s[(first + i) % 4]);
}

const area = q => Math.abs(q.reduce((s, p, i) => s + p[0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * p[1], 0)) / 2;
const contains = (q, p, slack) => q.every((a, i) => {
  const b = q[(i + 1) % 4];
  return cross(a, b, p) >= -slack * Math.hypot(b[0] - a[0], b[1] - a[1]);
});

// 沿 a 往方向 u 的一段，兩側平均色差（向量）；取樣大半在照片外回 null
function segment({ w, h, rgb }, a, u, t0, t1) {
  const nx = u[1], ny = -u[0], d = [0, 0, 0];
  let n = 0, all = 0;
  for (let t = t0; t < t1; t++) for (let off = 2; off <= 5; off++) {
    all++;
    const x = a[0] + u[0] * t, y = a[1] + u[1] * t;
    const x1 = Math.floor(x + nx * off), y1 = Math.floor(y + ny * off), x2 = Math.floor(x - nx * off), y2 = Math.floor(y - ny * off);
    if (x1 < 0 || y1 < 0 || x2 < 0 || y2 < 0 || x1 >= w || x2 >= w || y1 >= h || y2 >= h) continue;
    const i = 3 * (y1 * w + x1), j = 3 * (y2 * w + x2);
    d[0] += rgb[i] - rgb[j]; d[1] += rgb[i + 1] - rgb[j + 1]; d[2] += rgb[i + 2] - rgb[j + 2];
    n++;
  }
  return n < all * 0.5 ? null : d.map(c => c / n);
}

const unit = (a, b) => { const L = Math.hypot(b[0] - a[0], b[1] - a[1]); return [(b[0] - a[0]) / L, (b[1] - a[1]) / L]; };

function valid(s, q, P) {
  const { w, h } = s;
  const mx = w * P.outside, my = h * P.outside;
  if (q.some(([x, y]) => x < -mx || y < -my || x > w + mx || y > h + my)) return false;
  if (!q.every((a, i) => cross(a, q[(i + 1) % 4], q[(i + 2) % 4]) > 1)) return false;
  if (area(q) < P.minArea * w * h) return false;
  for (let i = 0; i < 4; i++) {
    const a = q[i], u = unit(a, q[(i + 1) % 4]), v = unit(a, q[(i + 3) % 4]);
    const ang = Math.acos(u[0] * v[0] + u[1] * v[1]);
    if (ang < 0.87 || ang > 2.27) return false;
    const L = Math.hypot(q[(i + 1) % 4][0] - a[0], q[(i + 1) % 4][1] - a[1]);
    let inImg = 0;
    for (let k = 0; k < 40; k++) {
      const t = L * (k + 0.5) / 40, x = a[0] + u[0] * t, y = a[1] + u[1] * t;
      if (x >= 2 && y >= 2 && x <= w - 2 && y <= h - 2) inImg++;
    }
    if (inImg < 40 * P.inside) return false;
    let ok = 0, n = 0;
    const count = Math.max(1, Math.floor((L - 6) / P.seg));
    for (let k = 0; k < count; k++) {
      const d = segment(s, a, u, 3 + k * (L - 6) / count, 3 + (k + 1) * (L - 6) / count);
      if (d === null) continue;
      n++;
      if (Math.hypot(...d) > P.T) ok++;
    }
    if (!n || ok < n * P.need) return false;
  }
  return true;
}

// 側邊超過角之後，邊還持續多長（rel：色差至少要有原側邊的幾成）
function run(s, from, corner, P, rel = P.rel) {
  const u = unit(from, corner), half = P.seg / 2;
  const side = segment(s, from, u, 3, Math.hypot(corner[0] - from[0], corner[1] - from[1]) - 3);
  const min = Math.max(P.T, side ? rel * Math.hypot(...side) : 0);
  let t = 3;
  while (t < 400) {
    const a = segment(s, corner, u, t, t + half), b = segment(s, corner, u, t + half, t + P.seg);
    if (a === null || b === null) break;
    const la = Math.hypot(...a), lb = Math.hypot(...b);
    if (la <= min || lb <= min || a[0] * b[0] + a[1] * b[1] + a[2] * b[2] < 0.8 * la * lb) break;
    t += half;
  }
  return t > 3 ? t + half : 0;
}

// 四邊各自看兩側鄰邊是否超出：兩側都超出就外推；只有一側超出很多視為可能截斷
function extend(s, q, P) {
  let cut = false, moved = false;
  const lines = q.map((a, i) => {
    const b = q[(i + 1) % 4];
    const ra = run(s, q[(i + 3) % 4], a, P), rb = run(s, q[(i + 2) % 4], b, P);
    if (ra && rb) {
      const u = unit(q[(i + 3) % 4], a), v = unit(q[(i + 2) % 4], b);
      moved = true;
      return [[a[0] + u[0] * ra, a[1] + u[1] * ra], [b[0] + v[0] * rb, b[1] + v[1] * rb]];
    }
    if (Math.max(ra, rb) >= 1.5 * P.seg) cut = true;
    // 兩側都有微弱的延續（例如深色頁尾配深色桌面）：分不清，視為可能截斷
    if (Math.min(run(s, q[(i + 3) % 4], a, P, 0), run(s, q[(i + 2) % 4], b, P, 0)) >= 1.5 * P.seg) cut = true;
    return [a, b];
  });
  const out = lines.map((l, i) => meet(...lines[(i + 3) % 4], ...l));
  return { quad: out.every(Boolean) ? out : null, moved, cut };
}

function settle(s, q, P) {
  let cur = q, last = valid(s, q, P) ? q : null, cut = false;
  for (let k = 0; k < 3; k++) {
    const e = extend(s, cur, P);
    cut = e.cut;
    if (!e.moved || !e.quad) break;
    cur = e.quad;
    cut = false;
    if (valid(s, cur, P)) last = cur;
  }
  if (!last) return null;
  if (last !== cur) cut = extend(s, last, P).cut || extend(s, last, P).moved;
  return cut ? "cut" : last;
}

// 換回原圖座標並向外留邊
function finish(q, scale, img, P) {
  const big = q.map(([x, y]) => [x * scale, y * scale]);
  const m = P.margin * Math.hypot(img.width, img.height);
  const lines = big.map((a, i) => {
    const b = big[(i + 1) % 4], u = unit(a, b), nx = u[1] * m, ny = -u[0] * m;
    return [[a[0] + nx, a[1] + ny], [b[0] + nx, b[1] + ny]];
  });
  const mx = img.width * P.outside, my = img.height * P.outside;
  return lines.map((l, i) => {
    const p = meet(...lines[(i + 3) % 4], ...l);
    return [Math.min(img.width + mx, Math.max(-mx, p[0])), Math.min(img.height + my, Math.max(-my, p[1]))];
  });
}
return detectCorners;
})();
