#!/usr/bin/env python3
"""在 Mac 上產生上架素材（由 make-assets.sh 呼叫）：商店圖示、截圖、小型宣傳圖，輸出到 out/。

只用這裡自製的虛構 PDF 與假印章；瀏覽器用全新暫存設定檔 headless 執行。
"""

import atexit
import base64
import itertools
import signal
import sys
import tempfile
import time
from pathlib import Path

import pymupdf
from PIL import Image
from playwright.sync_api import sync_playwright

import e2e

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
SIZE = {"width": 1280, "height": 800}
RED = (0.78, 0.1, 0.1)
ICON = (HERE / "icon.svg").read_text(encoding="utf-8")

TEXT = {
    "zh-TW": {
        "font": "china-t",
        "pdf": "示範報價單.pdf",
        "seal": "示範章.png",
        "seal_lines": ("示範公司", "專用章"),
        "title": "報價單（虛構範例）",
        "head": ("客戶：示範客戶", "日期：2026 年 1 月 15 日", "單號：DEMO-0001"),
        "rows": (("品項", "數量", "金額"), ("範例服務 A", "1", "12,000"),
                 ("範例服務 B", "2", "8,000"), ("合計", "", "20,000")),
        "sign": ("客戶簽名", "公司用印"),
        "typed": "王小明",
        "zoom": 1.15,
    },
    "en": {
        "font": "helv",
        "pdf": "sample-quotation.pdf",
        "seal": "sample-seal.png",
        "seal_lines": ("SAMPLE", "SEAL"),
        "title": "Quotation (fictitious sample)",
        "head": ("Customer: Demo Customer", "Date: January 15, 2026", "No.: DEMO-0001"),
        "rows": (("Item", "Qty", "Amount"), ("Sample service A", "1", "12,000"),
                 ("Sample service B", "2", "8,000"), ("Total", "", "20,000")),
        "sign": ("Customer signature", "Company seal"),
        "typed": "Alex Sample",
        "zoom": 1.15,
    },
    "ja": {
        "font": "japan",
        "pdf": "見積書サンプル.pdf",
        "seal": "見本印.png",
        "seal_lines": ("見本会社", "専用印"),
        "title": "見積書（架空のサンプル）",
        "head": ("お客様: 見本商事 様", "日付: 2026年1月15日", "番号: DEMO-0001"),
        "rows": (("品目", "数量", "金額"), ("サンプルサービス A", "1", "12,000"),
                 ("サンプルサービス B", "2", "8,000"), ("合計", "", "20,000")),
        "sign": ("お客様署名", "会社印"),
        "typed": "山田太郎",
        "zoom": 1.15,
    },
}


def make_pdf(path, text):
    document = pymupdf.open()
    page = document.new_page(width=595, height=410)

    def put(x, y, s, size=11):
        # 中文字型的英數字是全形寬度：英數字改用 helv 排。
        for narrow, run in itertools.groupby(s, str.isascii):
            run = "".join(run)
            font = "helv" if narrow else text["font"]
            page.insert_text((x, y), run, fontname=font, fontsize=size)
            x += pymupdf.Font(font).text_length(run, fontsize=size)

    put(56, 56, text["title"], 20)
    for i, line in enumerate(text["head"]):
        put(56, 86 + i * 18, line)
    for i, (item, count, amount) in enumerate(text["rows"]):
        y = 160 + i * 24
        page.draw_line((56, y - 16), (539, y - 16), color=(0.6, 0.6, 0.6), width=0.7)
        put(62, y, item)
        put(360, y, count)
        put(460, y, amount)
    page.draw_line((56, 240), (539, 240), color=(0.6, 0.6, 0.6), width=0.7)
    for x, label in zip((56, 330), text["sign"]):
        put(x, 280, label)
        page.draw_line((x, 372), (x + 200, 372), color=(0.3, 0.3, 0.3), width=0.7)
    document.save(path)


def make_seal(path, text):
    """透明背景的紅色假印章。"""
    document = pymupdf.open()
    page = document.new_page(width=200, height=200)
    page.draw_rect(pymupdf.Rect(8, 8, 192, 192), color=RED, width=9, radius=0.08)
    font = pymupdf.Font(text["font"])
    for line, y in zip(text["seal_lines"], (88, 144)):
        size = min(44, 156 / font.text_length(line, fontsize=1))
        page.insert_text((100 - font.text_length(line, fontsize=size) / 2, y), line,
                         fontname=text["font"], fontsize=size, color=RED)
    page.get_pixmap(dpi=216, alpha=True).save(path)


def shot(page, name):
    page.mouse.move(1270, 790)  # 滑鼠移開，避免工具提示
    page.wait_for_timeout(1200)
    path = OUT / name
    page.screenshot(path=path)
    Image.open(path).convert("RGB").save(path)  # 商店要求不含透明度
    print("產生", name)


def open_pdf(context, path):
    page = context.new_page()
    page.set_viewport_size(SIZE)
    page.goto(path.as_uri())
    page.wait_for_selector(".textLayer span")
    page.evaluate(e2e.FAKE_PICKER)
    # 假存檔視窗的 close() 會呼叫 __disk 落檔；這裡自己用 __saved 寫檔，給空函式即可。
    page.evaluate("window.__disk = async () => {}")
    page.evaluate("PDFViewerApplication.pdfViewer.currentScale = 1.2")
    page.wait_for_timeout(1000)
    return page


def move_to(page, selector, x, y):
    """把編輯器中心拖到頁面上的 (x, y)（PDF 點座標）。"""
    sheet = page.locator(".page").first.bounding_box()
    editor = page.locator(selector).last.bounding_box()
    start = (editor["x"] + editor["width"] / 2, editor["y"] + editor["height"] / 2)
    target = (sheet["x"] + sheet["width"] * x / 595, sheet["y"] + sheet["height"] * y / 410)
    e2e.drag(page, start, target[0] - start[0], target[1] - start[1])


def stamped_page(context, pdf, seal, text):
    page = open_pdf(context, pdf)
    e2e.add_signature(page, seal)
    corner = page.locator(".stampEditor .resizer.bottomRight").last.bounding_box()
    e2e.drag(page, (corner["x"] + corner["width"] / 2, corner["y"] + corner["height"] / 2), 55, 55)
    move_to(page, ".stampEditor", 430, 335)
    page.keyboard.press("Escape")
    if not page.is_visible("#editorSignatureAddSignature"):
        page.click("#editorSignatureButton")
    page.click("#editorSignatureAddSignature")
    page.click("#addSignatureTypeButton")
    page.fill("#addSignatureTypeInput", text["typed"])
    page.click("#addSignatureAddButton")
    page.wait_for_selector(".signatureEditor:not([hidden])")
    time.sleep(1)
    move_to(page, ".signatureEditor", 156, 345)
    page.keyboard.press("Escape")
    if page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.wait_for_timeout(500)
    return page


def make_screenshots(pw, work, lang):
    text = TEXT[lang]
    folder = work / lang
    folder.mkdir()
    pdf, seal = folder / text["pdf"], folder / text["seal"]
    make_pdf(pdf, text)
    make_seal(seal, text)
    locale = {"en": "en-US", "ja": "ja-JP"}.get(lang, lang)
    process, browser = e2e.launch_process(pw, str(folder / "profile"), "-AppleLanguages", f"({locale})")
    context = browser.contexts[0]
    e2e.allow_file_access(context)
    name = lambda n: f"screenshot-{lang}-{n}.png"

    page = stamped_page(context, pdf, seal, text)
    shot(page, name(1))

    # 加密另存一份（假的存檔視窗），給最後一張「文件內容」用。
    time.sleep(6)
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__saved || window.__alerts.length", timeout=60000)
    saved = page.evaluate("window.__saved")
    if not saved:
        sys.exit(f"加密另存失敗：{page.evaluate('window.__alerts')}")
    encrypted = folder / pdf.name.replace(".pdf", "-Yinji.pdf")
    encrypted.write_bytes(base64.b64decode(saved))
    page.close()

    page = open_pdf(context, pdf)
    page.click("#editorSignatureButton")
    time.sleep(1)
    if not page.is_visible("#addSignatureDialog"):
        page.click("#editorSignatureAddSignature")
    page.click("#addSignatureImageButton")
    page.set_input_files("#addSignatureFilePicker", str(seal))
    page.wait_for_selector("#addSignatureAddButton:not([disabled])")
    shot(page, name(2))
    page.close()

    e2e.set_options(context, mode="prompt")
    page = e2e.settings_page(context)
    page.set_viewport_size(SIZE)
    page.emulate_media(color_scheme="light")  # 商店圖固定淺色，不隨拍攝機器的系統外觀
    page.wait_for_function("() => document.getElementById('pdfstamp-folder').textContent !== ''")
    # 縮放讓畫面底部落在兩列之間
    page.evaluate(f"document.body.style.zoom = {text['zoom']}")
    # Mac 接滑鼠時會常駐捲軸，截圖不要它
    page.evaluate("document.documentElement.style.scrollbarWidth = 'none'")
    shot(page, name(3))
    page.close()

    page = stamped_page(context, pdf, seal, text)
    time.sleep(6)
    page.click("#pdfstampEncrypt")
    page.wait_for_selector("#pdfstampPasswordDialog[open]")
    page.fill("#pdfstampPw1", "demo-password")
    page.fill("#pdfstampPw2", "demo-password")
    shot(page, name(4))
    page.close()

    page = context.new_page()
    page.set_viewport_size(SIZE)
    page.goto(encrypted.as_uri())
    page.wait_for_selector(".textLayer span")
    page.evaluate("PDFViewerApplication.pdfViewer.currentScale = 1.2")
    page.click("#secondaryToolbarToggleButton")
    page.click("#documentProperties")
    page.wait_for_function("() => !['', '-'].includes(document.getElementById('yinjiSecSignature')?.textContent ?? '')")
    shot(page, name(5))
    page.close()

    if lang == "zh-TW":
        make_icon_and_tile(context)
    browser.close()
    process.terminate()
    process.wait(timeout=20)


def make_icon_and_tile(context):
    """圖示：96×96 圖案、四周各 16px 透明邊；深色圖案加淡淡的白色外光（官方圖片規格）。"""
    page = context.new_page()
    art = ICON.replace('viewBox="0 0 128 128"', 'viewBox="6 6 116 116" width="96" height="96"')
    page.set_viewport_size({"width": 128, "height": 128})
    page.set_content(
        '<style>body{margin:0}svg{display:block;margin:16px;filter:drop-shadow(0 0 3px rgba(255,255,255,.6))}</style>' + art)
    page.screenshot(path=OUT / "icon128.png", omit_background=True)
    # 小型宣傳圖：不放文字（官方建議），圖示加一張蓋好章的文件示意。
    page.set_viewport_size({"width": 440, "height": 280})
    big = ICON.replace('viewBox="0 0 128 128"', 'viewBox="6 6 116 116" width="140" height="140"')
    lines = "".join(f'<rect x="22" y="{y}" width="{w}" height="9" rx="4" fill="#c9cde0"/>'
                    for y, w in ((28, 90), (54, 124), (74, 108), (94, 124)))
    sheet = ('<svg width="170" height="220" viewBox="0 0 170 220"><rect width="170" height="220" rx="10" fill="#fff"/>'
             + lines + '<g transform="rotate(-8 110 165)"><rect x="76" y="132" width="70" height="70" rx="8" fill="none" '
             'stroke="#e2483a" stroke-width="7"/><path d="M92 168l13 13 26-28" fill="none" stroke="#e2483a" '
             'stroke-width="8"/></g></svg>')
    page.set_content(
        '<style>body{margin:0;width:440px;height:280px;background:#2f3a73;display:flex;align-items:center;'
        'justify-content:space-evenly}</style>' + big + sheet)
    page.screenshot(path=OUT / "promo-440x280.png")
    Image.open(OUT / "promo-440x280.png").convert("RGB").save(OUT / "promo-440x280.png")
    page.close()


def main(work):
    OUT.mkdir(exist_ok=True)
    e2e.EXTENSION = str(HERE / "extension")
    with sync_playwright() as pw:
        for lang in TEXT:
            make_screenshots(pw, work, lang)
    return 0


if __name__ == "__main__":
    atexit.register(lambda: [process.kill() for process in e2e.PROCESSES if process.poll() is None])
    signal.alarm(900)
    with tempfile.TemporaryDirectory(dir=HERE) as temp:
        sys.exit(main(Path(temp).resolve()))
