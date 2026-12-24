import { expect, open, test } from "nsh/test";
import { defaults, example, generationBody } from "./client";
import { encodeScreenshot } from "./screenshots";
import { writeRequest } from "./upstream";

const account = { id: "synthetic", path: ":synthetic:", name: "合成" };
const png = [137, 80, 78, 71, 13, 10, 26, 10];

function rejects(fn: () => unknown) {
  try { fn(); return false; } catch { return true; }
}

test("NSH 选择器直接读取合成字节并拒绝超限文件", async () => {
  let size = 3, reads = 0;
  const app = await open("./fixtures/PickerProbe.tsx", { platform: "macos", modules: {
    "nsh/desktop": { "FileDialog.openFile": () => "synthetic.jpg" },
    "fs/promises": { stat: () => ({ size }), readFile: () => { reads++; return [255, 216, 255]; } },
  } });
  await app.press("id:pick");
  await app.waitFor("text:通过");
  size = 2 * 1024 * 1024 + 1;
  await app.press("id:pick");
  await app.waitFor("text:拒绝");
  expect(reads).toBe(1);
});

test("单选示例也不能添加截图", async () => {
  const app = await open("./App.tsx", { width: 980, height: 740, platform: "macos" });
  await app.waitFor("id:chat-market");
  await app.press("id:chat-market");
  expect(app.shows("id:add-screenshot")).toBe(false);
});

test("截图仅以裸 base64 进入真实生成请求顶层", () => {
  const image = encodeScreenshot(new Uint8Array(png));
  expect(image).toBe("iVBORw0KGgo=");
  expect(encodeScreenshot(new Uint8Array([255, 216, 255]))).toBe("/9j/");
  expect(rejects(() => encodeScreenshot(new Uint8Array([1, 2, 3])))).toBe(true);
  const plain = generationBody(account, "chat", defaults, "", 1);
  expect("attachments" in plain || "images_confirmed" in plain).toBe(false);
  const body = generationBody(account, "chat", defaults, "", 1, [image]);
  expect(JSON.stringify(body)).toBe(JSON.stringify({ ...plain, attachments: [image], images_confirmed: true }));
  expect(rejects(() => generationBody(example, "market", defaults, "", 1, [image]))).toBe(true);
  expect(rejects(() => generationBody(account, "chat", defaults, "", 1, Array(4).fill(image)))).toBe(true);
});

test("三张 2 MiB 的合成负载分块写入，背压不丢块、不重复、不拆代理对", async () => {
  const bytes = new Uint8Array(2 * 1024 * 1024 + 1);
  bytes.set(png);
  expect(rejects(() => encodeScreenshot(bytes))).toBe(true);
  const image = encodeScreenshot(bytes.subarray(0, -1));
  const body = generationBody(account, "chat", defaults, "", 1, [image, image, image]);
  const text = " ".repeat(128 * 1024 - 1) + "😀" + JSON.stringify(body) + "\n";
  let blocked = false, ended = false;
  const chunks: string[] = [];
  await writeRequest({ write(chunk) {
    if (chunks.length === 2 && !blocked) { blocked = true; throw { code: "ERR_NSH_QUOTA_EXCEEDED" }; }
    chunks.push(chunk);
  }, end() { ended = true; } }, text);
  expect(blocked && ended && chunks.join("") === text).toBe(true);
  expect(chunks.every(c => c.length <= 128 * 1024 && !/[\uD800-\uDBFF]$/.test(c))).toBe(true);
});
