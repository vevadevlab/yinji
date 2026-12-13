#!/usr/bin/env bash
# 在容器內執行（見 Containerfile）：zlib → libjpeg-turbo → qpdf 靜態庫 → 連結成 qpdf.js／qpdf.wasm，輸出到 /build/dist。
set -euo pipefail
cd /build
grep -v '^#' SOURCES.sha256 | (cd src && sha256sum -c -)
export SOURCE_DATE_EPOCH=1764547200   # 2025-12-01，固定時間戳
OUT=/build/out
mkdir -p "$OUT" lib dist
for t in qpdf-12.4.3 zlib-1.4 libjpeg-turbo-3.2.1; do tar xzf "src/$t.tar.gz" -C lib; done

FLAGS="-Oz -flto -fvisibility=hidden -fexceptions -DNDEBUG -ffile-prefix-map=/build=."
export CFLAGS="$FLAGS" CXXFLAGS="$FLAGS" LDFLAGS="-fexceptions"

( cd lib/zlib-1.4
  emconfigure ./configure --prefix="$OUT" --static
  emmake make -j"$(nproc)" install )

( cd lib/libjpeg-turbo-3.2.1
  emcmake cmake -S . -B b -DCMAKE_INSTALL_PREFIX="$OUT" \
    -DENABLE_SHARED=OFF -DENABLE_STATIC=ON -DWITH_SIMD=OFF -DWITH_TURBOJPEG=OFF \
    -DWITH_JPEG8=OFF -DWITH_JAVA=OFF -DWITH_TOOLS=OFF -DWITH_TESTS=OFF
  cmake --build b -j"$(nproc)"
  cmake --install b )

( cd lib/qpdf-12.4.3
  emcmake cmake -S . -B b -DCMAKE_PREFIX_PATH="$OUT" \
    -DZLIB_H_PATH="$OUT/include" -DZLIB_LIB_PATH="$OUT/lib/libz.a" \
    -DLIBJPEG_H_PATH="$OUT/include" -DLIBJPEG_LIB_PATH="$OUT/lib/libjpeg.a" \
    -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON -DUSE_IMPLICIT_CRYPTO=OFF -DREQUIRE_CRYPTO_NATIVE=ON \
    -DRANDOM_DEVICE=/dev/random -DBUILD_DOC=OFF -DINSTALL_MANUAL=OFF -DINSTALL_EXAMPLES=OFF
  cmake --build b -j"$(nproc)" --target libqpdf )

# 最後連結：只放 libqpdf、qpdf 命令列 main、zlib、jpeg。
em++ $CFLAGS $LDFLAGS -L"$OUT/lib" -I"$OUT/include" -Ilib/qpdf-12.4.3/include \
  --closure 1 --pre-js pre.js --post-js post.js \
  -s WASM_BIGINT=1 -s ALLOW_MEMORY_GROWTH=1 \
  -s EXPORTED_RUNTIME_METHODS='["callMain","FS"]' \
  -s INCOMING_MODULE_JS_API='["noInitialRun","noFSInit","locateFile","preRun"]' \
  -s NO_DISABLE_EXCEPTION_CATCHING=1 -s MODULARIZE=1 -s FORCE_FILESYSTEM=1 \
  -o dist/qpdf.js \
  lib/qpdf-12.4.3/b/libqpdf/libqpdf.a lib/qpdf-12.4.3/qpdf/qpdf.cc \
  -lz -ljpeg
ls -l dist
