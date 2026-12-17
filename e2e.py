#!/usr/bin/env python3
"""端對端驗收：Chromium 系瀏覽器 headless（Mac 用 EGO LITE、Windows 用 Edge，以 YINJI_BROWSER 指定）＋全新暫存設定檔，系統存檔視窗以假的 picker 代替。

用法：uv run --with playwright --with pymupdf --with pillow python e2e.py <擴充目錄>
"""

import os
import re
import atexit
import base64
import datetime
import functools
import http.server
import io
import json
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
from PIL import Image, ImageDraw
from playwright.sync_api import Error as PlaywrightError, sync_playwright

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
    # 「JavaScript support is not enabled」是 JS 測試檔（故意帶 JavaScript）依設計關閉後的提示。
    # 「Digital signatures validation is not supported」是上游開啟含簽章 PDF 時固定印的提示（文件內容的簽章測試檔）。
    # 「寫入失敗」那項是故意製造的真錯誤；測試 PDF 不嵌中文字型（用來驗中文顯示），
    # pdf.js 對這類文件內容會提示缺系統字型。其他一律算失敗。
    errors = [
        e for e in errors
        if "disk full" not in e and not e.startswith(("Warning: Cannot load system font:", "Warning: JavaScript support is not enabled",
                                                    "Warning: Digital signatures validation is not supported"))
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
    check("固定圖示可載入、沒有 action", "action" not in manifest and sorted(icons) == [16, 48, 48, 128], str(icons))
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
# __fail："write"／"close" 失敗一次；"always" 連寫回都失敗。
OPFS_PICKER = """() => {
  window.__alerts = [];
  window.__done = false;
  window.__removed = false;
  window.__fail = "";
  window.__picks = 0;
  window.alert = text => window.__alerts.push(text);
  const fail = at => {
    if (window.__fail !== at && window.__fail !== "always") return false;
    if (window.__fail === at) window.__fail = "";
    return true;
  };
  window.showSaveFilePicker = async options => {
    window.__picks++;
    const dir = await navigator.storage.getDirectory();
    const real = await dir.getFileHandle(window.__pick || options.suggestedName, { create: true });
    await (await real.createWritable()).close();
    // 回傳真 handle（存得進 IndexedDB），只換掉方法。
    const create = real.createWritable.bind(real);
    const drop = real.remove.bind(real);
    return Object.assign(real, {
      createWritable: async () => {
        if (window.__hold) { window.__held = true; await window.__hold; }  // 讓測試在加密途中改章
        const writable = await create();
        const write = writable.write.bind(writable);
        const close = writable.close.bind(writable);
        writable.write = async data => {
          if (fail("write")) throw new DOMException("disk full", "QuotaExceededError");
          await write(data);
        };
        writable.close = async () => {
          if (fail("close")) { await writable.abort(); throw new DOMException("disk full", "QuotaExceededError"); }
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

    page = prepare(pdf)
    restored("寫入失敗", click(page, pdf, fail="write"), pdf.name, original)
    restored("關閉寫入串流失敗", click(page, pdf, fail="close"), pdf.name, original)
    page.evaluate(BREAK_SAVE)
    restored("qpdf 失敗", click(page, pdf), pdf.name, original)
    page.evaluate(FIX_SAVE)
    data, alerts = click(page, pdf, fail="always")
    check("選到原檔後連寫回都失敗：不刪檔、如實告知可能是空的、標成未存",
          data == b"" and not page.evaluate("window.__removed") and len(alerts) == 1
          and pdf.name in alerts[0] and "寫不回去" in alerts[0] and page.evaluate(HAS_PROMPT), f"{alerts} 內容={data!r}"[:300])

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
    during("⌘S 之後寫回也失敗", "always", (True, True), saved_first=True)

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
    call, data = encrypt_click(page)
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
              message.args = message.args.map(a => a === "--print=full" ? "--print=none" : a);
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
              if (message.args.includes("--show-npages")) message.args.push(`--password=${pw}`);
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
    check("每次輸入：先問密碼、此時還沒開存檔視窗", page.evaluate("window.__calls.length") == 0)
    check("對話框顯示警語", "忘記就無法開啟" in page.inner_text("#pdfstampPromptWarning"))
    page.screenshot(path=SHOTS / "9-開啟密碼對話框.png")
    page.click("#pdfstampPromptOk")
    check("沒輸入密碼時擋下", "請輸入密碼" in page.inner_text("#pdfstampPromptError"))
    page.fill("#pdfstampPw1", "aaa")
    page.fill("#pdfstampPw2", "bbb")
    page.click("#pdfstampPromptOk")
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
  const parse = s => { const m = s.match(/[\\d.]+/g).map(Number); return { c: m.slice(0, 3), a: m.length > 3 ? m[3] : 1 }; };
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
    page.locator(".toolbarAddSignatureButtonContainer .deleteButton").first.click()
    page.wait_for_timeout(500)
    check("配額占滿後仍可刪除已存的章", not page.evaluate(STORED_SIGNATURES) and not errors, str(errors))
    page.evaluate("chrome.storage.local.remove('e2eFiller')")
    page.close()
    context.close()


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
    page.locator(".toolbarAddSignatureButtonContainer .deleteButton").first.click()
    page.wait_for_timeout(1000)
    page.remove_listener("dialog", answer)
    return seen


def old_packages():
    return [p for p in (HERE / "store-dist" / f"yinji-{v}.zip" for v in ("6.5.346.408", "6.5.349.600")) if p.is_file()]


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


def persist_tests(pw, work):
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
        delete_first(page, True)
        context.close()
        context = launch(pw, str(work / profile), str(fixed))
        page = open_pdf(context, pdf)
        count = signature_count(page)
        check(f"{label}：刪光後不從舊值復活、舊值保留",
              count == 0 and page.evaluate("!!localStorage.getItem('pdfjs.signature')"), str(count))
        context.close()

    def t2():
        check("T2 兩個舊版上架包都在 store-dist/", len(old_packages()) == 2, str([p.name for p in old_packages()]))
        for package in old_packages():
            upgrade(package)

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
        with options.expect_download() as download:
            options.click("#yinji-sig-export")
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
        count = signature_count(frame)
        entries = frame.evaluate(f"chrome.storage.local.get('{STORE_KEY}').then(v => v.{STORE_KEY} ?? [])")
        check("嵌在網頁裡的檢視器先開：舊章照樣遷移、內容一致",
              count == 1 and entries == [list(item) for item in old.items()], f"{count} {len(entries)}")
        page.close()
        top = open_pdf(context, pdf)
        count = signature_count(top)
        check("之後最上層頁面看到同一份、不重複", count == 1 and len(stored(top)) == 1, str(count))
        top.close()
        server.shutdown()
        context.close()

    for test in (t1, t2, t2_seed, t3, t4, t5, t6, t7, lost, transfer, big_old, long_description, embedded):
        try:
            test()
        except Exception as reason:
            check(f"signature-persist {test.__name__} 執行中斷", False, str(reason).splitlines()[0][:300])
            for process in PROCESSES:
                process.stop()


def run_groups(pw, work, names):
    for name in names:
        if name == "cold_starts":
            timed(name, cold_starts, pw, work, COLD_STARTS)
        elif name == "language-mixed":
            timed(name, language_mixed_tests, pw, work)
        elif name.startswith("language-"):
            ui = next(ui for ui in UI_LANGUAGES if ui["code"] == name.split("-")[1])
            timed(name, language_tests, pw, work, ui)
        else:
            timed(name, GROUP_FUNCTIONS[name], pw, work)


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


def main(work):
    """循序跑完全部群組（--serial）。"""
    SHOTS.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        main_flow(pw, work)
        run_groups(pw, work, ["source", "encrypt", "overwrite", "ink", "cleanup", "update", "access", "menus", "signature-persist", "cold_starts", "language-en", "language-ja", "language-zh", "language-mixed"])
    print_timings()
    print(f"結果：{sum(results)}/{len(results)} PASS")
    return 0 if all(results) else 1


GROUP_FUNCTIONS = {
    "source": source_tests, "encrypt": encrypt_tests, "overwrite": overwrite_group, "ink": ink_tests,
    "cleanup": cleanup_tests, "update": update_tests, "access": file_access_tests,
    "menus": menu_tests, "signature-persist": persist_tests,
}
COLD_STARTS = 5  # 預設流程的冷啟動次數；--cold-starts N 可拉高（統計驗證用 40 以上）
# 互相獨立、各用自己的暫存設定檔與連接埠的群組；每組一個行程平行跑。耗時最長的排前面。
PARALLEL_GROUPS = [
    ["encrypt", "overwrite"], ["main"], ["cold_starts"], ["source"],
    ["signature-persist"],
    ["ink", "cleanup", "update", "access", "menus", "language-en", "language-ja", "language-zh", "language-mixed"],
]
if sys.platform == "win32":  # Windows（Edge）：5 個行程，各組耗時接近（encrypt 與 overwrite 拆開、source 與 overwrite 同一行程）
    PARALLEL_GROUPS = [
        ["encrypt"], ["main"], ["overwrite", "source"], ["cold_starts", "ink"],
        ["signature-persist"],
        ["cleanup", "update", "access", "menus", "language-en", "language-ja", "language-zh", "language-mixed"],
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
        tag = "+".join(names)[:12]
        lines = outputs[tag] = []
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
        output = "\n".join(outputs["+".join(names)[:12]])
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
        # 自帶 20 分鐘存活上限（SIGALRM），或被 gtimeout 送 SIGTERM 時，先收整組瀏覽器再離開
        def give_up(*_):  # 不靠例外一路往上收（playwright 卡住時會收不完），直接收整組瀏覽器後離開
            cleanup()
            os._exit(1)
        signal.signal(signal.SIGALRM, give_up)
        signal.signal(signal.SIGTERM, give_up)
        signal.alarm(1200)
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
        # 無參數：macOS、Windows 群組平行跑，Linux 循序；--parallel／--serial 強制其一；--groups a,b：只跑指定群組（平行模式的子行程用）；
        # 另保留 encrypt／source／access／ink 單獨跑的開發用法
        work = Path(temp).resolve()
        if rest[:1] == ["--groups"]:
            code = only_groups(work, rest[1].split(","))
        elif rest == ["--serial"] or (not rest and sys.platform.startswith("linux")):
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
