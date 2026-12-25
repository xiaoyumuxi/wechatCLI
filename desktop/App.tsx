/**
 * 对话小报桌面端主界面（NSH 0.11.0 TSX）。
 * 遵循「素笺·墨韵」Editorial Paper & Ink 视觉规范，保持实时/离线读取契约、独立游标、本机密钥持久化与手动参考截图流程。
 */
import { batch, Clipboard, computed, effect, Image, keymap, List, mount, Scroll, signal, Storage, Text, View, type InputRef } from "nsh";
import { Button, Checkbox, Dialog, Input, Progress } from "nsh/base";
import { FileDialog, Menu, Window } from "nsh/desktop";
import { Options, Pick, rangeTitle } from "./Controls";
import {
  accounts, chats, defaults, example, exportPng, generate, latest, linked, liveAccounts, protocols,
  rangeFields, restoreSettings, sampleChats, type Account, type Chat, type Report, type Result, type Settings,
} from "./client";
import { maxScreenshots, pickScreenshot } from "./screenshots";
import {
  colors, continuousCurve, focusRing, layout, modeBadgePalette, shadows, tabularNums, toastPalette, ui,
  type NoticeTone,
} from "./theme";
import { RequestTooLarge } from "./upstream";
import calendarIcon from "./icons/calendar.svg";
import checkIcon from "./icons/check.svg";
import chevronLeft from "./icons/chevron-left.svg";
import chevronRight from "./icons/chevron-right.svg";
import closeIcon from "./icons/close.svg";
import downloadIcon from "./icons/download.svg";
import emptySearch from "./icons/empty-search.svg";
import folderIcon from "./icons/folder.svg";
import groupIcon from "./icons/group.svg";
import imageIcon from "./icons/image.svg";
import mark from "./icons/mark.svg";
import pages from "./icons/pages.svg";
import personIcon from "./icons/person.svg";
import refreshIcon from "./icons/refresh.svg";
import searchIcon from "./icons/search.svg";
import settingsIcon from "./icons/settings.svg";
import sparkIcon from "./icons/spark.svg";
import zoomIn from "./icons/zoom-in.svg";
import zoomOut from "./icons/zoom-out.svg";

type Outcome = { id: string; name: string; note: string; failed?: boolean; withImages?: boolean };
const filters = ["全部", "群聊", "私聊", "已选"];

function when(at: number) {
  const d = new Date(at * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function recent(at: number) {
  const d = new Date(at * 1000), now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (d.toDateString() === now.toDateString()) return `今天 ${hm}`;
  if (d.getFullYear() === now.getFullYear()) return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${hm}`;
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${hm}`;
}
function message(e: unknown) { return e instanceof Error ? e.message : "操作失败，请重试。"; }

function PosterSkeleton(p: { label: string; progress?: number }) {
  return (
    <View testID="loading-skeleton" class="flex-1 items-center justify-center px-6 py-8">
      <View class="w-full max-w-[540px] gap-5 rounded-[12px] border border-[#E3DFD7] bg-[#FCFBF8] p-7"
        style={{ boxShadow: shadows.poster, ...continuousCurve }}>
        <View class="h-1.5 w-full flex-row overflow-hidden rounded-full bg-[#EBF1F8]">
          <View class="flex-1 bg-[#284B7A]" />
          <View class="w-16 bg-[#C47B50]" />
        </View>
        <View class="gap-2">
          <Text class="text-[14px] font-semibold text-[#181B22]" style={tabularNums}>{p.label}</Text>
          <Progress
            value={p.progress}
            indeterminate={p.progress === undefined}
            accessibilityLabel={p.label}
            trackClass="h-1.5 w-full overflow-hidden rounded-full bg-[#EBF1F8]"
            indicatorClass={p.progress === undefined ? "h-full w-2/5 rounded-full bg-[#284B7A]" : "h-full rounded-full bg-[#284B7A]"}
          />
        </View>
        <View class="gap-2.5 pt-1">
          <View class="h-5 w-2/5 rounded-[6px] bg-[#E3DFD7]" />
          <View class="h-3 w-1/3 rounded-[4px] bg-[#EFECE6]" />
        </View>
        <View class="gap-2.5 rounded-[10px] bg-[#EBF1F8] p-4">
          <View class="h-3.5 w-4/5 rounded-[4px] bg-[#C6D6E8]" />
          <View class="h-3.5 w-3/5 rounded-[4px] bg-[#C6D6E8]" />
        </View>
        <View class="gap-4">
          <View class="flex-row gap-3">
            <View class="w-[3px] rounded-full bg-[#C6D6E8]" />
            <View class="flex-1 gap-2">
              <View class="h-3.5 w-3/5 rounded-[4px] bg-[#E3DFD7]" />
              <View class="h-3 w-full rounded-[4px] bg-[#EFECE6]" />
              <View class="h-3 w-5/6 rounded-[4px] bg-[#EFECE6]" />
            </View>
          </View>
          <View class="flex-row gap-3">
            <View class="w-[3px] rounded-full bg-[#C6D6E8]" />
            <View class="flex-1 gap-2">
              <View class="h-3.5 w-1/2 rounded-[4px] bg-[#E3DFD7]" />
              <View class="h-3 w-11/12 rounded-[4px] bg-[#EFECE6]" />
            </View>
          </View>
        </View>
      </View>
    </View>
  );
}

function ConfirmRow(p: { label: string; value: string; muted?: boolean; numeric?: boolean }) {
  return (
    <View class="flex-row items-start justify-between gap-4">
      <Text class="shrink-0 text-[12px] font-medium text-[#5E6575]">{p.label}</Text>
      <Text class={p.muted ? "flex-1 truncate text-right text-[12px] text-[#5E6575]" : "flex-1 truncate text-right text-[13px] font-medium text-[#181B22]"}
        style={p.numeric ? tabularNums : undefined}>{p.value}</Text>
    </View>
  );
}

function Desk() {
  // 实时入口从空状态开始，恢复偏好和读取账号期间也不挂载示例。
  const choices = signal<Account[]>(linked ? [] : [example]);
  const account = signal<Account | null>(linked ? null : example);
  const demo = () => !linked && account()?.id === example.id;
  const rows = signal<Chat[]>(linked ? [] : sampleChats());
  const selected = signal<string[]>(linked ? [] : ["market", "lin"]);
  const screenshots = signal<string[]>([]);
  const canAttach = () => !!account() && !demo() && selected().length === 1 && rows().some(c => c.id === selected()[0]);
  function setSelection(ids: string[]) {
    consent = "";
    screenshots.set([]);
    selected.set(ids);
  }
  async function addScreenshot() {
    if (locked() || editing() || !canAttach() || screenshots().length >= maxScreenshots) return;
    busy.set("选择截图…");
    try {
      const image = await pickScreenshot();
      if (image) {
        screenshots.update(list => [...list, image]);
        consent = ""; notice.set("");
      }
    } catch { say("截图未添加。请选择不超过 2 MiB 的 PNG 或 JPEG。", "error"); }
    finally { busy.set(""); }
  }

  const term = signal("");
  const filter = signal("全部");
  const stamp = signal("");
  const editing = signal(false);
  const rangeOnly = signal(false);
  const confirm = signal(false);
  const busy = signal(linked ? "连接微信…" : "恢复设置…");
  const progress = signal<number | undefined>(undefined);
  const generating = signal(false);
  const notice = signal("");
  const tone = signal<NoticeTone>("info");
  const help = signal(false);
  const zoom = signal(false);
  const config = signal<Settings>(defaults);
  const key = signal("");
  const results = signal<Outcome[]>([]);
  const current = signal(0);
  const poster = signal<Report | null>(null);
  const active = () => results()[current()];
  const exampleReports = new Map<string, Report>();
  let paths: string[] = [];
  let offlineAccount = example.id;
  let preferredLive = "";
  let consent = "";
  let searchInput: InputRef | null = null;

  const visible = computed(() => {
    const q = term().trim().toLowerCase();
    const pickedSet = new Set(selected());
    const mode = filter();
    return rows().filter(c => (mode === "全部" || (mode === "已选" ? pickedSet.has(c.id) : c.group === (mode === "群聊")))
      && (!q || c.name.toLowerCase().includes(q) || c.id.toLowerCase().includes(q)));
  });
  const remaining = computed(() => {
    const chosen = new Set(selected());
    return visible().filter(c => !chosen.has(c.id)).map(c => c.id);
  });
  function selectVisible() {
    if (locked() || editing() || !remaining().length) return;
    setSelection([...selected(), ...remaining()]);
  }
  function reviewSelection() {
    batch(() => { term.set(""); filter.set(selected().length ? "已选" : "全部"); });
  }
  const picked = (id: string) => selected().includes(id);
  const locked = () => !!busy() || confirm();
  const rangeKey = (s: Settings) => JSON.stringify(rangeFields(s));
  const exampleKey = (id: string) => `${rangeKey(config())}:${id}`;
  const describe = (c: Chat) => c.generated ? `已总结至 ${when(c.through)}`
    : c.last ? `${c.group ? "群聊" : "私聊"} · ${recent(c.last)}` : c.group ? "群聊 · 首次总结" : "私聊 · 首次总结";
  const countFor = (mode: string) => mode === "全部" ? rows().length
    : mode === "群聊" ? rows().filter(c => c.group).length
    : mode === "私聊" ? rows().filter(c => !c.group).length : selected().length;
  function say(text: string, next: NoticeTone = "info") { notice.set(text); tone.set(next); }
  function openSettings() { editSettings(false); }
  function editSettings(onlyRange: boolean) {
    if (locked()) return;
    rangeOnly.set(onlyRange); notice.set(""); help.set(false); editing.set(true);
  }

  function resetPreview() {
    poster.set(null); results.set([]); current.set(0); confirm.set(false); zoom.set(false);
  }
  function remember() {
    // 服务配置与 API 密钥保存在本机应用数据，方便下次直接使用；不保存选中的会话或消息。
    const pref = { settings: config(), apiKey: key(), paths, account: offlineAccount, preferredLive };
    Storage.setItem("desk.v1", JSON.stringify(pref)).catch(() => say("本机无法保存偏好，当前设置仍有效。"));
  }
  async function readChats(a: Account) {
    if (!demo()) return chats(a, config());
    const list = sampleChats().map(c => {
      const report = exampleReports.get(exampleKey(c.id));
      return report ? { ...c, generated: report.generated, through: report.through } : c;
    });
    return { chats: list, updated: "" };
  }
  async function activate(a: Account) {
    busy.set("读取会话…");
    batch(() => {
      account.set(a); rows.set([]); stamp.set(""); setSelection([]);
      term.set(""); filter.set("全部"); notice.set(""); zoom.set(false);
      resetPreview(); exampleReports.clear(); consent = "";
    });
    try {
      const next = await readChats(a);
      rows.set(next.chats); stamp.set(next.updated);
      if (demo()) selected.set(["market", "lin"]);
      if (linked) preferredLive = a.id;
      else offlineAccount = a.id;
      remember();
    } catch (e) { say(`读取会话失败：${message(e)}`, "error"); }
    finally { busy.set(""); }
  }
  async function connect() {
    busy.set("连接微信…");
    try {
      const data = await liveAccounts();
      const list = data.accounts.filter(a => a.id.startsWith("wechat:") && a.path === ":wechat:");
      choices.set(list);
      if (!list.length) {
        say("没有在线的微信账号，请确认微信已登录后重试。", "error"); return;
      }
      await activate(list.find(a => a.id === preferredLive) || list[0]);
    } catch (e) { say(`微信连接失败：${message(e)}`, "error"); }
    finally { busy.set(""); }
  }
  async function discover(extra?: string, preferred?: string) {
    if (linked) return;
    busy.set("检查本机索引…");
    try {
      const data = await accounts(extra ? [...paths, extra] : paths);
      const list = data.accounts;
      choices.set([...list, example]);
      if (!list.length) {
        say("没有可用的本机消息索引。点「索引…」打开项目生成的消息索引。"); return;
      }
      const chosen = extra ? list.find(a => a.path === extra) : preferred ? list.find(a => a.id === preferred) : list[0];
      if (!chosen) {
        say(preferred ? "上次使用的账号索引已变更，请重新选择账号。" : "这个文件不是可用的消息索引，请重新选择。");
        return;
      }
      if (extra && !paths.includes(extra)) paths.push(extra);
      await activate(chosen);
      if (data.missing && !notice()) say(`有 ${data.missing} 个索引不可用，请检查文件位置。`);
    } catch (e) { say(message(e), "error"); }
    finally { busy.set(""); }
  }
  async function restore() {
    try {
      const pref = JSON.parse((await Storage.getItem("desk.v1")) || "null");
      if (pref) {
        if (Object.hasOwn(protocols, pref.settings?.provider)) config.set(restoreSettings(pref.settings));
        if (typeof pref.apiKey === "string") key.set(pref.apiKey);
        if (Array.isArray(pref.paths)) paths = pref.paths;
        offlineAccount = pref.account || example.id;
        preferredLive = pref.preferredLive || "";
      }
    } catch { say("没有恢复本机偏好，已使用默认设置。"); }
    if (linked) await connect();
    else if (offlineAccount !== example.id) await discover(undefined, offlineAccount);
    else busy.set("");
  }
  async function importIndex() {
    if (linked || locked() || editing()) return;
    busy.set("选择索引…");
    try {
      const path = await FileDialog.openFile({ title: "选择本机消息索引文件", filters: [{ name: "消息索引", extensions: ["db", "sqlite", "sqlite3"] }] });
      if (path) await discover(path);
    } catch { say("未能打开文件选择器，请检查文件权限。", "error"); }
    finally { busy.set(""); }
  }
  // 刷新替换列表和时间，但不能用返回顺序重排、缩减或扩大已确认的范围。
  async function reload(a: Account, ids: string[]) {
    busy.set(linked ? "刷新微信会话…" : "刷新索引会话…");
    try {
      const data = await readChats(a);
      const byId = new Map(data.chats.map(c => [c.id, c]));
      batch(() => { rows.set(data.chats); stamp.set(data.updated); });
      if (ids.some(id => !byId.has(id))) {
        consent = "";
        say("部分已选会话已不在列表中，已停止，未生成小报。请刷新重试或清空选择后重新勾选。", "error");
        return;
      }
      return ids.map(id => byId.get(id)!);
    } catch (e) {
      say(`刷新${linked ? "微信" : "索引"}失败，已停止：${message(e)}`, "error");
    }
  }
  async function applySettings(s: Settings, apiKey: string) {
    const changed = rangeKey(s) !== rangeKey(config());
    const a = account();
    batch(() => {
      config.set(s); key.set(apiKey); consent = ""; editing.set(false);
      say(rangeOnly() ? "总结范围已保存。" : apiKey ? "设置已保存。服务配置和密钥已保存在本机。" : "设置已保存。服务配置已保存在本机。", "ok");
      if (changed) {
        resetPreview(); stamp.set(""); rows.set([]);
      }
    });
    remember();
    if (!changed || !a) return;
    try { await reload(a, selected()); }
    finally { busy.set(""); }
  }
  async function refresh() {
    if (locked() || editing()) return;
    const a = account();
    if (!a) { await connect(); return; }
    if (demo()) { await discover(); return; }
    try {
      if (await reload(a, selected())) say(linked ? "已刷新微信会话。" : "已重新读取本机索引。", "ok");
    } finally { busy.set(""); }
  }
  async function show(index: number) {
    const a = account();
    if (locked() || !a) return;
    const item = results()[index];
    if (!item) return;
    current.set(index); poster.set(null); notice.set("");
    if (item.failed) return;
    busy.set("读取小报…");
    try {
      poster.set(demo() ? exampleReports.get(exampleKey(item.id)) || null : (await latest(a, item.id, config())).report);
    } catch (e) { say(message(e), "error"); }
    finally { busy.set(""); }
  }
  function history(chat: Chat) {
    if (locked() || editing()) return;
    const index = results().findIndex(r => r.id === chat.id && !r.failed);
    if (index >= 0) { void show(index); return; }
    results.set([{ id: chat.id, name: chat.name, note: "上次生成" }]); void show(0);
  }
  function select(id: string, on: boolean) {
    if (locked() || editing()) return;
    setSelection(on ? [...new Set([...selected(), id])] : selected().filter(v => v !== id));
  }
  // 只复用本次打开中相同服务、账号、会话范围的确认。
  const scope = () => JSON.stringify([account()?.id, config(), [...selected()].sort()]);
  function begin() {
    if (editing() || locked() || !account() || !selected().length) return;
    if (!demo()) {
      const s = config();
      if (!key() && !(s.provider === "openai" && /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/.test(s.base_url))) {
        rangeOnly.set(false); say("请先在总结设置中填写服务密钥，或选择本机兼容服务。"); editing.set(true); return;
      }
      if (screenshots().length || consent !== scope()) { confirm.set(true); return; }
    }
    void run();
  }
  async function run(confirmedImages = false) {
    const a = account();
    if (busy() || editing() || !a || !selected().length || (!demo() && consent !== scope())) return;
    const images = screenshots();
    if (images.length && (!confirmedImages || !canAttach())) {
      say("请核对会话和截图后重新确认。", "error"); return;
    }
    if (images.length) consent = "";
    const ids = [...selected()];
    generating.set(true); progress.set(undefined);
    busy.set("准备生成…"); resetPreview(); notice.set("");
    try {
      const targets = linked ? await reload(a, ids) : rows().filter(c => picked(c.id));
      if (!targets) return;
      if (targets.length !== ids.length) {
        say("已选会话与当前列表不符，已停止。请清空选择后重新勾选。", "error"); return;
      }
      screenshots.set([]);
      await generateBatch(a, targets, images);
    } finally {
      generating.set(false); progress.set(undefined); busy.set("");
    }
  }
  async function generateBatch(a: Account, targets: Chat[], images: string[] = []) {
    const now = Math.floor(Date.now() / 1000);
    let created = 0, failed = 0, empty = 0, more = 0;
    const updated = new Map<string, { generated: number; through: number }>();
    for (let i = 0; i < targets.length; i++) {
      const chat = targets[i];
      progress.set(Math.round((i / targets.length) * 100));
      busy.set(`正在总结 ${i + 1} / ${targets.length} · ${chat.name}`);
      try {
        const previous = exampleReports.get(exampleKey(chat.id));
        const item: Result = demo() && previous ? { status: "empty", more: false, report: previous } :
          await generate(a, chat.id, config(), key(), now, images, ({ batch, chars, seconds }) => {
            const stage = chars ? "生成中" : "等待首字";
            busy.set(`${stage} · ${chars} 字 · 耗时 ${seconds} 秒 · 第 ${batch} 批 · ${i + 1} / ${targets.length} ${chat.name}`);
          });
        if (linked && item.updated) stamp.set(item.updated);
        if (item.status === "created") created++;
        else if (item.status === "empty") empty++;
        else throw new Error("小报服务返回了未知的生成状态。");
        if (item.more) more++;
        if (item.report) {
          const { generated, through } = item.report;
          updated.set(chat.id, { generated, through });
          if (demo()) exampleReports.set(exampleKey(chat.id), item.report);
        }
        const note = item.status === "empty" && images.length ? "无可总结文字，未生成新小报"
          : item.status === "empty" ? (item.report ? "无新增 · 保留上次小报" : "没有新的文字消息")
          : item.more ? "还有新增，下次继续" : "已生成";
        results.update(list => [...list, { id: chat.id, name: chat.name, note }]);
        if (!poster() && item.report) { current.set(results().length - 1); poster.set(item.report); }
      } catch (e) {
        failed++;
        const withImages = images.length > 0;
        const detail = message(e);
        const note = withImages && !(e instanceof RequestTooLarge) && !/等待首字超时|摘要生成中断/.test(detail)
          ? "带图生成失败，请检查服务是否支持图片。" : detail;
        results.update(list => [...list, { id: chat.id, name: chat.name, note, failed: true, withImages }]);
      }
      progress.set(Math.round(((i + 1) / targets.length) * 100));
    }
    rows.update(list => list.map(c => ({ ...c, ...updated.get(c.id) })));
    const firstFailure = results().find(item => item.failed);
    say([created ? `已生成 ${created} 张` : "", empty ? `${empty} 个无新增` : "",
      more ? `${more} 个会话还有消息，点生成继续` : "",
      firstFailure ? `${failed} 个失败，未推进进度 · ${firstFailure.name}：${firstFailure.note}` : ""].filter(Boolean).join("  ·  "),
      firstFailure ? "error" : created ? "ok" : "info");
  }
  async function retryFailed() {
    const a = account();
    if (!a || locked() || editing()) return;
    const failed = results().filter(r => r.failed);
    if (!failed.length || screenshots().length || failed.some(r => r.withImages)) return;
    const targets = rows().filter(c => failed.some(f => f.id === c.id));
    if (targets.length !== failed.length) { say("失败项已不在当前列表中，请刷新后重试。", "error"); return; }
    const activeId = active()?.id;
    const kept = results().filter(r => !r.failed);
    const index = kept.findIndex(r => r.id === activeId);
    batch(() => { results.set(kept); current.set(index >= 0 ? index : 0); });
    generating.set(true); progress.set(undefined); busy.set("准备重试…");
    try { await generateBatch(a, targets); }
    finally { generating.set(false); progress.set(undefined); busy.set(""); }
  }
  async function copyPoster() {
    const image = poster();
    if (!image || locked() || editing()) return;
    busy.set("复制图片…");
    try {
      await Clipboard.writeImage("data:image/png;base64," + image.png);
      say("已复制整张小报，可直接粘贴。", "ok");
    } catch {
      say("复制图片失败，请改用「保存 PNG」。", "error");
    } finally { busy.set(""); }
  }
  async function save() {
    const image = poster();
    if (!image || locked()) return;
    busy.set("保存图片…");
    try { if (await exportPng(active().name, image)) say("已保存 PNG 图片。", "ok"); }
    catch { say("保存失败，请重新选择可写入的位置。", "error"); }
    finally { busy.set(""); }
  }
  void restore();

  // 全局快捷键：Cmd+F 聚焦搜索，Esc 退出设置或放大阅读（确认模态由 Dialog 原生 Esc 关闭）。
  keymap.bind("mod+f", () => {
    if (!editing() && !reading() && !locked()) searchInput?.focus();
  });
  keymap.bind("escape", () => {
    if (confirm()) { confirm.set(false); return; }
    if (editing()) { editing.set(false); return; }
    if (zoom()) { zoom.set(false); }
  }, { when: "notEditing" });

  // 应用菜单同时提供键盘快捷键；禁用态跟随当前界面状态。
  effect(() => {
    const editingNow = editing(), idle = !locked(), hasSelection = selected().length > 0;
    const hasPoster = !!poster(), hasResults = results().length > 0;
    Menu.setApplicationMenu([
      { label: "对话小报", submenu: [
        { role: "about" }, { type: "separator" },
        { role: "hide" }, { role: "hideOthers" }, { role: "showAll" }, { type: "separator" },
        { role: "quit" },
      ] },
      { label: "编辑", submenu: [
        { role: "undo" }, { role: "redo" }, { type: "separator" },
        { role: "cut" }, { role: "copy" }, { role: "paste" }, { role: "selectAll" },
      ] },
      { label: "小报", submenu: [
        { label: editingNow ? "返回小报" : "总结设置", shortcut: "mod+,", disabled: !editingNow && !idle,
          onSelect: () => { if (editing()) editing.set(false); else if (!locked()) openSettings(); } },
        { label: "生成小报", shortcut: "mod+enter", disabled: editingNow || !idle || !hasSelection, onSelect: () => begin() },
        { type: "separator" },
        { label: "复制图片", shortcut: "mod+shift+c", disabled: editingNow || !idle || !hasPoster, onSelect: () => void copyPoster() },
        { label: "保存 PNG", shortcut: "mod+s", disabled: editingNow || !idle || !hasPoster, onSelect: () => void save() },
        { label: "上一张", shortcut: "mod+left", disabled: editingNow || !idle || !hasResults || current() <= 0, onSelect: () => void show(current() - 1) },
        { label: "下一张", shortcut: "mod+right", disabled: editingNow || !idle || !hasResults || current() >= results().length - 1, onSelect: () => void show(current() + 1) },
        { label: zoom() ? "适应窗口" : "放大预览", shortcut: "mod+0", disabled: editingNow || !idle || !hasPoster, onSelect: () => zoom.set(!zoom()) },
        { type: "separator" },
        { label: "刷新", shortcut: "mod+r", disabled: editingNow || !idle, onSelect: () => void refresh() },
        { label: "选择本机索引…", shortcut: "mod+o", disabled: linked || editingNow || !idle, onSelect: () => void importIndex() },
      ] },
      { label: "窗口", submenu: [
        { role: "minimize" }, { role: "zoom" }, { type: "separator" }, { role: "toggleFullScreen" },
      ] },
    ]);
  });

  const reading = () => zoom() && !!poster() && !editing();
  const selectionSummary = computed(() => {
    const ids = new Set(selected());
    const names = rows().filter(c => ids.has(c.id)).slice(0, 3).map(c => c.name);
    return names.join("、") + (ids.size > 3 ? ` 等 ${ids.size} 个会话` : "");
  });
  const emptyCopy = () => linked
    ? "生成前自动刷新微信，每个会话单独生成一张小报。"
    : demo()
      ? "示例数据，不读取微信，也不调用 AI。"
      : "以本机索引中的文字为主，可为单个会话添加参考截图，每个会话单独生成一张小报。";
  const badgeStyle = () => modeBadgePalette(linked ? "live" : demo() ? "demo" : "index");
  const toastColors = () => toastPalette(tone(), !!busy());

  return (
    <View class="flex-1 bg-[#FFFFFF]" style={{ position: "relative" }}>
      {/* 顶栏 56px */}
      <View class="h-[56px] flex-row items-center gap-2.5 border-b border-[#E3DFD7] bg-[#FFFFFF] px-5">
        <Image src={mark} class="size-7" accessible={false} />
        <Text class="text-[16px] font-semibold text-[#181B22]">对话小报</Text>
        <View class="flex-row items-center gap-1.5 rounded-full border px-2.5 py-0.5"
          style={{ backgroundColor: badgeStyle().bg, borderColor: badgeStyle().border }}>
          <View class="size-1.5 rounded-full" style={{ backgroundColor: badgeStyle().dot }} />
          <Text class="text-[12px] font-medium" style={{ color: badgeStyle().ink }}>
            {linked ? "微信实时" : demo() ? "离线示例" : "离线索引"}
          </Text>
        </View>
        <View class="flex-1" />
        <If when={!editing() && !demo()}>
          <Button testID="service" disabled={locked()} onPress={openSettings} accessibilityLabel="当前总结服务"
            class={`h-8 max-w-[260px] flex-row items-center justify-center gap-2 rounded-full bg-[#EFECE6] px-3 hover:bg-[#EAE6DE] active:bg-[#E3DFD7] ${ui.disabledState} ${focusRing}`}>
            <View class="size-1.5 shrink-0 rounded-full bg-[#284B7A]" />
            <Text class="truncate text-[12px] font-medium text-[#363B47]">{`${protocols[config().provider].title} · ${config().model}`}</Text>
          </Button>
        </If>
        <If when={!editing()}>
          <Button testID="settings" disabled={locked()} onPress={openSettings}
            class={`h-8 px-3 ${ui.outlineButton}`} style={continuousCurve}>
            <Image src={settingsIcon} class="size-[15px]" accessible={false} style={{ tintColor: colors.body }} />
            <Text class="text-[13px] font-medium text-[#363B47]">总结设置</Text>
          </Button>
        </If>
      </View>

      {/* 主体两栏 */}
      <View class="flex-1 flex-row">
        {/* 左侧栏 308px 柔米白 */}
        <View class="border-r border-[#E3DFD7] bg-[#FAF9F6]"
          style={{
            width: reading() ? 0 : layout.sidebarWidth,
            overflow: "hidden",
            opacity: editing() ? 0.45 : 1,
            pointerEvents: editing() || reading() ? "none" : "auto",
          }}>
          <View class="flex-1 gap-2 px-4 pt-3 pb-2">
            {/* 账号区 */}
            <View class="flex-row items-center justify-between gap-2">
              <Text class="text-[13px] font-semibold text-[#181B22]">微信账号</Text>
              <View class="flex-row items-center gap-1">
                <Button testID="local" disabled={editing() || locked()} onPress={refresh}
                  accessibilityLabel={linked ? "刷新微信" : demo() ? "读取本机记录" : "刷新记录"}
                  class={`h-7 px-2 ${ui.ghostButton}`}>
                  <Image src={refreshIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                  <Text class="text-[12px] font-medium text-[#284B7A]">{linked ? "刷新" : demo() ? "本机记录" : "刷新"}</Text>
                </Button>
                <If when={!linked}>
                  <Button testID="add" disabled={editing() || locked()} onPress={importIndex}
                    accessibilityLabel="选择索引文件"
                    class={`h-7 px-2 ${ui.ghostButton}`}>
                    <Image src={folderIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                    <Text class="text-[12px] font-medium text-[#284B7A]">索引…</Text>
                  </Button>
                </If>
              </View>
            </View>
            <Pick label="选择账号" id="account" disabled={!choices().length || editing() || locked()} value={account()?.id || ""}
              items={choices().map(a => ({ title: a.name, value: a.id }))}
              onPick={id => {
                if (locked() || editing()) return;
                const next = choices().find(a => a.id === id);
                if (next && next.id !== account()?.id) void activate(next);
              }} />
            <If when={!linked}>
              <View class="gap-1.5 rounded-[8px] border border-[#ECE9E2] bg-[#EFECE6] px-2.5 py-1.5" style={continuousCurve}>
                <View class="flex-row items-center justify-between">
                  <Text class="text-[12px] text-[#5E6575]">未连接微信</Text>
                  <Button testID="help" disabled={editing() || locked()} onPress={() => help.set(!help())}
                    class={`h-6 px-1.5 ${ui.linkButton}`}>
                    <Text class="text-[12px] font-medium text-[#284B7A]">{help() ? "收起" : "如何实时读取？"}</Text>
                  </Button>
                </View>
                <If when={help()}>
                  <View class="rounded-[6px] border border-[#E3DFD7] bg-[#FFFFFF] px-2.5 py-2">
                    <Text class="text-[12px] leading-5 text-[#363B47]">在终端运行 wechatcli digest，或从项目交互菜单选 8；打开后会显示「微信实时」。</Text>
                  </View>
                </If>
              </View>
            </If>

            {/* 会话筛选与搜索 */}
            <View class="flex-row items-center justify-between border-t border-[#ECE9E2] pt-2.5">
              <Text class="text-[13px] font-semibold text-[#181B22]">选择会话</Text>
              <Button testID="select-visible" disabled={locked() || editing() || !remaining().length} onPress={selectVisible}
                class={`h-7 px-1.5 ${ui.linkButton}`}>
                <Text class="text-[12px] font-medium text-[#284B7A]" style={tabularNums}>{`全选当前列表 (${visible().length})`}</Text>
              </Button>
            </View>
            <View class="h-9 flex-row items-center gap-2 rounded-[8px] border border-[#E3DFD7] bg-[#FFFFFF] px-2.5" style={continuousCurve}>
              <Image src={searchIcon} class="size-4" accessible={false} style={{ tintColor: colors.subtle }} />
              <Input ref={el => { searchInput = el; }} testID="search" accessibilityLabel="搜索会话" placeholder="搜索群聊或联系人" value={term()}
                class="h-8 flex-1 text-[13px] text-[#181B22]"
                onChange={({ value }) => term.set(value)} />
              <If when={term().length > 0}>
                <Button testID="clear-search-input" accessibilityLabel="清空搜索框" onPress={() => term.set("")}
                  class={`size-6 ${ui.iconButton}`}>
                  <Image src={closeIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.muted }} />
                </Button>
              </If>
            </View>
            <View class="flex-row gap-1 rounded-[10px] bg-[#EFECE6] p-1" style={continuousCurve}>
              <Each of={filters}>{mode => {
                const isActive = () => filter() === mode();
                const isDisabled = () => mode() === "已选" && selected().length === 0 && !isActive();
                return (
                  <Button testID={"filter-" + mode()} accessibilityLabel={`${mode()}筛选`}
                    accessibilityState={{ selected: isActive() }}
                    disabled={isDisabled()}
                    class={`h-7 flex-1 items-center justify-center rounded-[7px] ${ui.disabledState} ${focusRing}`}
                    style={{
                      backgroundColor: isActive() ? colors.bgSurface : "transparent",
                      boxShadow: isActive() ? shadows.segmented : undefined,
                      ...continuousCurve,
                    }}
                    onPress={() => filter.set(mode())}>
                    <Text class={isActive() ? "text-[12px] font-semibold text-[#181B22]" : "text-[12px] font-medium text-[#5E6575]"}
                      style={tabularNums}>{`${mode()} ${countFor(mode())}`}</Text>
                  </Button>
                );
              }}</Each>
            </View>

            {/* 会话列表 */}
            <List class="flex-1" testID="conversations" each={visible()} keyExtractor={c => c.id} estimatedItemSize={64}
              empty={
                <View class="items-center gap-2.5 px-3 py-8">
                  <Image src={emptySearch} class="size-[72px]" accessible={false} />
                  <Text class="text-center text-[13px] leading-5 text-[#5E6575]">
                    {rows().length
                      ? (term().trim() ? `没有匹配「${term().trim()}」的会话` : filter() === "已选" ? "还没有选择会话" : `暂无${filter()}`)
                      : linked ? "暂无微信会话" : "索引里还没有会话"}
                  </Text>
                  <If when={rows().length > 0 && !!term().trim()}>
                    <Button testID="clear-search" onPress={() => term.set("")} class={`h-8 px-3 ${ui.outlineButton}`}>
                      <Text class="text-[12px] font-medium text-[#284B7A]">清除搜索</Text>
                    </Button>
                  </If>
                  <If when={rows().length > 0 && !term().trim()}>
                    <Button testID="show-all" onPress={() => filter.set("全部")} class={`h-8 px-3 ${ui.outlineButton}`}>
                      <Text class="text-[12px] font-medium text-[#284B7A]">查看全部会话</Text>
                    </Button>
                  </If>
                  <If when={!rows().length && !linked}>
                    <Button testID="empty-add" disabled={locked() || editing()} onPress={importIndex} class={`h-8 px-3 ${ui.outlineButton}`}>
                      <Image src={folderIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                      <Text class="text-[12px] font-medium text-[#284B7A]">选择索引文件…</Text>
                    </Button>
                  </If>
                  <If when={!rows().length && linked}>
                    <Button testID="empty-refresh" disabled={locked() || editing()} onPress={refresh} class={`h-8 px-3 ${ui.outlineButton}`}>
                      <Image src={refreshIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                      <Text class="text-[12px] font-medium text-[#284B7A]">刷新微信会话</Text>
                    </Button>
                  </If>
                </View>
              }>
              {item => (
                <View class="mb-1.5 flex-row items-center rounded-[10px] border pl-1.5 pr-1.5"
                  style={{
                    backgroundColor: picked(item().id) ? colors.accentSoft : "transparent",
                    borderColor: picked(item().id) ? colors.accentBorder : "transparent",
                    ...continuousCurve,
                  }}>
                  <View class="h-8 w-[3px] rounded-full" style={{ backgroundColor: picked(item().id) ? colors.accent : "transparent" }} />
                  <Checkbox testID={"chat-" + item().id} checked={picked(item().id)} disabled={locked() || editing()}
                    accessibilityLabel={item().name} onChange={({ checked }) => select(item().id, checked)}
                    class="h-[58px] flex-1 flex-row items-center gap-2.5 rounded-[8px] px-2 hover:bg-[#EAE6DE]/50"
                    indicatorClass="size-5 items-center justify-center rounded-[6px] border border-[#CEC8BE] bg-[#FFFFFF] checked:border-[#284B7A] checked:bg-[#284B7A]"
                    indicator={picked(item().id) ? <Image src={checkIcon} class="size-3" accessible={false} /> : null}>
                    <View class="flex-1 gap-1">
                      <Text class="truncate text-[14px] font-semibold text-[#181B22]">{item().name}</Text>
                      <View class="flex-row items-center gap-1.5">
                        <Image src={item().group ? groupIcon : personIcon} class="size-[13px]" accessible={false}
                          style={{ tintColor: picked(item().id) ? colors.accent : colors.muted }} />
                        <Text class="flex-1 truncate text-[12px] text-[#5E6575]" style={tabularNums}>{describe(item())}</Text>
                      </View>
                    </View>
                  </Checkbox>
                  <View class="w-[50px] items-center justify-center">
                    <If when={item().generated}>
                      <Button disabled={locked() || editing()} testID={"latest-" + item().id} onPress={() => history(item())}
                        accessibilityLabel={`查看 ${item().name} 上次小报`}
                        class={`h-7 items-center justify-center rounded-full border border-[#C6D6E8] bg-[#FFFFFF] px-2.5 hover:bg-[#EBF1F8] active:bg-[#DDE8F4] ${ui.disabledState} ${focusRing}`}>
                        <Text class="text-[12px] font-medium text-[#284B7A]">查看</Text>
                      </Button>
                    </If>
                  </View>
                </View>
              )}
            </List>
            <If when={stamp()}>
              <Text class="truncate px-0.5 text-[12px] text-[#5E6575]" style={tabularNums}>
                {linked ? "微信读取于" : "索引更新于"} {stamp()}
              </Text>
            </If>
          </View>

          {/* 侧栏底部操作台 */}
          <View class="gap-2 border-t border-[#E3DFD7] bg-[#FFFFFF] px-4 py-3">
            <View class="flex-row items-center justify-between">
              <Button testID="review" disabled={locked() || editing()} onPress={reviewSelection} accessibilityLabel="核对已选会话"
                class={`h-7 gap-1.5 px-1.5 ${ui.linkButton}`}>
                <Text class="text-[13px] font-semibold text-[#181B22]" style={tabularNums}>{`已选 ${selected().length} 个会话`}</Text>
                <View class="flex-row items-center gap-0.5">
                  <Text class="text-[12px] font-medium text-[#284B7A]">核对</Text>
                  <Image src={chevronRight} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                </View>
              </Button>
              <Button disabled={locked() || editing() || !selected().length} testID="clear" onPress={() => setSelection([])}
                class={`h-7 px-2 ${ui.ghostButton}`}>
                <Text class="text-[12px] text-[#5E6575]">清空选择</Text>
              </Button>
            </View>
            <Button testID="range" disabled={locked() || editing()} onPress={() => editSettings(true)} accessibilityLabel="调整总结范围"
              class={`gap-1 rounded-[10px] border border-[#E3DFD7] bg-[#FAF9F6] px-3 py-2.5 hover:bg-[#EFECE6] active:bg-[#EAE6DE] ${ui.disabledState} ${focusRing}`}
              style={continuousCurve}>
              <View class="flex-row items-center justify-between gap-2">
                <View class="flex-1 flex-row items-center gap-1.5">
                  <Image src={calendarIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                  <Text class="truncate text-[12px] font-semibold text-[#181B22]" style={tabularNums}>
                    {`总结范围 · 每个会话最多 ${config().limit} 条`}
                  </Text>
                </View>
                <View class="flex-row items-center gap-0.5">
                  <Text class="text-[12px] font-medium text-[#284B7A]">调整</Text>
                  <Image src={chevronRight} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                </View>
              </View>
              <Text class="text-[12px] leading-4 text-[#5E6575]">{rangeTitle(config())}</Text>
            </Button>
            <If when={canAttach() || screenshots().length > 0}>
              <View class="gap-1 rounded-[10px] border border-[#E3DFD7] bg-[#EFECE6] px-2.5 py-2" style={continuousCurve}>
                <View class="flex-row items-center justify-between gap-2">
                  <Button testID="add-screenshot" disabled={locked() || editing() || !canAttach() || screenshots().length >= maxScreenshots}
                    class={`h-7 px-1.5 ${ui.linkButton}`} onPress={addScreenshot}>
                    <Image src={imageIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.accent }} />
                    <Text class="text-[12px] font-medium text-[#284B7A]">本次参考截图</Text>
                    <View class="rounded-full border border-[#E3DFD7] bg-[#FFFFFF] px-1.5 py-0.5">
                      <Text class="text-[11px] font-semibold text-[#363B47]" style={tabularNums}>{`${screenshots().length}/3`}</Text>
                    </View>
                  </Button>
                  <If when={screenshots().length > 0}>
                    <Button testID="clear-screenshots" disabled={locked() || editing()} onPress={() => screenshots.set([])}
                      class={`h-7 px-2 ${ui.ghostButton}`}>
                      <Text class="text-[12px] text-[#5E6575]">清空截图</Text>
                    </Button>
                  </If>
                </View>
                <Text class="px-1 text-[12px] text-[#5E6575]">PNG / JPEG · 每张 ≤ 2 MiB · 无文字不生成</Text>
              </View>
            </If>
            <Button testID="generate" onPress={begin} disabled={editing() || locked() || !selected().length}
              class={`h-11 ${ui.primaryButton}`} style={{ boxShadow: shadows.cta, ...continuousCurve }}>
              <Image src={sparkIcon} class="size-4" accessible={false} />
              <Text class="text-[14px] font-semibold text-[#FFFFFF]">
                {busy() ? "处理中…" : linked ? "刷新微信并生成小报" : demo() ? "生成示例小报" : config().mode === "incremental" ? "拉取增量并生成小报" : "按范围生成小报"}
              </Text>
            </Button>
          </View>
        </View>

        {/* 主画布 暖石底 */}
        <View class="flex-1 bg-[#F4F2EE]" style={{ position: "relative" }}>
          <If when={editing()} else={
            <If when={active()} else={
              <If when={generating()} else={
                <View class="flex-1 items-center justify-center px-8 pb-8">
                  <View class="w-full max-w-[460px] items-center gap-4">
                    <Image src={pages} class="h-[146px] w-[200px]" accessible={false} />
                    <Text class="text-[20px] font-semibold text-[#181B22]">
                      {busy() ? "处理中…" : selected().length ? `准备生成 ${selected().length} 张小报` : "从左侧选择会话"}
                    </Text>
                    <If when={selected().length > 0}>
                      <View class="w-full gap-2.5 rounded-[12px] border border-[#E3DFD7] bg-[#FCFBF8] px-5 py-4"
                        style={{ boxShadow: shadows.card, ...continuousCurve }}>
                        <View class="flex-row items-center gap-2">
                          <View class="h-3.5 w-[3px] rounded-full bg-[#C47B50]" />
                          <Text class="flex-1 truncate text-[14px] font-semibold text-[#284B7A]">{selectionSummary()}</Text>
                        </View>
                        <View class="flex-row items-center gap-2">
                          <Image src={calendarIcon} class="size-3.5" accessible={false} style={{ tintColor: colors.muted }} />
                          <Text class="flex-1 text-[13px] leading-5 text-[#363B47]">{rangeTitle(config())}</Text>
                        </View>
                        <View class="flex-row items-center justify-between border-t border-[#ECE9E2] pt-2.5">
                          <Text class="text-[12px] text-[#5E6575]" style={tabularNums}>{`单会话最多 ${config().limit} 条`}</Text>
                          <View class="rounded-[6px] border border-[#E3DFD7] bg-[#FFFFFF] px-2 py-0.5">
                            <Text class="text-[12px] font-medium text-[#363B47]">按 ⌘ Enter 生成小报</Text>
                          </View>
                        </View>
                      </View>
                    </If>
                    <Text class="max-w-[400px] text-center text-[13px] leading-6 text-[#5E6575]">{emptyCopy()}</Text>
                  </View>
                </View>
              }>
                <PosterSkeleton label={busy() || "正在生成小报…"} progress={progress()} />
              </If>
            }>
              {/* 长图阅读工具条 */}
              <View class="h-[56px] flex-row items-center gap-2 border-b border-[#E3DFD7] bg-[#FFFFFF] px-3">
                <View class="flex-1 gap-0.5">
                  <Text class="truncate text-[14px] font-semibold text-[#181B22]">{active()?.name}</Text>
                  <Text class="truncate text-[12px] text-[#5E6575]" style={tabularNums}>
                    {active()?.note}{poster() ? ` · ${poster()?.count} 条` : ""}
                  </Text>
                </View>
                <If when={results().length > 1}>
                  <View class="flex-row items-center gap-1 rounded-[8px] border border-[#E3DFD7] bg-[#FAF9F6] px-1 py-0.5" style={continuousCurve}>
                    <Button testID="prev" accessibilityLabel="上一张" class={`size-7 ${ui.iconButton}`}
                      disabled={locked() || !current()} onPress={() => show(current() - 1)}>
                      <Image src={chevronLeft} class="size-[15px]" accessible={false} style={{ tintColor: colors.body }} />
                    </Button>
                    <Text class="px-1.5 text-[12px] font-medium text-[#363B47]" style={tabularNums}>{`${current() + 1} / ${results().length}`}</Text>
                    <Button testID="next" accessibilityLabel="下一张" class={`size-7 ${ui.iconButton}`}
                      disabled={locked() || current() >= results().length - 1} onPress={() => show(current() + 1)}>
                      <Image src={chevronRight} class="size-[15px]" accessible={false} style={{ tintColor: colors.body }} />
                    </Button>
                  </View>
                </If>
                <If when={poster()}>
                  <Button testID="zoom" class={`h-8 px-2.5 ${ui.outlineButton}`} style={continuousCurve}
                    disabled={locked()} onPress={() => zoom.set(!zoom())}>
                    <Image src={zoom() ? zoomOut : zoomIn} class="size-[15px]" accessible={false} style={{ tintColor: colors.body }} />
                    <Text class="text-[13px] font-medium text-[#363B47]">{zoom() ? "适应窗口" : "放大预览"}</Text>
                  </Button>
                </If>
                <Button testID="copy-poster" accessibilityLabel="复制整张小报到剪贴板" onPress={copyPoster}
                  disabled={locked() || !poster()} class={`h-8 px-2.5 ${ui.softAccentButton}`} style={continuousCurve}>
                  <Text class="text-[13px] font-semibold text-[#284B7A]">复制图片</Text>
                </Button>
                <Button testID="save" onPress={save} disabled={locked() || !poster()}
                  class={`h-8 px-3 ${ui.softAccentButton}`} style={continuousCurve}>
                  <Image src={downloadIcon} class="size-[15px]" accessible={false} style={{ tintColor: colors.accent }} />
                  <Text class="text-[13px] font-semibold text-[#284B7A]">保存 PNG</Text>
                </Button>
              </View>

              {/* 批量部分失败汇总条 */}
              <If when={results().some(r => r.failed)}>
                <View class="flex-row items-center gap-3 border-b border-[#F5C6C6] bg-[#FDF2F2] px-5 py-2.5">
                  <Text class="flex-1 text-[13px] leading-5 text-[#B42B2B]" accessibilityLiveRegion="polite">
                    {`${results().filter(r => r.failed).length} 个会话生成失败：${results().filter(r => r.failed).map(f => f.name).join("、")}。已生成的小报不受影响，失败项未推进进度。`}
                  </Text>
                  <If when={!screenshots().length && !results().some(r => r.withImages)}>
                    <Button testID="retry-failed" disabled={locked() || editing()} onPress={retryFailed}
                      class={`h-8 px-3 ${ui.dangerOutlineButton}`} style={continuousCurve}>
                      <Text class="text-[12px] font-medium text-[#B42B2B]">重试失败项</Text>
                    </Button>
                  </If>
                </View>
              </If>

              {/* 长图阅读舞台 / 加载骨架 / 失败详情 */}
              <If when={poster()} else={
                <If when={busy()} else={
                  <View class="flex-1 items-center justify-center p-6">
                    <View class="w-full max-w-[440px] items-center gap-2.5 rounded-[12px] border border-[#E3DFD7] bg-[#FCFBF8] px-6 py-7"
                      style={{ boxShadow: shadows.card, ...continuousCurve }}>
                      <Text class="text-center text-[14px] font-medium leading-6 text-[#363B47]">{active()?.note}</Text>
                      <If when={active()?.failed}>
                        <Text class="text-center text-[12px] leading-5 text-[#5E6575]">
                          {active()?.withImages
                            ? "本次截图已清空，如需带图请重新添加并确认。"
                            : screenshots().length
                              ? "请点击生成并确认本次截图。"
                              : "可点上方「重试失败项」只重试失败的会话。"}
                        </Text>
                      </If>
                    </View>
                  </View>
                }>
                  <PosterSkeleton label={busy()} progress={generating() ? progress() : undefined} />
                </If>
              }>
                {image => (
                  <Scroll class="flex-1" contentClass="items-center px-6 py-7">
                    <Image testID="poster" accessibilityLabel={`${active()?.name} 的小报预览`}
                      src={"data:image/png;base64," + image().png}
                      class="w-full rounded-[12px] border border-[#E3DFD7] bg-[#FCFBF8]"
                      style={{
                        maxWidth: zoom() ? image().width : layout.posterStageMax,
                        aspectRatio: image().width / image().height,
                        boxShadow: shadows.poster,
                        ...continuousCurve,
                      }}
                      onError={() => say("预览加载失败，仍可保存 PNG。", "error")} />
                  </Scroll>
                )}
              </If>
            </If>
          }>
            <Options rangeOnly={rangeOnly()} settings={config()} apiKey={key()} cancel={() => editing.set(false)} apply={applySettings} />
          </If>

          {/* 真正浮动 Toast：不挤占布局、不顶起画布 */}
          <If when={busy() || notice()}>
            <View testID="toast" class="flex-row items-center gap-2.5 rounded-[12px] border px-3.5 py-2.5"
              style={{
                position: "absolute",
                bottom: 18,
                right: 20,
                maxWidth: 420,
                zIndex: 15,
                backgroundColor: toastColors().bg,
                borderColor: toastColors().border,
                boxShadow: shadows.toast,
                ...continuousCurve,
              }}>
              <View class="size-2 shrink-0 rounded-full" style={{ backgroundColor: toastColors().ink }} />
              <Text class="flex-1 text-[13px] leading-5" accessibilityLiveRegion="polite"
                style={{ color: toastColors().ink, ...tabularNums }}>
                {busy() || notice()}
              </Text>
              <If when={!busy()}>
                <Button testID="toast-close" accessibilityLabel="关闭提示" onPress={() => notice.set("")}
                  class={`size-6 ${ui.iconButton}`}>
                  <Image src={closeIcon} class="size-3.5" accessible={false} style={{ tintColor: toastColors().ink }} />
                </Button>
              </If>
            </View>
          </If>
        </View>
      </View>

      {/* 真模态确认对话框（支持 Esc / 遮罩关闭与焦点圈定） */}
      <If when={confirm()}>
        <Dialog
          testID="confirm-dialog"
          open={true}
          role="alertdialog"
          accessibilityLabel={`确认生成 ${selected().length} 张小报`}
          closeOnEscape={true}
          closeOnBackdropPress={true}
          autoFocus={true}
          animation="none"
          onOpenChange={({ open }) => { if (!open) confirm.set(false); }}
          onCancel={() => confirm.set(false)}
          backdropTestID="confirm-backdrop"
          backdropStyle={{ backgroundColor: colors.backdrop }}
          class="m-auto w-full max-w-[448px] gap-4 rounded-[16px] border border-[#E3DFD7] bg-[#FFFFFF] p-6"
          style={{ boxShadow: shadows.modal, ...continuousCurve }}>
          <View class="gap-1">
            <Text class="text-[18px] font-semibold text-[#181B22]">{`确认生成 ${selected().length} 张小报`}</Text>
            <Text class="text-[12px] text-[#5E6575]">请核对本次发送给 AI 服务的会话范围与接口信息。</Text>
          </View>
          <View class="gap-2 rounded-[10px] border border-[#ECE9E2] bg-[#FAF9F6] p-3.5" style={continuousCurve}>
            <ConfirmRow label="会话" value={selectionSummary()} />
            <ConfirmRow label="数量" value={`已选 ${selected().length} 个 · 每个最多 ${config().limit} 条`} numeric />
            <ConfirmRow label="范围" value={rangeTitle(config())} />
            <ConfirmRow label="服务" value={`${protocols[config().provider].title} / ${config().model}`} />
            <ConfirmRow label="地址" value={config().base_url} muted />
          </View>
          <View class="gap-1.5">
            <Text class="text-[13px] leading-5 text-[#363B47]">将向该服务发送本批消息的微信昵称、文字和时间，正文不会自动脱敏；长对话可能分批发送、多次计费。</Text>
            <Text class="text-[12px] leading-5 text-[#5E6575]">
              {screenshots().length
                ? `所选 ${screenshots().length} 张截图将随每批文字发送给上述目标服务，可能增加费用。无文字不生成。截图仅用于本次，每次带图均需确认。`
                : "本次打开期间，更改时间、账号、服务、勾选会话或条数上限后需重新确认。"}
            </Text>
          </View>
          <View class="flex-row justify-end gap-2.5 pt-1">
            <Button testID="no" class={`h-9 px-4 ${ui.ghostButton}`} style={continuousCurve} onPress={() => confirm.set(false)}>
              <Text class="text-[13px] font-medium text-[#363B47]">取消</Text>
            </Button>
            <Button testID="yes" class={`h-9 px-5 ${ui.primaryButton}`} style={{ boxShadow: shadows.cta, ...continuousCurve }}
              onPress={() => { if (!confirm()) return; consent = scope(); confirm.set(false); void run(true); }}>
              <Text class="text-[13px] font-semibold text-[#FFFFFF]">确认生成</Text>
            </Button>
          </View>
        </Dialog>
      </If>
    </View>
  );
}

mount(() => (
  <Window id="main" title="对话小报" defaultSize={{ width: 980, height: 740 }} minSize={{ width: 820, height: 620 }}>
    {Desk}
  </Window>
));
