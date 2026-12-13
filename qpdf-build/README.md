# 自編 qpdf WebAssembly（上架閘門）

把 qpdf 12.4.3 用 Emscripten 7.0.4 編成 `qpdf.js`／`qpdf.wasm`，取代舊的 npm `@neslinesli93/qpdf-wasm` 0.3.1（qpdf 12.2.0）。產物放在 `../vendor/qpdf/`，`../build.sh` 打包時先比對 `EXPECTED.sha256` 再放進 dist。

## 釘住的輸入

| 項目 | 版本 | 釘住方式 |
|---|---|---|
| 基底映像 | `docker.io/emscripten/emsdk` 7.0.4 | Containerfile 的 `@sha256:b464d7eb…`（多架構索引 digest） |
| qpdf 原始碼 | 12.4.3（2026-12-05，Jay Berkenbilt 簽署） | `SOURCES.sha256` 的 sha256＋gpg 簽章（指紋 `C2C96B10…2C7E`） |
| zlib | 1.4 | sha256＋gpg 簽章（Mark Adler，`5ED46A67…AFBA`） |
| libjpeg-turbo | 3.2.1 | sha256＋gpg 簽章（`0338C8D8…F434`） |

## 重建

    ./build.sh                 # 下載並驗證原始碼 → podman build（--no-cache、--network=none）→ 比對 EXPECTED.sha256 → 寫入 ../vendor/qpdf/
    ./build.sh --update        # 只在刻意升級 qpdf／emsdk 之後用：改寫 EXPECTED.sha256
    node smoke-test.mjs ../vendor/qpdf ../fixtures/qpdf-warning-offset0.pdf   # 冒煙：壓平＋AES-256 加密＋--json 讀回

`build.sh` 先在容器外由 `fetch.sh` 下載並驗證（sha256、gpg 簽章，用拋棄式 GNUPGHOME），原始碼以 `COPY` 進映像，映像內建置不連網。暫存放在 `$YINJI_SCRATCH/yinji-qpdf-work.*`（預設 repo 內 `.scratch/`），結束時自動清掉，映像也會移除（基底映像留在 podman 儲存空間，可 `podman rmi` 後再拉）。

## 建置內容

`build-inner.sh`：zlib → libjpeg-turbo（靜態、無 SIMD）→ qpdf `libqpdf` 靜態庫（原生加密提供者，沒有 OpenSSL）→ `em++` 連結 `libqpdf.a` 與 `qpdf/qpdf.cc`。旗標 `-Oz -flto -fvisibility=hidden -fexceptions -DNDEBUG`，`--closure 1`，`MODULARIZE=1`，`EXPORTED_RUNTIME_METHODS=callMain,FS`。`post.js` 固定 `FS.writeFile／readFile／unlink` 的屬性名稱（closure 會改名）。固定 `SOURCE_DATE_EPOCH`、`-ffile-prefix-map`，所以兩次建置雜湊相同。

與擴充功能的介面不變：Worker 內 `importScripts("qpdf.js")` 取得全域 `Module`，`await Module({ locateFile, noInitialRun: true })`，`FS.writeFile`／`callMain`／`FS.readFile`；`console` 在呼叫 `Module()` 前換成空函式的靜音方式維持（`ext/qpdf_worker.js`）。
