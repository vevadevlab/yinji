// closure 壓縮會改掉屬性名稱；擴充功能的 qpdf_worker.js 需要這幾個保持原名。
Object.assign(FS, {
  ["writeFile"]: FS.writeFile,
  ["readFile"]: FS.readFile,
  ["unlink"]: FS.unlink,
});
