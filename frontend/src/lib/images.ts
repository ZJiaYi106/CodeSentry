const MB = 1024 * 1024;
export const imageTypes = ["image/png", "image/jpeg", "image/webp"];

export function pastedImages(data: DataTransfer): File[] {
  // Safari may expose files without usable items. Never add both representations.
  const files = Array.from(data.files || []).filter(file => file.type.startsWith("image/"));
  if (files.length) return files;
  return Array.from(data.items || [])
    .filter(item => item.kind === "file" && item.type.startsWith("image/"))
    .map(item => item.getAsFile()).filter((file): file is File => !!file);
}

export function imageError(files: File[]) {
  if (files.length > 4) return "每次最多发送 4 张图片";
  if (files.some(file => !imageTypes.includes(file.type))) return "仅支持 PNG、JPEG 和 WebP 静态图片";
  if (files.some(file => !file.size || file.size > 5 * MB)) return "图片不能为空，单张不能超过 5 MB";
  if (files.reduce((sum, file) => sum + file.size, 0) > 12 * MB) return "图片合计不能超过 12 MB";
  return "";
}

export async function readImage(file: File) {
  const url = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reader.onabort = () => reject(new Error("图片读取失败，请重新粘贴"));
    reader.readAsDataURL(file);
  });
  const preview = new Image();
  preview.src = url;
  try { await preview.decode(); }
  catch { throw new Error("无法识别这张图片，请换一张重试"); }
  const { naturalWidth: w, naturalHeight: h } = preview;
  if (Math.max(w, h) > 8192 || w * h > 24_000_000) throw new Error("图片分辨率过大，请裁剪后重试");
  return url;
}
