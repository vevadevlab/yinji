// 選項頁多語系。上游文字用字典對照，查不到就保留英文原文。
// 必須在 options.js 之前執行（先翻譯範本）。
{
  const translate = (element, key) => {
    const message = chrome.i18n.getMessage(key);
    if (message) {
      element.textContent = message;
    }
  };
  document.documentElement.lang = chrome.i18n.getUILanguage();
  document.title = chrome.i18n.getMessage("optionsTitle") || document.title;
  document.getElementById("yinji-version").textContent = "v" + chrome.runtime.getManifest().version;
  for (const element of document.querySelectorAll("[data-i18n]")) {
    translate(element, element.dataset.i18n);
  }
  translate(document.getElementById("reset-button"), "resetButton");
  for (const template of document.querySelectorAll("template")) {
    const name = template.id.replace("-template", "");
    for (const option of template.content.querySelectorAll("option[value]")) {
      const value = option.value.replace(/[^a-zA-Z0-9]/g, "_");
      translate(option, `opt_${name}_${value}`);
    }
  }
}
