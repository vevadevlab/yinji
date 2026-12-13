// 「簽章 → 圖片」保留原圖顏色與透明背景：存 PNG，用圖片（stamp）編輯器放到頁面。

const MAX_SIDE = 1024; // 存在 localStorage，過大的圖先縮小。

function toImageData(bitmap) {
  const ratio = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * ratio);
  canvas.height = Math.round(bitmap.height * ratio);
  canvas
    .getContext("2d")
    .drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/png");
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
