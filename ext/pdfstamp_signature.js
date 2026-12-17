// 「簽章 → 圖片」保留原圖顏色與透明背景：存 PNG，用圖片（stamp）編輯器放到頁面。

import { MAX_LENGTH } from "./pdfstamp_signature_storage.js";

const MAX_SIDE = 1024; // 存進已存清單的圖，過大的先縮小（chrome.storage.local 配額 10MB，要放得下 5 枚）。

function toImageData(bitmap) {
  const canvas = document.createElement("canvas");
  let ratio = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  for (;;) {
    canvas.width = Math.max(1, Math.round(bitmap.width * ratio));
    canvas.height = Math.max(1, Math.round(bitmap.height * ratio));
    canvas
      .getContext("2d")
      .drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL("image/png");
    if (url.length <= MAX_LENGTH) {
      return url;
    }
    // 長度大致與像素數成正比；多縮一點，避免反覆重試。
    ratio *= Math.sqrt(MAX_LENGTH / url.length) * 0.95;
  }
}

function showImage(svg, imageData, svgFactory) {
  const image = svgFactory.createElement("image");
  image.setAttribute("href", imageData);
  image.setAttribute("width", 1);
  image.setAttribute("height", 1);
  svg.setAttribute("viewBox", "0 0 1 1");
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  svg.style.background = "white"; // 深色主題下深色墨跡才看得到。
  svg.append(image);
  return image;
}

export { showImage, toImageData };
