#!/usr/bin/env bash
# 下載 qpdf／zlib／libjpeg-turbo 原始碼 tarball 到指定資料夾，比對 SOURCES.sha256，並用 gpg 驗證簽章（拋棄式 GNUPGHOME）。
# 用法：fetch.sh <目的資料夾>
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dest=${1:?用法：fetch.sh <目的資料夾>}
mkdir -p "$dest"
cd "$dest"
declare -A url=(
  [qpdf-12.4.3.tar.gz]=https://github.com/qpdf/qpdf/releases/download/v12.4.3/qpdf-12.4.3.tar.gz
  [qpdf-12.4.3.tar.gz.asc]=https://github.com/qpdf/qpdf/releases/download/v12.4.3/qpdf-12.4.3.tar.gz.asc
  [zlib-1.4.tar.gz]=https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.gz
  [zlib-1.4.tar.gz.asc]=https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.gz.asc
  [libjpeg-turbo-3.2.1.tar.gz]=https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/3.2.1/libjpeg-turbo-3.2.1.tar.gz
  [libjpeg-turbo-3.2.1.tar.gz.sig]=https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/3.2.1/libjpeg-turbo-3.2.1.tar.gz.sig
)
for f in "${!url[@]}"; do [ -s "$f" ] || curl -fsSL -o "$f" "${url[$f]}"; done
grep -v '^#' "$here/SOURCES.sha256" | sha256sum -c -
# 簽章（金鑰指紋釘死；驗不過就失敗）
gnupg=$(mktemp -d); chmod 700 "$gnupg"; trap 'rm -rf "$gnupg"' EXIT
export GNUPGHOME=$gnupg
gpg --quiet --keyserver hkps://keyserver.ubuntu.com --recv-keys \
  C2C96B10011FE009E6D1DF828A75D10998012C7E \
  5ED46A6721D365587791E2AA783FCD8E58BCAFBA \
  0338C8D8D9FDA62CF9C421BD7EC2DBB6F4DBF434
check() { # <簽章檔> <資料檔> <預期指紋>
  gpg --status-fd 1 --verify "$1" "$2" 2>/dev/null | grep -q "VALIDSIG $3" || { echo "簽章驗證失敗：$2" >&2; exit 1; }
  echo "簽章 OK：$2"
}
check qpdf-12.4.3.tar.gz.asc qpdf-12.4.3.tar.gz C2C96B10011FE009E6D1DF828A75D10998012C7E
check zlib-1.4.tar.gz.asc zlib-1.4.tar.gz 5ED46A6721D365587791E2AA783FCD8E58BCAFBA
check libjpeg-turbo-3.2.1.tar.gz.sig libjpeg-turbo-3.2.1.tar.gz 0338C8D8D9FDA62CF9C421BD7EC2DBB6F4DBF434
