// 印記 Yinji：改頁後寫出（刪頁、匯出部分頁面）時，沒留下的頁的內容與資源不進新檔。
// 只在來源文件有頁面沒被帶走時作用。讀過每個留下頁面的內容串流，資源表只留用得到的名稱；
// 被刪的頁、頁面樹節點、被刪頁的註記與沒用到的資源物件一律不複製（參照變成 null）。
// 內容串流解析不了時直接丟出例外（寫出失敗），不輸出清不乾淨的檔案。

import { BaseStream } from "../base_stream.js";
import { Dict, isName, Name, Ref } from "../primitives.js";
import { EvaluatorPreprocessor } from "../evaluator.js";
import { OPS } from "../../shared/util.js";

const CATEGORIES = new Set(["XObject", "Font", "ExtGState", "ColorSpace", "Pattern", "Shading", "Properties"]);
const DEFAULT_SPACES = new Set(["DefaultGray", "DefaultRGB", "DefaultCMYK"]);
// 沒被用到就禁止複製的類別（ColorSpace、Properties 的物件可能另外被影像、OCG 參照，不在此列）。
const FORBIDDABLE = new Set(["XObject", "Font", "ExtGState", "Pattern", "Shading"]);

// 刪頁時頁面字典只帶這些鍵（Rotate、各種框、Resources、Annots 由寫出端另外設定）：
// 其他鍵（自訂鍵、文章串、PieceInfo、StructParents…）可能直接指到被刪頁的內容。
// AF（附帶檔案）與 VP（檢視區量測）可能指到任何物件，也不帶。
const PAGE_KEYS = new Set(["Type", "Contents", "Group", "Thumb", "Trans", "Dur", "Tabs", "AA", "Metadata",
  "OutputIntents", "LastModified", "BoxColorInfo"]);

const newUsage = () => ({ names: new Map(), replaced: new Map(), visited: new Set() });

class Analysis {
  constructor(xref) {
    this.xref = xref;
    this.resources = new Map(); // 串流／Type3 字型的參照 → 修剪後的資源表
    this.listed = new Set(); // 資源表列出的物件
    this.kept = new Set(); // 用得到的物件
  }

  keep(raw) {
    if (raw instanceof Ref) {
      this.kept.add(raw.toString());
    }
  }

  fetch(raw) {
    return this.xref.fetchIfRefAsync(raw);
  }

  async content(stream, resources, usage) {
    stream.reset();
    const preprocessor = new EvaluatorPreprocessor(stream, this.xref);
    const operation = {};
    for (;;) {
      operation.args = [];
      if (!preprocessor.read(operation)) {
        return;
      }
      const { fn, args } = operation;
      let category = null;
      let name = args[0];
      switch (fn) {
        case OPS.setFont:
          category = "Font";
          break;
        case OPS.paintXObject:
          category = "XObject";
          break;
        case OPS.setGState:
          category = "ExtGState";
          break;
        case OPS.setStrokeColorSpace:
        case OPS.setFillColorSpace:
          category = "ColorSpace";
          break;
        case OPS.setStrokeColorN:
        case OPS.setFillColorN:
          category = "Pattern";
          name = args.at(-1);
          break;
        case OPS.shadingFill:
          category = "Shading";
          break;
        case OPS.beginMarkedContentProps:
        case OPS.markPointProps:
          category = "Properties";
          name = args[1];
          break;
        case OPS.endInlineImage: {
          const dict = args[0]?.dict;
          await this.colors(dict?.getRaw("CS") ?? dict?.getRaw("ColorSpace"), resources, usage);
          break;
        }
      }
      if (category && name instanceof Name) {
        await this.use(category, name.name, resources, usage);
      }
    }
  }

  async use(category, name, resources, usage) {
    const names = usage.names.getOrInsertComputed(category, () => new Set());
    if (names.has(name)) {
      return;
    }
    names.add(name);
    const dict = await this.fetch(resources.getRaw(category));
    const raw = dict instanceof Dict ? dict.getRaw(name) : undefined;
    if (raw === undefined) {
      return;
    }
    const value = await this.fetch(raw);
    switch (category) {
      case "XObject":
        if (value instanceof BaseStream) {
          if (isName(value.dict.get("Subtype"), "Image")) {
            this.keep(raw);
            this.keep(value.dict.getRaw("SMask"));
            this.keep(value.dict.getRaw("Mask"));
            await this.colors(value.dict.getRaw("ColorSpace"), resources, usage);
          } else {
            await this.stream(raw, value, resources, usage);
          }
        }
        break;
      case "Pattern":
        if (value instanceof BaseStream) {
          await this.stream(raw, value, resources, usage);
        } else if (value instanceof Dict) {
          const shading = await this.fetch(value.getRaw("Shading"));
          this.keep(value.getRaw("Shading"));
          await this.colors((shading?.dict ?? shading)?.getRaw("ColorSpace"), resources, usage);
          await this.gstate(await this.fetch(value.getRaw("ExtGState")), resources, usage);
        }
        break;
      case "ExtGState":
        await this.gstate(value, resources, usage);
        break;
      case "Font": {
        const replaced = await this.font(raw, value, resources, usage);
        if (replaced) {
          usage.replaced.set(`Font/${name}`, replaced);
        }
        break;
      }
      case "Shading":
        await this.colors((value?.dict ?? value)?.getRaw("ColorSpace"), resources, usage);
        break;
      case "ColorSpace":
        await this.colors(value, resources, usage);
        break;
    }
  }

  // 色彩空間可能用名稱指到資源表裡的另一個色彩空間。
  async colors(raw, resources, usage, depth = 0) {
    const value = await this.fetch(raw);
    if (value instanceof Name) {
      await this.use("ColorSpace", value.name, resources, usage);
    } else if (Array.isArray(value) && depth < 4) {
      for (const item of value) {
        await this.colors(item, resources, usage, depth + 1);
      }
    }
  }

  // 表單、圖樣、軟遮罩與外觀串流：有自己的資源表就另外修剪，沒有的沿用外層的。
  async stream(raw, stream, resources, usage) {
    this.keep(raw);
    const key = raw instanceof Ref ? raw.toString() : null;
    const own = await this.fetch(stream.dict.getRaw("Resources"));
    const group = await this.fetch(stream.dict.getRaw("Group"));
    if (own instanceof Dict && key) {
      if (this.resources.has(key)) {
        return;
      }
      this.resources.set(key, null); // 先占位，避免循環參照
      const inner = newUsage();
      await this.colors(group?.getRaw("CS"), own, inner);
      await this.content(stream, own, inner);
      this.resources.set(key, await this.prune(own, inner));
    } else if (!usage.visited.has(key ?? stream)) {
      usage.visited.add(key ?? stream);
      await this.colors(group?.getRaw("CS"), resources, usage);
      await this.content(stream, resources, usage);
    }
  }

  async gstate(gstate, resources, usage) {
    if (!(gstate instanceof Dict)) {
      return;
    }
    const mask = await this.fetch(gstate.getRaw("SMask"));
    if (mask instanceof Dict) {
      const raw = mask.getRaw("G");
      const group = await this.fetch(raw);
      if (group instanceof BaseStream) {
        await this.stream(raw, group, resources, usage);
      }
    }
    const font = await this.fetch(gstate.getRaw("Font"));
    if (Array.isArray(font)) {
      await this.font(font[0], await this.fetch(font[0]), resources, usage);
    }
  }

  // Type3 字型的字形是內容串流。回傳值：直接寫在資源表裡的字型要換掉時的複本。
  async font(raw, font, resources, usage) {
    this.keep(raw);
    if (!(font instanceof Dict) || !isName(font.get("Subtype"), "Type3")) {
      return null;
    }
    const key = raw instanceof Ref ? raw.toString() : null;
    if (key && this.resources.has(key)) {
      return null;
    }
    const own = await this.fetch(font.getRaw("Resources"));
    const inner = own instanceof Dict ? newUsage() : usage;
    if (key && own instanceof Dict) {
      this.resources.set(key, null);
    } else if (!(own instanceof Dict)) {
      if (usage.visited.has(key ?? font)) {
        return null;
      }
      usage.visited.add(key ?? font);
    }
    const procs = await this.fetch(font.getRaw("CharProcs"));
    for (const [, proc] of procs instanceof Dict ? procs.getRawEntries() : []) {
      const stream = await this.fetch(proc);
      if (stream instanceof BaseStream) {
        this.keep(proc);
        await this.content(stream, own instanceof Dict ? own : resources, inner);
      }
    }
    if (!(own instanceof Dict)) {
      return null;
    }
    const pruned = await this.prune(own, inner);
    if (key) {
      this.resources.set(key, pruned);
      return null;
    }
    const copy = font.clone();
    copy.set("Resources", pruned);
    return copy;
  }

  async prune(resources, usage) {
    const result = new Dict(this.xref);
    for (const [category, raw] of resources.getRawEntries()) {
      if (category === "ProcSet") {
        result.set(category, raw);
        continue;
      }
      const dict = CATEGORIES.has(category) ? await this.fetch(raw) : null;
      if (!(dict instanceof Dict)) {
        continue;
      }
      const entries = new Dict(this.xref);
      for (const [name, value] of dict.getRawEntries()) {
        const used = usage.names.get(category)?.has(name) || (category === "ColorSpace" && DEFAULT_SPACES.has(name));
        if (value instanceof Ref && FORBIDDABLE.has(category)) {
          this.listed.add(value.toString());
        }
        if (used) {
          this.keep(value);
          entries.set(name, usage.replaced.get(`${category}/${name}`) ?? value);
        }
      }
      if (entries.size) {
        result.set(category, entries);
      }
    }
    return result;
  }

  // 註記的外觀（AP）與按鈕圖示（MK）。
  async appearances(raw, resources, usage, depth = 0) {
    const value = await this.fetch(raw);
    if (value instanceof BaseStream) {
      if (!isName(value.dict.get("Subtype"), "Image")) {
        await this.stream(raw, value, resources, usage);
      }
    } else if (value instanceof Dict && depth < 2) {
      for (const [, item] of value.getRawEntries()) {
        await this.appearances(item, resources, usage, depth + 1);
      }
    }
  }
}

// 有頁面沒被帶走時，在 documentData 上放 yjForbidden（不複製的參照）、yjResources 與 yjPageResources。
async function pruneDocument(documentData, pages) {
  const { document, pagesMap } = documentData;
  if ([...pagesMap.keys()].length >= document.numPages) {
    return;
  }
  const { xref } = document;
  const analysis = new Analysis(xref);
  const forbidden = new Set();
  for (let i = 0; i < document.numPages; i++) {
    const page = await document.getPage(i);
    if (page.ref && !pagesMap.has(page.ref)) {
      forbidden.add(page.ref.toString());
      for (const annotation of page.annotations) {
        if (annotation instanceof Ref) {
          forbidden.add(annotation.toString());
        }
      }
    }
    // 頁面樹節點：參照到它會把整棵樹（含被刪的頁）帶出去。
    let node = page.pageDict.getRaw("Parent");
    while (node instanceof Ref && !forbidden.has(node.toString())) {
      forbidden.add(node.toString());
      node = (await xref.fetchAsync(node)).getRaw("Parent");
    }
  }

  const pageResources = new Map();
  for (const { page, annotations } of pages) {
    for (const annotation of annotations ?? []) {
      if (annotation instanceof Ref) {
        forbidden.delete(annotation.toString());
      }
    }
    if (pageResources.has(page)) {
      continue;
    }
    const { resources } = page;
    const usage = newUsage();
    const group = await analysis.fetch(page.pageDict.getRaw("Group"));
    await analysis.colors(group?.getRaw("CS"), resources, usage);
    await analysis.content(await page.getContentStream(), resources, usage);
    for (const raw of annotations ?? []) {
      const annotation = await analysis.fetch(raw);
      for (const key of ["AP", "MK"]) {
        await analysis.appearances(annotation?.getRaw(key), resources, usage);
      }
    }
    pageResources.set(page, await analysis.prune(resources, usage));
  }

  // 表單欄位的預設資源（DR）屬於整份文件，只需要字型與編碼；其他類別（DR 可能就是頁面共用的資源表）不帶。
  // 換的是複本，來源文件（檢視器正在用的）不動。
  const defaults = await analysis.fetch(documentData.acroForm?.getRaw("DR"));
  if (defaults instanceof Dict) {
    const fonts = new Dict(xref);
    for (const category of ["Font", "Encoding"]) {
      const raw = defaults.getRaw(category);
      const dict = await analysis.fetch(raw);
      if (dict instanceof Dict) {
        for (const [, value] of dict.getRawEntries()) {
          analysis.keep(value);
        }
        fonts.set(category, raw);
      }
    }
    documentData.acroForm = documentData.acroForm.clone();
    documentData.acroForm.set("DR", fonts);
  }

  // 被刪頁的內容串流：上面留下的其他鍵指到它也不複製。留下的頁共用同一串流，或當表單等資源用到它時照帶。
  // 要在上面分析完留下的頁之後做（analysis.kept 才完整）。
  const contents = async page => {
    const raw = page.pageDict.getRaw("Contents");
    const value = await xref.fetchIfRefAsync(raw);
    return [raw, ...(Array.isArray(value) ? value : [])].filter(ref => ref instanceof Ref).map(ref => ref.toString());
  };
  const keptContents = new Set();
  for (const { page } of pages) {
    for (const ref of await contents(page)) {
      keptContents.add(ref);
    }
  }
  for (let i = 0; i < document.numPages; i++) {
    const page = await document.getPage(i);
    if (page.ref && !pagesMap.has(page.ref)) {
      for (const ref of await contents(page)) {
        if (!keptContents.has(ref) && !analysis.kept.has(ref)) {
          forbidden.add(ref);
        }
      }
    }
  }

  for (const ref of analysis.listed) {
    if (!analysis.kept.has(ref)) {
      forbidden.add(ref);
    }
  }
  documentData.yjForbidden = forbidden;
  documentData.yjResources = analysis.resources;
  documentData.yjPageResources = pageResources;
  // 結構樹（無障礙標籤）的替代文字、實際文字會跨頁參照，無法確實清乾淨：整棵不帶。
  documentData.structTreeRoot = null;
  documentData.parentTree = null;
}

// 串流或字型換上修剪後的資源表（來源物件不動，畫面照常顯示）。
function withResources(obj, resources) {
  if (!resources) {
    return obj;
  }
  let copy;
  if (obj instanceof BaseStream) {
    copy = obj.getOriginalStream().clone();
    copy.dict.set("Resources", resources);
  } else {
    copy = obj.clone();
    copy.set("Resources", resources);
  }
  return copy;
}

export { PAGE_KEYS, pruneDocument, withResources };
