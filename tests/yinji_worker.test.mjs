// 執行：node --test tests/*.mjs
// ext/ 裡跑在 pdf.js worker 的模組：相依換成假物件後直接載入原始碼。
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

async function load(name, stubs) {
  const code = readFileSync(new URL(`../ext/${name}`, import.meta.url), "utf8")
    .replace(/^import .*\n/gm, "");
  return import(`data:text/javascript,${encodeURIComponent(stubs + code)}`);
}

const textImage = () => load("yinji_text_image.js", `
  const LINE_FACTOR = 1.35, LINE_DESCENT_FACTOR = 0.35;
  const createImage = async () => ({ imageStream: { dict: new Map() } });
  class Dict { set() {} }
`);

const xref = { getNewTemporaryRef: () => ({}) };
const changes = { put() {} };

// 量太多次就當成無限迴圈（同步迴圈不能靠逾時中斷）。
function fakeCanvas(sizes, fail = false) {
  let measured = 0;
  globalThis.OffscreenCanvas = class {
    constructor(width, height) {
      sizes.push([width, height]);
      if (fail) {
        throw new RangeError("canvas");
      }
      Object.assign(this, { width, height });
    }
    getContext() {
      return {
        scale() {},
        fillText() {},
        measureText(text) {
          assert.ok(++measured < 20000, "量字寬超過上限：迴圈停不下來");
          return { width: text.length * (parseFloat(this.font) || 0) };
        },
      };
    }
  };
}

const field = { lines: ["中文"], width: 100, height: 20, color: [0, 0, 0], alignment: 0, maxLen: 0 };

test("字級是 Infinity 或 NaN：多行、單行、文字註記都會結束", async () => {
  const { fieldImage, freeTextImage } = await textImage();
  for (const fontSize of [Infinity, NaN]) {
    fakeCanvas([]);
    assert.ok(await fieldImage(xref, changes, { ...field, fontSize, multiLine: true }));
    assert.ok(await fieldImage(xref, changes, { ...field, fontSize, multiLine: false }));
    assert.ok(await freeTextImage(xref, changes, { value: "中", width: 100, height: 20, fontSize, color: [0, 0, 0] }));
  }
});

test("超寬、超高的欄位：畫布每邊不超過 8192", async () => {
  const { fieldImage } = await textImage();
  for (const [width, height] of [[1e7, 10], [10, 1e7], [1e9, 1e9]]) {
    const sizes = [];
    fakeCanvas(sizes);
    await fieldImage(xref, changes, { ...field, width, height, fontSize: 10, multiLine: false });
    assert.ok(sizes[0].every(v => v >= 1 && v <= 8192), `${width}x${height} -> ${sizes[0]}`);
  }
});

test("畫布配置失敗：回傳 null，不丟例外", async () => {
  const { fieldImage, freeTextImage } = await textImage();
  fakeCanvas([], true);
  assert.equal(await fieldImage(xref, changes, { ...field, fontSize: 0, multiLine: false }), null);
  assert.equal(await freeTextImage(xref, changes, { value: "中", width: 100, height: 20, fontSize: 12, color: [0, 0, 0] }), null);
});

test("拿掉主動內容：只留 GoTo／URI；資源名稱撞到 A、AA、EF 的字型不動", async () => {
  const { stripActive, Dict, Name, BaseStream } = await load("yinji_untrusted.js", `
    const stringToPDFString = text => text.startsWith("\\xfe\\xff")
      ? String.fromCharCode(...Array.from({ length: text.length / 2 - 1 },
          (_, i) => text.charCodeAt(2 * i + 2) * 256 + text.charCodeAt(2 * i + 3)))
      : text;
    export class Name { constructor(name) { this.name = name; } }
    export class BaseStream { constructor(dict) { this.dict = dict; } }
    export class Dict {
      constructor(entries = {}) { this.map = new Map(Object.entries(entries)); }
      getRaw(key) { return this.map.get(key); }
      getRawValues() { return this.map.values(); }
      has(key) { return this.map.has(key); }
      delete(key) { this.map.delete(key); }
    }
  `);
  const direct = { fetchIfRef: value => value };
  const action = (type, extra = {}) => new Dict({ S: new Name(type), ...extra });
  const strip = entries => {
    const dict = new Dict(entries);
    stripActive(dict, direct);
    return [...dict.map.keys()];
  };
  for (const type of ["JavaScript", "Launch", "SubmitForm", "GoToR", "GoToE", "ImportData", "Named"]) {
    assert.deepEqual(strip({ A: action(type), PA: action(type) }), [], type);
  }
  const uri = value => action("URI", { URI: value });
  assert.deepEqual(strip({ A: action("GoTo"), PA: uri("https://example.com/") }), ["A", "PA"]);
  for (const ok of ["HTTP://x", "mailto:a@b.c", "tel:+886", "page.html", "/a/b:c", "?q=a:b", "#x"]) {
    assert.deepEqual(strip({ A: uri(ok) }), ["A"], ok);
  }
  const utf16 = "\xfe\xff" + Array.from("javascript:x", c => "\0" + c).join("");
  for (const bad of ["javascript:x", " JavaScript:x", "java\tscript:x", "file:///x", "data:text/html,x", utf16, undefined]) {
    assert.deepEqual(strip({ A: uri(bad) }), [], String(bad));
  }
  assert.deepEqual(strip({ S: new Name("GoTo"), D: 1, Next: action("JavaScript") }), ["S", "D"]);
  assert.deepEqual(strip({ AA: new Dict({ O: action("JavaScript") }), PresSteps: 1, OnInstantiate: 1 }), []);
  assert.deepEqual(strip({ EF: new Dict({ F: new BaseStream() }), RF: 1 }), []);
  // 沒有 /S、只有 /Next 或 /JS 的也是動作。
  for (const bare of [new Dict({ Next: action("JavaScript") }), new Dict({ JS: "x" })]) {
    assert.deepEqual(strip({ A: bare, AA: new Dict({ O: bare }) }), []);
  }
  // 動作、/AA、/EF 寫成串流物件也一樣。
  const stream = dict => new BaseStream(dict);
  for (const type of ["JavaScript", "Launch"]) {
    assert.deepEqual(strip({ A: stream(action(type)) }), [], type);
    assert.deepEqual(strip({ AA: new Dict({ O: stream(action(type)) }) }), [], type);
    assert.deepEqual(strip({ AA: stream(new Dict({ O: action(type) })) }), [], type);
  }
  assert.deepEqual(strip({ EF: stream(new Dict({ F: stream(new Dict()) })) }), []);
  const font = () => new Dict({ Type: new Name("Font"), Subtype: new Name("Type1") });
  assert.deepEqual(strip({ A: font(), AA: font(), EF: font(), F1: font() }), ["A", "AA", "EF", "F1"]);
});
