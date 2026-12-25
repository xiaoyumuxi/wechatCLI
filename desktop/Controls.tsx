/**
 * 对话小报桌面端设置表单与下拉选择控件。
 * 遵循「素笺·墨韵」视觉 Token，提供总结范围与 AI 服务分组配置、底部对齐动作栏及表单校验。
 */
import { Image, Scroll, Text, View, signal } from "nsh";
import { Button, Input, Select } from "nsh/base";
import { DatePicker } from "nsh-design";
import down from "./icons/down.svg";
import { protocols, type Provider, type Settings, type SummaryRange } from "./client";
import { colors, continuousCurve, focusRing, shadows, tabularNums, ui } from "./theme";

type Item = { title: string; value: string };

export function Pick(p: {
  label: string; id: string; items: Item[]; value: string; disabled?: boolean; onPick: (v: string) => void;
}) {
  const title = () => p.items.find(item => item.value === p.value)?.title ?? p.label;
  return (
    <Select items={p.items} value={p.value} testID={p.id} accessibilityLabel={p.label} disabled={p.disabled}
      onChange={({ value }) => { if (value && value !== p.value) p.onPick(value); }}
      popupClass="rounded-[12px] border border-[#E3DFD7] bg-[#FFFFFF] p-1.5"
      popupStyle={{ boxShadow: shadows.popup, ...continuousCurve }}
      itemClass="rounded-[8px] px-3 py-2 text-[14px] text-[#181B22] focus:bg-[#EBF1F8] focus:text-[#284B7A]"
      trigger={
        <View class={`h-10 flex-row items-center gap-2 rounded-[8px] border border-[#E3DFD7] bg-[#FFFFFF] px-3 hover:bg-[#FAF9F6] ${focusRing}`}
          style={continuousCurve}>
          <Text class="flex-1 truncate text-[14px] font-medium text-[#181B22]">{title()}</Text>
          <Image src={down} class="size-4" accessible={false} style={{ tintColor: colors.muted }} />
        </View>
      } />
  );
}

const ranges = [
  { value: "incremental", title: "继续增量" }, { value: "custom", title: "自定义起止" },
  { value: "0.5", title: "最近半小时" }, { value: "1", title: "最近 1 小时" },
  { value: "3", title: "最近 3 小时" }, { value: "12", title: "最近半天" },
  { value: "24", title: "最近 1 天" }, { value: "72", title: "最近 3 天" },
  { value: "168", title: "最近 7 天" }, { value: "0", title: "从最早开始" },
];

function localMinute(seconds: number) {
  const d = new Date(seconds * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(d.getFullYear()).padStart(4, "0")}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
// DatePicker 的值是本地时间 "YYYY-MM-DDTHH:mm"，展示时换回空格分隔。
function pickerMinute(seconds: number) {
  return localMinute(seconds).replace(" ", "T");
}
function parsePicker(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::00)?$/.exec(value.trim());
  if (!match) return null;
  const [, year, month, day, hour, minute] = match.map(Number);
  const d = new Date(year, month - 1, day, hour, minute);
  if (d.getFullYear() !== year || d.getMonth() !== month - 1 || d.getDate() !== day ||
      d.getHours() !== hour || d.getMinutes() !== minute) return null;
  return d.getTime() / 1000;
}
// nsh-design 的 DatePicker 已带日历图标、弹出日历和时间字段，这里只保留页面标签与受控值。
function DateTimeField(p: { id: string; label: string; value: string; onChange: (v: string) => void }) {
  return (
    <View class="flex-1 gap-1.5">
      <Text class="text-[12px] font-medium text-[#5E6575]">{p.label}</Text>
      <DatePicker testID={p.id} accessibilityLabel={p.label + "时间"} placeholder="选择日期时间"
        value={p.value || null} timePrecision="minute" dateFormat="%Y-%m-%d %H:%M"
        onChange={value => { if (typeof value === "string") p.onChange(value); }} />
    </View>
  );
}
function period(hours: number) {
  return ranges.find(r => r.value === String(hours))?.title ?? `最近 ${hours} 小时`;
}
export function rangeTitle(s: SummaryRange) {
  if (s.mode === "custom") return `${localMinute(s.start)} 至 ${localMinute(s.end)}（不含结束）`;
  if (s.mode === "recent") return period(s.hours);
  return `继续增量（首次${s.hours === 24 ? "最近 24 小时" : period(s.hours)}）`;
}

function SectionHeading(p: { title: string; subtitle: string }) {
  return (
    <View class="flex-row items-center gap-2">
      <View class="h-3.5 w-[3px] rounded-full bg-[#284B7A]" />
      <Text class="text-[14px] font-semibold text-[#181B22]">{p.title}</Text>
      <Text class="text-[12px] text-[#5E6575]">{p.subtitle}</Text>
    </View>
  );
}

export function Options(p: {
  rangeOnly: boolean; settings: Settings; apiKey: string; cancel: () => void; apply: (s: Settings, key: string) => void;
}) {
  const provider = signal<Provider>(p.settings.provider);
  const url = signal(p.settings.base_url);
  const model = signal(p.settings.model);
  const secret = signal(p.apiKey);
  const limit = signal(String(p.settings.limit));
  const firstHours = p.settings.mode === "incremental" ? p.settings.hours : p.settings.firstHours ?? 24;
  const range = signal(p.settings.mode === "recent" ? String(p.settings.hours) : p.settings.mode);
  const start = signal(p.settings.mode === "custom" ? pickerMinute(p.settings.start) : "");
  const end = signal(p.settings.mode === "custom" ? pickerMinute(p.settings.end) : "");
  const error = signal("");
  const hint = signal("");
  const detail = signal(false);

  function changeProtocol(id: string) {
    const type = id as Provider;
    provider.set(type);
    url.set(protocols[type].base_url);
    model.set(protocols[type].model);
    secret.set("");
    error.set("");
    hint.set(`已填入 ${protocols[type].title} 的默认地址和模型。`);
  }
  function changeRange(value: string) {
    if (value === "custom" && !start() && !end()) {
      // 默认填最近 24 小时，直接打开日历即可调整，不用先面对两个空框。
      const now = Math.floor(Date.now() / 60000) * 60;
      start.set(pickerMinute(now - 86400));
      end.set(pickerMinute(now));
    }
    range.set(value);
    error.set("");
  }
  function apply() {
    const base = url().trim().replace(/\/+$/, "");
    if (!/^\d{1,4}$/.test(limit()) || Number(limit()) < 1 || Number(limit()) > 5000) {
      error.set("每次可总结 1 到 5000 条，请输入整数。"); return;
    }
    let selected: SummaryRange;
    if (range() === "custom") {
      const from = parsePicker(start()), to = parsePicker(end());
      if (from === null || to === null) {
        error.set("请选择开始时间和结束时间。"); return;
      }
      if (from >= to) { error.set("开始时间必须早于结束时间。"); return; }
      selected = { mode: "custom", hours: 24, start: from, end: to };
    } else if (range() === "incremental") {
      selected = { mode: "incremental", hours: firstHours };
    } else {
      selected = { mode: "recent", hours: Number(range()) };
    }
    if (p.rangeOnly) {
      p.apply({ ...p.settings, ...selected, limit: Number(limit()), firstHours }, p.apiKey);
      return;
    }
    // 禁止把含用户信息、查询参数等的地址写入普通偏好存储。
    if (!/^https:\/\/[a-zA-Z0-9.-]+(:\d{1,5})?(\/[\w.~/\-]*)?$/.test(base) &&
        !/^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?(\/[\w.~/\-]*)?$/.test(base)) {
      error.set("请填写 HTTPS 地址；本机可用 HTTP。不要在地址里放密钥或参数。"); return;
    }
    if (!model().trim()) { error.set("请填写模型名。"); return; }
    p.apply({ provider: provider(), base_url: base, model: model().trim(),
      limit: Number(limit()), firstHours, ...selected }, secret().trim());
  }
  const keyHint = () => provider() === "openai" ? "本机兼容服务可留空" : `填写 ${protocols[provider()].title} API 密钥`;

  return (
    <View class="flex-1 bg-[#F4F2EE]">
      <Scroll testID="settings-scroll" class="flex-1" contentClass="items-center px-6 pt-6 pb-8">
        <View class="w-full max-w-[540px] shrink-0 gap-5 rounded-[12px] border border-[#E3DFD7] bg-[#FFFFFF] p-6"
          style={{ boxShadow: shadows.card, ...continuousCurve }}>
          <View class="gap-1 border-b border-[#ECE9E2] pb-4">
            <Text class="text-[20px] font-semibold text-[#181B22]">总结设置</Text>
            <Text class="text-[13px] text-[#5E6575]">{p.rangeOnly ? "调整本次总结的时间窗口与单会话消息上限。" : "配置消息总结范围与本机 AI 服务连接。"}</Text>
          </View>
          <View class="gap-3.5">
            <SectionHeading title="总结范围" subtitle="各时段进度互不干扰" />
            <View class="flex-row gap-4">
              <View class="flex-1 gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">范围</Text>
                <Pick id="hours" label="总结范围" items={ranges} value={range()} onPick={changeRange} />
              </View>
              <View class="flex-1 gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">每个会话上限 · 1–5000 条</Text>
                <Input class={ui.inputField} style={tabularNums} testID="limit"
                  accessibilityLabel="每个会话上限" value={limit()} onChange={({ value }) => { limit.set(value); error.set(""); }} />
              </View>
            </View>
            <If when={range() === "custom"}>
              <View class="gap-2.5 rounded-[10px] border border-[#ECE9E2] bg-[#FAF9F6] p-3.5" style={continuousCurve}>
                <Text class="text-[12px] font-medium text-[#5E6575]">本地时间 · 含开始，不含结束</Text>
                <View class="flex-row gap-4">
                  <DateTimeField id="start" label="开始" value={start()} onChange={value => { start.set(value); error.set(""); }} />
                  <DateTimeField id="end" label="结束" value={end()} onChange={value => { end.set(value); error.set(""); }} />
                </View>
              </View>
            </If>
            <View class="rounded-[8px] border border-[#ECE9E2] bg-[#FAF9F6] px-3.5 py-2.5">
              <Text class="text-[12px] leading-5 text-[#5E6575]">{range() === "incremental"
                ? `首次：${period(firstHours)}。之后从上次出图的位置继续，超出上限的消息留到下次。`
                : "只总结所选时段的消息，单独记录进度，不影响继续增量。"}</Text>
            </View>
          </View>
          <If when={!p.rangeOnly}>
            <View class="h-px bg-[#ECE9E2]" />
            <View class="gap-3.5">
              <SectionHeading title="AI 服务" subtitle="配置仅存本机" />
              <View class="gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">服务协议</Text>
                <Pick id="provider" label="AI 服务协议" items={Object.entries(protocols).map(([value, item]) => ({ value, title: item.title }))}
                  value={provider()} onPick={changeProtocol} />
              </View>
              <View class="gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">服务地址 · 含版本路径</Text>
                <Input testID="url" value={url()} autoCorrect={false} accessibilityLabel="服务地址"
                  class={ui.inputField}
                  onChange={({ value }) => {
                    if (url() !== value) {
                      if (secret()) hint.set("服务地址已变更，请重新填写密钥。");
                      secret.set(""); url.set(value); error.set("");
                    }
                  }} />
              </View>
              <View class="gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">模型名称</Text>
                <Input testID="model" value={model()} autoCorrect={false} accessibilityLabel="模型名称"
                  class={ui.inputField}
                  onChange={({ value }) => { model.set(value); error.set(""); }} />
              </View>
              <View class="gap-1.5">
                <Text class="text-[13px] font-medium text-[#363B47]">API 密钥 · 保存在本机</Text>
                <Input testID="api-key" value={secret()} masked autoCorrect={false} autoComplete="off" accessibilityLabel="API 密钥"
                  placeholder={keyHint()} class={ui.inputField}
                  onChange={({ value }) => { secret.set(value); hint.set(""); error.set(""); }} />
                <If when={hint()}><Text class="text-[12px] leading-5 text-[#284B7A]">{hint()}</Text></If>
              </View>
              <View class="gap-2 rounded-[8px] border border-[#ECE9E2] bg-[#FAF9F6] px-3.5 py-2.5">
                <Text class="text-[12px] leading-5 text-[#5E6575]">密钥只保存在本机应用数据，不写入项目文件，也不随分享的图片导出。</Text>
                <If when={detail()}>
                  <Text class="text-[12px] leading-5 text-[#5E6575]">生成时会向所选 AI 服务发送本批消息的微信昵称、文字和时间，正文不会自动脱敏；长对话可能分批发送、多次计费。更改时间、账号、服务、勾选会话或条数上限后需重新确认。</Text>
                </If>
                <Button testID="detail" onPress={() => detail.set(!detail())}
                  class={`self-start ${ui.linkButton}`}>
                  <Text class="text-[12px] font-medium text-[#284B7A]">{detail() ? "收起详情" : "查看数据处理说明"}</Text>
                </Button>
              </View>
            </View>
          </If>
        </View>
      </Scroll>
      <View class="items-center border-t border-[#E3DFD7] bg-[#FFFFFF] px-6 py-3.5">
        <View class="w-full max-w-[540px] flex-row items-center gap-3">
          <View class="flex-1">
            <If when={error()}><Text class="text-[12px] leading-5 text-[#B42B2B]" accessibilityLiveRegion="polite">{error()}</Text></If>
          </View>
          <Button testID="cancel" onPress={p.cancel} class={`h-9 px-4 ${ui.ghostButton}`} style={continuousCurve}>
            <Text class="text-[13px] font-medium text-[#363B47]">取消</Text>
          </Button>
          <Button testID="apply" onPress={apply} class={`h-9 px-5 ${ui.primaryButton}`}
            style={{ boxShadow: shadows.cta, ...continuousCurve }}>
            <Text class="text-[13px] font-semibold text-[#FFFFFF]">保存设置</Text>
          </Button>
        </View>
      </View>
    </View>
  );
}
