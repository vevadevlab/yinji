// 印記 Yinji：「插入頁面」併入他人的 PDF 時，拿掉主動內容（JavaScript、Launch、SubmitForm、附檔…），只留 GoTo 連結與一般網址的 URI 連結。
// 只作用在被插入的那份；使用者自己的文件不動。由 patch.py 複製到 src/core/editor/ 給 PDFEditor 用。
import { Dict, Name } from "../primitives.js";
import { BaseStream } from "../base_stream.js";
import { stringToPDFString } from "../string_utils.js";

const SCHEMES = new Set(["http", "https", "mailto", "tel"]);
// 閱讀器也接受寫成串流物件的字典。
const asDict = value => (value instanceof BaseStream ? value.dict : value);

// 允許清單：上面幾種協定與沒有協定的相對網址。閱讀器會忽略網址裡的空白與控制字元，先拿掉再判斷。
function isSafeUri(uri) {
  if (typeof uri !== "string") {
    return false;
  }
  const text = stringToPDFString(uri).replace(/[\u0000-\u0020\u007f-\u009f\ufeff]/g, "");
  const head = text.split(/[/?#]/, 1)[0];
  const colon = head.indexOf(":");
  return colon < 0 || SCHEMES.has(head.slice(0, colon).toLowerCase());
}

const isSafeAction = (action, xref) => {
  const type = xref.fetchIfRef(action.getRaw("S"));
  if (!(type instanceof Name)) {
    return false;
  }
  return type.name === "GoTo" ||
    (type.name === "URI" && isSafeUri(xref.fetchIfRef(action.getRaw("URI"))));
};

/**
 * dict 是要寫進新檔的複本（值仍是來源的參照，用來源的 xref 解）。要在走訪它的內容之前呼叫，拿掉的物件才不會被複製。
 * 資源字典也會經過這裡（資源名稱可以叫 A、AA、EF），所以看值的形狀，不只看鍵名。
 */
function stripActive(dict, xref) {
  const get = (source, key) => asDict(xref.fetchIfRef(source.getRaw(key)));
  // 少了 /S、只有 /Next 或 /JS 的字典也當動作。
  const isAction = value => value instanceof Dict && ["S", "Next", "JS"].some(key => value.has(key));

  // 額外動作：{ 事件: 動作 }。
  const additional = get(dict, "AA");
  if (additional instanceof Dict &&
      Array.from(additional.getRawValues()).some(value => isAction(asDict(xref.fetchIfRef(value))))) {
    dict.delete("AA");
  }
  for (const key of ["A", "PA"]) {
    const action = get(dict, key);
    if (isAction(action) && !isSafeAction(action, xref)) {
      dict.delete(key);
    }
  }
  // 安全的動作後面可以再串任何動作。
  if (dict.has("S") && isSafeAction(dict, xref)) {
    dict.delete("Next");
  }
  // 附檔：filespec 的 /EF 指向檔案串流。
  const files = get(dict, "EF");
  if (files instanceof Dict && ["F", "UF", "Unix", "Mac", "DOS"].some(key => xref.fetchIfRef(files.getRaw(key)) instanceof BaseStream)) {
    dict.delete("EF");
    dict.delete("RF");
  }
  dict.delete("PresSteps"); // 簡報步驟帶動作
  dict.delete("OnInstantiate"); // 3D 的 JavaScript
}

export { isSafeAction, stripActive };
