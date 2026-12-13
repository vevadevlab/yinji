#!/usr/bin/env python3
"""檢查 e2e 產出的加密檔（e2e-shots/enc/{none,warn,owner,fixed,prompt}.pdf）：qpdf、poppler、章已壓平。

用法：check_encrypted.py [目錄，預設 e2e-shots/enc]
none／warn／owner 免密碼可開，fixed／prompt 有開啟密碼；密碼都是 e2e.py 裡的測試假字串（開啟密碼已先經 NFKC）。
"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAVY = (28, 35, 76)
CASES = {
    "none": None,
    "warn": None,
    "owner": None,
    "fixed": "固定-Fixed密碼AB12",
    "prompt": "每次輸入-Prompt密碼XY99",
}
FIXED_OWNER = "擁有者-Owner-測試-7Hq"
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"（{detail}）" if detail else ""))


def run(*command):
    return subprocess.run(command, capture_output=True, text=True)


def navy_pixels(path, password):
    upw = ["-upw", password] if password else []
    out = subprocess.run(["pdftoppm", "-r", "144", "-f", "1", "-l", "1", *upw, str(path)], capture_output=True)
    if out.returncode:
        return -1
    tokens = out.stdout.split(b"\n", 3)
    data = tokens[3] if len(tokens) > 3 else b""
    return sum(
        abs(data[i] - NAVY[0]) < 14 and abs(data[i + 1] - NAVY[1]) < 14 and abs(data[i + 2] - NAVY[2]) < 20
        for i in range(0, len(data) - 2, 3)
    )


def main(folder):
    for name, password in CASES.items():
        path = folder / f"{name}.pdf"
        if not path.exists():
            check(f"{name}.pdf 存在", False)
            continue
        pw = [f"--password={password}"] if password else []
        shown = run("qpdf", "--show-encryption", *pw, str(path)).stdout
        check(f"{name}: qpdf R=6、AESv3", "R = 6" in shown and shown.count("AESv3") >= 3, shown.splitlines()[0] if shown else "")
        check(f"{name}: 權限＝可列印、不可複製編輯",
              "extract for any purpose: not allowed" in shown and "modify anything: not allowed" in shown
              and "print high resolution: allowed" in shown and "modify document assembly: not allowed" in shown)
        check(f"{name}: qpdf --check 通過", run("qpdf", "--check", *pw, str(path)).returncode == 0)
        bare = run("qpdf", "--show-npages", str(path))
        if password:
            check(f"{name}: 無密碼打不開", bare.returncode != 0)
            check(f"{name}: 錯誤密碼打不開", run("qpdf", "--show-npages", "--password=wrong", str(path)).returncode != 0)
        else:
            check(f"{name}: 無密碼可開", bare.returncode == 0 and bare.stdout.strip() == "1", bare.stdout.strip())
        info = run("pdfinfo", *(["-upw", password] if password else []), str(path)).stdout
        check(f"{name}: pdfinfo 頁數 1、Encrypted AES 256", "Pages:           1" in info and "AES" in info and "256" in info,
              next((line for line in info.splitlines() if line.startswith("Encrypted")), ""))
        check(f"{name}: pdfinfo 權限 print:yes copy:no change:no", "print:yes copy:no change:no" in info)
        navy = navy_pixels(path, password)
        check(f"{name}: pdftoppm 看得到章（已壓平）", navy > 500, f"navy={navy}")
        flat = run("qpdf", "--json=latest", "--json-key=pages", *pw, str(path))
        check(f"{name}: 頁面沒有殘留註解", '"/Annots"' not in flat.stdout)
    owner = run("qpdf", "--show-encryption", f"--password={FIXED_OWNER}", str(folder / "owner.pdf")).stdout
    check("owner: 擁有者密碼可解鎖", "Supplied password is owner password" in owner)
    # _locales 中英鍵一致
    zh = json.loads((HERE / "_locales/zh_TW/messages.json").read_text())
    en = json.loads((HERE / "_locales/en/messages.json").read_text())
    # 上游選項頁字典只有中文（英文用原文），所以只要求英文的鍵都有中文，且加密另存的字串兩邊都有。
    new = {k for k in zh if k.startswith(("encrypt", "warn", "ownerPw", "prompt", "openPw", "fixedPw", "errSame"))}
    check("_locales 加密另存字串中英都有", new <= set(en) and len(new) == 28 and set(en) <= set(zh),
          f"{len(new)} 項；差異 {sorted(new ^ (new & set(en)))}")
    check("擴充功能名稱與文案不含內部禁用字",
          not any(("群" + "兆") in v["message"] for v in [*zh.values(), *en.values()]))
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "e2e-shots/enc")))
