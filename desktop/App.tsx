import { batch, computed, effect, Image, List, mount, Scroll, signal, Storage, Text, View } from "nsh";
import { Button, Checkbox, Input } from "nsh/base";
import { FileDialog, Menu, Window } from "nsh/desktop";
import { Options, Pick, rangeTitle } from "./Controls";
import { accounts, chats, defaults, example, exportPng, generate, latest, linked, liveAccounts, protocols,
  rangeFields, restoreSettings, sampleChats, type Account, type Chat, type Report, type Result, type Settings } from "./client";
import { maxScreenshots, pickScreenshot } from "./screenshots";
import { RequestTooLarge } from "./upstream";
import mark from "./icons/mark.svg";
import pages from "./icons/pages.svg";

type Outcome = { id: string; name: string; note: string; failed?: boolean; withImages?: boolean };
type Tone = "info" | "ok" | "error";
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
  const notice = signal("");
  const tone = signal<Tone>("info");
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
  const visible = computed(() => {
    const q = term().trim().toLowerCase();
    const picked = new Set(selected());
    const mode = filter();
    return rows().filter(c => (mode === "全部" || (mode === "已选" ? picked.has(c.id) : c.group === (mode === "群聊")))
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
  function say(text: string, next: Tone = "info") { notice.set(text); tone.set(next); }
  function openSettings() {
    editSettings(false);
  }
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
        say("没有可用的本机消息索引。点「选择索引文件…」打开项目生成的消息索引。"); return;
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
      const path = await FileDialog.openFile({ title: "选择本机消息索引文件", filters: [{name: "消息索引", extensions: ["db", "sqlite", "sqlite3"]}] });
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
      say(`刷新失败，已停止：${message(e)}`, "error");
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
    busy.set("准备生成…"); resetPreview(); notice.set("");
    try {
      const targets = linked ? await reload(a, ids) : rows().filter(c => picked(c.id));
      if (!targets) return;
      if (targets.length !== ids.length) {
        say("已选会话与当前列表不符，已停止。请清空选择后重新勾选。", "error"); return;
      }
      screenshots.set([]);
      await generateBatch(a, targets, images);
    } finally { busy.set(""); }
  }
  async function generateBatch(a: Account, targets: Chat[], images: string[] = []) {
    const now = Math.floor(Date.now() / 1000);
    let created = 0, failed = 0, empty = 0, more = 0;
    const updated = new Map<string, { generated: number; through: number }>();
    for (const chat of targets) {
      busy.set(`${results().length + 1} / ${targets.length}   ${chat.name}`);
      try {
        const previous = exampleReports.get(exampleKey(chat.id));
        const item: Result = demo() && previous ? { status: "empty", more: false, report: previous } :
          await generate(a, chat.id, config(), key(), now, images);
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
        const note = withImages && !(e instanceof RequestTooLarge) ? "带图生成失败，请检查服务是否支持图片。" : message(e);
        results.update(list => [...list, { id: chat.id, name: chat.name, note, failed: true, withImages }]);
      }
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
    busy.set("准备重试…");
    try { await generateBatch(a, targets); } finally { busy.set(""); }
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
    return names.join("、") + (ids.size > 3 ? ' 等 ' + ids.size + ' 个会话' : '');
  });
  const emptyCopy = () => linked
    ? "生成前自动刷新微信，每个会话单独生成一张小报。"
    : demo()
      ? "示例数据，不读取微信，也不调用 AI。"
      : "以本机索引中的文字为主，可为单个会话添加参考截图，每个会话单独生成一张小报。";
  const toastBg = () => busy() ? "#eef1ff" : tone() === "error" ? "#fef3f2" : tone() === "ok" ? "#ecfdf3" : "#eef1ff";
  const toastBorder = () => busy() ? "#c7d2fe" : tone() === "error" ? "#fecdca" : tone() === "ok" ? "#abefc6" : "#c7d2fe";
  const toastInk = () => busy() ? "#33429b" : tone() === "error" ? "#b42318" : tone() === "ok" ? "#067647" : "#33429b";

  return (
    <View class="flex-1 bg-white" style={{ position: "relative" }}>
      <View class="h-[56px] flex-row items-center gap-2.5 border-b border-[#dce1ed] px-5">
        <Image src={mark} class="size-7" accessible={false} />
        <Text class="text-[17px] font-bold text-[#14213d]">对话小报</Text>
        <Text class="rounded-lg bg-indigo-50 px-2 py-0.5 text-xs font-medium text-indigo-700">{linked ? "微信实时" : demo() ? "离线示例" : "离线索引"}</Text>
        <View class="flex-1" />
        <If when={!editing() && !demo()}>
          <Button testID="service" disabled={locked()} onPress={openSettings} accessibilityLabel="当前总结服务"
            class="max-w-[260px] flex-row items-center rounded-full border border-[#dce1ed] px-3 py-1.5 hover:bg-slate-50 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
            <Text class="truncate text-xs text-[#53617a]">{`${protocols[config().provider].title} · ${config().model}`}</Text>
          </Button>
        </If>
        <If when={!editing()}>
          <Button testID="settings" disabled={locked()} onPress={openSettings}
            class="rounded-lg border border-[#dce1ed] px-3 py-1.5 hover:bg-slate-50 active:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
            <Text class="text-[13px] font-medium text-slate-700">总结设置</Text>
          </Button>
        </If>
      </View>
      <View class="flex-1 flex-row">
        <View class="gap-2 border-r border-[#dce1ed] py-3"
          style={{ width: reading() ? 0 : 300, overflow: "hidden", paddingLeft: reading() ? 0 : 16, paddingRight: reading() ? 0 : 16,
            opacity: editing() ? 0.5 : 1, pointerEvents: editing() || reading() ? "none" : "auto" }}>
          <View class="flex-row items-center justify-between px-1">
            <Text class="text-[13px] font-semibold text-[#14213d]">微信账号</Text>
            <View class="flex-row gap-3">
              <Button testID="local" disabled={editing() || locked()} onPress={refresh} class="rounded-md px-1 py-0.5 hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                <Text class="text-xs font-medium text-[#4556db]">{linked ? "刷新微信" : demo() ? "读取本机记录" : "刷新记录"}</Text>
              </Button>
              <If when={!linked}>
                <Button testID="add" disabled={editing() || locked()} onPress={importIndex} class="rounded-md px-1 py-0.5 hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                  <Text class="text-xs font-medium text-[#4556db]">选择索引文件…</Text>
                </Button>
              </If>
            </View>
          </View>
          <If when={!linked}>
            <View class="gap-1.5">
              <View class="flex-row items-center justify-between px-1">
                <Text class="text-xs text-[#53617a]">未连接微信</Text>
                <Button testID="help" disabled={editing() || locked()} onPress={() => help.set(!help())}
                  class="rounded-md px-1.5 py-0.5 hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                  <Text class="text-xs font-medium text-[#4556db]">{help() ? "收起" : "如何实时读取？"}</Text>
                </Button>
              </View>
              <If when={help()}>
                <Text class="rounded-lg bg-[#f4f6fc] px-2.5 py-2 text-xs leading-5 text-[#475569]">在终端运行 wechatcli digest，或从项目交互菜单选 8；打开后会显示「微信实时」。</Text>
              </If>
            </View>
          </If>
          <Pick label="选择账号" id="account" disabled={!choices().length || editing() || locked()} value={account()?.id || ""}
            items={choices().map(a => ({ title: a.name, value: a.id }))}
            onPick={id => {
              if (locked() || editing()) return;
              const next = choices().find(a => a.id === id);
              if (next && next.id !== account()?.id) void activate(next);
            }} />
          <View class="flex-row items-center justify-between border-t border-[#eef0f6] px-1 pt-2">
            <Text class="text-sm font-semibold text-[#14213d]">选择会话</Text>
            <Button testID="select-visible" disabled={locked() || editing() || !remaining().length} onPress={selectVisible}
              class="rounded-md px-1 py-1 hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
              <Text class="text-xs font-medium text-[#4556db]">{`全选当前列表 (${visible().length})`}</Text>
            </Button>
          </View>
          <Input testID="search" accessibilityLabel="搜索会话" placeholder="搜索群聊或联系人" value={term()}
            class="h-10 rounded-lg border border-[#dce1ed] bg-[#f7f8fc] px-3 text-sm text-slate-800 focus:border-indigo-300 focus-visible:ring-2 focus-visible:ring-indigo-300"
            onChange={({ value }) => term.set(value)} />
          <View class="flex-row gap-1">
            <Each of={filters}>{mode => (
              <Button testID={"filter-" + mode()} accessibilityLabel={`${mode()}筛选`} accessibilityState={{ selected: filter() === mode() }}
                class="h-8 flex-1 items-center justify-center rounded-lg hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-indigo-300"
                style={{ backgroundColor: filter() === mode() ? "#e9edff" : "transparent" }} onPress={() => filter.set(mode())}>
                <Text class="text-xs font-medium" style={{ color: filter() === mode() ? "#394bc2" : "#53617a" }}>{`${mode()} ${countFor(mode())}`}</Text>
              </Button>
            )}</Each>
          </View>
          <List class="flex-1" testID="conversations" each={visible()} keyExtractor={c => c.id} estimatedItemSize={64}
            empty={
              <View class="items-center gap-2 px-2 py-8">
                <Text class="text-center text-sm text-[#53617a]">{rows().length ? (term().trim() ? `没有匹配「${term().trim()}」的会话` : filter() === "已选" ? "还没有选择会话" : `暂无${filter()}`) : linked ? "暂无微信会话" : "索引里还没有会话"}</Text>
                <If when={rows().length > 0 && !!term().trim()}>
                  <Button testID="clear-search" onPress={() => term.set("")} class="h-8 items-center rounded-lg border border-[#dce1ed] bg-white px-3 hover:bg-slate-50 focus-visible:ring-2 focus-visible:ring-indigo-300">
                    <Text class="text-xs font-medium text-[#4556db]">清除搜索</Text>
                  </Button>
                </If>
                <If when={rows().length > 0 && !term().trim()}>
                  <Button testID="show-all" onPress={() => filter.set("全部")} class="rounded-lg px-3 py-2 hover:bg-indigo-50">
                    <Text class="text-xs font-medium text-[#4556db]">查看全部会话</Text>
                  </Button>
                </If>
                <If when={!rows().length && !linked}>
                  <Button testID="empty-add" disabled={locked() || editing()} onPress={importIndex} class="h-8 items-center rounded-lg border border-[#dce1ed] bg-white px-3 hover:bg-slate-50 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                    <Text class="text-xs font-medium text-[#4556db]">选择索引文件…</Text>
                  </Button>
                </If>
                <If when={!rows().length && linked}>
                  <Button testID="empty-refresh" disabled={locked() || editing()} onPress={refresh} class="h-8 items-center rounded-lg border border-[#dce1ed] bg-white px-3 hover:bg-slate-50 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                    <Text class="text-xs font-medium text-[#4556db]">刷新微信会话</Text>
                  </Button>
                </If>
              </View>
            }>
            {item => (
              <View class="mb-1 flex-row items-center rounded-lg pr-1.5" style={{ backgroundColor: picked(item().id) ? "#f0f3ff" : "transparent" }}>
                <View class="h-9 w-[3px] rounded-full" style={{ backgroundColor: picked(item().id) ? "#4556db" : "transparent" }} />
                <Checkbox testID={"chat-" + item().id} checked={picked(item().id)} disabled={locked() || editing()}
                  accessibilityLabel={item().name} onChange={({ checked }) => select(item().id, checked)}
                  class="h-[60px] flex-1 flex-row items-center gap-3 rounded-lg px-2.5 hover:bg-indigo-50"
                  indicatorClass="size-5 items-center justify-center rounded-md border border-slate-300 bg-white checked:border-[#4556db] checked:bg-[#4556db]"
                  indicator={<Text class="text-xs font-bold text-white">{picked(item().id) ? "✓" : ""}</Text>}>
                  <View class="flex-1 gap-1">
                    <Text class="truncate text-sm font-semibold text-[#14213d]">{item().name}</Text>
                    <Text class="truncate text-xs text-[#53617a]">{describe(item())}</Text>
                  </View>
                </Checkbox>
                <View class="w-[44px] items-center justify-center">
                  <If when={item().generated}>
                    <Button disabled={locked() || editing()} testID={"latest-" + item().id} onPress={() => history(item())}
                      accessibilityLabel={`查看 ${item().name} 上次小报`} class="rounded-lg px-2 py-1.5 hover:bg-indigo-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                      <Text class="text-xs font-medium text-[#4556db]">查看</Text>
                    </Button>
                  </If>
                </View>
              </View>
            )}
          </List>
          <If when={stamp()}><Text class="truncate px-1 text-xs text-[#53617a]">{linked ? "微信读取于" : "索引更新于"} {stamp()}</Text></If>
          <View class="gap-3 border-t border-[#eef0f6] pt-4">
            <View class="flex-row items-center justify-between px-1">
              <Button testID="review" disabled={locked() || editing()} onPress={reviewSelection} accessibilityLabel="核对已选会话" class="flex-row items-center gap-1 rounded-md py-1 hover:bg-indigo-50">
                <Text class="text-sm font-semibold text-[#14213d]">{`已选 ${selected().length} 个会话`}</Text>
                <Text class="text-xs text-[#4556db]">核对 ›</Text>
              </Button>
              <Button disabled={locked() || editing() || !selected().length} testID="clear" onPress={() => setSelection([])}
                class="rounded-md px-1.5 py-0.5 hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300"><Text class="text-xs text-[#53617a]">清空选择</Text></Button>
            </View>
            <Button testID="range" disabled={locked() || editing()} onPress={() => editSettings(true)} accessibilityLabel="调整总结范围"
              class="gap-1 rounded-lg border border-[#dce1ed] bg-white px-3 py-2 hover:bg-slate-50 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
              <View class="flex-row items-center justify-between">
                <Text class="text-xs font-medium text-[#14213d]">{`总结范围 · 每个会话最多 ${config().limit} 条`}</Text>
                <Text class="text-xs font-medium text-[#4556db]">调整 ›</Text>
              </View>
              <Text class="text-xs leading-5 text-[#53617a]">{rangeTitle(config())}</Text>
            </Button>
            <If when={canAttach() || screenshots().length > 0}>
              <View class="gap-1 px-1">
                <View class="flex-row items-center justify-between">
                  <Button testID="add-screenshot" disabled={locked() || editing() || !canAttach() || screenshots().length >= maxScreenshots}
                    class="py-1 disabled:opacity-40" onPress={addScreenshot}>
                    <Text class="text-xs font-medium text-[#4556db]">{`＋ 本次参考截图 ${screenshots().length}/3`}</Text>
                  </Button>
                  <If when={screenshots().length > 0}>
                    <Button testID="clear-screenshots" disabled={locked() || editing()} onPress={() => screenshots.set([])}>
                      <Text class="text-xs text-[#53617a]">清空截图</Text>
                    </Button>
                  </If>
                </View>
                <Text class="text-xs text-[#53617a]">PNG / JPEG · 每张 ≤ 2 MiB · 无文字不生成</Text>
              </View>
            </If>
            <Button testID="generate" onPress={begin} disabled={editing() || locked() || !selected().length}
              class="h-11 items-center justify-center rounded-xl bg-[#4556db] hover:bg-indigo-700 active:bg-indigo-800 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
              <Text class="text-sm font-semibold text-white">{busy() ? "处理中…" : linked ? "刷新微信并生成小报" : demo() ? "生成示例小报" : config().mode === "incremental" ? "拉取增量并生成小报" : "按范围生成小报"}</Text>
            </Button>
          </View>
        </View>
        <View class="flex-1 bg-[#f2f4fa]" style={{ position: "relative" }}>
          <If when={editing()} else={
            <If when={active()} else={
              <View class="flex-1 items-center justify-center gap-2.5 px-8 pb-10">
                <Image src={pages} class="h-[112px] w-[146px]" accessible={false} />
                <Text class="text-[20px] font-semibold text-[#14213d]">{busy() ? "处理中…" : selected().length ? `准备生成 ${selected().length} 张小报` : "从左侧选择会话"}</Text>
                <If when={selected().length > 0}>
                  <Text class="max-w-[400px] truncate text-sm font-medium text-[#394bc2]">{selectionSummary()}</Text>
                  <Text class="text-center text-[13px] leading-5 text-[#53617a]">{rangeTitle(config())}</Text>
                  <Text class="text-xs text-[#53617a]">按 ⌘ Enter 生成小报</Text>
                </If>
                <Text class="max-w-[420px] text-center text-sm leading-6 text-[#53617a]">{emptyCopy()}</Text>
              </View>
            }>
              <View class="flex-row items-center gap-3 border-b border-[#dce1ed] bg-white px-5 py-3">
                <View class="flex-1 gap-1">
                  <Text class="truncate text-sm font-semibold text-[#14213d]">{active()?.name}</Text>
                  <Text class="text-xs text-[#53617a]">{active()?.note}{poster() ? ` · ${poster()?.count} 条` : ""}</Text>
                </View>
                <If when={results().length > 1}>
                  <Button testID="prev" accessibilityLabel="上一张" class="size-7 items-center justify-center rounded-lg hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300" disabled={locked() || !current()} onPress={() => show(current() - 1)}><Text class="text-base text-slate-600">‹</Text></Button>
                  <Text class="text-xs text-slate-600">{`${current()+1} / ${results().length}`}</Text>
                  <Button testID="next" accessibilityLabel="下一张" class="size-7 items-center justify-center rounded-lg hover:bg-slate-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300" disabled={locked() || current() >= results().length - 1} onPress={() => show(current() + 1)}><Text class="text-base text-slate-600">›</Text></Button>
                </If>
                <If when={poster()}>
                  <Button testID="zoom" class="rounded-lg px-2.5 py-2 hover:bg-slate-100 disabled:opacity-40" disabled={locked()} onPress={() => zoom.set(!zoom())}>
                    <Text class="text-[13px] font-medium text-[#53617a]">{zoom() ? "适应窗口" : "放大预览"}</Text>
                  </Button>
                </If>
                <Button testID="save" onPress={save} disabled={locked() || !poster()} class="rounded-lg bg-indigo-50 px-3 py-2 hover:bg-indigo-100 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300"><Text class="text-[13px] font-semibold text-[#4556db]">保存 PNG</Text></Button>
              </View>
              <If when={results().some(r => r.failed)}>
                <View class="flex-row items-center gap-3 border-b border-[#fecdca] bg-[#fef3f2] px-5 py-2.5">
                  <Text class="flex-1 text-[13px] leading-5 text-[#b42318]" accessibilityLiveRegion="polite">{`${results().filter(r => r.failed).length} 个会话生成失败：${results().filter(r => r.failed).map(f => f.name).join("、")}。已生成的小报不受影响，失败项未推进进度。`}</Text>
                  <If when={!screenshots().length && !results().some(r => r.withImages)}>
                  <Button testID="retry-failed" disabled={locked() || editing()} onPress={retryFailed}
                    class="h-8 items-center rounded-lg border border-[#fecdca] bg-white px-3 hover:bg-[#fff5f4] disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-indigo-300">
                    <Text class="text-xs font-medium text-[#b42318]">重试失败项</Text>
                  </Button>
                  </If>
                </View>
              </If>
              <If when={poster()} else={<View class="flex-1 items-center justify-center gap-2 p-6"><Text class="text-center text-sm leading-6 text-[#53617a]">{busy() || active()?.note}</Text><If when={active()?.failed && !busy()}><Text class="text-center text-xs text-[#53617a]">{active()?.withImages ? "本次截图已清空，如需带图请重新添加并确认。" : screenshots().length ? "请点击生成并确认本次截图。" : "可点上方「重试失败项」只重试失败的会话。"}</Text></If></View>}>
                {image => (
                  <Scroll class="flex-1" contentClass="items-center px-3 py-5">
                    <Image testID="poster" accessibilityLabel={`${active()?.name} 的小报预览`} src={"data:image/png;base64," + image().png}
                      class="w-full rounded-xl border border-[#dce1ed] bg-white"
                      style={{ maxWidth: zoom() ? image().width : 760, aspectRatio: image().width / image().height }}
                      onError={() => say("预览加载失败，仍可保存 PNG。", "error")} />
                  </Scroll>
                )}
              </If>
            </If>
          }>
            <Options rangeOnly={rangeOnly()} settings={config()} apiKey={key()} cancel={() => editing.set(false)} apply={applySettings} />
          </If>
          <If when={busy() || notice()}>
            <View class="px-4 py-2">
              <View class="flex-row items-center gap-2 rounded-xl border px-3.5 py-2.5"
                style={{ backgroundColor: toastBg(), borderColor: toastBorder() }}>
                <Text class="flex-1 text-[13px] leading-5" accessibilityLiveRegion="polite" style={{ color: toastInk() }}>{busy() || notice()}</Text>
                <If when={!busy()}>
                  <Button accessibilityLabel="关闭提示" onPress={() => notice.set("")} class="size-6 items-center justify-center rounded-md hover:bg-black/5 focus-visible:ring-2 focus-visible:ring-indigo-300">
                    <Text class="text-sm text-[#53617a]">×</Text>
                  </Button>
                </If>
              </View>
            </View>
          </If>
        </View>
      </View>
      <If when={confirm()}>
        <View class="items-center justify-center p-6"
          style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: 0, zIndex: 20, backgroundColor: "rgba(15, 23, 42, 0.38)" }}>
          <View class="w-full max-w-[440px] gap-3 rounded-2xl border border-[#dce1ed] bg-white p-6"
            style={{ boxShadow: "0 20px 50px rgba(20, 33, 61, 0.25)" }}>
            <Text class="text-[17px] font-semibold text-[#14213d]">{`确认生成 ${selected().length} 张小报`}</Text>
            <View class="gap-1.5 rounded-xl bg-[#f7f8fd] p-3.5">
              <Text class="truncate text-[13px] font-medium text-[#14213d]">{selectionSummary()}</Text>
              <Text class="text-[13px] text-[#334155]">{`范围：${rangeTitle(config())}`}</Text>
              <Text class="text-[13px] text-[#334155]">{`会话：已选 ${selected().length} 个 · 每个最多 ${config().limit} 条`}</Text>
              <Text class="text-[13px] text-[#334155]">{`服务：${protocols[config().provider].title} / ${config().model}`}</Text>
              <Text class="text-xs text-[#53617a]">{config().base_url}</Text>
            </View>
            <Text class="text-[13px] leading-5 text-[#53617a]">将向该服务发送本批消息的微信昵称、文字和时间，正文不会自动脱敏；长对话可能分批发送、多次计费。</Text>
            <Text class="text-xs leading-5 text-[#53617a]">{screenshots().length ? `所选 ${screenshots().length} 张截图将随每批文字发送给上述目标服务，可能增加费用。无文字不生成。截图仅用于本次，每次带图均需确认。` : "本次打开期间，更改时间、账号、服务、勾选会话或条数上限后需重新确认。"}</Text>
            <View class="flex-row justify-end gap-2 pt-1">
              <Button testID="no" class="rounded-lg px-4 py-2 hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-indigo-300" onPress={() => confirm.set(false)}><Text class="text-sm text-[#475569]">取消</Text></Button>
              <Button testID="yes" class="rounded-lg bg-[#4556db] px-4 py-2 hover:bg-indigo-700 focus-visible:ring-2 focus-visible:ring-indigo-300" onPress={() => { if (!confirm()) return; consent = scope(); confirm.set(false); void run(true); }}><Text class="text-sm font-semibold text-white">确认生成</Text></Button>
            </View>
          </View>
        </View>
      </If>
    </View>
  );
}

mount(() => (
  <Window id="main" title="对话小报" defaultSize={{ width: 980, height: 740 }} minSize={{ width: 820, height: 620 }}>
    {Desk}
  </Window>
));
