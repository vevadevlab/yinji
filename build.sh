#!/usr/bin/env bash
# 在 podman 容器內打包擴充功能到 dist/。用法：./build.sh [PDF.js 原始碼快取目錄]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# 暫存目錄：環境變數 YINJI_SCRATCH 可改，預設 repo 內的 .scratch/（已列入 .gitignore）。
scratch=${YINJI_SCRATCH:-$here/.scratch}
mkdir -p "$scratch"
src=${1:-$scratch/pdfjs-src}
# 上游版本與打包用映像（升級步驟見 README「建置」）。
PDFJS_TAG=v6.5.438
PDFJS_COMMIT=0a4153349dc473ba950fc17941c5ca7eda43c1de
NODE_IMAGE=docker.io/library/node:26-bookworm@sha256:b355f0cc26c413eda7a4e04be3d14a992b5aa37ee2a5d772f626f01f77c47255
# 快取沒有就抓；有就重用。commit 不符或檔案被改過就失敗。
[ -e "$src" ] || git clone --depth 1 --branch "$PDFJS_TAG" https://github.com/mozilla/pdf.js "$src"
head=$(git -C "$src" rev-parse HEAD)
dirty=$(git -C "$src" status --porcelain)
if [ "$head" != "$PDFJS_COMMIT" ] || [ -n "$dirty" ]; then
  echo "PDF.js 原始碼不符：$src 的 HEAD 是 $head（應為 $PDFJS_COMMIT，且沒有未提交的修改）" >&2
  exit 1
fi
work=$(mktemp -d "$scratch/yinji-build.XXXXXX")
trap 'rm -rf "$work"' EXIT

cp -a "$src/." "$work/"
python3 "$here/patch.py" "$work" "$here/ext-pubkey.b64"
timeout 30m podman run --rm -v "$work:/src:Z" -w /src "$NODE_IMAGE" \
  bash -c 'git config --global --add safe.directory /src && npm ci && npx gulp chromium'

# 加密另存的引擎：自編 qpdf 12.4.3（qpdf-build/，可重現建置）。gulp 不會複製 .wasm，所以在 gulp 之後才放進 dist。
# 放進 dist 前先比對雜湊：vendor/qpdf 的檔案必須就是 qpdf-build/EXPECTED.sha256 登記的那一份。
( cd "$here/vendor/qpdf" && sha256sum -c "$here/qpdf-build/EXPECTED.sha256" )
# 全部組好、檢查通過之後才換掉 dist，失敗時舊的 dist 不受影響。
stage="$work/stage"
cp -a "$work/build/chromium" "$stage"
cp -a "$here/_locales" "$stage/_locales"  # gulp 不會帶 json
web="$stage/content/web"
cp "$here/vendor/qpdf/qpdf.js" "$here/vendor/qpdf/qpdf.wasm" "$here/ext/qpdf_worker.js" "$web/"
# PDF 內嵌 JavaScript 已關閉（patch.py）：連同沙盒執行檔一併不隨附（QuickJS），--check-dist 會確認它們不存在。
rm -f "$stage/content/build/pdf.sandbox.mjs" "$web/wasm/quickjs-eval.js" "$web/wasm/quickjs-eval.wasm" \
  "$web/wasm/LICENSE_QUICKJS" "$web/wasm/LICENSE_PDFJS_QUICKJS"
mkdir -p "$stage/licenses"
cp "$here"/vendor/licenses/* "$stage/licenses/"
cp "$here/THIRD_PARTY_NOTICES" "$here/NOTICE" "$here/NOTICE-MODIFICATIONS.txt" "$here/LICENSE" "$stage/"  # LICENSE：Apache-2.0 全文＋Yinji 版權行（取代 PDF.js 原樣的那份，內容同一份條款；PDF.js 版權聲明在 THIRD_PARTY_NOTICES）
python3 - "$stage" <<'PY'
import json, sys
csp = json.load(open(sys.argv[1] + "/manifest.json"))["content_security_policy"]["extension_pages"]
sys.exit(0 if "'wasm-unsafe-eval'" in csp else "dist manifest 的 CSP 缺 wasm-unsafe-eval")
PY
python3 "$here/stamp.py" "$stage"
# 建置後檢查：無 telemetry／alarms、PDF JavaScript 關閉、權限與主機範圍在審查清單內（失敗則中止，dist 不動）。
python3 "$here/patch.py" --check-dist "$stage"
rm -rf "$here/dist"
mv "$stage" "$here/dist"
echo "完成：$here/dist"
