import { batch, computed, Image, List, mount, Scroll, signal, Storage, Text, View } from "nsh";
import { Button, Checkbox, Input } from "nsh/base";
import { FileDialog, Window } from "nsh/desktop";
import { Options, Pick, rangeTitle } from "./Controls";
import { accounts, chats, defaults, example, exportPng, generate, latest, linked, liveAccounts, protocols,
  rangeFields, restoreSettings, sampleChats, type Account, type Chat, type Report, type Result, type Settings } from "./client";
import mark from "./icons/mark.svg";
import pages from "./icons/pages.svg";

type Outcome = { id: string; name: string; note: string; failed?: boolean };
const filters = ["全部", "群聊", "私聊", "已选"];
function when(at: number) {
  const d = new Date(at * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function message(e: unknown) { return e instanceof Error ? e.message : "操作失败，请重试。"; }

function Desk() {
  // 实时入口从空状态开始，恢复偏好和读取账号期间也不挂载示例。
  const choices = signal<Account[]>(linked ? [] : [example]);
  const account = signal<Account | null>(linked ? null : example);
  const demo = () => !linked && account()?.id === example.id;
  const rows = signal<Chat[]>(linked ? [] : sampleChats());
  const selected = signal<string[]>(linked ? [] : ["market", "lin"]);
  const term = signal("");
  const filter = signal("全部");
  const stamp = signal("");
  const editing = signal(false);
  const confirm = signal(false);
  const busy = signal(linked ? "连接微信…" : "恢复设置…");
  const notice = signal("");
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
  const picked = (id: string) => selected().includes(id);
  const locked = () => !!busy() || confirm();
  const rangeKey = (s: Settings) => JSON.stringify(rangeFields(s));
  const exampleKey = (id: string) => `${rangeKey(config())}:${id}`;
  const describe = (c: Chat) => c.generated ? `已总结至 ${when(c.through)}` : c.group ? "群聊 · 首次总结" : "私聊 · 首次总结";

  function resetPreview() {
    poster.set(null); results.set([]); current.set(0); confirm.set(false);
  }
  function remember() {
    // 服务配置与 API 密钥保存在本机应用数据，方便下次直接使用；不保存选中的会话或消息。
    const pref = { settings: config(), apiKey: key(), paths, account: offlineAccount, preferredLive };
    Storage.setItem("desk.v1", JSON.stringify(pref)).catch(() => notice.set("本机无法保存偏好，当前设置仍有效。"));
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
      account.set(a); rows.set([]); stamp.set(""); selected.set([]);
      term.set(""); filter.set("全部"); notice.set("");
      resetPreview(); exampleReports.clear(); consent = "";
    });
    try {
      const next = await readChats(a);
      rows.set(next.chats); stamp.set(next.updated);
      if (demo()) selected.set(["market", "lin"]);
      if (linked) preferredLive = a.id;
      else offlineAccount = a.id;
      remember();
    } catch (e) { notice.set(`读取会话失败：${message(e)}`); }
    finally { busy.set(""); }
  }
  async function connect() {
    busy.set("连接微信…");
    try {
      const data = await liveAccounts();
      const list = data.accounts.filter(a => a.id.startsWith("wechat:") && a.path === ":wechat:");
      choices.set(list);
      if (!list.length) {
        notice.set("没有在线微信账号，请检查连接后从项目交互菜单选 8 重新打开。"); return;
      }
      await activate(list.find(a => a.id === preferredLive) || list[0]);
    } catch (e) { notice.set(`微信连接失败：${message(e)}`); }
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
        notice.set("没有可用的本地消息索引。点「添加索引」，选择本项目已生成的 index.db。"); return;
      }
      const chosen = extra ? list.find(a => a.path === extra) : preferred ? list.find(a => a.id === preferred) : list[0];
      if (!chosen) {
        notice.set(preferred ? "上次使用的账号索引已变更，请重新选择账号。" : "该文件不是可用的项目消息索引，请重新选择。");
        return;
      }
      if (extra && !paths.includes(extra)) paths.push(extra);
      await activate(chosen);
      if (data.missing && !notice()) notice.set(`有 ${data.missing} 个索引不可用，请检查文件位置。`);
    } catch (e) { notice.set(message(e)); }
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
    } catch { notice.set("没有恢复本机偏好，已使用默认设置。"); }
    if (linked) await connect();
    else if (offlineAccount !== example.id) await discover(undefined, offlineAccount);
    else busy.set("");
  }
  async function importIndex() {
    if (linked || locked() || editing()) return;
    busy.set("选择索引…");
    try {
      const path = await FileDialog.openFile({ title: "选择本项目的明文搜索索引", filters: [{name: "消息索引", extensions: ["db", "sqlite", "sqlite3"]}] });
      if (path) await discover(path);
    } catch { notice.set("未能打开文件选择器，请检查文件权限。"); }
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
        notice.set("部分已选会话已不在列表中，已停止，未生成小报。请刷新重试或清空选择后重新勾选。");
        return;
      }
      return ids.map(id => byId.get(id)!);
    } catch (e) {
      notice.set(`刷新${linked ? "微信" : "索引"}失败，已停止：${message(e)}`);
    }
  }
  async function applySettings(s: Settings, apiKey: string) {
    const changed = rangeKey(s) !== rangeKey(config());
    const a = account();
    batch(() => {
      config.set(s); key.set(apiKey); consent = ""; editing.set(false);
      notice.set(apiKey ? "设置已保存。服务配置和密钥已保存在本机。" : "设置已保存。服务配置已保存在本机。");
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
      if (await reload(a, selected())) notice.set(linked ? "已刷新微信会话。" : "已重新读取本机索引。");
    } finally { busy.set(""); }
  }
  async function show(index: number) {
    const a = account();
    if (locked() || !a) return;
    const item = results()[index];
    if (!item) return;
    current.set(index); poster.set(null);
    if (item.failed) return;
    busy.set("读取小报…");
    try {
      poster.set(demo() ? exampleReports.get(exampleKey(item.id)) || null : (await latest(a, item.id, config())).report);
    } catch (e) { notice.set(message(e)); }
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
    consent = "";
    selected.update(ids => on ? [...new Set([...ids, id])] : ids.filter(v => v !== id));
  }
  // 只复用本次打开中相同服务、账号、会话范围的确认。
  const scope = () => JSON.stringify([account()?.id, config(), [...selected()].sort()]);
  function begin() {
    if (editing() || locked() || !account() || !selected().length) return;
    if (!demo()) {
      const s = config();
      if (!key() && !(s.provider === "openai" && /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/.test(s.base_url))) {
        notice.set("请先在总结设置中填写服务密钥，或选择本机兼容服务。"); editing.set(true); return;
      }
      if (consent !== scope()) { confirm.set(true); return; }
    }
    void run();
  }
  async function run() {
    const a = account();
    if (busy() || editing() || !a || !selected().length || (!demo() && consent !== scope())) return;
    const ids = [...selected()];
    busy.set("准备生成…"); resetPreview(); notice.set("");
    try {
      const targets = linked ? await reload(a, ids) : rows().filter(c => picked(c.id));
      if (!targets) return;
      if (targets.length !== ids.length) {
        notice.set("已选会话与当前列表不符，已停止。请清空选择后重新勾选。"); return;
      }
      await generateBatch(a, targets);
    } finally { busy.set(""); }
  }
  async function generateBatch(a: Account, targets: Chat[]) {
    const now = Math.floor(Date.now() / 1000);
    let created = 0, failed = 0, empty = 0, more = 0;
    const updated = new Map<string, { generated: number; through: number }>();
    for (const chat of targets) {
      busy.set(`${results().length + 1} / ${targets.length}   ${chat.name}`);
      try {
        const previous = exampleReports.get(exampleKey(chat.id));
        const item: Result = demo() && previous ? { status: "empty", more: false, report: previous } :
          await generate(a, chat.id, config(), key(), now);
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
        const note = item.status === "empty" ? (item.report ? "无新增 · 保留上次小报" : "没有新的文字消息")
          : item.more ? "还有新增，下次继续" : "已生成";
        results.update(list => [...list, { id: chat.id, name: chat.name, note }]);
        if (!poster() && item.report) { current.set(results().length - 1); poster.set(item.report); }
      } catch (e) {
        failed++;
        results.update(list => [...list, { id: chat.id, name: chat.name, note: message(e), failed: true }]);
      }
    }
    rows.update(list => list.map(c => ({ ...c, ...updated.get(c.id) })));
    const firstFailure = results().find(item => item.failed);
    notice.set([created ? `已生成 ${created} 张` : "", empty ? `${empty} 个无新增` : "",
      more ? `${more} 个会话还有消息，点生成继续` : "",
      firstFailure ? `${failed} 个失败，未推进进度 · ${firstFailure.name}：${firstFailure.note}` : ""].filter(Boolean).join("  ·  "));
  }
  async function save() {
    const image = poster();
    if (!image || locked()) return;
    busy.set("保存图片…");
    try { if (await exportPng(active().name, image)) notice.set("已保存 PNG 图片。"); }
    catch { notice.set("保存失败，请重新选择可写入的位置。"); }
    finally { busy.set(""); }
  }
  void restore();

  return (
    <View class="flex-1 bg-white">
      <View class="h-[68px] flex-row items-center gap-3 border-b border-slate-200 px-6">
        <Image src={mark} class="size-8" />
        <Text class="text-[19px] font-bold text-[#14213d]">对话小报</Text>
        <Text class="rounded-md bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-700">{linked ? "微信实时" : demo() ? "离线示例" : "离线索引"}</Text>
        <View class="flex-1" />
        <Text class="max-w-[280px] truncate text-xs text-slate-500">{demo() ? "虚构数据 · 不调用 AI" : `${protocols[config().provider].title}  /  ${config().model}`}</Text>
        <Button testID="settings" disabled={locked()} onPress={() => editing.set(!editing())}
          class="rounded-lg border border-slate-200 px-3.5 py-2 hover:bg-slate-50 active:bg-slate-100 disabled:opacity-40">
          <Text class="text-sm font-medium text-slate-700">{editing() ? "返回" : "总结设置"}</Text>
        </Button>
      </View>
      <View class="flex-1 flex-row">
        <View class="w-[328px] gap-3 border-r border-slate-200 px-4 pb-4 pt-5">
          <View class="flex-row items-center justify-between px-1">
            <Text class="text-sm font-semibold text-[#14213d]">微信账号</Text>
            <View class="flex-row gap-3">
              <Button testID="local" disabled={editing() || locked()} onPress={refresh}><Text class="text-xs font-medium text-[#4556db]">{linked ? "刷新微信" : demo() ? "读取本机" : "刷新索引"}</Text></Button>
              <If when={!linked}>
                <Button testID="add" disabled={editing() || locked()} onPress={importIndex}><Text class="text-xs font-medium text-[#4556db]">添加索引</Text></Button>
              </If>
            </View>
          </View>
          <If when={!linked}><Text class="text-xs text-slate-500">实时读取：运行 wechatcli digest（或交互菜单选 8）</Text></If>
          <Pick label="选择账号" id="account" disabled={!choices().length || editing() || locked()} value={account()?.id || ""}
            items={choices().map(a => ({ title: a.name, value: a.id }))}
            onPick={id => {
              if (locked() || editing()) return;
              const next = choices().find(a => a.id === id);
              if (next && next.id !== account()?.id) void activate(next);
            }} />
          <Input testID="search" accessibilityLabel="搜索会话" placeholder="搜索群聊或联系人" value={term()}
            class="h-10 rounded-lg border border-slate-100 bg-slate-50 px-3 text-sm text-slate-800 focus:border-indigo-300"
            onChange={({ value }) => term.set(value)} />
          <View class="flex-row gap-1">
            <Each of={filters}>{mode => (
              <Button testID={"filter-" + mode()} class="flex-1 items-center rounded-md py-1.5 hover:bg-slate-100"
                style={{ backgroundColor: filter() === mode() ? "#e9edff" : "transparent" }} onPress={() => filter.set(mode())}>
                <Text class="text-[13px] font-medium" style={{ color: filter() === mode() ? "#394bc2" : "#64748b" }}>{mode()}</Text>
              </Button>
            )}</Each>
          </View>
          <List class="flex-1" testID="conversations" each={visible()} keyExtractor={c => c.id} estimatedItemSize={64}
            empty={<Text class="py-8 text-center text-sm text-slate-500">{rows().length ? "没有匹配的会话" : linked ? "暂无微信会话" : "索引里还没有会话"}</Text>}>
            {item => (
              <View class="mb-1 flex-row items-center rounded-lg pr-2" style={{ backgroundColor: picked(item().id) ? "#f0f3ff" : "#ffffff" }}>
                <Checkbox testID={"chat-" + item().id} checked={picked(item().id)} disabled={locked() || editing()}
                  accessibilityLabel={item().name} onChange={({ checked }) => select(item().id, checked)}
                  class="h-[60px] flex-1 flex-row items-center gap-3 rounded-lg px-2.5 hover:bg-indigo-50"
                  indicatorClass="size-[18px] items-center justify-center rounded-[5px] border border-slate-300 bg-white checked:border-[#4556db] checked:bg-[#4556db]"
                  indicator={<Text class="text-xs font-bold text-white">{picked(item().id) ? "✓" : ""}</Text>}>
                  <View class="flex-1 gap-1">
                    <Text class="truncate text-sm font-semibold text-[#14213d]">{item().name}</Text>
                    <Text class="text-xs text-slate-500">{describe(item())}</Text>
                  </View>
                </Checkbox>
                <If when={item().generated}>
                  <Button disabled={locked() || editing()} testID={"latest-" + item().id} onPress={() => history(item())} class="rounded-md px-2 py-2 hover:bg-indigo-100">
                    <Text class="text-xs font-medium text-[#4556db]">查看</Text>
                  </Button>
                </If>
              </View>
            )}
          </List>
          <If when={stamp()}><Text class="truncate text-xs text-slate-500">{linked ? "微信读取于" : "索引更新于"} {stamp()}</Text></If>
          <View class="gap-3 border-t border-slate-100 pt-4">
            <View class="flex-row items-center justify-between">
              <Text class="text-sm font-semibold text-slate-800">{`已选 ${selected().length} 个会话`}</Text>
              <Button disabled={locked() || editing() || !selected().length} testID="clear" onPress={() => { consent = ""; selected.set([]); }}><Text class="text-xs text-slate-500">清空选择</Text></Button>
            </View>
            <View class="gap-1">
              <Text class="text-xs text-slate-600">{rangeTitle(config())}</Text>
              <Text class="text-xs text-slate-500">{`每个会话最多 ${config().limit} 条${demo() ? " · 示例不读取微信" : ""}`}</Text>
            </View>
            <Button testID="generate" onPress={begin} disabled={editing() || locked() || !selected().length}
              class="h-11 items-center justify-center rounded-xl bg-[#4556db] hover:bg-indigo-700 active:bg-indigo-800 disabled:opacity-45">
              <Text class="text-[15px] font-semibold text-white">{busy() ? "处理中…" : linked ? "刷新微信并生成小报" : demo() ? "生成示例小报" : config().mode === "incremental" ? "拉取增量并生成小报" : "按范围生成小报"}</Text>
            </Button>
          </View>
        </View>
        <View class="flex-1 bg-[#f2f4fa]">
          <If when={notice() || busy()}><View class="bg-[#e7ebff] px-5 py-3"><Text class="text-[13px] text-[#33429b]">{busy() || notice()}</Text></View></If>
          <If when={editing()} else={
            <If when={confirm()} else={
              <If when={active()} else={
                <View class="flex-1 items-center justify-center gap-3 px-8 pb-10">
                  <Image src={pages} class="h-[178px] w-[232px]" />
                  <Text class="text-[21px] font-semibold text-[#14213d]">每个会话，一张小报</Text>
                  <Text class="text-center text-sm leading-6 text-slate-500">{linked ? "勾选左侧会话，生成时将从微信读取最新文字。" : demo() ? "试着生成示例图，或点「读取本机」选择已有索引。" : "勾选左侧会话，按当前范围总结本地索引中的文字。"}</Text>
                  <Text class="text-center text-xs text-slate-500">{demo() ? "按讨论顺序查看每轮主题、微信昵称和具体发言或回应。" : "按对话顺序概括每轮主题，以及每位微信用户表达的观点。"}</Text>
                </View>
              }>
                <View class="flex-row items-center gap-3 border-b border-slate-200 bg-white px-5 py-3">
                  <View class="flex-1 gap-1">
                    <Text class="truncate text-sm font-semibold text-[#14213d]">{active()?.name}</Text>
                    <Text class="text-xs text-slate-500">{active()?.note}{poster() ? ` · ${poster()?.count} 条` : ""}</Text>
                  </View>
                  <If when={results().length > 1}>
                    <Button testID="prev" class="rounded-lg px-2 py-1 hover:bg-slate-100 disabled:opacity-35" disabled={locked() || !current()} onPress={() => show(current() - 1)}><Text class="text-base text-slate-600">‹</Text></Button>
                    <Text class="text-xs text-slate-600">{`${current()+1} / ${results().length}`}</Text>
                    <Button testID="next" class="rounded-lg px-2 py-1 hover:bg-slate-100 disabled:opacity-35" disabled={locked() || current() >= results().length - 1} onPress={() => show(current() + 1)}><Text class="text-base text-slate-600">›</Text></Button>
                  </If>
                  <Button testID="save" onPress={save} disabled={locked() || !poster()} class="rounded-lg bg-indigo-50 px-3 py-2 hover:bg-indigo-100 disabled:opacity-40"><Text class="text-[13px] font-semibold text-[#4556db]">保存 PNG</Text></Button>
                </View>
                <If when={poster()} else={<View class="flex-1 items-center justify-center p-6"><Text class="text-sm text-slate-600">{busy() || active()?.note}</Text></View>}>
                  {image => (
                    <Scroll class="flex-1" contentClass="items-center px-6 py-5">
                      <Image testID="poster" src={"data:image/png;base64," + image().png}
                        class="w-full max-w-[420px] rounded-lg border border-slate-200 bg-white" style={{ aspectRatio: image().width / image().height }}
                        onError={() => notice.set("预览加载失败，仍可保存 PNG。")} />
                    </Scroll>
                  )}
                </If>
              </If>
            }>
              <View class="flex-1 justify-center p-8">
                <View class="gap-4 rounded-2xl border border-slate-200 bg-white p-6">
                  <Text class="text-lg font-semibold text-slate-900">确认摘要服务</Text>
                  <Text class="text-sm leading-6 text-slate-600">{`${rangeTitle(config())}，已选 ${selected().length} 个会话，每个会话最多 ${config().limit} 条。将向以下服务分别发送本批消息的微信昵称、文字和时间。正文不会自动脱敏。长对话可能分批发送、多次计费。`}</Text>
                  <Text class="text-sm font-medium text-indigo-700">{`${protocols[config().provider].title} / ${config().model} · ${config().base_url}`}</Text>
                  <Text class="text-xs text-slate-500">本次打开期间，更改时间、账号、服务、勾选会话或条数上限后需重新确认。</Text>
                  <View class="flex-row justify-end gap-3">
                    <Button testID="no" class="rounded-lg px-4 py-2 hover:bg-slate-100" onPress={() => confirm.set(false)}><Text class="text-sm text-slate-600">取消</Text></Button>
                    <Button testID="yes" class="rounded-lg bg-[#4556db] px-4 py-2" onPress={() => {consent = scope(); void run();}}><Text class="text-sm font-medium text-white">确认生成</Text></Button>
                  </View>
                </View>
              </View>
            </If>
          }>
            <Options settings={config()} apiKey={key()} cancel={() => editing.set(false)} apply={applySettings} />
          </If>
        </View>
      </View>
    </View>
  );
}

mount(() => (
  <Window id="main" title="对话小报" defaultSize={{ width: 980, height: 740 }} minSize={{ width: 820, height: 620 }}>
    {Desk}
  </Window>
));
