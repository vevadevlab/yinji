#!/usr/bin/env bash
# 從 dist/ 產生上架用的 zip（store-dist/yinji-<版本>.zip），zip 裡的 manifest 拿掉 key。
# 不改 dist/：日常安裝仍靠 key 固定擴充 ID。用法：./build.sh && ./package-store.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
python3 - "$here" <<'PY'
import json
import sys
import zipfile
from pathlib import Path

here = Path(sys.argv[1])
dist = here / "dist"
if not (dist / "manifest.json").is_file():
    sys.exit("沒有 dist/，先跑 ./build.sh")
manifest = json.loads((dist / "manifest.json").read_text(encoding="utf-8"))
manifest.pop("key", None)
out = here / "store-dist" / f"yinji-{manifest['version']}.zip"
out.parent.mkdir(exist_ok=True)
tmp = out.with_suffix(".tmp")
with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(dist.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(dist).as_posix()
        if name == "manifest.json":
            archive.writestr(name, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        else:
            archive.write(path, name)
# 讀回檢查：zip 裡的 manifest 不得有 key。
with zipfile.ZipFile(tmp) as archive:
    if "key" in json.loads(archive.read("manifest.json")):
        tmp.unlink()
        sys.exit("zip 內的 manifest 仍有 key")
# 舊組織代號與舊署名不得出現在 zip 內（字串串接避免本檔自己命中）。
with zipfile.ZipFile(tmp) as archive:
    for old in ("yinji" + "-veva", "Yinji" + " Veva", "yinji" + "veva"):
        hits = [n for n in archive.namelist() if old.encode() in archive.read(n)]
        if hits:
            tmp.unlink()
            sys.exit(f"zip 含舊名稱 {old}：{hits}")
tmp.replace(out)
print(f"完成：{out}（manifest 無 key）")
PY
