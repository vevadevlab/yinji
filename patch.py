#!/usr/bin/env python3
"""對 PDF.js 原始碼（複本）套用修改。用法：patch.py <pdfjs 目錄> <pubkey.b64>"""

import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 選項頁「檢視 PDF」：常用 8 項（依開啟 PDF 時所見先後）與收合的進階項。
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


def patch_pages(src):
    """整理頁面：打開 pdf.js 內建的頁面管理（enableMerge 不開：已有「插入頁面」）。"""
    replace(
        src / "web/app_options.js",
        '    "enableSplitMerge",\n    {\n      /** @type {boolean} */\n'
        '      value: typeof PDFJSDev === "undefined" || PDFJSDev.test("TESTING"),\n',
        '    "enableSplitMerge",\n    {\n      /** @type {boolean} */\n      value: true,\n',
    )
    app = src / "web/app.js"
    # 本機檔改過頁面後按儲存：走印記的存檔流程（覆寫原檔），不走上游的直接下載。
    replace(
        app,
        "      if (this.pdfThumbnailViewer?.hasStructuralChanges()) {\n",
        "      if (\n"
        "        this.pdfThumbnailViewer?.hasStructuralChanges() &&\n"
        '        !this._downloadUrl.startsWith("file:")\n'
        "      ) {\n",
    )
    replace(
        app,
        "  async onSavePages({ data: { pageInfos, copyLevels } }) {\n",
        "  async onSavePages({ data: { pageInfos, copyLevels } }) {\n"
        "    if (!(await confirmPages(this.pdfDocument))) {\n"
        "      return;\n"
        "    }\n",
    )
    replace(
        app,
        "        \"Something wrong happened when saving the edited PDF.\\nPlease file a bug.\"\n"
        "      );\n"
        "      return;\n"
        "    }\n"
        "    this.downloadManager.download(\n",
        "        \"Something wrong happened when saving the edited PDF.\\nPlease file a bug.\"\n"
        "      );\n"
        '      window.alert(chrome.i18n.getMessage("pagesSaveFailed"));\n'
        "      return;\n"
        "    }\n"
        "    this.downloadManager.download(\n",
    )
    replace(
        app,
        "    this.pdfViewer.onPagesEdited(data);\n",
        "    this.pdfViewer.onPagesEdited(data);\n    this.setTitle();\n",
    )
    # 上游錯誤：被刪頁面上的章仍掛著原頁碼，存檔時落到遞補上來的頁（還原後也跑到別頁）。
    # 刪除／剪下時把那些頁（連同章）改到不存在的負頁碼，還原或貼上時 updatePageNumber 會搬回來。
    viewer = src / "web/pdf_viewer.js"
    replace(
        viewer,
        "    this.#annotationEditorUIManager?.startUpdatePages();\n\n"
        "    for (let i = 1, ii = pagesMapper.pagesNumber; i <= ii; i++) {\n",
        "    this.#annotationEditorUIManager?.startUpdatePages();\n"
        '    if (isCut || type === "delete") {\n'
        "      for (const pageNumber of pageNumbers) {\n"
        "        this._yjRemovedId = (this._yjRemovedId ?? 0) - 1;\n"
        "        prevPages[pageNumber - 1].updatePageNumber(this._yjRemovedId);\n"
        "      }\n"
        "    }\n\n"
        "    for (let i = 1, ii = pagesMapper.pagesNumber; i <= ii; i++) {\n",
    )
    # 單頁捲動模式下還原也要改回頁碼（上游只在其他模式做）。
    replace(
        viewer,
        "      if (viewerElement) {\n"
        "        this.#annotationEditorUIManager?.startUpdatePages();\n"
        "        const fragment = document.createDocumentFragment();\n"
        "        for (let i = 0, ii = this.#savedPageViews.length; i < ii; i++) {\n"
        "          const page = this.#savedPageViews[i];\n"
        "          page.updatePageNumber(i + 1);\n"
        "          fragment.append(page.div);\n"
        "        }\n"
        "        viewerElement.replaceChildren(fragment);\n"
        "        this.#annotationEditorUIManager?.endUpdatePages();\n"
        "      }\n",
        "      this.#annotationEditorUIManager?.startUpdatePages();\n"
        "      const fragment = document.createDocumentFragment();\n"
        "      for (let i = 0, ii = this.#savedPageViews.length; i < ii; i++) {\n"
        "        const page = this.#savedPageViews[i];\n"
        "        page.updatePageNumber(i + 1);\n"
        "        fragment.append(page.div);\n"
        "      }\n"
        "      viewerElement?.replaceChildren(fragment);\n"
        "      this.#annotationEditorUIManager?.endUpdatePages();\n",
    )
    # 拆出去的頁不帶整份文件的附檔。
    replace(
        app,
        "    eventBus.on(\"saveextractedpages\", this.onSavePages.bind(this), opts);\n",
        "    eventBus.on(\n"
        '      "saveextractedpages",\n'
        "      ({ data }) => {\n"
        "        for (const info of data.pageInfos) {\n"
        "          info.yjNoAttachments = true;\n"
        "        }\n"
        "        this.onSavePages({ data });\n"
        "      },\n"
        "      opts\n"
        "    );\n",
    )


def patch_page_forms(src):
    """上游錯誤：改過頁面後的寫出（ExtractPages）不理會填進表單的值。先用 SaveDocument 把值寫進原文件，再拿結果去重排。"""
    worker = src / "src/core/worker.js"
    replace(worker, "  AbortException,\n  assert,\n", "  AbortException,\n  AnnotationEditorPrefix,\n  assert,\n")
    replace(
        worker,
        '    handler.on(\n      "SaveDocument",\n      async function ({\n',
        "    const yjSaveDocument = async function ({\n",
    )
    replace(
        worker,
        "          xref.resetNewTemporaryRef();\n        });\n      }\n    );\n",
        "          xref.resetNewTemporaryRef();\n        });\n      };\n"
        '    handler.on("SaveDocument", yjSaveDocument);\n',
    )
    replace(
        worker,
        "        let managers = null,\n          newDocumentId = 0;\n        for (const pageInfo of pageInfos) {\n",
        "        let managers = null,\n          newDocumentId = 0;\n"
        "        let primaryDocument = pdfManager.pdfDocument;\n"
        "        const values = new Map(\n"
        "          [...(annotationStorage ?? [])].filter(\n"
        "            ([key]) => !key.startsWith(AnnotationEditorPrefix)\n"
        "          )\n"
        "        );\n"
        "        if (values.size && pageInfos.some(info => info.document === null)) {\n"
        "          const manager = new LocalPdfManager({\n"
        "            source: await yjSaveDocument({\n"
        "              isPureXfa: false,\n"
        "              numPages: primaryDocument.numPages,\n"
        "              annotationStorage: values,\n"
        "            }),\n"
        "            docId: `${docId}_extractPages_${newDocumentId++}`,\n"
        "            handler,\n"
        "            password: pdfManager.password,\n"
        "            evaluatorOptions: Object.assign({}, pdfManager.evaluatorOptions),\n"
        "          });\n"
        "          managers = [manager];\n"
        "          await manager.requestLoadedStream();\n"
        "          await manager.initDocument(false);\n"
        "          primaryDocument = manager.pdfDocument;\n"
        "        }\n"
        "        for (const pageInfo of pageInfos) {\n",
    )
    replace(
        worker,
        "            pageInfo.document = pdfManager.pdfDocument;\n",
        "            pageInfo.document = primaryDocument;\n",
    )
    replace(
        worker,
        "            annotationStorage,\n            pdfManager.pdfDocument,\n            handler,\n",
        "            annotationStorage,\n            primaryDocument,\n            handler,\n",
    )


def patch_layers(src):
    """上游錯誤：改過頁面的寫出丟掉圖層設定（OCProperties），原本隱藏的內容會顯示出來。各來源的圖層一併帶到新檔。"""
    editor = src / "src/core/editor/pdf_editor.js"
    replace(
        editor,
        "    await this.#collectEmbeddedFiles(allDocumentData);\n\n    return this.writePDF();\n",
        "    await this.#collectEmbeddedFiles(allDocumentData);\n"
        "    await this.#yjCollectLayers(allDocumentData);\n\n"
        "    return this.writePDF();\n",
    )
    method = (HERE / "ext/yinji_layers.js").read_text(encoding="utf-8")
    replace(
        editor,
        "  /**\n   * Collect the document data.\n",
        method + "\n  /**\n   * Collect the document data.\n",
    )


def patch_prune(src):
    """上游缺陷：改過頁面的寫出把被刪頁的內容（文章串、共用資源表、頁面參照）一併帶進新檔。"""
    shutil.copy(HERE / "ext/yinji_prune.js", src / "src/core/editor/yinji_prune.js")
    editor = src / "src/core/editor/pdf_editor.js"
    replace(
        editor,
        'import { StringStream } from "../stream.js";\n',
        'import { StringStream } from "../stream.js";\n'
        'import { PAGE_KEYS, pruneDocument, withResources } from "./yinji_prune.js";\n',
    )
    replace(
        editor,
        "    this.#setPostponedRefCopies(allDocumentData);\n",
        "    this.#setPostponedRefCopies(allDocumentData);\n"
        "    for (const documentData of allDocumentData) {\n"
        "      await pruneDocument(\n"
        "        documentData,\n"
        "        this.oldPages.filter(p => p?.documentData === documentData)\n"
        "      );\n"
        "    }\n",
    )
    replace(
        editor,
        "      const existingRef = oldRefMapping.get(obj);\n",
        "      if (this.currentDocument.yjForbidden?.has(obj.toString())) {\n"
        "        return null;\n"
        "      }\n"
        "      const existingRef = oldRefMapping.get(obj);\n",
    )
    replace(
        editor,
        "      obj = await xref.fetchAsync(oldRef);\n      const mappedRef",
        "      obj = withResources(\n"
        "        await xref.fetchAsync(oldRef),\n"
        "        this.currentDocument.yjResources?.get(oldRef.toString())\n"
        "      );\n"
        "      const mappedRef",
    )
    replace(
        editor,
        "      for (const [key, rawObj] of dict.getRawEntries()) {\n        const postponedActions =\n",
        "      for (const [key, rawObj] of dict.getRawEntries()) {\n"
        "        if (key === \"PieceInfo\" && this.currentDocument.yjForbidden) {\n"
        "          dict.delete(key);\n"
        "          continue;\n"
        "        }\n"
        "        const postponedActions =\n",
    )
    replace(
        editor,
        "    const lastRef = this.newRefCount;\n    await this.#collectDependencies(pageDict, false, xref);\n",
        "    if (documentData.yjForbidden) {\n"
        "      for (const key of [...pageDict.getKeys()]) {\n"
        "        if (!PAGE_KEYS.has(key)) {\n"
        "          pageDict.delete(key);\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "    const lastRef = this.newRefCount;\n"
        "    await this.#collectDependencies(pageDict, false, xref);\n",
    )
    replace(
        editor,
        "      await this.#collectDependencies(resources, true, xref)\n",
        "      await this.#collectDependencies(\n"
        "        documentData.yjPageResources?.get(page) ?? resources,\n"
        "        true,\n"
        "        xref\n"
        "      )\n",
    )


def patch_redact(src):
    """「遮蔽」按鈕與流程。"""
    # 遮蔽重畫表單欄位（storage 帶 yjSans）：一律用系統無襯線字（和檢視器的輸入框一樣，中文也畫得出），字級照欄位設定。
    annotation = src / "src/core/annotation.js"
    replace(
        annotation,
        "    if (encodingError && this._isOffscreenCanvasSupported) {\n",
        "    if ((encodingError || storageEntry?.yjSans) && this._isOffscreenCanvasSupported) {\n",
    )
    replace(
        annotation,
        "      this.data.defaultAppearanceData.fontSize = 0;\n",
        "      this.data.defaultAppearanceData.fontSize = storageEntry?.yjSans\n"
        "        ? savedDefaultAppearance.fontSize\n"
        "        : 0;\n",
    )
    # 指定字級時上游沿用原本的 DA 字串（指著原字型），要換成替代字型。
    replace(
        annotation,
        "      this.data.defaultAppearanceData.fontName = fontName;\n",
        "      this.data.defaultAppearanceData.fontName = fontName;\n"
        "      if (this.data.defaultAppearanceData.fontSize) {\n"
        "        this._defaultAppearance = createDefaultAppearance(\n"
        "          this.data.defaultAppearanceData\n"
        "        );\n"
        "      }\n",
    )
    shutil.copy(HERE / "ext/yinji_redact.js", src / "web/yinji_redact.js")
    shutil.copy(HERE / "ext/yinji_same.js", src / "web/yinji_same.js")
    # 上游的可編輯下拉：自填值不在選項內時顯示空白，遮蔽輸出卻要畫它（照畫面重畫），先讓畫面看得到。
    replace(
        src / "src/display/annotation_layer.js",
        '      noneOptionElement.setAttribute("selected", true);\n',
        '      noneOptionElement.setAttribute("selected", true);\n'
        "      const custom = [storedData.value].flat()[0];\n"
        "      if (custom?.trim?.()) {\n"
        "        fixDisplayValue(noneOptionElement, custom);\n"
        "      }\n",
    )
    shutil.copy(HERE / "assets/pdfstamp-redact.svg", src / "web/images/pdfstamp-redact.svg")
    css = src / "web/viewer.css"
    css.write_text(css.read_text(encoding="utf-8") + "\n" + (HERE / "ext/yinji_redact.css").read_text(encoding="utf-8"),
                   encoding="utf-8")
    replace(
        src / "web/viewer.html",
        '                <button id="pdfstampPhoto" class="toolbarButton" type="button" tabindex="0">\n',
        '                <button id="pdfstampRedact" class="toolbarButton" type="button" tabindex="0" aria-pressed="false">\n'
        "                  <span></span>\n"
        "                </button>\n"
        '                <button id="pdfstampPhoto" class="toolbarButton" type="button" tabindex="0">\n',
    )
    replace(
        src / "web/viewer.html",
        '                    <div id="secondaryToolbarButtonContainer" class="menuContainer">\n',
        '                    <div id="secondaryToolbarButtonContainer" class="menuContainer">\n'
        '                      <button id="pdfstampSecondaryRedact" class="toolbarButton labeled" type="button" tabindex="0">\n'
        "                        <span></span>\n"
        "                      </button>\n",
    )
    app = src / "web/app.js"
    replace(
        app,
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { pdfStampBindRedact } from "./yinji_redact.js";\n',
    )
    replace(app, "    this.bindEvents();\n", "    this.bindEvents();\n    pdfStampBindRedact(this);\n")


def patch_shrink(src):
    """「縮小檔案」：只放在「更多」選單（工具列已經排滿）。"""
    shutil.copy(HERE / "ext/yinji_shrink.js", src / "web/yinji_shrink.js")
    shutil.copy(HERE / "assets/pdfstamp-shrink.svg", src / "web/images/pdfstamp-shrink.svg")
    css = src / "web/viewer.css"
    css.write_text(css.read_text(encoding="utf-8")
                   + "\n#pdfstampSecondaryShrink::before {\n  mask-image: url(images/pdfstamp-shrink.svg);\n}\n",
                   encoding="utf-8")
    replace(
        src / "web/viewer.html",
        '                      <button id="pdfstampSecondaryRedact" class="toolbarButton labeled" type="button" tabindex="0">\n',
        '                      <button id="pdfstampSecondaryShrink" class="toolbarButton labeled" type="button" tabindex="0">\n'
        "                        <span></span>\n"
        "                      </button>\n"
        '                      <button id="pdfstampSecondaryRedact" class="toolbarButton labeled" type="button" tabindex="0">\n',
    )
    app = src / "web/app.js"
    replace(
        app,
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { pdfStampBindShrink } from "./yinji_shrink.js";\n',
    )
    replace(app, "    this.bindEvents();\n", "    this.bindEvents();\n    pdfStampBindShrink(this);\n")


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
    # 對話框按「建立 PDF」或「插入下一頁」：儲存原圖，關閉後用圖片編輯器放到頁面。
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


def patch_cjk_appearance(src):
    """pdf.js 的字型編不出的文字（中文等）：文字註記與表單文字欄位改用系統字型畫成圖片當外觀串流。

    上游做法是註記不寫 /AP、表單只設 NeedAppearances，別的閱讀器看不到字，qpdf 也壓不平。
    """
    shutil.copy(HERE / "ext/yinji_text_image.js", src / "src/core/yinji_text_image.js")
    annotation = src / "src/core/annotation.js"
    replace(
        annotation,
        'import { XFAFactory } from "./xfa/factory.js";\n',
        'import { XFAFactory } from "./xfa/factory.js";\n'
        'import { fieldImage, freeTextImage } from "./yinji_text_image.js";\n',
    )
    # ---- 文字註記 ----
    replace(
        annotation,
        "    const ap = await this.createNewAppearanceStream(annotation, xref, params);\n"
        "    let apRef = annotation.appearanceRef ?? null;\n",
        "    const ap = await this.createNewAppearanceStream(annotation, xref, {\n"
        "      ...params,\n"
        "      changes,\n"
        "    });\n"
        "    let apRef = annotation.appearanceRef ?? null;\n",
    )
    # 只在存檔（有 changes）時畫圖；列印路徑維持上游（重建註記時用 sans-serif 畫）。
    replace(
        annotation,
        "      if (encoded.length > 1) {\n"
        "        // The font doesn't contain all the chars.\n"
        "        return null;\n"
        "      }\n",
        "      if (encoded.length > 1) {\n"
        "        // The font doesn't contain all the chars.\n"
        "        if (!params.changes || !evaluator.options.isOffscreenCanvasSupported) {\n"
        "          return null;\n"
        "        }\n"
        "        const image = await freeTextImage(xref, params.changes, {\n"
        "          value,\n"
        "          width: w,\n"
        "          height: h,\n"
        "          fontSize,\n"
        "          color,\n"
        "        });\n"
        "        if (!image) {\n"
        "          // 回 null 會存出沒有這則註記的檔案而沒人知道。\n"
        '          throw new Error("yjTextImage: cannot draw the text annotation");\n'
        "        }\n"
        "        const dict = new Dict(xref);\n"
        '        dict.set("FormType", 1);\n'
        '        dict.setIfName("Subtype", "Form");\n'
        '        dict.setIfName("Type", "XObject");\n'
        '        dict.set("BBox", [0, 0, w, h]);\n'
        '        dict.set("Resources", image.resources);\n'
        "        if (rotation) {\n"
        '          dict.set("Matrix", getRotationMatrix(rotation, w, h));\n'
        "        }\n"
        "        // 重開時照沒有外觀的註記處理（文字、顏色、字級取自 /Contents 與 /DA），才能再編輯。\n"
        '        dict.set("YjText", true);\n'
        "        return new StringStream(image.content, dict);\n"
        "      }\n",
    )
    replace(
        annotation,
        "    this._hasAppearance = !!this.appearance;\n\n    if (this._hasAppearance) {\n",
        '    this._hasAppearance = !!this.appearance && !this.appearance.dict.has("YjText");\n\n'
        "    if (this._hasAppearance) {\n",
    )
    replace(
        annotation,
        "      if (this._isOffscreenCanvasSupported) {\n"
        '        const strokeAlpha = params.dict.get("CA");\n',
        "      if (this.appearance) {\n"
        "        // 自己畫的圖片外觀：照用。\n"
        "      } else if (this._isOffscreenCanvasSupported) {\n"
        '        const strokeAlpha = params.dict.get("CA");\n',
    )
    # 上游存檔失敗時改下載原檔、不吭聲：文字註記畫不出來要讓使用者知道。
    replace(
        src / "web/app.js",
        "      console.error(`Error when saving the document:`, reason);\n",
        "      console.error(`Error when saving the document:`, reason);\n"
        '      if (reason?.message?.includes("yjTextImage")) {\n'
        '        window.alert(chrome.i18n.getMessage("textImageFailed"));\n'
        "      }\n",
    )
    # ---- 表單文字欄位（含下拉式方塊）----
    replace(
        annotation,
        "      return { needAppearances: true };\n    }\n",
        "      if (!this._isOffscreenCanvasSupported) {\n"
        "        return { needAppearances: true };\n"
        "      }\n"
        "      return {\n"
        "        yinjiText: {\n"
        "          lines,\n"
        "          width: totalWidth,\n"
        "          height: totalHeight,\n"
        "          fontSize: this.data.defaultAppearanceData.fontSize,\n"
        "          color: this.data.defaultAppearanceData.fontColor || [0, 0, 0],\n"
        "          alignment: this.data.textAlignment,\n"
        "          multiLine: this.data.multiLine,\n"
        "          comb: this.data.comb,\n"
        "          maxLen: this.data.maxLen,\n"
        "        },\n"
        "        colors,\n"
        "      };\n"
        "    }\n",
    )
    replace(
        annotation,
        "    const { xref } = evaluator;\n\n    const originalDict = xref.fetchIfRef(this.ref);\n",
        "    const { xref } = evaluator;\n"
        "    let imageResources = null;\n"
        "    if (appearance?.yinjiText) {\n"
        "      const image = await fieldImage(xref, changes, appearance.yinjiText);\n"
        "      if (image) {\n"
        "        imageResources = image.resources;\n"
        "        appearance = `/Tx BMC q ${appearance.colors}Q ${image.content} EMC`;\n"
        "      } else {\n"
        "        needAppearances = true;\n"
        "        appearance = null;\n"
        "      }\n"
        "    }\n\n"
        "    const originalDict = xref.fetchIfRef(this.ref);\n",
    )
    replace(
        annotation,
        "      const resources = this._getSaveFieldResources(xref),\n",
        "      const resources = imageResources || this._getSaveFieldResources(xref),\n",
    )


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
        '                  <button id="downloadButton" class="toolbarButton"',
        '                  <button id="pdfstampEncrypt" class="toolbarButton" type="button" tabindex="0">\n'
        "                    <span></span>\n"
        "                  </button>\n\n"
        '                  <button id="downloadButton" class="toolbarButton"',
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
        "  mask-image: url(images/pdfstamp-encrypt.svg);\n}\n\n",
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
# 整理頁面打開後看得到的上游字串：台灣用語是「選取」。
ZH_TW_SELECT = {
    "    .title = 選擇第 { $page } 頁": "    .title = 選取第 { $page } 頁",
    "-action-label = 已選擇 { $count } 頁": "-action-label = 已選取 { $count } 頁",
    "none-action-label = 選擇頁面": "none-action-label = 選取頁面",
    "export-selected-button-label = 匯出選擇項目…": "export-selected-button-label = 匯出選取的頁面…",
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
    for old, new in ZH_TW_SELECT.items():
        replace(src / "l10n/zh-TW/viewer.ftl", old, new)
    # 日文「ページのサイズに合わせる」寬度約為其他選項兩倍，工具列縮放選單放不下：改短。
    path = src / "l10n/ja/viewer.ftl"
    replace(path, "pdfjs-page-scale-fit = ページのサイズに合わせる\n", "pdfjs-page-scale-fit = ページ全体\n")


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
    # 上游只在 /AcroForm 是獨立物件時才寫得出 NeedAppearances；直接寫在 Catalog 裡的就先搬出來。
    worker = src / "src/core/worker.js"
    replace(
        worker,
        "        const needAppearances =\n"
        "          acroFormRef &&\n"
        "          acroForm instanceof Dict &&\n"
        "          changes.values().some(ref => ref.needAppearances);\n",
        "        const needAppearances =\n"
        "          acroForm instanceof Dict &&\n"
        "          changes.values().some(ref => ref.needAppearances);\n"
        "        let yjAcroFormRef = acroFormRef;\n"
        "        if (needAppearances && !acroFormRef) {\n"
        "          yjAcroFormRef = xref.getNewTemporaryRef();\n"
        "          const catalog = (\n"
        "            changes.get(catalogRef)?.data ?? xref.fetch(catalogRef)\n"
        "          ).clone();\n"
        '          catalog.set("AcroForm", yjAcroFormRef);\n'
        "          changes.put(catalogRef, { data: catalog });\n"
        "        }\n",
    )
    replace(
        worker,
        "          needAppearances,\n          acroFormRef,\n",
        "          needAppearances,\n          acroFormRef: yjAcroFormRef,\n",
    )


def patch_untrusted_insert(src):
    """「插入頁面」併入的他人 PDF（pageInfo.yjUntrusted）不帶進主動內容與附檔；使用者自己的文件不受影響。"""
    editor = src / "src/core/editor/pdf_editor.js"
    shutil.copy(HERE / "ext/yinji_untrusted.js", src / "src/core/editor/yinji_untrusted.js")
    replace(
        editor,
        'import { StringStream } from "../stream.js";\n',
        'import { StringStream } from "../stream.js";\n'
        'import { isSafeAction, stripActive } from "./yinji_untrusted.js";\n',
    )
    replace(
        editor,
        "      const documentData = new DocumentData(document);\n",
        "      const documentData = new DocumentData(document);\n"
        "      documentData.yjUntrusted = !!pageInfo.yjUntrusted;\n"
        "      documentData.yjNoAttachments = !!pageInfo.yjNoAttachments;\n",
    )
    # 所有要複製的字典與串流字典都經過這裡；先拿掉再往下走。
    replace(
        editor,
        "    if (dict) {\n"
        "      for (const [key, rawObj] of dict.getRawEntries()) {\n",
        "    if (dict) {\n"
        "      if (this.currentDocument.yjUntrusted) {\n"
        "        stripActive(dict, xref);\n"
        "      }\n"
        "      for (const [key, rawObj] of dict.getRawEntries()) {\n",
    )
    # 附檔註記連同它的彈出框不列入頁面。
    replace(
        editor,
        "        xref.fetchIfRefAsync(annotationRef).then(async annotationDict => {\n",
        "        xref.fetchIfRefAsync(annotationRef).then(async annotationDict => {\n"
        "          if (pageData.documentData.yjUntrusted) {\n"
        '            const parent = isName(annotationDict.get("Subtype"), "Popup")\n'
        '              ? annotationDict.get("Parent")\n'
        "              : annotationDict;\n"
        '            if (parent && isName(parent.get("Subtype"), "FileAttachment")) {\n'
        "              return;\n"
        "            }\n"
        "          }\n",
    )
    # 書籤的動作、欄位計算順序、文件附檔（匯出選取頁不帶附檔）。
    replace(
        editor,
        "    if (actionDict instanceof Dict) {\n"
        "      this.currentDocument = documentData;\n",
        "    if (\n"
        "      actionDict instanceof Dict &&\n"
        "      (!documentData.yjUntrusted ||\n"
        "        isSafeAction(actionDict, documentData.document.xref))\n"
        "    ) {\n"
        "      this.currentDocument = documentData;\n",
    )
    replace(
        editor,
        '      const co = documentData.acroForm?.get("CO") || null;\n',
        '      const co =\n'
        '        (!documentData.yjUntrusted && documentData.acroForm?.get("CO")) || null;\n',
    )
    replace(
        editor,
        "      if (!docEmbeddedFiles?.size) {\n",
        "      if (\n"
        "        !docEmbeddedFiles?.size ||\n"
        "        documentData.yjUntrusted ||\n"
        "        documentData.yjNoAttachments\n"
        "      ) {\n",
    )


def patch_photo(src):
    """檢視器的「插入頁面／開啟」按鈕、照片面板與空白檢視器（點工具列圖示開的、沒有網址的 viewer.html）。"""
    web = src / "web"
    for name in ("pdfstamp_photo.js", "scan_core.js", "edge_detect.js"):
        text = (HERE / "ext" / name).read_text(encoding="utf-8")
        # 照片只留在記憶體：這些檔不得有網路請求或 console 輸出（併進 viewer.mjs 之後就分不出來了）。
        if re.search(r"https?://(?!www\.w3\.org/2000/svg)|\bfetch\(|XMLHttpRequest|WebSocket|sendBeacon|console\.", text):
            sys.exit(f"patch 失敗：ext/{name} 不得有網路請求或 console 輸出的寫法")
        shutil.copy(HERE / "ext" / name, web / name)
    shutil.copy(HERE / "assets/pdfstamp-photo.svg", web / "images/pdfstamp-photo.svg")
    css = web / "viewer.css"
    css.write_text(css.read_text(encoding="utf-8") + "\n" + (HERE / "ext/pdfstamp_photo.css").read_text(encoding="utf-8"),
                   encoding="utf-8")
    replace(
        web / "viewer.html",
        '                <div id="editorModeSeparator" class="verticalToolbarSeparator"></div>\n',
        '                <div id="editorModeSeparator" class="verticalToolbarSeparator"></div>\n\n'
        '                <button id="pdfstampPhoto" class="toolbarButton" type="button" tabindex="0">\n'
        "                  <span></span>\n"
        "                </button>\n",
    )
    app = web / "app.js"
    replace(
        app,
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { pdfStampBindPhoto } from "./pdfstamp_photo.js";\n',
    )
    replace(app, "    this.bindEvents();\n",
            '    this.bindEvents();\n    pdfStampBindPhoto(this, !AppOptions.get("defaultUrl"));\n')
    # 空白檢視器按 ⌘S：沒有東西可存（上游會下載一個空的 document.pdf）。
    replace(
        app,
        "    this.pdfViewer._layerProperties.annotationEditorUIManager?.endCurrentEditing();\n\n"
        "    // In the Firefox case",
        "    if (!this.pdfLoadingTask) {\n      return;\n    }\n"
        "    this.pdfViewer._layerProperties.annotationEditorUIManager?.endCurrentEditing();\n\n"
        "    // In the Firefox case",
    )
    # file: 文件加了照片頁後，存檔被取消時仍要算未存（成功時由 pdfstamp_save.js 清掉）。
    replace(
        app,
        "      delete this._mergedDocumentNeedsSaving;\n",
        '      if (!this._downloadUrl.startsWith("file:")) {\n'
        "        delete this._mergedDocumentNeedsSaving;\n"
        "      }\n",
    )
    chromecom = web / "chromecom.js"
    # 沒有網址（空白檢視器）：不改寫網址（改成 "/" 後重新整理會壞），也不開檔。
    replace(
        chromecom,
        '  history.replaceState(history.state, "", humanReadableUrl);\n',
        '  if (defaultUrl) {\n    history.replaceState(history.state, "", humanReadableUrl);\n  }\n',
    )
    replace(
        chromecom,
        "  initPassiveLoading() {\n",
        "  initPassiveLoading() {\n"
        '    if (!AppOptions.get("defaultUrl")) {\n'
        '      viewerApp.setTitle(chrome.i18n.getMessage("scanLink"));\n'
        "      return;\n"
        "    }\n",
    )


def patch_ui(src):
    """內容從毛玻璃工具列下方通過（捲動、跳頁、縮放都扣掉工具列高度）、簽章 sheet、窄視窗的「更多」選單、主題跟隨系統。"""
    web = src / "web"
    # 主題預設跟隨系統；使用者自己設過的值存在 storage，不受影響。
    replace(
        web / "app_options.js",
        '    "viewerCssTheme",\n    {\n      /** @type {number} */\n'
        '      value: typeof PDFJSDev !== "undefined" && PDFJSDev.test("CHROME") ? 2 : 0,\n',
        '    "viewerCssTheme",\n    {\n      /** @type {number} */\n      value: 0,\n',
    )
    # #viewerContainer 頂到上緣，用 scroll-padding-top（viewer_theme.css）讓出工具列；上游用容器高度與
    # scrollTop 算位置的地方都要扣掉它。升級 pdf.js 時要重驗。
    utils = web / "ui_utils.js"
    replace(
        utils,
        "  parent.scrollTop = offsetY;\n",
        "  parent.scrollTop =\n"
        "    offsetY - (parseFloat(getComputedStyle(parent).scrollPaddingTop) || 0);\n",
    )
    replace(
        utils,
        "  const top = scrollEl.scrollTop,\n    bottom = top + scrollEl.clientHeight;\n",
        "  const inset = parseFloat(getComputedStyle(scrollEl).scrollPaddingTop) || 0;\n"
        "  const top = scrollEl.scrollTop + inset,\n"
        "    bottom = scrollEl.scrollTop + scrollEl.clientHeight;\n",
    )
    viewer = web / "pdf_viewer.js"
    replace(
        viewer,
        "  #scrollIntoView(pageView, pageSpot = null) {\n",
        "  get #topInset() {\n"
        "    return parseFloat(getComputedStyle(this.container).scrollPaddingTop) || 0;\n"
        "  }\n\n"
        "  #scrollIntoView(pageView, pageSpot = null) {\n",
    )
    replace(
        viewer,
        "      const pageWidthScale =\n",
        "      if (!this.isInPresentationMode) {\n"
        "        vPadding += this.#topInset;\n"
        "      }\n"
        "      const pageWidthScale =\n",
    )
    replace(
        viewer,
        "          (this.container.clientHeight - vPadding) /\n          height /\n",
        "          (this.container.clientHeight - vPadding - this.#topInset) /\n          height /\n",
    )
    replace(
        viewer,
        "          (this.container.clientHeight -\n            Math.abs(boundingRect[1][1] - boundingRect[0][1])) /\n",
        "          (this.container.clientHeight -\n            this.#topInset -\n"
        "            Math.abs(boundingRect[1][1] - boundingRect[0][1])) /\n",
    )
    replace(
        viewer,
        "      container.scrollTop - firstPage.y\n",
        "      container.scrollTop + this.#topInset - firstPage.y\n",
    )
    replace(
        viewer,
        "      this.container.offsetTop,\n      this.container.offsetLeft,\n",
        "      this.container.offsetTop + this.#topInset,\n      this.container.offsetLeft,\n",
    )
    # --viewer-container-height 上游指工具列下方的可視高度（縮圖窗格、選單的高度都用它）。容器頂到上緣後
    # clientHeight 多出工具列那一段，窗格超出視窗，整頁可捲、工具列被捲走：寫入時扣掉。
    replace(
        viewer,
        '      docStyle.setProperty("--viewer-container-height", `${height}px`);\n',
        "      docStyle.setProperty(\n"
        '        "--viewer-container-height",\n'
        "        `${height - this.#topInset}px`\n"
        "      );\n",
    )
    # 超過一頁預設開頁面縮圖窗格。選項「開啟時的側欄」、PDF 的 PageMode、上次留著的窗格照上游；
    # _yjKeepSidebar（pdfstamp_photo.js 插入頁面時設）＝原本就多頁，窗格開合維持使用者的現狀。
    replace(
        web / "app.js",
        "            sidebarView = apiPageModeToSidebarView(pageMode);\n          }\n",
        "            sidebarView = apiPageModeToSidebarView(pageMode);\n          }\n"
        "          if (\n"
        "            pdfDocument.numPages > 1 &&\n"
        "            !this._yjKeepSidebar &&\n"
        '            AppOptions.get("sidebarViewOnLoad") === SidebarView.UNKNOWN &&\n'
        '            (!pageMode || pageMode === "UseNone") &&\n'
        "            (sidebarView === SidebarView.UNKNOWN ||\n"
        "              sidebarView === SidebarView.NONE)\n"
        "          ) {\n"
        "            sidebarView = SidebarView.THUMBS;\n"
        "          }\n"
        "          delete this._yjKeepSidebar;\n",
    )
    # 簽章 sheet 與窄視窗選單。
    shutil.copy(HERE / "ext/yinji_ui.js", web / "yinji_ui.js")
    shutil.copy(HERE / "assets/pdfstamp-lock.svg", web / "images/pdfstamp-lock.svg")
    replace(
        web / "viewer.html",
        '                    <div id="secondaryToolbarButtonContainer" class="menuContainer">\n',
        '                    <div id="secondaryToolbarButtonContainer" class="menuContainer">\n'
        '                      <div id="pdfstampNarrow">\n'
        '                        <div id="pdfstampNarrowPages">\n'
        + "".join(
            f'                          <button id="pdfstamp{name.title()}" class="toolbarButton labeled" type="button" tabindex="0" data-l10n-id="pdfjs-{name}-button">\n'
            f'                            <span data-l10n-id="pdfjs-{name}-button-label"></span>\n'
            "                          </button>\n"
            for name in ("previous", "next")
        )
        + "                        </div>\n"
        '                        <label id="pdfstampNarrowZoom"><span></span><select id="pdfstampScaleSelect"></select></label>\n'
        '                        <div class="horizontalToolbarSeparator"></div>\n'
        "                      </div>\n",
    )
    app = web / "app.js"
    replace(
        app,
        'import { pdfStampSave } from "./pdfstamp_save.js";\n',
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { pdfStampBindUI } from "./yinji_ui.js";\n',
    )
    replace(app, "    this.bindEvents();\n", "    this.bindEvents();\n    pdfStampBindUI(this);\n")


# ext/viewer_theme.css 依賴的元素 id：上游改名或拿掉時，--check-dist 要擋下。
THEME_IDS = (
    "toolbarContainer", "toolbarViewer", "toolbarViewerLeft", "toolbarViewerMiddle", "toolbarViewerRight",
    "viewsManagerToggleButton", "viewFindButton", "pageNumber", "numPages", "scaleSelectContainer", "pdfstampPhoto", "editorModeButtons", "secondaryToolbarToggleButton", "secondaryToolbar", "passwordDialog", "passwordSubmit",
    "password", "viewerContainer", "mainContainer", "editorSignatureButton", "editorSignatureParamsToolbar",
    "addSignatureDoorHanger", "editorSignatureAddSignature", "addSignatureDialog", "printButton", "downloadButton", "scaleSelect",
)


def patch_theme(src):
    """檢視器外觀（只覆寫樣式，不動 HTML）。"""
    css = src / "web/viewer.css"
    css.write_text(css.read_text(encoding="utf-8") + "\n" + (HERE / "ext/viewer_theme.css").read_text(encoding="utf-8"),
                   encoding="utf-8")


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
        'import { pdfStampSave } from "./pdfstamp_save.js";\n'
        'import { confirmPages, pagesKey } from "./pdfstamp_save.js";\n',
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
        "        this._pdfStampSavedHash !== undefined ||\n"
        '        (this._mergedDocumentNeedsSaving && this._downloadUrl.startsWith("file:")) ||\n'
        '        (this.pdfThumbnailViewer?.hasStructuralChanges() && this._downloadUrl.startsWith("file:"))\n',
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
        "        pagesKey(this.pdfDocument) !== (this._yjSavedPages ?? \"\")\n"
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
        "    delete this._yjSavedPages;\n"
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
    patch_pages(src)
    patch_page_forms(src)
    patch_layers(src)
    patch_prune(src)
    patch_signature(src)
    patch_signature_storage(src)
    patch_menus(src)
    patch_photo(src)
    patch_redact(src)
    patch_shrink(src)
    patch_cjk_appearance(src)
    patch_untrusted_insert(src)
    patch_theme(src)
    patch_ui(src)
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
        '          <h1><span data-i18n="optionsTitle"></span> <small id="yinji-version" class="yj-version"></small></h1>\n'
        '          <p class="yj-sub" data-i18n="autoSaveNote"></p>\n'
        "        </div>\n"
        "      </header>\n"
        '      <section class="yj-section">\n'
        '        <a class="yj-button" href="../content/web/viewer.html" target="_blank" data-i18n="scanLink"></a>\n'
        "      </section>\n"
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
    # 工具列圖示：點一下開空白檢視器（pdfstamp_background.js）。圖示沿用 manifest 的 icons，不加任何權限。
    replace(manifest, '"manifest_version": 3,\n', '"manifest_version": 3,\n  "action": { "default_title": "__MSG_scanLink__" },\n')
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
    """選項頁：版面檔、禁用寫法與 e2e 契約的元素都在。"""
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
    if manifest.get("action") != {"default_title": "__MSG_scanLink__"}:
        errors.append(f"manifest 的 action 不是預期值（只開檢視器、沒有彈出視窗）：{manifest.get('action')}")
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
    if schema.get("properties", {}).get("viewerCssTheme", {}).get("default") != 0:
        errors.append("preferences_schema.json 的 viewerCssTheme 預設不是 0（跟隨系統）")
    if "enableScripting" in schema.get("properties", {}):
        errors.append("preferences_schema.json 仍有 enableScripting（使用者可從選項頁開啟 JavaScript）")
    viewer_js = (dist / "content/web/viewer.mjs").read_text(encoding="utf-8")
    if "scrollPaddingTop" not in viewer_js:
        errors.append("viewer.mjs 捲動沒有扣掉工具列高度")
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
    for ident in THEME_IDS:
        if f'id="{ident}"' not in viewer_html:
            errors.append(f"viewer.html 缺外觀樣式依賴的 id={ident}")
    # 「插入頁面／開啟」：按鈕與程式在檢視器、選項頁與工具列圖示指到檢視器、舊的輸入頁面已移除。
    if 'id="pdfstampPhoto"' not in viewer_html or "pdfStampBindPhoto" not in viewer_js:
        errors.append("檢視器缺「插入頁面」按鈕或程式")
    if "function detectCorners(" not in viewer_js:
        errors.append("viewer.mjs 缺自動抓邊（ext/edge_detect.js）")
    if 'href="../content/web/viewer.html"' not in (dist / "options/options.html").read_text(encoding="utf-8"):
        errors.append("options.html 缺開啟檢視器的入口")
    if 'getURL("content/web/viewer.html")' not in (dist / "pdfstamp_background.js").read_text(encoding="utf-8"):
        errors.append("工具列圖示沒有指到檢視器")
    for name in ("scan.html", "scan.css", "scan.js"):
        if (dist / "options" / name).exists():
            errors.append(f"dist 不得有 options/{name}")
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
