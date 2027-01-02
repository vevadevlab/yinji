#!/usr/bin/env python3
"""端對端驗收：Chromium 系瀏覽器 headless（Mac 用 EGO LITE、Windows 用 Edge，以 YINJI_BROWSER 指定）＋全新暫存設定檔，系統存檔視窗以假的 picker 代替。

用法：uv run --with playwright --with pymupdf --with pillow --with pypdfium2 python e2e.py <擴充目錄>
"""

import os
import re
import atexit
import base64
import contextlib
import datetime
import functools
import http.server
import io
import json
import math
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import pymupdf
import pypdfium2 as pdfium
from PIL import Image, ImageDraw
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError, sync_playwright

from stamp import stamp

ID = "iamkafmllgnmhcjjkpgnigeadnclgmjd"
NAVY = (28, 35, 76)
MAC = sys.platform == "darwin"
# Windows 整機 CPU 近滿載時實測 textLayer 超過 30 秒才出現、瀏覽器啟動後擴充頁面也更慢，所以 Windows 的等待上限放到 60 秒；Mac／Linux 維持 30 秒。
LOAD_WAIT_MS = 60000 if sys.platform == "win32" else 30000
MOD = "Meta" if MAC else "Control"  # 存檔、全選的修飾鍵：macOS 是 ⌘，Windows／Linux 是 Ctrl
# 瀏覽器執行檔只拿來開全新暫存設定檔：macOS 預設 Helium（可換成 EGO LITE）；Windows／Linux 必須用 YINJI_BROWSER 指定（Edge、Chrome、Chromium 皆可）
HELIUM = os.environ.get("YINJI_BROWSER") or ("/Applications/Helium.app/Contents/MacOS/Helium" if MAC else "")
HERE = Path(__file__).resolve().parent
# EGO LITE 另給專屬的 ego 服務名稱，測試行程才不會和使用者正開著的 EGO LITE 接在一起（資料目錄本來就各自獨立）。
BROWSER_ARGS = [f"--ego-server-name=yinji-e2e-{os.getpid()}"] if "ego" in Path(HELIUM).name else []
SHOTS = HERE / "e2e-shots"
results = []
PROCESSES = []  # launch_process 啟動的瀏覽器
JOBS = []  # 平行模式的群組子行程

# 假的存檔視窗：記錄呼叫參數；close() 時就把內容真的寫到磁碟（擴充功能存完會重讀原檔確認）。
# 預設寫到原檔所在資料夾；window.__elsewhere 設成子資料夾名稱＝使用者在別的位置選了這個檔名。
FAKE_PICKER = """() => {
  window.__calls = [];
  window.__mode = "ok";
  window.__alerts = [];
  // PDF.js 的下載一律是點一個帶 download 屬性的 <a>：攔下來計數。
  window.__downloads = [];
  const click = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (this.download) window.__downloads.push(this.download);
    else click.call(this);
  };
  window.alert = text => window.__alerts.push(text);
  window.showSaveFilePicker = async options => {
    window.__calls.push({
      name: options.suggestedName,
      startIn: typeof options.startIn === "string"
        ? options.startIn : "handle:" + options.startIn.name,
      id: options.id,
      active: navigator.userActivation.isActive,
    });
    if (window.__mode === "cancel") {
      throw new DOMException("cancel", "AbortError");
    }
    if ((window.__mode === "stale" && typeof options.startIn !== "string")
        || (window.__mode === "stale-file" && options.startIn.kind === "file")) {
      throw new DOMException("stale", "NotFoundError");
    }
    // 慢速失效：拖到使用者啟動狀態過期才報錯，只能走「資料夾無法使用」訊息。
    if (window.__mode === "stale-slow" && typeof options.startIn !== "string") {
      await new Promise(done => setTimeout(done, 6500));
      throw new DOMException("stale", "NotFoundError");
    }
    // 用 OPFS 的真 handle（存得進 IndexedDB），只換掉讀寫方法。
    const root = await navigator.storage.getDirectory();
    const handle = await root.getFileHandle(window.__pick || options.suggestedName, { create: true });
    Object.assign(handle, {
      createWritable: async () => ({
        write: async data => {
          if (window.__mode === "fail" || window.__mode === "noremove") {
            throw new DOMException("disk full", "QuotaExceededError");
          }
          window.__data = data;
        },
        close: async () => {
          let text = "";
          for (const byte of window.__data) text += String.fromCharCode(byte);
          await window.__disk(handle.name, btoa(text), window.__elsewhere || "");
          window.__saved = btoa(text);
        },
        abort: async () => { window.__aborted = true; },
      }),
      // noremove：模擬不支援（或失敗）的 FileSystemFileHandle.remove()。
      remove: window.__mode === "noremove" ? undefined : async () => { window.__removed = true; },
    });
    return handle;
  };
}"""

HAS_PROMPT = """() => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}"""


class QuietServer(http.server.ThreadingHTTPServer):
    """瀏覽器讀到一半取消請求（關分頁、iframe 載入完）時，Windows 會丟 WinError 10053／10054；是正常取消，不印 Traceback。"""

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def is_extensions_url(url, rest):
    """Edge 會把 chrome://extensions 轉成 edge://extensions，兩者等價。"""
    return url.startswith(("chrome://extensions" + rest, "edge://extensions" + rest))


TIMINGS = []  # (群組名稱, 秒數)


def timed(name, function, *args):
    """跑一個測試群組並記錄耗時；結尾由 print_timings 印總表。"""
    start = time.monotonic()
    try:
        return function(*args)
    finally:
        TIMINGS.append((name, time.monotonic() - start))


def print_timings():
    print("耗時（秒）：")
    for name, seconds in TIMINGS:
        print(f"  {seconds:7.1f}  {name}")
    print(f"  {sum(seconds for _, seconds in TIMINGS):7.1f}  合計")


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"（{detail}）" if detail else ""))


def make_pdf(path):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 100), "測試文件：中文顯示正常", fontname="china-t", fontsize=20)
    document.save(path)


def make_js_pdf(path):
    """無害的 JavaScript 測試檔：開啟時 app.alert、計算欄位會改值；JavaScript 已關閉時兩者都不得發生。"""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 100), "JS 測試", fontname="china-t", fontsize=20)
    widget = pymupdf.Widget()
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.field_name = "f1"
    widget.field_value = "ORIGINAL"
    widget.rect = pymupdf.Rect(72, 150, 300, 180)
    field = page.add_widget(widget)
    document.xref_set_key(
        field.xref, "AA", "<</C <</S /JavaScript /JS (event.value='CHANGED';)>>>>")
    document.xref_set_key(
        document.pdf_catalog(), "OpenAction", "<</S /JavaScript /JS (app.alert('js-ran');)>>")
    document.save(path)


def js_tests(context, work):
    """PDF 內嵌 JavaScript 已關閉：不執行、不載入沙盒，表單欄位照常顯示。"""
    path = work / "js.pdf"
    make_js_pdf(path)
    page = context.new_page()
    dialogs, requests = [], []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.on("request", lambda r: requests.append(r.url))
    page.goto(path.as_uri())
    page.wait_for_selector(".textLayer span")
    page.wait_for_selector("#viewer .annotationLayer input")
    page.wait_for_timeout(3000)
    value = page.locator("#viewer .annotationLayer input").first.input_value()
    check("JS PDF：OpenAction 的 app.alert 不執行", dialogs == [], str(dialogs))
    check("JS PDF：計算欄位不執行、欄位值維持原樣且可見", value == "ORIGINAL", value)
    check("JS PDF：沒有載入沙盒或 QuickJS", not [u for u in requests if "sandbox" in u or "quickjs" in u], str(requests))
    check("JS PDF：檢視器的 scripting 為關閉", page.evaluate("PDFViewerApplication.pdfViewer.enableScripting") is False)
    page.close()


def make_seal(path):
    """512×512 調色盤 PNG（含透明色）、深藍墨跡加淺藍灰邊，格式比照實際印章。"""
    image = Image.new("P", (512, 512), 0)
    image.putpalette([255, 255, 255, *NAVY, 120, 126, 160])
    draw = ImageDraw.Draw(image)
    draw.ellipse((6, 6, 505, 505), outline=2, width=44)
    draw.ellipse((12, 12, 499, 499), outline=1, width=32)
    for x in (150, 236, 322):  # 假文字
        draw.rectangle((x, 380, x + 40, 420), fill=1)
        draw.rectangle((x, 92, x + 40, 132), fill=1)
    image.save(path, transparency=0)


def make_color_seal(path):
    image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 250, 500), fill=(220, 0, 0, 255))
    draw.rectangle((262, 10, 500, 500), fill=(0, 0, 220, 255))
    image.save(path)


def colors(path, clip=None):
    """回傳頁面（預設下半、沒有內文的區域）各顏色的像素數。"""
    with pymupdf.open(path) as document:
        page = document[0]
        pixmap = page.get_pixmap(
            clip=clip or pymupdf.Rect(0, 150, page.rect.width, page.rect.height), dpi=144
        )
    count = {"navy": 0, "red": 0, "blue": 0, "black": 0}
    samples = pixmap.samples
    for i in range(0, len(samples), pixmap.n):
        r, g, b = samples[i : i + 3]
        if abs(r - NAVY[0]) < 14 and abs(g - NAVY[1]) < 14 and abs(b - NAVY[2]) < 20:
            count["navy"] += 1
        elif r < 25 and g < 25 and b < 25:
            count["black"] += 1
        elif r > 170 and g < 60 and b < 60:
            count["red"] += 1
        elif b > 170 and r < 60 and g < 60:
            count["blue"] += 1
    return count


def extension_errors(context, label):
    page = context.new_page()
    page.goto("chrome://extensions")
    errors = page.evaluate(
        "id => chrome.developerPrivate.getExtensionInfo(id).then(e =>"
        " [...e.manifestErrors, ...e.runtimeErrors].map(x => x.message))",
        ID,
    )
    page.close()
    # 「No available adapters.」是沒有 GPU 的環境（headless 容器）裡，上游 pdf.js 開文件時試 WebGPU 的提示。
    # 「Failed to create WebGPU Context Provider」是 Chromium 在 GPU 行程給不出 WebGPU context 時的警告（requestAdapter 回 null，pdf.js 退回一般畫布）；
    # Windows 的 EGO headless 不載入任何擴充功能也偶發（2026-12-31 實測）。
    # 「JavaScript support is not enabled」是 JS 測試檔（故意帶 JavaScript）依設計關閉後的提示。
    # 「Digital signatures validation is not supported」是上游開啟含簽章 PDF 時固定印的提示（文件內容的簽章測試檔）。
    # 「寫入失敗」那項是故意製造的真錯誤；測試 PDF 不嵌中文字型（用來驗中文顯示），
    # pdf.js 對這類文件內容會提示缺系統字型。其他一律算失敗。
    errors = [
        e for e in errors
        if "disk full" not in e and e not in ("No available adapters.", "Failed to create WebGPU Context Provider") and not e.startswith(("Warning: Cannot load system font:", "Warning: JavaScript support is not enabled",
                                                    "Warning: Digital signatures validation is not supported",
                                                    # 中文文字註記存檔時，上游 pdf.js 找不到 Helv 字型的提示（加照片群組的合併測試）。
                                                    'Warning: Font "Helv" is not available',
                                                    # 插入壞檔的測試：上游 pdf.js 嘗試修復時的提示。
                                                    "Warning: Indexing all PDF objects"))
    ]
    check(f"擴充功能錯誤清單是空的（{label}）", not errors, " | ".join(errors)[:600])


def open_list(page):
    page.click("#editorSignatureButton")
    time.sleep(1)


def launch(pw, profile, extension=None, *extra):
    """macOS：用 launch_process 啟動（自己管行程）並取得預設 context；close() 改成送 Browser.close 再等行程結束。
    不用 playwright 的 launch_persistent_context：平行跑時它的 context.close() 會在 macOS 上無限卡住。
    Windows／Linux：維持 playwright 的 launch_persistent_context（Edge 上 Popen＋CDP 不穩，已驗證舊路徑穩定）。"""
    if not MAC:
        extension = extension or EXTENSION
        return pw.chromium.launch_persistent_context(
            profile,
            executable_path=HELIUM,
            headless=True,
            viewport={"width": 1280, "height": 900},
            args=[f"--load-extension={extension}", f"--disable-extensions-except={extension}", *BROWSER_ARGS, *extra],
            ignore_default_args=["--disable-extensions"],
        )
    process, browser = launch_process(pw, profile, "--window-size=1280,900", *extra, extension=extension)
    context = browser.contexts[0]

    def close():
        try:
            browser.new_browser_cdp_session().send("Browser.close")
        except Exception:  # 瀏覽器已先結束
            pass
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
        process.sweep_group()

    context.close = close
    return context


class BrowserProcess(subprocess.Popen):
    """Windows 的 terminate／kill 只結束主行程，渲染、GPU 等子行程會留著占住暫存設定檔（清暫存目錄時 WinError 32）；
    改依 PID 結束整棵行程樹（只動自己啟動的那一棵）。其他平台行為與 Popen 相同。"""

    def _kill_tree(self):
        subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _signal_group(self, sig):
        # macOS／Linux：瀏覽器以 start_new_session 自成一組，整組一起送訊號（ego 會另開 zsh 查指令，主行程被殺後會變孤兒空轉）
        try:
            os.killpg(self.pid, sig)
        except OSError:  # 整組已不存在
            pass

    def terminate(self):
        self._kill_tree() if sys.platform == "win32" else self._signal_group(signal.SIGTERM)

    def kill(self):
        self._kill_tree() if sys.platform == "win32" else self._signal_group(signal.SIGKILL)

    def sweep_group(self):
        """主行程結束後，把同組殘留的子行程一併收掉（Windows 已由 taskkill /T 處理）。"""
        if sys.platform != "win32":
            self._signal_group(signal.SIGKILL)

    def stop(self):
        """先 SIGTERM 整組、稍等再 SIGKILL。"""
        if self.poll() is None:
            self.terminate()
            try:
                self.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        self.kill()
        self.sweep_group()


def wait_exit(process):
    """等瀏覽器行程結束；非 macOS 逾時（Windows 上行程偶爾不結束）就殺掉再等，免得暫存目錄清除時檔案被占用。"""
    if MAC:
        process.wait(timeout=20)
        process.sweep_group()
        return
    try:
        process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    process.sweep_group()


def extension_worker(context):
    """擴充功能自己的 service worker：Edge 等瀏覽器可能先列出別的 worker，不能直接取第一個。"""
    def mine(workers):
        return next((w for w in workers if w.url.startswith(f"chrome-extension://{ID}/")), None)
    worker = mine(context.service_workers)
    while worker is None:
        context.wait_for_event("serviceworker")
        worker = mine(context.service_workers)
    return worker


def launch_process(pw, profile, *extra, extension=None):
    """playwright 不收啟動時要開的檔案與介面語言參數，只好自己啟動。"""
    port_file = Path(profile) / "DevToolsActivePort"
    port_file.unlink(missing_ok=True)
    process = BrowserProcess(
        [HELIUM, "--headless=new", "--use-mock-keychain", "--remote-debugging-port=0",
         f"--user-data-dir={profile}", f"--load-extension={extension or EXTENSION}",
         f"--disable-extensions-except={extension or EXTENSION}", *BROWSER_ARGS, *extra],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=sys.platform != "win32",
    )
    PROCESSES.append(process)
    for _ in range(100):
        try:  # Windows 上可能與瀏覽器寫檔競態而拋 PermissionError
            if port_file.exists() and port_file.read_text().strip():
                break
        except OSError:
            pass
        time.sleep(0.2)
    if not port_file.exists():
        raise RuntimeError(f"瀏覽器 20 秒內沒寫出 DevToolsActivePort（行程結束碼 {process.poll()}，None＝還活著）：{profile}")
    port = port_file.read_text().split()[0]
    return process, pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")


def allow_file_access(context):
    page = context.new_page()
    page.goto("chrome://extensions")
    page.evaluate("() => chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode: true})")
    page.evaluate(
        "id => chrome.developerPrivate.updateExtensionConfiguration("
        "{extensionId: id, fileAccess: true, errorCollection: true})",
        ID,
    )
    page.close()
    # 切換「允許存取檔案網址」會讓瀏覽器重新載入擴充功能，載入完成前 chrome-extension:// 網址會被擋（net::ERR_BLOCKED_BY_CLIENT）。
    # 機器忙（平行跑）時重新載入比固定等 2 秒更久，所以等到擴充功能頁面真的開得起來才返回。
    probe = context.new_page()
    deadline = time.monotonic() + 30
    while True:
        try:
            probe.goto(f"chrome-extension://{ID}/options/options.html")
            break
        except PlaywrightError as reason:
            message = str(reason)
            # 第二次 goto 可能與 chrome-error 頁的提交撞在一起，訊息變成「interrupted by another navigation to chrome-error://」，也屬載入中。
            loading = "ERR_BLOCKED_BY_CLIENT" in message or (
                "interrupted by another navigation" in message and "chrome-error" in message)
            if not loading or time.monotonic() > deadline:
                raise
            time.sleep(0.25)
    probe.close()
    return ID


# 能開存檔視窗回空字串（headless 沒人按，逾時即代表視窗開得出來）。
PICKER_ERROR = """Promise.race([
  showSaveFilePicker().then(() => "", e => e.name === "AbortError" ? "" : e.message),
  new Promise(resolve => setTimeout(() => resolve(""), 1000))])"""


def usable_viewer(page):
    # 機器忙（平行跑）時，頁面載入後文字層出現可能超過 10 秒（實測：doc 已載入、文字層晚了才長出來），上限放到 30 秒；沒出現照樣失敗。
    page.wait_for_selector(".textLayer span", timeout=LOAD_WAIT_MS)
    return page.url.startswith(f"chrome-extension://{ID}/") and not page.evaluate(PICKER_ERROR)


def cold_starts(pw, work, times=20):
    """瀏覽器沒開時：帶著 PDF 啟動（雙擊檔案），以及啟動後立刻開 PDF，都要能存檔。"""
    pdf = work / "冷啟動.pdf"
    make_pdf(pdf)
    profile = str(work / "profile-cold")
    context = launch(pw, profile)
    allow_file_access(context)
    context.close()
    passed = {"帶著 PDF 啟動": 0, "啟動後立刻開 PDF": 0}
    for _ in range(times):
        process, browser = launch_process(pw, profile, pdf.as_uri())
        try:
            for _ in range(LOAD_WAIT_MS // 100):  # 30 秒（Windows 60 秒；機器忙時瀏覽器啟動後要更久才會開出擴充功能頁面）
                pages = [p for p in browser.contexts[0].pages if p.url.startswith("chrome-extension://")]
                if pages:
                    break
                browser.contexts[0].pages[0].wait_for_timeout(100)
            passed["帶著 PDF 啟動"] += bool(pages) and usable_viewer(pages[0])
        except Exception as reason:
            print(f"冷啟動失敗：{str(reason)[:200]}")
        browser.new_browser_cdp_session().send("Browser.close")
        wait_exit(process)

        context = launch(pw, profile)
        page = context.new_page()
        page.goto(pdf.as_uri())
        try:
            passed["啟動後立刻開 PDF"] += usable_viewer(page)
        except Exception as reason:
            print(f"啟動後開啟失敗：{str(reason)[:200]} 網址={page.url[:120]} 擴充功能頁面={[q.url[:60] for q in context.pages]} workers={[w.url[:60] for w in context.service_workers]}")
        context.close()
    for name, count in passed.items():
        check(f"冷啟動可存檔：{name}", count == times, f"{count}/{times}")


def expire_activation(page):
    """等頁面的暫時性使用者啟動（約 5 秒）過期，之後的點擊才是新的手勢；已過期就立刻返回。"""
    page.wait_for_function("() => !navigator.userActivation.isActive", polling=100, timeout=15000)


def downloads(page):
    return page.evaluate("window.__downloads.length")


def bind_disk(page, folder):
    """假 picker 寫出的內容落到磁碟：預設是原檔所在資料夾。"""
    def write(name, data, elsewhere):
        target = folder / elsewhere
        target.mkdir(exist_ok=True)
        (target / name).write_bytes(base64.b64decode(data))

    page.expose_function("__disk", write)


def open_pdf(context, path):
    page = context.new_page()
    bind_disk(page, path.parent)
    page.goto(path.as_uri())
    page.wait_for_selector(".textLayer span")
    page.evaluate(FAKE_PICKER)
    return page


def add_signature(page, seal):
    page.click("#editorSignatureButton")
    time.sleep(1)
    if not page.is_visible("#addSignatureDialog"):
        page.click("#editorSignatureAddSignature")
    page.click("#addSignatureImageButton")
    page.set_input_files("#addSignatureFilePicker", str(seal))
    page.wait_for_selector("#addSignatureAddButton:not([disabled])")
    page.click("#addSignatureAddButton")
    page.wait_for_selector(".stampEditor canvas")
    time.sleep(1)


def drag(page, start, dx, dy):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] + dx, start[1] + dy, steps=8)
    page.mouse.up()
    time.sleep(0.5)


def box(page):
    return page.locator(".stampEditor").last.bounding_box()


def move_and_resize(page):
    before = box(page)
    drag(page, (before["x"] + before["width"] / 2, before["y"] + before["height"] / 2), 120, 150)
    moved = box(page)
    check("章可拖移", abs(moved["x"] - before["x"] - 120) < 10 and abs(moved["y"] - before["y"] - 150) < 10)
    handle = page.locator(".stampEditor .resizer.bottomRight").last.bounding_box()
    drag(page, (handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2), 60, 60)
    check("章可縮放", box(page)["width"] > moved["width"] + 30)


def save(page, trigger):
    """觸發存檔，回傳假 picker 收到的呼叫參數。"""
    page.evaluate("() => { window.__saved = null; window.__calls = []; }")
    expire_activation(page)  # 讓前一個手勢的 user activation 過期
    trigger()
    page.wait_for_function("() => window.__saved !== null")
    time.sleep(1)
    return page.evaluate("window.__calls[0]")


# 系統資料夾視窗無法操作：用 CDP 把真的資料夾「拖進」頁面，拿到與選擇視窗相同種類的 handle。
def real_handle(page, folder):
    page.evaluate(
        """() => {
          window.__handle = null;
          document.ondragover = event => event.preventDefault();
          document.ondrop = async event => {
            event.preventDefault();
            window.__handle = await event.dataTransfer.items[0].getAsFileSystemHandle();
          };
        }"""
    )
    session = page.context.new_cdp_session(page)
    data = {"items": [], "files": [str(folder)], "dragOperationsMask": 1}
    for kind in ("dragEnter", "dragOver", "drop"):
        session.send("Input.dispatchDragEvent", {"type": kind, "x": 400, "y": 300, "data": data})
    page.wait_for_function("() => window.__handle !== null")
    session.detach()


def settings_page(context):
    page = context.new_page()
    page.goto(f"chrome-extension://{ID}/options/options.html")
    page.wait_for_selector("#settings-boxes select")
    page.wait_for_timeout(500)
    return page


def viewer_url(url):
    """和擴充功能自己導向檢視器一樣（pdfHandler.js 的 getViewerURL）：整個網址再編碼一次。"""
    return f"chrome-extension://{ID}/content/web/viewer.html?file={urllib.parse.quote(url, safe='')}"


def file_access_dialog(context, pdf, other):
    """沒開「允許存取檔案網址」時的提示框（淺色主題）。回傳各項文字、連結顏色、檔名不符的確認句、點連結開出的網址。"""
    settings = settings_page(context)
    settings.evaluate("chrome.storage.sync.set({ viewerCssTheme: 1 })")
    settings.wait_for_timeout(300)
    settings.close()
    page = context.new_page()
    page.goto(viewer_url(pdf.as_uri()))
    page.wait_for_selector("#chromeFileAccessDialog[open]")
    page.wait_for_function("() => document.getElementById('chrome-file-access-label').textContent !== ''")
    page.wait_for_timeout(500)
    dialog = page.locator("#chromeFileAccessDialog")
    found = {
        "text": dialog.inner_text().replace("\u2068", "").replace("\u2069", ""),
        "link": page.eval_on_selector("#chrome-link-to-extensions-page", "a => getComputedStyle(a).color"),
        "body": page.eval_on_selector("#chromeFileAccessDialog", "d => getComputedStyle(d).color"),
    }
    page.screenshot(path=SHOTS / f"10-檔案網址權限-{pdf.stem}.png")
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.set_input_files("#chrome-file-fallback", str(other))
    for _ in range(50):
        if asked:
            break
        page.wait_for_timeout(100)
    found["mismatch"] = asked[0] if asked else ""
    # 一般點擊是把目前分頁導到擴充功能頁（上游行為）。
    page.click("#chrome-link-to-extensions-page")
    for _ in range(50):
        if is_extensions_url(page.url, ""):
            break
        page.wait_for_timeout(100)
    found["opened"] = page.url
    page.close()
    return found


def deny_file_access(context):
    page = context.new_page()
    page.goto("chrome://extensions")
    page.evaluate("() => chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode: true})")
    page.evaluate("id => chrome.developerPrivate.updateExtensionConfiguration("
                  "{extensionId: id, fileAccess: false, errorCollection: true})", ID)
    time.sleep(2)
    page.close()


def file_access_tests(pw, work):
    pdf, other = work / "權限提示.pdf", work / "別的檔案.pdf"
    make_pdf(pdf)
    make_pdf(other)
    context = launch(pw, str(work / "profile-access"))
    deny_file_access(context)
    found = file_access_dialog(context, pdf, other)
    text = found["text"]
    check("檔案網址權限提示框：中文", "請前往 chrome://extensions，開啟「允許存取檔案網址」" in text
          and "才能檢視 file://" in text and "或重新選取檔案：" in text, text)
    check("檔案網址權限提示框：沒有英文原文", not any(e in text for e in ("Click on", "Allow access", "select the file again", "to view")), text)
    check("淺色主題下連結看得見（不是白色）", found["link"] != "rgb(255, 255, 255)", f"連結={found['link']} 內文={found['body']}")
    check("選到別的檔案：確認句是中文並列出兩個檔名",
          "所選檔案與原始檔案不符" in found["mismatch"] and pdf.name in found["mismatch"] and other.name in found["mismatch"]
          and "\u2068" not in found["mismatch"], repr(found["mismatch"]))
    check("點提示框的連結到擴充功能詳細資料頁", is_extensions_url(found["opened"], "/?id=" + ID), found["opened"])
    check("檔案網址權限提示框：中文路徑解碼顯示", f"/{pdf.name}" in text and "%" not in text, text)
    # 解不開的百分比編碼（非 UTF-8）：整串照原樣顯示。
    page = context.new_page()
    page.goto(viewer_url("file:///tmp/%FF%E5.pdf"))
    page.wait_for_selector("#chromeFileAccessDialog[open]")
    page.wait_for_function("() => document.getElementById('chrome-file-access-label').textContent !== ''")
    page.wait_for_timeout(500)
    raw = page.locator("#chromeFileAccessDialog").inner_text()
    check("檔案網址權限提示框：解不開的編碼照原樣顯示", "file:///tmp/%FF%E5.pdf" in raw, raw)
    page.close()
    extension_errors(context, "檔案網址權限提示框")
    context.close()


def cleanup_tests(pw, work):
    """固定圖示；已移除功能留下的舊設定在啟動時清掉。"""
    profile = str(work / "profile-clean")
    context = launch(pw, profile)
    allow_file_access(context)
    settings = settings_page(context)
    manifest = settings.evaluate("chrome.runtime.getManifest()")
    icons = settings.evaluate(
        """urls => Promise.all(urls.map(url => new Promise(done => {
          const image = new Image();
          image.onload = () => done(image.naturalWidth);
          image.onerror = () => done(0);
          image.src = url;
        })))""",
        [*(f"../{path}" for path in manifest["icons"].values()), settings.get_attribute("link[rel=icon]", "href")])
    shown = settings.inner_text("#yinji-version")
    check("選項頁標題旁顯示 manifest 版號", shown == "v" + manifest["version"], f"{shown} / {manifest['version']}")
    settings.locator(".yj-header").screenshot(path=SHOTS / "3-設定頁-標題版號.png")
    check("固定圖示可載入", sorted(icons) == [16, 48, 48, 128], str(icons))
    check("工具列圖示：manifest 有 action、沒有彈出視窗", manifest.get("action") == {"default_title": "開啟照片或 PDF"},
          str(manifest.get("action")))
    check("工具列圖示：權限清單沒有增加",
          sorted(manifest["permissions"]) == ["declarativeNetRequestWithHostAccess", "storage", "webNavigation", "webRequest"],
          str(manifest["permissions"]))
    scan = open_from_icon(context)
    if scan is None:
        print("略過 工具列圖示：onClicked 開檢視器（Mac 的 EGO 觸發不了事件，此項在 Linux 驗）")
    else:
        scan.wait_for_load_state()
        check("工具列圖示：onClicked 開檢視器", scan.url == f"chrome-extension://{ID}/content/web/viewer.html", scan.url)
        scan.close()
    settings.evaluate(
        """async () => {
          await chrome.storage.local.set({ yinjiOpenMode: "fixed", yinjiOpenPassword: "舊密碼", yinjiSuffix: "-舊",
            yinjiDebug: true, yinjiOwnerPassword: "留著" });
          localStorage.setItem("pdfstamp.recentDirs", '["/舊/路徑"]');
          // 版本 1 的資料庫：存過資料夾完整路徑。
          await new Promise((done, fail) => { const r = indexedDB.deleteDatabase("pdfstamp"); r.onsuccess = done; r.onerror = fail; });
          await new Promise((done, fail) => {
            const open = indexedDB.open("pdfstamp", 1);
            open.onupgradeneeded = () => open.result.createObjectStore("handles");
            open.onerror = fail;
            open.onsuccess = () => {
              const tx = open.result.transaction("handles", "readwrite");
              tx.objectStore("handles").put({ status: "found", path: "/舊/路徑" }, "saveLocation");
              tx.oncomplete = () => { open.result.close(); done(); };
            };
          });
        }""")
    context.close()
    context = launch(pw, profile)
    pdf = work / "清除舊設定.pdf"
    make_pdf(pdf)
    page = open_pdf(context, pdf)
    page.wait_for_timeout(2000)
    stored = page.evaluate("chrome.storage.local.get(null)")
    check("啟動時刪掉舊的後綴、除錯設定；開啟密碼模式、固定開啟密碼、擁有者密碼保留",
          stored == {"yinjiOpenMode": "fixed", "yinjiOpenPassword": "舊密碼", "yinjiOwnerPassword": "留著"}, str(list(stored)))
    check("舊的最近資料夾記錄已清掉", page.evaluate("localStorage.getItem('pdfstamp.recentDirs')") is None)
    left = page.evaluate(
        """() => new Promise(done => {
          const open = indexedDB.open("pdfstamp");
          open.onsuccess = () => {
            const request = open.result.transaction("handles").objectStore("handles").get("saveLocation");
            request.onsuccess = () => { open.result.close(); done(request.result ?? null); };
          };
        })""")
    check("舊的完整路徑記錄已清掉", left is None, str(left))
    extension_errors(context, "舊設定清除")
    context.close()


def update_tests(pw, work):
    """覆蓋新版後重開瀏覽器，背景程式要換成新的（不能沿用快取）。"""
    extension = work / "extension-update"
    shutil.copytree(EXTENSION, extension)
    profile = str(work / "profile-update")
    marker = "chrome.runtime.getManifest().background.service_worker"

    def running(context):
        worker = extension_worker(context)
        return worker.evaluate(f"[self.pdfStampBuild ?? 1, {marker}]")

    context = launch(pw, profile, extension)
    settings_page(context)
    first = running(context)
    context.close()
    manifest = json.loads((extension / "manifest.json").read_text(encoding="utf-8"))
    worker = extension / manifest["background"]["service_worker"]
    worker.write_text(worker.read_text(encoding="utf-8") + "self.pdfStampBuild = 2;\n", encoding="utf-8")
    stamp(extension, datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1))
    context = launch(pw, profile, extension)
    settings_page(context)
    second = running(context)
    context.close()
    check("覆蓋新版重開：背景程式是新的", first[0] == 1 and second[0] == 2 and first[1] != second[1], f"{first} → {second}")


# ---- 印記 Yinji：加密另存 ----

# 測試用假密碼（沒有任何真實密碼）。
FIXED_OWNER = "擁有者-Owner-測試-7Hq"
FIXED_PW = "固定-Fixed密碼ＡＢ１２"
PROMPT_PW = "每次輸入-Prompt密碼ＸＹ９９"
SAME_PW = "同一組-Same-測試-3Kp"
FIXED_PW_NFKC = FIXED_PW.translate(str.maketrans("ＡＢ１２", "AB12"))
PROMPT_PW_NFKC = PROMPT_PW.translate(str.maketrans("ＸＹ９９", "XY99"))
FAIL_TEXT = "加密另存失敗，沒有產生檔案。請再試一次。"
SAME_TEXT = "開啟密碼不能和擁有者密碼相同，否則權限限制會失效。請改用不同的密碼。"
NO_FIXED_TEXT = "尚未設定固定的開啟密碼，沒有產生檔案。請到選項頁設定。"


def with_code(text, code):
    return f"{text}（錯誤代碼 {code}）"


# 記錄頁面要求的 32 位元組隨機數（隨機擁有者密碼的來源；只在測試裡這樣做）。
RECORD_RANDOM = """() => {
  const original = crypto.getRandomValues.bind(crypto);
  crypto.getRandomValues = array => {
    const result = original(array);
    if (array instanceof Uint8Array && array.length === 32) {
      (window.__rand ||= []).push(btoa(String.fromCharCode(...array)));
    }
    return result;
  };
}"""
STORAGE_DUMP = """async () => {
  const dump = { local: await chrome.storage.local.get(null), localStorage: { ...localStorage } };
  try { dump.session = await chrome.storage.session.get(null); } catch (e) { dump.session = String(e); }
  dump.sync = await chrome.storage.sync.get(null);
  dump.idb = [];
  for (const { name } of await indexedDB.databases()) {
    const db = await new Promise((ok, no) => { const r = indexedDB.open(name); r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error); });
    for (const store of db.objectStoreNames) {
      const rows = await new Promise((ok, no) => { const r = db.transaction(store).objectStore(store).getAll(); r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error); });
      dump.idb.push({ name, store, rows: rows.map(row => { try { return JSON.stringify(row); } catch { return String(row); } }) });
    }
    db.close();
  }
  return JSON.stringify(dump);
}"""
ENC = SHOTS / "enc"
PERM_PRINT, PERM_MODIFY, PERM_COPY, PERM_ANNOT, PERM_FORM, PERM_ASSEMBLE, PERM_PRINT_HQ = 4, 8, 16, 32, 256, 1024, 2048


def contains_secret(blob, secret):
    """blob（字串）以 UTF-8 與 UTF-16LE 兩種編碼找 secret。"""
    for encoding in ("utf-8", "utf-16-le"):
        if secret.encode(encoding) in blob.encode(encoding):
            return True
    return False


def set_options(context, mode=None, fixed=None, owner=None):
    """在選項頁改加密設定（走真正的輸入事件）後關掉。"""
    settings = settings_page(context)
    if mode is not None:
        settings.check(f'input[name="yinji-open"][value="{mode}"]')
    for ident, value in (("#yinji-owner-password", owner), ("#yinji-fixed-password", fixed)):
        if value is not None and settings.is_visible(ident):
            settings.fill(ident, value)
            settings.dispatch_event(ident, "change")
    settings.wait_for_timeout(500)
    settings.close()


def inspect_encrypted(path, password=None):
    """用 PyMuPDF 讀回：AES-256、權限位、章已壓平且仍看得到；password 為 None 時必須免密碼可開，
    否則必須無密碼打不開、用該密碼可開。回傳 (ok, 說明)。"""
    with pymupdf.open(path) as document:
        if password is None:
            if document.needs_pass:
                return False, "無密碼不該打不開"
        elif not document.needs_pass:
            return False, "有開啟密碼卻免密碼可開"
        elif document.authenticate(password) == 0:
            return False, "密碼無法開啟"
        info = document.metadata.get("encryption") or ""
        perms = document.permissions
        page = document[0]
        annots = len(list(page.annots()))
        pixmap = page.get_pixmap(dpi=144)
    samples = pixmap.samples
    navy = 0
    for i in range(0, len(samples), pixmap.n):
        r, g, b = samples[i : i + 3]
        navy += abs(r - NAVY[0]) < 14 and abs(g - NAVY[1]) < 14 and abs(b - NAVY[2]) < 20
    ok = (
        "AES" in info and "256" in info
        and perms & PERM_PRINT and perms & PERM_PRINT_HQ
        and not perms & (PERM_MODIFY | PERM_COPY | PERM_ANNOT | PERM_FORM | PERM_ASSEMBLE)
        and annots == 0 and navy > 500
    )
    return bool(ok), f"{info} perms={perms} annots={annots} navy={navy}"


def encrypted_page(context, pdf, seal):
    page = open_pdf(context, pdf)
    add_signature(page, seal)
    expire_activation(page)  # 讓 user activation 過期，之後的點擊才是新的手勢
    return page


def answer_dialog(page, first, second=None):
    page.wait_for_selector("#pdfstampPasswordDialog[open]", timeout=15000)
    page.fill("#pdfstampPw1", first)
    page.fill("#pdfstampPw2", first if second is None else second)
    page.click("#pdfstampPromptOk")


def encrypt_click(page, answer=None):
    """按「加密另存」一次；回傳 (picker 呼叫, 寫出的內容)，沒寫出為 None。每次輸入模式由 answer 填對話框。"""
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; window.__removed = false; window.__aborted = false; }")
    page.click("#pdfstampEncrypt")
    if answer is not None:
        answer_dialog(page, answer)
    page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=60000)
    page.wait_for_timeout(300)
    saved = page.evaluate("window.__saved")
    if not saved:
        print("（加密未寫出）alerts=", page.evaluate("window.__alerts"))
    return page.evaluate("window.__calls[0]"), base64.b64decode(saved) if saved else None


# 真的 FileSystemFileHandle（OPFS）：和系統存檔視窗一樣，選到既有檔案時在回傳 handle 之前就清空。
# __fail："write"／"close" 讓新內容失敗一次；"always" 新內容失敗後連寫回都失敗；
# "writeback" 讓寫回原內容失敗一次；"writeback-all" 寫回一直失敗。__others：寫新內容的次數。
# __hold 只卡住新內容的寫入（加密另存選到原檔時會先寫回原內容）。
OPFS_PICKER = """() => {
  window.__alerts = [];
  window.__done = false;
  window.__removed = false;
  window.__fail = "";
  window.__picks = 0;
  window.alert = text => window.__alerts.push(text);
  const fail = at => {
    if (window.__fail !== at) return false;
    window.__fail = "";
    return true;
  };
  window.showSaveFilePicker = async options => {
    window.__picks++;
    window.__others = 0;
    let broken = false;
    const doc = PDFViewerApplication.pdfDocument;
    const original = new Uint8Array(doc._pdfStampDisk ?? await doc.getData()); // 寫回時會寫的那一份
    const isOriginal = data => data.length === original.length && data.every((byte, i) => byte === original[i]);
    const dir = await navigator.storage.getDirectory();
    const real = await dir.getFileHandle(window.__pick || options.suggestedName, { create: true });
    await (await real.createWritable()).close();
    // 回傳真 handle（存得進 IndexedDB），只換掉方法。
    const create = real.createWritable.bind(real);
    const drop = real.remove.bind(real);
    return Object.assign(real, {
      createWritable: async () => {
        const writable = await create();
        const write = writable.write.bind(writable);
        const close = writable.close.bind(writable);
        let back = false;
        writable.write = async data => {
          back = isOriginal(data);
          if (!back) {
            window.__others++;
            if (window.__hold) { window.__held = true; await window.__hold; }  // 讓測試在加密途中改章
            broken = window.__fail === "always";
          }
          if (broken || (back ? window.__fail === "writeback-all" || fail("writeback") : fail("write"))) {
            throw new DOMException("disk full", "QuotaExceededError");
          }
          await write(data);
        };
        writable.close = async () => {
          if (!back && fail("close")) { await writable.abort(); throw new DOMException("disk full", "QuotaExceededError"); }
          await close();
          let text = "";
          for (const byte of new Uint8Array(await (await real.getFile()).arrayBuffer())) text += String.fromCharCode(byte);
          await window.__disk(real.name, btoa(text), "");
          window.__done = true;
        };
        return writable;
      },
      remove: async () => { await drop(); window.__removed = true; },
    });
  };
}"""

BREAK_SAVE = """() => { const doc = PDFViewerApplication.pdfDocument; window.__origSave = doc.saveDocument.bind(doc);
  doc.saveDocument = async () => (await window.__origSave()).slice(0, 200); }"""
FIX_SAVE = "() => { PDFViewerApplication.pdfDocument.saveDocument = window.__origSave; }"
SEED_OPFS = """async ([name, b64]) => {
  const dir = await navigator.storage.getDirectory();
  const writable = await (await dir.getFileHandle(name, { create: true })).createWritable();
  await writable.write(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
  await writable.close();
}"""


def read_opfs(page, name):
    got = page.evaluate(READ_OPFS, name)
    return base64.b64decode(got["b64"]) if got else None


def password_dialog_tests(context, pdf, seal, work, prepare, restored, click):
    """每次輸入開啟密碼：對話框開著時，選得到的原檔必須完好（關分頁、重整也一樣）。"""
    original = pdf.read_bytes()
    set_options(context, mode="prompt")

    def open_dialog():
        page = prepare(pdf)
        page.evaluate(SEED_OPFS, [pdf.name, base64.b64encode(original).decode()])
        page.evaluate("name => { window.__pick = name; }", pdf.name)
        page.click("#pdfstampEncrypt")
        page.wait_for_selector("#pdfstampPasswordDialog[open]", timeout=15000)
        return page

    def after(label):
        checker = settings_page(context)
        data = read_opfs(checker, pdf.name)
        checker.close()
        check(f"密碼對話框開著時{label}：原檔完好", data == original, f"內容={None if data is None else len(data)}/{len(original)}")

    page = open_dialog()
    check("密碼對話框開著時：原檔沒有被清空", read_opfs(page, pdf.name) == original)
    page.close()
    after("關分頁")

    page = open_dialog()
    page.on("dialog", lambda d: d.accept())  # 有未存的章時重整會跳「離開網站？」
    page.reload()
    page.wait_for_selector(".textLayer span")
    page.close()
    after("重整")

    page = open_dialog()
    page.click("#pdfstampPromptCancel")
    page.wait_for_function("() => PDFViewerApplication._saveInProgress === false")
    page.wait_for_timeout(500)
    check("取消密碼對話框：不開存檔視窗、不改原檔、無錯誤框",
          page.evaluate("window.__picks") == 0 and page.evaluate("window.__alerts") == []
          and read_opfs(page, pdf.name) == original, str(page.evaluate("window.__alerts")))
    page.close()

    page = prepare(pdf)
    submit = lambda: (page.click("#pdfstampEncrypt"), answer_dialog(page, PROMPT_PW))
    restored("（每次輸入密碼）寫入失敗", click(page, pdf, trigger=submit, fail="write"), pdf.name, original)
    data, alerts = click(page, pdf, trigger=submit)
    check("每次輸入密碼：選原檔成功，原檔換成需要該密碼的加密版",
          bool(data) and not alerts and locked_ok(data, PROMPT_PW_NFKC), str(alerts))
    page.close()
    set_options(context, mode="none")




def overwrite_tests(context, pdf, seal, work):
    """存檔視窗選到原檔（選定當下就被清空）：失敗或取消後原檔不得消失或變空。"""
    original = pdf.read_bytes()

    sources = {}  # 磁碟上的原檔每次開啟前還原成最初內容

    def prepare(source, password=None, stamp_it=True):
        source.write_bytes(sources.setdefault(source, source.read_bytes()))
        page = context.new_page()
        bind_disk(page, source.parent)
        page.goto(source.as_uri())
        if password:
            page.wait_for_selector("#passwordDialog[open] #password", timeout=30000)
            page.fill("#passwordDialog #password", password)
            page.click("#passwordSubmit")
        page.wait_for_selector(".textLayer span")
        page.evaluate(OPFS_PICKER)
        if stamp_it:
            add_signature(page, seal)
        time.sleep(1)
        return page

    def click(page, source, trigger=None, fail=""):
        """選原檔名按一次；回傳 (原檔內容或 None, 警示框文字)。"""
        page.evaluate("([pick, fail]) => { window.__pick = pick; window.__fail = fail; window.__done = false;"
                      " window.__alerts = []; window.__removed = false; }", [source.name, fail])
        (trigger or (lambda: page.click("#pdfstampEncrypt")))()
        page.wait_for_function("() => PDFViewerApplication._saveInProgress === false"
                               " && (window.__done || window.__alerts.length || window.__removed)", timeout=60000)
        page.wait_for_timeout(300)
        got = page.evaluate(READ_OPFS, source.name)
        return base64.b64decode(got["b64"]) if got else None, page.evaluate("window.__alerts")

    def restored(label, result, name, expected):
        data, alerts = result
        check(f"選到原檔後{label}：原檔寫回應有內容、不刪除，並告知使用者",
              data == expected and len(alerts) == 1 and name in alerts[0] and "寫回" in alerts[0] and "沒有產生檔案" not in alerts[0],
              f"{alerts} 內容={None if data is None else len(data)}/{len(expected)}")

    # 選到原檔名：先寫回原內容，之後的比對、加密期間原檔是完整的。卡在比對前的讀設定看磁碟內容。
    page = prepare(pdf)
    page.evaluate("""name => { window.__pick = name; window.__done = false; window.__gated = false;
        const get = chrome.storage.local.get.bind(chrome.storage.local);
        const gate = new Promise(release => { window.__open = release; });
        chrome.storage.local.get = async keys => { window.__gated = true; await gate; return get(keys); }; }""", pdf.name)
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__gated", timeout=60000)
    during_processing = read_opfs(page, pdf.name)
    check("選到原檔後、比對期間：原檔內容完整", during_processing == original,
          f"內容={None if during_processing is None else len(during_processing)}/{len(original)}")
    page.evaluate("() => window.__open()")
    page.wait_for_function("() => PDFViewerApplication._saveInProgress === false && window.__done", timeout=60000)
    page.close()

    # 寫回本身失敗：不往下做，走既有錯誤處理（再寫回一次並告知）。
    for label, fail in (("寫回失敗、再寫回成功", "writeback"), ("寫回一直失敗", "writeback-all")):
        page = prepare(pdf)
        data, alerts = click(page, pdf, fail=fail)
        others = page.evaluate("window.__others")
        told = len(alerts) == 1 and pdf.name in alerts[0] and "E7 RestoreFailed" in alerts[0]
        ok = data == original and "已把原本的內容寫回去" in alerts[0] if fail == "writeback" else \
            data == b"" and "寫不回去" in alerts[0] and page.evaluate(HAS_PROMPT)
        check(f"選到原檔後{label}：不寫加密版、告知使用者", told and ok and others == 0,
              f"{alerts} 內容={None if data is None else len(data)} 新內容寫入={others}")
        page.close()

    # 畫面比對不通過：原檔完好，沒有寫過新內容。
    broken_pdf = work / "覆寫壞xref.pdf"
    make_split_pdf(broken_pdf, b"")
    broken_bytes = broken_pdf.read_bytes()
    page = prepare(broken_pdf, stamp_it=False)
    result = click(page, broken_pdf)
    restored("比對不通過", result, broken_pdf.name, broken_bytes)
    check("比對不通過：錯誤代碼 E5，沒有寫入加密版",
          "E5 mismatch:content" in "".join(result[1]) and page.evaluate("window.__others") == 0, str(result[1]))
    page.close()

    page = prepare(pdf)
    restored("寫入失敗", click(page, pdf, fail="write"), pdf.name, original)
    restored("關閉寫入串流失敗", click(page, pdf, fail="close"), pdf.name, original)
    page.evaluate(BREAK_SAVE)
    restored("qpdf 失敗", click(page, pdf), pdf.name, original)
    page.evaluate(FIX_SAVE)
    data, alerts = click(page, pdf, fail="always")
    check("選到原檔後新內容寫入失敗、之後也寫不回去：一開始寫回的原內容仍在，照實告知，章仍算未存",
          data == original and not page.evaluate("window.__removed") and len(alerts) == 1
          and pdf.name in alerts[0] and "已把原本的內容寫回去" in alerts[0] and page.evaluate(HAS_PROMPT),
          f"{alerts} 內容={None if data is None else len(data)}")

    # ⌘S 一般存檔選到原檔後失敗：同樣寫回原內容，章仍算未存。
    meta_s = lambda: page.keyboard.press(f"{MOD}+s")
    for label, fail in (("⌘S 寫入失敗", "write"), ("⌘S 關閉寫入串流失敗", "close")):
        restored(label, click(page, pdf, trigger=meta_s, fail=fail), pdf.name, original)
        check(f"{label}後仍算未存（關分頁會提醒）", page.evaluate(HAS_PROMPT))
    page.evaluate("() => { const doc = PDFViewerApplication.pdfDocument; window.__origSave = doc.saveDocument.bind(doc);"
                  " doc.saveDocument = async () => { throw new Error('disk full'); }; }")
    restored("⌘S 產生文件內容失敗", click(page, pdf, trigger=meta_s), pdf.name, original)
    page.evaluate(FIX_SAVE)
    data, alerts = click(page, pdf, trigger=meta_s, fail="always")
    check("⌘S 連寫回都失敗：不刪檔、告知可能是空檔、仍算未存",
          data == b"" and not page.evaluate("window.__removed") and len(alerts) == 1
          and pdf.name in alerts[0] and "空檔" in alerts[0] and page.evaluate(HAS_PROMPT), f"{alerts} 內容={data!r}"[:300])

    # 本次工作階段已用 ⌘S 覆寫過原檔：寫回的是那一版（含章），不是舊版。
    saved, alerts = click(page, pdf, trigger=lambda: page.keyboard.press(f"{MOD}+s"))
    check("前置：⌘S 覆寫原檔成功", bool(saved) and saved != original and not alerts, str(alerts))
    restored("（已用 ⌘S 覆寫過）寫入失敗", click(page, pdf, fail="write"), pdf.name, saved)

    # 加密成功覆寫原檔：行為不變；之後再失敗，寫回的是加密版，不是未加密的舊版。
    data, alerts = click(page, pdf)
    check("選到原檔且加密成功：原檔換成加密版", bool(data) and not alerts and data != saved
          and inspect_data(data) == (True, False), str(alerts))
    restored("（已被加密版覆寫過）寫入失敗", click(page, pdf, fail="write"), pdf.name, data)
    page.close()

    # 加密另存取代原檔後，磁碟上已含章：視為已存（沒有「*」、關分頁不提醒）；另存別的檔名不算。
    unsaved = lambda: (page.title().startswith("*"), page.evaluate(HAS_PROMPT))
    page = prepare(pdf)
    data, alerts = click(page, work / "另一個-Yinji.pdf")
    check("加密另存到別的檔名：章仍算未存", bool(data) and not alerts and unsaved() == (True, True), f"{unsaved()} {alerts}")
    data, alerts = click(page, pdf)
    check("加密另存取代原檔成功：沒有「*」與離開提示", bool(data) and not alerts and unsaved() == (False, False), f"{unsaved()} {alerts}")
    page.close()

    page = prepare(pdf)
    page.evaluate("([name]) => { window.__pick = name; window.__done = false; window.__held = false;"
                  " window.__hold = new Promise(release => { window.__release = release; }); }", [pdf.name])
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__held", timeout=60000)
    check("加密處理中：對話框擋住操作", page.evaluate("document.querySelector('#pdfstampBusy')?.matches(':modal') === true"))
    # 瀏覽器仍可能強制關掉對話框（例如連按兩次 Esc）：關掉後改章，確認這條路仍算未存。
    page.evaluate("document.querySelector('#pdfstampBusy').close()")
    seal_box = box(page)
    drag(page, (seal_box["x"] + seal_box["width"] / 2, seal_box["y"] + seal_box["height"] / 2), 80, 60)
    page.evaluate("() => { window.__release(); window.__hold = null; }")
    page.wait_for_function("() => PDFViewerApplication._saveInProgress === false && window.__done", timeout=60000)
    page.wait_for_timeout(300)
    check("加密途中又改章：取代原檔成功後仍算未存", unsaved() == (True, True), str(unsaved()))
    page.close()

    # 選到原檔當下就被清空：寫完前一律視為未存；失敗且寫回成功後回到選定前的狀態。
    def during(label, fail, expected, saved_first=False):
        nonlocal page
        page = prepare(pdf)
        if saved_first:
            click(page, pdf, trigger=lambda: page.keyboard.press(f"{MOD}+s"))
        before = unsaved()
        page.evaluate("([name, fail]) => { window.__pick = name; window.__fail = fail; window.__done = false;"
                      " window.__alerts = []; window.__held = false;"
                      " window.__hold = new Promise(release => { window.__release = release; }); }", [pdf.name, fail])
        page.click("#pdfstampEncrypt")
        page.wait_for_function("() => window.__held", timeout=60000)
        check(f"加密寫入完成前（{label}）：關分頁會提醒", page.evaluate(HAS_PROMPT))
        page.evaluate("() => { window.__release(); window.__hold = null; }")
        page.wait_for_function("() => PDFViewerApplication._saveInProgress === false"
                               " && (window.__done || window.__alerts.length)", timeout=60000)
        page.wait_for_timeout(300)
        check(f"加密取代原檔（{label}）結束後的狀態", unsaved() == expected, f"選定前={before} 結束後={unsaved()}")
        page.close()

    during("⌘S 之後成功", "", (False, False), saved_first=True)
    during("⌘S 之後寫入失敗、寫回成功", "write", (False, False), saved_first=True)
    during("章未存、寫入失敗、寫回成功", "write", (True, True))
    during("⌘S 之後寫回也失敗", "always", (False, False), saved_first=True)  # 磁碟上仍是一開始寫回的那一版

    pdf.write_bytes(original)  # 前面的情境把磁碟上的原檔換掉了
    password_dialog_tests(context, pdf, seal, work, prepare, restored, click)
    pdf.write_bytes(original)

    # 來源有開啟密碼：寫回後仍須用原密碼開啟（原封不動，以及 ⌘S 之後的版本）。
    locked = work / "覆寫有密碼.pdf"
    with pymupdf.open(pdf) as document:
        document.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="source-owner", user_pw="source-user")
    original_locked = locked.read_bytes()
    page = prepare(locked, password="source-user")
    result = click(page, locked)
    restored("（來源有開啟密碼）加密失敗", result, locked.name, original_locked)
    saved, alerts = click(page, locked, trigger=lambda: page.keyboard.press(f"{MOD}+s"))
    result = click(page, locked)
    restored("（來源有開啟密碼、⌘S 之後）加密失敗", result, locked.name, saved or b"?")
    check("寫回的有密碼檔：免密碼打不開、原密碼可開", all(
        locked_ok(blob, "source-user") for blob in (result[0], saved) if blob) and bool(result[0]))
    page.close()
    pdf.write_bytes(original)


def inspect_data(data):
    """(是否 AES-256, 是否需要開啟密碼)"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        return "256" in (document.metadata.get("encryption") or ""), bool(document.needs_pass)


def locked_ok(data, password):
    with pymupdf.open(stream=data, filetype="pdf") as document:
        return bool(document.needs_pass) and document.authenticate(password) > 0


# ---- 文件內容視窗的安全性資訊 ----

SEC_IDS = ("yinjiSecEncryption", "yinjiSecPassword", "yinjiSecPermissions", "yinjiSecSignature")
# 順序同 SEC_IDS
SEC_PLAIN = ["未加密", "不需要", "全部允許", "未偵測到"]
SEC_LOCKED = "列印：允許\n複製：不允許\n修改：不允許\n加註：不允許\n填表：不允許"


def make_signature_pdf(path, signed):
    """簽章欄位；signed 時欄位帶簽章字典（內容是假的，只用來測「有無」）。"""
    make_pdf(path)
    with pymupdf.open(path) as document:
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "sig"
        widget.rect = pymupdf.Rect(72, 150, 300, 180)
        field = document[0].add_widget(widget).xref
        document.xref_set_key(field, "FT", "/Sig")
        if signed:
            value = document.get_new_xref()
            document.update_object(
                value, "<</Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached"
                " /ByteRange [0 10 20 10] /Contents <3000>>>")
            document.xref_set_key(field, "V", f"{value} 0 R")
        document.xref_set_key(document.pdf_catalog(), "AcroForm/SigFlags", "3")
        document.saveIncr()


def security_rows(context, path, password=None):
    """開檔→工具選單「文件內容」→回傳安全性四欄的文字。"""
    page = context.new_page()
    page.goto(path.as_uri())
    if password:
        page.wait_for_selector("#passwordDialog[open] #password", timeout=30000)
        page.fill("#passwordDialog #password", password)
        page.click("#passwordSubmit")
    page.wait_for_selector(".textLayer span")
    page.click("#secondaryToolbarToggleButton")
    page.click("#documentProperties")
    page.wait_for_function("() => !['', '-'].includes(document.getElementById('yinjiSecSignature')?.textContent ?? '')")
    rows = [page.text_content(f"#{ident}") for ident in SEC_IDS]
    labels = page.eval_on_selector_all(
        "#documentPropertiesDialog .row:has(p[id^=yinjiSec]) > span", "spans => spans.map(s => s.textContent)")
    page.screenshot(path=SHOTS / f"8-文件內容-{path.stem}.png")
    page.close()
    return labels, rows


def security_tests(context, work):
    plain = work / "安全-未加密.pdf"
    make_pdf(plain)
    labels, rows = security_rows(context, plain)
    check("文件內容：安全性四欄標籤（中文）", labels == ["加密：", "開啟密碼：", "權限：", "數位簽章："], str(labels))
    check("文件內容：未加密檔", rows == SEC_PLAIN, str(rows))

    rows = security_rows(context, ENC / "none.pdf")[1]
    check("文件內容：加密另存的檔重新開啟顯示已加密、免密碼、僅可列印",
          rows == ["已加密", "不需要", SEC_LOCKED, "未偵測到"], str(rows))

    locked = work / "安全-有密碼.pdf"
    with pymupdf.open(plain) as document:
        document.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="source-owner", user_pw="source-user",
                      permissions=PERM_PRINT | PERM_FORM)
    rows = security_rows(context, locked, password="source-user")[1]
    check("文件內容：有開啟密碼的檔（僅低解析度列印、可填表）",
          rows == ["已加密", "需要", "列印：僅低解析度\n複製：不允許\n修改：不允許\n加註：不允許\n填表：允許", "未偵測到"], str(rows))

    for label, signed, expected in (("含簽章", True, "有（未驗證是否有效）"), ("只有空白簽章欄位", False, "未偵測到")):
        path = work / f"安全-{label}.pdf"
        make_signature_pdf(path, signed)
        rows = security_rows(context, path)[1]
        check(f"文件內容：{label}", rows == [*SEC_PLAIN[:3], expected], str(rows))


def encrypt_tests(pw, work):
    ENC.mkdir(parents=True, exist_ok=True)
    seal = work / "加密假章.png"
    make_seal(seal)
    pdf = work / "加密 測試.pdf"
    make_pdf(pdf)
    original = pdf.read_bytes()
    context = launch(pw, str(work / "profile-enc"))
    allow_file_access(context)
    context.add_init_script(f"({RECORD_RANDOM})()")
    console = []
    context.on("console", lambda message: console.append(message.text))

    def hook_workers(page):
        def on_worker(worker):
            try:
                worker.on("console", lambda message: console.append(message.text))
            except Exception:  # 這版 Playwright 的 Worker 沒有 console 事件
                pass
        page.on("worker", on_worker)

    context.on("page", hook_workers)
    secrets = {"owner": [], "prompt": [PROMPT_PW, PROMPT_PW_NFKC]}
    # 固定密碼本來就存在 storage，只掃 console（含 Worker）與警示框。
    console_only = [SAME_PW, FIXED_PW, FIXED_PW_NFKC, FIXED_OWNER]
    dumps = []
    texts = []  # 所有給使用者看的警示框文字，洩漏掃描用

    settings = settings_page(context)
    footer = settings.evaluate("() => [...document.querySelectorAll('.yj-footer a')].map(a => a.href)")
    footer_text = settings.inner_text(".yj-footer").lower()
    check("頁尾贊助連結只有新的 Ko-fi，沒有其他贊助方式與舊帳號",
          footer == ["https://ko-fi.com/vevadev"] and "pay" + "pal" not in footer_text and "ai" + "kenlin" not in footer_text, str(footer))
    check("開啟密碼三選一，預設不設", settings.locator('input[name="yinji-open"]').count() == 3
          and settings.is_checked('input[name="yinji-open"][value="none"]')
          and not settings.is_visible("#yinji-fixed-password") and not settings.is_visible("#yinji-warn-prompt")
          and not settings.is_visible("#yinji-warn-fixed") and not settings.is_visible("#yinji-warn-same"))
    settings.check('input[name="yinji-open"][value="prompt"]')
    check("警語：選每次輸入時顯示", settings.is_visible("#yinji-warn-prompt")
          and "忘記就無法開啟" in settings.inner_text("#yinji-warn-prompt")
          and not settings.is_visible("#yinji-fixed-password"))
    settings.check('input[name="yinji-open"][value="fixed"]')
    check("警語：選固定一組時顯示密碼欄與說明", settings.is_visible("#yinji-fixed-password")
          and settings.get_attribute("#yinji-fixed-password", "type") == "password"
          and settings.is_visible("#yinji-warn-fixed") and not settings.is_visible("#yinji-warn-prompt"))
    settings.check('input[name="yinji-open"][value="none"]')
    check("警語：擁有者密碼沒填時顯示", settings.is_visible("#yinji-warn-owner")
          and "權限限制日後無法解除" in settings.inner_text("#yinji-warn-owner"))
    settings.fill("#yinji-owner-password", "x")
    check("警語：擁有者密碼填了就不顯示", not settings.is_visible("#yinji-warn-owner"))
    settings.fill("#yinji-owner-password", "")
    settings.dispatch_event("#yinji-owner-password", "change")
    check("選項頁沒有後綴、除錯欄位", settings.locator("#yinji-suffix, #yinji-debug").count() == 0)
    worker = extension_worker(context)
    level = worker.evaluate("chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' }).then(() => 'ok', e => String(e))")
    # 選項頁的 change 處理器是不等待地寫入 storage；機器忙（平行跑）時上面那行填空值的寫入可能還沒落地，等它落地再讀。
    try:
        settings.wait_for_function("async () => (await chrome.storage.local.get('yinjiOwnerPassword')).yinjiOwnerPassword === ''", polling=200, timeout=10000)
    except Exception:
        pass
    owner = settings.evaluate("chrome.storage.local.get('yinjiOwnerPassword').then(v => v.yinjiOwnerPassword)")
    check("storage.local 可設為僅擴充功能頁面存取（TRUSTED_CONTEXTS），設定頁讀寫照常", level == "ok" and owner == "", f"setAccessLevel={level!r} 讀回={owner!r}")
    settings.close()

    # --- 沒填擁有者密碼：每次隨機 ---
    page = encrypted_page(context, pdf, seal)
    check("工具列有「加密另存」按鈕", page.is_visible("#pdfstampEncrypt")
          and page.get_attribute("#pdfstampEncrypt", "title") == "加密另存")
    page.evaluate("""() => { window.__busy = false; new MutationObserver(() => {
        if (document.querySelector('#pdfstampBusy[open]')) window.__busy = true;
    }).observe(document.body, { childList: true, subtree: true, attributes: true }); }""")
    call, data = encrypt_click(page)
    check("加密另存：處理期間顯示「處理中」", page.evaluate("window.__busy"))
    check("按鈕立即開存檔視窗且保有使用者手勢", call is not None and call["active"], str(call))
    check("建議檔名＝原檔名＋-Yinji＋.pdf", call and call["name"] == "加密 測試-Yinji.pdf", str(call))
    check("按一下→選位置→完成，沒有其他對話框", data is not None and page.locator("dialog[open]").count() == 0)
    (ENC / "none.pdf").write_bytes(data or b"")
    ok, detail = inspect_encrypted(ENC / "none.pdf") if data else (False, "沒有輸出")
    check("免密碼可開、AES-256、僅可列印、章已壓平", ok, detail)
    check("原檔未被改動", pdf.read_bytes() == original)
    rand = page.evaluate("window.__rand || []")
    secrets["owner"] += rand
    check("擁有者密碼每次隨機（32 位元組）", len(rand) == 1, str(len(rand)))
    # 第二次：新的隨機值
    call, data2 = encrypt_click(page)
    rand2 = page.evaluate("window.__rand || []")
    secrets["owner"] += rand2
    check("第二次加密用另一組隨機擁有者密碼", len(rand2) == 2 and rand2[0] != rand2[1])
    dumps.append(page.evaluate(STORAGE_DUMP))
    check("沒有警告或錯誤框", not page.evaluate("window.__alerts.length"))
    check("真實瀏覽器支援 FileSystemFileHandle.remove（失敗時能刪空檔）",
          page.evaluate("'remove' in FileSystemFileHandle.prototype"))
    check("remove() 實際刪得掉檔案（OPFS 實測）", page.evaluate(
        """async () => {
          const dir = await navigator.storage.getDirectory();
          const handle = await dir.getFileHandle("remove-test.txt", { create: true });
          await handle.remove();
          return await dir.getFileHandle("remove-test.txt").then(() => false, () => true);
        }"""))

    # --- qpdf 有警告但成功（結束碼 3）：不得當成失敗 ---
    # fixtures/qpdf-warning-offset0.pdf 的 xref 有一筆 offset 0（macOS Quartz 產生的 PDF 常見），
    # WASM qpdf（12.2.0 與 12.4.3 皆然）對它加密回 exit 3「operation succeeded with warnings」（2026-12-10 實測）。
    warn_pdf = work / "警告 測試.pdf"
    warn_pdf.write_bytes((HERE / "fixtures" / "qpdf-warning-offset0.pdf").read_bytes())
    warn_page = encrypted_page(context, warn_pdf, seal)
    call, warn_data = encrypt_click(warn_page)
    (ENC / "warn.pdf").write_bytes(warn_data or b"")
    ok, detail = inspect_encrypted(ENC / "warn.pdf") if warn_data else (False, "沒有輸出")
    check("qpdf 有警告但成功（exit 3）：加密另存成功、讀回驗證通過、AES-256、章已壓平",
          ok and not warn_page.evaluate("window.__alerts.length"), f"{detail} alerts={warn_page.evaluate('window.__alerts')}")
    secrets["owner"] += warn_page.evaluate("window.__rand || []")
    warn_page.close()

    # --- 失敗路徑：寫入失敗、畸形 PDF、讀回驗證、Worker 卡住／訊息錯誤／載入失敗、取消存檔視窗 ---
    def failed(name, code, extra=True):
        alerts = page.evaluate("window.__alerts")
        texts.extend(alerts)
        check(name, extra and alerts == [with_code(FAIL_TEXT, code)] and page.evaluate("window.__removed")
              and not page.evaluate("window.__saved")
              and page.evaluate("PDFViewerApplication._saveInProgress") is False, str(alerts))

    page.evaluate("window.__mode = 'fail'")
    call, data = encrypt_click(page)
    failed("寫入失敗：刪空檔、固定錯誤文字加階段代碼、可再存", "E8 QuotaExceededError",
           data is None and page.evaluate("window.__aborted"))
    # 刪不掉空檔（不支援 remove）：不可謊稱沒有產生檔案，要告知檔名。
    page.evaluate("window.__mode = 'noremove'")
    call, data = encrypt_click(page)
    alerts = page.evaluate("window.__alerts")
    check("無法刪空檔：如實告知檔名，不說沒有產生檔案",
          data is None and not page.evaluate("window.__removed")
          and alerts == [with_code("加密另存失敗，而且瀏覽器無法自動刪除已建立的空檔案「加密 測試-Yinji.pdf」，請自行刪除。",
                                   "E8 QuotaExceededError")], str(alerts))
    texts.extend(alerts)
    page.evaluate("window.__mode = 'ok'")
    # 畸形（截斷）PDF 與密碼洩漏：qpdf 失敗時，隨機擁有者密碼不得出現在 console／storage。
    page.evaluate(
        """() => { const doc = PDFViewerApplication.pdfDocument; window.__origSave = doc.saveDocument.bind(doc);
          doc.saveDocument = async () => (await window.__origSave()).slice(0, 200); }"""
    )
    call, data = encrypt_click(page)
    secrets["owner"] += page.evaluate("window.__rand || []")
    failed("畸形（截斷）PDF：qpdf 失敗，刪空檔、固定錯誤文字", "E4 exit-2-no-output", data is None)
    dumps.append(page.evaluate(STORAGE_DUMP))
    page.evaluate("() => { PDFViewerApplication.pdfDocument.saveDocument = window.__origSave; }")
    # Worker 卡住：極短逾時，要 terminate 並失敗。
    page.evaluate(
        """() => { window.__RealWorker = window.Worker; window.yinjiWorkerTimeoutMs = 500;
          window.Worker = class { postMessage() {} terminate() { window.__terminated = (window.__terminated || 0) + 1; } }; }"""
    )
    call, data = encrypt_click(page)
    failed("Worker 卡住：逾時後 terminate、刪空檔、固定錯誤文字", "E6 worker-timeout",
           data is None and page.evaluate("window.__terminated") == 1)
    # messageerror
    page.evaluate(
        """() => { window.Worker = class { postMessage() { setTimeout(() => this.onmessageerror(new Event("messageerror")), 20); }
          terminate() { window.__terminated = (window.__terminated || 0) + 1; } }; }"""
    )
    call, data = encrypt_click(page)
    failed("Worker onmessageerror：terminate、刪空檔、固定錯誤文字", "E6 worker-messageerror", data is None and page.evaluate("window.__terminated") == 2)
    page.evaluate("() => { window.Worker = window.__RealWorker; delete window.yinjiWorkerTimeoutMs; }")
    # 讀回驗證：讓加密那次呼叫的列印權限變成不可列印，必須被擋下。
    page.evaluate(
        """() => { window.__RealWorker = window.Worker;
          window.Worker = class extends window.__RealWorker {
            postMessage(message, transfer) {
              if (message.args) message.args = message.args.map(a => a === "--print=full" ? "--print=none" : a);  // pdf.js 自己的 Worker 沒有 args
              super.postMessage(message, transfer);
            }
          }; }"""
    )
    call, data = encrypt_click(page)
    failed("讀回驗證：權限不符就擋下，刪空檔", "E5 mismatch:cap.printhigh,cap.printlow", data is None)
    page.evaluate("() => { window.Worker = window.__RealWorker; }")
    dumps.append(page.evaluate(STORAGE_DUMP))
    page.evaluate(
        """() => { const Original = window.Worker;
          window.Worker = function () { return new Original(chrome.runtime.getURL("content/web/nope.js")); }; }"""
    )
    call, data = encrypt_click(page)
    failed("引擎載入失敗：刪空檔、只顯示固定錯誤文字", "E6 worker-error", data is None)
    page.reload()
    page.wait_for_selector(".textLayer span")
    page.evaluate(FAKE_PICKER)
    page.evaluate("window.__mode = 'cancel'")
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; }")
    expire_activation(page)
    page.click("#pdfstampEncrypt")
    time.sleep(2)
    check("取消存檔視窗：什麼都不做、無錯誤框",
          not page.evaluate("window.__saved") and not page.evaluate("window.__alerts.length")
          and page.evaluate("window.__calls.length") == 1)
    page.close()

    # --- 資料夾失效且使用者啟動狀態已過期：顯示「資料夾無法使用」，不被通用失敗訊息蓋掉 ---
    settings = settings_page(context)
    settings.evaluate(
        """async () => {
          window.showDirectoryPicker = async () =>
            (await navigator.storage.getDirectory()).getDirectoryHandle("fake-folder", { create: true });
          document.getElementById("pdfstamp-choose").click();
        }"""
    )
    settings.wait_for_function("() => document.getElementById('pdfstamp-folder').textContent === 'fake-folder'")
    page = encrypted_page(context, pdf, seal)
    page.evaluate("window.__mode = 'stale-slow'")
    page.evaluate("() => { window.__alerts = []; window.__calls = []; }")
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__alerts.length", timeout=30000)
    check("資料夾失效：顯示「預設存檔資料夾無法使用」而非通用失敗訊息",
          page.evaluate("window.__alerts") == ["預設存檔資料夾無法使用，已改回桌面"], str(page.evaluate("window.__alerts")))
    page.close()
    settings.click("#pdfstamp-reset")
    settings.wait_for_timeout(800)
    settings.close()

    # --- 超長原檔名：後綴保留、總長不超過 255 位元組 ---
    # Windows 整條路徑上限 260 字元（MAX_PATH）：250 個 ASCII 字會讓 make_pdf 寫不了檔。
    # 改用 90 個中文字（270 位元組、才 94 字元），仍超過 255 位元組，截斷邏輯一樣會被測到。
    long_pdf = work / (("長" * 90 if sys.platform == "win32" else "L" * 250) + ".pdf")
    make_pdf(long_pdf)
    page = encrypted_page(context, long_pdf, seal)
    call, data = encrypt_click(page)
    name = call["name"] if call else ""
    check("超長原檔名：截原檔名、保留後綴、不超過 255 位元組",
          name.endswith("-Yinji.pdf") and len(name.encode()) <= 255 and name != long_pdf.name, f"{len(name.encode())} {name[-20:]}")
    page.close()

    # --- 嵌在網頁裡的檢視器（iframe）：不給加密按鈕 ---
    site = work / "site-enc"
    site.mkdir()
    make_pdf(site / "a.pdf")
    (site / "i.html").write_text('<iframe src="a.pdf" width="800" height="600"></iframe>')

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = QuietServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = settings_page(context)
    page.evaluate(
        f"""() => {{ const frame = document.createElement("iframe");
          frame.src = chrome.runtime.getURL("content/web/viewer.html") + "?file=" + encodeURIComponent("http://127.0.0.1:{server.server_port}/a.pdf");
          frame.width = 800; frame.height = 600; document.body.append(frame); }}"""
    )
    frame = None
    hidden = False
    for _ in range(40):
        frame = next((f for f in page.frames if f != page.main_frame and f.url.startswith("chrome-extension://")), None)
        if frame:
            try:
                hidden = (frame.evaluate("getComputedStyle(document.getElementById('pdfstampEncrypt')).display") == "none"
                          and frame.evaluate("getComputedStyle(document.getElementById('pdfstampSecondaryEncrypt')).display") == "none")
            except Exception:
                hidden = False
            if hidden:
                break
        page.wait_for_timeout(500)
    check("iframe 內的檢視器：加密按鈕不顯示", frame is not None and hidden, str([f.url[:80] for f in page.frames]))
    page.close()
    server.shutdown()

    # --- 固定擁有者密碼 ---
    set_options(context, owner=FIXED_OWNER)
    page = encrypted_page(context, pdf, seal)
    call, data = encrypt_click(page)
    (ENC / "owner.pdf").write_bytes(data or b"")
    ok, detail = inspect_encrypted(ENC / "owner.pdf") if data else (False, "沒有輸出")
    check("固定擁有者密碼：仍免密碼可開、僅可列印、章已壓平", ok, detail)
    check("固定擁有者密碼時不產生隨機值", page.evaluate("window.__rand || []") == [])
    with pymupdf.open(ENC / "owner.pdf") as document:
        owner_ok = document.authenticate(FIXED_OWNER) in (4, 6)
    check("固定擁有者密碼可解鎖（擁有者權限）", owner_ok)
    page.close()
    set_options(context, owner="")

    # --- 固定模式沒設密碼、開啟密碼＝擁有者密碼：開存檔視窗之前就擋下，不建空檔 ---
    def blocked(label, expected):
        page = encrypted_page(context, pdf, seal)
        encrypt_click(page)
        alerts = page.evaluate("window.__alerts")
        texts.extend(alerts)
        check(label, page.evaluate("window.__calls.length") == 0 and alerts == [expected]
              and not page.evaluate("window.__removed"), str(alerts))
        page.close()

    set_options(context, mode="fixed")
    blocked("固定模式沒設密碼：開存檔視窗前就擋下，不建檔", NO_FIXED_TEXT)
    set_options(context, owner=SAME_PW)
    set_options(context, fixed=SAME_PW)
    settings = settings_page(context)
    check("選項頁：開啟密碼等於擁有者密碼時顯示提示", settings.is_visible("#yinji-warn-owner") is False
          and settings.evaluate("chrome.storage.local.get(['yinjiOpenPassword', 'yinjiOwnerPassword'])") == {"yinjiOwnerPassword": SAME_PW})
    settings.fill("#yinji-fixed-password", SAME_PW)
    check("選項頁：衝突提示文字", settings.is_visible("#yinji-warn-same")
          and settings.inner_text("#yinji-warn-same") == SAME_TEXT)
    # 直接寫進 storage（繞過選項頁），按鈕要在開存檔視窗之前擋下。
    settings.evaluate("pw => chrome.storage.local.set({ yinjiOpenPassword: pw })", SAME_PW)
    settings.wait_for_timeout(300)
    settings.close()
    blocked("固定模式開啟密碼＝擁有者密碼：開存檔視窗前就擋下，不建檔", SAME_TEXT)
    settings = settings_page(context)
    settings.evaluate("chrome.storage.local.remove(['yinjiOpenPassword', 'yinjiOwnerPassword'])")
    settings.close()

    # --- 固定一組開啟密碼＋固定擁有者密碼 ---
    set_options(context, mode="fixed", fixed=FIXED_PW, owner=FIXED_OWNER)
    page = encrypted_page(context, pdf, seal)
    call, data = encrypt_click(page)
    check("固定密碼：自動套用，不跳對話框", data is not None and page.locator("dialog[open]").count() == 0
          and call["active"] and call["name"] == "加密 測試-Yinji.pdf", str(call))
    (ENC / "fixed.pdf").write_bytes(data or b"")
    ok, detail = inspect_encrypted(ENC / "fixed.pdf", FIXED_PW_NFKC) if data else (False, "沒有輸出")
    check("固定密碼：無密碼打不開、用（NFKC 後的）密碼可開、章已壓平", ok, detail)
    check("固定擁有者密碼時不產生隨機值", page.evaluate("window.__rand || []") == [])
    # 讀回驗證的「無密碼打不開」：讓那次呼叫偷偷帶上密碼（開得起來），必須被擋下。
    page.evaluate(
        """pw => { window.__RealWorker = window.Worker;
          window.Worker = class extends window.__RealWorker {
            postMessage(message, transfer) {
              if (message.args?.includes("--show-npages")) message.args.push(`--password=${pw}`);
              super.postMessage(message, transfer);
            }
          }; }""", FIXED_PW_NFKC)
    encrypt_click(page)
    alerts = page.evaluate("window.__alerts")
    texts.extend(alerts)
    check("讀回驗證：無密碼開得起來就擋下，刪空檔",
          alerts == [with_code(FAIL_TEXT, "E5 no-password-open-exit-0")] and page.evaluate("window.__removed")
          and not page.evaluate("window.__saved"), str(alerts))
    page.evaluate("() => { window.Worker = window.__RealWorker; }")
    # 開啟密碼＝擁有者密碼（用 get 的替身繞過提前擋下）：讀回驗證也要擋下。
    page.evaluate(
        """pw => { const area = chrome.storage.local; const original = area.get.bind(area);
          area.get = async keys => Array.isArray(keys) && keys.includes("yinjiOpenPassword")
            ? { yinjiOpenPassword: pw, yinjiOwnerPassword: pw } : original(keys); }""", SAME_PW)
    encrypt_click(page)
    alerts = page.evaluate("window.__alerts")
    texts.extend(alerts)
    check("讀回驗證：開啟密碼等於擁有者密碼就擋下，刪空檔、不洩漏密碼",
          len(alerts) == 1 and "E5 mismatch:" in alerts[0] and "ownerpasswordmatched" in alerts[0]
          and SAME_PW not in alerts[0] and page.evaluate("window.__removed"), str(alerts))
    page.close()

    # --- 每次輸入 ---
    set_options(context, mode="prompt", owner="")
    page = encrypted_page(context, pdf, seal)
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; }")
    page.click("#pdfstampEncrypt")
    page.wait_for_selector("#pdfstampPasswordDialog[open]")
    SHOTS.mkdir(exist_ok=True)
    page.screenshot(path=SHOTS / "ui-密碼框.png")
    below = page.locator("#pdfstampPromptCancel").bounding_box()
    above = page.locator("#pdfstampPromptOk").bounding_box()
    # 2026-12-31 改版：單一藍色主按鈕整列在上，「取消」是下方的文字按鈕。
    check("密碼框：主按鈕在上、取消在下，同寬", above["y"] + above["height"] <= below["y"]
          and abs(below["x"] - above["x"]) < 1 and abs(below["width"] - above["width"]) < 1, f"{above} {below}")
    check("每次輸入：先問密碼、此時還沒開存檔視窗", page.evaluate("window.__calls.length") == 0)
    check("對話框顯示警語", "忘記就無法開啟" in page.inner_text("#pdfstampPromptWarning"))
    page.screenshot(path=SHOTS / "9-開啟密碼對話框.png")
    page.click("#pdfstampPromptOk")
    check("沒輸入密碼時擋下", "請輸入密碼" in page.inner_text("#pdfstampPromptError"))
    page.fill("#pdfstampPw1", "aaa")
    page.fill("#pdfstampPw2", "bbb")
    page.click("#pdfstampPromptOk")
    placed = page.evaluate("""() => [document.getElementById('pdfstampPromptError').previousElementSibling.id,
      document.getElementById('pdfstampPw2').getAttribute('aria-invalid'),
      document.getElementById('pdfstampPw1').getAttribute('aria-invalid')]""")
    check("密碼框：錯誤寫在出錯欄位下方", placed == ["pdfstampPw2", "true", None], str(placed))
    check("兩次輸入不一致時擋下", "不一致" in page.inner_text("#pdfstampPromptError")
          and page.is_visible("#pdfstampPasswordDialog"))
    # 章是選取狀態時，密碼欄的按鍵與貼上不得被編輯器拿去用。
    page.fill("#pdfstampPw1", "abc")
    page.press("#pdfstampPw1", f"{MOD}+a")
    page.press("#pdfstampPw1", "Backspace")
    check("密碼欄：全選＋刪除作用在欄位，不刪章",
          page.input_value("#pdfstampPw1") == "" and page.locator(".stampEditor").count() == 1,
          f"欄位={page.input_value('#pdfstampPw1')!r} 章={page.locator('.stampEditor').count()}")
    page.type("#pdfstampPw1", "a b")
    page.press("#pdfstampPw1", "ArrowLeft")
    page.type("#pdfstampPw1", "x")
    check("密碼欄：空白鍵與方向鍵可用", page.input_value("#pdfstampPw1") == "a xb", repr(page.input_value("#pdfstampPw1")))
    check("密碼欄：可以貼上", page.evaluate(
        """() => { const data = new DataTransfer(); data.setData("text/plain", "p");
          const event = new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true });
          document.getElementById("pdfstampPw1").dispatchEvent(event);
          return !event.defaultPrevented; }"""))
    page.fill("#pdfstampPw1", PROMPT_PW)
    page.fill("#pdfstampPw2", PROMPT_PW)
    expire_activation(page)  # 打字超過 user activation 時限：以按下確定當下的手勢開存檔視窗
    page.press("#pdfstampPw2", "Enter")
    page.wait_for_function("() => window.__saved || window.__alerts.length", timeout=60000)
    call = page.evaluate("window.__calls[0]")
    check("每次輸入：按 Enter 送出後開存檔視窗且保有使用者手勢", call is not None and call["active"], str(call))
    saved = page.evaluate("window.__saved")
    (ENC / "prompt.pdf").write_bytes(base64.b64decode(saved) if saved else b"")
    ok, detail = inspect_encrypted(ENC / "prompt.pdf", PROMPT_PW_NFKC) if saved else (False, "沒有輸出")
    check("每次輸入：無密碼打不開、用（NFKC 後的）密碼可開、章已壓平", ok, detail)
    check("對話框關閉後移除", page.locator("#pdfstampPasswordDialog").count() == 0)
    secrets["owner"] += page.evaluate("window.__rand || []")
    dumps.append(page.evaluate(STORAGE_DUMP))
    page.close()
    # 每次輸入的密碼等於固定擁有者密碼：對話框直接擋下。
    set_options(context, owner=FIXED_OWNER)
    page = encrypted_page(context, pdf, seal)
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; }")
    page.click("#pdfstampEncrypt")
    answer_dialog(page, FIXED_OWNER)
    check("每次輸入的密碼＝擁有者密碼：對話框擋下並提示", page.inner_text("#pdfstampPromptError") == SAME_TEXT
          and page.is_visible("#pdfstampPasswordDialog"))
    page.keyboard.press("Escape")
    page.wait_for_function("() => PDFViewerApplication._saveInProgress === false")
    page.wait_for_timeout(500)
    check("擋下後按 Esc：不開存檔視窗、無輸出、無錯誤框",
          page.evaluate("window.__calls.length") == 0 and not page.evaluate("window.__saved")
          and not page.evaluate("window.__alerts.length"))
    dumps.append(page.evaluate(STORAGE_DUMP))
    page.close()
    set_options(context, mode="none", owner="")

    security_tests(context, work)

    # --- 洩漏掃描：console、storage、IndexedDB、警示框找不到任何密碼 ---
    everything = "\n".join(console) + "\n" + "\n".join(dumps) + "\n" + "\n".join(texts)
    leaked = [kind for kind, values in secrets.items() for value in values if value and contains_secret(everything, value)]
    leaked += ["固定" for value in console_only if contains_secret("\n".join(console) + "\n".join(texts), value)]
    check("掃描 console／storage／IndexedDB／警示框：沒有每次輸入的密碼與擁有者密碼",
          not leaked and len(secrets["owner"]) >= 2 and len(texts) >= 10, f"leaked={leaked} owner樣本={len(secrets['owner'])} 文字={len(texts)}")
    check("console 沒有任何 yinji 開頭的行", not [c for c in console if c.lower().startswith("yinji")])
    for name in ("none", "warn", "owner", "fixed", "prompt"):
        blob = (ENC / f"{name}.pdf").read_bytes()
        found = any(v.encode(e) in blob for v in [*secrets["owner"], *secrets["prompt"], *console_only]
                    for e in ("utf-8", "utf-16-le"))
        check(f"輸出檔 {name}.pdf 不含明文密碼", not found)
    extension_errors(context, "加密另存")
    context.close()


def overwrite_group(pw, work):
    """覆寫原檔情境（overwrite_tests）：獨立成一組、自己的瀏覽器，才能和其他加密情境平行跑。"""
    seal = work / "加密假章.png"
    make_seal(seal)
    pdf = work / "加密 測試.pdf"
    make_pdf(pdf)
    context = launch(pw, str(work / "profile-overwrite"))
    allow_file_access(context)
    overwrite_tests(context, pdf, seal, work)
    context.close()


# 不假造 picker 內容：存檔視窗回傳 OPFS 的真 FileSystemFileHandle（createWritable／write／close／remove 都是瀏覽器實作），
# 只有「開視窗」這一步由測試代替。mode：ok、no-writable（createWritable 丟 NotAllowedError）。
REAL_HANDLE_PICKER = """() => {
  window.__alerts = [];
  window.__closed = false;
  window.__removed = false;
  window.__mode = "ok";
  window.alert = text => window.__alerts.push(text);
  window.showSaveFilePicker = async options => {
    const dir = await navigator.storage.getDirectory();
    const real = await dir.getFileHandle(options.suggestedName, { create: true });
    window.__handleName = options.suggestedName;
    return {
      name: real.name,
      createWritable: async () => {
        if (window.__mode === "no-writable") throw new DOMException("denied", "NotAllowedError");
        const writable = await real.createWritable();
        const close = writable.close.bind(writable);
        writable.close = async () => { await close(); window.__closed = true; };
        return writable;
      },
      remove: async () => { await real.remove(); window.__removed = true; },
    };
  };
}"""

READ_OPFS = """async name => {
  const dir = await navigator.storage.getDirectory();
  try {
    const file = await (await dir.getFileHandle(name)).getFile();
    const bytes = new Uint8Array(await file.arrayBuffer());
    let text = "";
    for (const byte of bytes) text += String.fromCharCode(byte);
    return { size: bytes.length, b64: btoa(text) };
  } catch (reason) {
    return null;
  }
}"""


def draw_ink(page):
    """用 PDF.js 的繪圖工具在第一頁畫兩筆（Ink 註解，不是章）。"""
    page.click("#editorInkButton")
    time.sleep(1)
    area = page.locator(".page").first.bounding_box()
    x0, y0 = area["x"] + area["width"] * 0.3, area["y"] + area["height"] * 0.4
    for dy in (0, 60):
        page.mouse.move(x0, y0 + dy)
        page.mouse.down()
        for step in range(1, 12):
            page.mouse.move(x0 + step * 18, y0 + dy + (step % 3) * 12, steps=2)
        page.mouse.up()
        time.sleep(0.4)
    page.click("#editorInkButton")  # 面板在畫第一筆時已收起，這下是重新打開
    page.click("#editorInkButton")  # 關掉繪圖模式，筆畫才算定稿
    time.sleep(1)


def ink_tests(pw, work):
    """含繪圖（Ink）註解、不假造 picker 內容的加密另存。"""
    ENC.mkdir(parents=True, exist_ok=True)
    pdf = work / "繪圖 測試.pdf"
    make_pdf(pdf)
    context = launch(pw, str(work / "profile-ink"))
    allow_file_access(context)
    console = []
    context.on("console", lambda message: console.append(message.text))
    def prepare(source=pdf):
        page = context.new_page()
        page.goto(source.as_uri())
        page.wait_for_selector(".page canvas")
        page.evaluate(REAL_HANDLE_PICKER)
        draw_ink(page)
        stored = page.evaluate("PDFViewerApplication.pdfDocument.annotationStorage.size")
        expire_activation(page)  # 讓使用者手勢過期，之後的點擊才是新的手勢
        return page, stored

    page, stored = prepare()
    check("繪圖註解已進入 annotationStorage", stored >= 1, str(stored))
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__closed || window.__alerts.length", timeout=60000)
    page.wait_for_timeout(300)
    alerts = page.evaluate("window.__alerts")
    name = page.evaluate("window.__handleName")
    got = page.evaluate(READ_OPFS, name)
    check("繪圖（Ink）註解：真 FileSystemFileHandle 加密另存成功、無錯誤框", got is not None and got["size"] > 0 and not alerts,
          f"alerts={alerts} console={[c for c in console if 'yinji' in c]}")
    if got and got["size"]:
        path = ENC / "ink.pdf"
        path.write_bytes(base64.b64decode(got["b64"]))
        with pymupdf.open(path) as document:
            info = document.metadata.get("encryption") or ""
            page0 = document[0]
            annots = len(list(page0.annots()))
            pixmap = page0.get_pixmap(dpi=100, clip=pymupdf.Rect(0, 250, 612, 420))
        dark = sum(1 for i in range(0, len(pixmap.samples), pixmap.n) if sum(pixmap.samples[i : i + 3]) < 200)
        check("繪圖註解輸出：AES-256、註解已壓平（無註解物件）且筆畫仍看得到", "AES" in info and annots == 0 and dark > 100,
              f"{info} annots={annots} dark={dark}")
    page.close()

    # 不同來源的 PDF（物件串流／xref 串流、macOS Quartz 產生）畫一筆後同樣要能加密另存。
    packed = work / "物件串流.pdf"
    document = pymupdf.open(pdf)
    document.save(packed, garbage=4, deflate=True, use_objstms=1)
    variants = [("物件串流＋xref 串流", packed)]
    image = work / "quartz.png"
    Image.new("RGB", (600, 800), (250, 250, 240)).save(image)
    quartz = work / "quartz.pdf"
    made = subprocess.run(["sips", "-s", "format", "pdf", str(image), "--out", str(quartz)], capture_output=True) if MAC else None
    if made and made.returncode == 0 and quartz.exists():
        variants.append(("macOS Quartz（sips）", quartz))
    for label, source in variants:
        page, _ = prepare(source)
        page.click("#pdfstampEncrypt")
        page.wait_for_function("() => window.__closed || window.__alerts.length", timeout=60000)
        page.wait_for_timeout(300)
        alerts = page.evaluate("window.__alerts")
        got = page.evaluate(READ_OPFS, page.evaluate("window.__handleName"))
        check(f"繪圖註解＋{label}：加密另存成功", got is not None and got["size"] > 0 and not alerts,
              f"alerts={alerts} console={[c for c in console if 'yinji' in c]}")
        page.close()

    # createWritable 失敗（例如沒有寫入權限）：刪空檔、固定句加 E7、不留檔案
    page, _ = prepare()
    page.evaluate("window.__mode = 'no-writable'")
    page.click("#pdfstampEncrypt")
    page.wait_for_function("() => window.__alerts.length", timeout=60000)
    page.wait_for_timeout(300)
    alerts = page.evaluate("window.__alerts")
    left = page.evaluate(READ_OPFS, page.evaluate("window.__handleName"))
    check("createWritable 失敗（E7）：刪空檔、固定句加階段代碼", alerts == [with_code(FAIL_TEXT, "E7 NotAllowedError")]
          and page.evaluate("window.__removed") and left is None, f"{alerts} removed={page.evaluate('window.__removed')}")
    page.close()
    check("console 沒有任何 yinji 開頭的行（含成功與 E7 失敗）",
          not [c for c in console if c.lower().startswith("yinji")], str([c for c in console if c.lower().startswith("yinji")]))
    extension_errors(context, "繪圖加密另存")
    context.close()


# ---- 存到別處的同名檔（原檔沒改）與記住原資料夾 ----


def source_tests(pw, work):
    seal = work / "原檔假章.png"
    make_seal(seal)
    folder = work / "原檔 資料夾"
    folder.mkdir()
    pdf, sibling = folder / "報價 單.pdf", folder / "同夾 另一份.pdf"
    make_pdf(pdf)
    make_pdf(sibling)
    original = pdf.read_bytes()
    context = launch(pw, str(work / "profile-source"))
    allow_file_access(context)

    def prepare(source):
        page = open_pdf(context, source)
        add_signature(page, seal)
        return page

    def press(page, trigger, elsewhere="", pick=""):
        page.evaluate("([elsewhere, pick]) => { window.__elsewhere = elsewhere; window.__pick = pick;"
                      " window.__saved = null; window.__calls = []; window.__alerts = []; }", [elsewhere, pick])
        expire_activation(page)
        trigger()
        page.wait_for_function("() => window.__saved !== null && PDFViewerApplication._saveInProgress === false",
                               timeout=60000)
        time.sleep(1)
        return page.evaluate("window.__calls[0].startIn"), page.evaluate("window.__alerts")

    unsaved = lambda page: (page.title().startswith("*"), page.evaluate(HAS_PROMPT))
    told = lambda alerts: (len(alerts) == 1 and "原檔沒有改到" in alerts[0] and pdf.name in alerts[0]
                           and str(pdf) in alerts[0])

    page = prepare(pdf)
    meta_s = lambda: page.keyboard.press(f"{MOD}+s")
    start, alerts = press(page, meta_s, elsewhere="別處")
    check("⌘S 存到別處同名檔：原檔不變、別處有檔案",
          pdf.read_bytes() == original and colors(folder / "別處" / pdf.name)["navy"] > 300)
    check("⌘S 存到別處同名檔：提示原檔沒改到與原檔路徑", told(alerts), str(alerts))
    check("⌘S 存到別處同名檔：分頁仍未存、關分頁會提醒", unsaved(page) == (True, True), str(unsaved(page)))
    start, alerts = press(page, meta_s)
    check("沒存回原檔前不記住資料夾", start == "desktop", start)
    check("存回原檔：沒有提示、視為已存", not alerts and pdf.read_bytes() != original and unsaved(page) == (False, False),
          f"{alerts} {unsaved(page)}")
    start, alerts = press(page, meta_s)
    check("存回原檔後再存：startIn 是記住的原檔 handle", start == "handle:" + pdf.name and not alerts, f"{start} {alerts}")
    seal_box = box(page)
    drag(page, (seal_box["x"] + seal_box["width"] / 2, seal_box["y"] + seal_box["height"] / 2), 60, 40)
    saved_back = pdf.read_bytes()
    start, alerts = press(page, meta_s, elsewhere="別處")
    check("已存過又改章、存到別處：原檔不變、有提示、仍未存",
          pdf.read_bytes() == saved_back and told(alerts) and unsaved(page) == (True, True), f"{alerts} {unsaved(page)}")
    page.close()

    page = prepare(sibling)
    start, alerts = press(page, lambda: page.keyboard.press(f"{MOD}+s"))
    check("重開分頁、同資料夾的另一份：startIn 是記住的 handle", start == "handle:" + pdf.name, start)
    page.close()

    pdf.write_bytes(original)
    page = prepare(pdf)
    encrypt = lambda: page.click("#pdfstampEncrypt")
    start, alerts = press(page, encrypt, elsewhere="加密別處", pick=pdf.name)
    check("加密另存同名別處：原檔不變、有提示",
          pdf.read_bytes() == original and told(alerts) and (folder / "加密別處" / pdf.name).exists(), str(alerts))
    check("加密另存同名別處：不標已存", unsaved(page) == (True, True), str(unsaved(page)))
    check("加密另存的 startIn 維持原邏輯", start == "desktop", start)
    start, alerts = press(page, encrypt, pick=pdf.name)
    check("加密另存取代原檔：沒有提示、視為已存", not alerts and unsaved(page) == (False, False), f"{alerts} {unsaved(page)}")
    page.close()
    extension_errors(context, "原檔確認")
    context.close()


# 非中文介面的預期文字（中文在 main 與各情境裡驗）。
UI_LANGUAGES = [
    {
        "code": "en", "locale": "en-US", "label": "英文", "name": "Yinji: PDF Stamp, Sign & Encrypt",
        "access": ('Click on "Allow access to file URLs" at chrome://extensions', "or select the file again:"),
        "mismatch": "does not match the original file",
        "options": {"#reset-button": "Restore default settings", "#pdfstamp-folder": "Desktop",
                    "#pdfstamp-choose": "Choose folder", "#pdfstamp-reset": "Reset to Desktop"},
        "properties": "Document Properties",
        "dropzone": "Drag an image here",
        "labels": ["Encryption:", "Open password:", "Permissions:", "Digital signature:"],
        "rows": ["Not encrypted", "Not required", "All allowed", "None detected"],
    },
    {
        "code": "ja", "locale": "ja-JP", "label": "日文", "name": "Yinji 印記：PDF 押印・署名・暗号化",
        "access": ("chrome://extensions を開いて「ファイルの URL へのアクセスを許可する」をオンにすると、",
                   "を表示できます", "またはファイルを選び直してください:"),
        "mismatch": "元のファイルと一致しません",
        "options": {"#reset-button": "既定の設定に戻す", "#pdfstamp-folder": "デスクトップ",
                    "#pdfstamp-choose": "フォルダーを選択", "#pdfstamp-reset": "デスクトップに戻す"},
        "properties": "文書のプロパティ",
        "dropzone": "画像をここにドラッグ",
        "labels": ["暗号化:", "開くときのパスワード:", "権限:", "デジタル署名:"],
        "rows": ["暗号化されていません", "不要", "すべて許可", "検出されません"],
    },
    {
        "code": "zh", "locale": "zh-TW", "label": "繁中", "name": "印記 Yinji：PDF 蓋章、簽名與加密",
        "access": ("開啟「允許存取檔案網址」", "才能檢視", "或重新選取檔案："),
        "mismatch": "所選檔案與原始檔案不符",
        "options": {"#reset-button": "還原預設設定", "#pdfstamp-folder": "桌面",
                    "#pdfstamp-choose": "選擇資料夾", "#pdfstamp-reset": "還原成桌面"},
        "properties": "文件內容",
        "dropzone": "將圖片拖曳到這裡",
        "labels": ["加密：", "開啟密碼：", "權限：", "數位簽章："],
        "rows": ["未加密", "不需要", "全部允許", "未偵測到"],
    },
]


def luminance(rgb):
    channels = [(c / 255 / 12.92) if c / 255 <= 0.03928 else (((c / 255) + 0.055) / 1.055) ** 2.4 for c in rgb[:3]]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(fg, bg):
    high, low = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (high + 0.05) / (low + 0.05)


# 選項頁的顏色對比：以瀏覽器算出的 computed color 為準（淺深色各自）。文字 >= 4.5，控制項邊框對所在底色 >= 3。
CONTRAST_JS = """() => {
  const parse = s => { const m = s.match(/[0-9.]+/g).map(Number); return { c: m.slice(0, 3), a: m.length > 3 ? m[3] : 1 }; };
  const bgOf = el => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const p = parse(getComputedStyle(e).backgroundColor);
      if (p.a > 0) { layers.push(p); if (p.a >= 1) break; }
    }
    let out = [255, 255, 255];
    for (const l of layers.reverse()) out = out.map((v, i) => Math.round(l.c[i] * l.a + v * (1 - l.a)));
    return out;
  };
  const text = (name, selector) => { const el = document.querySelector(selector); return [name, 4.5, parse(getComputedStyle(el).color).c, bgOf(el)]; };
  const border = (name, selector) => {
    const el = document.querySelector(selector);
    return [name, 3, parse(getComputedStyle(el).borderTopColor).c, bgOf(el.parentElement)];
  };
  return [
    text("h1", "h1"), text("h2", "h2"), text("說明", ".yj-help"), text("標籤", "#settings-boxes label span"),
    text("select 文字", "#settings-boxes select"), text("提示塊", "#yinji-warn-fixed"), text("主按鈕", "#pdfstamp-choose"),
    text("次要按鈕", "#pdfstamp-reset"), text("頁尾連結", ".yj-footer a"),
    border("密碼欄邊框", "#yinji-fixed-password"), border("select 邊框", "#settings-boxes select"),
  ];
}"""


SETTLE_JS = """async () => {
  await document.fonts.ready;
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
}"""


def settle(page):
    """版面穩定：字型載入完成並經過兩個動畫影格（取代固定等待）。"""
    page.evaluate(SETTLE_JS)


def toast_gone(page):
    """「已儲存」提示先出現、再完全消失（淡出結束）；提示若 5 秒內沒出現就當沒有，照樣檢查已隱藏。"""
    try:
        page.wait_for_function("() => document.querySelector('#yinji-save-status').classList.contains('is-on')", timeout=5000)
    except PlaywrightError:
        pass
    page.wait_for_function(
        "() => { const t = document.querySelector('#yinji-save-status');"
        " return !t.classList.contains('is-on') && getComputedStyle(t).visibility === 'hidden'; }", timeout=10000)


def options_layout_tests(settings, code, label):
    """選項頁版面：置中寬 600、375 寬不溢出、淺色 1280／375 截圖；深色系統下仍是淺色（先選固定一組並展開進階，拍完還原）。"""
    settings.set_viewport_size({"width": 1280, "height": 900})
    settings.check('input[name="yinji-open"][value="fixed"]')
    settings.fill("#yinji-fixed-password", "demo-password")
    settings.fill("#yinji-owner-password", "owner-secret")
    if not settings.evaluate("document.querySelector('.yj-advanced').open"):
        settings.click(".yj-advanced summary")
    settings.emulate_media(color_scheme="light")
    toast_gone(settings)  # 「已儲存」提示 2.5 秒後消失，截圖不要它
    box = settings.locator(".yj-page").bounding_box()
    client = settings.evaluate("document.documentElement.clientWidth")
    left, right = box["x"], client - box["x"] - box["width"]
    check(f"選項頁 1280 寬：版寬 600、左右置中：{label}介面", abs(box["width"] - 600) <= 0.5 and abs(left - right) <= 1,
          f"寬 {box['width']} 左 {left} 右 {right}")
    overflow = {}
    for width in (1280, 375):
        settings.set_viewport_size({"width": width, "height": 900})
        settle(settings)
        if width == 375:
            overflow["light"] = settings.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
        settings.screenshot(path=SHOTS / f"3-設定頁-{code}-light-{width}.png", full_page=True)
    status = settings.evaluate("(() => { const e = document.querySelector('#yinji-sig-status'); return [e.textContent, e.offsetHeight]; })()")
    check(f"選項頁：簽章檔狀態列沒訊息時不露出空框：{label}介面", status == ["", 0], str(status))
    # 模擬深色系統：選項頁背景仍是淺色
    settings.emulate_media(color_scheme="dark")
    settle(settings)
    bg = settings.evaluate("getComputedStyle(document.body).backgroundColor")
    rgb = [int(v) for v in re.findall(r"\d+", bg)[:3]]
    check(f"選項頁：深色系統下背景仍是淺色：{label}介面", len(rgb) == 3 and min(rgb) > 200, bg)
    # 最長內容：兩組密碼相同時多一則錯誤提示
    settings.fill("#yinji-owner-password", "demo-password")
    settings.set_viewport_size({"width": 375, "height": 900})
    settle(settings)
    same = settings.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")
    if code == "zh":
        settings.emulate_media(color_scheme="light")
        settle(settings)
        settings.screenshot(path=SHOTS / "3-設定頁-zh-error-light-375.png", full_page=True)
    check(f"選項頁 375 寬展開最長內容：無橫向溢出：{label}介面",
          all(scroll <= client for scroll, client in (*overflow.values(), same)), f"{overflow} {same}")
    if code == "en":
        settings.set_viewport_size({"width": 1280, "height": 900})
        settings.emulate_media(color_scheme="light")
        settle(settings)
        rows = settings.evaluate(CONTRAST_JS)
        ratios = [(name, need, contrast(fg, bg)) for name, need, fg, bg in rows]
        bad = [f"{name} {ratio:.2f}<{need}" for name, need, ratio in ratios if ratio < need]
        check("選項頁顏色對比：文字 >= 4.5、控制項邊框 >= 3", not bad,
              "；".join(f"{name} {ratio:.2f}" for name, _, ratio in ratios) if not bad else "；".join(bad))
    # 還原
    settings.fill("#yinji-owner-password", "")
    settings.fill("#yinji-fixed-password", "")
    settings.dispatch_event("#yinji-owner-password", "change")
    settings.dispatch_event("#yinji-fixed-password", "change")
    settings.check('input[name="yinji-open"][value="none"]')
    settings.set_viewport_size({"width": 1280, "height": 720})
    settle(settings)


TOOLBAR_OVERFLOW = """() => {
          const boxes = [...document.querySelectorAll('#toolbarViewer button, #toolbarViewer input, #toolbarViewer select')]
            .filter(n => !n.closest('.doorHanger, .doorHangerRight, #viewsManager'))
            .map(n => [n.id, n.getBoundingClientRect()]).filter(([, r]) => r.width);
          const out = boxes.filter(([, r]) => r.left < 0 || r.right > innerWidth).map(([id]) => id);
          boxes.sort((a, b) => a[1].left - b[1].left);
          const overlap = boxes.slice(1).filter(([, r], i) => r.left < boxes[i][1].right - 1).map(([id]) => id);
          return [...out, ...overlap];
        }"""
# 下拉選單收合時，放不下文字的選項（量字寬對內容區寬度）。
TRUNCATED = """id => {
  const select = document.getElementById(id), style = getComputedStyle(select);
  const pen = document.createElement("canvas").getContext("2d");
  pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  return [...select.options].filter(o => !o.hidden && pen.measureText(o.textContent.trim()).width > room)
    .map(o => `${o.textContent.trim()} ${Math.ceil(pen.measureText(o.textContent.trim()).width)}>${Math.floor(room)}`);
}"""


def zoom_text_tests(viewer, label):
    """各寬度下，縮放比例（工具列或「更多」選單）的每個選項都完整顯示，工具列不擠壞。"""
    viewer.wait_for_function("() => [...document.getElementById('scaleSelect').options].every(o => o.textContent.trim())")
    original = viewer.viewport_size or {"width": 1280, "height": 720}
    cut, over = {}, {}
    for width in (1280, 1200, 1199, 1100, 1081, 1080, 1001, 1000, 961, 960, 901, 900, 800, 751, 750, 700, 691, 690, 640, 600, 561, 560, 500):
        viewer.set_viewport_size({"width": width, "height": 800})
        viewer.wait_for_timeout(250)
        menu = not viewer.is_visible("#scaleSelect")
        if menu:
            viewer.click("#secondaryToolbarToggleButton")
            viewer.wait_for_selector("#pdfstampScaleSelect", state="visible")
        found = viewer.evaluate(TRUNCATED, "pdfstampScaleSelect" if menu else "scaleSelect")
        if menu:
            viewer.click("#secondaryToolbarToggleButton")
        if found:
            cut[width] = found[:3]
        if crowded := viewer.evaluate(TOOLBAR_OVERFLOW):
            over[width] = crowded
    viewer.set_viewport_size(original)
    check(f"縮放比例每個選項文字完整：{label}介面", not cut, str(cut))
    check(f"縮放比例各寬度工具列不爆版、不重疊：{label}介面", not over, str(over))


def language_tests(pw, work, ui):
    """以指定語言啟動瀏覽器：提示框、manifest 名稱、選項頁、檢視器選單與文件內容視窗。"""
    code, label = ui["code"], ui["label"]
    # macOS 用 -AppleLanguages；其他平台用 Chromium 的 --lang（Linux 另靠環境變數 LANGUAGE）。
    # 非 macOS 另加 --accept-lang：navigator.language 由 accept-languages 決定，--lang 只改介面語言（Windows Edge 實測）。
    flags = ("-AppleLanguages", f"({ui['locale']})") if MAC else (f"--lang={ui['locale']}", f"--accept-lang={ui['locale']}")
    process, browser = launch_process(pw, str(work / f"profile-{code}"), *flags)
    context = browser.contexts[0]
    if not MAC:
        probe = context.new_page()
        probe.goto(f"chrome-extension://{ID}/options/options.html")
        language = probe.evaluate("chrome.i18n.getUILanguage()")
        navigator_language = probe.evaluate("navigator.language")
        probe.close()
        if not (language.startswith(code) and navigator_language.startswith(code)):
            # 瀏覽器沒照 --lang／--accept-lang 切換語言（例如被系統語言蓋過）：不是擴充功能的錯，如實略過，不計入通過或失敗。
            print(f"略過：{label}介面（介面語言 {language}、navigator.language {navigator_language}，--lang／--accept-lang 在此環境未生效）")
            browser.close()
            process.terminate()
            wait_exit(process)
            return
    pdf, other = work / f"access-{code}.pdf", work / f"other-{code}.pdf"
    make_pdf(pdf)
    make_pdf(other)
    deny_file_access(context)
    found = file_access_dialog(context, pdf, other)
    check(f"檔案網址權限提示框：{label}介面",
          all(text in found["text"] for text in ui["access"]) and ui["mismatch"] in found["mismatch"]
          and pdf.name in found["mismatch"] and other.name in found["mismatch"],
          f"{found['text']!r} {found['mismatch']!r}")
    allow_file_access(context)
    settings = context.new_page()
    settings.goto(f"chrome-extension://{ID}/options/options.html")
    settings.wait_for_selector("#settings-boxes select")
    # 資料夾名稱是讀 IndexedDB 後才填，等它出現再比對（否則看到的是空字串）。
    settings.wait_for_function("() => document.getElementById('pdfstamp-folder').textContent !== ''")
    language = settings.evaluate("chrome.i18n.getUILanguage()")
    shown = {selector: settings.inner_text(selector) for selector in ui["options"]}
    name = settings.evaluate("chrome.runtime.getManifest().name")
    check(f"介面語言 {code} 時顯示{label}", language.startswith(code) and shown == ui["options"] and name == ui["name"],
          f"{language} {name} {shown}")
    settings.screenshot(path=SHOTS / f"3-設定頁-{code}.png", full_page=True)
    options_layout_tests(settings, code, label)
    document = work / f"安全-{label}.pdf"
    make_pdf(document)
    viewer = context.new_page()
    viewer.goto(document.as_uri())
    viewer.wait_for_selector(".textLayer span")
    viewer.wait_for_function("() => document.getElementById('documentProperties').textContent.trim() !== ''")
    menu = viewer.text_content("#documentProperties").strip()
    check(f"檢視器上游字串：{label}介面", menu.startswith(ui["properties"]), menu)
    # 檢視器語言要等於瀏覽器介面語言（getUILanguage），不是 navigator.language（慣用語言清單）。
    ui_language = viewer.evaluate("chrome.i18n.getUILanguage()")
    viewer_language = viewer.evaluate("PDFViewerApplication.l10n.getLanguage()")
    check(f"檢視器語言與瀏覽器介面語言一致：{label}介面",
          ui_language.startswith(code) and viewer_language.lower() == ui_language.lower(), f"介面 {ui_language}／檢視器 {viewer_language}")
    zoom_text_tests(viewer, label)
    # 圖片分頁未選圖的畫面：不得出現「上傳」（與「檔案不離開電腦」的主張一致）。
    viewer.click("#editorSignatureButton")
    time.sleep(1)
    if not viewer.is_visible("#addSignatureDialog"):
        viewer.click("#editorSignatureAddSignature")
    viewer.click("#addSignatureImageButton")
    viewer.wait_for_function("() => document.querySelector('#addSignatureImagePlaceholder span').textContent.trim() !== ''")
    dropzone = viewer.inner_text("#addSignatureImagePlaceholder")
    check(f"圖片分頁未選圖的畫面不含「上傳」：{label}介面",
          ui["dropzone"] in dropzone and not re.search(r"上傳|upload|アップロード", dropzone, re.I), dropzone)
    viewer.close()
    labels, rows = security_rows(context, document)
    check(f"文件內容：{label}介面", labels == ui["labels"] and rows == ui["rows"], f"{labels} {rows}")
    extension_errors(context, f"{label}介面")
    browser.close()
    process.terminate()
    wait_exit(process)


def language_mixed_tests(pw, work):
    """瀏覽器介面日文、慣用語言（navigator.language）英文：檢視器要跟介面語言（日文），不跟慣用語言。"""
    ui = next(ui for ui in UI_LANGUAGES if ui["code"] == "ja")
    flags = ("-AppleLanguages", "(ja-JP)", "--accept-lang=en-US") if MAC else ("--lang=ja-JP", "--accept-lang=en-US")
    process, browser = launch_process(pw, str(work / "profile-mixed"), *flags)
    context = browser.contexts[0]
    allow_file_access(context)
    document = work / "混合語言.pdf"
    make_pdf(document)
    viewer = context.new_page()
    viewer.goto(document.as_uri())
    viewer.wait_for_selector(".textLayer span")
    viewer.wait_for_function("() => document.getElementById('documentProperties').textContent.trim() !== ''")
    ui_language = viewer.evaluate("chrome.i18n.getUILanguage()")
    navigator_language = viewer.evaluate("navigator.language")
    menu = viewer.text_content("#documentProperties").strip()
    if ui_language.startswith("ja") and navigator_language.startswith("en"):
        check("檢視器語言跟介面語言（日文），不跟慣用語言（英文）", menu.startswith(ui["properties"]), f"{ui_language} {navigator_language} {menu}")
    else:
        print(f"略過：介面語言與慣用語言在此環境無法分開（介面語言 {ui_language}、navigator.language {navigator_language}）")
    browser.close()
    process.terminate()
    wait_exit(process)


# ---- 下拉面板點外部收合、大圖章與儲存空間占滿 ----

EDITOR_PANELS = ("Signature", "Highlight", "FreeText", "Ink", "Stamp")
STORED_SIGNATURES = "() => chrome.storage.local.get('yinjiSignatures').then(v => (v.yinjiSignatures ?? []).map(([, d]) => d))"
# 把 chrome.storage.local 的 10MB 配額塞到只剩不到 1000 位元組，模擬真的寫不進去。
FILL_STORAGE = """async () => {
  let text = "";
  for (let size = 1 << 23; size >= 1000; size >>= 1) {
    try { await chrome.storage.local.set({ e2eFiller: text + "x".repeat(size) }); text += "x".repeat(size); } catch {}
  }
}"""


def make_big_seal(path):
    """1600×1600 雜訊、四周透明：PNG 幾乎壓不下去，不縮小就超過每枚上限。"""
    image = Image.frombytes("RGBA", (1600, 1600), os.urandom(1600 * 1600 * 4))
    alpha = Image.new("L", image.size, 0)
    ImageDraw.Draw(alpha).rectangle((200, 200, 1399, 1399), fill=255)
    image.putalpha(alpha)
    image.save(path)


def panel_state(page, button, panel):
    return (page.is_visible(panel), page.get_attribute(button, "aria-expanded"),
            "toggled" in (page.get_attribute(button, "class") or ""))


def add_image(page, path):
    """從目前狀態打開簽章面板與對話框，加入一張圖片章。"""
    if page.is_visible("#addSignatureDialog"):  # 上一步失敗時對話框會卡住
        page.click("#addSignatureCancelButton")
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.wait_for_timeout(500)
    if not page.is_visible("#addSignatureDialog"):
        page.click("#editorSignatureAddSignature")
    page.click("#addSignatureImageButton")
    page.set_input_files("#addSignatureFilePicker", str(path))
    page.wait_for_selector("#addSignatureAddButton:not([disabled])")
    page.click("#addSignatureAddButton")


def menu_tests(pw, work):
    pdf = work / "選單.pdf"
    make_pdf(pdf)
    context = launch(pw, str(work / "profile-menus"))
    allow_file_access(context)
    page = open_pdf(context, pdf)

    def click_page():
        area = page.locator("#viewerContainer").bounding_box()
        page.mouse.click(area["x"] + 40, area["y"] + area["height"] - 40)

    for name in EDITOR_PANELS:
        button, panel = f"#editor{name}Button", f"#editor{name}ParamsToolbar"
        page.click(button)
        page.wait_for_selector(panel, state="visible")
        if name == "Signature" and page.is_visible("#addSignatureDialog"):
            page.click("#addSignatureCancelButton")
        for label, outside in (("頁面", click_page), ("工具列", lambda: page.click("#pageNumber"))):
            outside()
            page.wait_for_timeout(300)
            state = panel_state(page, button, panel)
            check(f"{name} 面板：點{label}收合、模式仍啟用", state == (False, "false", True), str(state))
            if not page.is_visible(panel):
                page.click(button)
                page.wait_for_timeout(300)
            state = panel_state(page, button, panel)
            check(f"{name} 面板：收合後按工具鈕重新打開", state == (True, "true", True), str(state))
        inside = page.locator(panel).bounding_box()
        page.mouse.click(inside["x"] + 3, inside["y"] + 3)
        page.wait_for_timeout(300)
        check(f"{name} 面板：點面板內部不收合", page.is_visible(panel))
        page.click(button)
        page.wait_for_timeout(300)
        state = panel_state(page, button, panel)
        check(f"{name} 面板：開著時按工具鈕退出模式", state == (False, "false", False), str(state))

    # 收合後編輯模式照常可用：直接在頁面上畫。
    page.click("#editorInkButton")
    page.wait_for_timeout(500)
    text_box = page.locator(".page").first.bounding_box()
    page.mouse.move(text_box["x"] + 100, text_box["y"] + 300)
    page.mouse.down()
    page.mouse.move(text_box["x"] + 250, text_box["y"] + 360, steps=8)
    page.mouse.up()
    page.wait_for_timeout(500)
    closed = not page.is_visible("#editorInkParamsToolbar")
    page.click("#editorInkButton")  # 重開面板
    page.click("#editorInkButton")  # 退出模式，筆畫才定稿
    page.wait_for_timeout(1000)
    stored = page.evaluate("PDFViewerApplication.pdfDocument.annotationStorage.size")
    check("面板收合的同一下手繪照常畫得出筆畫", closed and stored >= 1, str(stored))
    page.close()

    # 右上「工具」次要選單
    page = open_pdf(context, pdf)
    SHOTS.mkdir(exist_ok=True)
    page.screenshot(path=SHOTS / "ui-閱讀.png")
    page.click("#secondaryToolbarToggleButton")
    page.screenshot(path=SHOTS / "ui-更多選單.png")
    page.click("#secondaryToolbarToggleButton")
    page.set_viewport_size({"width": 600, "height": 900})
    page.screenshot(path=SHOTS / "ui-閱讀-600.png")
    edge = page.locator("#secondaryToolbarToggleButton").bounding_box()
    check("600px：更多選單按鈕在畫面內", edge["x"] + edge["width"] <= 600, str(edge))
    page.set_viewport_size({"width": 1280, "height": 900})
    with viewer_theme(context, 1):
        light = open_pdf(context, pdf)
        light.screenshot(path=SHOTS / "ui-閱讀-淺色.png")
        light.click("#secondaryToolbarToggleButton")
        light.screenshot(path=SHOTS / "ui-更多選單-淺色.png")
        light.close()
    page.click("#viewsManagerToggleButton")
    for label, outside in (("頁面", click_page), ("工具列", lambda: page.click("#pageNumber")),
                           ("側欄", lambda: page.locator("#viewsManagerContent").click(position={"x": 5, "y": 300}))):
        page.click("#secondaryToolbarToggleButton")
        page.wait_for_selector("#secondaryToolbar", state="visible")
        outside()
        page.wait_for_timeout(300)
        check(f"「工具」選單：點{label}收合", not page.is_visible("#secondaryToolbar")
              and page.get_attribute("#secondaryToolbarToggleButton", "aria-expanded") == "false")
        if page.is_visible("#secondaryToolbar"):
            page.click("#secondaryToolbarToggleButton")
    page.click("#viewsManagerSelectorButton")
    page.wait_for_selector("#viewsManagerSelectorOptions", state="visible")
    click_page()
    page.wait_for_timeout(300)
    check("側欄檢視下拉選單：點頁面收合", not page.is_visible("#viewsManagerSelectorOptions"))
    page.close()

    # 大圖章：存得下 5 枚、重開分頁還在、保留透明。
    big = work / "大章.png"
    make_big_seal(big)
    page = open_pdf(context, pdf)
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    for index in range(5):
        # 每枚用不同檔名：同一個路徑再選一次，上游的檔案欄位不會觸發 change。
        copy = work / f"大章{index}.png"
        shutil.copy(big, copy)
        add_image(page, copy)
        page.wait_for_timeout(1500)
    lengths = page.evaluate(f"({STORED_SIGNATURES})().then(a => a.map(s => s.imageData.length))")
    check("大圖章 5 枚都存得下（每枚 ≤800,000 字元）", len(lengths) == 5 and max(lengths) <= 800_000 and not dialogs,
          f"{lengths} {dialogs}")
    page.close()
    page = open_pdf(context, pdf)
    page.click("#editorSignatureButton")
    try:
        page.wait_for_selector(".toolbarAddSignatureButton", timeout=10000)
    except PlaywrightError:
        pass
    check("重開分頁大圖章仍在清單", page.locator(".toolbarAddSignatureButton").count() == 5,
          str(page.locator(".toolbarAddSignatureButton").count()))
    stored = page.evaluate(f"({STORED_SIGNATURES})()")
    if stored:
        saved = Image.open(io.BytesIO(base64.b64decode(stored[0]["imageData"].split(",", 1)[1]))).convert("RGBA")
        check("縮小後的章保留透明邊與不透明內容",
              saved.getpixel((0, 0))[3] == 0 and saved.getpixel((saved.width // 2, saved.height // 2))[3] == 255, str(saved.size))
    page.evaluate("chrome.storage.local.remove('yinjiSignatures')")
    page.close()

    # 配額占滿：不留半套、章照樣放上、有提示、之後仍可操作。
    seal = work / "選單假章.png"
    make_seal(seal)
    page = open_pdf(context, pdf)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    add_image(page, seal)
    page.wait_for_selector(".stampEditor canvas")
    page.evaluate(FILL_STORAGE)
    add_image(page, big)
    page.wait_for_timeout(2000)
    alerts = page.evaluate("window.__alerts")  # FAKE_PICKER 把 window.alert 換成記錄
    check("配額占滿（圖片）：提示沒有存起來", len(alerts) == 1 and alerts[0] == page.evaluate("chrome.i18n.getMessage('signatureNotSaved')"), str(alerts))
    check("配額占滿（圖片）：對話框關閉、章照樣放到頁面、無未捕捉錯誤",
          not page.is_visible("#addSignatureDialog") and page.locator(".stampEditor canvas").count() == 2 and not errors,
          f"stamps={page.locator('.stampEditor canvas').count()} {errors}")
    check("配額占滿（圖片）：清單與儲存都不留半套",
          page.locator(".toolbarAddSignatureButton").count() == 1 and len(page.evaluate(STORED_SIGNATURES)) == 1)
    page.evaluate(FILL_STORAGE)
    page.evaluate("window.__alerts.length = 0")
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.click("#editorSignatureAddSignature")
    page.click("#addSignatureTypeButton")
    page.fill("#addSignatureTypeInput", "Test Signature " * 3)
    page.click("#addSignatureAddButton")
    page.wait_for_timeout(2000)
    alerts = page.evaluate("window.__alerts")
    check("配額占滿（打字）：提示、對話框關閉、清單不留半套",
          len(alerts) == 1 and not page.is_visible("#addSignatureDialog") and not errors
          and page.locator(".toolbarAddSignatureButton").count() == 1, f"{alerts} {errors}")
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.once("dialog", lambda d: d.accept())
    delete_saved(page)
    page.wait_for_timeout(500)
    check("配額占滿後仍可刪除已存的章", not page.evaluate(STORED_SIGNATURES) and not errors, str(errors))
    page.evaluate("chrome.storage.local.remove('e2eFiller')")
    page.close()
    ui_tests(context, work, seal)
    sidebar_tests(context, work)
    context.close()


# 工具列下緣（視窗座標）：內容從工具列下方通過，跳頁、搜尋、縮放後目標都要在它下面。
TOOLBAR_BOTTOM = "document.getElementById('toolbarContainer').getBoundingClientRect().bottom"
# 第 n 頁內容（扣掉 pdf.js 頁框的透明邊）相對工具列下緣的距離。
PAGE_GAP = f"""n => {{
  const page = document.querySelector(`.page[data-page-number="${{n}}"]`);
  return page.getBoundingClientRect().top + page.clientTop - {TOOLBAR_BOTTOM};
}}"""
# 工具列與「更多」選單裡看得到、點得到（在視窗內且沒被蓋住）的控制項 id。
REACHABLE = """ids => ids.filter(id => {
  const node = document.getElementById(id);
  if (!node) return false;
  const r = node.getBoundingClientRect();
  if (r.width < 16 || r.height < 16 || r.left < 0 || r.right > innerWidth || r.top < 0) return false;
  node.scrollIntoView({ block: "nearest" });
  const b = node.getBoundingClientRect();
  const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
  return node === hit || node.contains(hit);
})"""
# 功能 → 任一個控制項到得了就算（工具列或「更多」選單）。
FUNCTIONS = {
    "側欄": ["viewsManagerToggleButton"], "搜尋": ["viewFindButton"], "頁碼": ["pageNumber"],
    "上一頁": ["previous", "pdfstampPrevious"], "下一頁": ["next", "pdfstampNext"],
    "放大縮小": ["zoomInButton", "pdfstampScaleSelect"], "縮放比例": ["scaleSelect", "pdfstampScaleSelect"],
    "簽章": ["editorSignatureButton"], "螢光": ["editorHighlightButton"], "文字": ["editorFreeTextButton"],
    "手繪": ["editorInkButton"], "圖片": ["editorStampButton"], "插入頁面": ["pdfstampPhoto"],
    "列印": ["printButton", "secondaryPrint"], "儲存": ["downloadButton", "secondaryDownload"],
    "加密另存": ["pdfstampEncrypt", "pdfstampSecondaryEncrypt"],
    "打馬賽克": ["pdfstampRedact", "pdfstampSecondaryRedact"],
    "縮小檔案": ["pdfstampSecondaryShrink"], "更多": ["secondaryToolbarToggleButton"],
}


def make_long_pdf(path):
    with pymupdf.open() as document:
        for number in range(1, 7):
            page = document.new_page()
            page.insert_text((72, 90), f"Page {number} heading", fontsize=20)
            page.insert_text((72, 120), "body line", fontsize=12)
            if number in (3, 5):
                page.insert_text((72, 60), "needle" , fontsize=14)
        document.save(path)


def ui_tests(context, work, seal):
    """內容通過工具列下方、窄視窗功能可到達、簽章 sheet、深淺色。"""
    pdf = work / "長文件.pdf"
    make_long_pdf(pdf)
    page = open_pdf(context, pdf)
    check("開檔：第一頁在工具列下方", page.evaluate(PAGE_GAP, 1) >= 0, str(page.evaluate(PAGE_GAP, 1)))

    def at_top(label, number):
        page.wait_for_timeout(700)
        gap, current = page.evaluate(PAGE_GAP, number), page.evaluate("PDFViewerApplication.page")
        check(f"{label}：第 {number} 頁頂端貼在工具列下方、沒被蓋住", -1 <= gap <= 12 and current == number,
              f"距離={gap} 目前頁={current}")

    page.fill("#pageNumber", "4")
    page.press("#pageNumber", "Enter")
    at_top("輸入頁碼跳頁", 4)
    page.click("#next")
    at_top("下一頁按鈕", 5)
    page.locator('#viewsManager .thumbnailImageContainer').nth(2).click()  # 多頁文件預設已開縮圖窗格
    at_top("點側欄縮圖", 3)
    top = page.locator("#viewsManager").bounding_box()["y"]
    check("側欄在工具列下方", top >= page.evaluate(TOOLBAR_BOTTOM) - 1, str(top))
    page.click("#viewsManagerToggleButton")
    for number, scale in ((3, "1.5"), (3, "0.75"), (3, "page-width")):
        page.evaluate("s => (PDFViewerApplication.pdfViewer.currentScaleValue = s)", scale)
        at_top(f"縮放 {scale} 保持位置", number)
    page.evaluate("PDFViewerApplication.pdfViewer.currentScaleValue = 'page-fit'")
    page.wait_for_timeout(700)
    fit = page.evaluate(f"""() => {{
      const node = document.querySelector('.page[data-page-number="3"]');
      return [node.clientHeight, innerHeight - {TOOLBAR_BOTTOM}];
    }}""")
    check("整頁顯示：整頁高度塞得進工具列下方", fit[0] <= fit[1], str(fit))
    at_top("整頁顯示", 3)
    page.evaluate("PDFViewerApplication.pdfViewer.currentScaleValue = 'auto'")
    page.wait_for_timeout(500)
    page.evaluate("document.getElementById('viewerContainer').scrollTop += 300")
    page.wait_for_timeout(500)
    under = page.evaluate(f"""() => {{
      const top = document.querySelector('.page[data-page-number="3"]').getBoundingClientRect().top;
      return [top, {TOOLBAR_BOTTOM}, !!document.elementFromPoint(20, 20).closest("#toolbarContainer")];
    }}""")
    check("捲動時內容從工具列下方通過（工具列在上層）", under[0] < under[1] and under[2], str(under))

    page.evaluate("PDFViewerApplication.page = 1")
    page.click("#viewFindButton")
    page.fill("#findInput", "needle")
    for index, label in enumerate(("第一筆", "下一筆")):
        page.press("#findInput", "Enter")
        page.wait_for_selector(".textLayer .highlight.selected", timeout=LOAD_WAIT_MS)
        page.wait_for_timeout(900)
        found = page.evaluate(f"""() => {{
          const hit = document.querySelector('.textLayer .highlight.selected').getBoundingClientRect();
          const bar = document.getElementById('findbar').getBoundingClientRect();
          return [hit.top, hit.bottom, {TOOLBAR_BOTTOM}, bar.bottom, hit.left, bar.right, innerHeight];
        }}""")
        top_, bottom, toolbar, bar_bottom, left, bar_right, height = found
        check(f"搜尋{label}：結果沒被工具列或搜尋列蓋住",
              top_ >= toolbar and bottom <= height and (top_ >= bar_bottom or left >= bar_right), str(found))
    page.click("#viewFindButton")

    every = sorted({i for ids in FUNCTIONS.values() for i in ids})
    for width in (1280, 1200, 1199, 1000, 750, 600, 500):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(600)
        direct = set(page.evaluate(REACHABLE, every))
        page.click("#secondaryToolbarToggleButton")
        page.wait_for_selector("#secondaryToolbar", state="visible")
        in_menu = set(page.evaluate(REACHABLE, every))
        if width in (750, 600, 500):
            page.screenshot(path=SHOTS / f"ui-更多選單-{width}.png")
        page.click("#secondaryToolbarToggleButton")
        missing = [name for name, ids in FUNCTIONS.items() if not (direct | in_menu) & set(ids)]
        check(f"{width}px：每個功能在工具列或「更多」選單到得了", not missing, str(missing))
        over = page.evaluate(TOOLBAR_OVERFLOW)
        check(f"{width}px：工具列不爆版、控制項不重疊", not over, str(over))
        page.screenshot(path=SHOTS / f"ui-工具列-{width}.png")
    # 選單裡的上一頁、下一頁、縮放比例真的有作用（500px 時工具列上沒有）。
    page.evaluate("PDFViewerApplication.page = 2")
    page.click("#secondaryToolbarToggleButton")
    page.click("#pdfstampNext")
    page.wait_for_timeout(500)
    after_next = page.evaluate("PDFViewerApplication.page")
    page.click("#pdfstampPrevious")
    page.wait_for_timeout(500)
    page.select_option("#pdfstampScaleSelect", "0.5")
    page.wait_for_timeout(500)
    after = page.evaluate("[PDFViewerApplication.page, PDFViewerApplication.pdfViewer.currentScale]")
    check("「更多」選單：下一頁、上一頁、縮放比例有作用", after_next == 3 and after == [2, 0.5], f"{after_next} {after}")
    page.click("#secondaryToolbarToggleButton")
    page.set_viewport_size({"width": 1280, "height": 900})

    page.evaluate("PDFViewerApplication.page = 1")
    add_image(page, seal)
    page.wait_for_selector(".stampEditor canvas")
    state = lambda: page.evaluate("""() => ({
      open: !document.getElementById('editorSignatureParamsToolbar').classList.contains('hidden'),
      scrim: !document.getElementById('pdfstampScrim').hidden,
      focus: document.activeElement.id,
      mode: document.getElementById('editorSignatureButton').classList.contains('toggled'),
      expanded: document.getElementById('editorSignatureButton').getAttribute('aria-expanded'),
    })""")

    def open_sheet():
        if not page.is_visible("#editorSignatureParamsToolbar"):
            page.click("#editorSignatureButton")
        page.wait_for_selector(".toolbarAddSignatureButton", state="visible")
        page.wait_for_timeout(400)

    check("加入新簽章後 sheet 收起（章看得到）", not state()["open"] and not state()["scrim"], str(state()))
    open_sheet()
    sheet = page.locator("#editorSignatureParamsToolbar").bounding_box()
    shown = state()
    check("簽章 sheet：從工具列下緣滑出、背景變暗、焦點移入", shown["open"] and shown["scrim"]
          and shown["focus"] == "editorSignatureParamsToolbar"
          and abs(sheet["y"] - page.evaluate(TOOLBAR_BOTTOM)) <= 1, f"{shown} {sheet}")
    card = page.locator(".toolbarAddSignatureButton").first.bounding_box()
    check("簽章 sheet：大縮圖卡片", card["width"] >= 150 and card["height"] >= 120, str(card))
    check("簽章 sheet：平常不顯示刪除鈕", not page.locator(".toolbarAddSignatureButtonContainer .deleteButton").first.is_visible())
    page.screenshot(path=SHOTS / "ui-簽章sheet.png")
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    closed = state()
    check("簽章 sheet：Esc 關閉、焦點回工具鈕、仍在簽章模式", not closed["open"] and not closed["scrim"]
          and closed["focus"] == "editorSignatureButton" and closed["mode"] and closed["expanded"] == "false", str(closed))
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    check("簽章 sheet：焦點在工具鈕上按 Enter 重新打開", state()["open"], str(state()))
    page.keyboard.press("Tab")
    check("簽章 sheet：Tab 從「取消」開始", state()["focus"] == "pdfstampSheetCancel", str(state()))
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    check("簽章 sheet：「取消」關閉", not state()["open"] and state()["focus"] == "editorSignatureButton", str(state()))
    open_sheet()
    stamps = page.locator(".stampEditor").count()
    page.click("#pdfstampSheetManage")
    check("簽章 sheet：「管理」顯示刪除鈕",
          page.locator(".toolbarAddSignatureButtonContainer .deleteButton").first.is_visible())
    page.locator(".toolbarAddSignatureButton").first.click()
    page.wait_for_timeout(500)
    check("簽章 sheet：管理中點卡片不放章", page.locator(".stampEditor").count() == stamps and state()["open"])
    page.click("#pdfstampSheetManage")
    page.locator(".toolbarAddSignatureButton").first.click()
    page.wait_for_function("n => document.querySelectorAll('.stampEditor').length > n", arg=stamps)
    check("簽章 sheet：點卡片放章並收起", not state()["open"] and not state()["scrim"], str(state()))
    open_sheet()
    page.mouse.click(40, 860)
    page.wait_for_timeout(300)
    check("簽章 sheet：點暗背景收起", not state()["open"] and not state()["scrim"], str(state()))
    page.close()

    colors_of = lambda target: target.evaluate("""() => [document.body,
      document.getElementById('toolbarContainer')].map((n, i) =>
        getComputedStyle(n, i ? '::before' : null).backgroundColor.match(/[0-9.]+/g).slice(0, 3).map(Number))""")
    page = open_pdf(context, pdf)
    for scheme, good in (("light", lambda v: min(v) > 220), ("dark", lambda v: max(v) < 80)):
        page.emulate_media(color_scheme=scheme)
        page.wait_for_timeout(500)
        found = colors_of(page)
        check(f"預設主題跟隨系統：系統{'淺' if scheme == 'light' else '深'}色時檢視器與工具列同色系",
              all(good(v) for v in found), str(found))
        page.screenshot(path=SHOTS / f"ui-主題-{scheme}.png")
    page.close()
    with viewer_theme(context, 2):
        page = open_pdf(context, pdf)
        page.emulate_media(color_scheme="light")
        page.wait_for_timeout(500)
        found = colors_of(page)
        check("自己設成深色的不受系統影響", all(max(v) < 80 for v in found), str(found))
        page.close()


# 整頁不可捲（有任何元素超出視窗，捲輪到底或 scrollIntoView 就會把工具列捲走）。
PAGE_SCROLL = f"""() => {{
  const root = document.scrollingElement;
  return [root.scrollHeight - root.clientHeight, root.scrollTop, {TOOLBAR_BOTTOM}];
}}"""
SIDEBAR = "() => PDFViewerApplication.viewsManager.visibleView"  # 0 關、1 縮圖、2 大綱


def sidebar_tests(context, work):
    """多頁預設開縮圖窗格；任何方式捲動都看得到工具列。"""
    one, many, outline = work / "單頁.pdf", work / "多頁.pdf", work / "大綱.pdf"
    make_pdf(one)
    make_long_pdf(many)
    with pymupdf.open() as document:  # 和「多頁」分開產生：檢視紀錄依文件指紋存
        for number in range(3):
            document.new_page().insert_text((72, 90), f"Outline page {number}")
        document.set_toc([[1, "one", 1]])
        document.set_pagemode("UseOutlines")
        document.save(outline)

    def view(page):
        page.wait_for_timeout(1000)
        return page.evaluate(SIDEBAR)

    def toolbar(page, label):
        page.wait_for_timeout(700)
        over, top, bottom = page.evaluate(PAGE_SCROLL)
        check(f"{label}：整頁不可捲、工具列看得到", over <= 0 and top == 0 and bottom > 40, f"超出={over} 捲動={top} 工具列下緣={bottom}")

    def insert(page, count):
        page.set_input_files("#pdfstampPhotoFile", str(many))
        page.wait_for_function("n => PDFViewerApplication.pagesCount === n", arg=count)

    page = open_pdf(context, outline)
    check("PDF 指定 PageMode：照它開大綱", view(page) == 2, str(view(page)))
    page.close()
    page = open_pdf(context, one)
    check("單頁文件：不開縮圖窗格", view(page) == 0, str(view(page)))
    insert(page, 7)
    check("插入後變多頁：開縮圖窗格", view(page) == 1, str(view(page)))
    page.click("#viewsManagerToggleButton")
    view(page)
    insert(page, 13)
    check("手動關掉後再插入：不自動彈開", view(page) == 0, str(view(page)))
    page.close()

    page = open_pdf(context, many)
    check("開檔就多頁：開縮圖窗格", view(page) == 1, str(view(page)))
    if page.evaluate(SIDEBAR) == 0:  # 上一項失敗時仍要在窗格開著的狀態驗捲動
        page.click("#viewsManagerToggleButton")
        view(page)
    toolbar(page, "開檔")
    page.mouse.move(700, 500)
    for _ in range(20):
        page.mouse.wheel(0, 900)
    toolbar(page, "滑鼠滾輪捲到底再繼續捲")
    page.mouse.move(100, 500)
    for _ in range(10):
        page.mouse.wheel(0, 900)
    toolbar(page, "在縮圖窗格上捲到底")
    page.locator("#thumbnailsView .thumbnailImageContainer").last.click()
    toolbar(page, "點最後一張縮圖")
    page.fill("#pageNumber", "6")
    page.press("#pageNumber", "Enter")
    toolbar(page, "頁碼跳頁")
    page.locator("#viewerContainer").focus()
    for key in ("End", "PageDown", "PageDown"):
        page.keyboard.press(key)
    toolbar(page, "End／PageDown")
    page.click("#viewFindButton")
    page.fill("#findInput", "needle")
    page.press("#findInput", "Enter")
    toolbar(page, "尋找列跳到結果")
    page.click("#viewFindButton")
    insert(page, 12)
    toolbar(page, "插入 PDF 之後")
    page.set_input_files("#pdfstampPhotoFile", str(TEMPLATE_PHOTO))
    page.wait_for_selector("#scan-add:visible")
    page.click("#scan-cancel")
    toolbar(page, "加照片面板開關之後")
    page.set_input_files("#pdfstampPhotoFile", str(TEMPLATE_PHOTO))
    page.click("#scan-add")
    page.wait_for_function("() => PDFViewerApplication.pagesCount === 13")
    page.locator("#thumbnailsView .thumbnailImageContainer").last.click()
    toolbar(page, "插入照片後點最後一張縮圖")
    page.close()


# ---------------------------------------------------------------------------
# signature-persist：已存簽章在重開、升級、當掉、寫入失敗、匯出匯入之後都不能掉。
# ---------------------------------------------------------------------------
STORE_KEY = "yinjiSignatures"


def make_mark(path, index, side=512):
    """每個 index 內容都不同的章。"""
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, side - 9, side - 9), outline=(150, 20 + index * 25, 20, 255), width=20 + index * 3)
    draw.rectangle((100 + index * 20, 200, 180 + index * 20, 300), fill=(28, 35, 76, 255))
    image.save(path)


def signature_count(page):
    """打開簽章面板，回傳清單裡的章數。"""
    if page.is_visible("#addSignatureDialog"):
        page.click("#addSignatureCancelButton")
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.wait_for_timeout(1500)
    if page.is_visible("#addSignatureDialog"):
        page.click("#addSignatureCancelButton")
    return page.locator(".toolbarAddSignatureButton").count()


def add_saved(page, path):
    before = page.locator(".stampEditor canvas").count()
    add_image(page, path)
    page.wait_for_function("n => document.querySelectorAll('.stampEditor canvas').length > n", arg=before)
    page.wait_for_timeout(800)


def add_typed(page, text):
    signature_count(page)
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    page.click("#editorSignatureAddSignature")
    page.click("#addSignatureTypeButton")
    page.fill("#addSignatureTypeInput", text)
    page.click("#addSignatureAddButton")
    page.wait_for_timeout(1500)


def delete_saved(page):
    """簽章清單開著時按第一個刪除鈕；新版要先進「管理」（升級情境裝的舊版沒有這顆）。"""
    if page.locator("#pdfstampSheetManage").count() and page.get_attribute("#pdfstampSheetManage", "aria-pressed") != "true":
        page.click("#pdfstampSheetManage")
    page.locator(".toolbarAddSignatureButtonContainer .deleteButton").first.click()


def delete_first(page, accept):
    """按清單第一個刪除鈕；回傳出現過的確認框文字。"""
    signature_count(page)
    if not page.is_visible("#editorSignatureParamsToolbar"):
        page.click("#editorSignatureButton")
    seen = []

    def answer(dialog):
        seen.append(dialog.message)
        dialog.accept() if accept else dialog.dismiss()

    page.on("dialog", answer)
    delete_saved(page)
    page.wait_for_timeout(1000)
    page.remove_listener("dialog", answer)
    return seen


def old_packages():
    return [p for p in (HERE / "store-dist" / f"yinji-{v}.zip" for v in ("6.5.346.408", "6.5.349.600")) if p.is_file()]


def old_copy(page):
    """舊位置（localStorage）的簽章；整個鍵不在是 None。"""
    return page.evaluate("JSON.parse(localStorage.getItem('pdfjs.signature'))")


def new_entries(page):
    return page.evaluate(f"chrome.storage.local.get('{STORE_KEY}').then(v => v.{STORE_KEY} ?? [])")


def options_page(context):
    page = context.new_page()
    page.goto(f"chrome-extension://{ID}/options/options.html")
    return page


def stored(page):
    return page.evaluate(f"chrome.storage.local.get('{STORE_KEY}').then(v => (v.{STORE_KEY} ?? []).map(([, d]) => d))")


def import_file(page, path):
    page.evaluate("document.getElementById('yinji-sig-status').textContent = ''")
    page.set_input_files("#yinji-sig-import-file", str(path))
    page.wait_for_function("() => document.getElementById('yinji-sig-status').textContent !== ''", timeout=15000)
    return page.inner_text("#yinji-sig-status")


def message(page, key, *values):
    return page.evaluate("([k, v]) => chrome.i18n.getMessage(k, v)", [key, [str(x) for x in values]])


REJECT_SET = "() => { chrome.storage.local.set = () => Promise.reject(new Error('QUOTA_BYTES quota exceeded')); }"


def enlarge(url, extra):
    """在 PNG 後面補 extra 個位元組再重新編碼。不能直接在 dataURL 後面接字元：原本以 = 結尾時會變成不合法的 base64。"""
    head, data = url.split(",", 1)
    return head + "," + base64.b64encode(base64.b64decode(data) + bytes(extra)).decode()


# signature-persist 全部情境分三份（Linux 平行時各開一個行程，耗時相近）；「signature-persist」＝三份依序全跑。
PERSIST_SHARDS = (
    ("t2", "t3", "t6", "t7"),
    ("t1", "t2_residue", "t2_seed", "lost", "transfer", "embedded"),
    ("old_copy_kept", "foreign_copy", "incognito_delete", "t4", "t5", "big_old", "long_description"),
)


def persist_tests(pw, work, shard=None):
    pdf = work / "簽章.pdf"
    make_pdf(pdf)
    marks = []
    for index in range(8):
        marks.append(work / f"章{index}.png")
        make_mark(marks[-1], index)

    def fresh(name, extension=None):
        context = launch(pw, str(work / name), extension)
        allow_file_access(context)
        return context

    def t1():
        context = fresh("p1")
        add_saved(open_pdf(context, pdf), marks[0])
        context.close()
        context = launch(pw, str(work / "p1"))
        count = signature_count(open_pdf(context, pdf))
        check("T1 完整關閉瀏覽器再開：章仍在", count == 1, str(count))
        context.close()

    def unpack_old(package, fixed):
        """舊版上架包解到固定路徑、加回開發版 key（擴充 ID 與新版相同）。"""
        key = json.loads((Path(EXTENSION) / "manifest.json").read_text(encoding="utf-8"))["key"]
        shutil.unpack_archive(str(package), str(fixed))
        manifest = json.loads((fixed / "manifest.json").read_text(encoding="utf-8"))
        manifest["key"] = key
        (fixed / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def replace_with_new(fixed):
        shutil.rmtree(fixed)
        shutil.copytree(EXTENSION, fixed)

    def upgrade(package):
        label = f"T2 {package.stem} → 新版"
        fixed = work / f"ext-{package.stem}"
        unpack_old(package, fixed)
        profile = f"p2-{package.stem}"
        context = fresh(profile, str(fixed))
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        add_typed(page, "Upgrade Test")
        count = signature_count(open_pdf(context, pdf))
        check(f"{label}：舊版存了 2 枚", count == 2, str(count))
        page = open_pdf(context, pdf)
        old = json.loads(page.evaluate("localStorage.getItem('pdfjs.signature')"))
        context.close()
        replace_with_new(fixed)
        for turn in ("第一次重開", "第二次重開"):
            context = launch(pw, str(work / profile), str(fixed))
            page = open_pdf(context, pdf)
            count = signature_count(page)
            log = page.evaluate("JSON.parse(localStorage.getItem('yinji.signatureLog') || '[]').map(e => e.action)")
            version = page.evaluate("chrome.runtime.getManifest().version")
            check(f"{label}：{turn} 2 枚都在、只遷移一次", count == 2 and log.count("migrate") == 1,
                  f"{count} {log} {version}")
            entries = page.evaluate(f"chrome.storage.local.get('{STORE_KEY}').then(v => v.{STORE_KEY})")
            check(f"{label}：{turn} 新儲存的識別碼、順序、內容與舊 JSON 完全一致",
                  entries == [list(item) for item in old.items()], f"{len(entries or [])}／{len(old)}")
            context.close()
        context = launch(pw, str(work / profile), str(fixed))
        page = open_pdf(context, pdf)
        delete_first(page, True)
        left, copy = new_entries(page), old_copy(page)
        check(f"{label}：刪一枚，舊副本同步清掉、沒刪的原樣保留",
              len(left) == 1 and copy == dict(left) and all(old[k] == v for k, v in left), f"{len(left)}／{len(copy or {})}")
        delete_first(page, True)
        context.close()
        context = launch(pw, str(work / profile), str(fixed))
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check(f"{label}：刪光後舊副本整個清掉、重開不復活",
              count == 0 and old_copy(page) is None, f"{count} {len(old_copy(page) or {})}")
        context.close()

    def residue(package, keep):
        """舊版存 2 枚 → 已送審的 6.5.350.23 刪章（舊副本會留著）→ 新版要清掉。"""
        label = f"T2 {package.stem} → 6.5.350.23 刪到剩 {keep} 枚 → 新版"
        fixed = work / f"ext-r{keep}-{package.stem}"
        profile = str(work / f"p2r{keep}-{package.stem}")
        unpack_old(package, fixed)
        context = fresh(profile, str(fixed))
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        add_typed(page, "Residue Test")
        old = old_copy(page)
        context.close()
        shutil.rmtree(fixed)
        unpack_old(HERE / "store-dist" / "yinji-6.5.350.23.zip", fixed)
        context = launch(pw, profile, str(fixed))
        page = open_pdf(context, pdf)
        for _ in range(2 - keep):
            delete_first(page, True)
        left = new_entries(page)
        check(f"{label}：前提—6.5.350.23 刪章後舊副本仍是 2 枚",
              len(left) == keep and old_copy(page) == old and len(old) == 2, f"{len(left)}／{len(old_copy(page) or {})}")
        context.close()
        replace_with_new(fixed)
        context = launch(pw, profile, str(fixed))
        page = open_pdf(context, pdf)
        count = signature_count(page)
        copy = old_copy(page)
        check(f"{label}：載入即清掉已刪的舊副本、沒刪的一枚不少",
              count == keep and new_entries(page) == left and copy == (dict(left) or None),
              f"{count} {len(copy or {})}")
        # 新儲存整個不見（舊版會從舊值再搬一次）：已刪的不得回來。
        page.evaluate("chrome.storage.local.clear()")
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check(f"{label}：新儲存清空後再開，已刪的章不復活", count == keep and new_entries(page) == left, str(count))
        page.evaluate(f"chrome.storage.local.remove('{STORE_KEY}')")
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check(f"{label}：只有清單不見時再開，已刪的章不復活", count == keep and new_entries(page) == left, str(count))
        context.close()

    def t2():
        check("T2 兩個舊版上架包都在 store-dist/", len(old_packages()) == 2, str([p.name for p in old_packages()]))
        for package in old_packages():
            upgrade(package)

    def t2_residue():
        for package in old_packages():
            residue(package, 1)
        residue(old_packages()[-1], 0)

    def old_copy_kept():
        """寫不進新儲存、或清單不是使用者刪空的，舊副本一律不動。"""
        context = fresh("p13")
        page = open_pdf(context, pdf)
        data = "data:image/png;base64," + base64.b64encode(marks[0].read_bytes()).decode()
        # 兩枚內容相同、識別碼不同：刪其中一枚不得連另一枚一起清。
        old = {key: {"description": "同一張圖", "imageData": data} for key in ("a", "b")}
        page.evaluate("v => localStorage.setItem('pdfjs.signature', v)", json.dumps(old))
        for label in ("遷移寫入失敗", "遷移後刪除寫入失敗"):
            page = open_pdf(context, pdf)
            if label == "遷移後刪除寫入失敗":
                signature_count(page)
            page.evaluate(REJECT_SET)
            delete_first(page, True)
            alerts = page.evaluate("window.__alerts")
            count = signature_count(page)
            check(f"{label}：刪除失敗有提示、舊副本原封不動",
                  alerts == [message(page, "signatureNotDeleted")] and count == 2 and old_copy(page) == old
                  and len(new_entries(page)) == (0 if label == "遷移寫入失敗" else 2),
                  f"{alerts} {count} {len(old_copy(page) or {})} {len(new_entries(page))}")
        page = open_pdf(context, pdf)
        delete_first(page, True)
        left = new_entries(page)
        check("同內容不同識別碼：只清刪掉的那一枚", len(left) == 1 and old_copy(page) == dict(left),
              f"{len(left)} {list(old_copy(page) or {})}")
        survivor, copy = left[0], old_copy(page)
        # 清單整個不見（不是使用者刪的）之後再新增、匯入：舊章從舊副本補回，舊副本不清。
        path = work / "清單不見後匯入.json"
        path.write_text(json.dumps({"format": "yinji-signatures", "version": 1, "signatures": [{
            "description": "匯入", "imageData": "data:image/png;base64," + base64.b64encode(marks[2].read_bytes()).decode(),
        }]}), encoding="utf-8")
        for how in ("新增", "匯入"):
            page = open_pdf(context, pdf)
            page.evaluate(f"chrome.storage.local.remove('{STORE_KEY}')")
            if how == "新增":
                add_saved(open_pdf(context, pdf), marks[1])
            else:
                import_file(options_page(context), path)
            page = open_pdf(context, pdf)
            count, entries = signature_count(page), new_entries(page)
            check(f"新儲存的清單整個不見後{how}：舊副本仍在、清單含舊章",
                  old_copy(page) == copy and count == 2 and entries[:1] == [survivor],
                  f"{count} {len(entries)} {list(old_copy(page) or {})}")
        context.close()

    def foreign_copy():
        """這份 localStorage 不是搬移來源（嵌在網頁裡的檢視器分割儲存先搬走、這份從沒搬過；以直接寫入儲存模擬）。"""
        context = fresh("p14")
        page = open_pdf(context, pdf)
        data = "data:image/png;base64," + base64.b64encode(marks[0].read_bytes()).decode()
        entry = {"description": "章", "imageData": data}
        page.evaluate(f"v => chrome.storage.local.set({{ {STORE_KEY}: [['x', v]], {STORE_KEY}Migrated: true }})", entry)
        old = {"y": entry, "z": entry}
        page.evaluate("v => localStorage.setItem('pdfjs.signature', v)", json.dumps(old))
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check("從沒搬過的舊資料：載入不清", count == 1 and old_copy(page) == old, f"{count} {list(old_copy(page) or {})}")
        add_saved(page, marks[1])
        delete_first(page, True)
        delete_first(page, True)
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check("從沒搬過的舊資料：新增、刪除後也不清", count == 0 and old_copy(page) == old, f"{count} {list(old_copy(page) or {})}")
        context.close()

    def t2_seed():
        context = fresh("p2seed")
        page = open_pdf(context, pdf)
        old = json.dumps({"a": {"description": "舊章", "imageData": "data:image/png;base64," +
                                base64.b64encode(marks[0].read_bytes()).decode()}})
        page.evaluate("v => localStorage.setItem('pdfjs.signature', v)", old)
        page.close()
        for turn in ("第一次", "第二次"):
            page = open_pdf(context, pdf)
            count = signature_count(page)
            data = stored(page)
            check(f"T2 舊 localStorage 遷移（{turn}載入）：1 枚、舊值保留",
                  count == 1 and len(data) == 1 and page.evaluate("localStorage.getItem('pdfjs.signature')") == old,
                  f"{count} {len(data)}")
            page.close()
        context.close()

    def incognito_delete():
        """無痕視窗刪章：它碰不到一般視窗的舊副本，下次一般視窗載入時清掉。playwright 看不到無痕頁面，走 CDP。"""
        profile = str(work / "p15")
        fresh("p15").close()
        process, browser = launch_process(pw, profile)
        context = browser.contexts[0]
        page = context.new_page()
        page.goto("chrome://extensions")
        page.evaluate("id => chrome.developerPrivate.updateExtensionConfiguration({extensionId: id, incognitoAccess: true})", ID)
        page.wait_for_timeout(3000)
        data = "data:image/png;base64," + base64.b64encode(marks[0].read_bytes()).decode()
        old = {key: {"description": key, "imageData": data} for key in ("a", "b")}
        page = open_pdf(context, pdf)
        page.evaluate("v => localStorage.setItem('pdfjs.signature', v)", json.dumps(old))
        page = open_pdf(context, pdf)
        signature_count(page)
        options = options_page(context)
        options.evaluate("chrome.windows.create({incognito: true, url: 'options/options.html'})")
        options.wait_for_timeout(3000)
        session = browser.new_browser_cdp_session()
        own = {t["targetId"] for t in session.send("Target.getTargets")["targetInfos"] if t["type"] == "page"
               and t["url"].endswith("options/options.html")}
        replies = []
        session.on("Target.receivedMessageFromTarget", lambda event: replies.append(json.loads(event["message"])))

        def run(target, expression):
            attached = session.send("Target.attachToTarget", {"targetId": target, "flatten": False})["sessionId"]
            replies.clear()
            session.send("Target.sendMessageToTarget", {"sessionId": attached, "message": json.dumps({
                "id": 1, "method": "Runtime.evaluate",
                "params": {"expression": expression, "awaitPromise": True, "returnByValue": True}})})
            for _ in range(100):
                found = next((r for r in replies if r.get("id") == 1), None)
                if found:
                    break
                options.wait_for_timeout(100)
            session.send("Target.detachFromTarget", {"sessionId": attached})
            return found["result"]["result"].get("value")

        target = next((t for t in own if run(t, "chrome.extension.inIncognitoContext")), None)
        check("無痕刪章：開得起無痕的擴充頁面", target is not None, str(len(own)))
        for key, left in (("a", ["b"]), ("b", [])):
            deleted = run(target, "(async () => { window.confirm = () => true;"
                          " const { SignatureStorage } = await import('./signature_storage.js');"
                          f" return [localStorage.getItem('pdfjs.signature'), await new SignatureStorage().delete('{key}')]; }})()")
            page = open_pdf(context, pdf)
            count = signature_count(page)
            check(f"無痕刪掉 {key}：一般視窗下次載入清掉舊副本、不復活",
                  deleted == [None, True] and count == len(left) and list(old_copy(page) or {}) == left,
                  f"{deleted} {count} {list(old_copy(page) or {})}")
        # 清單整個不見後，第一次寫入發生在看不到舊副本的無痕視窗：之後一般視窗不得把舊章當已刪清掉。
        kept = {key: {"description": key, "imageData": data} for key in ("c", "d")}
        page.evaluate("v => localStorage.setItem('pdfjs.signature', v)", json.dumps(kept))
        page.evaluate(f"chrome.storage.local.remove('{STORE_KEY}')")
        added = run(target, "(async () => { const { SignatureStorage } = await import('./signature_storage.js');"
                    f" return !!(await new SignatureStorage().create({json.dumps(kept['c'])})); }})()")
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check("清單不見後先在無痕新增：一般視窗的舊章仍在、舊副本不清",
              added is True and count == 3 and old_copy(page) == kept, f"{added} {count} {list(old_copy(page) or {})}")
        process.stop()

    def t3():
        profile = str(work / "p3")
        fresh("p3").close()
        big = []
        for index in range(5):
            big.append(work / f"大{index}.png")
            make_big_seal(big[-1])
        process, browser = launch_process(pw, profile)
        page = open_pdf(browser.contexts[0], pdf)
        started = time.monotonic()
        for path in big:
            add_saved(page, path)
        spent = time.monotonic() - started
        shown = signature_count(page)
        time.sleep(10)
        process.kill()  # 只有自己啟動的這一棵行程
        process.wait(timeout=30)
        process, browser = launch_process(pw, profile)
        count = signature_count(open_pdf(browser.contexts[0], pdf))
        check("T3 連存 5 枚大章、10 秒後 kill -9：重開仍全部在", shown == 5 and count == 5,
              f"存了 {shown}（{spent:.0f} 秒）、重開剩 {count}")
        process.stop()

    def t4():
        context = fresh("p4")
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        page.evaluate(REJECT_SET)
        add_saved(page, marks[1])
        alerts = page.evaluate("window.__alerts")
        count = signature_count(page)
        stamps = page.locator(".stampEditor canvas").count()
        check("T4 寫入失敗：有提示、清單不留該筆、章仍放到頁面",
              alerts == [message(page, "signatureNotSaved")] and count == 1 and stamps == 2,
              f"{alerts} 清單={count} 頁面上={stamps}")
        page.evaluate("window.__alerts.length = 0")
        delete_first(page, True)
        alerts = page.evaluate("window.__alerts")
        count = signature_count(page)
        check("T4 刪除失敗：有提示、清單仍有該筆",
              alerts == [message(page, "signatureNotDeleted")] and count == 1, f"{alerts} 清單={count}")
        context.close()

    def t5():
        context = fresh("p5")
        first, second = open_pdf(context, pdf), open_pdf(context, pdf)
        signature_count(first), signature_count(second)
        first.bring_to_front()
        add_saved(first, marks[0])
        second.bring_to_front()
        second.wait_for_timeout(1000)
        live = signature_count(second)
        add_saved(second, marks[1])
        first.bring_to_front()
        counts = signature_count(first), signature_count(second), signature_count(open_pdf(context, pdf))
        check("T5 兩分頁先後新增：兩枚都在、另一分頁即時更新且不重複", live == 1 and counts == (2, 2, 2), f"{live} {counts}")
        context.close()

    def t6():
        context = fresh("p6")
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        asked = delete_first(page, False)
        count = signature_count(page)
        check("T6 刪除：有確認框，取消不刪", asked == [message(page, "signatureDeleteConfirm")] and count == 1, f"{asked} {count}")
        delete_first(page, True)
        count = signature_count(page)
        again = signature_count(open_pdf(context, pdf))
        check("T6 刪除：確認才刪，重開分頁也沒有", count == 0 and again == 0, f"{count} {again}")
        context.close()

    def t7():
        context = fresh("p7")
        page = open_pdf(context, pdf)
        page.evaluate("localStorage.setItem('pdfjs.signature', '{壞掉')")
        page.close()
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        kept = page.evaluate("localStorage.getItem('pdfjs.signature')")
        count = signature_count(open_pdf(context, pdf))
        check("T7 舊資料是壞 JSON：不覆寫不刪舊值、新章可用", kept == "{壞掉" and count == 1, f"{kept[:40]!r} {count}")
        context.close()

    def lost():
        context = fresh("p8")
        page = open_pdf(context, pdf)
        add_saved(page, marks[0])
        page.evaluate(f"chrome.storage.local.remove('{STORE_KEY}')")
        page = open_pdf(context, pdf)
        count = signature_count(page)
        entries = page.evaluate("JSON.parse(localStorage.getItem('yinji.signatureLog') || '[]')")
        check("變更紀錄：清單無故變空時記一筆 lost，不含圖與檔名",
              count == 0 and [e["action"] for e in entries] == ["add", "lost"]
              and set(entries[0]) == {"time", "action", "count", "version", "incognito"}, str(entries))
        context.close()

    def transfer():
        source = fresh("x1")
        page = open_pdf(source, pdf)
        add_saved(page, marks[0])
        add_typed(page, "Export Test")
        options = options_page(source)
        with options.expect_download() as download:
            options.click("#yinji-sig-export")
        exported = work / "簽章檔.json"
        download.value.save_as(str(exported))
        original = stored(options)
        data = json.loads(exported.read_text(encoding="utf-8"))
        check("匯出：JSON 含格式版本與全部簽章",
              data.get("version") == 1 and data.get("signatures") == original and len(original) == 2,
              f"{data.get('format')} {len(data.get('signatures', []))}")
        source.close()

        target = fresh("x2")
        options = options_page(target)
        shown = import_file(options, exported)
        check("匯入到全新資料目錄：內容一致",
              stored(options) == original and shown == message(options, "sigImported", 2, 0, 0), shown)
        count = signature_count(open_pdf(target, pdf))
        check("匯入到全新資料目錄：檢視器清單看得到 2 枚", count == 2, str(count))
        shown = import_file(options, exported)
        check("重複匯入不重複", stored(options) == original and shown == message(options, "sigImported", 0, 2, 0), shown)
        target.close()

        target = fresh("x3")
        add_saved(open_pdf(target, pdf), marks[1])
        options = options_page(target)
        own = stored(options)
        shown = import_file(options, exported)
        check("匯入不覆蓋、不刪除既有簽章", stored(options) == own + original, shown)

        def png(path):
            return {"description": path.stem, "imageData": "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()}

        def write(name, payload):
            path = work / name
            path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
            return path

        def pack(entries, version=1):
            return {"format": "yinji-signatures", "version": version, "signatures": entries}

        before = stored(options)
        good = png(marks[5])
        bad = {
            "不是 JSON": "{壞掉",
            "版本不認得": pack([good], 2),
            "不是印記的檔案": {"signatures": [good]},
            "不是 PNG 的 data URL": pack([good, {"description": "x", "imageData": "data:image/svg+xml;base64,PHN2Zz4="}]),
            "網址": pack([{"description": "x", "imageData": "https://example.invalid/a.png"}]),
            "PNG 內容是壞的": pack([good, {"description": "x", "imageData": "data:image/png;base64,QUJD"}]),
            "筆跡資料是壞的": pack([good, {"description": "x", "signatureData": "QUJD"}]),
            "單枚超過上限": pack([{"description": "x", "imageData": enlarge(good["imageData"], 4_500_000)}]),
        }
        for label, payload in bad.items():
            shown = import_file(options, write("壞.json", payload))
            check(f"壞檔（{label}）：顯示錯誤、清單不變",
                  shown == message(options, "sigImportBad") and stored(options) == before, shown)
        shown = import_file(options, write("多.json", pack([png(marks[i]) for i in range(2, 8)])))
        check("超過 5 枚：放得下的才加、告知加了幾枚略過幾枚",
              len(stored(options)) == 5 and stored(options)[:3] == before
              and shown == message(options, "sigImported", 2, 0, 4), shown)
        options.evaluate(f"chrome.storage.local.set({{ {STORE_KEY}: [] }})")
        options.evaluate(REJECT_SET)
        shown = import_file(options, exported)
        check("匯入寫入失敗：看得到、清單不變",
              shown == message(options, "sigImportFailed") and stored(options) == [], shown)
        target.close()

    def big_old():
        """上架中的 408 圖片章只限最長邊、沒有長度上限：遷移後匯出的檔要匯得回來。"""
        package = HERE / "store-dist" / "yinji-6.5.346.408.zip"
        fixed = work / "ext-big"
        unpack_old(package, fixed)
        big = work / "舊版大章.png"
        make_big_seal(big)
        context = fresh("p9", str(fixed))
        page = open_pdf(context, pdf)
        add_saved(page, big)
        length = page.evaluate("Object.values(JSON.parse(localStorage.getItem('pdfjs.signature')))[0].imageData.length")
        context.close()
        check("舊版 408 可存超過 800,000 字元的章", length > 800_000, str(length))
        replace_with_new(fixed)
        context = launch(pw, str(work / "p9"), str(fixed))
        signature_count(open_pdf(context, pdf))
        options = options_page(context)
        original = stored(options)
        errors = []
        options.on("console", lambda m: errors.append(m.text[:200]))
        options.on("pageerror", lambda m: errors.append(str(m)[:200]))
        try:
            with options.expect_download() as download:
                options.click("#yinji-sig-export")
        except PlaywrightError:  # 偶發逾時過兩次：留下頁面狀態才查得出原因
            print("匯出沒有下載", options.inner_text("#yinji-sig-status"), len(stored(options)), errors)
            raise
        exported = work / "大章簽章檔.json"
        download.value.save_as(str(exported))
        context.close()
        context = fresh("p10")
        options = options_page(context)
        shown = import_file(options, exported)
        check("舊版大章：升級→匯出→全新資料目錄匯入，內容一致",
              len(original) == 1 and stored(options) == original and shown == message(options, "sigImported", 1, 0, 0),
              f"{length} {shown}")
        # 五枚大章的檔案不算壞檔：超過儲存配額時是寫入失敗的訊息，清單不變。
        one = original[0]
        five = work / "五枚大章.json"
        five.write_text(json.dumps({"format": "yinji-signatures", "version": 1, "signatures": [
            {**one, "imageData": enlarge(one["imageData"], 2_250_000 + 3 * i)} for i in range(5)
        ]}), encoding="utf-8")
        options.evaluate(f"chrome.storage.local.set({{ {STORE_KEY}: [] }})")
        shown = import_file(options, five)
        check("五枚大章超過配額：寫入失敗訊息、清單不變",
              shown == message(options, "sigImportFailed") and stored(options) == [], shown)
        context.close()

    def long_description():
        context = fresh("p11")
        options = options_page(context)
        data = "data:image/png;base64," + base64.b64encode(marks[0].read_bytes()).decode()
        path = work / "長說明.json"
        path.write_text(json.dumps({"format": "yinji-signatures", "version": 1,
                                    "signatures": [{"description": "字" * 5000, "imageData": data}]}), encoding="utf-8")
        shown = import_file(options, path)
        lengths = [len(item["description"]) for item in stored(options)]
        check("匯入的說明超過 1000 字元：截短後收下", lengths == [1000] and shown == message(options, "sigImported", 1, 0, 0),
              f"{lengths} {shown}")
        context.close()

    def embedded():
        """升級後先開的是嵌在網頁裡的檢視器：舊章照樣遷移、內容一致。"""
        site = work / "embed-site"
        site.mkdir()
        make_pdf(site / "a.pdf")
        (site / "i.html").write_text('<iframe src="a.pdf" width="1100" height="700"></iframe>')

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        server = QuietServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def open_frame(context):
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/i.html")
            for _ in range(150):
                frame = next((f for f in page.frames if f.url.startswith(f"chrome-extension://{ID}/")), None)
                if frame:
                    break
                page.wait_for_timeout(200)
            frame.wait_for_selector(".textLayer span", timeout=LOAD_WAIT_MS)
            return page, frame

        context = fresh("p12")
        data = "data:image/png;base64," + base64.b64encode(marks[0].read_bytes()).decode()
        old = {"old": {"description": "舊章", "imageData": data}}
        top = open_pdf(context, pdf)
        top.evaluate("v => localStorage.setItem('pdfjs.signature', v)", json.dumps(old))
        top.close()
        page, frame = open_frame(context)
        check("嵌在網頁裡的檢視器沒有「插入頁面」", frame.is_hidden("#pdfstampPhoto"))
        count = signature_count(frame)
        entries = frame.evaluate(f"chrome.storage.local.get('{STORE_KEY}').then(v => v.{STORE_KEY} ?? [])")
        check("嵌在網頁裡的檢視器先開：舊章照樣遷移、內容一致",
              count == 1 and entries == [list(item) for item in old.items()], f"{count} {len(entries)}")
        page.close()
        top = open_pdf(context, pdf)
        count = signature_count(top)
        check("之後最上層頁面看到同一份、不重複", count == 1 and len(stored(top)) == 1, str(count))
        top.close()
        page, frame = open_frame(context)
        signature_count(frame)
        if not frame.is_visible("#editorSignatureParamsToolbar"):
            frame.click("#editorSignatureButton")
        page.on("dialog", lambda dialog: dialog.accept())
        delete_saved(frame)
        page.wait_for_timeout(1000)
        left, copy = new_entries(frame), old_copy(frame)
        check("嵌在網頁裡的檢視器刪章：舊副本一併清掉", left == [] and copy is None, f"{len(left)} {len(copy or {})}")
        page.close()
        server.shutdown()
        context.close()

    tests = (t1, t2, t2_residue, t2_seed, old_copy_kept, foreign_copy, incognito_delete, t3, t4, t5, t6, t7, lost, transfer, big_old, long_description, embedded)
    # 新增情境忘了分份的話，平行模式會默默少跑：直接報錯。
    assert sorted(t.__name__ for t in tests) == sorted(name for part in PERSIST_SHARDS for name in part)
    for test in tests:
        if shard is not None and test.__name__ not in PERSIST_SHARDS[shard]:
            continue
        try:
            timed(f"  signature-persist {test.__name__}", test)
        except Exception as reason:
            check(f"signature-persist {test.__name__} 執行中斷", False, str(reason).splitlines()[0][:300])
            for process in PROCESSES:
                process.stop()


# 假照片：深色桌面上斜放的一張「紙」（自製內容），帶漸層陰影、紅色假章、藍色假簽名、灰色塊。
PHOTO_SIZE = (1500, 2000)
# 四角＝以針孔相機（主點在照片中心）投影一張傾斜的 A4，順序左上、右上、右下、左下。
PHOTO_CORNERS = [(117, 174), (1301, 204), (1180, 1562), (271, 1693)]


def solve_linear(rows):
    size = len(rows)
    for c in range(size):
        pivot = max(range(c, size), key=lambda r: abs(rows[r][c]))
        rows[c], rows[pivot] = rows[pivot], rows[c]
        for r in range(size):
            if r != c:
                factor = rows[r][c] / rows[c][c]
                rows[r] = [a - factor * b for a, b in zip(rows[r], rows[c])]
    return [rows[i][size] / rows[i][i] for i in range(size)]


def make_photo(path):
    paper = Image.new("RGB", (1000, 1414), (232, 229, 224))
    draw = ImageDraw.Draw(paper)
    draw.text((80, 70), "SAMPLE DOCUMENT - NOT REAL", fill=(20, 20, 20), font_size=44)
    for i in range(14):
        draw.text((80, 190 + i * 46), f"line {i + 1:02d}  fake item 0123456789  qty 1", fill=(30, 30, 30), font_size=28)
    draw.text((80, 850), "faint pencil note (fake)", fill=(165, 165, 165), font_size=30)
    draw.rectangle((80, 920, 920, 1010), fill=(170, 170, 170))
    draw.text((100, 945), "grey shaded row", fill=(20, 20, 20), font_size=30)
    draw.ellipse((640, 1080, 900, 1340), outline=(200, 30, 30), width=18)
    draw.text((690, 1185), "FAKE SEAL", fill=(200, 30, 30), font_size=32)
    draw.line([(100, 1250), (170, 1180), (220, 1270), (300, 1170), (380, 1260), (480, 1200)], fill=(30, 60, 170), width=7)
    width, height = paper.size
    source = [(0, 0), (width, 0), (width, height), (0, height)]
    rows = []  # 照片座標 -> 紙座標
    for (x, y), (u, v) in zip(PHOTO_CORNERS, source):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    coefficients = solve_linear(rows)
    warped = paper.transform(PHOTO_SIZE, Image.PERSPECTIVE, coefficients, Image.BICUBIC)
    mask = Image.new("L", paper.size, 255).transform(PHOTO_SIZE, Image.PERSPECTIVE, coefficients, Image.BICUBIC)
    photo = Image.new("RGB", PHOTO_SIZE, (70, 55, 45))
    photo.paste(warped, mask=mask)
    shade = Image.linear_gradient("L").resize(PHOTO_SIZE).point(lambda v: 255 - max(0, v - 90) * 110 // 165)
    photo = Image.composite(photo, Image.new("RGB", PHOTO_SIZE, (0, 0, 0)), shade)
    photo.save(path, quality=92)


def scan_pdf_info(path_or_data, index=0):
    """回傳 (頁數, 該頁寬高 pt, 嵌入影像像素寬高, 繪製後的 RGB 影像)。"""
    source = {"stream": path_or_data, "filetype": "pdf"} if isinstance(path_or_data, bytes) else {"filename": path_or_data}
    with pymupdf.open(**source) as document:
        page = document[index]
        embedded = page.get_images()[0]
        pixmap = page.get_pixmap(dpi=96, alpha=False)
        rendered = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        return len(document), (round(page.rect.width, 2), round(page.rect.height, 2)), (embedded[2], embedded[3]), rendered


def count_pixels(image, wanted):
    return sum(n for n, rgb in image.getcolors(image.width * image.height) if wanted(*rgb))


def scan_drag_corners(page):
    """用滑鼠把四個角拖到紙角。"""
    for index, (x, y) in enumerate(PHOTO_CORNERS):
        page.locator(".scan-handle").nth(index).scroll_into_view_if_needed()
        frame = page.locator("#scan-frame").bounding_box()
        handle = page.locator(".scan-handle").nth(index).bounding_box()
        page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
        page.mouse.down()
        page.mouse.move(frame["x"] + x / PHOTO_SIZE[0] * frame["width"], frame["y"] + y / PHOTO_SIZE[1] * frame["height"], steps=8)
        page.mouse.up()


TEMPLATE_PHOTO = HERE / "fixtures/scan-quote-masked.jpg"
# 範本紙張的實際四角（照片像素，照片 960x1706），順序左上、右上、右下、左下。
TEMPLATE_CORNERS = [(118, 336), (841, 288), (980, 1428), (37, 1431)]
TEMPLATE_SIZE = (960, 1706)
if not TEMPLATE_PHOTO.is_file():  # 範本照片不在專案裡時：在暫存資料夾合成一張同名的虛構照片
    _template_dir = tempfile.TemporaryDirectory()
    TEMPLATE_PHOTO = Path(_template_dir.name) / TEMPLATE_PHOTO.name
    make_photo(TEMPLATE_PHOTO)
    TEMPLATE_CORNERS, TEMPLATE_SIZE = PHOTO_CORNERS, PHOTO_SIZE
HANDLE_POSITIONS = """() => [...document.querySelectorAll('#pdfstampPhotoDialog .scan-handle')]
  .map(h => [parseFloat(h.style.left), parseFloat(h.style.top)])"""
FULL_FRAME = [[0, 0], [100, 0], [100, 100], [0, 100]]  # 角點＝整張照片（百分比）
PANEL_OPEN = "#pdfstampPhotoDialog[open]"
PANEL_BUTTONS = """() => [...document.querySelectorAll('#pdfstampPhotoDialog button:not(.scan-handle), #pdfstampPhotoDialog select, #pdfstampPhotoDialog input')]
  .filter(e => e.getClientRects().length).map(e => e.textContent)"""


def open_from_icon(context):
    """點工具列圖示開出來的分頁（headless 點不到圖示，改在背景程式觸發同一個事件）。
    Mac 的 EGO 上 dispatch 不會開分頁：回傳 None；其他平台照樣失敗。"""
    try:
        with context.expect_page(timeout=10000 if MAC else LOAD_WAIT_MS) as opened:
            extension_worker(context).evaluate("chrome.action.onClicked.dispatch({})")
    except PlaywrightTimeoutError:
        if not MAC:
            raise
        return None
    return opened.value


def blank_viewer(context):
    """空白檢視器：走工具列圖示事件；該事件開不了分頁時（Mac 的 EGO）直接開同一個網址。"""
    page = open_from_icon(context)
    if page is None:
        page = context.new_page()
        page.goto(f"chrome-extension://{ID}/content/web/viewer.html")
    page.wait_for_selector("#pdfstampBlank", timeout=LOAD_WAIT_MS)
    return page


@contextlib.contextmanager
def viewer_theme(context, theme):
    """檢視器主題偏好（1＝淺色、2＝深色，預設跟隨系統）：只在區塊內改，之後開的檢視器才生效。"""
    worker = extension_worker(context)
    worker.evaluate("theme => chrome.storage.sync.set({ viewerCssTheme: theme })", theme)
    try:
        yield
    finally:
        extension_worker(context).evaluate("chrome.storage.sync.remove('viewerCssTheme')")


def choose_photo(page, path):
    page.set_input_files("#pdfstampPhotoFile", str(path))
    page.wait_for_selector(PANEL_OPEN, timeout=LOAD_WAIT_MS)


def drag_handle(page, index, x, y):
    """把第 index 個角點拖到畫面座標 (x, y)；回傳原本的中心。"""
    box = page.locator(".scan-handle").nth(index).bounding_box()
    center = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.move(*center)
    page.mouse.down()
    page.mouse.move(x, y, steps=4)
    page.mouse.up()
    return center


def add_photo(page, pages):
    """按「加入」，等文件變成 pages 頁；回傳耗時秒數。"""
    started = time.monotonic()
    page.click("#scan-add")
    page.wait_for_function(
        "n => PDFViewerApplication.pdfDocument?.numPages === n && !document.querySelector('#pdfstampPhotoDialog').open",
        arg=pages, timeout=60000)
    seconds = time.monotonic() - started
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    page.wait_for_timeout(800)
    return seconds


def document_bytes(page):
    return base64.b64decode(page.evaluate(
        """PDFViewerApplication.pdfDocument.getData().then(data => {
          let text = "";
          for (const byte of data) text += String.fromCharCode(byte);
          return btoa(text);
        })"""))


def page_marks(data):
    """每頁的 (圖片數, 註解類型清單)、表單欄位值、中文註記內容。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        pages = [(len(page.get_images()), sorted(a.type[1] for a in page.annots())) for page in document]
        fields = [w.field_value for page in document for w in page.widgets()]
        notes = [a.info["content"] for page in document for a in page.annots() if a.type[1] == "FreeText"]
    return pages, fields, notes


def scan_tests(pw, work):
    """加照片（檢視器）與空白檢視器。"""
    SHOTS.mkdir(exist_ok=True)
    folder = work / "加照片"
    folder.mkdir()
    photo = folder / "假照片.jpg"
    make_photo(photo)
    original = photo.read_bytes()
    broken = folder / "壞檔.heic"
    broken.write_bytes(b"\0\0\0\x18ftypheic" + b"x" * 200)
    seal = work / "掃描假章.png"
    make_seal(seal)
    context = launch(pw, str(work / "profile-scan"))
    allow_file_access(context)

    options = settings_page(context)
    with context.expect_page() as opened:
        options.click('a[href="../content/web/viewer.html"]')
    page = opened.value
    page.wait_for_selector("#pdfstampBlank", timeout=LOAD_WAIT_MS)
    options.close()
    check("加照片：設定頁連到空白檢視器", page.url == f"chrome-extension://{ID}/content/web/viewer.html", page.url)
    page.close()
    blank_tests(context, work, photo, broken)
    template_tests(context, work, seal)
    whole_tests(context, work)
    adjust_tests(context, folder, photo)
    check("加照片：原圖沒有被改", photo.read_bytes() == original)
    merge_tests(context, work, seal)
    refuse_tests(context, work)
    open_pdf_tests(context, work, seal)
    insert_pdf_tests(context, work)
    insert_hostile_tests(context, work, seal)
    photo_limit_tests(context, work)
    extension_errors(context, "加照片")
    context.close()


def blank_tests(context, work, photo, broken):
    page = blank_viewer(context)
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    url = f"chrome-extension://{ID}/content/web/viewer.html"
    page.reload()
    page.wait_for_selector("#pdfstampBlank", timeout=LOAD_WAIT_MS)
    check("空白檢視器：工具列圖示開出、重新整理後網址不變", page.url == url and page.title() == "開啟照片或 PDF",
          f"{page.url} {page.title()}")
    locked = ["#printButton", "#downloadButton", "#pdfstampEncrypt"]
    check("空白檢視器：列印、儲存、加密停用，「開啟」可按且有文字",
          all(page.is_disabled(i) for i in locked) and page.is_enabled("#pdfstampPhoto")
          and page.inner_text("#pdfstampPhoto").strip() == "開啟", page.inner_text("#pdfstampPhoto"))
    page.screenshot(path=SHOTS / "toolbar-開啟.png")
    page.screenshot(path=SHOTS / "scan-1-空白.png")
    shown = []
    for event in ("dragover", "dragleave"):
        page.evaluate("""type => {
          const data = new DataTransfer();
          data.items.add(new File(["x"], "a.pdf", { type: "application/pdf" }));
          window.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data }));
        }""", event)
        shown.append((page.locator("#pdfstampBlank.yj-drag").count(), page.inner_text("#pdfstampBlank h1")))
        if event == "dragover":
            page.screenshot(path=SHOTS / "scan-1-空白-拖入.png")
    check("空白畫面：拖入檔案時高亮，拖出還原", shown == [(1, "放開即可開啟"), (0, "開啟 PDF 或照片")], str(shown))
    page.evaluate(FAKE_PICKER)
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.keyboard.press(f"{MOD}+s")
    page.keyboard.press(f"{MOD}+p")
    page.wait_for_timeout(1500)
    check("空白檢視器：⌘S／⌘P 沒有動作", downloads(page) == 0 and asked == []
          and page.evaluate("window.__calls.length") == 0 and page.locator("dialog[open]").count() == 0, str(asked))
    page.set_input_files("#pdfstampPhotoFile", str(broken))
    page.wait_for_function("() => window.__alerts.length")
    check("加照片：解不開的檔案顯示白話錯誤", "無法開啟這張圖片" in page.evaluate("window.__alerts[0]")
          and page.locator(PANEL_OPEN).count() == 0)
    check("空白畫面：只有一顆「開啟照片或 PDF」", page.locator("#pdfstampBlank button").count() == 1
          and page.inner_text("#pdfstampBlankOpen") == "開啟照片或 PDF", page.inner_text("#pdfstampBlank"))
    with viewer_theme(context, 1):
        light = blank_viewer(context)
        light.screenshot(path=SHOTS / "scan-1-空白-淺色.png")
        light.close()
    with page.expect_file_chooser() as chooser:
        page.click("#pdfstampBlankOpen")
    chooser.value.set_files(str(photo))
    page.wait_for_selector(PANEL_OPEN)
    check("空白畫面的按鈕選照片：開出面板", page.locator(PANEL_OPEN).count() == 1)
    page.click("#scan-cancel")
    check("面板「取消」：關閉、仍是空白", page.locator(PANEL_OPEN).count() == 0 and page.is_visible("#pdfstampBlank"))
    check("空白檢視器：沒有任何網路請求", not [u for u in requests if not u.startswith(("chrome-extension:", "blob:", "data:"))], str(requests))
    page.close()


def template_tests(context, work, seal):
    """標準測試範本（去識別化的手機拍攝報價單）加到空白檢視器。"""
    folder = work / "範本"
    folder.mkdir()
    before = TEMPLATE_PHOTO.read_bytes()
    with Image.open(io.BytesIO(before)) as image:
        ratio = image.width / image.height
        if image.getexif().get(274) in (5, 6, 7, 8):
            ratio = 1 / ratio
    page = blank_viewer(context)
    started = time.monotonic()
    choose_photo(page, TEMPLATE_PHOTO)
    opening = time.monotonic() - started
    found = page.evaluate(HANDLE_POSITIONS)
    errors = [max(abs(x / 100 - u / TEMPLATE_SIZE[0]), abs(y / 100 - v / TEMPLATE_SIZE[1]))
              for (x, y), (u, v) in zip(found, TEMPLATE_CORNERS)]
    check("自動抓邊：範本四角抓到（各角誤差 2% 內）", len(errors) == 4 and max(errors) < 0.02,
          f"誤差 {[f'{v:.3f}' for v in errors]}（選照片到面板出現 {opening:.2f} 秒）")
    shown = page.evaluate(PANEL_BUTTONS)
    check("有抓到：左右兩欄、外框、五顆按鈕（含分段控制），不顯示拖角提示", shown == ["取消", "旋轉", "去陰影", "原色", "建立 PDF"]
          and page.is_visible("#scan-outline polygon") and page.is_visible("#scan-source") and page.is_visible("#scan-result")
          and page.is_hidden("#scan-hint") and page.get_attribute("#scan-shadow", "aria-pressed") == "true", str(shown))
    handles = page.locator(".scan-handle")
    check("開面板就有四個可拖角點（不進 Tab 順序、可按範圍 ≥ 32px）", page.locator(".scan-handle:visible").count() == 4
          and all(handles.nth(i).get_attribute("tabindex") == "-1" and handles.nth(i).bounding_box()["width"] >= 32
                  for i in range(4)))
    check("空白檢視器（沒開文件）：按鈕顯示「建立 PDF」", page.text_content("#scan-add") == "建立 PDF", page.text_content("#scan-add"))
    page.screenshot(path=SHOTS / "scan-2-面板.png")
    with viewer_theme(context, 1):
        light = blank_viewer(context)
        choose_photo(light, TEMPLATE_PHOTO)
        light.screenshot(path=SHOTS / "scan-2-面板-淺色.png")
        light.close()
    page.set_viewport_size({"width": 600, "height": 900})
    page.screenshot(path=SHOTS / "scan-2-面板-600.png")
    page.set_viewport_size({"width": 1280, "height": 900})
    center_check(page, "有抓到")
    seconds = add_photo(page, 1)
    page.screenshot(path=SHOTS / "ui-閱讀-掃描.png")
    data = document_bytes(page)
    _, size, pixels, rendered = scan_pdf_info(data)
    rendered.save(SHOTS / "scan-4-範本結果.png")
    check("範本加到空白：單頁 A4、只留紙張（A4 比例）", size == (595.28, 841.89)
          and abs(pixels[1] / pixels[0] - 1.414) < 0.02, f"{size} {pixels}（{seconds:.1f} 秒）")
    page.wait_for_function("() => document.title.startsWith('*')", timeout=15000)
    check("新 PDF：檔名、未存提醒、空白畫面消失、按鈕啟用", page.title() == "* scan-quote-masked-掃描.pdf" and page.evaluate(HAS_PROMPT)
          and page.locator("#pdfstampBlank").count() == 0 and page.is_enabled("#downloadButton") and page.is_enabled("#pdfstampEncrypt"),
          page.title())
    add_signature(page, seal)
    page.evaluate(FAKE_PICKER)
    page.keyboard.press(f"{MOD}+s")
    page.wait_for_function("() => window.__downloads.length", timeout=15000)
    check("新 PDF：儲存走下載", page.evaluate("window.__downloads") == ["scan-quote-masked-掃描.pdf"])
    bind_disk(page, folder)
    page.evaluate(FAKE_PICKER)
    expire_activation(page)
    call, locked = encrypt_click(page)
    ok, detail = inspect_encrypted(folder / call["name"]) if locked else (False, "沒寫出")
    check("新 PDF：蓋章後 AES-256 加密另存", ok, detail)
    check("範本原檔沒有被改", TEMPLATE_PHOTO.read_bytes() == before)
    page.close()


# 版面量測（視窗座標）：兩邊畫面、欄位、按鈕列、面板；沒顯示的是 null。
PANEL_LAYOUT = """() => Object.fromEntries(Object.entries({
  source: '#scan-source', frame: '#scan-frame', result: '#scan-result', actions: '.scan-actions',
  dialog: '#pdfstampPhotoDialog', left: '#scan-original .scan-stage', right: '.scan-output .scan-stage'}).map(([name, selector]) => {
    const r = document.querySelector(selector).getBoundingClientRect();
    return [name, r.width ? [r.x, r.y, r.right, r.bottom].map(v => Math.round(v * 10) / 10) : null];
  }))"""


def inside(box, outer):
    return box[0] >= outer[0] - 1 and box[1] >= outer[1] - 1 and box[2] <= outer[2] + 1 and box[3] <= outer[3] + 1


def center_check(page, label):
    """左欄照片與右欄結果的垂直中心差 <= 15px（兩欄垂直置中）。"""
    gap = page.evaluate("""(() => {
      const mid = s => { const r = document.querySelector(s).getBoundingClientRect(); return (r.top + r.bottom) / 2; };
      return Math.abs(mid('#scan-source') - mid('#scan-result'));
    })()""")
    check(f"版面（{label}）：左欄照片與右欄結果垂直置中（差 ≤ 15px）", gap <= 15, f"差 {gap:.1f}px")


def rotate_layout(page, label, shot=None):
    """旋轉一圈：欄位、按鈕列、面板都不動，兩欄等寬、兩邊畫面各留在自己的欄位裡。"""
    layouts = []
    for turn in range(5):
        layouts.append(page.evaluate(PANEL_LAYOUT))
        if turn == 1 and shot:
            page.screenshot(path=SHOTS / shot)
        if turn < 4:
            page.click("#scan-rotate")
    first = layouts[0]
    fixed = all(l[name] == first[name] for l in layouts for name in ("left", "right", "actions", "dialog"))
    contained = all(inside(l["result"], l["right"]) and inside(l["source"], l["left"])
                    and all(abs(a - b) <= 1 for a, b in zip(l["source"], l["frame"])) for l in layouts)
    placed = all(l["left"][2] <= l["right"][0] and l["left"][1] < l["right"][3]
                 and abs((l["left"][2] - l["left"][0]) - (l["right"][2] - l["right"][0])) <= 1 for l in layouts)
    check(f"版面（{label}）：旋轉 0/90/180/270 度欄位與按鈕列不動、兩欄等寬、畫面在欄位內",
          fixed and contained and placed, str(layouts))


def whole_tests(context, work):
    """旋轉與窄視窗版面；抓不到（只有桌面）時角點在照片四角，輕碰或拖回四角都是整張、不湊 A4。"""
    page = blank_viewer(context)
    choose_photo(page, TEMPLATE_PHOTO)
    rotate_layout(page, "有抓到", shot="scan-9-旋轉90度.png")
    for width in (600, 375):
        page.set_viewport_size({"width": width, "height": 900})
        rotate_layout(page, f"窄視窗 {width}px", shot=f"scan-12-窄視窗{width}.png")
        # [面板內部超寬、面板超出視窗、面板讓整頁多出的寬度]；檢視器工具列本身在窄視窗的寬度不算面板的。
        overflow = page.evaluate("""(() => {
          const dialog = document.querySelector('#pdfstampPhotoDialog'), root = document.documentElement;
          const box = dialog.getBoundingClientRect(), open = root.scrollWidth;
          const inner = dialog.scrollWidth - dialog.clientWidth;
          dialog.style.display = 'none';
          const closed = root.scrollWidth;
          dialog.style.display = '';
          return [inner, Math.max(-box.left, box.right - root.clientWidth), open - closed];
        })()""")
        check(f"版面（窄視窗 {width}px）：面板沒有水平捲軸", max(overflow) <= 0, str(overflow))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.close()

    desk = work / "空桌.jpg"
    size = (900, 1200)  # 比例 0.75，與 A4 差 6%：被湊成 A4 就看得出來
    Image.blend(Image.new("RGB", size, (150, 115, 80)), Image.effect_noise(size, 30).convert("RGB"), 0.1).save(desk, quality=92)

    def open_desk():
        page = blank_viewer(context)
        choose_photo(page, desk)
        return page

    def output(page):
        add_photo(page, 1)
        pixels = scan_pdf_info(document_bytes(page))[2]
        page.close()
        return pixels

    page = open_desk()
    check("抓不到：角點在照片四角、顯示「拖四個角對齊紙張」", page.locator(".scan-handle:visible").count() == 4
          and page.evaluate(HANDLE_POSITIONS) == FULL_FRAME and page.is_visible("#scan-hint"))
    center_check(page, "抓不到")
    rotate_layout(page, "抓不到")
    page.screenshot(path=SHOTS / "scan-8-抓不到.png")
    check("抓不到：輸出維持原照片比例，不湊 A4", output(page) == size)

    # 手動拖到中間 50% 的矩形（450x600）：手把停在放的位置，輸出四邊各內收 1%（長邊 588，不收是 600）。
    placed = [[25, 25], [75, 25], [75, 75], [25, 75]]
    for turns in (0, 1):
        page = open_desk()
        frame = page.locator("#scan-frame").bounding_box()
        for i, (x, y) in enumerate(placed):
            drag_handle(page, i, frame["x"] + frame["width"] * x / 100, frame["y"] + frame["height"] * y / 100)
        kept = page.evaluate(HANDLE_POSITIONS)
        for _ in range(turns):
            page.click("#scan-rotate")
        pixels = output(page)
        check(f"手動拖角（旋轉 {turns * 90} 度）：手把停在原位、輸出內收 1%",
              all(abs(a - b) < 0.5 for p, q in zip(kept, placed) for a, b in zip(p, q))
              and abs(max(pixels) - 588) <= 5, f"{kept} {pixels}")

    page = open_desk()
    box = page.locator(".scan-handle").first.bounding_box()
    drag_handle(page, 0, box["x"] + 18, box["y"] + 18)
    nudged = page.evaluate(HANDLE_POSITIONS)
    pixels = output(page)
    check("抓不到：輕碰角點，輸出比例不變", nudged != FULL_FRAME and pixels == size, f"{nudged[0]} {pixels}")

    page = open_desk()
    frame = page.locator("#scan-frame").bounding_box()
    starts = [drag_handle(page, i, frame["x"] + frame["width"] / 2 + (i in (1, 2)) * 60,
                          frame["y"] + frame["height"] / 2 + (i > 1) * 60) for i in range(4)]
    away = page.evaluate(HANDLE_POSITIONS)
    for i, start in enumerate(starts):
        box = page.locator(".scan-handle").nth(i).bounding_box()
        drag_handle(page, i, *start)
    pixels = output(page)
    check("拖離再拖回四角：等於整張", away != FULL_FRAME and pixels == size, f"{away} {pixels}")


def adjust_tests(context, folder, photo):
    """拖角、去陰影、旋轉：結果與原本的掃描流程一致。"""
    def make(shadow, turns=0):
        page = blank_viewer(context)
        choose_photo(page, photo)
        scan_drag_corners(page)
        if not shadow:
            page.click("#scan-color")
            check("分段控制：選「原色」後「去陰影」不再選取",
                  [page.get_attribute(i, "aria-pressed") for i in ("#scan-shadow", "#scan-color")] == ["false", "true"])
            page.click("#scan-color")
            check("分段控制：再按一次已選的不會反向切換", page.get_attribute("#scan-color", "aria-pressed") == "true")
        for _ in range(turns):
            page.click("#scan-rotate")
        add_photo(page, 1)
        data = document_bytes(page)
        page.close()
        return scan_pdf_info(data)

    pages, size, pixels, plain = make(False)
    plain.save(SHOTS / "scan-5-不去陰影.png")
    check("拉正：單頁 A4 直式", pages == 1 and size == (595.28, 841.89), f"{pages} 頁 {size}")
    check("拉正：解析度不放大（長邊約等於照片裡的紙長邊）", 1450 < pixels[1] < 1620 and abs(pixels[1] / pixels[0] - 1.414) < 0.02, str(pixels))
    corners = [plain.getpixel((x, y)) for x in (6, plain.width - 7) for y in (6, plain.height - 7)]
    check("拉正：四角拉正後是紙、沒有桌面色", all(min(c) > 110 and max(c) - min(c) < 25 for c in corners), str(corners))
    red = lambda r, g, b: r > 90 and g < 0.45 * r and b < 0.45 * r
    blue = lambda r, g, b: b > 90 and r < 0.6 * b and g < 0.7 * b
    check("拉正：紅章與藍簽名保留顏色", count_pixels(plain, red) > 800 and count_pixels(plain, blue) > 200,
          f"red={count_pixels(plain, red)} blue={count_pixels(plain, blue)}")
    _, _, _, flat = make(True)
    flat.save(SHOTS / "scan-6-去陰影.png")
    corners = [flat.getpixel((x, y)) for x in (6, flat.width - 7) for y in (6, flat.height - 7)]
    white = lambda r, g, b: min(r, g, b) > 244
    check("去陰影後紙面變白", all(min(c) > 244 for c in corners) and count_pixels(flat, white) > 0.7 * flat.width * flat.height,
          f"{corners} white={count_pixels(flat, white) / (flat.width * flat.height):.2f}")
    grey = flat.getpixel((int(flat.width * 0.75), int(flat.height * 965 / 1414)))
    check("去陰影：灰色塊沒有被漂白", 140 < min(grey) and max(grey) < 215, str(grey))
    check("去陰影後紅章與藍簽名仍在", count_pixels(flat, red) > 800 and count_pixels(flat, blue) > 200,
          f"red={count_pixels(flat, red)} blue={count_pixels(flat, blue)}")
    landscape = make(False, turns=1)
    check("旋轉 90 度：A4 橫式", landscape[1] == (841.89, 595.28), str(landscape[1]))
    check("轉滿一圈回到直式", make(False, turns=4)[1] == (595.28, 841.89))


def make_form_pdf(path):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 100), "表單與章：合併測試", fontname="china-t", fontsize=20)
    widget = pymupdf.Widget()
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.field_name = "f1"
    widget.field_value = ""
    widget.rect = pymupdf.Rect(72, 130, 300, 160)
    page.add_widget(widget)
    document.save(path)


def merge_tests(context, work, seal):
    """加到已有文件：章、中文註記、表單值仍在；插在目前頁之後；存回原檔。"""
    folder = work / "合併"
    folder.mkdir()
    pdf = folder / "訂單.pdf"
    make_form_pdf(pdf)
    before = pdf.read_bytes()
    page = open_pdf(context, pdf)
    page.wait_for_selector("#viewer .annotationLayer input")
    page.fill("#viewer .annotationLayer input", "王小明 123")
    add_signature(page, seal)
    move_and_resize(page)
    page.click("#editorFreeTextButton")
    page.wait_for_timeout(500)
    target = page.locator("#viewer .page").first.bounding_box()
    page.mouse.click(target["x"] + 150, target["y"] + 500)
    page.wait_for_selector(".freeTextEditor .internal:focus")
    page.keyboard.type("中文註記")
    page.keyboard.press("Escape")
    page.click("#editorFreeTextButton")
    page.wait_for_timeout(500)
    choose_photo(page, TEMPLATE_PHOTO)
    # 面板開著時按鍵不可作用到文件。
    page.evaluate("window.__calls = []")
    page.keyboard.press(f"{MOD}+s")
    page.keyboard.press("Delete")
    page.wait_for_timeout(1000)
    check("面板開著：⌘S 不存檔、Delete 不刪章", page.evaluate("window.__calls.length") == 0 and downloads(page) == 0
          and page.locator(".stampEditor").count() == 1)
    saved_first = base64.b64decode(page.evaluate(
        "PDFViewerApplication.pdfDocument.saveDocument().then(d => btoa(Array.from(d, b => String.fromCharCode(b)).join('')))"))
    first = add_photo(page, 2)
    data = document_bytes(page)

    def rects(content):
        with pymupdf.open(stream=content, filetype="pdf") as document:
            return sorted((a.type[1], [round(v, 1) for v in a.rect]) for a in document[0].annots())

    check("合併後：章與中文註記的位置、大小不變", rects(data) == rects(saved_first), f"{rects(saved_first)} → {rects(data)}")
    pages, fields, notes = page_marks(data)
    check("加到已有 PDF：兩頁、照片插在後面", len(pages) == 2 and pages[1][0] == 1, f"{pages}（{first:.1f} 秒）")
    check("合併後：章與中文註記仍在第一頁", pages[0][1].count("Stamp") == 1 and notes == ["中文註記"], f"{pages[0][1]} {notes}")
    check("合併後：表單值仍在", fields == ["王小明 123"]
          and page.locator("#viewer .annotationLayer input").first.input_value() == "王小明 123", str(fields))
    page.wait_for_function("() => PDFViewerApplication.page === 2", timeout=15000)
    check("合併後：停在新加的頁、標題「*」與離開提示", page.title().startswith("*") and page.evaluate(HAS_PROMPT), page.title())
    check("合併後：記住磁碟上原檔內容、原檔沒被動", base64.b64decode(page.evaluate(
        "btoa(Array.from(PDFViewerApplication.pdfDocument._pdfStampDisk, b => String.fromCharCode(b)).join(''))")) == before
        and pdf.read_bytes() == before)
    page.screenshot(path=SHOTS / "scan-7-合併後.png")

    # 第二張照片：插在目前頁（第 1 頁）之後。
    page.evaluate("PDFViewerApplication.page = 1")
    page.wait_for_timeout(500)
    choose_photo(page, work / "加照片" / "假照片.jpg")
    second = add_photo(page, 3)
    with pymupdf.open(stream=document_bytes(page), filetype="pdf") as document:
        widths = [p.get_images(full=True)[0][2] if p.get_images() else 0 for p in document]
        middle = document[1].get_images()[0][2:4]
    pages, fields, notes = page_marks(document_bytes(page))
    check("第二張照片插在目前頁之後，前一張往後移", len(pages) == 3 and abs(middle[1] / middle[0] - 1.414) < 0.02,
          f"{widths} {middle}（{second:.1f} 秒）")
    check("再合併一次：章、註記、表單值仍在", pages[0][1].count("Stamp") == 1 and notes == ["中文註記"] and fields == ["王小明 123"],
          f"{pages} {notes} {fields}")
    # 合併後的章與註記能不能再拖移（記錄實測結果）。
    page.evaluate("PDFViewerApplication.page = 1")
    page.click("#editorStampButton")
    page.wait_for_timeout(1500)
    stamps = page.locator(".stampEditor").count()
    check("合併後：原有的章仍可選取編輯", stamps == 1, str(stamps))
    page.click("#editorStampButton")
    page.click("#editorFreeTextButton")
    page.wait_for_timeout(1500)
    notes_editable = page.locator(".freeTextEditor").count()
    check("合併後：原有的中文註記仍可編輯", notes_editable == 1, str(notes_editable))
    page.click("#editorFreeTextButton")
    page.wait_for_timeout(500)

    # 取消存檔：仍算未存。
    page.evaluate("window.__mode = 'cancel'; window.__calls = []")
    expire_activation(page)
    page.keyboard.press(f"{MOD}+s")
    page.wait_for_function("() => window.__calls.length")
    page.wait_for_timeout(1500)
    check("合併後取消存檔：仍算未存、原檔沒改", page.title().startswith("*") and page.evaluate(HAS_PROMPT) and pdf.read_bytes() == before)
    page.evaluate("window.__mode = 'ok'")
    count = downloads(page)
    call = save(page, lambda: page.click("#downloadButton"))
    pages, fields, notes = page_marks(pdf.read_bytes())
    check("合併後儲存：系統存檔視窗、寫回原檔（不是下載）", call["name"] == pdf.name and downloads(page) == count, str(call))
    check("存回的原檔：三頁、章、中文註記、表單值都在", len(pages) == 3 and pages[0][1].count("Stamp") == 1
          and notes == ["中文註記"] and fields == ["王小明 123"], f"{pages} {notes} {fields}")
    page.wait_for_function("() => !document.title.startsWith('*')", timeout=15000)
    check("存檔後不再算未存", not page.evaluate(HAS_PROMPT), page.title())
    expire_activation(page)
    page.evaluate("window.__pick = '訂單-Yinji.pdf'")
    call, locked = encrypt_click(page)
    if locked:
        with pymupdf.open(folder / "訂單-Yinji.pdf") as document:
            left = [a.type[1] for p in document for a in p.annots()] + [w.field_name for p in document for w in p.widgets()]
            info, count = document.metadata.get("encryption") or "", len(document)
    check("合併後 qpdf 加密另存：AES-256、三頁、章、中文註記、表單都已壓平", bool(locked) and "256" in info and count == 3 and not left,
          f"{info} {count} 頁 {left}" if locked else "沒寫出")
    if locked:
        image = cjk_render(locked)[0]
        with pymupdf.open(stream=saved_first, filetype="pdf") as document:
            boxes = [a.rect for a in document[0].annots() if a.type[1] == "FreeText"]
            boxes += [w.rect for w in document[0].widgets()]
        inks = [cjk_ink(image, rect)[0] for rect in boxes]
        check("合併後加密另存：中文註記與表單值看得到字", len(inks) == 2 and min(inks) > 60, str(inks))
    page.close()


# ---- 中文文字註記與表單欄位：別的閱讀器（PDFium）要看得到字 ----

CJK_SCALE = 2  # 算圖倍率（像素／點）
CJK_FIELDS = {  # 名稱: (頁, 矩形, 值)
    "single": (0, (72, 130, 300, 160), "王小明"),
    "narrow": (0, (72, 180, 162, 196), "很長的中文欄位值需要縮小才放得下"),
    "multi": (0, (72, 220, 300, 300), "第一行中文\n第二行 mixed ABC\n第三行很長很長很長很長很長很長很長很長很長很長要自動折行"),
    "right": (0, (72, 320, 300, 344), "靠右中文"),
    "comb": (0, (72, 350, 300, 374), "中文AB"),
    "combo": (0, (72, 380, 200, 402), "乙方"),
    "en": (0, (72, 410, 300, 434), "John Smith"),
    "rot": (1, (72, 130, 100, 330), "旋轉頁欄位"),
}
CJK_NOTES = ["中文註記", "hello note", "ABC 中文\n第二行"]
CJK_ROTATED_NOTE = "旋轉頁中文註記"


def make_cjk_pdf(path):
    document = pymupdf.open()
    for number in range(2):
        page = document.new_page()
        page.insert_text((72, 100), "base text", fontsize=20)
        for name, (index, rect, _) in CJK_FIELDS.items():
            if index != number:
                continue
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = name
            widget.rect = pymupdf.Rect(rect)
            if name == "combo":
                widget.field_type = pymupdf.PDF_WIDGET_TYPE_COMBOBOX
                widget.choice_values = ["甲方", "乙方"]
                widget.field_value = "甲方"
            if name == "narrow":
                widget.text_fontsize = 12
            if name == "multi":
                widget.field_flags = pymupdf.PDF_TX_FIELD_IS_MULTILINE
                widget.text_fontsize = 12
            if name == "comb":
                widget.field_flags = pymupdf.PDF_TX_FIELD_IS_COMB
                widget.text_maxlen = 8
            added = page.add_widget(widget)
            if name == "right":
                document.xref_set_key(added.xref, "Q", "2")
            if name == "rot":  # 旋轉頁上讀得正的欄位
                document.xref_set_key(added.xref, "MK", "<</R 90>>")
    document[1].set_rotation(90)
    document.save(path)


def cjk_rects(data):
    """{(頁, 名稱或註記內容): (顯示座標矩形, 外觀串流)}。"""
    out = {}
    with pymupdf.open(stream=data, filetype="pdf") as document:
        for number, page in enumerate(document):
            items = [(a.info["content"].replace("\r", "\n"), a) for a in page.annots()]
            items += [(w.field_name, w) for w in page.widgets()]
            for key, item in items:
                kind, value = document.xref_get_key(item.xref, "AP/N")
                stream = document.xref_stream(int(value.split()[0])) if kind == "xref" else b""
                out[number, key] = (item.rect * page.rotation_matrix, stream)
    return out


def cjk_render(data):
    """用 PDFium 算圖（含表單層）；不用 MuPDF，它會自己補外觀，看不出缺字。"""
    document = pdfium.PdfDocument(data)
    document.init_forms()
    images = [page.render(scale=CJK_SCALE, may_draw_forms=True).to_pil().convert("RGB") for page in document]
    document.close()
    return images


def cjk_ink(image, rect):
    """矩形內的墨跡：(像素數, 相對矩形左上的外框（點）, 紅色像素數)。"""
    crop = image.crop([round(v * CJK_SCALE) for v in rect])
    marks = crop.convert("L").point(lambda v: 255 if v < 190 else 0)
    bbox = marks.getbbox()
    red = count_pixels(crop, lambda r, g, b: r > 180 and g < 90 and b < 90)
    return marks.histogram()[255], [v / CJK_SCALE for v in bbox] if bbox else None, red


def cjk_check(data, rects, label):
    images = cjk_render(data)
    ink = {key: cjk_ink(images[key[0]], rect) for key, (rect, _) in rects.items()}
    keys = [(index, name) for name, (index, _, _) in CJK_FIELDS.items()]
    keys += [(0, note) for note in CJK_NOTES] + [(1, CJK_ROTATED_NOTE)]
    missing = [(key, ink.get(key, (0,))[0]) for key in keys if ink.get(key, (0,))[0] < 60]
    check(f"{label}：中文與英數的註記、欄位 PDFium 算圖都看得到字", not missing, str(missing))
    if missing:
        return images
    # 欄位內的字留有邊距（沒有溢出被裁掉）。
    for name in ("single", "narrow", "multi", "right", "comb"):
        rect = rects[0, name][0]
        _, (x0, y0, x1, y1), _ = ink[0, name]
        check(f"{label}：欄位 {name} 的字在欄內、沒有貼邊被裁", x0 >= 0.5 and y0 >= 0.5 and x1 <= rect.width - 0.5
              and y1 <= rect.height - 0.5, f"{(x0, y0, x1, y1)} 欄 {rect.width:.0f}×{rect.height:.0f}")
    right = ink[0, "right"][1]
    check(f"{label}：靠右欄位靠右", right[0] > 100 and right[2] > rects[0, "right"][0].width - 6, str(right))
    multi = ink[0, "multi"][1]
    check(f"{label}：多行欄位分成多行", multi[3] - multi[1] > 45, str(multi))
    rot, note = ink[1, "rot"][1], ink[1, CJK_ROTATED_NOTE][1]
    check(f"{label}：旋轉頁的欄位與註記是橫的（讀得正）",
          rot[2] - rot[0] > 3 * (rot[3] - rot[1]) and note[2] - note[0] > 3 * (note[3] - note[1]), f"{rot} {note}")
    red = ink[0, "中文註記"]
    check(f"{label}：中文註記的顏色（紅）與字級（20 點）", red[2] > 100 and 14 < red[1][3] - red[1][1] < 23, str(red))
    return images


def cjk_note(page, number, text, x, y, size, color="#000000"):
    for kind, value in ((11, size), (12, color)):  # FREETEXT_SIZE、FREETEXT_COLOR
        page.evaluate("([type, value]) => PDFViewerApplication.eventBus.dispatch('switchannotationeditorparams',"
                      " {source: null, type, value})", [kind, value])
    target = page.locator("#viewer .page").nth(number).bounding_box()
    page.mouse.click(target["x"] + x, target["y"] + y)
    page.wait_for_selector(".freeTextEditor .internal:focus")
    for index, line in enumerate(text.split("\n")):
        if index:
            page.keyboard.press("Enter")
        page.keyboard.type(line)
    page.keyboard.press("Escape")  # 定稿
    page.wait_for_timeout(300)
    page.keyboard.press("Escape")  # 取消選取：下一則的字級、顏色才不會改到這則
    page.wait_for_timeout(300)


def editor_mode(page, mode):
    """直接切換編輯模式（工具鈕在面板收起時按下只會重開面板）。"""
    page.evaluate("mode => PDFViewerApplication.eventBus.dispatch('switchannotationeditormode', {source: null, mode})", mode)
    page.wait_for_function("mode => PDFViewerApplication.pdfViewer.annotationEditorMode === mode", arg=mode)
    page.wait_for_timeout(500)


def cjk_tests(pw, work):
    folder = work / "中文外觀"
    folder.mkdir()
    pdf = folder / "表單.pdf"
    make_cjk_pdf(pdf)
    context = launch(pw, str(work / "profile-cjk"))
    allow_file_access(context)
    page = open_pdf(context, pdf)
    page.evaluate("PDFViewerApplication.pdfViewer.currentScale = 1")
    page.wait_for_selector('#viewer .annotationLayer input[name="single"]')

    def fill(name):
        value = CJK_FIELDS[name][2]
        if name == "combo":
            page.select_option(f'#viewer .annotationLayer select[name="{name}"]', value)
        else:
            page.fill(f'#viewer .annotationLayer [name="{name}"]', value)

    for name, (index, _, _) in CJK_FIELDS.items():
        if index == 0:
            fill(name)
    editor_mode(page, 3)  # 文字註記
    for (text, size, color), y in zip(zip(CJK_NOTES, (20, 14, 14), ("#ff0000", "#000000", "#000000")), (300, 380, 440)):
        cjk_note(page, 0, text, 480, y, size, color)
    editor_mode(page, 0)
    page.evaluate("PDFViewerApplication.page = 2")
    page.wait_for_selector('#viewer .annotationLayer input[name="rot"]')
    fill("rot")
    editor_mode(page, 3)
    cjk_note(page, 1, CJK_ROTATED_NOTE, 450, 250, 14)
    editor_mode(page, 0)

    saved = base64.b64decode(page.evaluate(
        "PDFViewerApplication.pdfDocument.saveDocument().then(d => btoa(Array.from(d, b => String.fromCharCode(b)).join('')))"))
    (folder / "一般儲存.pdf").write_bytes(saved)
    rects = cjk_rects(saved)
    plain = cjk_check(saved, rects, "一般儲存")
    check("英數不受影響：英文註記與欄位仍是 pdf.js 的文字外觀",
          all(b"Tj" in s and b"YjText" not in s for s in (rects[0, "hello note"][1], rects[0, "en"][1]))
          and b"YjText" in rects[0, "中文註記"][1] and b"YjText" in rects[0, "single"][1])
    with pymupdf.open(stream=saved, filetype="pdf") as document:
        need = document.xref_get_key(document.pdf_catalog(), "AcroForm/NeedAppearances")
    check("一般儲存：沒有設 NeedAppearances", need[1] != "true", str(need))

    expire_activation(page)
    page.evaluate("window.__pick = '表單-Yinji.pdf'")
    call, locked = encrypt_click(page)
    if locked:
        with pymupdf.open(stream=locked, filetype="pdf") as document:
            left = [a.type[1] for p in document for a in p.annots()] + [w.field_name for p in document for w in p.widgets()]
            info = document.metadata.get("encryption") or ""
        check("加密另存：AES-256、註記與欄位都已壓平", "256" in info and not left, f"{info} {left}")
        images = cjk_check(locked, rects, "加密另存")
        SHOTS.mkdir(exist_ok=True)
        (SHOTS / "cjk-加密另存.pdf").write_bytes(locked)
        (SHOTS / "cjk-一般儲存.pdf").write_bytes(saved)
        sheet = Image.new("RGB", (sum(i.width for i in (plain[0], images[0], images[1])) + 40, plain[0].height), (90, 90, 90))
        x = 0
        for image in (plain[0], images[0], images[1]):
            sheet.paste(image, (x, 0))
            x += image.width + 20
        sheet.save(SHOTS / "cjk-對照.png")
    else:
        check("加密另存：中文表單與註記有寫出檔案", False)
    page.close()

    # 一般儲存的檔案重開後，中文註記仍可編輯，內容、顏色照舊。
    page = open_pdf(context, folder / "一般儲存.pdf")
    editor_mode(page, 3)
    page.wait_for_selector(".freeTextEditor")
    page.wait_for_timeout(1000)
    editors = page.evaluate("Array.from(document.querySelectorAll('.page[data-page-number=\"1\"] .freeTextEditor .internal'),"
                            " e => [e.innerText.trim().replaceAll('\\u00a0', ' '), getComputedStyle(e).color])")
    texts = sorted(t for t, _ in editors)
    check("重開：三則註記仍可編輯、內容照舊", texts == sorted(CJK_NOTES), str(editors))
    check("重開：中文註記顏色照舊", ["中文註記", "rgb(255, 0, 0)"] in editors, str(editors))
    page.close()
    extension_errors(context, "中文外觀")
    context.close()
    cjk_no_canvas_tests(pw, work, pdf)


def cjk_no_canvas_tests(pw, work, pdf):
    """worker 配置不出畫布時（用改過的擴充功能副本模擬）：欄位值照存，改設 NeedAppearances。"""
    broken = work / "extension-nocanvas"
    shutil.copytree(EXTENSION, broken)
    worker = broken / "content/build/pdf.worker.mjs"
    worker.write_text("globalThis.OffscreenCanvas = class { constructor() { throw new RangeError('canvas'); } };\n"
                      + worker.read_text(encoding="utf-8"), encoding="utf-8")
    context = launch(pw, str(work / "profile-nocanvas"), extension=str(broken))
    allow_file_access(context)
    page = open_pdf(context, pdf)
    page.fill('#viewer .annotationLayer [name="single"]', "中文值")
    saved = page.evaluate(
        "PDFViewerApplication.pdfDocument.saveDocument()"
        ".then(d => btoa(Array.from(d, b => String.fromCharCode(b)).join('')), e => '')")
    values, need = [], None
    if saved:
        with pymupdf.open(stream=base64.b64decode(saved), filetype="pdf") as document:
            values = [w.field_value for w in document[0].widgets() if w.field_name == "single"]
            need = document.xref_get_key(document.pdf_catalog(), "AcroForm")
            need = document.xref_object(int(need[1].split()[0])) if need[0] == "xref" else need[1]
    check("畫不出中文外觀：欄位值照存、設 NeedAppearances", values == ["中文值"] and "/NeedAppearances true" in (need or ""),
          f"{values} {need}")
    editor_mode(page, 3)
    cjk_note(page, 0, "中文註記", 480, 300, 14)
    editor_mode(page, 0)
    outcome = page.evaluate("PDFViewerApplication.pdfDocument.saveDocument().then(() => 'saved', e => e.message)")
    check("畫不出中文外觀：文字註記不會默默不見（存檔丟出錯誤）", "yjTextImage" in outcome, outcome)
    page.evaluate(FAKE_PICKER)
    # 網頁上的 PDF 走上游的下載儲存（file: 走覆寫原檔，錯誤本來就會顯示）。
    page.evaluate("PDFViewerApplication._downloadUrl = 'https://example.invalid/form.pdf'")
    page.evaluate("PDFViewerApplication.save()")
    alerts = page.evaluate("window.__alerts")
    check("畫不出中文外觀：下載儲存時告知下載的是原檔", len(alerts) == 1 and "不含" in alerts[0], str(alerts))
    page.close()
    context.close()


def refuse_tests(context, work):
    folder = work / "擋下"
    folder.mkdir()
    pdf = folder / "一般.pdf"
    make_pdf(pdf)
    secret = folder / "有密碼.pdf"
    with pymupdf.open(pdf) as document:
        document.save(secret, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="open-1234", owner_pw="owner-1234")
    page = context.new_page()
    page.goto(secret.as_uri())
    page.wait_for_selector("#password", state="visible", timeout=LOAD_WAIT_MS)
    page.fill("#password", "open-1234")
    page.click("#passwordSubmit")
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    page.evaluate(FAKE_PICKER)
    page.click("#pdfstampPhoto")
    page.wait_for_function("() => window.__alerts.length")
    check("加密的 PDF：擋下並提示", "有加密" in page.evaluate("window.__alerts[0]") and page.locator(PANEL_OPEN).count() == 0)
    page.close()

    signed = folder / "已簽章.pdf"
    make_signature_pdf(signed, True)
    page = open_pdf(context, signed)
    asked, answers = [], [False, True]
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if answers.pop(0) else d.dismiss()))
    choose_photo(page, TEMPLATE_PHOTO)
    check("已開 PDF：按鈕顯示「插入下一頁」", page.text_content("#scan-add") == "插入下一頁", page.text_content("#scan-add"))
    page.click("#scan-add")
    page.wait_for_function("() => !document.querySelector('#scan-add').disabled", timeout=60000)
    check("有簽章：先提醒，按取消不合併", len(asked) == 1 and "簽章" in asked[0]
          and page.evaluate("PDFViewerApplication.pdfDocument.numPages") == 1, str(asked))
    add_photo(page, 2)
    check("有簽章：按確定才合併", len(asked) == 2)
    page.close()


def open_pdf_tests(context, work, seal):
    """空白檢視器開 PDF：檔案選擇、拖放、有密碼。"""
    folder = work / "從空白開 PDF"
    folder.mkdir()
    pdf = folder / "報價單.pdf"
    make_pdf(pdf)
    original = pdf.read_bytes()
    page = blank_viewer(context)
    with page.expect_file_chooser() as chooser:
        page.click("#pdfstampBlankOpen")
    chooser.value.set_files(str(pdf))
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    name = page.evaluate("PDFViewerApplication._docFilename")
    check("空白開 PDF（選檔）：保留檔名、沒有「未存」", name == pdf.name and not page.evaluate(HAS_PROMPT)
          and page.locator("#pdfstampBlank").count() == 0, name)
    bind_disk(page, folder)
    page.evaluate(FAKE_PICKER)
    add_signature(page, seal)
    expire_activation(page)
    call, data = encrypt_click(page)
    check("空白開 PDF：加密另存建議檔名、起始位置", call["name"] == "報價單-Yinji.pdf" and call["startIn"] == "desktop"
          and data is not None, str(call))
    page.evaluate("() => { window.__calls = []; window.__downloads = []; }")
    page.keyboard.press(f"{MOD}+s")
    page.wait_for_function("() => window.__downloads.length", timeout=15000)
    check("空白開 PDF：儲存走下載、原檔沒改", page.evaluate("window.__downloads") == [pdf.name]
          and page.evaluate("window.__calls.length") == 0 and pdf.read_bytes() == original)
    page.close()

    page = blank_viewer(context)
    page.evaluate(
        """b64 => {
          const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
          const transfer = new DataTransfer();
          transfer.items.add(new File([bytes], "拖進來.pdf", { type: "application/pdf" }));
          window.dispatchEvent(new DragEvent("drop", { dataTransfer: transfer, cancelable: true }));
        }""", base64.b64encode(original).decode())
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    check("空白開 PDF（拖放）", page.evaluate("PDFViewerApplication._docFilename") == "拖進來.pdf")
    page.close()

    secret = folder / "有密碼.pdf"
    with pymupdf.open(pdf) as document:
        document.save(secret, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="open-1234", owner_pw="owner-1234")
    page = blank_viewer(context)
    page.set_input_files("#pdfstampOpenFile", str(secret))
    page.wait_for_selector("#password", state="visible", timeout=LOAD_WAIT_MS)
    page.fill("#password", "open-1234")
    page.click("#passwordSubmit")
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    check("空白開 PDF：有密碼的問密碼後開得起來", page.evaluate("PDFViewerApplication._docFilename") == secret.name)
    page.close()


def insert_pdf_tests(context, work):
    """工具列按鈕：兩種文字、插入多頁 PDF、擋加密與壞檔、沒開文件時開啟。"""
    folder = work / "插入 PDF"
    folder.mkdir()
    SHOTS.mkdir(exist_ok=True)

    def text_pdf(name, *texts, **save):
        path = folder / name
        with pymupdf.open() as document:
            for text in texts:
                document.new_page().insert_text((72, 72), text, fontsize=24)
            document.save(path, **save)
        return path

    def texts(data):
        with pymupdf.open(stream=data, filetype="pdf") as document:
            return [p.get_text().strip() for p in document]

    def label(page):
        return page.inner_text("#pdfstampPhoto").strip()

    def pick(page, path):
        with page.expect_file_chooser() as chooser:
            page.click("#pdfstampPhoto")
        chooser.value.set_files(str(path))

    base = text_pdf("原文件.pdf", "BASE-1", "BASE-2")
    added = text_pdf("插入.pdf", "ADD-1", "ADD-2", "ADD-3")
    secret = text_pdf("加密.pdf", "S", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="open-1234", owner_pw="o-1234")
    owner = text_pdf("僅權限密碼.pdf", "O", encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o-1234")
    broken = folder / "壞檔.pdf"
    broken.write_bytes(b"%PDF-1.7\n" + b"x" * 300)
    originals = {p: p.read_bytes() for p in (added, secret, owner, broken)}

    page = blank_viewer(context)
    check("沒開文件：按鈕顯示「開啟」", label(page) == "開啟", label(page))
    pick(page, base)
    page.wait_for_function("() => document.querySelector('#pdfstampPhoto').innerText.trim() === '插入頁面'", timeout=LOAD_WAIT_MS)
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    check("沒開文件從按鈕選 PDF：開啟、按鈕變「插入頁面」",
          texts(document_bytes(page)) == ["BASE-1", "BASE-2"] and page.evaluate("PDFViewerApplication._docFilename") == base.name)
    page.screenshot(path=SHOTS / "toolbar-插入頁面.png")

    page.evaluate(FAKE_PICKER)
    for name, path, expected in (("加密", secret, "有加密"), ("僅權限密碼", owner, "有加密"), ("壞檔", broken, "無法開啟")):
        page.evaluate("window.__alerts = []")
        pick(page, path)
        page.wait_for_function("() => window.__alerts.length", timeout=60000)
        check(f"插入{name}的 PDF：提示、原文件不變", expected in page.evaluate("window.__alerts[0]")
              and texts(document_bytes(page)) == ["BASE-1", "BASE-2"] and not page.evaluate(HAS_PROMPT)
              and page.locator("dialog[open]").count() == 0, page.evaluate("window.__alerts[0]"))

    page.close()

    # 用 file: 開原文件：插入後按儲存寫回原檔。
    page = open_pdf(context, base)
    page.evaluate(FAKE_PICKER)
    check("已開 PDF（直接開檔）：按鈕顯示「插入頁面」", label(page) == "插入頁面", label(page))
    pick(page, added)
    page.wait_for_function("() => PDFViewerApplication.pdfDocument?.numPages === 5 && PDFViewerApplication.page === 2", timeout=60000)
    expected = ["BASE-1", "ADD-1", "ADD-2", "ADD-3", "BASE-2"]
    check("插入多頁 PDF：插在目前頁之後、跳到插入的第一頁", texts(document_bytes(page)) == expected, str(texts(document_bytes(page))))
    page.wait_for_selector("#viewer .page canvas", timeout=LOAD_WAIT_MS)
    save(page, lambda: page.click("#downloadButton"))
    check("插入後可存檔、內容都在", texts(base.read_bytes()) == expected, str(texts(base.read_bytes())))
    check("被插入與被擋的 PDF 原檔沒有改", all(p.read_bytes() == data for p, data in originals.items()))
    page.close()


def add_annot(document, page, body):
    """在頁面的 /Annots 加一個手寫的註記物件。"""
    xref = document.get_new_xref()
    document.update_object(xref, body)
    kind, value = document.xref_get_key(page.xref, "Annots")
    items = value[1:-1] if kind == "array" else ""
    document.xref_set_key(page.xref, "Annots", f"[{items} {xref} 0 R]")
    return xref


def make_hostile_pdf(path):
    """帶各種主動內容的 PDF；要拿掉的東西都含 EVIL，要保留的連結含 KEEP。"""
    with pymupdf.open() as document:
        for text in ("HOSTILE-1", "HOSTILE-2"):
            document.new_page().insert_text((72, 72), text, fontsize=24)
        first = document[0]
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name, widget.rect = "hostile", pymupdf.Rect(72, 300, 300, 320)
        field = first.add_widget(widget).xref
        js = lambda name: f"<</S/JavaScript/JS(app.alert\\('EVIL_{name}'\\))>>"
        document.xref_set_key(field, "A", "<</S/SubmitForm/F(http://EVIL_submit.example/)>>")
        document.xref_set_key(field, "AA", f"<</K {js('field_aa')}>>")
        kind, value = document.xref_get_key(document.pdf_catalog(), "AcroForm")
        if kind == "xref":
            document.xref_set_key(int(value.split()[0]), "CO", f"[{field} 0 R]")
        else:
            document.xref_set_key(document.pdf_catalog(), "AcroForm/CO", f"[{field} 0 R]")
        document.xref_set_key(document[0].xref, "AA", f"<</O {js('page_aa')}>>")
        second = document[1].xref
        link = lambda y, action: add_annot(
            document, document[0], f"<</Type/Annot/Subtype/Link/Rect[72 {y} 200 {y + 20}]/A {action}>>")
        link(100, js("link"))
        link(130, "<</S/Launch/F(EVIL_launch.exe)>>")
        link(160, f"<</S/GoTo/D[{second} 0 R/Fit]/Next {js('next')}>>")
        link(190, "<</S/URI/URI(https://KEEP.example/)>>")
        link(220, "<</S/GoToR/F(EVIL_remote.pdf)/D[0/Fit]>>")
        link(250, "<</S/URI/URI(javascript:EVIL_jsuri)>>")
        link(280, "<</S/URI/URI(file:///EVIL_fileuri)>>")
        link(310, f"<</Next {js('bare_next')}>>")

        def stream(body, content=b"x"):
            xref = document.get_new_xref()
            document.update_object(xref, body)
            document.update_stream(xref, content, new=True)
            return xref

        link(340, f"{stream('<</S/JavaScript/JS(EVIL_stream_action)>>')} 0 R")
        link(370, f"{stream('<</S/Launch/F(EVIL_stream_launch)>>')} 0 R")
        add_annot(document, document[0], "<</Type/Annot/Subtype/Link/Rect[72 400 200 420]/AA<</U "
                  f"{stream('<</S/JavaScript/JS(EVIL_stream_aa)>>')} 0 R>>>>")
        payload = stream("<</Type/EmbeddedFile>>", b"EVIL_stream_payload")
        files = stream(f"<</F {payload} 0 R>>")
        add_annot(document, document[0], "<</Type/Annot/Subtype/Square/Rect[72 430 200 450]"
                  f"/AF[<</Type/Filespec/F(a.bin)/EF {files} 0 R>>]>>")
        document[0].add_file_annot((300, 100), b"EVIL_attachment_annot", "EVIL_annot.txt")
        document.embfile_add("EVIL_embedded.txt", b"EVIL_embedded_data")
        document.set_toc([[1, "HOSTILE-OUTLINE", 1]])
        root = int(document.xref_get_key(document.pdf_catalog(), "Outlines")[1].split()[0])
        outline = int(document.xref_get_key(root, "First")[1].split()[0])
        document.xref_set_key(outline, "Dest", "null")
        document.xref_set_key(outline, "A", js("outline"))
        document.save(path)


def make_own_pdf(path):
    """使用者自己的文件：它本來就有的腳本與附檔要原樣保留。"""
    with pymupdf.open() as document:
        for text in ("MINE-1", "MINE-2"):
            document.new_page().insert_text((72, 72), text, fontsize=24)
        add_annot(document, document[0], "<</Type/Annot/Subtype/Link/Rect[72 100 200 120]"
                  "/A <</S/JavaScript/JS(MINE_js)>>>>")
        document[0].add_file_annot((300, 100), b"MINE_attachment_annot", "MINE_annot.txt")
        document.embfile_add("MINE_embedded.txt", b"MINE_embedded_data")
        document.save(path)


def pdf_text(data):
    """每個物件的內容與解開的串流接成一串。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        parts = []
        for xref in range(1, document.xref_length()):
            parts.append(document.xref_object(xref, compressed=True))
            if document.xref_is_stream(xref):
                parts.append(document.xref_stream(xref).decode("latin-1"))
        return "\n".join(parts)


def insert_hostile_tests(context, work, seal):
    """插入他人的 PDF：主動內容與附檔不併進來；自己文件的照舊。插入有簽章的 PDF 要先問。"""
    folder = work / "插入惡意 PDF"
    folder.mkdir()
    hostile = folder / "惡意.pdf"
    make_hostile_pdf(hostile)
    source = pdf_text(hostile.read_bytes())
    evil = sorted(set(re.findall(r"EVIL_\w+", source)))
    check("惡意樣本：各種主動內容都放進去了", {"EVIL_page_aa", "EVIL_field_aa", "EVIL_link", "EVIL_launch", "EVIL_submit",
          "EVIL_next", "EVIL_remote", "EVIL_outline", "EVIL_attachment_annot", "EVIL_embedded_data", "EVIL_jsuri",
          "EVIL_fileuri", "EVIL_bare_next", "EVIL_stream_action", "EVIL_stream_launch", "EVIL_stream_aa",
          "EVIL_stream_payload"} <= set(evil), str(evil))
    for edited in (False, True):
        label = "（原文件有未存的章）" if edited else ""
        own = folder / f"自己的{int(edited)}.pdf"
        make_own_pdf(own)
        page = open_pdf(context, own)
        if edited:
            add_signature(page, seal)
        with page.expect_file_chooser() as chooser:
            page.click("#pdfstampPhoto")
        chooser.value.set_files(str(hostile))
        page.wait_for_function("() => PDFViewerApplication.pdfDocument?.numPages === 4", timeout=60000)
        data = document_bytes(page)
        text = pdf_text(data)
        left = sorted(set(re.findall(r"EVIL_\w+", text)))
        check(f"插入他人 PDF：主動內容與附檔沒有併進來{label}", not left, str(left))
        with pymupdf.open(stream=data, filetype="pdf") as document:
            inserted = document[1]
            links = inserted.get_links()
            uris = [l["uri"] for l in links if l.get("uri")]
            gotos = [l["page"] for l in links if l["kind"] == pymupdf.LINK_GOTO]
            notes = [a.type[1] for a in inserted.annots()]
            aa = document.xref_get_key(inserted.xref, "AA")[0]
            form = document.xref_get_key(document.pdf_catalog(), "AcroForm")
            form = document.xref_object(int(form[1].split()[0])) if form[0] == "xref" else form[1]
            fields = [w.field_name for w in inserted.widgets()]
            names = document.embfile_names()
            own_notes = [a.type[1] for a in document[0].annots()]
        check(f"插入他人 PDF：GoTo、URI 連結與欄位還在{label}",
              uris == ["https://KEEP.example/"] and gotos == [2] and fields == ["hostile"], f"{uris} {gotos} {fields}")
        check(f"插入他人 PDF：沒有附檔註記、頁面 AA、計算順序{label}",
              "FileAttachment" not in notes and aa == "null" and "/CO" not in form, f"{notes} {aa} {form}")
        check(f"自己文件的腳本與附檔照舊{label}",
              all(mark in text for mark in ("MINE_js", "MINE_attachment_annot", "MINE_embedded_data"))
              and names == ["MINE_embedded.txt"] and "FileAttachment" in own_notes, f"{names} {own_notes}")
        page.close()

    signed = folder / "要插入的已簽章.pdf"
    make_signature_pdf(signed, True)
    plain = folder / "沒簽章.pdf"
    make_pdf(plain)
    page = open_pdf(context, plain)
    asked, answers = [], [False, True]
    page.on("dialog", lambda d: (asked.append(d.message), d.accept() if answers.pop(0) else d.dismiss()))

    def pick():
        with page.expect_file_chooser() as chooser:
            page.click("#pdfstampPhoto")
        chooser.value.set_files(str(signed))

    pick()
    page.wait_for_timeout(3000)
    check("插入已簽章的 PDF：先提醒是要插入的那份，按取消不合併", len(asked) == 1 and "要插入的 PDF 有數位簽章" in asked[0]
          and page.evaluate("PDFViewerApplication.pdfDocument.numPages") == 1, str(asked))
    if asked:
        pick()
        page.wait_for_function("() => PDFViewerApplication.pdfDocument?.numPages === 2", timeout=60000)
        check("插入已簽章的 PDF：按確定才合併", len(asked) == 2, str(asked))
    page.close()


def photo_limit_tests(context, work):
    """很大的照片縮到長邊 5000；畫布配置失敗要有訊息。"""
    folder = work / "大照片"
    folder.mkdir()
    huge = folder / "超寬.png"
    Image.new("RGB", (12000, 600), (240, 240, 240)).save(huge)
    plain = folder / "一般.pdf"
    make_pdf(plain)
    page = open_pdf(context, plain)
    choose_photo(page, huge)
    box = page.get_attribute("#pdfstampPhotoDialog svg", "viewBox")
    check("加照片：超大照片的原圖長邊縮到 5000", box == "0 0 5000 250", box)
    page.close()

    page = open_pdf(context, plain)
    page.evaluate(FAKE_PICKER)
    page.evaluate("HTMLCanvasElement.prototype.getContext = () => null")
    page.set_input_files("#pdfstampPhotoFile", str(huge))
    try:
        page.wait_for_function("() => window.__alerts.length", timeout=15000)
    except Exception:
        pass
    alerts = page.evaluate("window.__alerts")
    check("加照片：畫布配置失敗顯示白話錯誤", bool(alerts) and "無法開啟這張圖片" in alerts[0]
          and page.locator(PANEL_OPEN).count() == 0, str(alerts))
    page.close()


# ---- 整理頁面（pdf.js 內建的頁面管理） ----

def make_numbered_pdf(path, pages=5, signed=False, attach=False):
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            document.new_page().insert_text((72, 100), f"PAGE{number}", fontsize=30)
        if attach:
            document.embfile_add("secret.txt", b"ATTACH-SECRET")
        if signed:
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = "sig"
            widget.rect = pymupdf.Rect(72, 150, 300, 180)
            field = document[0].add_widget(widget).xref
            document.xref_set_key(field, "FT", "/Sig")
            value = document.get_new_xref()
            document.update_object(value, "<</Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached"
                                   " /ByteRange [0 10 20 10] /Contents <3000>>>")
            document.xref_set_key(field, "V", f"{value} 0 R")
            document.xref_set_key(document.pdf_catalog(), "AcroForm/SigFlags", "3")
        document.save(path)


def page_order(data):
    """[(頁面文字裡的編號, 章數)]；加密壓平後章變成圖片，一併算進章數。插入的照片頁沒有文字，記為 "圖"。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        return [(next((w for w in page.get_text().split() if w.startswith("PAGE")), "圖"),
                 sum(a.type[1] == "Stamp" for a in page.annots()) or (len(page.get_images()) if "PAGE" in page.get_text() else 0))
                for page in document]


def show_thumbnails(page):
    page.evaluate("PDFViewerApplication.viewsManager.switchView(1, true)")
    page.wait_for_selector("#thumbnailsView .thumbnail input", state="visible", timeout=LOAD_WAIT_MS)
    page.wait_for_timeout(500)


def select_pages(page, *numbers):
    show_thumbnails(page)
    for number in numbers:
        page.locator(f'#thumbnailsView .thumbnail[page-number="{number}"] input').check()


def manage_pages(page, action, count=None):
    page.click("#viewsManagerStatusActionButton")
    page.click(f"#viewsManagerStatusAction{action}")
    if count:
        wait_pages(page, count)


def wait_pages(page, count):
    page.wait_for_function("n => PDFViewerApplication.pdfDocument.pagesMapper.pagesNumber === n", arg=count, timeout=LOAD_WAIT_MS)
    page.wait_for_timeout(800)


def pages_tests(pw, work):
    SHOTS.mkdir(exist_ok=True)
    folder = work / "整理頁面"
    folder.mkdir()
    seal = folder / "假章.png"
    make_seal(seal)
    context = launch(pw, str(work / "profile-pages"))
    allow_file_access(context)

    def open_new(name, **options):
        (folder / name).mkdir()
        pdf = folder / name / "文件.pdf"
        make_numbered_pdf(pdf, **options)
        return pdf, open_pdf(context, pdf)

    def stamp(page, number):
        page.evaluate("n => PDFViewerApplication.page = n", number)
        page.wait_for_timeout(800)
        add_signature(page, seal)

    def store(pdf, page):
        save(page, lambda: page.keyboard.press(f"{MOD}+s"))
        return page_order(pdf.read_bytes())

    pdf, page = open_new("刪除")
    stamp(page, 3)
    select_pages(page, 1)
    manage_pages(page, "Delete", 4)
    check("整理頁面：刪頁後標題「*」與離開提示", page.title().startswith("*") and page.evaluate(HAS_PROMPT), page.title())
    count = downloads(page)
    order = store(pdf, page)
    check("整理頁面：刪頁後儲存寫回原檔（不是下載），章仍在原本那一頁",
          order == [("PAGE2", 0), ("PAGE3", 1), ("PAGE4", 0), ("PAGE5", 0)] and downloads(page) == count, str(order))
    page.wait_for_function("() => !document.title.startsWith('*')", timeout=15000)
    check("整理頁面：存回後不再算未存", not page.evaluate(HAS_PROMPT), page.title())
    check("整理頁面：再存一次內容相同", store(pdf, page) == order)
    page.screenshot(path=SHOTS / "pages-1-刪除.png")
    page.close()

    pdf, page = open_new("刪掉蓋章頁")
    stamp(page, 2)
    select_pages(page, 2)
    manage_pages(page, "Delete", 4)
    order = store(pdf, page)
    check("整理頁面：刪掉蓋章的頁，章跟著刪、不落到別頁",
          order == [("PAGE1", 0), ("PAGE3", 0), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    page.close()

    for mode, label in ((0, "直向捲動"), (3, "單頁捲動")):
        pdf, page = open_new(f"還原{mode}")
        page.evaluate("mode => PDFViewerApplication.pdfViewer.scrollMode = mode", mode)
        stamp(page, 2)
        select_pages(page, 2)
        manage_pages(page, "Delete", 4)
        page.click("#viewsManagerStatusUndoButton")
        wait_pages(page, 5)
        order = store(pdf, page)
        check(f"整理頁面：刪除後還原（{label}），章回到原頁",
              order == [("PAGE1", 0), ("PAGE2", 1), ("PAGE3", 0), ("PAGE4", 0), ("PAGE5", 0)], str(order))
        page.close()

    pdf, page = open_new("拖曳")
    stamp(page, 1)
    show_thumbnails(page)
    first, third = (page.locator(f'#thumbnailsView .thumbnail[page-number="{n}"] .thumbnailImageContainer').bounding_box()
                    for n in (1, 3))
    drag(page, (first["x"] + first["width"] / 2, first["y"] + first["height"] / 2), 0,
         third["y"] + third["height"] * 0.75 - first["y"] - first["height"] / 2)
    page.wait_for_timeout(800)
    order = store(pdf, page)
    check("整理頁面：拖曳重排後章跟著頁走",
          order == [("PAGE2", 0), ("PAGE3", 0), ("PAGE1", 1), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    expire_activation(page)
    page.evaluate("window.__pick = '重排-加密.pdf'")
    call, locked = encrypt_click(page)
    order = page_order(locked) if locked else None
    check("整理頁面：重排後加密另存，頁序與章正確",
          order == [("PAGE2", 0), ("PAGE3", 0), ("PAGE1", 1), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    page.close()

    pdf, page = open_new("刪頁後加密")
    select_pages(page, 1)
    manage_pages(page, "Delete", 4)
    stamp(page, 2)
    expire_activation(page)
    page.evaluate("window.__pick = '刪頁-加密.pdf'")
    call, locked = encrypt_click(page)
    order = page_order(locked) if locked else None
    check("整理頁面：刪頁後加密另存不含被刪的頁，章在對的頁",
          order == [("PAGE2", 0), ("PAGE3", 1), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    page.close()

    for action, expected in (("Copy", [("PAGE1", 0), ("PAGE2", 1), ("PAGE3", 0), ("PAGE4", 0), ("PAGE5", 0), ("PAGE2", 1)]),
                             ("Cut", [("PAGE1", 0), ("PAGE3", 0), ("PAGE4", 0), ("PAGE5", 0), ("PAGE2", 1)])):
        pdf, page = open_new(action)
        stamp(page, 2)
        select_pages(page, 2)
        manage_pages(page, action)
        page.wait_for_timeout(800)
        page.locator("#thumbnailsView .thumbnailPasteButton").last.click()
        wait_pages(page, len(expected))
        order = store(pdf, page)
        check(f"整理頁面：{'複製' if action == 'Copy' else '剪下'}貼上後章跟著頁走", order == expected, str(order))
        page.close()

    pdf, page = open_new("插入")
    select_pages(page, 1)
    manage_pages(page, "Delete", 4)
    stamp(page, 2)
    choose_photo(page, TEMPLATE_PHOTO)
    page.click("#scan-add")
    page.wait_for_function("() => PDFViewerApplication.pdfDocument?.numPages === 5", timeout=60000)
    page.wait_for_timeout(1500)
    order = store(pdf, page)
    check("整理頁面：改頁後插入頁面，被刪的頁不回來、章不跑位",
          order == [("PAGE2", 0), ("PAGE3", 1), ("圖", 0), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    page.close()

    pdf, page = open_new("匯出", attach=True)
    before = pdf.read_bytes()
    stamp(page, 2)
    select_pages(page, 2, 3)
    page.evaluate("""() => { PDFViewerApplication.downloadManager.download = (data, url, name) => {
        let text = ""; for (const byte of data) text += String.fromCharCode(byte); window.__out = btoa(text); }; }""")
    manage_pages(page, "Export")
    page.wait_for_function("() => window.__out", timeout=LOAD_WAIT_MS)
    out = base64.b64decode(page.evaluate("window.__out"))
    with pymupdf.open(stream=out, filetype="pdf") as document:
        attached = document.embfile_names()
    check("整理頁面：匯出選取頁只有那兩頁與章、不帶附件、原檔沒動",
          page_order(out) == [("PAGE2", 1), ("PAGE3", 0)] and not attached and b"ATTACH-SECRET" not in out
          and pdf.read_bytes() == before, f"{page_order(out)} {attached}")
    page.close()

    pdf, page = open_new("簽章", signed=True)
    before = pdf.read_bytes()
    select_pages(page, 5)
    manage_pages(page, "Delete", 4)
    page.evaluate("() => { window.__asked = []; window.confirm = text => { window.__asked.push(text); return false; }; }")
    page.evaluate("window.__calls = []")
    expire_activation(page)
    page.keyboard.press(f"{MOD}+s")
    page.wait_for_function("() => window.__asked.length", timeout=LOAD_WAIT_MS)
    page.wait_for_timeout(1000)
    asked = page.evaluate("window.__asked")
    check("整理頁面：簽章文件改頁後儲存先問，取消就不寫檔",
          "簽章" in asked[0] and page.evaluate("window.__calls.length") == 0 and pdf.read_bytes() == before, str(asked))
    page.evaluate("() => { window.confirm = () => true; }")
    order = store(pdf, page)
    check("整理頁面：確定後照常儲存", [name for name, _ in order] == ["PAGE1", "PAGE2", "PAGE3", "PAGE4"], str(order))
    page.close()

    # 已存的章重開後刪掉，再刪頁：章不回來。
    pdf, page = open_new("刪已存的章")
    stamp(page, 2)
    store(pdf, page)
    page.close()
    page = open_pdf(context, pdf)
    editor_mode(page, 13)
    page.evaluate("PDFViewerApplication.page = 2")
    page.wait_for_selector(".stampEditor")
    page.locator(".stampEditor").click()
    page.keyboard.press("Delete")
    page.wait_for_timeout(500)
    editor_mode(page, 0)
    select_pages(page, 1)
    manage_pages(page, "Delete", 4)
    order = store(pdf, page)
    check("整理頁面：刪掉已存的章再刪頁，章不回來",
          order == [("PAGE2", 0), ("PAGE3", 0), ("PAGE4", 0), ("PAGE5", 0)], str(order))
    page.close()

    # 有開啟密碼的文件改頁後存回：仍是加密的（同一組密碼）。
    (folder / "密碼").mkdir()
    pdf = folder / "密碼" / "文件.pdf"
    make_numbered_pdf(pdf)
    with pymupdf.open(pdf) as document:
        data = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="1234", owner_pw="owner")
    pdf.write_bytes(data)
    page = context.new_page()
    bind_disk(page, pdf.parent)
    page.goto(pdf.as_uri())
    page.fill("#passwordDialog[open] #password", "1234")
    page.click("#passwordSubmit")
    page.wait_for_selector(".textLayer span")
    page.evaluate(FAKE_PICKER)
    select_pages(page, 5)
    manage_pages(page, "Delete", 4)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    with pymupdf.open(pdf) as document:
        locked = bool(document.needs_pass) and bool(document.authenticate("1234"))
        order = [p.get_text().split()[0] for p in document]
    check("整理頁面：加密文件改頁後存回仍是加密、四頁",
          locked and order == ["PAGE1", "PAGE2", "PAGE3", "PAGE4"] and pdf.read_bytes() != data, f"{locked} {order}")
    page.close()

    # 表單值與中文註記：複製頁後另存，別的閱讀器仍看得到字。
    (folder / "中文").mkdir()
    pdf = folder / "中文" / "表單.pdf"
    make_cjk_pdf(pdf)
    page = open_pdf(context, pdf)
    page.evaluate("PDFViewerApplication.pdfViewer.currentScale = 1")
    page.wait_for_selector('#viewer .annotationLayer input[name="single"]')
    page.fill('#viewer .annotationLayer input[name="single"]', CJK_FIELDS["single"][2])
    editor_mode(page, 3)
    cjk_note(page, 0, CJK_NOTES[0], 480, 300, 16)
    editor_mode(page, 0)
    select_pages(page, 1)
    manage_pages(page, "Copy")
    page.wait_for_timeout(800)
    page.locator("#thumbnailsView .thumbnailPasteButton").last.click()
    wait_pages(page, 3)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    data = pdf.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        pages = len(document)
        first = document[0]  # 頁物件要留著，否則取到的註記會失效
        values = {w.field_name: w.field_value for w in first.widgets()}
        notes = [(a.info["content"], a.rect) for a in first.annots() if a.type[1] == "FreeText"]
        field = next(w.rect for w in first.widgets() if w.field_name == "single")
    texts, note_rects = [text for text, _ in notes], [rect for _, rect in notes]
    image = cjk_render(data)[0]
    inks = [cjk_ink(image, rect)[0] for rect in [field, *note_rects]]
    check("整理頁面：改頁後存檔，中文表單值與註記仍在且看得到字",
          pages == 3 and values["single"] == CJK_FIELDS["single"][2] and texts == [CJK_NOTES[0]] and min(inks) > 60,
          f"{pages} {values.get('single')} {texts} {inks}")
    page.close()

    # 外觀：淺色與深色各留一張縮圖窗格與管理選單的截圖。
    for theme, name in ((1, "淺色"), (2, "深色")):
        with viewer_theme(context, theme):
            pdf, page = open_new(f"外觀{theme}")
            select_pages(page, 1, 2)
            page.click("#viewsManagerStatusActionButton")
            page.wait_for_timeout(500)
            page.screenshot(path=SHOTS / f"pages-2-{name}-選單.png")
            page.keyboard.press("Escape")
            manage_pages(page, "Delete", 3)
            page.screenshot(path=SHOTS / f"pages-3-{name}-已刪除.png")
            select_pages(page, 1)
            manage_pages(page, "Copy")
            page.wait_for_timeout(800)
            page.screenshot(path=SHOTS / f"pages-4-{name}-貼上.png")
            page.close()
    context.close()


def run_groups(pw, work, names):
    for name in names:
        if name == "cold_starts":
            timed(name, cold_starts, pw, work, COLD_STARTS)
        elif name.startswith("signature-persist:"):
            timed(name, persist_tests, pw, work, int(name.split(":")[1]))
        elif name == "language-mixed":
            timed(name, language_mixed_tests, pw, work)
        elif name.startswith("language-"):
            ui = next(ui for ui in UI_LANGUAGES if ui["code"] == name.split("-")[1])
            timed(name, language_tests, pw, work, ui)
        else:
            timed(name, GROUP_FUNCTIONS[name], pw, work)


# ---- 遮蔽、圖層 ----

SECRET = "王小明 A123456789"
NOTE_SECRET = "NOTE-SECRET-5566"
FIELD_SECRET = "FIELD-SECRET-7788"
SECRETS = [SECRET, "A123456789", "王小明", NOTE_SECRET, FIELD_SECRET]
HIDDEN_KEEP = "HIDDEN-LAYER-P3"


# ---- 改頁後寫出不帶被刪頁的內容 ----

PRUNE_ALT = "刪除頁替代文字"
PRUNE_LAYER = "刪除頁圖層"


def make_prune_pdf(path, form_defaults=False):
    """第 2 頁（要刪的）與留下的 1、3 頁共用頁面樹上同一張資源表；字型是自訂編碼的子集名稱（內容串流裡只有代碼，沒有明文）。
    回傳只屬於第 2 頁的字串與串流內容，任何一個出現在寫出檔就是外洩。
    form_defaults：表單預設資源（DR）就是頁面共用的那張資源表；DR 的字型照常保留，所以不比字型的標記。"""
    def text(value):
        return b"<" + ("\ufeff" + value).encode("utf-16-be").hex().upper().encode() + b">"

    def obj(body, data=None):
        if data is None:
            return body
        return body[:-2] + b" /Length %d>>\nstream\n" % len(data) + data + b"\nendstream"

    def form(data, extra=b""):
        return obj(b"<</Type /XObject /Subtype /Form /BBox [0 0 400 400]" + extra + b">>", data)

    def tiling(data, resources):
        return obj(b"<</Type /Pattern /PatternType 1 /PaintType 1 /TilingType 1 /BBox [0 0 10 10] /XStep 10 /YStep 10"
                   b" /Resources " + resources + b">>", data)

    def image(data):
        return obj(b"<</Type /XObject /Subtype /Image /Width 4 /Height 4 /ColorSpace /DeviceGray /BitsPerComponent 8>>", data)

    def group(data):
        return form(data, b" /Group <</S /Transparency /CS /DeviceGray>> /Resources <<>>")

    cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
            b"6 beginbfchar <01> <0053> <02> <0045> <03> <0043> <04> <0052> <05> <0045> <06> <0054> endbfchar endcmap end end")
    shared = b"10 0 R"
    objects = {
        1: b"<</Type /Catalog /Pages 2 0 R /StructTreeRoot 70 0 R /Threads [80 0 R] /OCProperties <</OCGs [60 0 R 61 0 R 62 0 R]"
           b" /D <</OFF [60 0 R 62 0 R] /Order [61 0 R [" + text("保留群組") + b" 60 0 R] [" + text("刪除頁群組") + b" 62 0 R]]"
           b" /AS [<</Event /View /Category [/View] /OCGs [60 0 R 62 0 R]>>] /RBGroups [[62 0 R]] /Locked [62 0 R]>>>>>>",
        2: b"<</Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 /MediaBox [0 0 400 400] /Resources 10 0 R>>",
        3: b"<</Type /Page /Parent 2 0 R /Contents 20 0 R /B [81 0 R] /PieceInfo 90 0 R /StructParents 0"
           b" /Annots [23 0 R 25 0 R] /YjCustom 21 0 R /YjForm 33 0 R /Tabs /S /AF [93 0 R] /VP [<</Type /Viewport /BBox [0 0 1 1] /Measure 21 0 R>>]"
           b" /AA <</O <</S /GoTo /D [21 0 R /Fit]>>>>>>",
        4: b"<</Type /Page /Parent 2 0 R /Contents 21 0 R /B [82 0 R] /Annots [24 0 R] /StructParents 1>>",
        5: b"<</Type /Page /Parent 2 0 R /Contents 22 0 R>>",
        10: b"<</ProcSet [/PDF /Text] /Font <</F1 11 0 R /F2 12 0 R /T3 15 0 R>>"
            b" /XObject <</FmA 30 0 R /FmN 31 0 R /FmI 32 0 R /FmS 33 0 R /ImK 34 0 R /ImS 35 0 R /FmM 57 0 R>>"
            b" /Pattern <</PK 40 0 R /PS 41 0 R>> /ExtGState <</GK 50 0 R /GS 52 0 R /GA 54 0 R /GD <</SMask <</S /Alpha /G 56 0 R>>>>>>"
            b" /Properties <</ocK 60 0 R /ocV 61 0 R /ocS 62 0 R>>>>",
        11: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
        12: b"<</Type /Font /Subtype /Type1 /BaseFont /QZXJKV+Helvetica /FirstChar 1 /LastChar 6"
            b" /Widths [600 600 600 600 600 600] /Encoding <</Type /Encoding /Differences [1 /S /E /C /R /E /T]>> /ToUnicode 13 0 R>>",
        13: obj(b"<<>>", cmap),
        15: b"<</Type /Font /Subtype /Type3 /FontBBox [0 0 10 10] /FontMatrix [0.1 0 0 0.1 0 0] /CharProcs <</a 16 0 R>>"
            b" /Encoding <</Differences [97 /a]>> /FirstChar 97 /LastChar 97 /Widths [10] /Resources 10 0 R>>",
        16: obj(b"<<>>", b"10 0 d0 0 0 8 8 re f"),
        20: obj(b"<<>>", b"BT /F1 24 Tf 20 360 Td (PAGE1) Tj /T3 30 Tf 100 0 Td (aaa) Tj ET /FmA Do q 40 0 0 40 20 200 cm /ImK Do Q"
                        b" /Pattern cs /PK scn 20 100 80 60 re f q /GK gs 0 g 120 100 60 60 re f Q"
                        b" /OC /ocK BDC 0 g 200 100 40 40 re f EMC /OC /ocV BDC 0 g 260 100 40 40 re f EMC"
                        # 軟遮罩：自帶資源表（裡面是影像）、直接寫在資源表裡且沿用外層資源。
                        b" q /GA gs 0 g 40 20 60 60 re f Q q /GD gs 0 g 140 20 60 60 re f Q"),
        21: obj(b"<<>>", b"BT /F2 24 Tf 20 360 Td <010203040506> Tj ET /FmS Do q 40 0 0 40 20 200 cm /ImS Do Q"
                        b" /Pattern cs /PS scn 20 100 80 60 re f q /GS gs 0 g 120 100 60 60 re f Q /OC /ocS BDC 5 5 m 9 9 l S EMC"),
        22: obj(b"<<>>", b"BT /F1 24 Tf 20 360 Td (PAGE3) Tj ET /FmA Do"),
        # 第 1 頁上回覆第 2 頁註記的註記、跳到第 2 頁的欄位動作
        23: b"<</Type /Annot /Subtype /Text /Rect [300 300 320 320] /Contents (reply) /IRT 24 0 R /P 3 0 R>>",
        24: b"<</Type /Annot /Subtype /FreeText /Rect [20 20 200 60] /DA (/Helv 12 Tf) /Contents " + text("刪除頁註記內容")
            + b" /P 4 0 R /AP <</N 26 0 R>>>>",
        25: b"<</Type /Annot /Subtype /Square /Rect [300 200 340 240] /AA <</U <</S /GoTo /D [4 0 R /Fit]>>>>"
            b" /AP <</N 27 0 R>> /F 4>>",
        26: form(b"0.9 g 20 20 180 40 re f %deleted-appearance", b" /Resources <<>>"),
        27: form(b"0 g 300 200 40 40 re f q /FmA Do Q", b" /Resources 10 0 R"),
        30: form(b"0.5 g 300 40 50 50 re f /FmN Do", b" /Resources 10 0 R"),
        31: form(b"q 30 0 0 30 250 40 cm /FmI Do Q"),
        32: form(b"0 g 0 0 1 1 re f %kept-inner", b" /Resources <<>>"),
        33: form(b"BT /F2 10 Tf 10 10 Td <060504030201> Tj ET"),
        34: image(bytes(range(0, 160, 10))),
        35: image(bytes(range(250, 90, -10))),
        40: tiling(b"0 0 5 5 re f %kept-pattern", shared),
        41: tiling(b"0 0 7 3 re f %deleted-pattern", b"<<>>"),
        50: b"<</Type /ExtGState /SMask <</S /Luminosity /G 51 0 R>>>>",
        51: group(b"0.7 g 0 0 400 400 re f %kept-mask"),
        52: b"<</Type /ExtGState /SMask <</S /Luminosity /G 53 0 R>>>>",
        53: group(b"0.3 g 0 0 400 400 re f %deleted-mask"),
        54: b"<</Type /ExtGState /SMask <</S /Luminosity /G 55 0 R>>>>",
        55: form(b"q 60 0 0 60 40 20 cm /ImM Do Q", b" /Group <</S /Transparency /CS /DeviceGray>>"
                 b" /Resources <</XObject <</ImM 58 0 R>>>>"),
        56: form(b"/FmM Do", b" /Group <</S /Transparency>>"),
        57: form(b"0 g 140 20 30 60 re f", b" /Resources <<>>"),
        58: image(bytes(range(40, 200, 10))),
        60: b"<</Type /OCG /Name " + text("保留隱藏層") + b">>",
        61: b"<</Type /OCG /Name " + text("保留顯示層") + b">>",
        62: b"<</Type /OCG /Name " + text(PRUNE_LAYER) + b">>",
        70: b"<</Type /StructTreeRoot /K 71 0 R /ParentTree <</Nums [0 [72 0 R] 1 [73 0 R]]>>>>",
        71: b"<</Type /StructElem /S /Sect /P 70 0 R /K [72 0 R 73 0 R]>>",
        72: b"<</Type /StructElem /S /P /P 71 0 R /Pg 3 0 R /K 0 /Ref [73 0 R]>>",
        73: b"<</Type /StructElem /S /P /P 71 0 R /Pg 4 0 R /K 0 /ActualText " + text(PRUNE_ALT) + b">>",
        80: b"<</Type /Thread /F 81 0 R>>",
        81: b"<</Type /Bead /T 80 0 R /N 82 0 R /V 82 0 R /P 3 0 R /R [0 0 10 10]>>",
        82: b"<</Type /Bead /T 80 0 R /N 81 0 R /V 81 0 R /P 4 0 R /R [0 0 10 10]>>",
        90: b"<</Illustrator <</Private 91 0 R>>>>",
        91: obj(b"<<>>", b"whole-document-private-copy"),
        93: b"<</Type /Filespec /F (a.txt) /EF <</F 21 0 R>>>>",
    }
    if form_defaults:
        objects[1] = objects[1][:-2] + b" /AcroForm <</Fields [92 0 R] /DR 10 0 R /DA (/F1 12 Tf 0 g)>>>>"
        objects[3] = objects[3].replace(b"[23 0 R 25 0 R]", b"[23 0 R 25 0 R 92 0 R]")
        objects[92] = (b"<</Type /Annot /Subtype /Widget /FT /Tx /T (kept) /V (x) /P 3 0 R /F 4 /Rect [20 130 100 150]"
                       b" /DA (/F1 12 Tf 0 g)>>")
    write_pdf(path, objects)

    with pymupdf.open(path) as document:
        streams = {name: document.xref_stream(number) for number, name in (
            (13, "子集字型對照表"), (21, "頁面內容"), (26, "註記外觀"), (33, "表單"), (35, "圖片"), (41, "圖樣"),
            (53, "軟遮罩"), (91, "PieceInfo"))}
    strings = {"子集字型名稱": "QZXJKV", "圖層名稱": PRUNE_LAYER, "圖層群組名稱": "刪除頁群組",
               "結構樹實際文字": PRUNE_ALT, "註記內容": "刪除頁註記內容"}
    if form_defaults:
        del streams["子集字型對照表"], strings["子集字型名稱"]
    return streams, strings


def prune_leftovers(data, streams, strings):
    """逐一解開輸出檔的每個物件找只屬於被刪頁的串流內容與字串（UTF-16BE 十六進位或原樣）。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        blobs, objects = [], []
        for number in range(1, document.xref_length()):
            source = document.xref_object(number, compressed=True)
            objects.append(source)
            blobs.append(source.encode())
            if document.xref_is_stream(number):
                blobs.append(document.xref_stream(number) or b"")
    found = [name for name, value in streams.items() if any(value in blob for blob in blobs)]
    for name, value in strings.items():
        forms = [value.encode(), value.encode("utf-16-be"), value.encode("utf-16-be").hex().encode(),
                 value.encode("utf-16-be").hex().upper().encode()]
        if any(form in blob for blob in blobs for form in forms) or any(value in source for source in objects):
            found.append(name)
    pages = sum("/Type/Page/" in o or "/Type/Page>>" in o for o in objects)
    return found, pages


def prune_pictures(data, indexes):
    with pymupdf.open(stream=data, filetype="pdf") as document:
        # 註記另外檢查；只比頁面內容（含表單、圖樣、軟遮罩、圖層）。
        return [document[i].get_pixmap(annots=False).samples for i in indexes]


def prune_tests(pw, work):
    SHOTS.mkdir(exist_ok=True)
    folder = work / "刪頁清除"
    folder.mkdir()
    context = launch(pw, str(work / "profile-prune"))
    allow_file_access(context)

    def open_new(name, **options):
        (folder / name).mkdir()
        pdf = folder / name / "文件.pdf"
        marks = make_prune_pdf(pdf, **options)
        page = open_pdf(context, pdf)
        page.wait_for_timeout(800)
        return pdf, page, marks

    def verify(label, data, source, marks, kept):
        if not data:
            check(f"刪頁清除：{label}有寫出", False)
            return
        found, pages = prune_leftovers(data, *marks)
        check(f"刪頁清除：{label}不含被刪頁的內容、資源、圖層名稱", not found and pages == len(kept), f"{found} 頁物件 {pages}")
        same = [a == b for a, b in zip(prune_pictures(data, range(len(kept))), prune_pictures(source, kept))]
        check(f"刪頁清除：{label}留下的頁畫面不變", all(same), str(same))
        # get_ocgs 的 on 受 /AS 影響，隱藏狀態直接讀預設設定的 OFF。
        with pymupdf.open(stream=data, filetype="pdf") as document:
            groups = document.get_ocgs()
            off = document.get_layer().get("off") or []
        layers = sorted((group["name"], number in off) for number, group in groups.items())
        check(f"刪頁清除：{label}留下的圖層與隱藏狀態保住",
              layers == [("保留隱藏層", True), ("保留顯示層", False)], str(layers))

    pdf, page, marks = open_new("儲存")
    source = pdf.read_bytes()
    found, pages = prune_leftovers(source, *marks)
    check("刪頁清除：對照組，原檔驗得出全部標記", len(found) == len(marks[0]) + len(marks[1]) and pages == 3, f"{found} {pages}")
    select_pages(page, 2)
    manage_pages(page, "Delete", 2)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    verify("儲存", pdf.read_bytes(), source, marks, [0, 2])
    page.close()

    # 表單的預設資源和頁面共用同一張資源表。
    pdf, page, marks = open_new("表單資源", form_defaults=True)
    source = pdf.read_bytes()
    select_pages(page, 2)
    manage_pages(page, "Delete", 2)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    data = pdf.read_bytes()
    verify("儲存（表單資源和頁面共用）", data, source, marks, [0, 2])
    with pymupdf.open(stream=data, filetype="pdf") as document:
        keys = document.xref_get_keys(document[0].xref)
    check("刪頁清除：留下的頁保住標準鍵、不帶自訂鍵", "Tabs" in keys and not [k for k in keys if k.startswith("Yj")], str(keys))
    page.close()

    pdf, page, marks = open_new("匯出")
    select_pages(page, 1, 3)
    page.evaluate("""() => { PDFViewerApplication.downloadManager.download = (data, url, name) => {
        let text = ""; for (const byte of data) text += String.fromCharCode(byte); window.__out = btoa(text); }; }""")
    manage_pages(page, "Export")
    page.wait_for_function("() => window.__out", timeout=LOAD_WAIT_MS)
    verify("匯出選取頁", base64.b64decode(page.evaluate("window.__out")), source, marks, [0, 2])
    page.close()

    pdf, page, marks = open_new("加密")
    select_pages(page, 2)
    manage_pages(page, "Delete", 2)
    expire_activation(page)
    page.evaluate("window.__pick = '清除-加密.pdf'")
    call, locked = encrypt_click(page)
    if locked:
        with pymupdf.open(stream=locked, filetype="pdf") as document:
            document.authenticate("")
            locked = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE)
        found, pages = prune_leftovers(locked, *marks)
    check("刪頁清除：加密另存不含被刪頁的內容、資源、圖層名稱", bool(locked) and not found and pages == 2,
          f"{found} {pages}" if locked else "沒寫出")
    page.close()

    # 被刪頁的內容串流同時是留下頁面用 Do 畫的 Form XObject：不能跟著刪掉。
    (folder / "共用").mkdir()
    pdf = folder / "共用" / "文件.pdf"
    write_pdf(pdf, {
        1: b"<</Type /Catalog /Pages 2 0 R>>",
        2: b"<</Type /Pages /Kids [3 0 R 4 0 R] /Count 2 /MediaBox [0 0 400 400]>>",
        3: b"<</Type /Page /Parent 2 0 R /Contents 5 0 R /Resources <<>>>>",
        4: b"<</Type /Page /Parent 2 0 R /Contents 6 0 R /Resources <</XObject <</Fx 5 0 R>> /Font <</F1 7 0 R>>>>>>",
        5: stream(b"0.2 g 50 50 150 100 re f", b"/Type /XObject /Subtype /Form /BBox [0 0 400 400]"),
        6: stream(b"/Fx Do BT /F1 24 Tf 20 360 Td (PAGE2) Tj ET"),
        7: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
    })
    source = pdf.read_bytes()
    page = open_pdf(context, pdf)
    page.wait_for_timeout(800)
    select_pages(page, 1)
    manage_pages(page, "Delete", 1)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    data = pdf.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        pages, dark = len(document), min(document[0].get_pixmap(clip=pymupdf.Rect(60, 260, 190, 340)).samples)
    check("刪頁清除：被刪頁的內容串流仍被留下的頁當表單畫時，畫面不變",
          data != source and pages == 1 and dark < 100 and prune_pictures(data, [0]) == prune_pictures(source, [1]),
          f"{pages} {dark}")
    page.close()
    context.close()


def make_redact_pdf(path, rotate=0, crop=False, elsewhere=False):
    """第 2 頁放假個資；同一字串刻意再放進附件、書籤、屬性、XMP、結構樹、文章串。第 2、3 頁各有一個隱藏圖層。"""
    with pymupdf.open() as document:
        for number in range(1, 4):
            document.new_page().insert_text((72, 100), f"PAGE{number}", fontsize=30)
        hidden = document.add_ocg("隱藏", on=False)
        page = document[1]
        page.insert_text((100, 300), SECRET, fontname="china-t", fontsize=24)
        page.insert_text((72, 700), "PUBLIC-P2", fontsize=20)
        page.insert_text((72, 500), "HIDDEN-LAYER-P2", fontsize=30, oc=hidden)
        page.add_freetext_annot(pymupdf.Rect(100, 330, 330, 360), NOTE_SECRET, fontsize=14)
        for number, rect, value in ((1, (100, 380, 330, 400), FIELD_SECRET), (2, (72, 380, 300, 400), "KEEP-VALUE")):
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = f"field{number}"
            widget.field_value = value
            widget.rect = pymupdf.Rect(*rect)
            document[number].add_widget(widget)
        document[2].insert_text((72, 500), HIDDEN_KEEP, fontsize=30, oc=hidden)
        if elsewhere:
            document[2].insert_text((72, 650), SECRET, fontname="china-t", fontsize=14)
        document.set_toc([[1, SECRET, 2]])
        document.set_metadata({"title": SECRET, "subject": NOTE_SECRET, "keywords": FIELD_SECRET})
        document.set_xml_metadata(f'<x:xmpmeta xmlns:x="adobe:ns:meta/">{SECRET} {NOTE_SECRET}</x:xmpmeta>')
        document.embfile_add("個資.txt", SECRET.encode())
        text = "<" + ("\ufeff" + SECRET).encode("utf-16-be").hex() + ">"
        catalog = document.pdf_catalog()
        tree, element, thread, bead = (document.get_new_xref() for _ in range(4))
        page_ref = f"{document[1].xref} 0 R"
        document.update_object(element, f"<</Type /StructElem /S /P /P {tree} 0 R /Alt {text} /ActualText {text} /Pg {page_ref}>>")
        document.update_object(tree, f"<</Type /StructTreeRoot /K {element} 0 R>>")
        document.update_object(thread, f"<</Type /Thread /F {bead} 0 R /I <</Title {text}>>>>")
        document.update_object(bead, f"<</Type /Bead /T {thread} 0 R /N {bead} 0 R /V {bead} 0 R /P {page_ref} /R [0 0 10 10]>>")
        document.xref_set_key(catalog, "StructTreeRoot", f"{tree} 0 R")
        document.xref_set_key(catalog, "Threads", f"[{thread} 0 R]")
        document.xref_set_key(document[1].xref, "B", f"[{bead} 0 R]")
        if crop:
            page.set_cropbox(pymupdf.Rect(40, 60, 560, 780))
        page.set_rotation(rotate)
        document.save(path)


def leftovers(data, secrets=SECRETS):
    """逐一解壓每個物件（含影像串流）找被遮字串的位元組寫法，再加上抽文字、註記、欄位、書籤、附件、屬性、XMP。"""
    found = []
    with pymupdf.open(stream=data, filetype="pdf") as document:
        blobs = [data]
        for xref in range(1, document.xref_length()):
            blobs.append(document.xref_object(xref).encode())
            if document.xref_is_stream(xref):
                blobs.append(document.xref_stream(xref) or b"")
        texts = [str(document.metadata), document.get_xml_metadata(), str(document.get_toc()), str(document.embfile_names())]
        for page in document:
            texts.append(page.get_text())
            texts += [a.info["content"] for a in page.annots()]
            texts += [str(w.field_value) for w in page.widgets()]
    for secret in secrets:
        forms = [secret.encode(), secret.encode("utf-16-be"), secret.encode("utf-16-be").hex().encode(),
                 secret.encode("utf-16-be").hex().upper().encode()]
        if any(form in blob for blob in blobs for form in forms) or any(secret in text for text in texts):
            found.append(secret)
    return found


def layer_state(data):
    with pymupdf.open(stream=data, filetype="pdf") as document:
        return [(g["name"], g["on"]) for g in document.get_ocgs().values()]


def page_box(page, number, selector):
    page.evaluate("n => PDFViewerApplication.page = n", number)
    target = page.locator(f'#viewer .page[data-page-number="{number}"] {selector}').first
    target.wait_for(state="attached", timeout=LOAD_WAIT_MS)
    target.evaluate("e => e.scrollIntoView({ block: 'center' })")
    page.wait_for_timeout(500)
    return target.bounding_box()


def draw_over(page, area, pad=4):
    # 從左下往右上拖：已拉好的框右上角有刪除鈕，從左上起拖可能正好按在鄰框的鈕上。
    drag(page, (area["x"] - pad, area["y"] + area["height"] + pad), area["width"] + 2 * pad, -(area["height"] + 2 * pad))


def box_secrets(page, number=2):
    """遮蔽模式下框住第 number 頁的個資、文字註記與欄位。"""
    page_box(page, number, '.textLayer span:has-text("A123456789")')
    name, code = (page.locator(f'#viewer .page[data-page-number="{number}"] .textLayer span:has-text("{text}")').first.bounding_box()
                  for text in ("王小明", "A123456789"))
    draw_over(page, {"x": min(name["x"], code["x"]), "y": min(name["y"], code["y"]),
                     "width": max(name["x"] + name["width"], code["x"] + code["width"]) - min(name["x"], code["x"]),
                     "height": max(name["y"] + name["height"], code["y"] + code["height"]) - min(name["y"], code["y"])})
    for selector in (".freeTextAnnotation", ".textWidgetAnnotation"):
        draw_over(page, page_box(page, number, selector))
    count = page.locator(".yj-redactBox").count()
    if count != 3:
        print("（框數不對）", count, name, code, page.viewport_size)


def redact_asked(page):
    """等確認框出現並回傳內容；沒出現確認框就失敗時回傳空字串。"""
    page.wait_for_function("() => document.querySelector('#pdfstampConfirmDialog') || window.__alerts?.length", timeout=90000)
    return page.evaluate("document.querySelector('#pdfstampConfirmDialog p')?.textContent || ''")


def redact_save(page):
    """按「另存遮蔽檔」並確定；回傳寫出的內容，沒寫出為 None。"""
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; window.__removed = false; }")
    page.click("#pdfstampRedactSave")
    asked = redact_asked(page)
    page.evaluate("text => window.__asked = text", asked)
    if asked:
        expire_activation(page)
        page.click("#pdfstampConfirmOk")
        page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=90000)
    page.wait_for_timeout(500)
    saved = page.evaluate("window.__saved")
    if not saved:
        print("（遮蔽未寫出）alerts=", page.evaluate("window.__alerts"))
    return base64.b64decode(saved) if saved else None


def image_only(data, sizes):
    """輸出只能是圖片頁：回傳不符合的項目。sizes：各頁應有的 (寬, 高)。"""
    problems = []
    with pymupdf.open(stream=data, filetype="pdf") as document:
        if [(round(p.rect.width), round(p.rect.height)) for p in document] != sizes:
            problems.append(f"尺寸 {[(round(p.rect.width), round(p.rect.height)) for p in document]}/{sizes}")
        for number, page in enumerate(document, 1):
            info = page.get_image_info()
            dpi = info[0]["width"] / page.rect.width * 72 if info else 0
            if len(page.get_images()) != 1 or abs(dpi - 200) > 2 or page.get_text().strip() or page.get_fonts() \
                    or list(page.annots()) or list(page.widgets()) or page.get_drawings():
                problems.append(f"第 {number} 頁 {len(page.get_images())} 圖 {dpi:.0f}dpi")
        catalog = document.pdf_catalog()
        keys = set(document.xref_get_keys(catalog))
        if keys != {"Type", "Pages"}:
            problems.append(f"目錄 {sorted(keys)}")
        if document.xref_length() != 3 + 3 * len(document) or document.embfile_count() or document.get_toc() \
                or document.get_xml_metadata() or any(document.metadata.get(k) for k in ("title", "subject", "keywords")):
            problems.append(f"物件 {document.xref_length()} 或附屬資料")
    return problems


def write_pdf(path, objects, extra=b"", wrong=()):
    """objects：{編號: 本體}；extra：附在物件之後、xref 不指到的內容；wrong：xref 位移故意寫錯的編號。"""
    out = bytearray(b"%PDF-1.7\n")
    offsets = {}
    for number, body in objects.items():
        offsets[number] = len(out)
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    out += extra
    for number in wrong:
        offsets[number] += 7
    start, size = len(out), max(objects) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    out += b"".join(b"%010d 00000 n \n" % offsets[i] if i in offsets else b"0000000000 65535 f \n" for i in range(1, size))
    out += b"trailer\n<</Size %d /Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (size, start)
    path.write_bytes(bytes(out))


def stream(data, body=b""):
    return b"<<" + body + b" /Length %d>>\nstream\n" % len(data) + data + b"\nendstream"


def mosaic_tone(column, row):
    """馬賽克圖案（照 ext/yinji_redact.js 的 tone 獨立重寫）。"""
    value = (column * 374761393 + row * 668265263) & 0xFFFFFFFF
    value = ((value ^ (value >> 13)) * 1274126177) & 0xFFFFFFFF
    return (96, 128, 160, 192)[(value >> 16) & 3]


def image_region(data, index, rect):
    """輸出第 index 頁那張圖在 rect（顯示座標，pt）內的像素：[(x, y, (r, g, b))]。向外取整。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        page = document[index]
        pix = pymupdf.Pixmap(document, page.get_images()[0][0])
        scale = pix.width / page.rect.width
    x1, y1, x2, y2 = rect
    return [(x, y, pix.pixel(x, y)) for y in range(int(y1 * scale), math.ceil(y2 * scale))
            for x in range(int(x1 * scale), math.ceil(x2 * scale))]


def mosaic_diff(data, index, rect):
    """rect 內和馬賽克圖案的最大差距（200 dpi 下 24 像素一格）。"""
    return max(abs(v - mosaic_tone(x // 24, y // 24)) for x, y, rgb in image_region(data, index, rect) for v in rgb)


def ink_diff(original, data, index, rect):
    """原檔 rect 內的字跡像素（深色點）：回傳（點數, 輸出同位置和馬賽克圖案的最大差距）。"""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        page = document[index]
        image = pymupdf.Pixmap(document, page.get_images()[0][0])
        k = image.width / page.rect.width
    with pymupdf.open(stream=original, filetype="pdf") as document:
        was = document[index].get_pixmap(matrix=pymupdf.Matrix(k, k), clip=pymupdf.Rect(*rect), colorspace=pymupdf.csGRAY)
    ink = [(was.x + i % was.width, was.y + i // was.width) for i, v in enumerate(was.samples) if v < 128]
    return len(ink), max((abs(v - mosaic_tone(x // 24, y // 24)) for x, y in ink for v in image.pixel(x, y)), default=0)


def redact_mosaic_tests(context, folder):
    """同一個框、底下內容不同的兩份檔，框區像素相同；拉框中的預覽；小框與大框。"""
    outputs = []
    for name, content in (("甲", b"0 g BT /F1 24 Tf 40 300 Td (MMMM 1234567) Tj ET 60 120 200 80 re f"),
                          ("乙", b"1 0 0 rg 20 40 360 340 re f 0 0 1 rg BT /F1 40 Tf 60 300 Td (XyZ) Tj ET")):
        (folder / f"圖案{name}").mkdir()
        pdf = folder / f"圖案{name}" / "文件.pdf"
        write_pdf(pdf, {
            1: b"<</Type /Catalog /Pages 2 0 R>>",
            2: b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
            3: b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] /Resources <</Font <</F1 5 0 R>>>> /Contents 4 0 R>>",
            4: stream(content),
            5: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
        })
        page = open_pdf(context, pdf)
        page.evaluate("PDFViewerApplication.pdfViewer.currentScaleValue = '1'")
        page.wait_for_timeout(800)
        page.click("#pdfstampRedact")
        sheet = page.locator('#viewer .page[data-page-number="1"] .canvasWrapper').bounding_box()  # 不含頁框
        k = sheet["width"] / 400
        # 小框（約一個字）與大框（拉框中先截圖再放開）。
        drag(page, (sheet["x"] + 320 * k, sheet["y"] + 30 * k), 14 * k, 12 * k)
        page.mouse.move(sheet["x"] + 30 * k, sheet["y"] + 70 * k)
        page.mouse.down()
        page.mouse.move(sheet["x"] + 280 * k, sheet["y"] + 300 * k, steps=5)
        page.screenshot(path=SHOTS / f"redact-拉框中-{name}.png")
        page.mouse.up()
        data = redact_save(page)
        if data:
            with pymupdf.open(stream=data, filetype="pdf") as document:
                document[0].get_pixmap(dpi=144).save(SHOTS / f"redact-輸出-馬賽克-{name}.png")
        outputs.append(data)
        page.close()
    ok = all(outputs)
    areas = ((30, 70, 280, 300), (320, 30, 334, 42))
    regions = [[image_region(data, 0, area) for area in areas] for data in outputs] if ok else []
    diffs = [mosaic_diff(data, 0, area) for data in outputs for area in areas] if ok else []
    check("打馬賽克：同一個框、底下內容不同的兩份檔，框區像素相同且整塊是馬賽克",
          ok and regions[0] == regions[1] and max(diffs) <= 8, str(diffs))
    # 小框也有深淺變化。
    small = [rgb[0] for _, _, rgb in regions[0][1]] if ok else [0]
    check("打馬賽克：小框看得出是馬賽克", max(small) - min(small) >= 28, f"{min(small)} {max(small)}")


def redact_review_tests(context, folder):
    """安全審查的情境（假資料）。"""
    helvetica = b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>"

    def box_and_save(pdf, number, text, edit=None):
        page = open_pdf(context, pdf)
        page.evaluate("PDFViewerApplication.pdfViewer.currentScaleValue = '1'")
        page.wait_for_timeout(800)
        if edit:
            edit(page)
        page.click("#pdfstampRedact")
        draw_over(page, page_box(page, number, f'.textLayer span:has-text("{text}")'))
        data = redact_save(page)
        asked = page.evaluate("window.__asked")
        page.close()
        return data, asked

    def gray(data, index, rect):
        with pymupdf.open(stream=data, filetype="pdf") as document:
            return document[index].get_pixmap(clip=pymupdf.Rect(*rect), colorspace=pymupdf.csGRAY).samples

    def place(name):
        (folder / name).mkdir()
        return folder / name / "文件.pdf"

    # 壞 xref：xref 指到的頁面樹是「個資頁在前」，檔案裡還有一份順序相反的定義；有一筆位移寫錯，
    # 整份重建的解析器會拿到另一種頁序。塗黑的必須是使用者框的那一頁。
    objects = {
        1: b"<</Type /Catalog /Pages 2 0 R>>",
        2: b"<</Type /Pages /Kids [3 0 R 4 0 R] /Count 2 /MediaBox [0 0 400 400]>>",
        3: b"<</Type /Page /Parent 2 0 R /Resources <</Font <</F1 7 0 R>>>> /Contents 5 0 R>>",
        4: b"<</Type /Page /Parent 2 0 R /Resources <</Font <</F1 7 0 R>>>> /Contents 6 0 R>>",
        5: stream(b"BT /F1 24 Tf 40 300 Td (SECRET-XREF) Tj ET"),
        6: stream(b"BT /F1 24 Tf 40 100 Td (PUBLIC-XREF) Tj ET"),
        7: helvetica,
        8: b"<</Unused true>>",
    }
    again = b"2 0 obj\n<</Type /Pages /Kids [4 0 R 3 0 R] /Count 2 /MediaBox [0 0 400 400]>>\nendobj\n"
    secret, public = (30, 70, 300, 110), (30, 270, 300, 310)
    seal = folder / "章.png"
    make_seal(seal)
    for name, edit in (("壞xref", None), ("壞xref未存章", lambda page: add_signature(page, seal))):
        pdf = place(name)
        write_pdf(pdf, objects, extra=again, wrong=(8,))
        data, _ = box_and_save(pdf, 1, "SECRET-XREF", edit)
        if data:
            # 第 1 頁（使用者框的）個資位置是馬賽克；第 2 頁是另一頁，個資位置空白、自己的字還在。
            ok = mosaic_diff(data, 0, (40, 82, 180, 96)) <= 8 and min(gray(data, 1, secret)) > 240 and min(gray(data, 1, public)) < 128
        else:
            ok = edit is not None  # 有未存內容時，頁序對不起來可以拒絕，不能塗錯頁
        check(f"遮蔽：{name}，蓋到的是使用者框的那一頁", ok, "沒寫出" if not data else "")

    # 共用 Resources 的子集編碼字型、未框頁的 /AF 與自訂鍵、/PageLabels。
    cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
            b"6 beginbfchar <01> <0053> <02> <0045> <03> <0043> <04> <0052> <05> <0045> <06> <0054> endbfchar endcmap end end")
    objects = {
        1: b"<</Type /Catalog /Pages 2 0 R /PageLabels <</Nums [0 <</S /r>>]>>>>",
        2: b"<</Type /Pages /Kids [3 0 R 4 0 R] /Count 2 /MediaBox [0 0 400 400] /Resources 10 0 R>>",
        3: b"<</Type /Page /Parent 2 0 R /Contents 5 0 R>>",
        4: b"<</Type /Page /Parent 2 0 R /Contents 6 0 R /AF [20 0 R] /YjCustom (KEY-SECRET-42) /YjData 22 0 R>>",
        5: stream(b"BT /F2 24 Tf 40 300 Td <010203040506> Tj ET"),
        6: stream(b"BT /F1 24 Tf 40 100 Td (PUBLIC-AF) Tj ET"),
        10: b"<</Font <</F1 11 0 R /F2 12 0 R>>>>",
        11: helvetica,
        12: b"<</Type /Font /Subtype /Type1 /BaseFont /QZXJKV+Helvetica /FirstChar 1 /LastChar 6"
            b" /Widths [600 600 600 600 600 600] /Encoding <</Type /Encoding /Differences [1 /S /E /C /R /E /T]>> /ToUnicode 13 0 R>>",
        13: stream(cmap),
        20: b"<</Type /Filespec /F (a.txt) /EF <</F 21 0 R>> /AFRelationship /Data>>",
        21: stream(b"AF-SECRET-42", b"/Type /EmbeddedFile"),
        22: stream(b"DATA-SECRET-42"),
    }
    pdf = place("附屬資料")
    write_pdf(pdf, objects)
    data, asked = box_and_save(pdf, 1, "SECRET")
    secrets = ["SECRET", "QZXJKV", "KEY-SECRET-42", "AF-SECRET-42", "DATA-SECRET-42", "beginbfchar", "PageLabels"]
    found = leftovers(data, secrets) if data else None
    problems = image_only(data, [(400, 400)] * 2) if data else None
    check("遮蔽：共用字型、未框頁的 /AF 與自訂鍵都不在輸出；有 /PageLabels 的檔可以遮蔽",
          found == [] and problems == [] and mosaic_diff(data, 0, (42, 82, 120, 96)) <= 8
          and min(gray(data, 1, (30, 270, 300, 310))) < 128, f"{found} {problems}")

    # 裁切框外的文字：看不到就不進輸出，也不拿來提醒。
    objects = {
        1: b"<</Type /Catalog /Pages 2 0 R>>",
        2: b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        3: b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] /CropBox [0 200 400 400]"
           b" /Resources <</Font <</F1 5 0 R>>>> /Contents 4 0 R>>",
        4: stream(b"BT /F1 24 Tf 40 300 Td (SHARED-CROP) Tj ET BT /F1 24 Tf 40 50 Td (SHARED-CROP OUTSIDE-CROP) Tj ET"),
        5: helvetica,
    }
    pdf = place("裁切框外")
    write_pdf(pdf, objects)
    data, asked = box_and_save(pdf, 1, "SHARED-CROP")
    found = leftovers(data, ["SHARED-CROP", "OUTSIDE-CROP"]) if data else None
    problems = image_only(data, [(400, 200)]) if data else None
    check("遮蔽：裁切框外的文字不在輸出，也不當成別處還有相同文字", found == [] and problems == [] and "頁也找得到" not in asked,
          f"{found} {problems} {asked}")


def make_field_pdf(path, extra=None):
    """外觀串流和欄位值不一致的表單（假資料）。欄位矩形（左上原點）：第 n 個在 y=30+50n 到 60+50n、x=50 到 250。
    extra：換掉欄位清單（拒絕情境用）。"""
    def hexed(value):
        return b"<FEFF" + value.encode("utf-16-be").hex().encode() + b">"

    def form(data):
        return stream(data, b"/Type /XObject /Subtype /Form /BBox [0 0 200 30] /Resources <</Font <</Helv 7 0 R>>>>")

    fields = extra or [
        b"/FT /Tx /V (ok) /AP <</N 30 0 R>>",  # 外觀是另一段文字：檢視器顯示外觀的字
        b"/FT /Tx /V (ok) /AP <</N 31 0 R>>",  # 外觀是圖形（黑塊）：檢視器顯示 ok
        b"/FT /Tx /V " + hexed("王大明"),  # 有值沒有外觀
        b"/FT /Tx /V " + hexed("台北市信義區"),
        b"/FT /Ch /Ff 131072 /Opt [[(a) " + hexed("第一選項") + b"] [(b) " + hexed("第二選項") + b"]] /V (b)",
    ]
    ids = range(10, 10 + len(fields))
    refs = b" ".join(b"%d 0 R" % i for i in ids)
    objects = {
        1: b"<</Type /Catalog /Pages 2 0 R /AcroForm <</Fields [" + refs + b"] /DR <</Font <</Helv 7 0 R>>>>>>>>",
        2: b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        3: b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] /Resources <</Font <</Helv 7 0 R>>>> /Contents 4 0 R"
           b" /Annots [" + refs + b"]>>",
        4: stream(b"BT /Helv 20 Tf 40 30 Td (MARKER) Tj ET"),
        7: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
        30: form(b"BT /Helv 14 Tf 2 10 Td (APTEXT-DIFFERENT) Tj ET"),
        31: form(b"0 g 0 0 200 30 re f"),
    }
    for index, (number, body) in enumerate(zip(ids, fields)):
        top = 370 - 50 * index
        objects[number] = (b"<</Type /Annot /Subtype /Widget /P 3 0 R /F 4 /Rect [50 %d 250 %d] /T (f%d)"
                           b" /DA (/Helv 14 Tf 0 g) " % (top - 30, top, index) + body + b">>")
    write_pdf(path, objects)


def redact_field_tests(context, folder):
    """遮蔽輸出的表單欄位要和檢視器看到的一樣，做不到就不寫檔。"""
    def open_fields(name, fields=None):
        (folder / name).mkdir()
        pdf = folder / name / "文件.pdf"
        make_field_pdf(pdf, fields)
        page = open_pdf(context, pdf)
        page.evaluate("PDFViewerApplication.pdfViewer.currentScaleValue = '1'")
        page.wait_for_timeout(1000)
        return page

    def redact_marker(page):
        page.click("#pdfstampRedact")
        draw_over(page, page_box(page, 1, '.textLayer span:has-text("MARKER")'))
        return redact_save(page)

    def inks(data):
        """各欄位的（深色像素比例, 字跡寬度 pt）。輸出 200 dpi 的欄位區域，外框除外。"""
        result = []
        with pymupdf.open(stream=data, filetype="pdf") as document:
            for index in range(5):
                clip = pymupdf.Rect(51, 31 + 50 * index, 249, 59 + 50 * index)
                pix = document[0].get_pixmap(clip=clip, colorspace=pymupdf.csGRAY, dpi=144)
                dark = [i % pix.width for i, v in enumerate(pix.samples) if v < 128]
                result.append((len(dark) / len(pix.samples), (max(dark) - min(dark) + 1) / 2 if dark else 0))
        return result

    shown = "() => [...document.querySelectorAll('#viewer .annotationLayer :is(input, select)')].map(e =>" \
            " e.tagName === 'SELECT' ? e.selectedOptions[0]?.textContent : e.value)"
    expected = ["APTEXT-DIFFERENT", "ok", "王大明", "台北市信義區", "第二選項"]

    page = open_fields("欄位")
    seen = page.evaluate(shown)
    data = redact_marker(page)
    found = inks(data) if data else []
    # 字寬：14pt 的 ok 約 15pt；APTEXT-DIFFERENT 約 140pt；中文一字 14pt。
    ok = len(found) == 5 and all(0 < ratio < 0.3 for ratio, _ in found) and 100 < found[0][1] < 165 and found[1][1] < 20 \
        and 36 < found[2][1] < 48 and 78 < found[3][1] < 90 and 50 < found[4][1] < 62
    check("遮蔽欄位：輸出畫的是檢視器裡看到的值（外觀是別的字或圖形、沒有外觀、中文、下拉選單）",
          seen == expected and ok, f"{seen} {[(round(r, 3), w) for r, w in found]}")
    if data:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            document[0].get_pixmap(dpi=100).save(SHOTS / "redact-欄位.png")
    page.close()

    # 改過值、頁面重新繪製後：檢視器顯示改過的值，輸出也是。
    page = open_fields("改過欄位")
    page.locator("#viewer .annotationLayer input").nth(1).fill("WWWWWWWWWW")
    page.evaluate("() => { PDFViewerApplication.pdfViewer.getPageView(0).reset(); PDFViewerApplication.forceRendering(); }")
    page.wait_for_timeout(1500)
    seen = page.evaluate(shown)
    data = redact_marker(page)
    width = inks(data)[1][1] if data else 0
    check("遮蔽欄位：改過的值重繪後仍顯示，輸出一致", seen[1] == "WWWWWWWWWW" and width > 100, f"{seen} {width}")
    page.close()

    def hexed_value(value):
        return b"<FEFF" + value.encode("utf-16-be").hex().encode() + b">"

    page = open_fields("多行與梳狀", [b"/FT /Tx /Ff 4096 /V " + hexed_value("第一行"),
                                   b"/FT /Tx /Ff 16777216 /MaxLen 10 /V " + hexed_value("梳狀欄位")])
    data = redact_marker(page)
    found = inks(data)[:2] if data else []
    # 一行三字約 42pt；梳狀每格 20pt，四字約 74pt。
    check("遮蔽欄位：中文多行與梳狀欄位畫得出", len(found) == 2 and 36 < found[0][1] < 48 and 66 < found[1][1] < 82,
          str(found))
    page.close()

    hexed = b"<FEFF" + "甲".encode("utf-16-be").hex().encode() + b">"
    for name, field in (("密碼欄", b"/FT /Tx /Ff 8192 /V (abc) /AP <</N 30 0 R>>"),
                        ("中文清單方塊", b"/FT /Ch /Opt [" + hexed + b"] /V " + hexed),
                        # 白字：檢視器的輸入框有底色看得到，畫在白紙上什麼都沒有。
                        ("畫不出的欄位", b"/FT /Tx /V (abc) /DA (/Helv 14 Tf 1 g)")):
        page = open_fields(name, [field])
        data = redact_marker(page)
        alerts = page.evaluate("window.__alerts")
        check(f"遮蔽欄位：{name}不寫檔並說明", data is None and any("表單欄位" in a for a in alerts), str(alerts))
        page.close()


    # 本來就看不到的欄位：沒有字要畫，照常寫出。
    for label, key, value in (("寬高零", "Rect", "[100 700 100 700]"), ("寬零", "Rect", "[100 700 100 730]"),
                              ("頁面外", "Rect", "[900 900 1100 930]"), ("隱藏", "F", "2"), ("不顯示", "F", "32")):
        name = f"看不到 {label}"
        page = open_fields(name, [b"/FT /Tx /V (UNSEEN)"])
        page.close()
        pdf = folder / name / "文件.pdf"
        with pymupdf.open(pdf) as document:
            document.xref_set_key(next(document[0].widgets()).xref, key, value)
            changed = document.tobytes()
        pdf.write_bytes(changed)
        page = open_pdf(context, pdf)
        page.wait_for_timeout(1000)
        data = redact_marker(page)
        check(f"遮蔽欄位：{label}的欄位不擋寫出", bool(data), str(page.evaluate("window.__alerts")))
        page.close()

    # 可編輯下拉的自填值不在選項內：檢視器和輸出都要看得到。
    options = b"/FT /Ch /Ff 393216 /Opt [(aaa) (bbb)] /V "
    for label, value, shown_as in (("英數", b"(CUSTOM)", "CUSTOM"), ("中文", hexed_value("自填內容"), "自填內容")):
        page = open_fields(f"自填 {label}", [options + value])
        seen = page.evaluate(shown)
        data = redact_marker(page)
        width = inks(data)[0][1] if data else 0
        check(f"遮蔽欄位：下拉自填值（{label}）檢視器與輸出都畫得出", seen == [shown_as] and width > 30, f"{seen} {width}")
        page.close()


def redact_tests(pw, work):
    SHOTS.mkdir(exist_ok=True)
    folder = work / "遮蔽"
    folder.mkdir()
    context = launch(pw, str(work / "profile-redact"))
    allow_file_access(context)

    def open_new(name, scale=None, **options):
        (folder / name).mkdir()
        pdf = folder / name / "文件.pdf"
        make_redact_pdf(pdf, **options)
        page = open_pdf(context, pdf)
        if scale:
            page.evaluate("s => PDFViewerApplication.pdfViewer.currentScaleValue = s", scale)
        page.wait_for_timeout(800)
        return pdf, page

    for label, options in (("一般", {"scale": "1"}), ("放大", {"scale": "1.75"}), ("旋轉90", {"rotate": 90, "scale": "0.8"}),
                           ("旋轉180裁切", {"rotate": 180, "crop": True}), ("旋轉270", {"rotate": 270, "scale": "page-fit"}),
                           ("裁切", {"crop": True, "scale": "page-width"})):
        pdf, page = open_new(label, **options)
        before = pdf.read_bytes()
        page.click("#pdfstampRedact")
        box_secrets(page)
        if label == "一般":
            count = page.locator(".yj-redactBox").count()
            sheet = page.locator('#viewer .page[data-page-number="2"]').bounding_box()
            draw_over(page, {"x": sheet["x"] + 60, "y": 500, "width": 40, "height": 40})
            page.locator(".yj-redactBox button").last.click()
            check("遮蔽：可拉多框、可刪單一框", count == 3 and page.locator(".yj-redactBox").count() == 3,
                  f"{count} {page.locator('.yj-redactBox').count()}")
        page.evaluate("""() => { window.__status = []; new MutationObserver(() =>
            window.__status.push(document.getElementById('pdfstampRedactStatus').textContent))
            .observe(document.getElementById('pdfstampRedactStatus'), { childList: true }); }""")
        data = redact_save(page)
        name = page.evaluate("window.__calls[0]?.name")
        ok = bool(data)
        found = leftovers(data) if ok else None
        check(f"遮蔽（{label}）：另存新檔、原檔不動、找不到被遮字串",
              ok and name == "文件-馬賽克.pdf" and pdf.read_bytes() == before and found == [], f"{name} {found}")
        if label == "一般":
            asked, status = page.evaluate("[window.__asked, window.__status]")
            check("遮蔽：確認框講明整份變圖片；別處沒有相同文字就不提醒；逐頁顯示進度",
                  "每一頁" in asked and "搜尋" in asked and "請逐頁確認" in asked and "頁也找得到" not in asked and any("3/3" in t for t in status),
                  f"{asked} {status[-3:]}")
        if ok:
            with pymupdf.open(stream=before, filetype="pdf") as original:
                expected = [(round(p.rect.width), round(p.rect.height)) for p in original]
            problems = image_only(data, expected)
            check(f"遮蔽（{label}）：三頁都是約 200 dpi 的圖片頁、尺寸不變、沒有文字與任何附屬資料", not problems, str(problems))
            # 原本有字跡的位置，輸出裡整塊要是馬賽克圖案。
            with pymupdf.open(stream=before, filetype="pdf") as original, pymupdf.open(stream=data, filetype="pdf") as output:
                source = original[1]
                area = (source.search_for("A123456789")[0] * source.rotation_matrix).normalize()
                pix = output[1].get_pixmap(dpi=100)
                p1 = min(output[0].get_pixmap(clip=pymupdf.Rect(72, 70, 200, 110), colorspace=pymupdf.csGRAY).samples)
                p3 = output[2]
                hidden_pixels = p3.get_pixmap(clip=pymupdf.Rect(72, 470, 400, 505), colorspace=pymupdf.csGRAY).samples
                value_pixels = p3.get_pixmap(clip=pymupdf.Rect(72, 380, 300, 400), colorspace=pymupdf.csGRAY).samples
            ink, off = ink_diff(before, data, 1, tuple(area))
            check(f"遮蔽（{label}）：個資原本的字跡全部被馬賽克蓋住", ink > 100 and off <= 8, f"{ink} {off}")
            check(f"遮蔽（{label}）：隱藏圖層沒畫出來、沒框的頁文字與欄位值看得到",
                  min(hidden_pixels) > 240 and min(value_pixels) < 128 and p1 < 128,
                  f"{min(hidden_pixels)} {min(value_pixels)} {p1}")
            (SHOTS / f"redact-輸出-{label}.png").write_bytes(pix.tobytes("png"))
        page.close()

    # 同一字串在沒框的頁也看得到：確認框列出頁碼，由使用者決定。
    pdf, page = open_new("他頁", elsewhere=True, scale="1")
    page.click("#pdfstampRedact")
    box_secrets(page)
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; }")
    page.click("#pdfstampRedactSave")
    asked = redact_asked(page)
    page.screenshot(path=SHOTS / "redact-別頁提醒.png")
    page.click("#pdfstampConfirmCancel")
    calls, dialogs = page.evaluate("window.__calls.length"), page.locator("dialog[open]").count()
    check("遮蔽：框住的文字別頁也有，確認框列出頁碼，取消不寫檔",
          "第 3 頁也找得到" in asked and calls == 0 and dialogs == 0, f"{asked} {calls} {dialogs}")
    data = redact_save(page)
    with pymupdf.open(stream=data or pdf.read_bytes(), filetype="pdf") as document:
        kept = min(document[2].get_pixmap(clip=pymupdf.Rect(72, 635, 250, 655), colorspace=pymupdf.csGRAY).samples)
        texts = "".join(p.get_text() for p in document)
    check("遮蔽：看過提醒後確定就寫檔，沒框的那一處仍看得到、抽不到文字", bool(data) and kept < 128 and not texts,
          f"{kept} {texts[:40]!r}")
    page.close()

    # 未存的章、表單值與使用者打開的圖層：輸出是畫面上看到的那一份。
    seal = folder / "假章.png"
    make_seal(seal)
    pdf, page = open_new("未存內容", scale="1")
    page.evaluate("PDFViewerApplication.page = 1")
    page.wait_for_timeout(800)
    add_signature(page, seal)
    page_box(page, 3, ".textWidgetAnnotation input")
    page.locator('#viewer .page[data-page-number="3"] .textWidgetAnnotation input').fill("WWWWWWWWWWWWWWWW")
    page.evaluate("""async () => { const viewer = PDFViewerApplication.pdfViewer;
        const config = await viewer.optionalContentConfigPromise;
        for (const [id] of config) config.setVisibility(id, true);
        viewer.optionalContentConfigPromise = Promise.resolve(config); }""")
    page.click("#pdfstampRedact")
    box_secrets(page)
    data = redact_save(page)
    with pymupdf.open(stream=data or pdf.read_bytes(), filetype="pdf") as document:
        p1 = document[0].get_pixmap(colorspace=pymupdf.csRGB)
        stamped = sum(1 for i in range(0, len(p1.samples), 3) if p1.samples[i + 2] > p1.samples[i] + 40)
        layer = min(document[2].get_pixmap(clip=pymupdf.Rect(72, 470, 400, 505), colorspace=pymupdf.csGRAY).samples)
        value = document[2].get_pixmap(clip=pymupdf.Rect(200, 382, 300, 398), colorspace=pymupdf.csGRAY).samples
    check("遮蔽：未存的章與表單值、使用者打開的圖層都畫進輸出",
          bool(data) and stamped > 100 and layer < 128 and min(value) < 128, f"{stamped} {layer} {min(value)}")
    page.close()

    redact_mosaic_tests(context, folder)
    redact_review_tests(context, folder)
    redact_field_tests(context, folder)

    pdf, page = open_new("取消", scale="1")
    page.click("#pdfstampRedact")
    box_secrets(page)
    page.evaluate("window.__calls = []")
    page.click("#pdfstampRedactSave")
    page.screenshot(path=SHOTS / "redact-確認.png")
    page.click("#pdfstampConfirmCancel")
    calls = page.evaluate("window.__calls.length")
    page.click("#pdfstampRedactCancel")
    check("遮蔽：確認框取消不開存檔視窗；按取消離開、框清掉",
          calls == 0 and page.locator(".yj-redactLayer").count() == 0 and page.is_hidden("#pdfstampRedactBar"))
    page.close()

    # 拖曳被系統中斷（pointercancel）：不能留著沒登記的馬賽克預覽。
    pdf, page = open_new("中斷拖曳", scale="1")
    page.click("#pdfstampRedact")
    sheet = page.locator('#viewer .page[data-page-number="1"]').bounding_box()
    page.mouse.move(sheet["x"] + 60, sheet["y"] + 60)
    page.mouse.down()
    page.mouse.move(sheet["x"] + 140, sheet["y"] + 110, steps=4)
    ghost = page.locator(".yj-redactBox").count()
    page.locator('#viewer .page[data-page-number="1"] .yj-redactLayer').dispatch_event("pointercancel", {"pointerId": 1})
    left = page.locator(".yj-redactBox").count()
    page.mouse.up()
    check("遮蔽：拖曳被中斷時清掉預覽、不登記框",
          ghost == 1 and left == 0 and page.locator(".yj-redactBox").count() == 0
          and page.is_disabled("#pdfstampRedactSave"), f"{ghost} {left}")
    # 有其他存檔進行中：不開始另存，也不把對方的忙碌旗標清掉。
    draw_over(page, {"x": sheet["x"] + 60, "y": sheet["y"] + 60, "width": 60, "height": 40})
    page.evaluate("() => { window.__calls = []; PDFViewerApplication._saveInProgress = true; }")
    page.click("#pdfstampRedactSave")
    page.wait_for_timeout(1500)
    asked = page.locator("#pdfstampConfirmDialog").count()
    calls, flag = page.evaluate("[window.__calls.length, PDFViewerApplication._saveInProgress]")
    check("遮蔽：有其他存檔進行中就不開始另存", asked == 0 and calls == 0 and flag is True, f"{asked} {calls} {flag}")
    page.close()

    (folder / "簽章").mkdir()
    pdf = folder / "簽章" / "文件.pdf"
    make_numbered_pdf(pdf, pages=1, signed=True)
    before = pdf.read_bytes()
    page = open_pdf(context, pdf)
    page.click("#pdfstampRedact")
    sheet = page.locator('#viewer .page[data-page-number="1"]').bounding_box()
    draw_over(page, {"x": sheet["x"] + 60, "y": sheet["y"] + 60, "width": 60, "height": 40})
    page.evaluate("window.__calls = []")
    page.click("#pdfstampRedactSave")
    asked = redact_asked(page)
    page.click("#pdfstampConfirmCancel")
    check("遮蔽：簽章文件確認框講明簽章失效，取消不寫檔",
          "簽章" in asked and page.evaluate("window.__calls.length") == 0 and pdf.read_bytes() == before, asked)
    page.close()

    # 按下後框被清空：照按下時的框遮，不能寫出全文。
    pdf, page = open_new("按下後清空框", scale="1")
    page.click("#pdfstampRedact")
    box_secrets(page)
    page.evaluate("() => { window.__saved = null; window.__alerts = []; }")
    page.click("#pdfstampRedactSave")
    redact_asked(page)
    page.evaluate("() => document.querySelectorAll('.yj-redactBox button').forEach(b => b.click())")
    left = page.locator(".yj-redactBox").count()
    expire_activation(page)
    page.click("#pdfstampConfirmOk")
    page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=90000)
    saved = page.evaluate("window.__saved")
    data = base64.b64decode(saved) if saved else None
    found = leftovers(data) if data else None
    check("遮蔽：確認框期間框被清空，仍照按下時的框遮蔽", left == 0 and found == [], f"{left} {found}")
    page.close()

    # 按下後頁面被改動：框的頁碼對不上，不寫檔。
    pdf, page = open_new("按下後改頁", scale="1")
    page.click("#pdfstampRedact")
    box_secrets(page)
    select_pages(page, 1)
    page.evaluate("() => { window.__saved = null; window.__alerts = []; window.__removed = false; }")
    page.click("#pdfstampRedactSave")
    redact_asked(page)
    page.evaluate("() => { document.getElementById('viewsManagerStatusActionButton').click();"
                  " document.getElementById('viewsManagerStatusActionDelete').click(); }")
    wait_pages(page, 2)
    expire_activation(page)
    page.click("#pdfstampConfirmOk")
    page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=90000)
    saved, alerts = page.evaluate("[window.__saved, window.__alerts]")
    check("遮蔽：確認框期間頁面被改動就不寫檔", not saved and bool(alerts), str(alerts))
    page.close()

    # 改過頁面、蓋過章再遮蔽。
    pdf, page = open_new("改頁後", scale="1")
    page.evaluate("PDFViewerApplication.page = 3")
    page.wait_for_timeout(800)
    add_signature(page, seal)
    select_pages(page, 1)
    manage_pages(page, "Delete", 2)
    page.evaluate("PDFViewerApplication.viewsManager.close()")
    page.click("#pdfstampRedact")
    box_secrets(page, number=1)
    data = redact_save(page)
    with pymupdf.open(stream=data or pdf.read_bytes(), filetype="pdf") as document:
        pages = len(document)
        texts = [p.get_text() for p in document]
        p3 = document[-1].get_pixmap(colorspace=pymupdf.csRGB).samples
        stamped = sum(1 for i in range(0, len(p3), 3) if p3[i + 2] > p3[i] + 40)
    # 頁序看尺寸以外的內容：原第 3 頁有欄位值與章，排在遮蔽後的第 1 頁（原第 2 頁）之後。
    check("遮蔽：刪頁、蓋章後遮蔽，頁序與章正確且找不到被遮字串",
          bool(data) and pages == 2 and not "".join(texts) and stamped > 100 and leftovers(data) == [],
          f"{pages} {stamped}")
    page.close()

    # 整理頁面的寫出也要保住隱藏圖層。
    pdf, page = open_new("整理圖層")
    select_pages(page, 1)
    manage_pages(page, "Delete", 2)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    data = pdf.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        pixels = [min(document[n].get_pixmap(clip=pymupdf.Rect(72, 470, 400, 505), colorspace=pymupdf.csGRAY).samples)
                  for n in (0, 1)]
    check("整理頁面：刪頁後存檔，隱藏圖層仍隱藏", layer_state(data) == [("隱藏", False)] and min(pixels) > 240,
          f"{layer_state(data)} {pixels}")
    page.close()

    pdf = folder / "加密.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 100), "LOCKED", fontsize=30)
        document.save(pdf, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="")
    page = open_pdf(context, pdf)
    page.click("#pdfstampRedact")
    alerts = page.evaluate("window.__alerts")
    check("遮蔽：加密檔拒絕", bool(alerts) and "加密" in alerts[0] and page.is_hidden("#pdfstampRedactBar"), str(alerts))
    page.close()

    for theme, name in ((1, "淺色"), (2, "深色")):
        with viewer_theme(context, theme):
            pdf, page = open_new(f"外觀{theme}", scale="1")
            page.click("#pdfstampRedact")
            page.screenshot(path=SHOTS / f"redact-{name}-提示.png")
            box_secrets(page)
            page.screenshot(path=SHOTS / f"redact-{name}-框.png")
            page.click("#pdfstampRedactSave")
            page.wait_for_timeout(500)
            page.screenshot(path=SHOTS / f"redact-{name}-確認.png")
            page.click("#pdfstampConfirmCancel")
            page.click("#pdfstampRedactCancel")
            page.set_viewport_size({"width": 700, "height": 720})
            page.wait_for_timeout(800)
            page.click("#secondaryToolbarToggleButton")
            page.wait_for_timeout(500)
            page.screenshot(path=SHOTS / f"redact-{name}-選單.png")
            check(f"遮蔽（{name}）：窄視窗時工具列按鈕收進「更多」選單",
                  page.is_hidden("#pdfstampRedact") and page.is_visible("#pdfstampSecondaryRedact"))
            page.click("#pdfstampSecondaryRedact")
            check(f"遮蔽（{name}）：從選單進入遮蔽模式，選單收起",
                  page.is_visible("#pdfstampRedactBar") and page.is_hidden("#secondaryToolbar"))
            page.click("#pdfstampRedactCancel")
            for width in (1280, 1199, 1000):
                page.set_viewport_size({"width": width, "height": 720})
                page.wait_for_timeout(500)
                page.click("#secondaryToolbarToggleButton")
                page.wait_for_timeout(300)
                in_toolbar, in_menu = page.is_visible("#pdfstampRedact"), page.is_visible("#pdfstampSecondaryRedact")
                page.click("#secondaryToolbarToggleButton")
                check(f"遮蔽（{name}）：{width}px 時按鈕只在{'工具列' if width == 1280 else '「更多」選單'}",
                      (in_toolbar, in_menu) == (width == 1280, width != 1280), f"{in_toolbar} {in_menu}")
            page.set_viewport_size({"width": 1280, "height": 720})
            page.wait_for_timeout(500)
            label_box = page.locator("#pdfstampRedact > span").bounding_box()
            check(f"打馬賽克（{name}）：工具列按鈕有文字", page.inner_text("#pdfstampRedact").strip() == "打馬賽克"
                  and label_box["width"] > 30, str(label_box))
            page.screenshot(path=SHOTS / f"redact-{name}-工具列.png")
            for width in (1000, 400):
                page.set_viewport_size({"width": width, "height": 720})
                page.wait_for_timeout(800)
                page.screenshot(path=SHOTS / f"redact-{name}-{width}.png")
            page.close()
    context.close()


def main_flow(pw, work):
    SHOTS.mkdir(exist_ok=True)
    folder = work / "廠商 資料"
    folder.mkdir()
    pdf = folder / "測試 報價單 一.pdf"
    other = folder / "測試 原色圖片.pdf"
    seal = work / "假章.png"
    color_seal = work / "紅藍假章.png"
    make_color_seal(color_seal)
    make_pdf(pdf)
    make_pdf(other)
    make_seal(seal)
    original = pdf.read_bytes()
    profile = str(work / "profile")

    started = time.monotonic()
    context = launch(pw, profile)
    ident = allow_file_access(context)
    page = open_pdf(context, pdf)
    check("file: PDF 進擴充 viewer", page.url.startswith(f"chrome-extension://{ident}/"), ident)
    page.reload()
    page.wait_for_selector(".textLayer span")
    check("擴充頁有 showSaveFilePicker", page.evaluate("typeof showSaveFilePicker") == "function")
    check("擴充頁有 showDirectoryPicker", page.evaluate("typeof showDirectoryPicker") == "function")
    page.evaluate(FAKE_PICKER)
    page.screenshot(path=SHOTS / "1-中文.png")
    js_tests(context, work)

    # 對照組：沒有任何修改時仍是原本的下載行為，證明下載偵測有效。
    page.keyboard.press(f"{MOD}+s")
    time.sleep(3)
    check("對照：無修改時 ⌘S 維持下載（偵測有效）", downloads(page) == 1)

    add_signature(page, seal)
    check("「簽章→圖片」加入後出現在頁面", page.locator(".stampEditor canvas").count() == 1)
    check("沒有跳出其他對話框", page.locator("dialog[open]").count() == 0)
    move_and_resize(page)
    page.screenshot(path=SHOTS / "2-簽章.png")
    check("未存時有「*」與離開提示", page.title().startswith("*") and page.evaluate(HAS_PROMPT))

    # 取消存檔
    asked = []
    page.on("dialog", lambda d: (asked.append(d.type), d.dismiss()))
    page.close(run_before_unload=True)
    page.wait_for_timeout(3000)  # sync API 要透過 playwright 呼叫才收得到事件
    check("對照：未存時關分頁會跳「離開網站？」", asked == ["beforeunload"], str(asked))
    page.evaluate("window.__mode = 'cancel'")
    count = downloads(page)
    page.keyboard.press(f"{MOD}+s")
    time.sleep(3)
    check(
        "取消：不下載、不改檔、無錯誤框",
        downloads(page) == count
        and pdf.read_bytes() == original
        and not page.evaluate("window.__alerts.length")
        and page.evaluate("window.__calls.length") == 1,
    )

    # 寫入失敗
    page.evaluate("window.__mode = 'fail'")
    page.keyboard.press(f"{MOD}+s")
    page.wait_for_function("() => window.__alerts.length")
    time.sleep(2)
    alert = page.evaluate("window.__alerts[0]")
    check(
        "寫入失敗：abort、繁中錯誤、不下載、仍算未存",
        page.evaluate("window.__aborted === true")
        and "存檔失敗" in alert
        and downloads(page) == count
        and page.evaluate(HAS_PROMPT),
    )

    page.evaluate("window.__mode = 'ok'")
    call = save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    check("⌘S 走 picker、suggestedName 正確", call["name"] == pdf.name, call["name"])
    check("⌘S 呼叫時 userActivation 有效", call["active"])
    check("未設定資料夾時 startIn 為 desktop", call["startIn"] == "desktop")
    found = colors(pdf)
    check("寫回內容的章是深藍、不是黑", found["navy"] > 300 and found["black"] == 0, str(found))
    with pymupdf.open(pdf) as document:
        sizes = [document.xref_get_key(x, "Width")[1] for x in range(1, document.xref_length())]
    check("章以原圖解析度寫入（512）", "512" in sizes, str([s for s in sizes if s != "null"]))
    check("存檔後沒有「*」與離開提示", not page.title().startswith("*") and not page.evaluate(HAS_PROMPT))

    move = box(page)
    drag(page, (move["x"] + move["width"] / 2, move["y"] + move["height"] / 2), -80, 40)
    check("存檔後再拖移，「*」與提示恢復", page.title().startswith("*") and page.evaluate(HAS_PROMPT))

    call = save(page, lambda: page.click("#downloadButton"))
    check("下載鈕走 picker、suggestedName 正確", call["name"] == pdf.name)
    check("下載鈕呼叫時 userActivation 有效", call["active"])
    check("存檔流程沒有任何下載", downloads(page) == count)
    asked.clear()
    with page.expect_event("close", timeout=15000):
        page.close(run_before_unload=True)
    check("存檔後關分頁不跳「離開網站？」", page.is_closed() and not asked, f"closed={page.is_closed()} dialogs={asked}")

    # 設定頁與失效資料夾
    settings = context.new_page()
    settings.goto(f"chrome-extension://{ident}/options/options.html")
    # render() 在 IndexedDB 讀完才寫入欄位：等欄位有文字（上限 10 秒），逾時照樣失敗。
    try:
        settings.wait_for_function("() => document.querySelector('#pdfstamp-folder').innerText.trim() !== ''", timeout=10000)
    except PlaywrightError:
        pass
    check("設定頁顯示預設資料夾", settings.inner_text("#pdfstamp-folder") == "桌面")
    check("介面語言 zh-TW 時顯示中文", settings.evaluate("chrome.i18n.getUILanguage()") == "zh-TW"
          and settings.inner_text("#reset-button") == "還原預設設定"
          and settings.evaluate("chrome.runtime.getManifest().name") == "印記 Yinji：PDF 蓋章、簽名與加密")
    settings.wait_for_selector("#settings-boxes select")
    schema = settings.evaluate("fetch(chrome.runtime.getURL('preferences_schema.json')).then(r => r.json())")
    check("沒有已無作用的「停用使用狀況回報」偏好（schema 與選項頁）",
          "disableTelemetry" not in schema["properties"]
          and "使用狀況回報" not in settings.inner_text("body")
          and "telemetry" not in settings.inner_text("body").lower())
    settings.screenshot(path=SHOTS / "3-設定頁-zh.png", full_page=True)
    # 系統資料夾視窗無法操作：用 OPFS 的真 handle 假裝使用者選過資料夾。
    settings.evaluate(
        """async () => {
          window.showDirectoryPicker = async () =>
            (await navigator.storage.getDirectory())
              .getDirectoryHandle("fake-folder", { create: true });
          document.getElementById("pdfstamp-choose").click();
        }"""
    )
    settings.wait_for_function("() => document.getElementById('pdfstamp-folder').textContent === 'fake-folder'")
    check("選資料夾後 handle 保存並顯示", True)
    elsewhere = work / "另一個資料夾"
    elsewhere.mkdir()
    make_pdf(elsewhere / "甲.pdf")
    page = open_pdf(context, elsewhere / "甲.pdf")
    add_signature(page, seal)
    call = save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    check("新資料夾第一次：startIn 使用設定的資料夾", call["startIn"] == "handle:fake-folder", call["startIn"])

    def calls_after(mode):
        page.evaluate("mode => { window.__mode = mode; window.__calls = []; window.__saved = null; }", mode)
        expire_activation(page)
        page.keyboard.press(f"{MOD}+s")
        page.wait_for_function("() => window.__saved !== null")
        time.sleep(1)
        return [c["startIn"] for c in page.evaluate("window.__calls")]

    calls = calls_after("stale-file")
    settings.reload()
    settings.wait_for_selector("#settings-boxes select")
    settings.wait_for_function("() => document.getElementById('pdfstamp-folder').textContent !== ''")
    check("記住的原檔 handle 失效：退回預設資料夾、設定不被清掉",
          calls == ["handle:甲.pdf", "handle:fake-folder"]
          and settings.inner_text("#pdfstamp-folder") == "fake-folder", str(calls))
    calls = calls_after("stale")
    settings.reload()
    settings.wait_for_selector("#settings-boxes select")
    check(
        "資料夾失效：退回 desktop 並清除設定",
        calls == ["handle:甲.pdf", "handle:fake-folder", "desktop"]
        and settings.inner_text("#pdfstamp-folder") == "桌面",
        str(calls),
    )
    settings.click("#pdfstamp-reset")
    time.sleep(1)
    page.close()
    third = work / "第三個資料夾"
    third.mkdir()
    make_pdf(third / "乙.pdf")
    page = open_pdf(context, third / "乙.pdf")
    add_signature(page, seal)
    call = save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    check("還原成桌面後 startIn 為 desktop", call["startIn"] == "desktop" and call["id"] != "pdf-stamp")
    page.close()
    make_pdf(other)

    # 「新增圖片」（保留原色）
    page = open_pdf(context, other)
    page.click("#editorStampButton")
    with page.expect_file_chooser() as chooser:
        page.click("#editorStampAddImage")
    chooser.value.set_files(str(seal))
    page.wait_for_selector(".stampEditor canvas")
    time.sleep(2)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    found = colors(other)
    check("工具列「新增圖片」仍保留原色", found["navy"] > 100, str(found))
    page.close()

    # 紅藍章、透明背景不蓋住底下文字
    plain = work / "透明.pdf"
    make_pdf(plain)
    page = open_pdf(context, plain)
    add_signature(page, color_seal)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    found = colors(plain)
    check("紅藍假章存檔後顏色正確", found["red"] > 200 and found["blue"] > 200, str(found))
    page.close()
    make_pdf(plain)
    text_area = pymupdf.Rect(72, 80, 340, 106)
    before = colors(plain, text_area)["black"]
    page = open_pdf(context, plain)
    open_list(page)
    page.click(".toolbarAddSignatureButton >> nth=0")  # 清單第一個是深藍假章
    page.wait_for_selector(".stampEditor canvas")
    time.sleep(1)
    span = page.locator(".textLayer span").first.bounding_box()
    seal_box = box(page)
    drag(page, (seal_box["x"] + seal_box["width"] / 2, seal_box["y"] + seal_box["height"] / 2),
         span["x"] + span["width"] / 2 - seal_box["x"] - seal_box["width"] / 2,
         span["y"] + span["height"] / 2 - seal_box["y"] - seal_box["height"] / 2)
    handle = page.locator(".stampEditor .resizer.bottomRight").bounding_box()
    drag(page, (handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2), 80, 80)
    page.screenshot(path=SHOTS / "5-章蓋在文字上.png")
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    with pymupdf.open(plain) as document:
        document[0].get_pixmap(clip=pymupdf.Rect(0, 0, 595, 260), dpi=144).save(SHOTS / "6-輸出.png")
    after = colors(plain, text_area)
    check("透明背景不蓋住底下文字", after["black"] > before * 0.8 and after["navy"] > 0,
          f"文字黑色像素 {before}→{after['black']}、重疊深藍 {after['navy']}")
    page.close()

    # 打字與手繪簽名維持原樣（向量、黑色）
    typed = work / "打字.pdf"
    make_pdf(typed)
    page = open_pdf(context, typed)
    open_list(page)
    page.click("#editorSignatureAddSignature")
    page.fill("#addSignatureTypeInput", "Test Sign")
    page.click("#addSignatureAddButton")
    page.wait_for_selector(".signatureEditor:not([hidden])")
    time.sleep(1)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    found = colors(typed)
    check("打字簽名維持黑色向量", found["black"] > 50 and page.locator(".stampEditor").count() == 0, str(found))
    page.close()
    page = open_pdf(context, typed)
    open_list(page)
    page.click("#editorSignatureAddSignature")
    page.click("#addSignatureDrawButton")
    pad = page.locator("#addSignatureDraw").bounding_box()
    drag(page, (pad["x"] + 40, pad["y"] + 40), 150, 50)
    page.click("#addSignatureAddButton")
    page.wait_for_selector(".signatureEditor:not([hidden])")
    check("手繪簽名維持原行為", page.locator(".signatureEditor").count() == 1)
    open_list(page)
    if not page.is_visible(".toolbarAddSignatureButton >> nth=0"):
        open_list(page)
    count = page.locator(".toolbarAddSignatureButton").count()
    page.once("dialog", lambda d: d.accept())
    page.click("#pdfstampSheetManage")
    page.locator(".toolbarAddSignatureButtonContainer .deleteButton").last.click()
    time.sleep(1)
    check("清單項目可刪除", page.locator(".toolbarAddSignatureButton").count() == count - 1,
          f"{count}→{page.locator('.toolbarAddSignatureButton').count()}")
    page.close()

    # 嵌在網頁裡的 PDF（第三方 iframe）與直接開的網路 PDF
    site = work / "site"
    site.mkdir()
    make_pdf(site / "a.pdf")
    (site / "i.html").write_text('<iframe src="a.pdf" width="800" height="600"></iframe>')

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = QuietServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(site))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("i.html", "a.pdf"):
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/{name}")
        page.wait_for_timeout(4000)
        page.close()
    server.shutdown()

    # 需要來源頁（Referer）才給檔案的網站：從網頁點連結開 PDF，檢視器重新下載同一份 PDF 時要補上原本的 Referer（webRequest 暫存＋DNR 補回）。
    # 沒有 Referer 的請求一律 403；伺服器記下每次請求的 Referer 供比對。
    requests_seen = []

    class NeedReferer(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/secret.pdf"):
                requests_seen.append(self.headers.get("Referer"))
                if not self.headers.get("Referer"):
                    self.send_error(403)
                    return
            super().do_GET()

    make_pdf(site / "secret.pdf")
    (site / "from.html").write_text('<a id="go" href="secret.pdf">pdf</a>')
    server = QuietServer(("127.0.0.1", 0), functools.partial(NeedReferer, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    page = context.new_page()
    page.goto(f"{origin}/from.html")
    page.click("#go")
    page.wait_for_url(f"chrome-extension://{ID}/**", timeout=30000)
    shown = usable_viewer(page)
    check("需要來源頁的 PDF：從網頁連結開啟後檢視器顯示內容、重新下載帶原本的 Referer",
          shown and f"{origin}/from.html" in requests_seen and requests_seen[-1] == f"{origin}/from.html",
          f"viewer={shown} referer 紀錄={requests_seen} document.referrer={page.evaluate('document.referrer')!r}")
    page.close()
    server.shutdown()
    extension_errors(context, "完整操作後")
    context.close()

    # 重開瀏覽器
    context = launch(pw, profile)
    page = open_pdf(context, pdf)
    time.sleep(2)
    page.screenshot(path=SHOTS / "4-重開.png")
    check("重開瀏覽器：檔案裡的章仍在", colors(pdf)["navy"] > 300)
    open_list(page)
    saved = page.locator("#addSignatureDoorHanger").inner_text()
    check("重開瀏覽器：簽章清單仍有假章", "假章" in saved, saved.replace("\n", " / "))
    page.screenshot(path=SHOTS / "7-清單.png")
    page.close()
    again = work / "再蓋.pdf"
    make_pdf(again)
    page = open_pdf(context, again)
    open_list(page)
    page.click(".toolbarAddSignatureButton >> nth=0")
    page.wait_for_selector(".stampEditor canvas")
    time.sleep(1)
    save(page, lambda: page.keyboard.press(f"{MOD}+s"))
    found = colors(again)
    check("重開後點清單裡的章 → ⌘S：深藍", found["navy"] > 300 and found["black"] == 0, str(found))
    extension_errors(context, "重開後")
    context.close()

    TIMINGS.append(("主流程", time.monotonic() - started))


# ---- 縮小檔案 ----

def make_scan_pdf(path, pages=1, signed=False):
    """假掃描件：每頁一張品質 95 的 RGB JPEG（DeviceRGB，qpdf 才處理得了）加看不見的文字層。"""
    noise = Image.effect_noise((1240, 1750), 30).convert("RGB")
    picture = io.BytesIO()
    Image.blend(Image.new("RGB", noise.size, "white"), noise, 0.15).save(picture, "JPEG", quality=95)
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            page = document.new_page()
            page.insert_image(page.rect, stream=picture.getvalue())
            page.insert_text((72, 100), f"PAGE{number}", fontsize=30, render_mode=3)
        for xref in range(1, document.xref_length()):
            if document.xref_get_key(xref, "Subtype")[1] == "/Image":
                document.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
        if signed:
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = "sig"
            widget.rect = pymupdf.Rect(72, 150, 300, 180)
            field = document[0].add_widget(widget).xref
            document.xref_set_key(field, "FT", "/Sig")
            value = document.get_new_xref()
            document.update_object(value, "<</Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached"
                                   " /ByteRange [0 10 20 10] /Contents <3000>>>")
            document.xref_set_key(field, "V", f"{value} 0 R")
            document.xref_set_key(document.pdf_catalog(), "AcroForm/SigFlags", "3")
        document.save(path, garbage=3, deflate=True)


def shrink_click(page):
    page.evaluate("() => { window.__saved = null; window.__calls = []; window.__alerts = []; window.__removed = false; }")
    page.click("#secondaryToolbarToggleButton")
    page.click("#pdfstampSecondaryShrink")
    page.wait_for_function("() => document.querySelector('#pdfstampConfirmDialog') || window.__alerts.length", timeout=90000)


def shrink_save(page):
    """按「縮小檔案」並另存；回傳寫出的內容，沒寫出為 None。"""
    shrink_click(page)
    if page.locator("#pdfstampConfirmDialog").count():
        expire_activation(page)
        page.click("#pdfstampConfirmOk")
        page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=90000)
    page.wait_for_timeout(500)
    saved = page.evaluate("window.__saved")
    return base64.b64decode(saved) if saved else None


def pdf_image(size, data, extra=b""):
    return stream(data, b"/Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8"
                  % (size, size) + extra)


def page_picture(index, size=300):
    """低對比雜訊（重壓後會變小）加上每頁位置不同的色塊與彩色細字（彩色掃描件）。"""
    base = Image.frombytes("RGB", (size, size), bytes(180 + b % 60 for b in random.Random(index).randbytes(size * size * 3)))
    draw = ImageDraw.Draw(base)
    draw.rectangle((20 + 90 * index, 20, 90 + 90 * index, 200), fill=(30, 40, 120))
    for row in range(210, 290, 12):
        draw.text((10, row), "RED BLUE 0123456789 " * 3, fill=(200, 0, 0) if row % 24 else (0, 0, 220))
    return base.tobytes()


def make_split_pdf(path, lead):
    """xref 指到的頁序是 A、B、C；startxref 指錯，尾端另附倒序的 Pages。lead 是它前面只有 qpdf 當空白的位元組：
    兩邊修復出不同的頁序（pdf.js 看到 A、B、C，qpdf 看到 C、B、A）。三頁文字相同，只能靠畫面分辨。"""
    objects = {1: b"<</Type /Catalog /Pages 2 0 R>>", 2: b"<</Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3>>",
               9: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>"}
    for i in range(3):
        objects[3 + i] = (b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents %d 0 R /Resources "
                          b"<</Font <</F1 9 0 R>> /XObject <</Im %d 0 R>>>>>>" % (10 + i, 20 + i))
        objects[10 + i] = stream(b"BT /F1 30 Tf 30 350 Td (SAME) Tj ET q 200 0 0 200 50 50 cm /Im Do Q")
        objects[20 + i] = pdf_image(300, page_picture(i))
    write_pdf(path, objects)
    head, _, tail = path.read_bytes().rpartition(b"startxref\n")
    reverse = lead + b"2 0 obj\n<</Type /Pages /Kids [5 0 R 4 0 R 3 0 R] /Count 3>>\nendobj\n"
    path.write_bytes(head + reverse + b"startxref\n%d\n%%%%EOF\n" % (int(tail.split()[0]) + 7))


def make_colorkey_pdf(path):
    """綠底上疊一張洋紅色鍵透明的圖（/Mask 陣列）；另有一張一般影像讓整份能變小。"""
    data = bytearray(page_picture(0))
    for y in range(300):
        for x in range(300):
            if (x // 10 + y // 10) % 2:
                data[(y * 300 + x) * 3:(y * 300 + x) * 3 + 3] = b"\xff\x00\xff"
    write_pdf(path, {
        1: b"<</Type /Catalog /Pages 2 0 R>>", 2: b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        3: b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] /Contents 4 0 R /Resources <</Font <</F1 7 0 R>>"
           b" /XObject <</Im 5 0 R /Big 6 0 R>>>>>>",
        4: stream(b"0 0.6 0 rg 0 0 400 400 re f BT /F1 24 Tf 0 g 50 370 Td (MARKER) Tj ET"
                  b" q 300 0 0 300 50 50 cm /Im Do Q q 40 0 0 40 0 0 cm /Big Do Q"),
        5: pdf_image(300, bytes(data), b" /Mask [250 255 0 5 250 255]"),
        6: pdf_image(600, page_picture(1, 600)),
        7: b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>"})


def shrink_tests(pw, work):
    SHOTS.mkdir(exist_ok=True)
    folder = work / "縮小"
    folder.mkdir()
    seal = folder / "假章.png"
    make_seal(seal)
    context = launch(pw, str(work / "profile-shrink"))
    allow_file_access(context)
    message = lambda page, key: page.evaluate("k => chrome.i18n.getMessage(k)", key)

    def open_new(name, maker, **options):
        (folder / name).mkdir()
        pdf = folder / name / "文件.pdf"
        maker(pdf, **options)
        page = open_pdf(context, pdf)
        page.wait_for_timeout(800)
        return pdf, page

    pdf, page = open_new("掃描", make_scan_pdf)
    before = pdf.read_bytes()
    data = shrink_save(page)
    name = page.evaluate("window.__calls[0]?.name")
    text = ""
    if data:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            text = document[0].get_text().strip()
    check("縮小：JPEG 掃描頁另存後變小、文字層仍可抽、原檔不動",
          bool(data) and len(data) < len(before) * 0.6 and text == "PAGE1" and pdf.read_bytes() == before
          and name == f"文件{message(page, 'shrinkSuffix')}.pdf", f"{len(before)} {data and len(data)} {text!r} {name}")
    page.close()

    pdf, page = open_new("純文字", make_numbered_pdf)
    data = shrink_save(page)
    alerts, calls = page.evaluate("[window.__alerts, window.__calls.length]")
    check("縮小：純文字檔回報縮不了、不開存檔視窗",
          data is None and calls == 0 and alerts == [message(page, "shrinkNoGain")], f"{alerts} {calls}")
    page.close()

    pdf, page = open_new("章與刪頁", make_scan_pdf, pages=3)
    before = pdf.read_bytes()
    page.evaluate("PDFViewerApplication.page = 3")
    page.wait_for_timeout(800)
    add_signature(page, seal)
    select_pages(page, 1)
    manage_pages(page, "Delete", 2)
    page.evaluate("PDFViewerApplication.viewsManager.close()")
    data = shrink_save(page)
    order = page_order(data) if data else None
    check("縮小：含未存的章與刪頁，頁序與章正確、原檔不動",
          bool(data) and [name for name, _ in order] == ["PAGE2", "PAGE3"] and len(data) < len(before)
          and pdf.read_bytes() == before, str(order))
    if data:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            check("縮小：章在原本那一頁", [len(list(p.annots())) for p in document] == [0, 1],
                  str([len(list(p.annots())) for p in document]))
    page.close()

    pdf, page = open_new("插入大圖", make_numbered_pdf)
    big = folder / "大圖.pdf"
    make_scan_pdf(big)
    before = pdf.read_bytes()
    with page.expect_file_chooser() as chooser:
        page.click("#pdfstampPhoto")
    chooser.value.set_files(str(big))
    page.wait_for_function("() => PDFViewerApplication.pdfDocument?.numPages === 6", timeout=60000)
    page.wait_for_timeout(800)
    current = page.evaluate("async () => (await PDFViewerApplication.pdfDocument.getData()).length")
    shrink_click(page)
    dialog = page.locator("#pdfstampConfirmDialog")
    asked, data = "", None
    if dialog.count():
        asked = dialog.inner_text()
        expire_activation(page)
        page.click("#pdfstampConfirmOk")
        page.wait_for_function("() => window.__saved || window.__alerts.length || window.__removed", timeout=90000)
        page.wait_for_timeout(500)
        saved = page.evaluate("window.__saved")
        data = base64.b64decode(saved) if saved else None
    shown = f"{current / 1e6:.1f} MB" if current >= 1e6 else f"{-(-current // 1000)} KB"
    check("縮小：插入含大圖的頁後以目前內容為基準、寫出變小、原檔不動",
          bool(data) and len(before) < len(data) < current and shown in asked and pdf.read_bytes() == before,
          f"{len(before)} {current} {data and len(data)} {asked!r} {page.evaluate('window.__alerts')}")
    page.close()

    pdf, page = open_new("簽章", make_scan_pdf, signed=True)
    asked = []
    page.on("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.evaluate("() => { window.__calls = []; window.__alerts = []; }")
    page.click("#secondaryToolbarToggleButton")
    page.click("#pdfstampSecondaryShrink")
    page.wait_for_timeout(2000)
    check("縮小：簽章文件先確認，取消就不處理",
          asked == [message(page, "shrinkSigned")] and page.evaluate("window.__calls.length") == 0
          and page.locator("dialog[open]").count() == 0, str(asked))
    page.close()

    pdf = folder / "加密.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 100), "LOCKED", fontsize=30)
        document.save(pdf, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="")
    page = open_pdf(context, pdf)
    shrink_click(page)
    alerts = page.evaluate("window.__alerts")
    check("縮小：加密檔拒絕", alerts == [message(page, "shrinkEncrypted")], str(alerts))
    page.close()

    for label, lead in (("換頁字元", b"\x0c"), ("直接附在尾端", b"")):
        pdf, page = open_new(f"壞 xref {label}", make_split_pdf, lead=lead)
        before = pdf.read_bytes()
        with pymupdf.open(stream=before, filetype="pdf") as document:
            repaired = [p.get_images()[0][0] for p in document]
        data = shrink_save(page)
        alerts, calls = page.evaluate("[window.__alerts, window.__calls.length]")
        check(f"縮小：壞 xref（{label}）修復後頁序和畫面不同，不寫檔",
              repaired == sorted(repaired, reverse=True) and data is None and calls == 0
              and alerts == [message(page, "shrinkMismatch")] and pdf.read_bytes() == before, f"{repaired} {alerts} {calls}")
        call, data = encrypt_click(page)
        alerts = page.evaluate("window.__alerts")
        check(f"加密另存：壞 xref（{label}）修復後頁序和畫面不同，不寫檔、刪空檔",
              data is None and page.evaluate("window.__removed") and len(alerts) == 1 and "E5 mismatch:content" in alerts[0],
              str(alerts))
        page.close()

    pdf, page = open_new("色鍵", make_colorkey_pdf)
    data = shrink_save(page)
    alerts, calls = page.evaluate("[window.__alerts, window.__calls.length]")
    check("縮小：色鍵透明影像會被重壓變樣，整份回報縮不了",
          data is None and calls == 0 and alerts == [message(page, "shrinkNoGain")], f"{alerts} {calls}")
    page.close()

    pdf, page = open_new("彩色細字", make_split_pdf, lead=b"x ")  # 兩邊都忽略附加物件：照常寫出
    data = shrink_save(page)
    check("縮小：彩色細字掃描頁通過畫面比對、寫出", bool(data) and len(data) < len(pdf.read_bytes()),
          str(page.evaluate("window.__alerts")))
    page.close()

    for theme, label in ((1, "淺色"), (2, "深色")):
        with viewer_theme(context, theme):
            pdf, page = open_new(f"外觀{theme}", make_scan_pdf)
            for width in (1280, 600):
                page.set_viewport_size({"width": width, "height": 720})
                page.wait_for_timeout(500)
                page.click("#secondaryToolbarToggleButton")
                page.wait_for_timeout(300)
                page.screenshot(path=SHOTS / f"shrink-{label}-選單-{width}.png")
                page.click("#secondaryToolbarToggleButton")
            page.set_viewport_size({"width": 1280, "height": 720})
            shrink_click(page)
            page.wait_for_timeout(600)  # 對話框淡入完再截圖
            page.screenshot(path=SHOTS / f"shrink-{label}-確認.png")
            page.click("#pdfstampConfirmCancel")
            check(f"縮小（{label}）：取消不寫檔", page.evaluate("window.__calls.length") == 0)
            page.close()
    context.close()


def main(work):
    """循序跑完全部群組（--serial）。"""
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        main_flow(pw, work)
        run_groups(pw, work, ["source", "encrypt", "overwrite", "ink", "cleanup", "update", "access", "menus", "signature-persist", "scan", "cjk", "pages", "prune", "redact", "shrink", "cold_starts", "language-en", "language-ja", "language-zh", "language-mixed"])
    print_timings()
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


GROUP_FUNCTIONS = {
    "scan": scan_tests, "cjk": cjk_tests, "pages": pages_tests, "prune": prune_tests, "redact": redact_tests, "shrink": shrink_tests,
    "source": source_tests, "encrypt": encrypt_tests, "overwrite": overwrite_group, "ink": ink_tests,
    "cleanup": cleanup_tests, "update": update_tests, "access": file_access_tests,
    "menus": menu_tests, "signature-persist": persist_tests,
}
COLD_STARTS = 5  # 預設流程的冷啟動次數；--cold-starts N 可拉高（統計驗證用 40 以上）
# 互相獨立、各用自己的暫存設定檔與連接埠的群組；每組一個行程平行跑。耗時最長的排前面。
PARALLEL_GROUPS = [
    ["encrypt", "overwrite"], ["main"], ["cold_starts"], ["source"],
    ["signature-persist"],
    ["ink", "scan", "cjk", "pages", "prune", "redact", "shrink", "cleanup", "update", "access", "menus", "language-en", "language-ja", "language-zh", "language-mixed"],
]
if sys.platform.startswith("linux"):  # Linux（8 核 podman）：最長的行程決定總時間，signature-persist 拆三份
    PARALLEL_GROUPS = [
        ["main"], ["encrypt"], ["overwrite", "ink"], ["source", "cjk", "pages", "prune", "redact", "shrink"], ["scan", "cold_starts"],
        ["menus", "cleanup", "update", "access", "language-en", "language-ja", "language-zh", "language-mixed"],
        ["signature-persist:0"], ["signature-persist:1"], ["signature-persist:2"],
    ]
if sys.platform == "win32":  # Windows（Edge）：5 個行程，各組耗時接近（encrypt 與 overwrite 拆開、source 與 overwrite 同一行程）
    PARALLEL_GROUPS = [
        ["encrypt"], ["main"], ["overwrite", "source"], ["cold_starts", "ink"],
        ["signature-persist"],
        ["scan", "cjk", "pages", "prune", "redact", "shrink", "cleanup", "update", "access", "menus", "language-en", "language-ja", "language-zh", "language-mixed"],
    ]


def only_groups(work, names):
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        if "main" in names:
            main_flow(pw, work)
            names = [name for name in names if name != "main"]
        run_groups(pw, work, names)
    print_timings()
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


def parallel(args):
    """每個群組開一個行程（各自的暫存目錄、設定檔與 --remote-debugging-port=0）平行跑，結束後依序印出各組輸出。"""
    started = time.monotonic()
    jobs = []
    for names in PARALLEL_GROUPS:
        command = [sys.executable, "-u", __file__, EXTENSION, "--groups", ",".join(names), *args]
        jobs.append((names, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)))
        JOBS.append(jobs[-1][1])
    outputs = {}

    def pump(names, process):
        tag = "+".join(names)[:20]
        lines = outputs["+".join(names)] = []
        for raw in process.stdout:  # 即時印出並加上群組前綴，卡住時看得出卡在哪一組
            line = raw.decode("utf-8", "replace").rstrip("\n")
            lines.append(line)
            print(f"[{tag}] {line}", flush=True)

    pumps = [threading.Thread(target=pump, args=job) for job in jobs]
    for thread in pumps:
        thread.start()
    passed = total = 0
    failed = False
    for thread, (names, process) in zip(pumps, jobs):
        process.wait()
        thread.join()
        output = "\n".join(outputs["+".join(names)])
        match = re.search(r"結果：(\d+)/(\d+) PASS", output)
        if match:
            passed += int(match.group(1))
            total += int(match.group(2))
        if process.returncode != 0 or not match:
            failed = True
    print(f"總耗時 {time.monotonic() - started:.1f} 秒（{len(jobs)} 個行程平行）")
    print(f"結果：{passed}/{total} PASS")
    return 1 if failed or passed != total else 0


def only_encrypt(work):
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        encrypt_tests(pw, work)
        ink_tests(pw, work)
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


def only_source(work):
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        source_tests(pw, work)
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


def only_access(work):
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        file_access_tests(pw, work)
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


def only_ink(work):
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        ink_tests(pw, work)
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):  # Windows 終端預設編碼不是 UTF-8，中文輸出會亂碼
        sys.stdout.reconfigure(encoding="utf-8")
    # 中途失敗時，自己啟動的瀏覽器行程也要收掉。
    def cleanup():
        for job in JOBS:  # 平行模式：先請子行程自己收（它們的 atexit 會收瀏覽器），逾時再強殺
            if job.poll() is None:
                job.terminate()
        for job in JOBS:
            try:
                job.wait(timeout=8)
            except subprocess.TimeoutExpired:
                job.kill()
        for process in PROCESSES:
            process.stop()
    atexit.register(cleanup)
    if hasattr(signal, "alarm"):
        # 自帶 30 分鐘存活上限（SIGALRM），或被 gtimeout 送 SIGTERM 時，先收整組瀏覽器再離開
        def give_up(*_):  # 不靠例外一路往上收（playwright 卡住時會收不完），直接收整組瀏覽器後離開
            cleanup()
            os._exit(1)
        signal.signal(signal.SIGALRM, give_up)
        signal.signal(signal.SIGTERM, give_up)
        signal.alarm(1800)
    else:  # Windows 沒有 SIGALRM：用計時緒到點直接結束（atexit 不會跑，瀏覽器行程交給作業系統）
        def give_up():
            for process in PROCESSES:
                process.stop()
            os._exit(1)
        timer = threading.Timer(2300, give_up)
        timer.daemon = True
        timer.start()
    if not HELIUM:
        sys.exit("請用環境變數 YINJI_BROWSER 指定瀏覽器執行檔（Edge、Chrome、Chromium 皆可）")
    EXTENSION = str(Path(sys.argv[1]).resolve())
    rest = sys.argv[2:]
    if "--cold-starts" in rest:
        index = rest.index("--cold-starts")
        COLD_STARTS = int(rest[index + 1])
        del rest[index:index + 2]
    with tempfile.TemporaryDirectory(dir=HERE) as temp:
        # 無參數：群組平行跑；--parallel／--serial 強制其一；--groups a,b：只跑指定群組（平行模式的子行程用）；
        # 另保留 encrypt／source／access／ink 單獨跑的開發用法
        work = Path(temp).resolve()
        if rest[:1] == ["--groups"]:
            code = only_groups(work, rest[1].split(","))
        elif rest == ["--serial"]:
            code = main(work)
        elif rest == ["source"]:
            code = only_source(work)
        elif rest == ["access"]:
            code = only_access(work)
        elif rest == ["ink"]:
            code = only_ink(work)
        elif rest == ["encrypt"]:
            code = only_encrypt(work)
        else:
            code = parallel(["--cold-starts", str(COLD_STARTS)])
        sys.exit(code)
