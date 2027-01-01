// 印記 Yinji：簽章挑選的 sheet（標題列、遮罩、管理刪除、Esc 與焦點）與窄視窗收進「更多」選單的控制項。
// 只在上游既有的下拉面板與選單上加東西，放章、刪除、新增仍走上游的按鈕。

const t = key => chrome.i18n.getMessage(key);

function element(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function bindSignatureSheet() {
  const toggle = document.getElementById("editorSignatureButton");
  const sheet = document.getElementById("editorSignatureParamsToolbar");
  if (!toggle || !sheet) {
    return;
  }
  const button = (id, key) => element("button", { id, type: "button", textContent: t(key) });
  const cancel = button("pdfstampSheetCancel", "photoCancel");
  const manage = button("pdfstampSheetManage", "sheetManage");
  const title = element("h2", { id: "pdfstampSheetTitle", textContent: t("sheetTitle") });
  sheet.prepend(element("header", { id: "pdfstampSheetHead" }, cancel, title, manage));
  sheet.append(element("p", { id: "pdfstampSheetHint", textContent: t("sheetHint") }));
  sheet.setAttribute("role", "dialog");
  sheet.setAttribute("aria-labelledby", title.id);
  sheet.tabIndex = -1;
  const scrim = element("div", { id: "pdfstampScrim", hidden: true });
  document.getElementById("mainContainer").append(scrim);

  const isOpen = () => !sheet.classList.contains("hidden");
  const close = () => {
    sheet.classList.add("hidden");
    toggle.setAttribute("aria-expanded", "false");
  };
  const setManaging = on => {
    sheet.classList.toggle("yj-managing", on);
    manage.textContent = t(on ? "sheetDone" : "sheetManage");
    manage.setAttribute("aria-pressed", String(on));
  };
  setManaging(false);
  const dismiss = () => {
    close();
    toggle.focus();
  };
  cancel.onclick = dismiss;
  manage.onclick = () => setManaging(!sheet.classList.contains("yj-managing"));

  // 點卡片放章、或開「新增簽章」對話框：收起 sheet，章才看得到、拖得到。管理中點卡片不放章。
  sheet.addEventListener(
    "click",
    event => {
      if (event.target.closest(".toolbarAddSignatureButton")) {
        if (sheet.classList.contains("yj-managing")) {
          event.stopPropagation();
          return;
        }
        queueMicrotask(close);
      }
    },
    { capture: true }
  );
  const addDialog = document.getElementById("addSignatureDialog");
  new MutationObserver(() => addDialog.open && close()).observe(addDialog, { attributeFilter: ["open"] });

  // 開關由上游（工具鈕、點別處收合、切換模式）決定：跟著它顯示遮罩、移焦點。
  let shown = false;
  new MutationObserver(() => {
    if (isOpen() === shown) {
      return;
    }
    shown = !shown;
    scrim.hidden = !shown;
    if (shown) {
      sheet.focus({ preventScroll: true });
    } else {
      setManaging(false);
    }
  }).observe(sheet, { attributeFilter: ["class"] });

  window.addEventListener(
    "keydown",
    event => {
      if (event.key === "Escape" && isOpen() && !document.querySelector("dialog[open]")) {
        event.preventDefault();
        event.stopImmediatePropagation();
        dismiss();
      }
    },
    { capture: true }
  );
}

// 窄視窗時工具列收掉的上一頁、下一頁、縮放比例，放在「更多」選單（顯示與否由 CSS 依寬度決定）。
function bindNarrowMenu(app) {
  const zoom = document.getElementById("pdfstampScaleSelect");
  const source = document.getElementById("scaleSelect");
  for (const option of source.options) {
    if (option.value !== "custom") {
      zoom.append(option.cloneNode(true));
    }
  }
  document.querySelector("#pdfstampNarrowZoom > span").textContent = t("moreZoom");
  document.getElementById("pdfstampPrevious").onclick = () => app.pdfViewer.previousPage();
  document.getElementById("pdfstampNext").onclick = () => app.pdfViewer.nextPage();
  zoom.onchange = () => {
    if (app.pdfDocument) {
      app.pdfViewer.currentScaleValue = zoom.value;
    }
  };
  // 選單每次打開時對齊目前的比例（自訂比例時不選任何一項）。
  document.getElementById("secondaryToolbarToggleButton").addEventListener("click", () => {
    zoom.value = app.pdfViewer.currentScaleValue ?? "auto";
  });
}

function pdfStampBindUI(app) {
  bindSignatureSheet();
  bindNarrowMenu(app);
}

export { pdfStampBindUI };
