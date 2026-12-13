// 一次性 dedicated Worker：只做一次 qpdf 呼叫，呼叫完由主頁 terminate。
// qpdf 的錯誤訊息會回顯命令列參數（含密碼）。qpdf.js 在 Module() 啟動時就把 console.log／console.error
// bind 起來當輸出（Module 的 print／printErr 選項無效，2026-12-10 實測），所以必須在呼叫 Module()
// 之前先把 console 換成空函式，並維持到 callMain 結束。
importScripts("qpdf.js"); // 定義全域 Module（Emscripten）

self.onmessage = async ({ data: { input, args, output } }) => {
  const mute = () => {};
  const consoleKeys = ["log", "info", "warn", "error", "debug"];
  const saved = {};
  for (const key of consoleKeys) {
    saved[key] = console[key];
    console[key] = mute;
  }
  let code = -1;
  let out = null;
  try {
    const qpdf = await Module({
      locateFile: () => "qpdf.wasm",
      noInitialRun: true,
    });
    qpdf.FS.writeFile("/in.pdf", new Uint8Array(input));
    code = qpdf.callMain(args);
    try {
      out = qpdf.FS.readFile(output);
    } catch {
      // 沒有輸出檔（例如只問是否需要密碼）
    }
  } catch {
    code = -1;
  }
  for (const key of consoleKeys) {
    console[key] = saved[key];
  }
  args.fill(""); // 只清掉參數陣列的副本；密碼字串本身無法清零
  self.postMessage({ code, out }, out ? [out.buffer] : []);
};
