// 輸出檔名規則（沿用 SealPrint 的 FilenameNormalization）：NFC、去控制字元、`/` 與 `:` 換成 `-`，後綴固定 -Yinji。
// 原檔名超長時只截原檔名、後綴保留：常見檔案系統的檔名上限是 255 位元組，超過時瀏覽器或系統
// 可能從尾端截掉，後綴一旦被截掉就又等於原檔名。

const SUFFIX = "-Yinji";
const MAX_NAME_BYTES = 255;
const segmenter = new Intl.Segmenter(undefined, { granularity: "grapheme" });
const encoder = new TextEncoder();

// 截到 maxBytes 個 UTF-8 位元組，不切在字元（grapheme）中間。
function cap(text, maxBytes) {
  let result = "";
  let bytes = 0;
  for (const { segment } of segmenter.segment(text)) {
    bytes += encoder.encode(segment).length;
    if (bytes > maxBytes) {
      break;
    }
    result += segment;
  }
  return result;
}

// 原檔名（可含 .pdf）加後綴，回傳 NFC 的建議檔名。
function outputName(docFilename) {
  let base = (docFilename ?? "")
    .normalize("NFC")
    .replace(/[\p{Cc}]/gu, "")
    .replace(/[/:]/g, "-")
    .replace(/\.pdf$/i, "")
    .trim()
    .replace(/^[.\s]+/, "");
  base = cap(base, MAX_NAME_BYTES - encoder.encode(`${SUFFIX}.pdf`).length).trim();
  return `${base || "Untitled"}${SUFFIX}.pdf`.normalize("NFC");
}

export { cap, outputName };
