import { Buffer } from "buffer";
import { writeFile } from "fs/promises";
import { FileDialog } from "nsh/desktop";
import { maxScreenshots } from "./screenshots";
import { linked, request, type SummaryProgress } from "./upstream";
export { linked };

export type Account = { id: string; name: string; path: string };
export type Chat = {
  id: string; name: string; group: boolean;
  last: number; generated: number; through: number;
};
export type Report = {
  png: string; width: number; height: number; count: number; generated: number; through: number;
};
export type Result = { status: "created" | "empty"; more: boolean; report: Report | null; updated?: string };
export type Provider = "openai" | "anthropic" | "gemini";
export type SummaryRange =
  | { mode: "incremental" | "recent"; hours: number }
  | { mode: "custom"; hours: 24; start: number; end: number };
export type Settings = SummaryRange & {
  provider: Provider; base_url: string; model: string; limit: number;
  // 切换到回顾模式时，保留旧版增量的首次范围（包括从最早开始的 0）。
  firstHours?: number;
};
export const protocols = {
  openai: { title: "OpenAI 兼容", base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  anthropic: { title: "Anthropic", base_url: "https://api.anthropic.com/v1", model: "claude-sonnet-4-6" },
  gemini: { title: "Gemini", base_url: "https://generativelanguage.googleapis.com/v1beta", model: "gemini-2.5-flash" },
};
export const defaults: Settings = {
  provider: "openai", base_url: protocols.openai.base_url, model: protocols.openai.model, limit: 200,
  mode: "incremental", hours: 24,
};
export function restoreSettings(saved: Settings | (Omit<Settings, "mode"> & { mode?: undefined })): Settings {
  // 旧版没有 mode，hours 只决定第一次增量从哪里开始。
  return saved.mode ? saved : { ...saved, mode: "incremental", hours: saved.hours ?? 24 };
}
export function rangeFields(s: SummaryRange): SummaryRange {
  if (s.mode === "custom") return { mode: s.mode, hours: 24, start: s.start, end: s.end };
  return { mode: s.mode, hours: s.hours };
}
export const example: Account = { id: ":demo:", name: "示例账号", path: ":demo:" };

// 示例只走本机排版。预置内容和真实消息源、模型配置完全隔离。
const examples = [
  { id: "market", name: "周末市集筹备组", group: true, count: 36,
    overview: ["周六市集的 18 个摊位全搬进候车厅。", "客人从东门领卡，到尽头盖章；咖啡摊移到侧窗，两支队伍就不用挤在拐角了。"],
    topics: [
      { title: "阵雨来了，摊位往哪儿摆？", focus: "预报只有半小时阵雨，大家起初想把纸品摊单独挪进厅。",
        views: [
          { name: "小禾", text: "担心纸品一受潮就没法卖，建议提前把纸品摊搬进候车厅。" },
          { name: "阿川", text: "记得上次厅里三个摊位几乎没人逛，担心只搬纸品摊会让客人错过它们。" },
          { name: "陶陶", text: "算过厅里能摆两排，每排九张桌子，还能留出两米宽的过道。" },
          { name: "小禾", text: "赞成一起进厅，但担心从东门进来的客人看不到右边那排。" },
        ], conclusion: "18 个摊位全部进厅，新的问题是怎么让两排都有人逛。" },
      { title: "盖章台放在入口还是尽头？", focus: "东门正对左排，右排被售票亭挡住了。",
        views: [
          { name: "阿川", text: "建议把盖章台放在右排尽头，让客人沿左排逛进去，盖完章从右排绕回来。" },
          { name: "果子", text: "担心站在门口看不到盖章台，有人逛到一半就折返。" },
          { name: "阿川", text: "提议在入口发集章卡，背面印上两排摊位和盖章台的位置。" },
        ], conclusion: "东门领卡，尽头盖章，沿右排返回。" },
      { title: "盖章和买咖啡会排到一起吗？", focus: "原定的咖啡摊就在盖章台旁，两支队伍容易堵住拐角。",
        views: [
          { name: "老麦", text: "建议把咖啡摊移到侧窗，那里有插座，排队的人也能靠墙站。" },
          { name: "陶陶", text: "担心窗边只有一个插座，两台咖啡机一起开会跳闸。" },
          { name: "老麦", text: "觉得一台就够，上周高峰时有一半人点的是不用咖啡机的冷萃。" },
        ], conclusion: "咖啡摊移到侧窗，只开一台机器，盖章台旁的拐角留给行人。" },
    ] },
  { id: "lin", name: "林小满", group: false, count: 8,
    overview: ["海报定了米白底和深蓝标题，今晚交印刷稿。"],
    topics: [
      { title: "让报名入口更好找", focus: "手机上看样稿时，二维码和树影叠在了一起。",
        views: [
          { name: "林小满", text: "喜欢树影的效果，想保留插画，把二维码挪到右下角。" },
          { name: "南风", text: "觉得右下角的留白够大，放下二维码后还能写上报名截止日期。" },
        ], conclusion: "保留插画，二维码移到右下角并加白边。" },
      { title: "缩印后还能扫出来吗？", focus: "同一张海报还要缩印成小卡片，二维码可能太小。",
        views: [
          { name: "南风", text: "发现按海报比例缩小后，卡片上的二维码只剩一厘米宽。" },
          { name: "林小满", text: "试扫时得来回找角度，建议把截止日期移到左边，给二维码留两厘米。" },
          { name: "南风", text: "改完用两部手机试过，都能直接扫到报名页，插画也没被挡住。" },
        ], conclusion: "卡片版的二维码单独放大到两厘米，截止日期放在左侧。" },
    ] },
  { id: "book", name: "城市读书会", group: true, count: 15,
    overview: ["周日两点在二楼阅读区碰面，聊完书再沿河散步。"],
    topics: [
      { title: "从一张街景照片聊起", focus: "怎样让没读完书的新朋友也能接上话？",
        views: [
          { name: "木棉", text: "各带一张常走的街角照片，讲讲第一次留意它的那天。" },
          { name: "石头", text: "我选了书里写修鞋铺的两页，可以印几份现场读。" },
        ], conclusion: "先读选段再分享照片，不用提前准备发言稿。" },
      { title: "散步选长线还是短线", focus: "从图书馆到老桥往返将近一小时。",
        views: [
          { name: "青柚", text: "四点要接孩子，走到河埠头折返就来得及。" },
          { name: "木棉", text: "河埠头旁边就是公交站，想继续走的可以去看老桥。" },
        ], conclusion: "三点出发，河埠头合影后自由选择是否继续。" },
    ] },
];
export function sampleChats(): Chat[] {
  return examples.map(({ id, name, group }) => ({ id, name, group, last: 0, through: 0, generated: 0 }));
}

type AccountList = { accounts: Account[]; missing: number };
export function accounts(paths: string[]) {
  return request<AccountList>({ op: "accounts", paths });
}
export function liveAccounts() {
  return request<AccountList>({ op: "live_accounts" });
}
export function chats(a: Account, range: SummaryRange) {
  return request<{ chats: Chat[]; updated: string }>({ op: "chats", path: a.path, account: a.id, ...rangeFields(range) });
}
export function latest(a: Account, chat: string, range: SummaryRange) {
  return request<{ report: Report | null }>({ op: "report", path: a.path, account: a.id, chat, ...rangeFields(range) });
}
export function generationBody(a: Account, chat: string, cfg: Settings, key: string, now: number, attachments: string[] = []) {
  if (attachments.length > maxScreenshots || (attachments.length && a.id === example.id)) throw new Error("不能添加这些截图。");
  const { provider, model, base_url, limit } = cfg;
  const req = { op: "generate", path: a.path, account: a.id, chat, limit, ...rangeFields(cfg),
    ...(cfg.mode === "recent" ? { end: now + 1 } : {}) };
  if (a.id === example.id) {
    const { id, ...sample } = examples.find(s => s.id === chat)!;
    return { ...req, sample };
  }
  return { ...req, config: { provider, model, base_url, api_key: key },
    ...(attachments.length ? { attachments, images_confirmed: true } : {}) };
}

export async function generate(a: Account, chat: string, cfg: Settings, key: string, now: number,
                               attachments: string[], progress: (value: SummaryProgress) => void) {
  const body = generationBody(a, chat, cfg, key, now, attachments);
  const result = await request<Result & { images_sent?: number }>(body, progress);
  const count = attachments.length;
  if (count && result.status === "created" && result.images_sent !== count) {
    throw new Error("未确认截图已送入总结，请更新小报服务。");
  }
  return result;
}

export async function exportPng(name: string, report: Report) {
  const file = await FileDialog.saveFile({ title: "另存小报", filters: [{ name: "PNG 图片", extensions: ["png"] }],
    fileName: name.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").slice(0, 64) + "-" + report.generated + ".png" });
  if (!file) return false;
  await writeFile(file, Buffer.from(report.png, "base64"));
  return true;
}
