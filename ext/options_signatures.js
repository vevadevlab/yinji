// 印記 Yinji：簽章檔匯出／匯入（換瀏覽器或電腦時用）。匯入檔是外部輸入：整份檢查通過才匯入。
import { SignatureStorage } from "./signature_storage.js";

const FORMAT = "yinji-signatures";
const VERSION = 1;
// 匯入的上限比新增時（每枚 800,000 字元）寬：舊版圖片章只限最長邊 1024，PNG 可到約 5.6M 字元。
// 放不下儲存配額（10MB）的，由寫入失敗訊息告知。
const MAX_ITEM = 6_000_000;
const MAX_FILE = 32_000_000; // 放得下 5 枚大章
const MAX_DESCRIPTION = 1000; // 超過就截短，不因此拒收
const MAX_SIDE = 1024; // 圖片章存進來時最長邊就是這個值
const PNG_PREFIX = "data:image/png;base64,";

const storage = new SignatureStorage();
const status = document.getElementById("yinji-sig-status");
const picker = document.getElementById("yinji-sig-import-file");
const say = (key, values) => {
  status.textContent = chrome.i18n.getMessage(key, values);
};

const bytesOf = base64 => Uint8Array.from(atob(base64), c => c.charCodeAt(0));

function ensure(condition) {
  if (!condition) {
    throw new Error("invalid signature file");
  }
}

async function checkImage(url) {
  ensure(typeof url === "string" && url.length <= MAX_ITEM && url.startsWith(PNG_PREFIX));
  const bytes = bytesOf(url.slice(PNG_PREFIX.length));
  // 解碼前先看 IHDR 的寬高，避免小檔案展開成超大圖。
  ensure(bytes.length > 24);
  const header = new DataView(bytes.buffer);
  ensure(header.getUint32(16) <= MAX_SIDE && header.getUint32(20) <= MAX_SIDE);
  (await createImageBitmap(new Blob([bytes], { type: "image/png" }))).close();
}

// 打字與手繪的筆跡資料（PDF.js 的壓縮格式）：解得開、長度與各筆畫點數對得上。壞的資料存進去會看不到也刪不掉。
async function checkStrokes(data) {
  ensure(typeof data === "string" && data.length <= MAX_ITEM);
  const reader = new Blob([bytesOf(data)]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    size += value.length;
    ensure(size <= 8_000_000);
    chunks.push(value);
  }
  ensure(size >= 32);
  const words = new Uint32Array(await new Blob(chunks).arrayBuffer(), 0, size >> 2);
  // 表頭 8 個字組：總長、版本、寬、高、類型、粗細、筆畫數、座標位元組數；其後每筆畫 3 個字組。
  const total = words[0];
  const version = words[1];
  const count = words[6];
  const width = words[7];
  const headerSize = (8 + 3 * count) * 4;
  ensure(total === size && version === 0 && [1, 2, 4].includes(width) && count > 0 && headerSize <= size);
  let points = 0;
  for (let i = 0; i < count; i++) {
    points += words[8 + 3 * i];
  }
  ensure(headerSize + points * width === size);
}

// 回傳只含已知欄位的清單；任何一枚不合格就丟例外（整份不匯入）。
async function parse(file) {
  ensure(file.size <= MAX_FILE);
  const data = JSON.parse(await file.text());
  ensure(data?.format === FORMAT && data.version === VERSION && Array.isArray(data.signatures));
  const items = [];
  for (const entry of data.signatures) {
    const { description: text, imageData, signatureData } = entry ?? {};
    ensure(typeof text === "string" && (imageData === undefined) !== (signatureData === undefined));
    const description = text.slice(0, MAX_DESCRIPTION);
    if (imageData !== undefined) {
      await checkImage(imageData);
      items.push({ description, imageData });
    } else {
      await checkStrokes(signatureData);
      items.push({ description, signatureData });
    }
  }
  return items;
}

document.getElementById("yinji-sig-export").onclick = async () => {
  const signatures = [...(await storage.getAll()).values()];
  if (!signatures.length) {
    say("sigExportEmpty");
    return;
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob([JSON.stringify({ format: FORMAT, version: VERSION, signatures })], { type: "application/json" })
  );
  link.download = "yinji-signatures.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
  status.textContent = "";
};

document.getElementById("yinji-sig-import").onclick = () => picker.click();

picker.onchange = async () => {
  const [file] = picker.files;
  picker.value = ""; // 同一個檔案可以再選一次
  if (!file) {
    return;
  }
  status.textContent = "";
  let items;
  try {
    items = await parse(file);
  } catch {
    say("sigImportBad");
    return;
  }
  try {
    const { added, duplicate, overflow } = await storage.import(items);
    say("sigImported", [String(added), String(duplicate), String(overflow)]);
  } catch (reason) {
    console.warn(`import: ${reason.message}`);
    say("sigImportFailed");
  }
};
