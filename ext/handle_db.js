// 預設存檔資料夾：handle 存 IndexedDB，設定頁與檢視器共用。
// 另外以「folder:原檔資料夾網址」記住確認存回過的原檔 handle。

function run(mode, action) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("pdfstamp", 2);
    open.onupgradeneeded = ({ oldVersion }) => {
      if (!oldVersion) {
        open.result.createObjectStore("handles");
      } else {
        // 版本 1 另存過資料夾的完整路徑與裡面的檔名（功能已移除）。
        open.transaction.objectStore("handles").delete("saveLocation");
      }
    };
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction("handles", mode);
      const request = action(tx.objectStore("handles"));
      tx.oncomplete = () => {
        db.close();
        resolve(request.result);
      };
      tx.onabort = () => {
        db.close();
        reject(tx.error);
      };
    };
  });
}

async function getDirectory() {
  return (await run("readonly", s => s.get("saveDirectory"))) ?? null;
}

// handle 為 null 代表清除設定。
async function setDirectory(handle) {
  await run("readwrite", s => (handle ? s.put(handle, "saveDirectory") : s.delete("saveDirectory")));
  const channel = new BroadcastChannel("pdfstamp");
  channel.postMessage("changed");
  channel.close();
}

async function getFolderFile(folder) {
  return (await run("readonly", s => s.get(`folder:${folder}`))) ?? null;
}

// handle 為 null 代表忘掉。
async function setFolderFile(folder, handle) {
  await run("readwrite", s => (handle ? s.put(handle, `folder:${folder}`) : s.delete(`folder:${folder}`)));
}

export { getDirectory, getFolderFile, setDirectory, setFolderFile };
