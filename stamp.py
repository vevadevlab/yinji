#!/usr/bin/env python3
"""幫打包結果蓋上這次的版本號。用法：stamp.py <dist 目錄>

瀏覽器重開後不會自己換掉已快取的背景程式（service worker）：版本號要變，
背景程式的檔名也要跟著變，更新才會生效。
"""

import datetime
import json
import sys
from pathlib import Path


def stamp(folder, now=None):
    folder = Path(folder)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    days = (now.date() - datetime.date(2026, 1, 1)).days
    base = ".".join(manifest["version"].split(".")[:2])
    manifest["version"] = f"{base}.{days}.{now.hour * 60 + now.minute}"
    worker = f"background-{manifest['version']}.js"
    (folder / manifest["background"]["service_worker"]).rename(folder / worker)
    manifest["background"]["service_worker"] = worker
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest["version"]


if __name__ == "__main__":
    print("版本：" + stamp(sys.argv[1]))
