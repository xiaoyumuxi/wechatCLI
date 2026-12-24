import { Buffer } from "buffer";
import { FileDialog } from "nsh/desktop";
import { readFile, stat } from "fs/promises";

export const maxScreenshots = 3;
const maxBytes = 2 * 1024 * 1024;
const png = [137, 80, 78, 71, 13, 10, 26, 10];

export function encodeScreenshot(bytes: Uint8Array) {
  if (bytes.length > maxBytes) throw new Error("每张截图不能超过 2 MiB。");
  const jpeg = bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255;
  if (!jpeg && !png.every((value, i) => bytes[i] === value)) throw new Error("请选择 PNG 或 JPEG 截图。");
  return Buffer.from(bytes).toString("base64");
}

export async function pickScreenshot() {
  // Picker.pickFiles 会在文件超限时记录文件名；改用对话框临时授权并先查大小。
  const path = await FileDialog.openFile({ title: "添加本次参考截图",
    filters: [{ name: "PNG / JPEG", extensions: ["png", "jpg", "jpeg"] }] });
  if (!path) return null;
  const info = await stat(path);
  if (info.size > maxBytes) throw new Error("截图不可用。");
  return encodeScreenshot(await readFile(path));
}
