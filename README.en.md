<p align="center"><img src="assets/icons/icon128.png" width="96" height="96" alt="Yinji icon"></p>

<h1 align="center">Yinji</h1>

<p align="center"><strong>Stamp, sign and encrypt PDFs, and straighten phone photos of paper into PDF pages. All on your own computer.</strong></p>

<p align="center"><a href="README.md">繁體中文</a> · English · <a href="https://yinji.veva.dev/">Website</a> · <a href="https://yinji.veva.dev/privacy">Privacy Policy</a></p>

Yinji (印記, "seal mark") is an extension for Chromium-based browsers such as Chrome, Edge and Helium. Open a PDF in the browser, put your company seal or signature on it, and save it straight back to the original file. When the file is going to someone else, the lock button, "Save encrypted", gives you an AES-256 encrypted copy that can be printed but not copied or edited. If someone sends you a phone photo of a paper document, Yinji straightens it into an A4 PDF page you can print or stamp. Deleting or reordering pages, covering personal data with a mosaic and making a large file smaller happen in the same viewer. No printing, stamping and scanning, and no uploading the file to a website. Free and open source (Apache-2.0).

> ### 💛 Support Yinji
>
> Yinji is free, has no ads, and all of its source is public. If it has saved you time and you would like to chip in, it would mean a great deal to us. It is entirely optional, and every feature works the same either way. Thank you.
>
> **[☕ Buy us a coffee on Ko-fi](https://ko-fi.com/vevadev)**

![The Yinji viewer showing a fictitious quotation with a sample company seal and a signature](assets/store/screenshot-en-1.png)

## Three steps

| 1. Stamp | 2. Save encrypted | 3. Recipients can view and print |
|---|---|---|
| Open a PDF in your browser, pick a seal or signature from the signature panel, then drag it into place and resize it. | Choose the lock button, "Save encrypted". The stamp is flattened into the page and becomes part of its content, and the file is saved with AES-256 encryption and `-Yinji` added to its name. | The new file can be printed, while PDF readers block copying and editing. "Document Properties" shows the encryption and each permission. |

## Photos and inserted pages

| Turn a photo into a PDF page | Insert it into a document |
|---|---|
| ![The photo panel: a phone photo of a fictitious document with its detected corners on the left, the straightened A4 page on the right](assets/store/screenshot-en-2.png) | ![A document after inserting a photo page, with both pages in the sidebar](assets/store/screenshot-en-3.png) |
| A phone photo of a document: find the four corners, straighten, remove shadows, get one A4 page. | With a PDF open, a photo or another PDF is inserted after the current page. |

## Mosaic and page organizing

| Mosaic | Organize pages |
|---|---|
| ![A fictitious quotation with the customer name and amounts boxed and covered by a gray mosaic, under the mosaic toolbar](assets/store/screenshot-en-4.png) | ![The "Manage pages" pane with pages 2 and 3 selected and the "Manage" menu open](assets/store/screenshot-en-5.png) |
| Box what you want to hide and save a new file in which every page is an image; the original is left unchanged. | Drag thumbnails to reorder; select pages to delete, copy, cut, paste or export them. |

## Why Yinji

**Your files stay on your computer.** Photo conversion, page organizing, mosaic, size reduction, stamping, flattening and encryption all run locally, and your PDFs and photos are never uploaded. No account, no telemetry, no ads; the extension connects to no server of ours or of any third party, and a PDF on the web is downloaded only from the site that hosts it. A contract or a quotation does not have to go to an online tool just to get a stamp on it.

**Stamps are flattened into the page when you save encrypted.** With "Save encrypted", the stamp is flattened into the page and becomes part of the page content, no longer an object that can be moved or deleted. A normal save back to the original (⌘S / Ctrl+S) does not flatten; the stamp stays an annotation object in the PDF.

**Verified before it is written.** After encrypting, Yinji reads the result back and checks the encryption method, the permissions, the page count and the passwords against your settings. The file is written only if every check passes.

**Your original is not lost when something fails.** If saving or encrypting fails part-way, Yinji writes the previous content back. If you picked a different file name, the empty file is deleted. If either of those cannot be done, Yinji tells you which file is affected.

**You can see the result.** Open any PDF and "Document Properties" shows whether it is encrypted, whether it needs an open password, its permissions, and whether it carries a digital signature.

**Open source that you can rebuild.** The viewer is Mozilla's open-source PDF.js and the encryption engine is the open-source qpdf. Both source versions are pinned and checked at build time, and the build then verifies the permission list, the absence of telemetry, and that JavaScript embedded in PDFs is switched off.

| The usual way | With Yinji |
|---|---|
| Print, stamp, scan, then send | Stamp in the browser and save back to the original file |
| Upload the file to an online stamping or encryption site | Everything runs locally; the file passes through no server |
| The recipient can still move the stamp or change the content | With "Save encrypted", the stamp is flattened and the copy is encrypted, print-only |
| Someone sends a skewed, shadowed phone photo of a document | Straighten it, remove shadows, and get an A4 PDF page to print or insert into the original document |
| Not sure what the encryption actually locked | "Document Properties" lists encryption, open password and permissions |

## Features

- **Three ways to sign**: type it, draw it, or use an image as a seal. Image seals keep their original colors and transparency and can be moved and resized; typed and drawn signatures are black. Save the ones you use often (up to 5; very large image seals are scaled down) and pick them again next time.
- **CJK text in notes and forms**: Chinese and Japanese text typed with the text tool or into form fields shows up in other readers after saving or encrypting (it is written as an image, so other apps cannot select it).
- **Grouped toolbar**: viewing, marking up and output, with a blue "Save" as the main button; in narrow windows, what does not fit moves to the Tools menu.
- **Save back to the original**: for a local PDF, ⌘S / Ctrl+S saves back to the original once you pick it in the system save dialog and confirm replacing it, and warns you if you saved somewhere else and the original is unchanged.
- **Encrypted save**: AES-256, printable, no copying or editing, stamps flattened, `-Yinji` added to the file name. The original is left alone unless you pick it in the save dialog and confirm replacing it.
- **Open password, three choices**: none (default; recipients just open the file), ask every time you save, or one fixed password.
- **Owner password (optional)**: used to lift the restrictions later. If you leave it empty, a random one is used each time and not kept.
- **Web and local PDFs**: both open in the same viewer.
- **Insert pages / Open**: the viewer toolbar button reads "Insert pages" when a document is open and "Open" when nothing is open, and accepts both photos and PDFs. A JPG, PNG or WebP photo becomes one PDF page (a new PDF, or inserted after the current page). A PDF is inserted in full after the current page (or simply opened); encrypted or unreadable PDFs are not inserted. For photos, the paper corners are detected automatically (drag them if wrong), you can rotate by 90°, "Remove shadows" is on by default (check colors and faint content), and the page is A4.
- **Organize pages**: drag thumbnails in the "Manage pages" sidebar to reorder; select pages to delete, copy, cut and paste them, or export the selected pages (downloaded as another PDF, without attachments). Saving a local PDF writes back to the original; saving a web PDF after changing pages downloads a copy.
- **Mosaic**: Hide ID numbers, phone numbers or account numbers before you share a PDF. It is not just a cover: the boxed content is not kept in the new file, and the mosaic pattern is not made from it. Box what to hide and save a new file. Every page of the document is redrawn as an image, and the new file carries none of the original text, fonts, annotations, forms, attachments, bookmarks or document properties. It is reopened and checked before writing; if the check fails, nothing is written. The original is not overwritten.
- **Reduce file size** (Tools menu): qpdf recompresses images as JPEG (quality 75, same resolution, text stays selectable), shows the size before and after and saves a new file. Nothing is written if it is not smaller.
- **Three interface languages**: Traditional Chinese, English and Japanese, following your browser's interface language.
- **Light and dark**: the options page is always light; the viewer follows the system by default and can be fixed to light or dark in the options.

### Please note

Yinji is clear about what it does and does not do:

- Permission locking is not secrecy. Without an open password (the default), anyone who has the file can open it. Set an open password if it must stay private.
- The copy and edit restrictions depend on PDF readers honoring them. Mainstream readers do, but this is not DRM.
- A password you type at save time is not stored. If you forget it, that file cannot be opened.
- Without an owner password, the restrictions on that encrypted file can never be lifted later; keep your unencrypted stamped original.
- One file at a time; a photo becomes one page. Automatic corner detection is not always right (drag the corners; it often misses paper on a white desk or overlapping sheets) and there is no text recognition (OCR). Convert iPhone HEIC photos to JPG first. Pages cannot be inserted into an encrypted PDF, nor can an encrypted PDF be inserted; inserting pages into a digitally signed PDF invalidates the signature (you are asked first).
- An inserted PDF keeps all its pages, but its attachments and embedded scripts are not carried over.
- After adding a mosaic, no text in the whole document can be selected or searched, and the file usually gets larger. Anything you have not boxed stays visible, so check every page. The notice that boxed text also appears elsewhere only compares extractable text: it misses scans, text inside images, different spellings, and boxed text shorter than 2 CJK characters or 3 letters or digits.
- Encrypted PDFs cannot take a mosaic or be reduced in size. If you also want encryption, add the mosaic or reduce the size first, then open the new file and use "Save encrypted". No mosaic file is written for content that cannot be redrawn as shown, such as pure XFA forms or password fields.
- Deleting or exporting only some pages removes all accessibility tags. Document properties, attachments (not in an exported file), form field values and some bookmark titles remain, and a font shared with a removed page still contains the characters that page used. Use Mosaic to hide personal data.
- After changing pages, XMP metadata is not kept. Right after deleting or cutting pages you can press "Undo" in the notice bar (selecting another page ends that chance). Reordering and pasting cannot be undone, and Ctrl+Z / ⌘Z does not apply to page actions. To discard changes, close the tab without saving.
- Size reduction is lossy and does not work on every file: 1-bit black-and-white scans and images in ICC and similar color spaces are not recompressed, text-only files usually cannot shrink, and there is no quality setting.
- Changing pages, adding a mosaic or reducing size invalidates a digital signature; you are told before the file is written. Exporting selected pages gives no separate warning; a signature in the exported file is not valid either.
- "Document Properties" only shows whether a digital signature is present; it does not check validity. A Yinji stamp is an image or handwriting, not a digital signature.
- If a page's content stream cannot be parsed, the PDF cannot be written after deleting pages or exporting only some of them.

## Install

**[Install from the Chrome Web Store](https://chromewebstore.google.com/detail/yinji-pdf-stamp-sign-encr/ngapdfbbpinjdlehcedhpdpaaladamdl)**

After installing, open Yinji's details and turn on "Allow access to file URLs" so it can open local PDFs.

Prefer to inspect or rebuild it yourself? Build it from source and load it (needs Linux or an environment with podman):

1. Get the source and run `./build.sh`. It produces `dist/`.
2. Open `chrome://extensions`, turn on "Developer mode", choose "Load unpacked" and select `dist/`.
3. In Yinji's details, turn on "Allow access to file URLs" (needed for local PDFs).

Requires a Chromium-based browser, version 103 or later.

## Using it

Open a local PDF → add a stamp → move and resize it → ⌘S / Ctrl+S (or the blue "Save" button) → pick the original file in the save dialog and confirm replacing it. To hand someone an encrypted copy, use "Save encrypted" in the toolbar.

- Signatures and seals are picked from a sheet that slides down from the toolbar: click one to place it; "Manage" shows the delete buttons; "Cancel" or Esc closes it.
- In narrow windows, functions that do not fit in the toolbar move to the Tools menu.
- The drop-down panels of the signature, highlight, text, draw and image tools close when you click elsewhere (you stay in that editing mode); click the tool button again to reopen.
- Saved stamps and signatures live only in this browser, are not synced to other browsers or computers, and are deleted if you remove the extension. If one cannot be written, you are told it was not saved; it is still placed on the page. Deleting a saved one asks for confirmation.
- Switching browser or computer: export under "Signature file" on the options page and import it on the other side. Importing only adds; it never overwrites or deletes, skips identical items and anything beyond 5, and tells you how many. The exported file contains your signature images and is not encrypted, so keep it as safe as your seal.
- If you allow the extension in incognito windows, they see the same list, and a signature saved there is kept.
- To confirm the encryption worked, open the output file and choose "Document Properties" from the Tools menu.
- The browser does not tell an extension where a local file lives. The first time you save back a PDF from a given folder, the save dialog opens in your default save folder (the desktop if none is set) and you pick the original's folder yourself. After writing, Yinji re-reads the original to confirm it changed; if it did not, you are told and the tab still counts as unsaved. Once a save-back is confirmed, ⌘S for other PDFs in that folder opens the dialog there.
- The browser empties the file at the moment you confirm replacing it. "Save encrypted" writes the previous content back right away and replaces it with the encrypted version only after comparison and encryption finish; ⌘S / Ctrl+S writes it back if saving fails. Keep the tab open until saving finishes.
- Options page (right-click the extension icon): default save folder, open-password mode, owner password, and PDF viewer preferences.

## Privacy and permissions

- Yinji collects and sends no data. No account, no telemetry, no ads, no remote code. The telemetry module of upstream PDF.js has been removed.
- JavaScript embedded in PDFs is always off and cannot be turned on; the sandbox that would run it is not shipped.
- A fixed open password and an owner password (both optional) are stored as plain text in this browser's local storage, readable only by the extension's own pages, and are not synced to other devices.
- Only four permissions are requested. The build checks the list and fails if anything else appears:

| Permission | Purpose |
|---|---|
| `declarativeNetRequestWithHostAccess` | Redirects PDF URLs to Yinji's viewer, and restores the original Referer when the viewer fetches that same PDF |
| `webRequest` | Reads the Referer of navigations so PDFs that require it can be fetched; this permission itself never blocks or modifies requests |
| `webNavigation` | Detects navigations to PDFs and navigation errors |
| `storage` | Keeps your stamps and signatures (`chrome.storage.local`) and the optional passwords on your device; viewer preferences follow your browser's sync setting |

Host access covers http, https and file, because a PDF can be on any website or on your disk and the domains cannot be listed in advance. See the [Privacy Policy](https://yinji.veva.dev/privacy) for the full text.

Paper documents: click the Yinji toolbar icon (under the puzzle-piece menu if it is not pinned; the "Open a photo or PDF" button on the options page works too) to open an empty viewer → "Open a photo or PDF" (or drop the file there) → drag the four corners if needed → "Create PDF" ("Insert after page" when a PDF is open) → stamp, sign, then save or save encrypted. The original image is only read into memory; it is not uploaded or stored. A PDF opened this way, or made from a photo, has no original location, so saving downloads a copy instead of writing back to a file (open the file directly in the browser if you want to save back).

## How encrypted save works

(If set to ask every time, the open password is asked first) → save dialog (file name `<original>-Yinji.pdf`) → PDF.js produces the document as shown (current page order, stamps and form values) → qpdf rewrites it as is and it is compared with the screen page by page (page count, size, text, annotations, rendering); a mismatch stops here → qpdf flattens the stamps and applies AES-256 (R6) encryption, allowing only printing and accessibility reading → read-back verification (R6 / AESv3, permission bits, page count, opens with the open password or an empty password and not by way of the owner password; with an open password set, also that it does not open without one) → written only if everything passes. All of it runs locally.

- Passwords are NFKC-normalized. The open password may not equal the owner password, because that would void the restrictions.
- The password dialog always comes before the save dialog, so the original is never left emptied while a dialog is waiting.
- The engine is qpdf 12.4.3 compiled to WebAssembly from pinned, signature-verified sources (`qpdf-build/`). Each call runs in a fresh Worker with a timeout, and the Worker silences the console because qpdf error messages echo arguments that include passwords.
- Failure messages carry a stage code and a short reason, for example `E4 exit-2-no-output`. They contain no passwords, file names or exception text. The full code table is in the [Chinese README](README.md).

## Building and testing

`./build.sh` fetches PDF.js v6.5.438 at a pinned commit, applies `patch.py`, builds inside a digest-pinned container, adds the qpdf engine after comparing it with `qpdf-build/EXPECTED.sha256`, and replaces `dist/` only if `patch.py --check-dist` passes. End-to-end tests are in `e2e.py` (Playwright); `check_encrypted.py` inspects the encrypted files the tests produce. Detailed build, upgrade and test instructions, and the list of known limitations, are in the [Chinese README](README.md).

## Issues and feedback

Found a problem or have an idea? Open an issue at [Issues](https://github.com/vevadevlab/yinji/issues) or write to yinji@veva.dev.

When reporting a failed save or encryption, include the code from the message (for example `E4 exit-2-no-output`) and your browser and operating system versions. The code contains no passwords, file names or document content, so it is safe to post. Please do not attach PDFs with confidential content.

## License

Yinji's own additions and modifications: Copyright 2026 VEVA DEV, Apache License 2.0 (`LICENSE`, `NOTICE`). Changes made to upstream PDF.js are described in `NOTICE-MODIFICATIONS.txt`. PDF.js (Apache-2.0), qpdf (Apache-2.0), the compiler toolchain and other third-party components keep their own licenses; the full list is in `THIRD_PARTY_NOTICES` and the license texts are in `vendor/licenses/`.

## 💛 Thank you for using Yinji

Yinji is built and maintained by VEVA DEV and offered for free. If it helps your work and you would like to support it, it would mean a great deal to us and keeps us motivated to improve it. It is entirely optional and every feature works the same either way. Reporting a problem or telling someone who could use it helps just as much.

**[☕ Buy us a coffee on Ko-fi](https://ko-fi.com/vevadev)**
