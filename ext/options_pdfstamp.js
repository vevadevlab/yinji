import { getDirectory, setDirectory } from "./handle_db.js";

// 瀏覽器不給完整路徑，只顯示資料夾名稱。
async function render() {
  const handle = await getDirectory();
  document.getElementById("pdfstamp-folder").textContent = handle?.name ?? chrome.i18n.getMessage("desktop");
}

document.getElementById("pdfstamp-choose").onclick = async () => {
  try {
    await setDirectory(await window.showDirectoryPicker({ id: "pdf-stamp-dir" }));
  } catch (reason) {
    if (reason.name !== "AbortError") {
      window.alert(chrome.i18n.getMessage("folderError", [reason.message]));
    }
  }
  await render();
};

document.getElementById("pdfstamp-reset").onclick = async () => {
  // 換一個 picker id，瀏覽器才不會繼續開在上次存檔的資料夾。
  localStorage.setItem("pdfstamp.pickerId", `pdf-stamp-${Date.now()}`);
  await setDirectory(null);
  await render();
};

render();

// 印記 Yinji：加密另存設定（chrome.storage.local，不進任何檔案）。
{
  const $ = id => document.getElementById(id);
  const modes = [...document.querySelectorAll('input[name="yinji-open"]')];
  const fixed = $("yinji-fixed-password");
  const owner = $("yinji-owner-password");

  // 開啟密碼等於擁有者密碼（兩邊先 NFKC，和加密時一致）時，權限限制會失效：不存，並提示。
  const sameAsOwner = () => fixed.value !== "" && fixed.value.normalize("NFKC") === owner.value.normalize("NFKC");

  const refresh = () => {
    const mode = modes.find(radio => radio.checked)?.value ?? "none";
    fixed.hidden = $("yinji-fixed-label").hidden = mode !== "fixed";
    $("yinji-warn-fixed").hidden = mode !== "fixed";
    $("yinji-warn-prompt").hidden = mode !== "prompt";
    $("yinji-warn-owner").hidden = owner.value !== "";
    $("yinji-warn-owner-plain").hidden = owner.value === "";
    $("yinji-warn-same").hidden = !sameAsOwner();
  };

  chrome.storage.local.get(["yinjiOpenMode", "yinjiOpenPassword", "yinjiOwnerPassword"]).then(values => {
    const mode = values.yinjiOpenMode ?? "none";
    modes.find(radio => radio.value === mode).checked = true;
    fixed.value = values.yinjiOpenPassword ?? "";
    owner.value = values.yinjiOwnerPassword ?? "";
    refresh();
  });

  for (const radio of modes) {
    radio.onchange = () => {
      refresh();
      chrome.storage.local.set({ yinjiOpenMode: radio.value });
    };
  }
  // 衝突時兩邊都先不存，已存的舊值維持原樣；排除衝突後再改一次才會存。
  fixed.onchange = () => {
    refresh();
    if (!sameAsOwner()) {
      chrome.storage.local.set({ yinjiOpenPassword: fixed.value });
    }
  };
  owner.onchange = () => {
    refresh();
    if (!sameAsOwner()) {
      chrome.storage.local.set({ yinjiOwnerPassword: owner.value });
    }
  };
  owner.oninput = fixed.oninput = refresh;
}
