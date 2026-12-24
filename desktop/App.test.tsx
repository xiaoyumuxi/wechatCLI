import { expect, open, test } from "nsh/test";

const screen = { width: 980, height: 740, platform: "macos" as const };

test("独立打开明确标记示例、离线索引入口和实时启动方式", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitUntil(() => app.enabled("id:generate"));
  expect(app.texts()).toContain("离线示例");
  expect(app.texts()).toContain("虚构数据 · 不调用 AI");
  expect(app.texts()).toContain("实时读取：运行 wechatcli digest（或交互菜单选 8）");
  expect(app.texts()).toContain("生成示例小报");
  expect(app.texts().includes("微信实时")).toBe(false);
  expect(app.texts().includes("刷新微信并生成小报")).toBe(false);
  expect(app.enabled("id:local")).toBe(true);
  expect(app.enabled("id:add")).toBe(true);
});

test("按群聊或私聊筛选，搜索不改变勾选", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitFor("id:chat-market");
  expect(app.texts()).toContain("已选 2 个会话");
  await app.press("id:filter-私聊");
  expect(app.shows("id:chat-market")).toBe(false);
  await app.press("id:chat-lin");
  await app.press("id:filter-全部");
  await app.type("id:search", "市集");
  expect(app.shows("id:chat-lin")).toBe(false);
  expect(app.texts()).toContain("已选 1 个会话");
  await app.press("id:clear");
  expect(app.enabled("id:generate")).toBe(false);
});

test("默认 200，拒绝超限原值，接受 5000 并切换协议", async () => {
  const app = await open("./App.tsx", screen);
  await app.press("id:settings");
  expect(app.value("id:limit")).toBe("200");
  expect(app.texts()).toContain("继续增量");
  for (const value of ["0", "5001", "50000"]) {
    await app.clear("id:limit");
    await app.type("id:limit", value);
    expect(app.value("id:limit")).toBe(value);
    await app.press("id:apply");
    expect(app.texts()).toContain("每次可总结 1 到 5000 条，请输入整数。");
  }
  await app.clear("id:limit");
  await app.type("id:limit", "5000");
  await app.press("id:provider");
  await app.press("text:Gemini");
  expect(app.value("id:model")).toBe("gemini-2.5-flash");
  expect(app.texts()).toContain("Gemini");
  await app.press("id:apply");
  await app.press("id:settings");
  expect(app.value("id:limit")).toBe("5000");
});

function pickerValue(app: { accessibility: (selector: string) => { value?: string | null; children?: { value?: string | null }[] } | null }, id: string) {
  const node = app.accessibility("id:" + id);
  return node?.value ?? node?.children?.find(child => child.value)?.value ?? "";
}

test("窄窗口自定义本地时间使用日期时间选择器，拒绝倒置区间，保留会话选择", async () => {
  const app = await open("./App.tsx", { ...screen, width: 820, height: 900 });
  await app.press("id:chat-lin");
  await app.press("id:settings");
  await app.press("id:hours");
  await app.press("text:自定义起止");
  expect(app.texts()).toContain("本地时间 · 含开始，不含结束");
  expect(app.layout("id:start")?.clipped).toBe(false);
  expect(app.layout("id:end")?.clipped).toBe(false);
  // 默认带出最近 24 小时，打开日历即可选；关闭弹层后保留原来的时分。
  await app.press("id:start");
  await app.press("label:2026-12-24");
  await app.press("label:2026-12-24");
  await app.wait(300);
  await app.press("id:end");
  await app.press("label:2026-12-21");
  await app.press("label:2026-12-21");
  await app.wait(300);
  expect(pickerValue(app, "start").startsWith("2026-12-24 ")).toBe(true);
  expect(pickerValue(app, "end").startsWith("2026-12-21 ")).toBe(true);
  await app.press("id:apply");
  expect(app.texts()).toContain("开始时间必须早于结束时间。");
  await app.press("id:end");
  await app.press("label:2026-12-25");
  await app.press("label:2026-12-25");
  await app.wait(300);
  const startText = pickerValue(app, "start");
  const endText = pickerValue(app, "end");
  expect(endText.startsWith("2026-12-25 ")).toBe(true);
  await app.press("id:apply");
  await app.waitUntil(() => app.enabled("id:generate"));
  expect(app.texts()).toContain(`${startText} 至 ${endText}（不含结束）`);
  expect(app.texts()).toContain("已选 1 个会话");
  await app.press("id:settings");
  expect(pickerValue(app, "start")).toBe(startText);
  expect(pickerValue(app, "end")).toBe(endText);
});

test("服务配置和 API 密钥保存在本机，重新打开设置仍在", async () => {
  const app = await open("./App.tsx", screen);
  await app.press("id:settings");
  expect(app.texts()).toContain("API 密钥 · 保存在本机");
  await app.type("id:api-key", "test-key-not-real");
  await app.press("id:apply");
  expect(app.texts()).toContain("设置已保存。服务配置和密钥已保存在本机。");
  await app.press("id:settings");
  expect(app.value("id:api-key")).toBe("test-key-not-real");
});

test("离线示例经 Python 排版，一会话一张，没有增量不重做", async () => {
  const app = await open("./App.tsx", screen);
  await app.press("id:generate");
  await app.waitUntil(() => app.enabled("id:generate"), { timeout: 10000 });
  expect(app.texts()).toContain("已生成 2 张");
  expect(app.shows("id:poster")).toBe(true);
  expect(app.texts()).toContain("1 / 2");
  await app.press("id:next");
  expect(app.texts()).toContain("2 / 2");
  expect(app.texts()).toContain("已生成 · 8 条");
  await app.press("id:generate");
  expect(app.texts()).toContain("2 个无新增");
  expect(app.shows("id:poster")).toBe(true);
});
