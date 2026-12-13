// 印記 Yinji：「文件內容」視窗加安全性資訊，讓使用者確認加密有沒有成功。
// 顯示的是目前開啟的這份文件；數位簽章只看有無，不驗證效力。

const t = key => chrome.i18n.getMessage(key);

const ROWS = [
  ["yinjiSecEncryption", "secEncryption"],
  ["yinjiSecPassword", "secPassword"],
  ["yinjiSecPermissions", "secPermissions"],
  ["yinjiSecSignature", "secSignature"],
];

// permissions：getPermissions() 的結果（允許的旗標值 Set）；未加密是 null。
function permissionText(permissions) {
  if (!permissions) {
    return t("secAllAllowed");
  }
  // PDF 32000-1 表 22 的位元值。
  const has = flag => permissions.has(flag);
  const allowed = ok => t(ok ? "secAllowed" : "secDenied");
  return [
    ["secPrint", has(0x04) && !has(0x800) ? t("secLowRes") : allowed(has(0x04))],
    ["secCopy", allowed(has(0x10))],
    ["secModify", allowed(has(0x08))],
    ["secAnnotate", allowed(has(0x20))],
    ["secForm", allowed(has(0x100) || has(0x20))], // 可加註即可填表
  ]
    .map(([key, value]) => `${t(key)}${value}`)
    .join("\n");
}

function pdfStampBindSecurity(app) {
  const properties = app.pdfDocumentProperties;
  const buttons = properties.dialog.querySelector(".buttonRow");
  const separator = document.createElement("div");
  separator.className = "separator";
  buttons.before(separator);
  const fields = ROWS.map(([id, key]) => {
    const row = document.createElement("div");
    row.className = "row";
    const label = document.createElement("span");
    label.textContent = t(key);
    const value = document.createElement("p");
    value.id = id;
    value.style.whiteSpace = "pre-line";
    row.append(label, value);
    buttons.before(row);
    return value;
  });

  // 開檔時問過密碼的 loadingTask：不給密碼打不開。
  const asked = new WeakSet();
  const prompt = app.passwordPrompt;
  const setUpdateCallback = prompt.setUpdateCallback.bind(prompt);
  prompt.setUpdateCallback = (callback, reason) => {
    asked.add(app.pdfLoadingTask);
    setUpdateCallback(callback, reason);
  };

  const open = properties.open.bind(properties);
  properties.open = async () => {
    for (const field of fields) {
      field.textContent = "-";
    }
    await open();
    const { pdfDocument } = app;
    const [{ info }, permissions, signatures] = await Promise.all([
      pdfDocument.getMetadata(),
      pdfDocument.getPermissions(),
      pdfDocument.getSignatures(),
    ]);
    if (pdfDocument !== app.pdfDocument) {
      return; // 期間換了文件
    }
    [
      t(info.EncryptFilterName ? "secEncrypted" : "secNotEncrypted"),
      t(asked.has(pdfDocument.loadingTask) ? "secNeeded" : "secNotNeeded"),
      permissionText(permissions),
      t(signatures ? "secSigned" : "secUnsigned"),
    ].forEach((text, i) => {
      fields[i].textContent = text;
    });
  };
}

export { pdfStampBindSecurity };
