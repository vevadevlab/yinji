#!/usr/bin/env bash
# 重現建置 qpdf.js／qpdf.wasm。用法：./build.sh [輸出資料夾，預設 ../vendor/qpdf]
# 1) fetch.sh 下載並驗證原始碼  2) podman build（--no-cache、--network=none）  3) 取出產物並印 sha256
# 產物與 EXPECTED.sha256 比對；不符就以非零結束（--update 才改寫 EXPECTED.sha256，只在刻意升級版本時用）。
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
update=0; [ "${1:-}" = "--update" ] && { update=1; shift; }
out=${1:-$here/../vendor/qpdf}
work=$(mktemp -d "${YINJI_SCRATCH:-$here/../.scratch}/yinji-qpdf-work.XXXXXX")
tag=yinji-qpdf:build-$$
cid=""
cleanup() { [ -n "$cid" ] && podman rm "$cid" >/dev/null 2>&1 || true; podman rmi -f "$tag" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT

"$here/fetch.sh" "$work/src"
cp "$here"/{Containerfile,SOURCES.sha256,build-inner.sh,pre.js,post.js} "$work/"
( cd "$work" && podman build --no-cache --network=none -t "$tag" . )
cid=$(podman create --network=none "$tag")
mkdir -p "$work/dist"
for f in qpdf.js qpdf.wasm; do podman cp "$cid:/build/dist/$f" "$work/dist/$f"; done
( cd "$work/dist" && sha256sum qpdf.js qpdf.wasm | tee "$work/hashes" && ls -l qpdf.js qpdf.wasm )
if [ "$update" = 1 ]; then
  cp "$work/hashes" "$here/EXPECTED.sha256"
elif ! diff -u "$here/EXPECTED.sha256" "$work/hashes"; then
  echo "產物雜湊與 EXPECTED.sha256 不同（不可重現，或刻意升級後尚未 --update）" >&2; exit 1
fi
mkdir -p "$out"
cp "$work/dist/qpdf.js" "$work/dist/qpdf.wasm" "$out/"
echo "已寫入 $out/qpdf.js 與 qpdf.wasm"
