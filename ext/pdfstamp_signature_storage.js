// 印記 Yinji：已存簽章放在 chrome.storage.local（取代上游的 localStorage 版，它寫入後延後落盤，瀏覽器當掉會遺失）。
// 檢視器（由 chromecom.js 建立）與選項頁（匯出、匯入）共用本檔。

const KEY = "yinjiSignatures"; // [[uuid, 資料], …]，陣列才保得住先後順序
const MIGRATED = "yinjiSignaturesMigrated";
const OLD_KEY = "pdfjs.signature"; // 舊版的 localStorage；複製後留著，使用者刪掉的章才清
// 變更紀錄放 localStorage（與資料不同後端）：最多 20 筆，不含圖與檔名。
const LOG_KEY = "yinji.signatureLog";
const MAX_COUNT = 5;
// 每枚圖片章 dataURL（或筆跡資料）的字元上限。
const MAX_LENGTH = 800_000;

const ids = list => list.map(([id]) => id).join();
const content = data => data.imageData ?? data.signatureData;
// 跨分頁互斥：讀、改、寫之間不被另一個分頁插入。
const locked = work => navigator.locks.request("yinji.signatures", work);

function readLog() {
  try {
    const entries = JSON.parse(localStorage.getItem(LOG_KEY));
    return Array.isArray(entries) ? entries : [];
  } catch {
    return [];
  }
}

function log(action, count) {
  const entry = {
    time: new Date().toISOString(),
    action,
    count,
    version: chrome.runtime.getManifest().version,
    incognito: chrome.extension.inIncognitoContext,
  };
  try {
    localStorage.setItem(LOG_KEY, JSON.stringify([...readLog(), entry].slice(-20)));
  } catch (reason) {
    console.warn(`SignatureStorage log: ${reason.name}`);
  }
}

// 舊資料；沒有、讀不懂或無痕視窗回空陣列（舊值原樣留著）。
function oldEntries() {
  if (chrome.extension.inIncognitoContext) {
    return [];
  }
  try {
    const data = JSON.parse(localStorage.getItem(OLD_KEY));
    return Object.entries(data ?? {}).filter(([, value]) => value && typeof value === "object");
  } catch (reason) {
    console.warn(`SignatureStorage: 舊簽章資料讀不懂，保留不動（${reason.name}）`);
    return [];
  }
}

// 從舊副本移掉使用者刪掉的章。
function dropOld(deleted) {
  const old = oldEntries();
  const rest = old.filter(([id]) => !deleted(id));
  if (rest.length === old.length) {
    return;
  }
  try {
    if (rest.length) {
      localStorage.setItem(OLD_KEY, JSON.stringify(Object.fromEntries(rest)));
    } else {
      localStorage.removeItem(OLD_KEY);
    }
  } catch (reason) {
    console.warn(`SignatureStorage drop: ${reason.name}`);
  }
}

// 先前版本刪章後留下的舊副本：清單裡沒有的就是刪掉的。只有確定這份 localStorage 是搬移來源
// （有識別碼在清單裡，或本機紀錄搬移過）才成立；嵌在網頁裡的檢視器可能拿到另一份，從沒搬過的不能清。
function dropResidue(list) {
  const have = new Set(list.map(([id]) => id));
  if (oldEntries().some(([id]) => have.has(id)) || readLog().some(entry => entry?.action === "migrate")) {
    dropOld(id => !have.has(id));
  }
}

// 只有真的看過舊資料才記「已遷移」。
async function save(list) {
  await chrome.storage.local.set({ [KEY]: list, ...(oldEntries().length && { [MIGRATED]: true }) });
}

// 只能在 locked() 裡呼叫。
async function read() {
  const stored = await chrome.storage.local.get([KEY, MIGRATED]);
  let list = stored[KEY] ?? [];
  // 清單整個不見（不是使用者刪的）時當作還沒搬移：從舊副本補回，不清。旗標要一起拿掉：
  // 這次寫入的可能是看不到舊副本的視窗（無痕、分割儲存），旗標留著，之後會把舊章當已刪清掉。
  if (stored[MIGRATED] && !stored[KEY]) {
    await chrome.storage.local.remove(MIGRATED);
  }
  const migrated = stored[MIGRATED] && stored[KEY];
  if (migrated) {
    dropResidue(list);
  }
  const old = migrated ? [] : oldEntries();
  if (old.length) {
    const have = new Set(list.map(([id]) => id));
    list = [...list, ...old.filter(([id]) => !have.has(id))];
    try {
      await save(list);
      log("migrate", list.length);
    } catch (reason) {
      console.warn(`SignatureStorage migrate: ${reason.message}`);
    }
  }
  if (!list.length && readLog().at(-1)?.count > 0) {
    log("lost", 0);
    console.warn("SignatureStorage: 上次紀錄還有已存簽章，現在是空的");
  }
  return list;
}

class SignatureStorage {
  #eventBus;

  #known = null; // 本分頁已知的清單；用來分辨 onChanged 是不是自己寫的

  constructor(eventBus, signal) {
    this.#eventBus = eventBus;
    const changed = (changes, area) => {
      if (area !== "local" || !changes[KEY] || this.#known === null) {
        return;
      }
      const next = ids(changes[KEY].newValue ?? []);
      if (next !== this.#known) {
        this.#known = next;
        this.#eventBus?.dispatch("storedsignatureschanged", { source: this });
      }
    };
    chrome.storage.onChanged.addListener(changed);
    signal?.addEventListener("abort", () => chrome.storage.onChanged.removeListener(changed));
  }

  async getAll() {
    const list = await locked(read);
    this.#known = ids(list);
    return new Map(list);
  }

  async isFull() {
    return (await this.size()) >= MAX_COUNT;
  }

  async size() {
    return (await this.getAll()).size;
  }

  async #write(list, action) {
    const before = this.#known;
    this.#known = ids(list);
    try {
      await save(list);
    } catch (reason) {
      this.#known = before;
      throw reason;
    }
    log(action, list.length);
  }

  async create(data) {
    try {
      return await locked(async () => {
        const list = await read();
        if (list.length >= MAX_COUNT) {
          throw new Error("已滿 5 枚"); // 另一個分頁在對話框開著時補滿了
        }
        const uuid = crypto.randomUUID();
        await this.#write([...list, [uuid, data]], "add");
        return uuid;
      });
    } catch (reason) {
      console.warn(`SignatureStorage.create: ${reason.message}`);
      window.alert(chrome.i18n.getMessage("signatureNotSaved"));
      return null;
    }
  }

  async delete(uuid) {
    if (!window.confirm(chrome.i18n.getMessage("signatureDeleteConfirm"))) {
      return false;
    }
    try {
      return await locked(async () => {
        const list = await read();
        const next = list.filter(([id]) => id !== uuid);
        if (next.length === list.length) {
          return false;
        }
        await this.#write(next, "delete");
        dropOld(id => id === uuid); // 寫入成功才清
        return true;
      });
    } catch (reason) {
      console.warn(`SignatureStorage.delete: ${reason.message}`);
      window.alert(chrome.i18n.getMessage("signatureNotDeleted"));
      return false;
    }
  }

  // 匯入：只新增，內容相同的不重複加，超過上限的不加。寫入失敗丟例外，清單不變。
  async import(items) {
    return locked(async () => {
      const list = await read();
      const have = new Set(list.map(([, data]) => content(data)));
      const result = { added: 0, duplicate: 0, overflow: 0 };
      for (const data of items) {
        if (have.has(content(data))) {
          result.duplicate++;
        } else if (list.length >= MAX_COUNT) {
          result.overflow++;
        } else {
          list.push([crypto.randomUUID(), data]);
          have.add(content(data));
          result.added++;
        }
      }
      if (result.added) {
        await this.#write(list, "import");
      }
      return result;
    });
  }
}

export { MAX_LENGTH, SignatureStorage };
