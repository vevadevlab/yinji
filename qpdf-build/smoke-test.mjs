// qpdf.js／qpdf.wasm 的 node 冒煙測試：用與擴充功能相同的呼叫（flatten＋AES-256 加密、--json 讀回）檢查欄位名稱與值。
// 用法：node smoke-test.mjs <含 qpdf.js 與 qpdf.wasm 的資料夾> <輸入.pdf>
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import path from "node:path";
const [dir, pdf] = process.argv.slice(2);
const Module = createRequire(import.meta.url)(path.resolve(dir, "qpdf.js"));
const input = readFileSync(pdf);

async function run(args, output) {
  // 與 ext/qpdf_worker.js 相同：每次呼叫新實例、console 靜音（錯誤訊息會回顯參數）。
  const saved = { log: console.log, error: console.error };
  console.log = console.error = () => {};
  let code, out = null;
  try {
    const qpdf = await Module({ locateFile: () => path.resolve(dir, "qpdf.wasm"), noInitialRun: true });
    qpdf.FS.writeFile("/in.pdf", new Uint8Array(input));
    code = qpdf.callMain(args);
    try { out = qpdf.FS.readFile(output); } catch {}
  } finally { Object.assign(console, saved); }
  return { code, out };
}

const enc = await run(["/in.pdf", "--warning-exit-0", "--flatten-annotations=print", "--encrypt", "--user-password=", "--owner-password=ownerSecret", "--bits=256",
  "--print=full", "--extract=n", "--modify=none", "--annotate=n", "--form=n", "--assemble=n", "--accessibility=y", "--", "/out.pdf"], "/out.pdf");
console.log("encrypt exit", enc.code, "bytes", enc.out?.length);
// 讀回驗證（與 ext/pdfstamp_encrypt.js 的 verify 相同的參數）
const verifyInput = enc.out;
const mod = await Module({ locateFile: () => path.resolve(dir, "qpdf.wasm"), noInitialRun: true });
mod.FS.writeFile("/in.pdf", new Uint8Array(verifyInput));
const code = mod.callMain(["/in.pdf", "--json=latest", "--json-key=encrypt", "--json-key=pages", "--", "/out.json"]);
const json = JSON.parse(new TextDecoder().decode(mod.FS.readFile("/out.json")));
console.log("json exit", code);
console.log(JSON.stringify({ encrypt: json.encrypt, npages: json.pages.length }, null, 1));
// 無密碼開啟（空開啟密碼）與錯誤密碼的結束碼
const m2 = await Module({ locateFile: () => path.resolve(dir, "qpdf.wasm"), noInitialRun: true });
m2.FS.writeFile("/in.pdf", new Uint8Array(verifyInput));
console.log("show-npages exit", m2.callMain(["/in.pdf", "--show-npages"]), "(0=免密碼可開)");
const m3 = await Module({ locateFile: () => path.resolve(dir, "qpdf.wasm"), noInitialRun: true });
m3.FS.writeFile("/in.pdf", new Uint8Array(verifyInput));
console.log("wrong-password exit", m3.callMain(["/in.pdf", "--password=wrong", "--show-npages"]));
