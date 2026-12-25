import { expect, open, test } from "nsh/test";

const screen = { width: 980, height: 740, platform: "macos" as const };

test("独立打开明确标记示例、离线索引入口和实时启动方式", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitUntil(() => app.enabled("id:generate"));
  expect(app.texts()).toContain("离线示例");
  expect(app.texts().some(t => t.includes("示例数据") && t.includes("不调用 AI"))).toBe(true);
  expect(app.texts()).toContain("未连接微信");
  await app.press("id:help");
  expect(app.texts().some(t => t.includes("wechatcli digest"))).toBe(true);
  expect(app.texts()).toContain("生成示例小报");
  expect(app.texts().includes("微信实时")).toBe(false);
  expect(app.texts().includes("刷新微信并生成小报")).toBe(false);
  expect(app.enabled("id:local")).toBe(true);
  expect(app.enabled("id:add")).toBe(true);
});

test("搜索无结果时给出清除搜索入口", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitFor("id:search");
  await app.type("id:search", "不存在");
  expect(app.texts()).toContain("没有匹配「不存在」的会话");
  expect(app.shows("id:clear-search")).toBe(true);
  await app.press("id:clear-search");
  expect(app.shows("id:chat-market")).toBe(true);
});

test("应用菜单快捷键开关设置、生成和翻页", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitUntil(() => app.enabled("id:generate"));
  await app.keyboard.press("mod+,");
  expect(app.texts()).toContain("总结设置");
  expect(app.shows("id:settings")).toBe(false);
  await app.keyboard.press("mod+,");
  expect(app.shows("id:settings")).toBe(true);
  await app.keyboard.press("mod+enter");
  await app.waitUntil(() => app.enabled("id:generate"), { timeout: 10000 });
  expect(app.texts()).toContain("1 / 2");
  await app.keyboard.press("mod+shift+c");
  await app.waitFor("text:已复制整张小报，可直接粘贴。");
  await app.keyboard.press("mod+right");
  await app.waitUntil(() => app.texts().includes("2 / 2"), { timeout: 5000 });
  await app.keyboard.press("mod+left");
  await app.waitUntil(() => app.texts().includes("1 / 2"), { timeout: 5000 });
});

test("筛选带计数，范围摘要可点开设置且设置页只有一个退出", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitFor("id:chat-market");
  expect(app.texts()).toContain("全部 3");
  expect(app.texts()).toContain("已选 2");
  await app.press("id:range");
  expect(app.texts()).toContain("总结设置");
  expect(app.shows("id:settings")).toBe(false);
  expect(app.enabled("id:generate")).toBe(false);
  await app.press("id:cancel");
  expect(app.shows("id:settings")).toBe(true);
  expect(app.enabled("id:generate")).toBe(true);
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
  // 月初默认起止跨月，先把开始日期移到本月。已选日期只需点击一次。
  const month = pickerValue(app, "end").slice(0, 8);
  async function chooseDate(id: string, day: string) {
    const date = month + day;
    const initial = pickerValue(app, id);
    await app.press("id:" + id);
    if (!initial.startsWith(month)) await app.press("label:Next month");
    await app.press("label:" + date);
    if (!initial.startsWith(date)) await app.press("label:" + date);
    await app.wait(300);
    expect(pickerValue(app, id).startsWith(date + " ")).toBe(true);
  }
  await chooseDate("start", "24");
  await chooseDate("end", "21");
  await app.press("id:apply");
  expect(app.texts()).toContain("开始时间必须早于结束时间。");
  await chooseDate("end", "25");
  const startText = pickerValue(app, "start");
  const endText = pickerValue(app, "end");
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

test("筛选全选仅追加当前匹配，核对清除搜索，清空后可返回", async () => {
  const app = await open("./App.tsx", screen);
  await app.waitUntil(() => app.enabled("id:generate"));
  await app.press("id:chat-market");
  await app.type("id:search", "读书");
  await app.press("id:select-visible");
  expect(app.enabled("id:select-visible")).toBe(false);
  expect(app.texts()).toContain("林小满、城市读书会");
  await app.press("id:review");
  expect(app.value("id:search")).toBe("");
  expect(app.shows("id:chat-market")).toBe(false);
  expect(app.shows("id:chat-lin")).toBe(true);
  await app.press("id:clear");
  expect(app.texts()).toContain("还没有选择会话");
  await app.press("id:show-all");
  expect(app.shows("id:chat-market")).toBe(true);
});

test("宽窗口 Esc 退出设置并保留会话选择", async () => {
  const app = await open("./App.tsx", { ...screen, width: 1360, height: 900 });
  await app.waitUntil(() => app.enabled("id:generate"));
  await app.press("id:settings");
  expect(app.layout("id:apply")?.clipped).toBe(false);
  await app.keyboard.press("escape");
  expect(app.shows("id:apply")).toBe(false);
  expect(app.texts()).toContain("已选 2");
  expect(app.layout("id:generate")?.clipped).toBe(false);
});

test("最小窗口可调整范围，放大翻页后恢复会话栏", async () => {
  const app = await open("./App.tsx", { ...screen, width: 820, height: 620 });
  await app.waitUntil(() => app.enabled("id:generate"));
  expect(app.layout("id:generate")?.clipped).toBe(false);
  await app.press("id:range");
  expect(app.shows("id:provider")).toBe(false);
  await app.press("id:hours");
  await app.press("text:最近 3 天");
  await app.press("id:apply");
  await app.waitUntil(() => app.enabled("id:generate"));
  expect(app.texts()).toContain("最近 3 天");
  await app.press("id:generate");
  await app.waitUntil(() => app.enabled("id:generate"), { timeout: 10000 });
  expect(app.layout("id:copy-poster")?.clipped).toBe(false);
  expect(app.layout("id:save")?.clipped).toBe(false);
  await app.press("id:copy-poster");
  await app.waitFor("text:已复制整张小报，可直接粘贴。");
  const width = app.layout("id:poster")!.width;
  await app.press("id:zoom");
  expect(app.layout("id:poster")!.width > width).toBe(true);
  await app.press("id:next");
  expect(app.layout("id:poster")!.width > width).toBe(true);
  await app.press("id:zoom");
  expect(app.layout("id:poster")!.width).toBe(width);
  await app.press("id:review");
  expect(app.texts()).toContain("已选 2 个会话");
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
