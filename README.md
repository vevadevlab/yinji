<p align="center"><img src="assets/icons/icon128.png" width="96" height="96" alt="印記 Yinji 圖示"></p>

<h1 align="center">印記 Yinji</h1>

<p align="center"><strong>PDF 蓋章、簽名，加密另存。全程在你的電腦上完成。</strong></p>

<p align="center">繁體中文 · <a href="README.en.md">English</a> · <a href="https://yinji.veva.dev/">官網</a> · <a href="https://yinji.veva.dev/privacy">隱私政策</a></p>

印記是 Chromium 系瀏覽器（Chrome、Edge、Helium 等）的擴充功能。在瀏覽器裡開啟 PDF，蓋上公司章或簽名，直接存回原檔；要交給對方時，按一下就另存成「可以列印、不能複製與編輯」的 AES-256 加密檔。不必印出來蓋章再掃描，也不必把檔案上傳到任何網站。免費，開放原始碼（Apache-2.0）。

> ### 💛 支持印記
>
> 印記免費、沒有廣告，原始碼全部公開。如果它幫你省下了時間，而你也願意贊助，對我們是很大的鼓勵。贊助完全自由，不贊助也能使用全部功能。謝謝你。
>
> **[☕ 在 Ko-fi 請我們喝杯咖啡](https://ko-fi.com/vevadev)**

![印記的檢視器：一份虛構的報價單，已蓋上示範公司章與簽名](assets/store/screenshot-zh-TW-1.png)

## 三個步驟

| 1. 蓋章 | 2. 加密另存 | 3. 對方只能看和印 |
|---|---|---|
| ![「加入簽章」視窗的圖片分頁，正在加入一枚示範公司章](assets/store/screenshot-zh-TW-2.png) | ![選「每次加密時輸入」時跳出的開啟密碼視窗](assets/store/screenshot-zh-TW-4.png) | ![加密檔的「文件內容」：已加密，只允許列印](assets/store/screenshot-zh-TW-5.png) |
| 在瀏覽器開啟 PDF，加入印章或簽名，拖到要蓋的位置並調整大小。 | 按「加密另存」，章壓平進頁面、成為頁面內容的一部分，存成 AES-256 加密檔，檔名自動加上 `-Yinji`。 | 新檔案可以列印，閱讀軟體會擋下複製與編輯。在「文件內容」看得到加密與各項權限。 |

## 為什麼用印記

**檔案不離開你的電腦。** 蓋章、壓平、加密都在本機完成，PDF 不會上傳到任何伺服器。沒有帳號、沒有遙測、沒有廣告；擴充功能不連線到我們或任何第三方的伺服器，網頁上的 PDF 只向原網站下載。合約、報價單這類不想交給別人的文件，不必為了蓋一個章而上傳到線上工具。

**加密另存時，章會壓平進頁面。** 以「加密另存」輸出時，章會壓平進頁面，成為頁面內容的一部分，不再是可以移動或刪除的物件。一般存回原檔（Ctrl+S，Mac 為 ⌘S）不壓平，章仍是 PDF 裡的註解物件。

**先驗證，才寫檔。** 加密後印記會把結果讀回來檢查：加密方式、權限、頁數、密碼是否如設定；全部通過才寫進你選的檔案。

**出錯也不弄丟原檔。** 存檔或加密中途失敗時，印記會把原本的內容寫回去；選到別的檔名則刪掉空檔。萬一寫不回去或刪不掉，會明確告訴你是哪個檔案。

**結果看得到。** 開啟任何一份 PDF，在「文件內容」就能看到它有沒有加密、要不要開啟密碼、各項權限，以及有沒有數位簽章。

**看得到原始碼，也能自己重建。** 檢視器是 Mozilla 開源的 PDF.js，加密引擎是開源的 qpdf；兩者的原始碼版本都釘住並在建置時核對，建置後還會自動檢查權限清單、確認沒有遙測、PDF 內嵌的 JavaScript 固定關閉。

| 常見做法 | 用印記 |
|---|---|
| 印出來、蓋章、掃描、再寄出 | 在瀏覽器裡蓋章，按存檔就存回原檔 |
| 把檔案上傳到線上蓋章或加密網站 | 全部在本機處理，檔案不經過任何伺服器 |
| 蓋完章的 PDF，對方還能把章移走或改內容 | 加密另存時章壓平進頁面，存成只允許列印的加密檔 |
| 加密完不確定到底鎖了什麼 | 「文件內容」列出加密、開啟密碼與各項權限 |

## 功能

- **三種簽章方式**：打字、手繪，或用圖片當章。圖片章保留原色與透明背景，可拖移、縮放；打字與手繪是黑色。常用的章與簽名可以存起來（最多 5 枚，太大的圖片章會自動縮小），下次直接選用。
- **存回原檔**：本機的 PDF 按 Ctrl+S（Mac 為 ⌘S），在系統存檔視窗選原檔並確認取代，就存回原檔；存到別處時會提醒原檔沒有改到。
- **加密另存**：AES-256 加密、可列印、不可複製與編輯、章壓平，檔名加 `-Yinji`。原檔不動，除非你在存檔視窗選了原檔並確認取代。
- **開啟密碼三選一**：不設（預設，收件人直接開啟）、每次加密時輸入、固定一組。
- **擁有者密碼（選填）**：日後要解除權限限制時使用；沒填就每次隨機產生、不保存。
- **網頁與本機的 PDF 都能開**。
- **介面三種語言**：繁體中文、英文、日文，跟著瀏覽器介面語言。
- **淺色與深色**：選項頁跟隨系統；檢視器預設深色，可在選項頁改成淺色或跟隨系統。

### 請先知道

印記把做得到與做不到的事講清楚：

- 權限鎖定不是保密。沒有設開啟密碼（預設）時，拿到檔案的人都能打開；要擋住不該看的人，請設開啟密碼。
- 「不可複製編輯」靠閱讀軟體遵守，主流閱讀軟體都會遵守，但這不是 DRM。
- 每次輸入的開啟密碼不會保存，忘記就打不開那份檔案。
- 沒有設定擁有者密碼時，該份加密檔的權限限制日後無法解除，請保留未加密的蓋章原檔。
- 「文件內容」只顯示有沒有數位簽章，不驗證簽章效力；印記的蓋章是圖片或筆跡，不是數位簽章。

## 安裝

**[從 Chrome 線上應用程式商店安裝](https://chromewebstore.google.com/detail/yinji-pdf-stamp-sign-encr/ngapdfbbpinjdlehcedhpdpaaladamdl)**

安裝後，到印記的詳細資料開啟「允許存取檔案網址」，才能開啟本機的 PDF。

想自己檢查或重建的話，也可以從原始碼建置後載入（需要 Linux 或有 podman 的環境）：

1. 取得原始碼後執行 `./build.sh`，產生 `dist/`。
2. 在瀏覽器開 `chrome://extensions`，開啟「開發人員模式」，按「載入未封裝項目」，選 `dist/`。
3. 到印記的詳細資料，開啟「允許存取檔案網址」（開本機 PDF 需要）。

需要 Chromium 103 以上的瀏覽器。建置細節見下方「從原始碼建置」。

## 隱私與權限

- 不蒐集、不傳送任何資料；沒有帳號、沒有遙測、沒有廣告、沒有遠端程式碼。上游 PDF.js 的遙測模組已移除。
- PDF 內嵌的 JavaScript 固定關閉，使用者也無法開啟；沙盒執行檔不隨附。
- 固定的開啟密碼與擁有者密碼（兩者都是選用）以明文存在這台瀏覽器的本機儲存，只有擴充功能自己的頁面讀得到，不會同步到其他裝置。
- 權限只有四項，建置時會自動核對，多一項就建置失敗：

| 權限 | 用途 |
|---|---|
| `declarativeNetRequestWithHostAccess` | 把 PDF 網址轉到印記的檢視器；檢視器下載同一份 PDF 時補上原本的 Referer |
| `webRequest` | 只讀導覽請求的 Referer，讓需要來源頁的 PDF 下載得到；這項權限本身不阻擋、不修改任何請求 |
| `webNavigation` | 偵測導覽到 PDF 與導覽失敗 |
| `storage` | 在本機儲存章與簽名（`chrome.storage.local`）與選用的密碼；檢視器偏好設定隨瀏覽器的同步設定保存 |

主機範圍是 http、https 與 file：PDF 可能在任何網站或你的硬碟上，無法事先列出網域。完整說明見[隱私政策](https://yinji.veva.dev/privacy)。

## 使用

開啟本機 PDF → 蓋章 → 拖移、縮放 → Ctrl+S（Mac 為 ⌘S，或下載鈕）→ 在存檔視窗選原檔並確認取代。要給對方加密檔就按工具列的「加密另存」（小視窗在「工具」選單）；開啟密碼設成「每次加密時輸入」時，先輸入兩次密碼，再開存檔視窗。

- 確認加密有沒有成功：開啟輸出檔，「工具」選單 →「文件內容」，看加密、開啟密碼、各項權限與是否有數位簽章（只看有無，不驗證效力）。顯示的是目前開啟的那份。
- 「簽章 → 圖片」加入的章保留原色；打字、手繪簽名是黑色。
- 簽章、螢光、文字、手繪、圖片的下拉面板，點畫面其他位置就收起（編輯模式仍在）；再按一次該工具按鈕重新打開。
- 存起來的章與簽名只在這個瀏覽器裡，不會同步到其他瀏覽器或電腦；移除擴充功能會一併刪掉。寫不進去時會提示「這枚沒有存起來」，章仍會放到頁面。刪除已存的章或簽名前會先問一次。
- 換瀏覽器或電腦時，在選項頁「簽章檔」匯出，到另一邊匯入。匯入只會新增，不覆蓋、不刪除現有的；相同內容不重複加，超過 5 枚的不加，並告訴你各幾枚。匯出檔含簽章圖、沒有加密，請像印章一樣保管。
- 若你允許擴充功能在無痕視窗執行：無痕視窗看到的是同一份清單，在無痕視窗存的章也會留下。
- 瀏覽器不給擴充功能本機原檔的位置：某個資料夾的 PDF 第一次存回時，存檔視窗開在預設存檔資料夾（未指定則桌面），要自己選到原檔所在資料夾。寫完後印記會重讀原檔確認：沒改到（存到別處）會提示原檔位置，分頁仍算未存。確認存回過一次後，同資料夾的 PDF 按存檔鍵（Ctrl+S／⌘S），視窗就開在原資料夾（「加密另存」的起始位置不變）。
- 在存檔視窗確認取代的當下，瀏覽器就先清空該檔。之後若失敗，印記會把原本的內容寫回去（Ctrl+S／⌘S 與加密另存都是）；完成前不要關分頁。
- 選項頁（在擴充功能圖示上按右鍵）：預設存檔資料夾（只顯示資料夾名稱；未指定時第一次開在桌面，之後開在上次存檔的位置；已記住原資料夾的 PDF 按存檔鍵以原資料夾優先）、開啟密碼（不設／每次加密時輸入／固定一組，預設不設）、擁有者密碼（選填）、檢視 PDF 偏好（常用 8 項，其餘收在「進階」）。版面寬 600、置中，淺色與深色跟隨系統，變更會自動儲存並顯示「已儲存」。

## 加密另存的細節

（每次輸入模式先問開啟密碼）→ 開存檔視窗（檔名 `原檔名-Yinji.pdf`，原檔名過長時只截原檔名）→ `saveDocument()` → qpdf 壓平章並做 AES-256（R6）加密（權限只有列印與無障礙讀取）→ 讀回驗證（R6／AESv3、權限位、頁數、用開啟密碼或空密碼可開且不是靠擁有者密碼；有開啟密碼時再確認無密碼打不開）→ 通過才寫檔。全部在本機。

- 開啟密碼：預設不設。「每次加密時輸入」不保存；「固定一組」以明文存在 `chrome.storage.local`（僅擴充功能自己的頁面能讀）。先做 NFKC 正規化；不得等於擁有者密碼（選項頁、輸入框、按鈕三處擋下，讀回驗證是最後一道）；固定模式沒設密碼或兩者相同時，開存檔視窗前就擋下。
- 密碼對話框一定在存檔視窗之前：瀏覽器在存檔視窗確認取代時就清空檔案，之後才問的話，對話框開著時關分頁或重整，原檔會停在空檔。對話框同時擋下按鍵與剪貼事件，不讓 PDF.js 的編輯器拿去用。
- 擁有者密碼：選項頁填了就自動套用；沒填每次隨機、不保存，該份檔案的權限限制日後無法解除，請保留未加密的蓋章原檔。固定密碼存在 `chrome.storage.local`（僅擴充功能自己的頁面能讀）。
- 引擎：自編 qpdf 12.4.3 WASM（`qpdf-build/`），每次呼叫開新 Worker、有逾時。`qpdf_worker.js` 在載入 qpdf 前把 console 換成空函式，因為 qpdf 錯誤訊息會回顯含密碼的參數。
- 失敗時：選到的是別的檔名就刪掉空檔（刪不掉會告知檔名）；選到原檔就寫回原內容（寫不回去會告知可能是空檔）。取消密碼對話框或存檔視窗則什麼都不做。

失敗訊息附階段代碼與簡短原因（例如 `E4 exit-2-no-output`），不含密碼、檔名或例外訊息：

| 代碼 | 階段 | 常見原因代碼 |
|---|---|---|
| E1 | 開存檔視窗 | 例外類別名稱 |
| E2 | 讀設定／輸入密碼 | 例外類別名稱 |
| E3 | pdf.js 產生文件內容 | 例外類別名稱 |
| E4 | qpdf 壓平＋加密 | `exit-N`（qpdf 結束碼；2＝壞檔或密碼錯誤）、`-no-output` |
| E5 | 讀回驗證 | `json-exit-N`、`mismatch:<沒通過的項目>`、`no-password-open-exit-N` |
| E6 | Worker | `worker-timeout`、`worker-error`、`worker-messageerror` |
| E7 | 建立寫入串流 | `NotAllowedError` 等 |
| E8 | 寫入 | `QuotaExceededError`（磁碟滿）等 |
| E9 | 關閉寫入串流 | 例外類別名稱 |

## 從原始碼建置

固定擴充 ID（從原始碼建置的版本）：`iamkafmllgnmhcjjkpgnigeadnclgmjd`。檢視器以 Mozilla PDF.js v6.5.438 官方原始碼打包，`patch.py` 套用修改。

建置在 Linux（或有 podman 的環境）進行：`./build.sh [PDF.js 原始碼快取目錄]`（預設 `$YINJI_SCRATCH/pdfjs-src`，`YINJI_SCRATCH` 預設為 repo 內的 `.scratch/`；建置暫存也放在這裡）。快取不存在就從 GitHub 抓，HEAD 不是 `build.sh` 登記的 `PDFJS_COMMIT` 或有未提交的修改就失敗 → 套 `patch.py` → podman 內（node 映像釘 digest）`gulp chromium` → 放入 qpdf 引擎（先比對 `qpdf-build/EXPECTED.sha256`）與授權檔 → `patch.py --check-dist` 通過才換掉 `dist/`。

建好後在瀏覽器的 `chrome://extensions` 開「開發人員模式」→「載入未封裝項目」選 `dist/`，再到該擴充功能的詳細資料開「允許存取檔案網址」。每次打包 `stamp.py` 會換版本號（`6.5.<打包日>.<打包分鐘>`）與背景程式檔名；改版後把瀏覽器完全結束重開。

`--check-dist` 檢查：權限固定為 `declarativeNetRequestWithHostAccess`、`webRequest`、`webNavigation`、`storage`；主機範圍只有 http、https、file；沒有 telemetry 與 `alarms`；PDF 內嵌 JavaScript 固定關閉且沙盒執行檔不隨附；「允許存取檔案網址」提示框的字串在 en-US、zh-TW、zh-CN、ja 齊全且沒有寫死英文；`_locales` 的 en、zh_TW、ja 鍵集合、占位符一致且訊息非空。CSP 必須含 `wasm-unsafe-eval`。

圖示固定一套：原稿 `assets/icon.svg`，`assets/icons/` 的 PNG 用 `magick -background none -density 576 assets/icon.svg -resize 16x16 PNG32:assets/icons/icon16.png` 產生（16、48、128）。

### 升級 PDF.js

1. `git ls-remote https://github.com/mozilla/pdf.js 'refs/tags/<新 tag>*'` 查 commit（有 `^{}` 的那行才是 commit），改 `build.sh` 的 `PDFJS_TAG`、`PDFJS_COMMIT`。
2. 舊快取改名或刪掉（`$YINJI_SCRATCH/pdfjs-src`），跑 `./build.sh`；`patch.py` 定位字串對不上會直接失敗，照新原始碼修。
3. 改本檔與 `THIRD_PARTY_NOTICES` 的版本號，跑完整測試。

node 映像要換版時：`podman pull docker.io/library/node:26-bookworm` 後 `podman image inspect --format '{{json .RepoDigests}}' docker.io/library/node:26-bookworm`，取 `podman manifest inspect docker.io/library/node@<digest>` 顯示為 `image.index` 的那個，改 `build.sh` 的 `NODE_IMAGE`。

## 測試

端對端測試 `e2e.py`（playwright）：

    YINJI_BROWSER=<瀏覽器執行檔路徑> uv run --no-project --with playwright --with pymupdf --with pillow python e2e.py dist
    python3 check_encrypted.py    # 檢查 e2e 產生的加密檔（需要 qpdf、poppler）

- `YINJI_BROWSER` 指定瀏覽器（Edge、Chrome、Chromium、Helium 皆可）。Windows 例：`$env:YINJI_BROWSER='C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'`。
- 存檔鍵在 Windows／Linux 自動改用 Ctrl；Windows 的超長檔名情境改用 90 個中文字（路徑上限 260 字元），其他平台是 250 個 L。
- 只跑部分情境：`encrypt`（加密另存）、`access`（檔案網址權限提示框）、`source`（原檔確認），例：`python e2e.py dist encrypt`。`--serial`／`--parallel` 可強制循序或平行，`--cold-starts 40` 拉高冷啟動次數。
- 英文、日文與繁中介面各以該語言啟動瀏覽器驗一次（名稱、選項頁、檢視器選單與語言、文件內容、提示框）。
- 系統存檔視窗無法自動操作，e2e 以假的 picker 與 OPFS 代替。
- 非 macOS 沒有 macOS Quartz 產生的 PDF 那一項；若 `chrome.i18n.getUILanguage()` 與 `navigator.language` 沒有都切過去，該語言會印出「略過：…」且不計入通過或失敗。

## 已知限制

- 失敗時寫回原檔以檔名判斷：在別的資料夾選到同名檔案又失敗時，寫回的是目前開啟文件的內容。
- 是否存回原檔靠寫完後重讀比對；每個新資料夾第一次存回，存檔視窗不會自動開在原資料夾。
- 「允許存取檔案網址」未開時的提示框只補了繁體中文、簡體中文、英文與日文，其他語系顯示英文。
- 佈景主題沿用上游 Chrome 版預設（深色），可在選項頁改。
- 缺字型或結構有瑕疵的 PDF，開啟「收集錯誤資訊」時擴充功能頁會出現警告。「Service Worker（無法使用）」是閒置休眠，屬正常。

## 回報問題與建議

遇到問題或有想法，歡迎到 [Issues](https://github.com/vevadevlab/yinji/issues) 告訴我們，或寄信到 yinji@veva.dev。

回報存檔或加密失敗時，請附上訊息裡的代碼（例如 `E4 exit-2-no-output`）、瀏覽器與作業系統版本。代碼不含密碼、檔名或文件內容，可以放心貼出來；請不要附上含有機密內容的 PDF。

## 授權

印記自己新增與修改的部分：Copyright 2026 VEVA DEV，Apache License 2.0（`LICENSE`、`NOTICE`）。對上游 PDF.js 的修改說明見 `NOTICE-MODIFICATIONS.txt`；PDF.js（Apache-2.0）、qpdf（Apache-2.0）及編譯工具鏈等第三方元件保留各自授權，完整清單見 `THIRD_PARTY_NOTICES`，授權全文在 `vendor/licenses/`。

## 💛 謝謝你用印記

印記由 VEVA DEV 開發與維護，免費提供。如果它對你的工作有幫助，而你也願意贊助，對我們是很大的鼓勵，也讓我們更有動力繼續改進。贊助完全自由，不贊助也能使用全部功能；回報問題、分享給需要的人，同樣是很大的幫助。

**[☕ 在 Ko-fi 請我們喝杯咖啡](https://ko-fi.com/vevadev)**
