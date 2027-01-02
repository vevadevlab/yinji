// 印記 Yinji：縮小檔案。用 qpdf 把影像重壓成 JPEG（品質 75），另存新檔，文字層不動。
// 處理的是目前看到的文件（含插入的頁、未存的章與頁面操作），前後大小也以它為準（沒改過就是原檔內容）；
// 沒有變小就不寫檔。
// 限制：ICC 等 qpdf 不處理的色彩空間，影像維持原樣。

import { busyDialog, removeFile, runQpdf } from "./pdfstamp_encrypt.js";
import { currentBytes, isSameName, pagesKey, pickFile, restoreFile } from "./pdfstamp_save.js";
import { scanBase } from "./scan_core.js";
import { ask } from "./yinji_redact.js";
import { matchesView } from "./yinji_same.js";

const t = (key, args) => chrome.i18n.getMessage(key, args);
const size = bytes => (bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);

// 色鍵透明（/Mask 是陣列）的影像被重壓成 JPEG 後，顏色偏移就落在透明範圍外、畫面變樣。
// qpdf 沒有排除單一影像的選項：輸出多出這種影像就整份不寫。
async function colorKeyJpegs(data) {
  const { code, out } = await runQpdf(data,
    ["/in.pdf", "--json=latest", "--json-key=qpdf", "--json-stream-data=none", "--", "/out.json"], "/out.json");
  if (code !== 0 || !out) {
    throw new Error(`qpdf json exit ${code}`);
  }
  const objects = JSON.parse(new TextDecoder().decode(out)).qpdf[1];
  const resolve = value => (/^\d+ \d+ R$/.test(value) ? objects[`obj:${value}`]?.value : value);
  return Object.values(objects).filter(({ stream }) => {
    const dict = stream?.dict;
    return dict && resolve(dict["/Subtype"]) === "/Image" && Array.isArray(resolve(dict["/Mask"])) &&
      [resolve(dict["/Filter"])].flat().includes("/DCTDecode");
  }).length;
}

async function shrink(app) {
  const { pdfDocument } = app;
  const filename = app._docFilename;
  const order = pagesKey(pdfDocument);
  let handle = null;
  let writable = null;
  let busy = null;
  app._saveInProgress = true;
  try {
    const { info } = await pdfDocument.getMetadata();
    if (info.EncryptFilterName) {
      window.alert(t("shrinkEncrypted"));
      return;
    }
    if (info.IsSignaturesPresent && !window.confirm(t("shrinkSigned"))) {
      return;
    }
    busy = busyDialog();
    app.pdfViewer._layerProperties.annotationEditorUIManager?.endCurrentEditing();
    const edited = !!(order || pdfDocument.annotationStorage.size);
    const input = await currentBytes(pdfDocument);
    const { code, out } = await runQpdf(input, ["/in.pdf", "--optimize-images", "--jpeg-quality=75", "--", "/out.pdf"]);
    if (code !== 0 || !out) {
      throw new Error(`qpdf exit ${code}`);
    }
    if (out.length >= input.length || (await colorKeyJpegs(out)) > (await colorKeyJpegs(input))) {
      busy.remove();
      window.alert(t("shrinkNoGain"));
      return;
    }
    if (!(await matchesView(pdfDocument, edited, input, out, { lossy: true }))) {
      busy.remove();
      window.alert(t("shrinkMismatch"));
      return;
    }
    busy.remove();
    // 壓縮可能超過使用者手勢的時效：按「另存」是新的手勢，之後才開得了存檔視窗。
    if (!(await ask(t("shrinkResult", [size(input.length), size(out.length)]), t("shrinkSave")))) {
      return;
    }
    handle = await pickFile(`${scanBase(filename, t("shrinkSuffix"))}.pdf`);
    if (isSameName(handle.name, filename)) {
      // 選到原檔：瀏覽器已清空它，寫回去，不覆寫原檔。
      const restored = await restoreFile(handle, pdfDocument);
      window.alert(restored ? t("redactSameName") : t("saveFailed", [t("shrinkFailed"), handle.name]));
      return;
    }
    if (app.pdfDocument !== pdfDocument || pagesKey(pdfDocument) !== order) {
      throw new Error("document changed");
    }
    writable = await handle.createWritable();
    await writable.write(out);
    await writable.close();
  } catch (reason) {
    if (!handle && reason.name === "AbortError") {
      return;
    }
    console.error(`yjShrink: ${reason.name}: ${reason.message}`);
    await writable?.abort().catch(() => {});
    const removed = !handle || (await removeFile(handle));
    window.alert(removed ? t("shrinkFailed") : `${t("shrinkFailed")}\n${t("redactLeftover", [handle.name])}`);
  } finally {
    busy?.remove();
    app._saveInProgress = false;
  }
}

function pdfStampBindShrink(app) {
  const button = document.getElementById("pdfstampSecondaryShrink");
  // 嵌在網頁裡的檢視器不能開存檔視窗。
  if (window.top !== window) {
    button.style.display = "none";
    return;
  }
  button.title = t("shrinkButton");
  button.querySelector("span").textContent = t("shrinkButton");
  button.addEventListener("click", () => {
    app.secondaryToolbar?.close();
    if (app.pdfDocument && !app._saveInProgress) {
      shrink(app);
    }
  });
}

export { pdfStampBindShrink };
