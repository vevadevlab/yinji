#!/usr/bin/env python3
"""對 PDF.js 原始碼（複本）套用修改。用法：patch.py <pdfjs 目錄> <pubkey.b64>"""

import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 選項頁「檢視 PDF」：常用 8 項（依開啟 PDF 時所見先後）與收合的進階項（docs/options-redesign.md 第二節）。
COMMON_PREFS = [
    "viewerCssTheme", "defaultZoomValue", "viewOnLoad", "sidebarViewOnLoad",
    "scrollModeOnLoad", "spreadModeOnLoad", "cursorToolOnLoad", "enablePrintAutoRotate",
]
ADVANCED_PREFS = [
    "externalLinkTarget", "textLayerMode", "ignoreDestinationZoom", "enableHWA",
    "disableRange", "disableStream", "disableFontFace", "pdfBugEnabled",
]


def replace(path, old, new):
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        sys.exit(f"patch 失敗：{path} 定位字串出現 {count} 次：{old!r}")
    path.write_text(text.replace(old, new), encoding="utf-8")


def patch_signature(src):
    """簽章清單裡的圖片章保留原色（打字與手繪不動）。"""
    shutil.copy(HERE / "ext/pdfstamp_signature.js", src / "web/pdfstamp_signature.js")
    manager = src / "web/signature_manager.js"
    replace(
        manager,
        '} from "pdfjs-lib";\n',
        '} from "pdfjs-lib";\n'
        'import { showImage, toImageData } from "./pdfstamp_signature.js";\n',
    )
    # 圖片分頁：不抽輪廓，直接預覽原圖。
    text = manager.read_text(encoding="utf-8")
    block = re.compile(
        r"    const lineData = \(this\.#extractedSignatureData =\n.*?"
        r'path\.setAttribute\("d", outline\.toSVGPath\(\)\);\n(?=    this\.#tabsToAltText)',
        re.S,
    )
    text, count = block.subn(
        "    const imageData = toImageData(data.bitmap);\n"
        "    this.#extractedSignatureData = { imageData };\n"
        "    this.#imagePlaceholder.hidden = true;\n"
        "    this.#disableButtons(true);\n"
        "    this.#imagePath = showImage(this.#imageSVG, imageData, new DOMSVGFactory());\n",
        text,
    )
    if count != 1:
        sys.exit(f"patch 失敗：圖片簽章抽取區塊符合 {count} 次")
    manager.write_text(text, encoding="utf-8")
    # 清單按鈕
    replace(
        manager,
        "    const outlineData = SignatureExtractor.processDrawnLines({\n",
        "    const { imageData } = signatureData;\n"
        "    const outlineData = imageData ? {} : SignatureExtractor.processDrawnLines({\n",
    )
    replace(
        manager,
        "        value: {\n          signatureData: {\n",
        "        value: imageData ? { bitmapUrl: imageData, heightInPage: DEFAULT_HEIGHT_IN_PAGE } : {\n"
        "          signatureData: {\n",
    )
    replace(
        manager,
        '    const path = svgFactory.createElement("path");\n'
        "    svg.append(path);\n"
        '    svg.setAttribute("viewBox", outline.viewBox);\n'
        '    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");\n'
        "    if (areContours) {\n"
        '      path.classList.add("contours");\n'
        "    }\n"
        '    path.setAttribute("d", outline.toSVGPath());\n',
        "    if (imageData) {\n"
        "      showImage(svg, imageData, svgFactory);\n"
        "    } else {\n"
        '      const path = svgFactory.createElement("path");\n'
        "      svg.append(path);\n"
        '      svg.setAttribute("viewBox", outline.viewBox);\n'
        '      svg.setAttribute("preserveAspectRatio", "xMidYMid meet");\n'
        "      if (areContours) {\n"
        '        path.classList.add("contours");\n'
        "      }\n"
        '      path.setAttribute("d", outline.toSVGPath());\n'
        "    }\n",
    )
    # 讀取清單
    replace(
        manager,
        "            Array.from(signatures.values(), ({ signatureData }) =>\n"
        "              SignatureExtractor.decompressSignature(signatureData)\n",
        "            Array.from(signatures.values(), ({ signatureData, imageData }) =>\n"
        "              imageData\n"
        "                ? { imageData }\n"
        "                : SignatureExtractor.decompressSignature(signatureData)\n",
    )
    replace(
        manager,
        "      data.curves = data.outlines.map(points => ({ points }));\n",
        "      data.curves = data.outlines?.map(points => ({ points }));\n",
    )
    # 對話框按「加入」：儲存原圖，關閉後用圖片編輯器放到頁面。
    replace(
        manager,
        "    let data;\n    const type = this.#currentTab;\n",
        "    let data;\n    const type = this.#currentTab;\n"
        '    if (type === "image") {\n'
        "      const { imageData } = this.#extractedSignatureData;\n"
        "      const description = this.#description.value;\n"
        "      if (this.#saveCheckbox.checked) {\n"
        "        const uuid = await this.#signatureStorage.create({ description, imageData });\n"
        "        if (uuid) {\n"
        "          this.#addToolbarButton({ imageData }, uuid, description);\n"
        "        }\n"
        "      }\n"
        "      this._pdfStampPending = { bitmapUrl: imageData, heightInPage: DEFAULT_HEIGHT_IN_PAGE };\n"
        "      this.#finish();\n"
        "      return;\n"
        "    }\n",
    )
    replace(
        manager,
        "    this.#currentTab = null;\n    this.#tabsToAltText = null;\n  }\n",
        "    this.#currentTab = null;\n    this.#tabsToAltText = null;\n"
        "    if (this._pdfStampPending) {\n"
        '      this.#eventBus.dispatch("switchannotationeditorparams", {\n'
        "        source: this,\n"
        "        type: AnnotationEditorParamsType.CREATE,\n"
        "        value: this._pdfStampPending,\n"
        "      });\n"
        "      this._pdfStampPending = null;\n"
        "    }\n"
        "  }\n",
    )

    replace(
        src / "src/display/editor/tools.js",
        "      case AnnotationEditorParamsType.CREATE:\n"
        "        this.currentLayer.addNewEditor(value);\n",
        "      case AnnotationEditorParamsType.CREATE:\n"
        "        if (value?.bitmapUrl) {\n"
        "          this.currentLayer.pasteEditor({ mode: AnnotationEditorType.STAMP }, value);\n"
        "          return;\n"
        "        }\n"
        "        this.currentLayer.addNewEditor(value);\n",
    )
    # 簽章清單放上去的圖片，初始大小比照原本的簽章。
    stamp = src / "src/display/editor/stamp.js"
    replace(
        stamp,
        "    this.#bitmapUrl = params.bitmapUrl;\n",
        "    this.#bitmapUrl = params.bitmapUrl;\n"
        "    this._pdfStampHeight = params.heightInPage;\n",
    )
    replace(
        stamp,
        "      height = this.height * pageHeight;\n    } else if (\n",
        "      height = this.height * pageHeight;\n"
        "    } else if (this._pdfStampHeight) {\n"
        "      width *= this._pdfStampHeight / height;\n"
        "      height = this._pdfStampHeight;\n"
        "    } else if (\n",
    )


def patch_signature_storage(src):
    """已存簽章改用自己的儲存類別（chrome.storage.local）；選項頁的匯出、匯入用同一份。"""
    storage = HERE / "ext/pdfstamp_signature_storage.js"
    options = src / "extensions/chromium/options"
    shutil.copy(storage, src / "web/pdfstamp_signature_storage.js")
    shutil.copy(storage, options / "signature_storage.js")
    shutil.copy(HERE / "ext/options_signatures.js", options / "signatures.js")
    replace(
        src / "web/chromecom.js",
        'import { SignatureStorage } from "./generic_signature_storage.js";\n',
        'import { SignatureStorage } from "./pdfstamp_signature_storage.js";\n',
    )


def patch_menus(src):
    """編輯工具的下拉面板：點面板與其按鈕以外的地方只收面板（編輯模式照舊）；面板收起時按工具鈕是重新打開。"""
    toolbar = src / "web/toolbar.js"
    replace(
        toolbar,
        '    // The buttons within the toolbar.\n'
        "    for (const { element, eventName, eventDetails, telemetry } of buttons) {\n"
        '      element.addEventListener("click", evt => {\n',
        "    const panels = buttons\n"
        "      .map(({ element }) => [\n"
        "        element,\n"
        '        document.getElementById(element.getAttribute("aria-controls")),\n'
        "      ])\n"
        "      .filter(([, panel]) => panel);\n"
        "    // 用 capture：pdf.js 的編輯層會 stopPropagation。對話框（新增簽章等）不算「畫面其他位置」。\n"
        "    window.addEventListener(\n"
        '      "pointerdown",\n'
        "      ({ target }) => {\n"
        '        if (target.closest?.("dialog")) {\n'
        "          return;\n"
        "        }\n"
        "        for (const [button, panel] of panels) {\n"
        "          if (!button.contains(target) && !panel.contains(target)) {\n"
        '            panel.classList.add("hidden");\n'
        '            button.setAttribute("aria-expanded", "false");\n'
        "          }\n"
        "        }\n"
        "      },\n"
        "      { capture: true }\n"
        "    );\n\n"
        '    // The buttons within the toolbar.\n'
        "    for (const { element, eventName, eventDetails, telemetry } of buttons) {\n"
        '      element.addEventListener("click", evt => {\n'
        "        const panel = panels.find(([button]) => button === element)?.[1];\n"
        '        if (panel?.classList.contains("hidden") && element.classList.contains("toggled")) {\n'
        '          toggleExpandedBtn(element, true, panel);\n'
        "          return;\n"
        "        }\n",
    )


def patch_icon(src):
    """圖示換成自己的（固定一套）：沿用上游的檔名，另給檢視器與選項頁分頁圖示。"""
    chromium = src / "extensions/chromium"
    for size in (16, 48, 128):
        shutil.copy(HERE / f"assets/icons/icon{size}.png", chromium / f"icon{size}.png")
    replace(
        src / "web/viewer.html",
        "<title>PDF.js viewer</title>\n",
        "<title>PDF.js viewer</title>\n"
        "    <!--#if CHROME-->\n"
        '    <link rel="icon" href="../../icon48.png" />\n'
        "    <!--#endif-->\n",
    )
    replace(
        chromium / "options/options.html",
        "</head>\n",
        '  <link rel="icon" href="../icon48.png" />\n  </head>\n',
    )


def patch_privacy(src):
    """上架用：移除上游 telemetry（會連 pdfjs.robwu.nl）與 alarms 權限，權限縮到單一用途所需。"""
    chromium = src / "extensions/chromium"
    (chromium / "telemetry.js").unlink()
    # 背景載入清單：telemetry.js 換成自己的啟動處理。
    shutil.copy(HERE / "ext/pdfstamp_background.js", chromium / "pdfstamp_background.js")
    replace(chromium / "background.js", '  "suppress-update.js",\n  "telemetry.js"\n',
            '  "suppress-update.js",\n  "pdfstamp_background.js"\n')
    manifest = chromium / "manifest.json"
    replace(manifest, '    "alarms",\n', "")  # 只有 telemetry.js 用 alarms
    replace(manifest, '    "tabs",\n', "")  # 有 host_permissions 時，查詢與更新擴充功能自己與符合網址的分頁不需要 tabs
    replace(manifest, '"host_permissions": ["<all_urls>"],', '"host_permissions": ["http://*/*", "https://*/*", "file:///*"],')
    replace(manifest, '"matches": ["<all_urls>"],', '"matches": ["http://*/*", "https://*/*", "file:///*"],')
    # 上游註解裡的測試頁網址（robwu.nl）一併拿掉，讓 dist 完全不含該網域。
    replace(
        chromium / "contentscript.js",
        "    // A reduced test case to test PDF response to POST requests is available at\n"
        "    // https://robwu.nl/pdfjs/issue6174/.\n",
        "    // (A reduced test case is linked from upstream issue #6174.)\n",
    )
    # telemetry 拿掉後，「停用使用狀況回報」偏好已無作用：選項、schema 與選項頁開關一併移除。
    replace(
        src / "web/app_options.js",
        '  ...(typeof PDFJSDev !== "undefined" && PDFJSDev.test("CHROME")\n'
        "    ? [\n"
        "        [\n"
        '          "disableTelemetry",\n'
        "          {\n"
        "            /** @type {boolean} */\n"
        "            value: false,\n"
        "            kind: OptionKind.VIEWER + OptionKind.PREFERENCE,\n"
        "          },\n"
        "        ],\n"
        "      ]\n"
        "    : []),\n",
        "",
    )
    replace(
        src / "external/chromium/prefs.mjs",
        "  disableTelemetry: {\n"
        '    title: "Disable telemetry",\n'
        "    description:\n"
        '      "Whether to prevent the extension from reporting the extension and browser version to the extension developers.",\n'
        "  },\n",
        "",
    )
    # 檢視器說明裡寫死的 mozilla 說明頁連結（AI 替代文字功能；Chrome 版本來就用不到）：留 <a> 但不給外部網址。
    viewer = src / "web/viewer.html"
    text = viewer.read_text(encoding="utf-8")
    if text.count('href="https://support.mozilla.org/en-US/kb/pdf-alt-text"') != 2:
        sys.exit("patch 失敗：viewer.html 的 support.mozilla.org 連結不是 2 個")
    viewer.write_text(text.replace('href="https://support.mozilla.org/en-US/kb/pdf-alt-text"', ""), encoding="utf-8")


def patch_encrypt(src):
    """印記 Yinji：「加密另存」按鈕、流程、選項頁。引擎檔（qpdf.js／.wasm／Worker）由 build.sh 在 gulp 之後複製。"""
    chromium = src / "extensions/chromium"
    options = chromium / "options"
    shutil.copy(HERE / "ext/pdfstamp_encrypt.js", src / "web/pdfstamp_encrypt.js")
    shutil.copy(HERE / "ext/yinji_name.js", src / "web/yinji_name.js")
    shutil.copy(HERE / "ext/pdfstamp_security.js", src / "web/pdfstamp_security.js")
    shutil.copy(HERE / "assets/pdfstamp-encrypt.svg", src / "web/images/pdfstamp-encrypt.svg")
    app = src / "web/app.js"
    replace(
        app,
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { pdfStampBindEncrypt } from "./pdfstamp_encrypt.js";\n',
    )
    replace(app, "    this.bindEvents();\n", "    this.bindEvents();\n    pdfStampBindEncrypt(this);\n")
    viewer = src / "web/viewer.html"
    replace(
        viewer,
        '                    <span data-l10n-id="pdfjs-save-button-label"></span>\n'
        "                  </button>\n",
        '                    <span data-l10n-id="pdfjs-save-button-label"></span>\n'
        "                  </button>\n\n"
        '                  <button id="pdfstampEncrypt" class="toolbarButton" type="button" tabindex="0">\n'
        "                    <span></span>\n"
        "                  </button>\n",
    )
    replace(
        viewer,
        '                          <span data-l10n-id="pdfjs-save-button-label"></span>\n'
        "                        </button>\n",
        '                          <span data-l10n-id="pdfjs-save-button-label"></span>\n'
        "                        </button>\n\n"
        '                        <button id="pdfstampSecondaryEncrypt" class="toolbarButton labeled" type="button" tabindex="0">\n'
        "                          <span></span>\n"
        "                        </button>\n",
    )
    css = src / "web/viewer.css"
    replace(
        css,
        "#downloadButton::before {\n  mask-image: var(--toolbarButton-download-icon);\n}\n",
        "#downloadButton::before {\n  mask-image: var(--toolbarButton-download-icon);\n}\n\n"
        "#pdfstampEncrypt::before,\n#pdfstampSecondaryEncrypt::before {\n"
        "  mask-image: url(images/pdfstamp-encrypt.svg);\n}\n\n"
        "#pdfstampPasswordDialog {\n  padding: 16px;\n  border-radius: 4px;\n  max-width: 360px;\n}\n"
        "#pdfstampPasswordDialog input {\n  display: block;\n  width: 100%;\n  margin: 4px 0;\n}\n"
        "#pdfstampPasswordDialog button {\n  margin: 4px 4px 4px 0;\n}\n\n",
    )
    # 錨點 <!-- yinji:encrypt --> 由 main() 的選項頁版面放在「資料夾」與「檢視 PDF」之間。
    replace(
        options / "options.html",
        "      <!-- yinji:encrypt -->\n",
        '      <section class="yj-section">\n'
        '        <h2 data-i18n="encryptHeading"></h2>\n'
        '        <p class="yj-help" data-i18n="encryptIntro"></p>\n'
        '        <fieldset class="yj-group">\n'
        '          <legend data-i18n="openPwHeading"></legend>\n'
        '          <label class="yj-choice"><input type="radio" name="yinji-open" value="none" checked /> <span data-i18n="openPwNone"></span></label>\n'
        '          <label class="yj-choice"><input type="radio" name="yinji-open" value="prompt" /> <span data-i18n="openPwPrompt"></span></label>\n'
        '          <p id="yinji-warn-prompt" class="yj-note yj-note--warn yj-indent" data-i18n="warnPrompt" hidden></p>\n'
        '          <label class="yj-choice"><input type="radio" name="yinji-open" value="fixed" /> <span data-i18n="openPwFixed"></span></label>\n'
        '          <label id="yinji-fixed-label" class="yj-field yj-indent" hidden><span data-i18n="fixedPwLabel"></span>\n'
        '            <input id="yinji-fixed-password" type="password" autocomplete="off" hidden /></label>\n'
        '          <p id="yinji-warn-fixed" class="yj-note yj-note--warn yj-indent" data-i18n="warnFixed" hidden></p>\n'
        "        </fieldset>\n"
        '        <label class="yj-field"><span data-i18n="ownerPwLabel"></span>\n'
        '          <input id="yinji-owner-password" type="password" autocomplete="off" /></label>\n'
        '        <p id="yinji-warn-owner" class="yj-note yj-note--warn" data-i18n="warnOwnerEmpty"></p>\n'
        '        <p id="yinji-warn-owner-plain" class="yj-note yj-note--warn" data-i18n="warnOwnerPlain" hidden></p>\n'
        '        <p id="yinji-warn-same" class="yj-note yj-note--bad" role="alert" data-i18n="errSamePassword" hidden></p>\n'
        "      </section>\n",
    )
    # 加密另存的 Worker 載入 WASM 需要 wasm-unsafe-eval；缺了就建置失敗。
    manifest = chromium / "manifest.json"
    csp = json.loads(manifest.read_text(encoding="utf-8"))["content_security_policy"]["extension_pages"]
    if "'wasm-unsafe-eval'" not in csp:
        sys.exit(f"patch 失敗：manifest 的 CSP 缺 'wasm-unsafe-eval'：{csp}")


# 「檔案網址權限」對話框：PDF.js 原本寫死英文，改走 l10n（web/locale/*/viewer.ftl，來源是 l10n/<語系>/viewer.ftl）。
# 沒有補到的語系由 PDF.js 退回 en-US。--check-dist 會確認這些 id 在 en-US、zh-TW、zh-CN、ja 都存在。
# Fluent 的 DOM overlay 會用複本替換 data-l10n-name 元素、以譯文覆蓋其文字：所以名稱與檔案網址走變數
# （data-l10n-args），連結的點擊掛在對話框上（掛在 <a> 上的 onclick 會遺失）。
# 中文、日文譯文必須寫成一行：Fluent 的換行在畫面上是一個多餘的空格。
FILE_ACCESS_IDS = (
    "pdfjs-chrome-file-access-message",
    "pdfjs-chrome-file-access-label",
    "pdfjs-chrome-file-access-select-again",
    "pdfjs-chrome-file-mismatch-confirm",
)


def file_access_ftl(label, message, select_again, confirm):
    return (
        "\n## Yinji: file URL access dialog\n\n"
        f"pdfjs-chrome-file-access-message = {message}\n"
        f"pdfjs-chrome-file-access-label = {label}\n"
        f"pdfjs-chrome-file-access-select-again = {select_again}\n"
        "pdfjs-chrome-file-mismatch-confirm =\n" + "".join(f"    {line}\n" for line in confirm)
    )


_LABEL = '<span data-l10n-name="access-label">{ $label }</span>'
_LINK = '<a data-l10n-name="extensions-link">chrome://extensions</a>'
_URL = '<span data-l10n-name="file-url">{ $url }</span>'
FILE_ACCESS_FTL = {
    "en-US": file_access_ftl(
        "Allow access to file URLs",
        f'Click on "{_LABEL}" at {_LINK}<br>to view {_URL}',
        "or select the file again:",
        ("The selected file does not match the original file.", "Original: { $original }",
         "Selected: { $selected }", "Do you want to open the selected file?"),
    ),
    "zh-TW": file_access_ftl(
        "允許存取檔案網址",
        f"請前往 {_LINK}，開啟「{_LABEL}」，<br>才能檢視 {_URL}",
        "或重新選取檔案：",
        ("所選檔案與原始檔案不符。", "原始檔案：{ $original }", "所選檔案：{ $selected }", "要開啟所選檔案嗎？"),
    ),
    "zh-CN": file_access_ftl(
        "允许访问文件网址",
        f"请前往 {_LINK}，开启“{_LABEL}”，<br>才能查看 {_URL}",
        "或重新选择文件：",
        ("所选文件与原始文件不符。", "原始文件：{ $original }", "所选文件：{ $selected }", "要打开所选文件吗？"),
    ),
    "ja": file_access_ftl(
        "ファイルの URL へのアクセスを許可する",
        f"{_LINK} を開いて「{_LABEL}」をオンにすると、<br>{_URL} を表示できます",
        "またはファイルを選び直してください:",
        ("選択したファイルは元のファイルと一致しません。", "元のファイル: { $original }",
         "選択したファイル: { $selected }", "選択したファイルを開きますか？"),
    ),
}


# 圖片分頁與頁面管理的上游字串寫著「上傳」，與「檔案不離開你的電腦」的主張衝突：改寫成不含上傳的說法。
# 在上游 l10n/<語系>/viewer.ftl 原地替換（Fluent 同一檔內重複 id 以先出現者為準，不能用附加）；--check-dist 逐語系核對。
NO_UPLOAD_FTL = {
    "pdfjs-editor-add-signature-image-placeholder": {
        "en-US": "Drag an image here", "zh-TW": "將圖片拖曳到這裡", "ja": "画像をここにドラッグ"},
    "pdfjs-editor-add-signature-image-upload-error-title": {
        "en-US": "Couldn\u2019t read the image", "zh-TW": "無法讀取圖片", "ja": "画像を読み込めません"},
    "pdfjs-editor-add-signature-image-upload-error-description": {
        "en-US": "Try another image.", "zh-TW": "請改用其他圖片。", "ja": "別の画像を試してください。"},
    "pdfjs-editor-add-signature-image-no-data-error-description": {
        "en-US": "Try another image.", "zh-TW": "請改用其他圖片。", "ja": "別の画像を試してください。"},
    # 上游英文沒有這個 id，只有 zh-TW、ja 有。
    "pdfjs-views-manager-pages-status-waiting-uploading-label": {
        "zh-TW": "正在載入檔案…", "ja": "ファイルを読み込んでいます..."},
    "pdfjs-views-manager-waiting-for-file": {
        "en-US": "Loading file\u2026", "zh-TW": "正在載入檔案…", "ja": "ファイルを読み込んでいます..."},
}
NO_UPLOAD_WORDS = re.compile(r"上傳|upload|アップロード", re.I)


def patch_no_upload(src):
    for lang in ("en-US", "zh-TW", "ja"):
        path = src / "l10n" / lang / "viewer.ftl"
        text = path.read_text(encoding="utf-8")
        for fid, texts in NO_UPLOAD_FTL.items():
            if lang not in texts:
                continue
            text, count = re.subn(rf"^{re.escape(fid)} = .*$", lambda _m, t=texts[lang], f=fid: f"{f} = {t}", text, flags=re.M)
            if count != 1:
                sys.exit(f"patch 失敗：{path} 的 {fid} 符合 {count} 次")
        path.write_text(text, encoding="utf-8")


def patch_file_access(src):
    for lang, ftl in FILE_ACCESS_FTL.items():
        path = src / "l10n" / lang / "viewer.ftl"
        text = path.read_text(encoding="utf-8")
        if "pdfjs-chrome-file-access-message" in text:
            sys.exit(f"patch 失敗：{path} 已有 pdfjs-chrome-file-access-message")
        path.write_text(text.rstrip("\n") + "\n" + ftl, encoding="utf-8")
    snippet = src / "web/viewer-snippet-chrome-overlays.html"
    replace(
        snippet,
        '    <p id="chrome-pdfjs-logo-bg">\n'
        '      Click on "<span id="chrome-file-access-label">Allow access to file URLs</span>" at\n'
        '      <a id="chrome-link-to-extensions-page">chrome://extensions</a>\n'
        "      <br />\n"
        '      to view <span id="chrome-url-of-local-file">this PDF file.</span>\n'
        "    </p>\n",
        # 文字由譯文提供；data-l10n-id 由 chromecom 在備妥變數後才設定。
        '    <p id="chrome-pdfjs-logo-bg">\n'
        '      <span id="chrome-file-access-label" data-l10n-name="access-label"></span>\n'
        '      <a id="chrome-link-to-extensions-page" data-l10n-name="extensions-link">chrome://extensions</a>\n'
        '      <span id="chrome-url-of-local-file" data-l10n-name="file-url"></span>\n'
        "    </p>\n",
    )
    replace(
        snippet,
        "    <p>\n      or select the file again:\n",
        '    <p>\n      <span data-l10n-id="pdfjs-chrome-file-access-select-again"></span>\n',
    )
    # 上游 `dialog :link` 是白色，淺色主題下這個對話框的連結看不見。
    replace(
        src / "web/viewer.css",
        "#chrome-pdfjs-logo-bg {\n",
        "#chromeFileAccessDialog :link {\n  color: var(--link-fg-color);\n}\n\n#chrome-pdfjs-logo-bg {\n",
    )
    chromecom = src / "web/chromecom.js"
    replace(
        chromecom,
        "requestAccessToLocalFile(file, viewerApp.overlayManager, callback);",
        "requestAccessToLocalFile(file, viewerApp, callback);",
    )
    replace(
        chromecom,
        "function requestAccessToLocalFile(fileUrl, overlayManager, callback) {\n",
        "function requestAccessToLocalFile(fileUrl, { overlayManager, l10n }, callback) {\n",
    )
    replace(
        chromecom,
        "  chromeFileAccessOverlayPromise.then(function () {\n",
        "  chromeFileAccessOverlayPromise.then(async function () {\n",
    )
    replace(
        chromecom,
        "    if (i18nFileAccessLabel) {\n"
        '      document.getElementById("chrome-file-access-label").textContent =\n'
        "        i18nFileAccessLabel;\n"
        "    }\n",
        "    const message = document.getElementById(\"chrome-pdfjs-logo-bg\");\n"
        "    // 只供顯示：中文路徑解碼，解不開就照原樣。\n"
        "    let shownUrl = fileUrl;\n"
        "    try {\n"
        "      shownUrl = decodeURIComponent(fileUrl);\n"
        "    } catch {}\n"
        "    message.setAttribute(\n"
        '      "data-l10n-args",\n'
        "      JSON.stringify({\n"
        "        label:\n"
        "          i18nFileAccessLabel ||\n"
        '          (await l10n.get("pdfjs-chrome-file-access-label")),\n'
        "        url: shownUrl,\n"
        "      })\n"
        "    );\n"
        '    message.setAttribute("data-l10n-id", "pdfjs-chrome-file-access-message");\n',
    )
    replace(chromecom, "    link.onclick = function (e) {\n",
            "    dialog.onclick = function (e) {\n"
            '      if (!e.target.closest("#chrome-link-to-extensions-page")) {\n'
            "        return;\n"
            "      }\n")
    replace(
        chromecom,
        '    document.getElementById("chrome-url-of-local-file").textContent = fileUrl;\n',
        "",
    )
    replace(
        chromecom,
        "    document.getElementById(\"chrome-file-fallback\").onchange = function () {\n",
        "    document.getElementById(\"chrome-file-fallback\").onchange = async function () {\n",
    )
    replace(
        chromecom,
        "          const msg =\n"
        '            "The selected file does not match the original file." +\n'
        '            "\\nOriginal: " +\n'
        "            originalFilename +\n"
        '            "\\nSelected: " +\n'
        "            file.name +\n"
        '            "\\nDo you want to open the selected file?";\n',
        "          const msg = (\n"
        '            await l10n.get("pdfjs-chrome-file-mismatch-confirm", {\n'
        "              original: originalFilename,\n"
        "              selected: file.name,\n"
        "            })\n"
        "          ).replaceAll(/[\\u2068\\u2069]/g, \"\");\n",
    )


def patch_language(src):
    """檢視器語言跟瀏覽器介面語言一致：上游用 navigator.language（慣用語言清單），選項頁與提示框用 getUILanguage()。"""
    replace(
        src / "web/chromecom.js",
        "    return new GenericL10n(navigator.language);\n",
        "    return new GenericL10n(chrome.i18n.getUILanguage());\n",
    )


def main():
    src, pubkey = Path(sys.argv[1]), Path(sys.argv[2])

    # value 行在檔內重複出現，必須在 "enableSignatureEditor" 區塊內定位。
    options = src / "web/app_options.js"
    text = options.read_text(encoding="utf-8")
    pattern = re.compile(
        r'(\[\n    "enableSignatureEditor",\n    \{\n(?:      /\*\*.*\*/\n)?'
        r"      value: )[^\n]+(,\n)"
    )
    text, count = pattern.subn(r"\g<1>true\g<2>", text)
    if count != 1:
        sys.exit(f"patch 失敗：enableSignatureEditor 區塊符合 {count} 次")
    options.write_text(text, encoding="utf-8")

    # 關閉 PDF 內嵌 JavaScript：選項改為固定 false 且不再是「偏好設定」（不進 preferences_schema、選項頁沒有開關），
    # 檢視器也不再接上 scripting manager，使用者無法再打開。
    replace(
        options,
        '    "enableScripting",\n    {\n      /** @type {boolean} */\n'
        '      value: typeof PDFJSDev === "undefined" || !PDFJSDev.test("CHROME"),\n'
        "      kind: OptionKind.VIEWER + OptionKind.PREFERENCE,\n",
        '    "enableScripting",\n    {\n      /** @type {boolean} */\n'
        "      value: false,\n"
        "      kind: OptionKind.VIEWER,\n",
    )

    app = src / "web/app.js"
    replace(app, '      scriptingManager:\n        AppOptions.get("enableScripting") && pdfScriptingManager,\n',
            "      scriptingManager: null,\n")
    replace(
        app,
        'import { PasswordPrompt } from "./password_prompt.js";\n',
        'import { PasswordPrompt } from "./password_prompt.js";\n'
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
    )
    replace(
        app,
        "    if (this._saveInProgress) {\n      return;\n    }\n",
        "    if (this._saveInProgress) {\n      return;\n    }\n"
        "    if (\n"
        '      typeof PDFJSDev !== "undefined" &&\n'
        '      PDFJSDev.test("CHROME") &&\n'
        '      this._downloadUrl.startsWith("file:")\n'
        "    ) {\n"
        "      await pdfStampSave(this);\n"
        "      return;\n"
        "    }\n",
    )
    # 刪掉已存的章之後，仍要能把「沒有章」的版本存回去。
    replace(
        app,
        "await (this.pdfDocument?.annotationStorage.size > 0\n",
        "await (this.pdfDocument?.annotationStorage.size > 0 ||\n"
        "        this._pdfStampSavedHash !== undefined\n",
    )
    # 擴充版沒有 resetModified 的效果，改比對存檔當下的內容雜湊。
    replace(
        app,
        "  _hasChanges() {\n    return (\n",
        "  _hasChanges() {\n"
        "    if (this._pdfStampSavedHash !== undefined && this.pdfDocument) {\n"
        "      const { hash } = this.pdfDocument.annotationStorage.serializable;\n"
        "      return (\n"
        "        hash !== this._pdfStampSavedHash ||\n"
        "        !!this.pdfThumbnailViewer?.hasStructuralChanges()\n"
        "      );\n"
        "    }\n"
        "    return (\n",
    )
    replace(
        app,
        "    this._saveInProgress = false;\n"
        "    this._hasAnnotationEditors = false;\n",
        "    this._saveInProgress = false;\n"
        "    delete this._pdfStampSavedHash;\n"
        "    this._hasAnnotationEditors = false;\n",
    )
    shutil.copy(HERE / "ext/pdfstamp_save.js", src / "web/pdfstamp_save.js")
    # file: 網址不是合法的連結基底，傳給 worker 只會在擴充功能錯誤清單留下警告。
    replace(
        app,
        '      PDFJSDev.test("MOZCENTRAL || CHROME")\n'
        "    ) {\n"
        '      AppOptions.set("docBaseUrl", this.baseUrl);\n',
        '      PDFJSDev.test("MOZCENTRAL || CHROME") &&\n'
        '      !this.baseUrl.startsWith("file:")\n'
        "    ) {\n"
        '      AppOptions.set("docBaseUrl", this.baseUrl);\n',
    )
    # 上游錯誤：選項頁畫不出非列舉的整數偏好，拿掉標題就不顯示。
    replace(
        src / "external/chromium/prefs.mjs",
        '    title: "Default zoom delay",\n',
        "",
    )
    patch_signature(src)
    patch_signature_storage(src)
    patch_menus(src)
    patch_icon(src)
    # 以啟動參數開 PDF（瀏覽器沒開時雙擊檔案）時，導覽早於轉址規則生效，走上游的備援：
    # 在 file: 頁面裡嵌 iframe，而第三方 iframe 不准開存檔視窗。本機 PDF 改成讓分頁本身
    # 進檢視器（上游註解寫的理想做法；它避開的當機在 Chrome 129 已修好）。
    replace(
        src / "extensions/chromium/contentscript.js",
        "  const shadowRoot = document.body.attachShadow({ mode: \"closed\" });\n",
        "  if (window.top === window && location.protocol === \"file:\") {\n"
        "    location.replace(getEmbeddedViewerURL(document.URL));\n"
        "    return;\n"
        "  }\n"
        "  const shadowRoot = document.body.attachShadow({ mode: \"closed\" });\n",
    )
    # 上游錯誤：每次瀏覽器啟動都先刪掉上次存下的轉址規則、再重新註冊，空窗期開的 PDF
    # （例如雙擊檔案啟動瀏覽器）沒被轉址，檢視器嵌在 file: 頁面裡而開不了存檔視窗。
    # 改成同一個呼叫內替換（原子操作），沒有空窗。
    handler = src / "extensions/chromium/pdfHandler.js"
    replace(
        handler,
        "  const rules = await chrome.declarativeNetRequest.getDynamicRules();\n"
        "  if (rules.length) {\n"
        "    // Dynamic rules persist across extension updates. We don't expect other\n"
        "    // dynamic rules, so just remove them all.\n"
        "    await chrome.declarativeNetRequest.updateDynamicRules({\n"
        "      removeRuleIds: rules.map(r => r.id),\n"
        "    });\n"
        "  }\n",
        "",
    )
    replace(
        handler,
        "    await chrome.declarativeNetRequest.updateDynamicRules({ addRules });\n",
        "    const rules = await chrome.declarativeNetRequest.getDynamicRules();\n"
        "    const same = stableRules(rules) === stableRules(addRules);\n"
        "    // Yinji：規則已存在且與要加的相同就不動它（動態規則本來就跨工作階段保留），\n"
        "    // 避免每次啟動重建規則造成空窗。功能偵測仍照做：若瀏覽器降版而不支援\n"
        "    // responseHeaders，舊規則會把所有請求轉址，偵測失敗時先移除現有規則。\n"
        "    const supported = await isHeaderConditionSupported();\n"
        "    if (supported === null) {\n"
        "      // 偵測本身失敗（例如擴充功能正在重新載入、service worker 已被收掉）：\n"
        "      // 無法判斷，不動既有規則，也不當成錯誤；下次啟動會再偵測。\n"
        "      console.log(\"DNR responseHeaders detection was inconclusive.\");\n"
        "      return;\n"
        "    }\n"
        "    if (!supported) {\n"
        "      if (rules.length) {\n"
        "        await chrome.declarativeNetRequest.updateDynamicRules({\n"
        "          removeRuleIds: rules.map(r => r.id),\n"
        "        });\n"
        "      }\n"
        "      throw new Error(\"DNR responseHeaders condition is not supported.\");\n"
        "    }\n"
        "    if (same) {\n"
        "      return;\n"
        "    }\n"
        "    await chrome.declarativeNetRequest.updateDynamicRules({\n"
        "      removeRuleIds: rules.map(r => r.id),\n"
        "      addRules,\n"
        "    });\n",
    )
    # 原本的功能偵測移到上面（要先取得現有規則），這裡拿掉重複的那一段。
    replace(
        handler,
        "    if (!(await isHeaderConditionSupported())) {\n"
        "      throw new Error(\"DNR responseHeaders condition is not supported.\");\n"
        "    }\n"
        "    const rules = await chrome.declarativeNetRequest.getDynamicRules();\n",
        "    const rules = await chrome.declarativeNetRequest.getDynamicRules();\n",
    )
    replace(
        handler,
        "// For the source and explanation of this logic, see\n",
        "// Yinji：以鍵排序的序列化比對規則（id、priority、action、condition）。\n"
        "function stableRules(rules) {\n"
        "  const sortKeys = v =>\n"
        "    Array.isArray(v)\n"
        "      ? v.map(sortKeys)\n"
        "      : v && typeof v === \"object\"\n"
        "        ? Object.fromEntries(\n"
        "            Object.keys(v)\n"
        "              .sort()\n"
        "              .map(k => [k, sortKeys(v[k])])\n"
        "          )\n"
        "        : v;\n"
        "  return JSON.stringify(\n"
        "    rules\n"
        "      .map(({ id, priority, action, condition }) =>\n"
        "        sortKeys({ id, priority, action, condition })\n"
        "      )\n"
        "      .sort((a, b) => a.id - b.id)\n"
        "  );\n"
        "}\n\n"
        "// For the source and explanation of this logic, see\n",
    )

    # Yinji：擴充功能重新載入（例如切換「允許存取檔案網址」）時，舊的 service worker 會在
    # 註冊轉址規則的途中被收掉，之後的 API 呼叫全部以「No SW」失敗。這不是真的註冊失敗
    # （新的 service worker 啟動時會自己再註冊一次），不記成擴充功能錯誤；
    # storage 回呼也先看 lastError，避免 Chrome 另記一筆「Unchecked runtime.lastError: No SW」。
    replace(
        handler,
        "chrome.storage.session.get({ hasPdfRedirector: false }, async items => {\n"
        "  if (items?.hasPdfRedirector) {\n",
        "chrome.storage.session.get({ hasPdfRedirector: false }, async items => {\n"
        "  if (chrome.runtime.lastError || items?.hasPdfRedirector) {\n",
    )
    replace(
        handler,
        "    console.error(\"Failed to register rules to redirect PDF requests.\");\n"
        "    console.error(e);\n",
        "    if (e?.message === \"No SW\") {\n"
        "      return;\n"
        "    }\n"
        "    console.error(\"Failed to register rules to redirect PDF requests.\");\n"
        "    console.error(e);\n",
    )

    # Yinji：功能偵測的誤判修正。上游偵測用固定 session rule id，任何例外都當成「不支援」，
    # 而偵測失敗會移除既有動態轉址規則。改為：開頭先清同 id 殘留；並行呼叫共用同一次偵測
    # （共用 id 會互相覆蓋）；第一段例外時用不含 responseHeaders 的對照規則區分
    # 「確定不支援」（回 false，才移除既有規則）與「偵測本身失敗」（回 null，呼叫端不動規則）。
    replace(
        handler,
        "async function isHeaderConditionSupported() {\n"
        "  const ruleId = 123456; // Some rule ID that is not already used elsewhere.\n"
        "  try {\n"
        "    // Throws synchronously if not supported.\n"
        "    await chrome.declarativeNetRequest.updateSessionRules({\n"
        "      addRules: [\n",
        "let headerConditionDetection = null;\n"
        "function isHeaderConditionSupported() {\n"
        "  headerConditionDetection ||= detectHeaderCondition().finally(() => {\n"
        "    headerConditionDetection = null;\n"
        "  });\n"
        "  return headerConditionDetection;\n"
        "}\n\n"
        "// 回傳 true／false；偵測本身失敗（無法判斷）時回 null，不可當成「不支援」。\n"
        "async function detectHeaderCondition() {\n"
        "  const ruleId = 123456; // Some rule ID that is not already used elsewhere.\n"
        "  try {\n"
        "    // Throws synchronously if not supported.\n"
        "    // Yinji：removeRuleIds 先清掉同 id 的殘留（addRules 遇重複 id 會丟例外）。\n"
        "    await chrome.declarativeNetRequest.updateSessionRules({\n"
        "      removeRuleIds: [ruleId],\n"
        "      addRules: [\n",
    )
    replace(
        handler,
        "  } finally {\n"
        "    await chrome.declarativeNetRequest.updateSessionRules({\n"
        "      removeRuleIds: [ruleId],\n"
        "    });\n"
        "  }\n",
        "  } finally {\n"
        "    // Yinji：清除失敗（例如 service worker 已被收掉）不影響偵測結果。\n"
        "    await chrome.declarativeNetRequest\n"
        "      .updateSessionRules({ removeRuleIds: [ruleId] })\n"
        "      .catch(() => {});\n"
        "  }\n",
    )
    replace(
        handler,
        "  } catch {\n"
        "    return false; // responseHeaders condition not supported.\n"
        "  }\n",
        "  } catch (e) {\n"
        "    // Yinji：對照規則（不含 responseHeaders）能加入，才代表錯誤出在 responseHeaders；\n"
        "    // 對照也失敗就是偵測本身出問題，回 null（無法判斷）。\n"
        "    const controlOk = await chrome.declarativeNetRequest.updateSessionRules({\n"
        "      removeRuleIds: [ruleId],\n"
        "      addRules: [\n"
        "        {\n"
        "          id: ruleId,\n"
        "          condition: { urlFilter: \"|does_not_match_anything\" },\n"
        "          action: { type: \"block\" },\n"
        "        },\n"
        "      ],\n"
        "    }).then(() => true, () => false);\n"
        "    if (!controlOk) {\n"
        "      return null;\n"
        "    }\n"
        "    await chrome.declarativeNetRequest.updateSessionRules({\n"
        "      removeRuleIds: [ruleId],\n"
        "    });\n"
        "    return false; // responseHeaders condition not supported.\n"
        "  }\n",
    )

    # Yinji：後備。瀏覽器冷啟動（雙擊 file: PDF）時，第一次導覽可能早於 DNR 規則生效，
    # 頁面停在瀏覽器內建 PDF 檢視（不會跑 content script）。已允許檔案網址存取時，
    # 主框架載入完成後若分頁網址仍是同一個 file: PDF，就把分頁導到 viewer。
    # 若導覽早於 service worker 掛上監聽器則連事件都沒有，故另在啟動時掃描現有 file: 分頁。
    # 已正常轉址的分頁網址是 chrome-extension:，不會觸發；導向後也不再是 file:，不會迴圈。
    replace(
        handler,
        "chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {\n"
        "  if (message && message.action === \"getParentOrigin\") {\n",
        "// Yinji：冷啟動競態後備（見 patch.py 說明）。\n"
        "function isFilePdfUrl(url) {\n"
        "  const path = url.split(/[?#]/)[0];\n"
        "  return /\\.pdf$/i.test(path) && !url.includes(\"pdfjs.action=download\");\n"
        "}\n\n"
        "// 啟動掃描：導覽比 service worker 掛上監聽器更早完成時不會有任何事件，改在啟動時主動找出\n"
        "// 仍停在內建檢視的 file: PDF 分頁。已在 viewer 的分頁網址是 chrome-extension:，不會被掃到。\n"
        "function scanFilePdfTabs() {\n"
        "  chrome.extension.isAllowedFileSchemeAccess(function (isAllowedAccess) {\n"
        "    if (!isAllowedAccess) {\n"
        "      return;\n"
        "    }\n"
        "    chrome.tabs.query({ url: \"file:///*\" }, function (tabs) {\n"
        "      for (const t of tabs || []) {\n"
        "        if (t.url && isFilePdfUrl(t.url)) {\n"
        "          chrome.tabs.update(t.id, { url: getViewerURL(t.url) });\n"
        "        }\n"
        "      }\n"
        "    });\n"
        "  });\n"
        "}\n"
        "scanFilePdfTabs();\n\n"
        "chrome.webNavigation.onCompleted.addListener(\n"
        "  function (details) {\n"
        "    if (details.frameId !== 0 || !isFilePdfUrl(details.url)) {\n"
        "      return;\n"
        "    }\n"
        "    chrome.extension.isAllowedFileSchemeAccess(function (isAllowedAccess) {\n"
        "      if (!isAllowedAccess) {\n"
        "        return; // 沒有檔案權限由上面的 onBeforeNavigate 處理。\n"
        "      }\n"
        "      chrome.tabs.get(details.tabId, function (tab) {\n"
        "        if (chrome.runtime.lastError || !tab || tab.url !== details.url) {\n"
        "          return; // 分頁已不在這個 file: PDF（已轉進 viewer 或已前往他處）。\n"
        "        }\n"
        "        chrome.tabs.update(details.tabId, { url: getViewerURL(details.url) });\n"
        "      });\n"
        "    });\n"
        "  },\n"
        "  { url: [{ urlPrefix: \"file://\" }] }\n"
        ");\n\n"
        "chrome.runtime.onMessage.addListener(function (message, sender, sendResponse) {\n"
        "  if (message && message.action === \"getParentOrigin\") {\n",
    )

    folder = src / "extensions/chromium/options"
    shutil.copy(HERE / "ext/handle_db.js", folder / "handle_db.js")
    shutil.copy(HERE / "ext/options_pdfstamp.js", folder / "pdfstamp.js")
    shutil.copy(HERE / "ext/options_i18n.js", folder / "i18n.js")
    shutil.copy(HERE / "ext/options.css", folder / "options.css")
    shutil.copy(HERE / "ext/options_status.js", folder / "status.js")
    replace(
        folder / "options.js",
        "      var prefSchema = schema[prefName];\n",
        "      var prefSchema = schema[prefName];\n"
        "      prefSchema.title &&=\n"
        '        chrome.i18n.getMessage("pref_" + prefName) || prefSchema.title;\n',
    )
    # 每個偏好列標上偏好名稱（dataset.pref），再依清單分成「常用」與「進階」並排序。
    # 重新 append 的順序就是 DOM 順序，也就是 Tab 順序（不用 CSS order）。儲存邏輯不動。
    replace(
        folder / "options.js",
        "      renderPreference(getPrefValue(prefName));\n",
        "      renderPreference(getPrefValue(prefName));\n"
        "      // Yinji：每列標上偏好名稱，供下方依清單分組、排序。\n"
        '      document.getElementById("settings-boxes").lastElementChild.dataset.pref = prefName;\n',
    )
    replace(
        folder / "options.js",
        "    // Names of preferences that are displayed in the UI.\n",
        "    // Yinji：常用項留在 #settings-boxes（依開啟 PDF 時所見先後），其餘移到收合的 #settings-advanced。\n"
        "    var commonPrefs = " + json.dumps(COMMON_PREFS) + ";\n"
        "    var advancedPrefs = " + json.dumps(ADVANCED_PREFS) + ";\n"
        '    var commonBox = document.getElementById("settings-boxes");\n'
        '    var advancedBox = document.getElementById("settings-advanced");\n'
        "    var rows = {};\n"
        '    commonBox.querySelectorAll("[data-pref]").forEach(row => {\n'
        "      rows[row.dataset.pref] = row;\n"
        "    });\n"
        "    commonPrefs.forEach(name => rows[name] && commonBox.append(rows[name]));\n"
        "    advancedPrefs.forEach(name => rows[name] && advancedBox.append(rows[name]));\n"
        "    Object.keys(rows).forEach(name => {\n"
        "      if (!commonPrefs.includes(name) && !advancedPrefs.includes(name)) {\n"
        "        advancedBox.append(rows[name]);\n"
        "      }\n"
        "    });\n\n"
        "    // Names of preferences that are displayed in the UI.\n",
    )
    page = folder / "options.html"
    text = page.read_text(encoding="utf-8")
    text, count = re.subn(r"    <style>.*?</style>\n", "", text, flags=re.S)
    if count != 1:
        sys.exit(f"patch 失敗：{page} 的 <style> 區塊符合 {count} 次")
    page.write_text(text, encoding="utf-8")
    replace(
        page,
        '    <meta charset="utf-8" />\n',
        '    <meta charset="utf-8" />\n'
        '    <meta name="color-scheme" content="light" />\n'
        '    <link rel="stylesheet" href="options.css" />\n',
    )
    replace(page, '<input type="checkbox" />', '<input type="checkbox" role="switch" />')
    replace(
        page,
        "  <body>\n"
        '    <div id="settings-boxes"></div>\n'
        '    <button id="reset-button" type="button">Restore default settings</button>\n',
        "  <body>\n"
        '    <main class="yj-page">\n'
        '      <header class="yj-header">\n'
        '        <img class="yj-logo" src="../icon128.png" alt="" width="40" height="40" />\n'
        "        <div>\n"
        '          <h1 data-i18n="optionsTitle"></h1>\n'
        '          <p class="yj-sub" data-i18n="autoSaveNote"></p>\n'
        "        </div>\n"
        "      </header>\n"
        '      <section class="yj-section">\n'
        '        <h2 data-i18n="folderHeading"></h2>\n'
        '        <div class="yj-folder">\n'
        '          <p class="yj-folder-name"><span data-i18n="folderCurrent"></span> <strong id="pdfstamp-folder"></strong></p>\n'
        '          <div class="yj-actions">\n'
        '            <button id="pdfstamp-choose" type="button" data-i18n="chooseFolder"></button>\n'
        '            <button id="pdfstamp-reset" type="button" data-i18n="resetFolder"></button>\n'
        "          </div>\n"
        "        </div>\n"
        '        <p class="yj-help" data-i18n="folderNote"></p>\n'
        "      </section>\n"
        "      <!-- yinji:encrypt -->\n"
        '      <section class="yj-section">\n'
        '        <h2 data-i18n="sigHeading"></h2>\n'
        '        <p class="yj-help" data-i18n="sigIntro"></p>\n'
        '        <div class="yj-actions">\n'
        '          <button id="yinji-sig-export" type="button" data-i18n="sigExport"></button>\n'
        '          <button id="yinji-sig-import" type="button" data-i18n="sigImport"></button>\n'
        '          <input id="yinji-sig-import-file" type="file" accept=".json,application/json" hidden />\n'
        "        </div>\n"
        '        <p id="yinji-sig-status" class="yj-note" role="status"></p>\n'
        "      </section>\n"
        '      <section class="yj-section">\n'
        '        <h2 data-i18n="viewerHeading"></h2>\n'
        '        <div id="settings-boxes"></div>\n'
        '        <details class="yj-advanced">\n'
        '          <summary data-i18n="advancedHeading"></summary>\n'
        '          <div id="settings-advanced"></div>\n'
        "        </details>\n"
        '        <div class="yj-reset"><button id="reset-button" type="button">Restore default settings</button></div>\n'
        "      </section>\n",
    )
    replace(
        page,
        '<script src="options.js"></script>',
        '<footer class="yj-footer"><span data-i18n="aboutLine"></span>\n'
        '      <a href="https://ko-fi.com/vevadev" target="_blank" rel="noopener noreferrer">Ko-fi</a></footer>\n'
        "    </main>\n"
        '    <p id="yinji-save-status" class="yj-toast" role="status" aria-live="polite"></p>\n'
        '    <script src="i18n.js"></script>\n    <script src="options.js"></script>\n'
        '    <script src="status.js"></script>\n'
        '    <script type="module" src="pdfstamp.js"></script>\n'
        '    <script type="module" src="signatures.js"></script>',
    )

    manifest = src / "extensions/chromium/manifest.json"
    replace(manifest, '"name": "PDF Viewer",', '"name": "__MSG_appName__",\n  "default_locale": "en",')
    replace(
        manifest,
        '"description": "Uses HTML5 to display PDF files directly in the browser.",',
        '"description": "__MSG_appDescription__",',
    )
    key = json.dumps(pubkey.read_text(encoding="ascii").strip())
    replace(
        manifest,
        '"manifest_version": 3,\n',
        f'"manifest_version": 3,\n  "key": {key},\n',
    )
    replace(
        manifest,
        '"page": "options/options.html"\n',
        '"page": "options/options.html",\n    "open_in_tab": true\n',
    )
    patch_encrypt(src)
    patch_privacy(src)
    patch_file_access(src)
    patch_no_upload(src)
    patch_language(src)
    json.loads(manifest.read_text(encoding="utf-8"))

# ---------------------------------------------------------------------------
# 建置後檢查：用法 patch.py --check-dist <dist 目錄>。任何一項失敗就結束碼 1（build.sh 因 set -e 中止）。
# ---------------------------------------------------------------------------
ALLOWED_PERMISSIONS = {
    # 單一用途：在瀏覽器內開啟 PDF（取代內建檢視器）、蓋章、加密另存。
    "declarativeNetRequestWithHostAccess",  # 把 PDF 網址轉到本擴充功能的檢視器
    "webRequest",  # 只讀請求標頭（保留 Referer，讓需要來源頁的 PDF 下載得到）
    "webNavigation",  # 偵測導覽到 PDF 與導覽失敗
    "storage",  # 本機設定（簽章清單、固定的開啟密碼與擁有者密碼等）
}
ALLOWED_HOSTS = {"http://*/*", "https://*/*", "file:///*"}
# 新增權限前先在這裡寫明用途。


# en 刻意沒有這些鍵：選項頁查不到訊息就保留上游英文原文（ext/options_i18n.js）。
def _upstream_english(key):
    return key.startswith(("pref_", "opt_")) or key == "resetButton"


def check_locales(dist):
    """en、zh_TW、ja 的鍵集合相同（en 見上）、每鍵占位符相同、message 非空。"""
    messages = {
        lang: json.loads((dist / "_locales" / lang / "messages.json").read_text(encoding="utf-8"))
        for lang in ("en", "zh_TW", "ja")
    }
    keys = set().union(*messages.values())
    errors = []
    for lang, entries in messages.items():
        expected = {k for k in keys if not (lang == "en" and _upstream_english(k))}
        if expected - set(entries):
            errors.append(f"_locales/{lang} 缺鍵：{sorted(expected - set(entries))}")
        if set(entries) - expected:
            errors.append(f"_locales/{lang} 多出鍵：{sorted(set(entries) - expected)}")
        for key, entry in entries.items():
            if not entry.get("message", "").strip():
                errors.append(f"_locales/{lang} 的 {key} 是空字串")
    for key in sorted(keys):
        found = {
            lang: sorted(re.findall(r"\$\d", entries[key].get("message", "")))
            for lang, entries in messages.items() if key in entries
        }
        if len({tuple(v) for v in found.values()}) > 1:
            errors.append(f"_locales 的 {key} 占位符不一致：{found}")
    return errors


def check_options_page(dist, schema):
    """選項頁（docs/options-redesign.md 第五節第 8 點）：版面檔、禁用寫法與 e2e 契約的元素都在。"""
    errors = []
    html = (dist / "options/options.html").read_text(encoding="utf-8")
    js = (dist / "options/options.js").read_text(encoding="utf-8")
    css_path = dist / "options/options.css"
    if 'href="options.css"' not in html:
        errors.append('options.html 沒有 href="options.css"')
    for banned in ("min-width: 400px", "<style", 'style="'):
        if banned in html:
            errors.append(f"options.html 不得含 {banned}")
    if re.search(r"(?:src|href)=\"https?://", html.replace("https://ko-fi.com/vevadev", "")):
        errors.append("options.html 含外部 http(s) 資源")
    if "https://ko-fi.com/vevadev" not in html:
        errors.append("options.html 缺 Ko-fi 贊助連結")
    for banned_donate in ("pay" + "pal", "ai" + "kenlin"):
        if banned_donate in html.lower():
            errors.append(f"options.html 不得出現 {banned_donate}")
    if not css_path.is_file():
        errors.append("dist 缺 options/options.css")
    else:
        css = css_path.read_text(encoding="utf-8")
        for needle in ("max-width: 600px", "color-scheme: light;", "[hidden]", "display: none !important"):
            if needle not in css:
                errors.append(f"options.css 缺 {needle}")
        for banned in ("@import", "url(http", "light-dark(", "color-mix("):
            if banned in css:
                errors.append(f"options.css 不得含 {banned}")
    for ident in ("settings-boxes", "settings-advanced", "reset-button", "pdfstamp-folder", "pdfstamp-choose", "pdfstamp-reset",
                  "yinji-fixed-password", "yinji-fixed-label", "yinji-owner-password", "yinji-warn-prompt", "yinji-warn-fixed",
                  "yinji-warn-owner", "yinji-warn-owner-plain", "yinji-warn-same", "yinji-save-status",
                  "yinji-sig-export", "yinji-sig-import", "yinji-sig-import-file", "yinji-sig-status"):
        if f'id="{ident}"' not in html:
            errors.append(f"options.html 缺 id={ident}")
    if len(re.findall(r'name="yinji-open"', html)) != 3:
        errors.append('options.html 的 name="yinji-open" 不是正好 3 個')
    if "dataset.pref = prefName" not in js:
        errors.append("options.js 缺 dataset.pref = prefName")
    if not (dist / "options/status.js").is_file():
        errors.append("dist 缺 options/status.js")
    if sorted(COMMON_PREFS + ADVANCED_PREFS) != sorted(k for k, v in schema.get("properties", {}).items() if v.get("title")):
        errors.append("options 的常用／進階清單與 preferences_schema.json 有標題的偏好不一致")
    zh = json.loads((dist / "_locales/zh_TW/messages.json").read_text(encoding="utf-8"))
    for key in sorted(set(re.findall(r'data-i18n="([^"]+)"', html))):
        if key not in zh:
            errors.append(f"options.html 的 data-i18n={key} 在 zh_TW 沒有")
    return errors


def check_dist(dist):
    dist = Path(dist)
    errors = check_locales(dist)
    manifest = json.loads((dist / "manifest.json").read_text(encoding="utf-8"))
    perms = set(manifest.get("permissions", []))
    if "alarms" in perms:
        errors.append("manifest 不得有 alarms 權限")
    if perms - ALLOWED_PERMISSIONS:
        errors.append(f"manifest 有未審查的權限：{sorted(perms - ALLOWED_PERMISSIONS)}")
    if set(manifest.get("optional_permissions", [])):
        errors.append("manifest 不得有 optional_permissions")
    if set(manifest.get("host_permissions", [])) != ALLOWED_HOSTS:
        errors.append(f"host_permissions 不是預期的 {sorted(ALLOWED_HOSTS)}：{manifest.get('host_permissions')}")
    for cs in manifest.get("content_scripts", []):
        if set(cs["matches"]) != {"http://*/*", "https://*/*", "file://*/*"}:
            errors.append(f"content_scripts matches 異常：{cs['matches']}")
    for war in manifest.get("web_accessible_resources", []):
        if set(war["matches"]) != ALLOWED_HOSTS:
            errors.append(f"web_accessible_resources matches 異常：{war['matches']}")
    for name in ("LICENSE", "NOTICE"):
        if "Copyright 2026 VEVA DEV" not in (dist / name).read_text(encoding="utf-8"):
            errors.append(f"dist/{name} 缺 Yinji 版權行")
    modifications = dist / "NOTICE-MODIFICATIONS.txt"
    if not modifications.is_file() or "https://github.com/vevadevlab/yinji" not in modifications.read_text(encoding="utf-8"):
        errors.append("dist 缺 NOTICE-MODIFICATIONS.txt 或沒有原始碼網址（Apache-2.0 第 4(b) 條修改聲明）")
    # 舊組織代號與舊署名不得出現在任何文字檔（字串串接避免本檔自己命中）。
    for old in ("yinji" + "-veva", "Yinji" + " Veva", "yinji" + "veva"):
        for path in sorted(dist.rglob("*")):
            if path.is_file() and old.encode() in path.read_bytes():
                errors.append(f"dist 含舊名稱 {old}：{path.relative_to(dist)}")
    if (dist / "telemetry.js").exists():
        errors.append("dist 不得有 telemetry.js")
    # PDF 內嵌 JavaScript 必須是關閉且不可開啟：沙盒執行檔不隨附、選項不在偏好設定、檢視器不接 scripting manager。
    for gone in ("content/build/pdf.sandbox.mjs", "content/web/wasm/quickjs-eval.js", "content/web/wasm/quickjs-eval.wasm"):
        if (dist / gone).exists():
            errors.append(f"dist 不得有沙盒執行檔 {gone}")
    schema = json.loads((dist / "preferences_schema.json").read_text(encoding="utf-8"))
    if "enableScripting" in schema.get("properties", {}):
        errors.append("preferences_schema.json 仍有 enableScripting（使用者可從選項頁開啟 JavaScript）")
    viewer_js = (dist / "content/web/viewer.mjs").read_text(encoding="utf-8")
    if not re.search(r'\["enableScripting", \{\s*value: false,\s*kind: OptionKind\.VIEWER\s*\}\]', viewer_js):
        errors.append("viewer.mjs 的 enableScripting 不是固定 false 的非偏好選項")
    if re.search(r"scriptingManager:\s*AppOptions\.get\(", viewer_js) or not re.search(r"scriptingManager:\s*null\b", viewer_js):
        errors.append("viewer.mjs 的 scriptingManager 不是固定 null")
    # 檔案網址權限對話框的字串必須走 l10n：FILE_ACCESS_FTL 的語系都要有，且 HTML 不得再寫死英文。
    for lang in FILE_ACCESS_FTL:
        ftl = (dist / "content/web/locale" / lang / "viewer.ftl").read_text(encoding="utf-8")
        for fid in FILE_ACCESS_IDS:
            if not re.search(rf"^{re.escape(fid)} =", ftl, re.M):
                errors.append(f"locale/{lang}/viewer.ftl 缺 {fid}")
    # 圖片分頁等畫面不得出現「上傳」（只檢查覆寫的鍵）。
    for lang in ("en-US", "zh-TW", "ja"):
        ftl = (dist / "content/web/locale" / lang / "viewer.ftl").read_text(encoding="utf-8")
        for fid, texts in NO_UPLOAD_FTL.items():
            if lang not in texts:
                continue
            found = re.search(rf"^{re.escape(fid)} = (.*)$", ftl, re.M)
            if not found or found.group(1) != texts[lang] or NO_UPLOAD_WORDS.search(found.group(1)):
                errors.append(f"locale/{lang}/viewer.ftl 的 {fid} 不是不含「上傳」的覆寫版本")
    viewer_html = (dist / "content/web/viewer.html").read_text(encoding="utf-8")
    if 'data-l10n-id="pdfjs-chrome-file-access-select-again"' not in viewer_html:
        errors.append("viewer.html 沒有 data-l10n-id=\"pdfjs-chrome-file-access-select-again\"")
    for english in ("Allow access to file URLs</span>", "or select the file again", "this PDF file."):
        if english in viewer_html:
            errors.append(f"viewer.html 的檔案網址權限對話框仍寫死英文：{english}")
    if "#chromeFileAccessDialog :link" not in (dist / "content/web/viewer.css").read_text(encoding="utf-8"):
        errors.append("viewer.css 缺檔案網址權限對話框的連結顏色（上游為白色，看不見）")
    if not re.search(r"GenericL10n\(chrome\.i18n\.getUILanguage\(\)\)", viewer_js):
        errors.append("viewer.mjs 的檢視器語言不是瀏覽器介面語言（chrome.i18n.getUILanguage）")
    if '"pdfjs-chrome-file-access-message"' not in viewer_js:
        errors.append("viewer.mjs 沒有設定檔案網址權限訊息的 data-l10n-id")
    errors += check_options_page(dist, schema)
    # 已存簽章必須走自己的儲存類別（chrome.storage.local）；上游 localStorage 版不得留在檢視器。
    if "yinjiSignatures" not in viewer_js or re.search(r"localStorage\.setItem\(\s*KEY_STORAGE", viewer_js):
        errors.append("viewer.mjs 的簽章儲存不是 chrome.storage.local 版")
    for name in ("options/signatures.js", "options/signature_storage.js"):
        if not (dist / name).is_file():
            errors.append(f"dist 缺 {name}")
    handler_js = (dist / "pdfHandler.js").read_text(encoding="utf-8")
    for needle in ("chrome.webNavigation.onCompleted.addListener(", "tab.url !== details.url", "function scanFilePdfTabs(", "chrome.tabs.query({ url: \"file:///*\" }", "function isFilePdfUrl(", "function stableRules(", "stableRules(rules) === stableRules(addRules)", "removeRuleIds: rules.map(r => r.id)", "async function detectHeaderCondition()", "headerConditionDetection ||= detectHeaderCondition()", "if (supported === null) {", "chrome.runtime.lastError || items?.hasPdfRedirector", "e?.message === \"No SW\"", "// Throws synchronously if not supported.\n    // Yinji：removeRuleIds 先清掉", "condition: { urlFilter: \"|does_not_match_anything\" },"):
        if needle not in handler_js:
            errors.append(f"pdfHandler.js 缺轉址規則比對／後備路徑：{needle}")
    for path in sorted(dist.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(dist).as_posix()
        data = path.read_bytes()
        if b"robwu.nl" in data:
            errors.append(f"{rel} 含 robwu.nl")
        if rel.endswith((".js", ".mjs", ".html")) and re.search(rb"chrome\.alarms|\"alarms\"", data):
            errors.append(f"{rel} 仍使用 alarms")
    if errors:
        print("dist 檢查失敗：", file=sys.stderr)
        for e in errors:
            print("  - " + e, file=sys.stderr)
        sys.exit(1)
    print("dist 檢查通過：無 telemetry／alarms、PDF 內嵌 JavaScript 已關閉且不可開啟，權限與主機範圍皆在審查清單內")



if __name__ == "__main__":
    if sys.argv[1] == "--check-dist":
        check_dist(sys.argv[2])
    else:
        main()
